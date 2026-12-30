#!/usr/bin/env python3
"""Infra Adapter for Atlas (Phase 4b).

Projects curated Fireworks Tech Graph JSON (`schema_version: 1`, from `.agents/atlas/topology.json`
or `docs/topology.json`) into Canonical Atlas Graph IR v1:
- Containers (`containers[]`) -> L0/L1 enclosing nodes (`infra:<id>`)
- Nodes (`nodes[]`) -> L1/L2 workload/host/external nodes (`infra:<id>`) preserving `parent`,
  `c4_type`, `technology`, `description`, and `source_refs[]`
- Arrows (`arrows[]`) -> typed `flows_to` / `depends_on` edges with `protocol` and `label`
- Staleness verification: every `source_ref` path and line range is checked against disk; broken
  references mark the node `diff.status = "stale"` instead of silent green
- Git diff overlay: changed files overlapping `source_refs` mark nodes/edges `modified`
- Optional `tofu plan -json` overlay: resource replacements (`["delete","create"]` /
  `["create","delete"]`) surface as `diff.status = "replaced"`, `risk.tier = "T3"`, and
  `risk.hard_stop = True`
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402

TOPOLOGY_CANDIDATES = (".agents/atlas/topology.json", "docs/topology.json")
TOFU_PLAN_CANDIDATES = (".agents/atlas/tofu-plan.json",)
MAX_INFRA_BYTES = 10 * 1024 * 1024
SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/^~@{}-]+$")
SECRET_FILE_RE = re.compile(r"(?:^|/)(?:\.env(?:\.|$)|.*(?:secret|credentials|id_rsa|id_ed25519).*)|(?:\.(?:pem|key|p12|pfx|kdbx))$", re.IGNORECASE)


def _is_safe_git_ref(ref: str | None) -> bool:
    return isinstance(ref, str) and bool(ref) and not ref.startswith("-") and bool(SAFE_GIT_REF_RE.match(ref))


def _read_regular_text(path: Path, max_bytes: int = MAX_INFRA_BYTES) -> str:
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


def _find_topology(workspace: Path, config: dict[str, Any]) -> Path | None:
    ws_resolved = workspace.resolve()
    custom = config.get("topology_path")
    if isinstance(custom, str) and custom.strip() and atlas_ir.is_safe_relpath(custom.strip()):
        cand = workspace / custom.strip()
        if not cand.is_symlink() and cand.is_file() and cand.resolve().is_relative_to(ws_resolved):
            return cand
    for rel in TOPOLOGY_CANDIDATES:
        p = workspace / rel
        if not p.is_symlink() and p.is_file() and p.resolve().is_relative_to(ws_resolved):
            return p
    return None


def _changed_files(workspace: Path, baseline: str | None) -> set[str]:
    changed: set[str] = set()
    cmds = []
    if baseline and _is_safe_git_ref(baseline):
        cmds.append(["git", "-C", str(workspace), "diff", "--name-only", f"{baseline}...HEAD", "--"])
    cmds.append(["git", "-C", str(workspace), "diff", "--name-only", "--"])
    cmds.append(["git", "-C", str(workspace), "diff", "--cached", "--name-only", "--"])
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if line:
                        changed.add(line)
        except (OSError, subprocess.SubprocessError):
            continue
    return changed


def _verify_source_refs(workspace: Path, refs: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Convert Fireworks source_refs into Atlas provenance and return any staleness findings."""
    prov: list[dict[str, Any]] = []
    stale_reasons: list[str] = []
    if not isinstance(refs, list):
        return prov, stale_reasons
    ws_resolved = workspace.resolve()
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        rel = ref.get("path")
        if not atlas_ir.is_safe_relpath(rel):
            stale_reasons.append(f"unsafe source_ref path: {rel!r}")
            continue
        entry: dict[str, Any] = {"path": rel}
        start = ref.get("line") or ref.get("start_line")
        end = ref.get("end_line")
        if isinstance(start, int) and not isinstance(start, bool) and start >= 1:
            entry["start_line"] = start
            if isinstance(end, int) and not isinstance(end, bool) and end >= start:
                entry["end_line"] = end
        commit = ref.get("commit")
        if isinstance(commit, str) and atlas_ir.COMMIT_RE.match(commit):
            entry["commit"] = commit
        prov.append(entry)

        disk = (workspace / rel).resolve()
        if not disk.is_relative_to(ws_resolved) or not disk.is_file():
            stale_reasons.append(f"missing source_ref file: {rel}")
            continue
        if "start_line" in entry:
            try:
                line_count = len(disk.read_text(encoding="utf-8", errors="replace").splitlines())
                if entry["start_line"] > max(1, line_count):
                    stale_reasons.append(f"source_ref line {entry['start_line']} past EOF ({line_count}) in {rel}")
            except OSError:
                stale_reasons.append(f"unreadable source_ref file: {rel}")
    return prov, stale_reasons


