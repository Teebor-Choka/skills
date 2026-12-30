#!/usr/bin/env python3
"""Software Engineering (SWE) Adapter for Atlas (Phase 6).

Standard library only (Python 3.11+). Projects repository components, manifests, optional
`codebase-memory-mcp` JSON exports, and `git diff` surface-change / test-gap signals into
Canonical Atlas Graph IR v1:

- L0 root container (`swe:workspace`) when multiple components are present
- L1 component nodes (`swe:<slug>`) from:
    * `docs/components/*.md` (per-component documentation pages)
    * Language manifests (`Cargo.toml`, `package.json`, `pyproject.toml`, `go.mod`) at root or
      workspace subdirs (`crates/*`, `packages/*`, `services/*`, `libs/*`, `apps/*`, `cmd/*`)
    * Optional `codebase-memory-mcp` JSON export (`.agents/atlas/codebase-graph.json` or
      `config["codebase_graph"]`)
- Typed `depends_on` edges inferred from manifests, component doc cross-links, or codebase graph
- `git diff` surface-change detection:
    * Marks components `api-changed` when public signatures/interfaces/schemas change
    * Flags `risk.tier = "T1"` finding when component source changes without accompanying test edits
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

MAX_SWE_BYTES = 10 * 1024 * 1024
CODEBASE_GRAPH_CANDIDATES = (".agents/atlas/codebase-graph.json",)
MANIFEST_NAMES = ("Cargo.toml", "package.json", "pyproject.toml", "go.mod")
SUBDIR_BUCKETS = ("crates", "packages", "services", "libs", "apps", "cmd", "modules", "src")
SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/^~@{}-]+$")
SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\.|$)|.*(?:secret|credentials|id_rsa|id_ed25519).*)|(?:\.(?:pem|key|p12|pfx|kdbx))$",
    re.IGNORECASE,
)
API_FILE_RE = re.compile(
    r"(?:^|/)(?:lib\.rs|mod\.rs|index\.ts|index\.js|__init__\.py|api\.[^/]+|openapi\.(?:ya?ml|json))$|\.(?:d\.ts|proto|graphql|schema\.json)$",
    re.IGNORECASE,
)
API_DIFF_LINE_RE = re.compile(
    r"^[+-]\s*(?:pub(?:\([^)]*\))?\s+(?:fn|struct|enum|trait|type|mod)|export\s+(?:default\s+)?(?:function|class|interface|type|const|async\s+function)|def\s+[a-zA-Z][a-zA-Z0-9_]*\(|class\s+[A-Z][a-zA-Z0-9_]*|func\s+[A-Z][a-zA-Z0-9_]*)",
    re.MULTILINE,
)
TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)test_[^/]+$|[_.-](?:test|spec)\.[^/]+$",
    re.IGNORECASE,
)
SOURCE_EXT_RE = re.compile(r"\.(?:rs|py|ts|tsx|js|jsx|mjs|go|c|cc|cpp|h|hpp|java|kt|rb|sh)$", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+\.md)\)")


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", value.lower().strip()).strip("-")
    return cleaned[:64] or "component"


def _is_safe_git_ref(ref: str | None) -> bool:
    return isinstance(ref, str) and bool(ref) and not ref.startswith("-") and bool(SAFE_GIT_REF_RE.match(ref))


def _read_regular_text(path: Path, max_bytes: int = MAX_SWE_BYTES) -> str:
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


def _find_codebase_graph(workspace: Path, config: dict[str, Any]) -> Path | None:
    ws_resolved = workspace.resolve()
    custom = config.get("codebase_graph")
    candidates: list[str] = []
    if isinstance(custom, str) and custom.strip() and atlas_ir.is_safe_relpath(custom.strip()):
        candidates.append(custom.strip())
    candidates.extend(CODEBASE_GRAPH_CANDIDATES)
    for rel in candidates:
        p = workspace / rel
        if not p.is_symlink() and p.is_file() and p.resolve().is_relative_to(ws_resolved):
            return p
    return None


def _discover_manifests(workspace: Path) -> list[Path]:
    ws_resolved = workspace.resolve()
    found: list[Path] = []
    seen: set[Path] = set()

    def _check(p: Path) -> None:
        if p.is_symlink() or not p.is_file():
            return
        rp = p.resolve()
        if not rp.is_relative_to(ws_resolved) or rp in seen:
            return
        seen.add(rp)
        found.append(p)

    for mname in MANIFEST_NAMES:
        _check(workspace / mname)
    for bucket in SUBDIR_BUCKETS:
        bdir = workspace / bucket
        if bdir.is_symlink() or not bdir.is_dir():
            continue
        for child in sorted(bdir.iterdir()):
            if child.is_symlink() or not child.is_dir():
                continue
            for mname in MANIFEST_NAMES:
                _check(child / mname)
    return found


def _discover_component_docs(workspace: Path) -> list[Path]:
    comp_dir = workspace / "docs" / "components"
    if comp_dir.is_symlink() or not comp_dir.is_dir():
        return []
    ws_resolved = workspace.resolve()
    out: list[Path] = []
    for p in sorted(comp_dir.glob("*.md")):
        if p.is_symlink() or p.name.lower() == "readme.md":
            continue
        if p.resolve().is_relative_to(ws_resolved):
            out.append(p)
    return out


def _parse_manifest_info(path: Path) -> tuple[str, str, list[str]]:
    """Return (package_name, kind, dependency_names) from a manifest file."""
    text = _read_regular_text(path, MAX_SWE_BYTES)
    name = path.parent.name
    deps: list[str] = []

    if path.name == "package.json":
        try:
            doc = json.loads(text)
        except ValueError:
            doc = {}
        if isinstance(doc, dict):
            if isinstance(doc.get("name"), str) and doc["name"].strip():
                name = doc["name"].strip()
            for sec in ("dependencies", "devDependencies", "peerDependencies"):
                if isinstance(doc.get(sec), dict):
                    deps.extend(str(k) for k in doc[sec].keys())
        return name, "package", deps

    if path.name == "Cargo.toml":
        m = re.search(r"^\s*name\s*=\s*\"([^\"]+)\"", text, re.MULTILINE)
        if m:
            name = m.group(1).strip()
        in_deps = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                in_deps = bool(re.match(r"^\[(?:dev-|build-)?dependencies(?:\.|\])", stripped))
                continue
            if in_deps and "=" in stripped and not stripped.startswith("#"):
                key = stripped.split("=", 1)[0].strip().strip("\"'")
                if key:
                    deps.append(key)
        return name, "crate", deps

    if path.name == "pyproject.toml":
        m = re.search(r"^\s*name\s*=\s*[\"']([^\"']+)[\"']", text, re.MULTILINE)
        if m:
            name = m.group(1).strip()
        for dm in re.findall(r"[\"']([a-zA-Z0-9._-]+)(?:\[[^\]]*\])?(?:[<>=!~].*?)?[\"']", text):
            if dm != name:
                deps.append(dm)
        return name, "package", deps

    if path.name == "go.mod":
        m = re.search(r"^\s*module\s+(\S+)", text, re.MULTILINE)
        if m:
            name = m.group(1).strip().rsplit("/", 1)[-1]
        for dm in re.findall(r"^\s*(?:require\s+)?([a-zA-Z0-9.-]+/[a-zA-Z0-9._/-]+)\s+v", text, re.MULTILINE):
            deps.append(dm.rsplit("/", 1)[-1])
        return name, "module", deps

    return name, "component", deps


def _changed_files_and_hunks(workspace: Path, baseline: str | None) -> tuple[set[str], dict[str, str]]:
    """Collect changed repo-relative paths and compact diff hunks using safe git invocations."""
    changed: set[str] = set()
    diff_hunks: dict[str, str] = {}
    cmds: list[list[str]] = []
    if baseline and _is_safe_git_ref(baseline):
        cmds.append(["git", "-C", str(workspace), "diff", "--name-only", f"{baseline}...HEAD", "--"])
    cmds.append(["git", "-C", str(workspace), "diff", "--name-only", "--"])
    cmds.append(["git", "-C", str(workspace), "diff", "--cached", "--name-only", "--"])
    for cmd in cmds:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
            if proc.returncode == 0:
                for ln in proc.stdout.splitlines():
                    ln = ln.strip()
                    if ln and atlas_ir.is_safe_relpath(ln) and not SECRET_FILE_RE.search(ln):
                        changed.add(ln)
        except (OSError, subprocess.SubprocessError):
            continue

    # Grab compact unified diff per changed non-secret source file to detect API surface edits
    diff_range = [f"{baseline}...HEAD"] if (baseline and _is_safe_git_ref(baseline)) else []
    for rel in sorted(changed):
        if SECRET_FILE_RE.search(rel):
            continue
        cmd = ["git", "-C", str(workspace), "diff", "-U0", *diff_range, "--", rel]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                diff_hunks[rel] = proc.stdout[:8192]
        except (OSError, subprocess.SubprocessError):
            continue
    return changed, diff_hunks


def _first_md_summary(text: str) -> str:
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            body = text[end + 5 :]
    for para in body.split("\n\n"):
        clean = " ".join(
            ln.strip()
            for ln in para.splitlines()
            if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("```")
        )
        if clean:
            return atlas_ir.scrub_secrets(clean)[:280]
    return ""


class SWEAdapter:
    name = "swe"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        docs = _discover_component_docs(workspace)
        manifests = _discover_manifests(workspace)
        cb_graph = _find_codebase_graph(workspace, config)
        sources = [p.relative_to(workspace).as_posix() for p in docs + manifests]
        if cb_graph is not None:
            sources.append(cb_graph.relative_to(workspace).as_posix())
        if not sources:
            return ap.DiscoverResult(available=False, reason="no docs/components/*.md, language manifests, or codebase graph found")
        return ap.DiscoverResult(available=True, sources=sorted(set(sources)))

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        docs = _discover_component_docs(workspace)
        manifests = _discover_manifests(workspace)
        cb_graph = _find_codebase_graph(workspace, config)
        if not docs and not manifests and cb_graph is None:
            return {"lenses": ["swe"], "nodes": [], "edges": [], "decisions": [], "warnings": []}

        changed, diff_hunks = _changed_files_and_hunks(workspace, baseline)
        nodes_by_id: dict[str, dict[str, Any]] = {}
        raw_edges: list[tuple[str, str, str, str]] = []
        comp_dirs: dict[str, str] = {}
        name_to_id: dict[str, str] = {}
        pending_deps: list[tuple[str, list[str]]] = []
        warnings: list[dict[str, str]] = []

        # 1. Manifests -> L1 components
        for mpath in manifests:
            rel = mpath.relative_to(workspace).as_posix()
            try:
                pkg_name, kind, deps = _parse_manifest_info(mpath)
            except (OSError, ValueError) as exc:
                warnings.append({"source": "swe", "code": "manifest-error", "message": f"{rel}: {exc}"[:200]})
                continue
            slug = _slug(pkg_name)
            nid = f"swe:{slug}"
            parent_rel = mpath.parent.relative_to(workspace).as_posix()
            comp_dirs[nid] = "" if parent_rel == "." else parent_rel
            name_to_id[pkg_name.lower()] = nid
            name_to_id[slug] = nid
            pending_deps.append((nid, deps))
            nodes_by_id[nid] = {
                "id": nid,
                "lens": "swe",
                "kind": kind,
                "label": atlas_ir.scrub_secrets(pkg_name)[:120],
                "summary": f"{kind.title()} defined by {rel}."[:300],
                "layer": 1,
                "attributes": {"manifest": mpath.name, "dir": comp_dirs[nid] or "."},
                "provenance": [{"path": rel}],
            }

        # 2. docs/components/*.md -> L1 components (enriching existing manifest nodes if slug matches)
        for dpath in docs:
            rel = dpath.relative_to(workspace).as_posix()
            try:
                raw = _read_regular_text(dpath, MAX_SWE_BYTES)
            except (OSError, ValueError):
                continue
            slug = _slug(dpath.stem)
            nid = f"swe:{slug}"
            title_m = re.search(r"^#\s+(.+?)\s*$", raw, re.MULTILINE)
            label = atlas_ir.scrub_secrets(title_m.group(1).strip() if title_m else dpath.stem.replace("-", " ").title())[:120]
            summary = _first_md_summary(raw) or f"Component specification {rel}."
            name_to_id[slug] = nid
            if nid in nodes_by_id:
                nodes_by_id[nid]["summary"] = summary[:300]
                nodes_by_id[nid]["provenance"].append({"path": rel})
            else:
                nodes_by_id[nid] = {
                    "id": nid,
                    "lens": "swe",
                    "kind": "component",
                    "label": label,
                    "summary": summary[:300],
                    "layer": 1,
                    "provenance": [{"path": rel}],
                }
            for target_link in MD_LINK_RE.findall(raw):
                target_slug = _slug(Path(target_link).stem)
                if target_slug != slug:
                    raw_edges.append((nid, f"swe:{target_slug}", "depends_on", "docs-ref"))

        # 3. Optional codebase-memory-mcp JSON export
        if cb_graph is not None:
            rel_cb = cb_graph.relative_to(workspace).as_posix()
            try:
                cb_doc = json.loads(_read_regular_text(cb_graph, MAX_SWE_BYTES))
            except (OSError, ValueError) as exc:
                warnings.append({"source": "swe", "code": "codebase-graph-error", "message": f"{rel_cb}: {exc}"[:200]})
                cb_doc = {}
            if isinstance(cb_doc, dict):
                for cn in cb_doc.get("nodes") or []:
                    if not isinstance(cn, dict) or not isinstance(cn.get("id"), str):
                        continue
                    slug = _slug(cn["id"])
                    nid = f"swe:{slug}"
                    prov_list = [{"path": rel_cb}]
                    if atlas_ir.is_safe_relpath(cn.get("path")):
                        prov_list.insert(0, {"path": str(cn["path"])})
                        comp_dirs.setdefault(nid, Path(str(cn["path"])).parent.as_posix())
                    name_to_id[cn["id"].lower()] = nid
                    name_to_id[slug] = nid
                    if nid not in nodes_by_id:
                        nodes_by_id[nid] = {
                            "id": nid,
                            "lens": "swe",
                            "kind": str(cn.get("kind") or "module")[:48],
                            "label": atlas_ir.scrub_secrets(str(cn.get("label") or cn["id"]))[:120],
                            "summary": atlas_ir.scrub_secrets(str(cn.get("summary") or f"Codebase symbol/module {cn['id']}."))[:300],
                            "layer": int(cn.get("layer", 1)) if isinstance(cn.get("layer"), int) and 0 <= cn.get("layer") <= 3 else 1,
                            "provenance": prov_list,
                        }
                for ce in cb_doc.get("edges") or []:
                    if not isinstance(ce, dict) or not isinstance(ce.get("source"), str) or not isinstance(ce.get("target"), str):
                        continue
                    s_id = name_to_id.get(ce["source"].lower(), f"swe:{_slug(ce['source'])}")
                    t_id = name_to_id.get(ce["target"].lower(), f"swe:{_slug(ce['target'])}")
                    rel_kind = str(ce.get("relation") or "depends_on")
                    if rel_kind not in atlas_ir.VALID_RELATIONS:
                        rel_kind = "depends_on"
                    raw_edges.append((s_id, t_id, rel_kind, str(ce.get("label") or "")[:80]))

        # Resolve manifest dependency edges onto known workspace components
        for src_id, deps in pending_deps:
            for dep in deps:
                target_id = name_to_id.get(dep.lower()) or name_to_id.get(_slug(dep))
                if target_id and target_id != src_id:
                    raw_edges.append((src_id, target_id, "depends_on", "manifest"))

        # Add L0 workspace parent when multiple components exist
        nodes: list[dict[str, Any]] = []
        if len(nodes_by_id) > 1:
            ws_node = {
                "id": "swe:workspace",
                "lens": "swe",
                "kind": "workspace",
                "label": atlas_ir.scrub_secrets(workspace.name or "workspace")[:120],
                "summary": f"Software workspace with {len(nodes_by_id)} discovered components.",
                "layer": 0,
                "provenance": [{"path": (manifests[0] if manifests else docs[0] if docs else cb_graph).relative_to(workspace).as_posix()}],
            }
            nodes.append(ws_node)
            for n in nodes_by_id.values():
                if not n.get("parent") and n.get("layer", 1) >= 1:
                    n["parent"] = "swe:workspace"

        # Apply git diff surface-change and missing-test overlays per component
        for nid, node in sorted(nodes_by_id.items()):
            prefix = comp_dirs.get(nid, "")
            prov_paths = {r["path"] for r in node.get("provenance") or [] if isinstance(r, dict) and r.get("path")}
            matched_files: list[str] = []
            for ch in sorted(changed):
                if ch in prov_paths:
                    matched_files.append(ch)
                elif prefix and (ch == prefix or ch.startswith(prefix + "/")):
                    matched_files.append(ch)
                elif not prefix and len(nodes_by_id) == 1:
                    matched_files.append(ch)

            if matched_files:
                api_hit = any(
                    API_FILE_RE.search(f) or bool(API_DIFF_LINE_RE.search(diff_hunks.get(f, "")))
                    for f in matched_files
                )
                src_touched = [f for f in matched_files if SOURCE_EXT_RE.search(f) and not TEST_FILE_RE.search(f)]
                test_touched = [f for f in matched_files if TEST_FILE_RE.search(f)]
                overlays = node.setdefault("overlays", {})
                status = "api-changed" if api_hit else "modified"
                overlays["diff"] = {
                    "status": status,
                    "summary": f"{len(matched_files)} file(s) changed: {', '.join(matched_files[:3])}",
                }
                findings: list[str] = []
                if api_hit:
                    findings.append("public API or interface signature changed")
                if src_touched and not test_touched:
                    findings.append("source modified without accompanying test changes")
                if findings:
                    overlays["risk"] = {"tier": "T2" if api_hit and not test_touched else "T1", "findings": findings}
            nodes.append(node)

        # Deduplicate resolved edges
        edges: list[dict[str, Any]] = []
        seen_edges: set[tuple[str, str, str]] = set()
        for src, dst, rel_kind, label in sorted(set(raw_edges)):
            if src not in nodes_by_id or dst not in nodes_by_id or src == dst:
                continue
            key = (src, dst, rel_kind)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            eid = f"swe:{src.split(':', 1)[1]}>{rel_kind}>{dst.split(':', 1)[1]}"
            edge_obj: dict[str, Any] = {"id": eid[:160], "source": src, "target": dst, "relation": rel_kind}
            if label:
                edge_obj["label"] = label
            edges.append(edge_obj)

        return {"lenses": ["swe"], "nodes": nodes, "edges": edges, "decisions": [], "warnings": warnings}

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        if not node_id.startswith("swe:"):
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
                content = _read_regular_text(disk, MAX_SWE_BYTES)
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
