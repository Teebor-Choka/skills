#!/usr/bin/env python3
"""Design & Architecture Decision Adapter for Atlas (Phase 6).

Standard library only (Python 3.11+). Projects `architect` work packages (proposal, decision-log,
spec blocks, `status-units.json`) and standalone ADRs (`docs/decisions/*.md`) into Canonical Atlas
Graph IR v1:

- L0 design work package nodes (`design:<pkg>`)
- L1 spec blocks and build units (`design:<pkg>/<block>`) with `depends_on` edges and live status
  overlays from `status-units.json`
- Canonical `decisions[]` with `hinge: true`, `rejected_footnotes[]`, and transitive blast radius
  (`governs[]` expands across downstream `depends_on` blocks)
- Unresolved (`open` / `proposed`) hinge decisions stamp `risk.tier = "T2"` onto governed blocks
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402

MAX_DESIGN_BYTES = 10 * 1024 * 1024
DEFAULT_DESIGN_ROOTS = ("docs/design", "docs/architecture", "docs/rfcs", ".agents/architect")
PACKAGE_MARKERS = ("proposal.md", "decision-log.md", "spec.md", "status-units.json")
SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\.|$)|.*(?:secret|credentials|id_rsa|id_ed25519).*)|(?:\.(?:pem|key|p12|pfx|kdbx))$",
    re.IGNORECASE,
)
BLOCK_HEADING_RE = re.compile(r"^#{2,3}\s+(?:Spec\s+)?Block\s+([A-Za-z0-9._-]+)\s*[:\-–]\s*(.+?)\s*$", re.MULTILINE | re.IGNORECASE)
DECISION_HEADING_RE = re.compile(r"^#{2,3}\s+(?:(D\d+|ADR[- ]?\d+[a-z]?))\s*[:\-–]\s*(.+?)\s*$", re.MULTILINE | re.IGNORECASE)
UNIT_STATUS_MAP = {
    "pending": "queued",
    "queued": "queued",
    "in_progress": "running",
    "running": "running",
    "blocked": "blocked",
    "waiting": "waiting-gate",
    "waiting-gate": "waiting-gate",
    "done": "done",
    "completed": "done",
    "failed": "failed",
}


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", value.lower().strip()).strip("-")
    return cleaned[:64] or "item"


def _read_regular_text(path: Path, max_bytes: int = MAX_DESIGN_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path.name}: not a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"{path.name}: exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError(f"{path.name}: exceeds {max_bytes} byte limit")
    return raw.decode("utf-8", errors="replace")


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fm: dict[str, str] = {}
    for line in text[4:end].splitlines():
        m = re.match(r"^([a-zA-Z0-9_-]+):\s*(.*?)\s*$", line)
        if m:
            fm[m.group(1).lower()] = m.group(2).strip().strip("\"'")
    return fm, text[end + 5 :]


def _first_para(text: str) -> str:
    for para in text.split("\n\n"):
        clean = " ".join(
            ln.strip()
            for ln in para.splitlines()
            if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("```")
        )
        if clean:
            return atlas_ir.scrub_secrets(clean)[:280]
    return ""


def _discover_packages(workspace: Path, config: dict[str, Any]) -> list[Path]:
    ws_resolved = workspace.resolve()
    roots: list[str] = list(DEFAULT_DESIGN_ROOTS)
    custom = config.get("design_dirs")
    if isinstance(custom, list):
        for item in custom:
            if isinstance(item, str) and atlas_ir.is_safe_relpath(item.strip()):
                roots.append(item.strip())

    pkgs: list[Path] = []
    seen: set[Path] = set()
    for rel_root in roots:
        rdir = workspace / rel_root
        if rdir.is_symlink() or not rdir.is_dir():
            continue
        if not rdir.resolve().is_relative_to(ws_resolved):
            continue
        # Check root itself as a package and direct child subdirs
        candidates = [rdir] + [c for c in sorted(rdir.iterdir()) if c.is_dir() and not c.is_symlink()]
        for c in candidates:
            rc = c.resolve()
            if rc in seen or not rc.is_relative_to(ws_resolved):
                continue
            if any((c / m).is_file() and not (c / m).is_symlink() for m in PACKAGE_MARKERS):
                seen.add(rc)
                pkgs.append(c)
    return pkgs


def _discover_adrs(workspace: Path) -> list[Path]:
    dec_dir = workspace / "docs" / "decisions"
    if dec_dir.is_symlink() or not dec_dir.is_dir():
        return []
    ws_resolved = workspace.resolve()
    return [
        p
        for p in sorted(dec_dir.glob("*.md"))
        if not p.is_symlink() and p.name.lower() != "readme.md" and p.resolve().is_relative_to(ws_resolved)
    ]


def _transitive_downstream(starts: list[str], dependents_of: dict[str, set[str]]) -> list[str]:
    """Compute transitive blast radius of blocks depending on `starts`."""
    visited = set(starts)
    stack = list(starts)
    while stack:
        cur = stack.pop()
        for nxt in dependents_of.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return sorted(visited)


def _extract_rejected(section: str) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"(?im)^\s*[-*]\s*(?:rejected|alternative|not chosen)[:\-]\s*(.+)$", section):
        out.append(atlas_ir.scrub_secrets(m.group(1).strip())[:160])
    m_hdr = re.search(r"(?im)^#{2,4}\s+Rejected\s+Alternatives?\s*\n(.*?)(?=\n#{1,4}\s|\Z)", section, re.DOTALL)
    if m_hdr:
        for line in m_hdr.group(1).splitlines():
            s = line.strip()
            if s.startswith(("-", "*")):
                out.append(atlas_ir.scrub_secrets(s.lstrip("-* ").strip())[:160])
    return out[:5]


class DesignAdapter:
    name = "design"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        pkgs = _discover_packages(workspace, config)
        adrs = _discover_adrs(workspace)
        sources = [p.relative_to(workspace).as_posix() for p in pkgs + adrs]
        if not sources:
            return ap.DiscoverResult(available=False, reason="no architect work packages or docs/decisions/*.md found")
        return ap.DiscoverResult(available=True, sources=sorted(set(sources)))

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        pkgs = _discover_packages(workspace, config)
        adrs = _discover_adrs(workspace)
        if not pkgs and not adrs:
            return {"lenses": ["design"], "nodes": [], "edges": [], "decisions": [], "warnings": []}

        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        decisions: dict[str, dict[str, Any]] = {}
        warnings: list[dict[str, str]] = []
        dependents_of: dict[str, set[str]] = {}

        # 1. Architect work packages
        for pkg_dir in pkgs:
            pkg_slug = _slug(pkg_dir.name)
            pkg_id = f"design:{pkg_slug}"
            pkg_prov: list[dict[str, Any]] = []
            pkg_summary = f"Design work package under {pkg_dir.relative_to(workspace).as_posix()}."
            pkg_label = pkg_dir.name.replace("-", " ").title()

            prop_path = pkg_dir / "proposal.md"
            if prop_path.is_file() and not prop_path.is_symlink():
                rel = prop_path.relative_to(workspace).as_posix()
                pkg_prov.append({"path": rel})
                try:
                    raw = _read_regular_text(prop_path, MAX_DESIGN_BYTES)
                    fm, body = _parse_frontmatter(raw)
                    pkg_label = atlas_ir.scrub_secrets(fm.get("title") or pkg_label)[:120]
                    pkg_summary = _first_para(body) or pkg_summary
                except (OSError, ValueError):
                    pass

            pkg_blocks: list[str] = []

            # Parse status-units.json (build DAG units + depends_on + live state)
            units_path = pkg_dir / "status-units.json"
            if units_path.is_file() and not units_path.is_symlink():
                rel_u = units_path.relative_to(workspace).as_posix()
                pkg_prov.append({"path": rel_u})
                try:
                    udoc = json.loads(_read_regular_text(units_path, MAX_DESIGN_BYTES))
                except (OSError, ValueError) as exc:
                    warnings.append({"source": "design", "code": "units-parse-error", "message": f"{rel_u}: {exc}"[:200]})
                    udoc = {}
                units_list = udoc.get("units") if isinstance(udoc, dict) else (udoc if isinstance(udoc, list) else [])
                for u in units_list or []:
                    if not isinstance(u, dict) or not isinstance(u.get("id"), str):
                        continue
                    uslug = _slug(u["id"])
                    uid = f"design:{pkg_slug}/{uslug}"
                    pkg_blocks.append(uid)
                    u_node: dict[str, Any] = {
                        "id": uid,
                        "lens": "design",
                        "kind": "unit",
                        "parent": pkg_id,
                        "label": atlas_ir.scrub_secrets(str(u.get("title") or u.get("label") or u["id"]))[:120],
                        "summary": atlas_ir.scrub_secrets(str(u.get("summary") or f"Build unit {u['id']}."))[:300],
                        "layer": 1,
                        "provenance": [{"path": rel_u}],
                    }
                    raw_st = str(u.get("status") or "").lower()
                    if raw_st in UNIT_STATUS_MAP:
                        u_node["overlays"] = {"live": {"state": UNIT_STATUS_MAP[raw_st]}}
                    nodes[uid] = u_node
                    for dep in u.get("depends_on") or []:
                        if isinstance(dep, str) and dep.strip():
                            dep_id = f"design:{pkg_slug}/{_slug(dep)}"
                            edges.append({
                                "id": f"design:{pkg_slug}:{uslug}>{_slug(dep)}"[:160],
                                "source": uid,
                                "target": dep_id,
                                "relation": "depends_on",
                            })
                            dependents_of.setdefault(dep_id, set()).add(uid)

            # Parse spec.md blocks (`## Block N: Title`)
            spec_path = pkg_dir / "spec.md"
            if spec_path.is_file() and not spec_path.is_symlink():
                rel_s = spec_path.relative_to(workspace).as_posix()
                pkg_prov.append({"path": rel_s})
                try:
                    s_raw = _read_regular_text(spec_path, MAX_DESIGN_BYTES)
                except (OSError, ValueError):
                    s_raw = ""
                matches = list(BLOCK_HEADING_RE.finditer(s_raw))
                for idx, m in enumerate(matches):
                    bkey, btitle = _slug(m.group(1)), m.group(2).strip()
                    bid = f"design:{pkg_slug}/block-{bkey}"
                    seg_start = m.end()
                    seg_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(s_raw)
                    seg = s_raw[seg_start:seg_end]
                    if bid not in nodes:
                        pkg_blocks.append(bid)
                        nodes[bid] = {
                            "id": bid,
                            "lens": "design",
                            "kind": "spec-block",
                            "parent": pkg_id,
                            "label": atlas_ir.scrub_secrets(f"Block {m.group(1)}: {btitle}")[:120],
                            "summary": _first_para(seg) or f"Spec block {m.group(1)} in {rel_s}.",
                            "layer": 1,
                            "provenance": [{"path": rel_s, "start_line": s_raw[: m.start()].count("\n") + 1}],
                        }
                    # Dependencies mentioned inside block (`depends on Block X`)
                    for dm in re.finditer(r"(?i)depends?\s+on\s+block\s+([A-Za-z0-9._-]+)", seg):
                        dep_bid = f"design:{pkg_slug}/block-{_slug(dm.group(1))}"
                        if dep_bid != bid:
                            edges.append({
                                "id": f"design:{pkg_slug}:block-{bkey}>block-{_slug(dm.group(1))}"[:160],
                                "source": bid,
                                "target": dep_bid,
                                "relation": "depends_on",
                            })
                            dependents_of.setdefault(dep_bid, set()).add(bid)

            nodes[pkg_id] = {
                "id": pkg_id,
                "lens": "design",
                "kind": "work-package",
                "label": pkg_label[:120],
                "summary": pkg_summary[:300],
                "layer": 0,
                "provenance": pkg_prov or [{"path": pkg_dir.relative_to(workspace).as_posix()}],
            }

            # Parse decision-log.md for hinge decisions & blast radius
            dlog_path = pkg_dir / "decision-log.md"
            if dlog_path.is_file() and not dlog_path.is_symlink():
                rel_d = dlog_path.relative_to(workspace).as_posix()
                try:
                    d_raw = _read_regular_text(dlog_path, MAX_DESIGN_BYTES)
                except (OSError, ValueError):
                    d_raw = ""
                d_matches = list(DECISION_HEADING_RE.finditer(d_raw))
                for idx, dm in enumerate(d_matches):
                    dkey = _slug(dm.group(1))
                    dtitle = atlas_ir.scrub_secrets(dm.group(2).strip())[:160]
                    seg = d_raw[dm.end() : (d_matches[idx + 1].start() if idx + 1 < len(d_matches) else len(d_raw))]
                    st_m = re.search(r"(?i)\bstatus\s*[:=]\s*(open|proposed|accepted|superseded)\b", seg)
                    status = st_m.group(1).lower() if st_m else "accepted"
                    hinge = bool(re.search(r"(?i)\b(?:hinge|load[- ]bearing|irreversible)\b", seg))
                    seg_lower = seg.lower()
                    direct_targets = [
                        b
                        for b in pkg_blocks
                        if b in seg
                        or re.search(rf"(?<![a-z0-9_-]){re.escape(b.rsplit('/', 1)[-1])}(?![a-z0-9_-])", seg_lower)
                    ]
                    if not direct_targets:
                        direct_targets = [pkg_id]
                    blast = _transitive_downstream(direct_targets, dependents_of)
                    if len(blast) >= 2:
                        hinge = True
                    did = f"adr:{pkg_slug}/{dkey}"
                    dec_obj: dict[str, Any] = {
                        "id": did,
                        "title": dtitle,
                        "status": status,
                        "hinge": hinge,
                        "summary": (_first_para(seg) or f"Decision {dm.group(1)} in {rel_d}.")[:400],
                        "governs": blast,
                        "provenance": [{"path": rel_d, "start_line": d_raw[: dm.start()].count("\n") + 1}],
                    }
                    rejected = _extract_rejected(seg)
                    if rejected:
                        dec_obj["rejected_footnotes"] = rejected
                    decisions[did] = dec_obj

        # 2. Standalone ADRs under docs/decisions/*.md
        if adrs and not nodes:
            nodes["design:decisions"] = {
                "id": "design:decisions",
                "lens": "design",
                "kind": "adr-index",
                "label": "Architecture Decisions",
                "summary": f"Repository decision records ({len(adrs)} ADRs under docs/decisions/).",
                "layer": 0,
                "provenance": [{"path": adrs[0].relative_to(workspace).as_posix()}],
            }
        all_design_ids = set(nodes.keys())
        for apath in adrs:
            rel = apath.relative_to(workspace).as_posix()
            try:
                raw = _read_regular_text(apath, MAX_DESIGN_BYTES)
            except (OSError, ValueError):
                continue
            fm, body = _parse_frontmatter(raw)
            did = f"adr:{_slug(apath.stem)}"
            if did in decisions:
                continue
            status = fm.get("status", "accepted").lower()
            if status not in atlas_ir.VALID_DECISION_STATES:
                status = "accepted"
            title = atlas_ir.scrub_secrets(fm.get("title") or apath.stem.replace("-", " ").title())[:160]
            hinge = fm.get("hinge", "").lower() == "true" or bool(re.search(r"(?i)\b(?:hinge|load[- ]bearing)\b", body))
            raw_lower = raw.lower()
            direct = [
                nid
                for nid in sorted(all_design_ids)
                if nid in raw
                or (
                    len(nid.split(":", 1)[-1]) >= 4
                    and re.search(rf"(?<![a-z0-9_-]){re.escape(nid.split(':', 1)[-1])}(?![a-z0-9_-])", raw_lower)
                )
            ]
            if not direct and "design:decisions" in nodes:
                direct = ["design:decisions"]
            blast = _transitive_downstream(direct, dependents_of)
            dec_obj = {
                "id": did,
                "title": title,
                "status": status,
                "hinge": hinge or len(blast) >= 2,
                "summary": (_first_para(body) or f"ADR record {rel}.")[:400],
                "governs": blast,
                "provenance": [{"path": rel}],
            }
            rejected = _extract_rejected(body)
            if rejected:
                dec_obj["rejected_footnotes"] = rejected
            decisions[did] = dec_obj

        # 3. Stamp risk overlays onto nodes governed by unresolved hinge decisions
        for dec in decisions.values():
            if dec.get("hinge") and dec.get("status") in ("open", "proposed"):
                for target in dec.get("governs") or []:
                    node = nodes.get(target)
                    if node is None:
                        continue
                    ov = node.setdefault("overlays", {})
                    rk = ov.setdefault("risk", {"tier": "T2", "findings": []})
                    if rk.get("tier") in (None, "T0", "T1"):
                        rk["tier"] = "T2"
                    rk.setdefault("findings", []).append(f"unresolved hinge decision {dec['id']} ({dec['status']})")

        # Filter edges to known endpoints and deduplicate
        valid_edges: list[dict[str, Any]] = []
        seen_eids: set[str] = set()
        for e in edges:
            if e["source"] in nodes and e["target"] in nodes and e["id"] not in seen_eids:
                seen_eids.add(e["id"])
                valid_edges.append(e)

        return {
            "lenses": ["design"],
            "nodes": list(nodes.values()),
            "edges": valid_edges,
            "decisions": list(decisions.values()),
            "warnings": warnings,
        }

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        if not node_id.startswith("design:"):
            return None
        frag = self.project(workspace, None, config)
        node = next((n for n in frag["nodes"] if n["id"] == node_id), None)
        if node is None:
            return None
        ws_resolved = workspace.resolve()
        snippets: list[dict[str, str]] = []
        for ref in (node.get("provenance") or [])[:3]:
            rel = str(ref.get("path") or "")
            if not atlas_ir.is_safe_relpath(rel) or SECRET_FILE_RE.search(rel):
                continue
            disk = workspace / rel
            if disk.is_symlink() or not disk.resolve().is_relative_to(ws_resolved) or not disk.is_file():
                continue
            try:
                content = _read_regular_text(disk, MAX_DESIGN_BYTES)
            except (OSError, ValueError):
                continue
            snippets.append({"path": rel, "content": content[:4096]})
        neighbors = [
            e["target"] if e["source"] == node_id else e["source"]
            for e in frag["edges"]
            if e["source"] == node_id or e["target"] == node_id
        ]
        return ap.ContextSlice(
            node_id=node_id,
            adapter=self.name,
            summary=str(node.get("summary") or node.get("label") or node_id),
            provenance=list(node.get("provenance") or []),
            snippets=snippets,
            neighbors=neighbors,
        ).sanitized()