def _load_tofu_plan(workspace: Path, config: dict[str, Any]) -> list[dict[str, Any]]:
    ws_resolved = workspace.resolve()
    candidates: list[Path] = []
    custom = config.get("tofu_plan")
    if isinstance(custom, str) and custom.strip() and atlas_ir.is_safe_relpath(custom.strip()):
        candidates.append(workspace / custom.strip())
    for rel in TOFU_PLAN_CANDIDATES:
        candidates.append(workspace / rel)
    for p in candidates:
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(ws_resolved):
            continue
        try:
            doc = json.loads(_read_regular_text(p, MAX_INFRA_BYTES))
            rc = doc.get("resource_changes")
            if isinstance(rc, list):
                return rc
        except (OSError, ValueError):
            continue
    return []


def _match_tofu_changes(node_id: str, prov: list[dict[str, Any]], changes: list[dict[str, Any]]) -> tuple[str | None, list[str]]:
    """Match tofu resource_changes to an infra node by node_id (>=4 chars) or .tf unit directory segment."""
    tokens: set[str] = set()
    if len(node_id) >= 4:
        tokens.add(node_id.lower())
        tokens.add(node_id.lower().replace("-", "_"))
    for r in prov:
        p = str(r.get("path") or "")
        if p.endswith(".tf") or p.startswith("tf/"):
            parent_name = re.sub(r"^\d+-", "", Path(p).parent.name.lower())
            if len(parent_name) >= 4:
                tokens.add(parent_name)
                tokens.add(parent_name.replace("-", "_"))
    if not tokens:
        return None, []

    worst: str | None = None
    notes: list[str] = []
    rank = {"unchanged": 0, "modified": 1, "added": 2, "removed": 3, "replaced": 4}

    for ch in changes:
        if not isinstance(ch, dict):
            continue
        addr = str(ch.get("address") or "")
        addr_l = addr.lower()
        if not any(re.search(rf"(?:^|[._/\-\[\]]){re.escape(tok)}(?:$|[._/\-\[\]])", addr_l) for tok in tokens):
            continue
        actions = (ch.get("change") or {}).get("actions") or []
        if not isinstance(actions, list) or actions == ["no-op"] or actions == ["read"]:
            continue
        if "delete" in actions and "create" in actions:
            st = "replaced"
            notes.append(f"tofu replace: {addr}")
        elif actions == ["delete"]:
            st = "removed"
            notes.append(f"tofu destroy: {addr}")
        elif actions == ["create"]:
            st = "added"
            notes.append(f"tofu create: {addr}")
        else:
            st = "modified"
            notes.append(f"tofu update: {addr}")
        if worst is None or rank[st] > rank[worst]:
            worst = st
    return worst, notes


def _scan_adrs(workspace: Path, node_ids: set[str]) -> list[dict[str, Any]]:
    """Link active ADRs under docs/decisions/*.md that mention an infra node ID."""
    dec_dir = workspace / "docs" / "decisions"
    if not dec_dir.is_dir() or dec_dir.is_symlink():
        return []
    decisions: list[dict[str, Any]] = []
    for p in sorted(dec_dir.glob("*.md")):
        if p.name.lower() == "readme.md" or p.is_symlink():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        governs = sorted(
            f"infra:{nid}"
            for nid in node_ids
            if f"infra:{nid}" in text or (len(nid) >= 4 and re.search(rf"\b{re.escape(nid)}\b", text))
        )
        if not governs:
            continue
        title = p.stem.replace("-", " ").title()
        m_title = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", text, re.MULTILINE)
        if m_title:
            title = m_title.group(1).strip()
        status = "accepted"
        m_st = re.search(r"^status:\s*[\"']?(open|proposed|accepted|superseded)[\"']?\s*$", text, re.MULTILINE)
        if m_st:
            status = m_st.group(1)
        decisions.append({
            "id": f"adr:{p.stem}",
            "title": title[:160],
            "status": status,
            "summary": f"Decision record governing {', '.join(governs)} ({p.relative_to(workspace).as_posix()})."[:400],
            "governs": governs,
            "provenance": [{"path": p.relative_to(workspace).as_posix()}],
        })
    return decisions


