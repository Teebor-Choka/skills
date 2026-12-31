#!/usr/bin/env python3
"""Groom Adapter for Atlas: the backlog snapshot as lens `backlog`.

Standard library only (Python 3.11+). Reads `snapshot.json` (schema `groom-snapshot/v1`, written by
the groom skill) from the workspace state directory and projects it into Canonical Atlas Graph IR v1:

- one node per snapshot node, all in lens `backlog`; ids are kept, so `parent` chains stay intact
- `kind` is the snapshot kind as a string; `layer` is the parent depth clamped to 0..3 and the true
  depth is the attribute `depth`
- flags, editability, mirror link, activity, refs and `closed` become `attributes` under fixed keys
- doc-to-item `serves` edges become the Atlas relation `governs` (doc governs item)
- provenance is repo-relative; all text is scrubbed and the fragment is validated with `atlas_ir`

The adapter never writes. A corrupt snapshot or an oversize projection raises, so the registry
records one `project-error` warning and every other lens renders unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402

LENS = "backlog"
SCHEMA_ID = "groom-snapshot/v1"
SNAPSHOT_FILE = "snapshot.json"
DEFAULT_STATE_DIR = ".agents/groom"
MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024
MAX_IR_BYTES = 10 * 1024 * 1024
LABEL_MAX, SUMMARY_MAX, ATTR_MAX = 120, 300, 300
RELATION_MAP = {"serves": "governs"}


def _clean(value: Any, limit: int) -> str:
    """Collapse whitespace, scrub credential shapes, then truncate (scrub first so no prefix of a secret survives)."""
    text = atlas_ir.scrub_secrets(" ".join(str(value or "").split()))
    return text[:limit]


def _state_dir(config: dict[str, Any]) -> tuple[str | None, str]:
    configured = config.get("groom_state_dir")
    if configured is None:
        return DEFAULT_STATE_DIR, ""
    if not isinstance(configured, str) or not atlas_ir.is_safe_relpath(configured):
        return None, "groom_state_dir must be a safe workspace-relative path"
    return configured.strip("/\\") or ".", ""


def _locate(workspace: Path, config: dict[str, Any]) -> tuple[Path | None, str]:
    """Return the snapshot path inside the workspace, or None with the reason it is unavailable."""
    state, reason = _state_dir(config)
    if state is None:
        return None, reason
    rel = f"{state}/{SNAPSHOT_FILE}" if state != "." else SNAPSHOT_FILE
    path = workspace / rel
    if path.is_symlink():
        return None, f"{rel} is a symlink; not read"
    if not path.is_file():
        return None, f"no {SNAPSHOT_FILE} in {state} (run the groom snapshot builder with --out-dir there)"
    if not path.resolve().is_relative_to(workspace.resolve()):
        return None, f"{rel} resolves outside the workspace; not read"
    return path, ""


def _read_json(path: Path, rel: str) -> Any:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{rel}: not a regular file")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(MAX_SNAPSHOT_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError(f"{rel}: exceeds the {MAX_SNAPSHOT_BYTES} byte input limit")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"{rel}: not valid JSON ({exc})") from None


def _check(snap: Any) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Check the snapshot graph and return (nodes by id, edges, parent depth by id); raise ValueError on corruption."""
    if not isinstance(snap, dict) or snap.get("schema") != SCHEMA_ID:
        raise ValueError(f"snapshot schema must be {SCHEMA_ID}")
    if not isinstance(snap.get("nodes"), list) or not isinstance(snap.get("edges"), list):
        raise ValueError("snapshot nodes and edges must be lists")

    by_id: dict[str, dict[str, Any]] = {}
    for idx, node in enumerate(snap["nodes"]):
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            raise ValueError(f"nodes[{idx}]: must be an object with a string id")
        nid = node["id"]
        if nid in by_id:
            raise ValueError(f"duplicate node id {nid} (a node cannot have two parents)")
        if not isinstance(node.get("kind"), str) or not node["kind"]:
            raise ValueError(f"node {nid}: kind must be a non-empty string")
        if node.get("parent") is not None and not isinstance(node["parent"], str):
            raise ValueError(f"node {nid}: parent must be one id or null")
        flags = node.get("flags") or []
        if not isinstance(flags, list) or any(
            not isinstance(f, dict) or not isinstance(f.get("name"), str) or not isinstance(f.get("evidence"), str)
            for f in flags
        ):
            raise ValueError(f"node {nid}: flags must be a list of {{name, evidence}}")
        refs = node.get("refs") or {}
        if not isinstance(refs, dict) or any(
            not isinstance(refs.get(k) or [], list) or any(not isinstance(r, str) for r in refs.get(k) or [])
            for k in ("verified", "unverified")
        ):
            raise ValueError(f"node {nid}: refs must hold string lists verified and unverified")
        by_id[nid] = node

    for nid, node in by_id.items():
        if node.get("parent") is not None and node["parent"] not in by_id:
            raise ValueError(f"node {nid}: parent {node['parent']} is not in the snapshot")

    depth: dict[str, int] = {}
    for start in sorted(by_id):
        chain: list[str] = []
        cur: str | None = start
        while cur is not None and cur not in depth:
            if cur in chain:
                raise ValueError(f"parent cycle among nodes {', '.join(sorted(chain[chain.index(cur):]))}")
            chain.append(cur)
            cur = by_id[cur].get("parent")
        base = -1 if cur is None else depth[cur]
        for offset, nid in enumerate(reversed(chain), start=1):
            depth[nid] = base + offset

    edges = snap["edges"]
    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            raise ValueError(f"edges[{idx}]: must be an object")
        if edge.get("relation") not in RELATION_MAP:
            raise ValueError(f"edges[{idx}]: relation {edge.get('relation')!r} has no Atlas mapping")
        for end in ("from", "to"):
            if edge.get(end) not in by_id:
                raise ValueError(f"edges[{idx}]: {end} {edge.get(end)!r} is not in the snapshot")
    return by_id, edges, depth