class InfraAdapter:
    name = "infra"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        topo = _find_topology(workspace, config)
        if topo is None:
            return ap.DiscoverResult(available=False, reason="no Fireworks topology.json found under .agents/atlas/ or docs/")
        return ap.DiscoverResult(available=True, sources=[topo.relative_to(workspace).as_posix()])

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        topo = _find_topology(workspace, config)
        if topo is None:
            return {"lenses": ["infra"], "nodes": [], "edges": [], "decisions": [], "warnings": []}

        rel_topo = topo.relative_to(workspace).as_posix()
        data = json.loads(_read_regular_text(topo, MAX_INFRA_BYTES))
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError(f"{rel_topo}: expected Fireworks JSON schema_version 1")

        changed = _changed_files(workspace, baseline)
        tofu_changes = _load_tofu_plan(workspace, config)
        risk_map = config.get("risk_tiers") if isinstance(config.get("risk_tiers"), dict) else {}

        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        warnings: list[dict[str, str]] = []
        raw_node_ids: set[str] = set()

        # Containers -> L0 enclosing boxes
        for c in data.get("containers") or []:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str):
                continue
            cid = c["id"].strip()
            raw_node_ids.add(cid)
            prov, stale = _verify_source_refs(workspace, c.get("source_refs"))
            if not prov:
                prov = [{"path": rel_topo}]
            overlays: dict[str, Any] = {}
            if stale:
                overlays["diff"] = {"status": "stale", "summary": stale[0]}
                overlays["risk"] = {"tier": "T1", "findings": stale}
            node_obj: dict[str, Any] = {
                "id": f"infra:{cid}",
                "lens": "infra",
                "kind": "container",
                "label": str(c.get("label") or cid)[:120],
                "summary": str(c.get("subtitle") or c.get("description") or f"Infrastructure boundary {cid}.")[:300],
                "layer": 0,
                "provenance": prov,
            }
            if c.get("parent"):
                node_obj["parent"] = f"infra:{c['parent']}"
                node_obj["layer"] = 1
            if overlays:
                node_obj["overlays"] = overlays
            nodes.append(node_obj)

        # Nodes -> L1/L2 workloads, hosts, external systems
        for n in data.get("nodes") or []:
            if not isinstance(n, dict) or not isinstance(n.get("id"), str):
                continue
            nid = n["id"].strip()
            raw_node_ids.add(nid)
            prov, stale = _verify_source_refs(workspace, n.get("source_refs"))
            if not prov:
                prov = [{"path": rel_topo}]

            attrs: dict[str, Any] = {}
            if n.get("c4_type"):
                attrs["c4_type"] = str(n["c4_type"])
            if n.get("technology"):
                attrs["technology"] = str(n["technology"])

            overlays = {}
            risk: dict[str, Any] = {}
            findings: list[str] = list(stale)

            if stale:
                overlays["diff"] = {"status": "stale", "summary": stale[0]}
            else:
                overlapping = [r["path"] for r in prov if r["path"] in changed]
                if overlapping:
                    overlays["diff"] = {"status": "modified", "summary": f"Changed: {', '.join(overlapping[:3])}"}

            tofu_st, tofu_notes = _match_tofu_changes(nid, prov, tofu_changes)
            if tofu_st:
                overlays["diff"] = {"status": tofu_st, "summary": "; ".join(tofu_notes[:3])}
                findings.extend(tofu_notes)
                if tofu_st == "replaced":
                    risk["tier"] = "T3"
                    risk["hard_stop"] = True
                elif tofu_st == "removed":
                    risk["tier"] = "T2"

            if nid in risk_map and risk_map[nid] in atlas_ir.VALID_RISK_TIERS:
                risk["tier"] = risk_map[nid]
            if findings:
                risk["findings"] = findings
            if risk:
                overlays["risk"] = risk

            parent_id = n.get("parent")
            node_obj = {
                "id": f"infra:{nid}",
                "lens": "infra",
                "kind": str(n.get("c4_type") or n.get("kind") or "service")[:48],
                "label": str(n.get("label") or nid)[:120],
                "summary": str(n.get("description") or n.get("technology") or f"Infrastructure node {nid}.")[:300],
                "layer": 1 if parent_id else 0,
                "attributes": attrs,
                "provenance": prov,
            }
            if isinstance(parent_id, str) and parent_id.strip():
                node_obj["parent"] = f"infra:{parent_id.strip()}"
            if overlays:
                node_obj["overlays"] = overlays
            nodes.append(node_obj)

        # Arrows -> edges
        for a in data.get("arrows") or []:
            if not isinstance(a, dict):
                continue
            aid = str(a.get("id") or f"{a.get('source')}>{a.get('target')}")
            src = a.get("source")
            dst = a.get("target")
            if not isinstance(src, str) or not isinstance(dst, str):
                continue
            prov, _ = _verify_source_refs(workspace, a.get("source_refs"))
            edge_obj: dict[str, Any] = {
                "id": f"infra:{aid}",
                "source": f"infra:{src}",
                "target": f"infra:{dst}",
                "relation": "flows_to",
            }
            if a.get("label"):
                edge_obj["label"] = str(a["label"])[:120]
            if a.get("protocol"):
                edge_obj["protocol"] = str(a["protocol"])[:64]
            if prov:
                edge_obj["provenance"] = prov
                if any(r["path"] in changed for r in prov):
                    edge_obj["overlays"] = {"diff": {"status": "modified"}}
            edges.append(edge_obj)

        # Record removal_refs as warnings
        for rem_id in sorted((data.get("removal_refs") or {}).keys()):
            warnings.append({"source": "infra", "code": "removed-element", "message": f"topology removed {rem_id}"})

        decisions = _scan_adrs(workspace, raw_node_ids)
        return {"lenses": ["infra"], "nodes": nodes, "edges": edges, "decisions": decisions, "warnings": warnings}

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        if not node_id.startswith("infra:"):
            return None
        topo = _find_topology(workspace, config)
        if topo is None:
            return None
        raw_id = node_id[len("infra:") :]
        data = json.loads(_read_regular_text(topo, MAX_INFRA_BYTES))
        item = next(
            (x for x in list(data.get("containers") or []) + list(data.get("nodes") or []) if isinstance(x, dict) and x.get("id") == raw_id),
            None,
        )
        if item is None:
            return None
        prov, _ = _verify_source_refs(workspace, item.get("source_refs"))
        snippets: list[dict[str, str]] = []
        ws_resolved = workspace.resolve()
        for ref in prov[:3]:
            if SECRET_FILE_RE.search(ref["path"]):
                continue
            disk = workspace / ref["path"]
            if disk.is_symlink() or not disk.resolve().is_relative_to(ws_resolved) or not disk.is_file():
                continue
            try:
                lines = _read_regular_text(disk, MAX_INFRA_BYTES).splitlines()
            except (OSError, ValueError):
                continue
            start = max(1, int(ref.get("start_line", 1)) - 3)
            end = min(len(lines), int(ref.get("end_line", start + 30)) + 3)
            snippets.append({"path": ref["path"], "content": "\n".join(lines[start - 1 : end])})
        neighbors = []
        for a in data.get("arrows") or []:
            if not isinstance(a, dict):
                continue
            if a.get("source") == raw_id and isinstance(a.get("target"), str):
                neighbors.append(f"infra:{a['target']}")
            elif a.get("target") == raw_id and isinstance(a.get("source"), str):
                neighbors.append(f"infra:{a['source']}")
        return ap.ContextSlice(
            node_id=node_id,
            adapter=self.name,
            summary=str(item.get("description") or item.get("subtitle") or item.get("label") or raw_id),
            provenance=prov,
            snippets=snippets,
            neighbors=neighbors,
        ).sanitized()