def _provenance(node: dict[str, Any], snapshot_rel: str) -> list[dict[str, str]]:
    prov = [{"path": snapshot_rel}]
    if node["kind"] == "doc":
        # doc:<repo>/<path>: the part after the repo name is repo-relative
        doc_path = node["id"].split(":", 1)[1].partition("/")[2]
        if atlas_ir.is_safe_relpath(doc_path):
            prov.append({"path": doc_path})
    return prov


def _attributes(node: dict[str, Any], depth: int) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "editable": bool(node.get("editable")),
        "depth": depth,
    }
    if node.get("source"):
        attrs["source"] = _clean(node["source"], ATTR_MAX)
    if node.get("mirror_of"):
        attrs["mirror_of"] = _clean(node["mirror_of"], ATTR_MAX)
    if node.get("activity"):
        attrs["activity"] = _clean(node["activity"], ATTR_MAX)
    if node.get("closed") is True:
        attrs["closed"] = True
    flags = sorted(node.get("flags") or [], key=lambda f: (f["name"], f["evidence"]))
    if flags:
        attrs["flags"] = [_clean(f["name"], ATTR_MAX) for f in flags]
        attrs["flag_evidence"] = [_clean(f"{f['name']}: {f['evidence']}", ATTR_MAX) for f in flags]
    refs = node.get("refs") or {}
    for key in ("verified", "unverified"):
        if refs.get(key):
            attrs[f"refs_{key}"] = [_clean(r, ATTR_MAX) for r in refs[key]]
    return attrs


def _ir_node(node: dict[str, Any], depth: int, snapshot_rel: str) -> dict[str, Any]:
    nid = node["id"]
    out: dict[str, Any] = {
        "id": nid,
        "lens": LENS,
        "kind": _clean(node["kind"], 48),
        "label": _clean(node.get("title"), LABEL_MAX) or _clean(nid, LABEL_MAX),
        "summary": _clean(node.get("description"), SUMMARY_MAX) or _clean(f"{node['kind']} {nid}", SUMMARY_MAX),
        "layer": min(depth, 3),
        "attributes": _attributes(node, depth),
        "provenance": _provenance(node, snapshot_rel),
    }
    if node.get("parent"):
        out["parent"] = node["parent"]
    return out


def _ir_edge(edge: dict[str, Any]) -> dict[str, Any]:
    # ids are capped at 160 chars and snapshot ids at 240, so the edge id is a digest of its ends
    digest = hashlib.sha1(f"{edge['from']}\n{edge['to']}".encode("utf-8")).hexdigest()[:16]
    return {
        "id": f"{LENS}:edge/{digest}",
        "source": edge["from"],
        "target": edge["to"],
        "relation": RELATION_MAP[edge["relation"]],
    }


class GroomAdapter:
    name = LENS

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        path, reason = _locate(workspace, config)
        if path is None:
            return ap.DiscoverResult(available=False, reason=reason)
        return ap.DiscoverResult(available=True, sources=[path.relative_to(workspace).as_posix()])

    def _load(self, workspace: Path, config: dict[str, Any]) -> tuple[str, Any]:
        path, reason = _locate(workspace, config)
        if path is None:
            raise FileNotFoundError(reason)
        rel = path.relative_to(workspace).as_posix()
        return rel, _read_json(path, rel)

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        rel, snap = self._load(workspace, config)
        by_id, edges, depth = _check(snap)
        frag = {
            "lenses": [LENS],
            "nodes": [_ir_node(by_id[i], depth[i], rel) for i in sorted(by_id)],
            "edges": sorted((_ir_edge(e) for e in edges), key=lambda e: e["id"]),
            "decisions": [],
            "warnings": [],
        }
        errs = atlas_ir.validate_ir(
            {"schema_version": atlas_ir.SCHEMA_VERSION, "workspace": {"name": "backlog"}, **frag}
        )
        if errs:
            raise ValueError(atlas_ir.scrub_secrets(f"projected IR is invalid ({len(errs)} errors), first: {errs[0]}"))
        size = len(json.dumps(frag, separators=(",", ":")).encode("utf-8"))
        if size > MAX_IR_BYTES:
            raise ValueError(f"projected IR is {size} bytes, over the {MAX_IR_BYTES} byte limit; nothing written")
        return frag

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        path, _ = _locate(workspace, config)
        if path is None:
            return None
        rel = path.relative_to(workspace).as_posix()
        by_id, edges, _depth = _check(_read_json(path, rel))
        node = by_id.get(node_id)
        if node is None:
            return None
        lines = [_clean(node.get("title"), 200) or node_id]
        if node.get("description"):
            lines.append(atlas_ir.scrub_secrets(node["description"]))
        lines += [atlas_ir.scrub_secrets(f"flag {f['name']}: {f['evidence']}") for f in node.get("flags") or []]
        neighbors = {n["id"] for n in by_id.values() if n.get("parent") == node_id}
        if node.get("parent"):
            neighbors.add(node["parent"])
        for e in edges:
            if node_id in (e["from"], e["to"]):
                neighbors.update((e["from"], e["to"]))
        neighbors.discard(node_id)
        return ap.ContextSlice(
            node_id=node_id,
            adapter=self.name,
            summary="\n".join(lines),
            provenance=_provenance(node, rel),
            neighbors=sorted(neighbors),
        ).sanitized()
