#!/usr/bin/env python3
"""Canonical Atlas Graph IR v1: validation, URI checking, secret scrubbing, and fragment merging.

Standard library only (Python 3.11+). Enforces structural invariants that JSON Schema alone cannot
check: acyclic parent containment, resolved edge/decision targets, repo-relative provenance paths,
disallowed URI schemes, and credential-pattern rejection.

Usage:
    atlas_ir.py --validate FILE.json [--json]
    atlas_ir.py --merge FRAG1.json FRAG2.json ... [--workspace NAME] [--out FILE.json]
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

URI_RE = re.compile(r"^[a-z][a-z0-9+.-]*:[^\s]+$")
LENS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
DISALLOWED_SCHEMES = frozenset({"javascript", "data", "vbscript", "file"})

VALID_RELATIONS = frozenset({"depends_on", "flows_to", "governs", "remembers", "contradicts"})
VALID_DIFF_STATES = frozenset({"added", "modified", "removed", "replaced", "api-changed", "stale", "unchanged"})
VALID_LIVE_STATES = frozenset({"idle", "queued", "running", "waiting-gate", "done", "blocked", "failed", "escalated"})
VALID_RISK_TIERS = frozenset({"T0", "T1", "T2", "T3"})
VALID_DECISION_STATES = frozenset({"open", "proposed", "accepted", "superseded"})

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("bearer-token", re.compile(r"(?i)\bAuthorization\s*:\s*Bearer\s+[A-Za-z0-9._~+/=-]{16,}")),
)


class IRError(Exception):
    """Validation or merge error."""


def is_valid_uri(value: Any) -> bool:
    if not isinstance(value, str) or not (3 <= len(value) <= 240) or not URI_RE.match(value):
        return False
    scheme = value.split(":", 1)[0].lower()
    return scheme not in DISALLOWED_SCHEMES


def is_safe_relpath(path: Any) -> bool:
    if not isinstance(path, str) or not path or len(path) > 300:
        return False
    if path.startswith("/") or path.startswith("\\") or "\x00" in path:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", path):
        return False
    parts = re.split(r"[\\/]", path)
    return ".." not in parts


def find_secret_kinds(text: str) -> list[str]:
    """Return matched secret pattern labels (never returning the secret text itself)."""
    hits: list[str] = []
    for kind, rx in SECRET_PATTERNS:
        if rx.search(text):
            hits.append(kind)
    return hits


def scrub_secrets(text: str) -> str:
    """Replace credential-shaped substrings with typed redaction markers."""
    out = text
    for kind, rx in SECRET_PATTERNS:
        out = rx.sub(f"[REDACTED:{kind}]", out)
    return out


def _scan_secrets_obj(obj: Any, loc: str, errors: list[str]) -> None:
    if isinstance(obj, str):
        for kind in find_secret_kinds(obj):
            errors.append(f"{loc}: secret pattern detected ({kind})")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _scan_secrets_obj(v, f"{loc}.{k}", errors)
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            _scan_secrets_obj(v, f"{loc}[{idx}]", errors)


def _validate_provenance(items: Any, loc: str, errors: list[str]) -> None:
    if not isinstance(items, list):
        errors.append(f"{loc}: provenance must be a list")
        return
    for idx, ref in enumerate(items):
        p = f"{loc}[{idx}]"
        if not isinstance(ref, dict):
            errors.append(f"{p}: provenance entry must be an object")
            continue
        if not is_safe_relpath(ref.get("path")):
            errors.append(f"{p}.path: must be a safe repo-relative path")
        for key in ("start_line", "end_line"):
            if key in ref:
                val = ref[key]
                if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                    errors.append(f"{p}.{key}: must be a positive integer")
        if (
            isinstance(ref.get("start_line"), int)
            and isinstance(ref.get("end_line"), int)
            and ref["end_line"] < ref["start_line"]
        ):
            errors.append(f"{p}: end_line must be >= start_line")
        if "commit" in ref:
            if not isinstance(ref["commit"], str) or not COMMIT_RE.match(ref["commit"]):
                errors.append(f"{p}.commit: must be a 7-40 hex commit SHA")


def _validate_overlays(ov: Any, loc: str, errors: list[str], allow_live_memory: bool = True) -> None:
    if not isinstance(ov, dict):
        errors.append(f"{loc}: overlays must be an object")
        return
    allowed = {"diff", "risk"} | ({"live", "memory"} if allow_live_memory else set())
    unknown = sorted(set(ov) - allowed)
    if unknown:
        errors.append(f"{loc}: unknown overlay keys {unknown}")

    if "diff" in ov:
        d = ov["diff"]
        if not isinstance(d, dict) or d.get("status") not in VALID_DIFF_STATES:
            errors.append(f"{loc}.diff.status: invalid diff state")
    if "live" in ov and allow_live_memory:
        lv = ov["live"]
        if not isinstance(lv, dict) or lv.get("state") not in VALID_LIVE_STATES:
            errors.append(f"{loc}.live.state: invalid live state")
        elif "cost_usd" in lv:
            cost = lv["cost_usd"]
            if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost < 0:
                errors.append(f"{loc}.live.cost_usd: must be a non-negative number")
    if "risk" in ov:
        rk = ov["risk"]
        if not isinstance(rk, dict):
            errors.append(f"{loc}.risk: must be an object")
        elif "tier" in rk and rk["tier"] not in VALID_RISK_TIERS:
            errors.append(f"{loc}.risk.tier: must be one of T0..T3")
    if "memory" in ov and allow_live_memory:
        mm = ov["memory"]
        if not isinstance(mm, dict):
            errors.append(f"{loc}.memory: must be an object")
        elif "refs" in mm:
            if not isinstance(mm["refs"], list) or any(not is_valid_uri(r) for r in mm["refs"]):
                errors.append(f"{loc}.memory.refs: every ref must be a valid canonical URI")


def validate_ir(doc: Any, *, allow_dangling_cross_refs: bool = False) -> list[str]:
    """Validate an Atlas Graph IR document and return a list of error strings (empty means valid)."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["root: IR document must be a JSON object"]

    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version: expected {SCHEMA_VERSION}, got {doc.get('schema_version')!r}")

    ws = doc.get("workspace")
    if not isinstance(ws, dict) or not isinstance(ws.get("name"), str) or not ws["name"].strip():
        errors.append("workspace.name: required non-empty string")

    lenses = doc.get("lenses")
    if not isinstance(lenses, list) or any(not isinstance(x, str) or not LENS_RE.match(x) for x in lenses):
        errors.append("lenses: must be a list of lowercase lens identifiers")
    elif len(set(lenses)) != len(lenses):
        errors.append("lenses: duplicate lens names")

    nodes = doc.get("nodes")
    edges = doc.get("edges")
    decisions = doc.get("decisions", [])
    memory = doc.get("memory", [])

    if not isinstance(nodes, list):
        errors.append("nodes: must be a list")
        nodes = []
    if not isinstance(edges, list):
        errors.append("edges: must be a list")
        edges = []
    if not isinstance(decisions, list):
        errors.append("decisions: must be a list")
        decisions = []
    if not isinstance(memory, list):
        errors.append("memory: must be a list")
        memory = []

    node_ids: dict[str, dict[str, Any]] = {}
    for idx, n in enumerate(nodes):
        loc = f"nodes[{idx}]"
        if not isinstance(n, dict):
            errors.append(f"{loc}: must be an object")
            continue
        nid = n.get("id")
        if not is_valid_uri(nid):
            errors.append(f"{loc}.id: invalid canonical URI {nid!r}")
            continue
        if nid in node_ids:
            errors.append(f"{loc}.id: duplicate node id {nid!r}")
            continue
        node_ids[nid] = n

        lens = n.get("lens")
        if not isinstance(lens, str) or not LENS_RE.match(lens):
            errors.append(f"{loc}.lens: invalid lens name {lens!r}")
        for req_str, max_len in (("kind", 48), ("label", 120), ("summary", 300)):
            val = n.get(req_str)
            if not isinstance(val, str) or not val.strip() or len(val) > max_len:
                errors.append(f"{loc}.{req_str}: required string (1..{max_len} chars)")
        if "layer" in n:
            layer = n["layer"]
            if not isinstance(layer, int) or isinstance(layer, bool) or not (0 <= layer <= 3):
                errors.append(f"{loc}.layer: must be integer 0..3")
        if "parent" in n and n["parent"] is not None:
            if not is_valid_uri(n["parent"]):
                errors.append(f"{loc}.parent: invalid canonical URI {n['parent']!r}")
        if "provenance" in n:
            _validate_provenance(n["provenance"], f"{loc}.provenance", errors)
        if "overlays" in n:
            _validate_overlays(n["overlays"], f"{loc}.overlays", errors, allow_live_memory=True)

    # Parent existence and acyclicity check
    for nid, n in node_ids.items():
        parent = n.get("parent")
        if parent is None:
            continue
        if parent not in node_ids:
            if not allow_dangling_cross_refs:
                errors.append(f"node {nid!r}: parent {parent!r} does not exist")
            continue
        seen = {nid}
        cur = parent
        while cur is not None:
            if cur in seen:
                errors.append(f"node {nid!r}: parent containment cycle involving {cur!r}")
                break
            seen.add(cur)
            cur_node = node_ids.get(cur)
            cur = cur_node.get("parent") if cur_node else None

    # Edges
    seen_edge_ids: set[str] = set()
    for idx, e in enumerate(edges):
        loc = f"edges[{idx}]"
        if not isinstance(e, dict):
            errors.append(f"{loc}: must be an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not eid.strip() or len(eid) > 160:
            errors.append(f"{loc}.id: required non-empty string")
        elif eid in seen_edge_ids:
            errors.append(f"{loc}.id: duplicate edge id {eid!r}")
        else:
            seen_edge_ids.add(eid)

        src, dst = e.get("source"), e.get("target")
        if not is_valid_uri(src):
            errors.append(f"{loc}.source: invalid URI {src!r}")
        elif not allow_dangling_cross_refs and src not in node_ids:
            errors.append(f"{loc}.source: unknown node {src!r}")
        if not is_valid_uri(dst):
            errors.append(f"{loc}.target: invalid URI {dst!r}")
        elif not allow_dangling_cross_refs and dst not in node_ids:
            errors.append(f"{loc}.target: unknown node {dst!r}")
        if e.get("relation") not in VALID_RELATIONS:
            errors.append(f"{loc}.relation: must be one of {sorted(VALID_RELATIONS)}")
        if "provenance" in e:
            _validate_provenance(e["provenance"], f"{loc}.provenance", errors)
        if "overlays" in e:
            _validate_overlays(e["overlays"], f"{loc}.overlays", errors, allow_live_memory=False)

    # Decisions
    seen_dec_ids: set[str] = set()
    for idx, d in enumerate(decisions):
        loc = f"decisions[{idx}]"
        if not isinstance(d, dict):
            errors.append(f"{loc}: must be an object")
            continue
        did = d.get("id")
        if not is_valid_uri(did):
            errors.append(f"{loc}.id: invalid URI {did!r}")
        elif did in seen_dec_ids:
            errors.append(f"{loc}.id: duplicate decision id {did!r}")
        else:
            seen_dec_ids.add(did)
        if d.get("status") not in VALID_DECISION_STATES:
            errors.append(f"{loc}.status: must be one of {sorted(VALID_DECISION_STATES)}")
        for req_str, max_len in (("title", 160), ("summary", 400)):
            val = d.get(req_str)
            if not isinstance(val, str) or not val.strip() or len(val) > max_len:
                errors.append(f"{loc}.{req_str}: required string (1..{max_len} chars)")
        governs = d.get("governs")
        if not isinstance(governs, list):
            errors.append(f"{loc}.governs: must be a list of node URIs")
        else:
            for g in governs:
                if not is_valid_uri(g):
                    errors.append(f"{loc}.governs: invalid URI {g!r}")
                elif not allow_dangling_cross_refs and g not in node_ids:
                    errors.append(f"{loc}.governs: unknown node {g!r}")
        if "provenance" in d:
            _validate_provenance(d["provenance"], f"{loc}.provenance", errors)

    # Memory entries
    seen_mem_ids: set[str] = set()
    for idx, m in enumerate(memory):
        loc = f"memory[{idx}]"
        if not isinstance(m, dict):
            errors.append(f"{loc}: must be an object")
            continue
        mid = m.get("id")
        if not is_valid_uri(mid):
            errors.append(f"{loc}.id: invalid URI {mid!r}")
        elif mid in seen_mem_ids:
            errors.append(f"{loc}.id: duplicate memory id {mid!r}")
        else:
            seen_mem_ids.add(mid)
        if m.get("source_kind") != "memory":
            errors.append(f"{loc}.source_kind: must be 'memory'")
        for req_str, max_len in (("provider", 64), ("title", 160), ("summary", 500)):
            val = m.get(req_str)
            if not isinstance(val, str) or not val.strip() or len(val) > max_len:
                errors.append(f"{loc}.{req_str}: required string (1..{max_len} chars)")
        links = m.get("links")
        if not isinstance(links, list) or any(not is_valid_uri(x) for x in links):
            errors.append(f"{loc}.links: must be a list of valid URIs")

    # Secret-pattern backstop across the entire serialized document
    _scan_secrets_obj(doc, "root", errors)
    return errors


def _merge_node_overlays(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(existing)
    for k, v in incoming.items():
        if k in merged and isinstance(merged[k], dict) and isinstance(v, dict):
            merged[k].update(copy.deepcopy(v))
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def merge_fragments(
    fragments: list[dict[str, Any]],
    *,
    workspace_name: str,
    baseline: str | None = None,
    head: str | None = None,
) -> dict[str, Any]:
    """Deterministically compose multiple adapter IR fragments by canonical URI.

    Deduplicates nodes by id (merging overlays), stitches cross-adapter edges when both endpoints
    exist, turns dangling cross-adapter links into warnings rather than crashing, and sorts all
    collections canonically so output bytes are reproducible.
    """
    lenses: set[str] = set()
    nodes_by_id: dict[str, dict[str, Any]] = {}
    raw_edges: list[dict[str, Any]] = []
    decisions_by_id: dict[str, dict[str, Any]] = {}
    memory_by_id: dict[str, dict[str, Any]] = {}
    warnings: list[dict[str, str]] = []

    for frag in fragments:
        if not isinstance(frag, dict):
            warnings.append({"source": "merge", "code": "invalid-fragment", "message": "ignored non-object fragment"})
            continue
        for lens in frag.get("lenses", []):
            if isinstance(lens, str) and LENS_RE.match(lens):
                lenses.add(lens)
        for w in frag.get("warnings", []):
            if isinstance(w, dict) and all(isinstance(w.get(k), str) for k in ("source", "code", "message")):
                warnings.append({"source": w["source"], "code": w["code"], "message": w["message"]})

        for n in frag.get("nodes", []):
            if not isinstance(n, dict) or not is_valid_uri(n.get("id")):
                continue
            nid = n["id"]
            if nid not in nodes_by_id:
                nodes_by_id[nid] = copy.deepcopy(n)
            else:
                cur = nodes_by_id[nid]
                if "overlays" in n:
                    cur["overlays"] = _merge_node_overlays(cur.get("overlays", {}), n["overlays"])
                if "provenance" in n:
                    existing_prov = cur.setdefault("provenance", [])
                    for ref in n["provenance"]:
                        if ref not in existing_prov:
                            existing_prov.append(copy.deepcopy(ref))
                if cur.get("lens") != n.get("lens"):
                    warnings.append({
                        "source": "merge",
                        "code": "node-lens-overlap",
                        "message": f"node {nid} emitted by lenses {cur.get('lens')} and {n.get('lens')}; merged overlays",
                    })

        raw_edges.extend(copy.deepcopy(e) for e in frag.get("edges", []) if isinstance(e, dict))

        for d in frag.get("decisions", []):
            if isinstance(d, dict) and is_valid_uri(d.get("id")):
                decisions_by_id[d["id"]] = copy.deepcopy(d)

        for m in frag.get("memory", []):
            if isinstance(m, dict) and is_valid_uri(m.get("id")):
                memory_by_id[m["id"]] = copy.deepcopy(m)

    # Stitch edges and drop/warn on unresolved cross-adapter targets
    edges_by_id: dict[str, dict[str, Any]] = {}
    for e in raw_edges:
        eid, src, dst = e.get("id"), e.get("source"), e.get("target")
        if not isinstance(eid, str) or not eid:
            continue
        if src not in nodes_by_id or dst not in nodes_by_id:
            warnings.append({
                "source": "merge",
                "code": "dangling-edge",
                "message": f"dropped edge {eid!r} ({src!r} -> {dst!r}): endpoint not in merged graph",
            })
            continue
        edges_by_id[eid] = e

    # Filter decision governs targets cleanly with warnings
    for did, d in decisions_by_id.items():
        kept: list[str] = []
        for target in d.get("governs", []):
            if target in nodes_by_id:
                kept.append(target)
            else:
                warnings.append({
                    "source": "merge",
                    "code": "dangling-decision-target",
                    "message": f"decision {did!r} references absent node {target!r}",
                })
        d["governs"] = sorted(set(kept))

    # Attach memory summary overlays onto linked nodes
    for mid, m in sorted(memory_by_id.items()):
        for target in m.get("links", []):
            node = nodes_by_id.get(target)
            if node is None:
                continue
            ov = node.setdefault("overlays", {})
            mem_ov = ov.setdefault("memory", {"count": 0, "conflict": False, "stale": False, "refs": []})
            refs = mem_ov.setdefault("refs", [])
            if mid not in refs:
                refs.append(mid)
            mem_ov["count"] = len(refs)
            if m.get("conflict"):
                mem_ov["conflict"] = True
            if m.get("stale"):
                mem_ov["stale"] = True

    sorted_nodes = sorted(nodes_by_id.values(), key=lambda x: (x.get("layer", 0), x["id"]))
    sorted_edges = sorted(edges_by_id.values(), key=lambda x: (x["source"], x["target"], x["id"]))
    sorted_decisions = sorted(decisions_by_id.values(), key=lambda x: x["id"])
    sorted_memory = sorted(memory_by_id.values(), key=lambda x: x["id"])
    sorted_warnings = sorted(warnings, key=lambda x: (x["source"], x["code"], x["message"]))

    return {
        "schema_version": SCHEMA_VERSION,
        "workspace": {"name": workspace_name, "baseline": baseline, "head": head},
        "lenses": sorted(lenses),
        "nodes": sorted_nodes,
        "edges": sorted_edges,
        "decisions": sorted_decisions,
        "memory": sorted_memory,
        "warnings": sorted_warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or merge Canonical Atlas Graph IR v1 JSON files")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--validate", type=Path, help="Validate one IR JSON file")
    group.add_argument("--merge", nargs="+", type=Path, help="Merge two or more IR fragment JSON files")
    parser.add_argument("--workspace", default="workspace", help="Workspace name for --merge")
    parser.add_argument("--baseline", default=None, help="Baseline ref for --merge")
    parser.add_argument("--head", default=None, help="Head ref for --merge")
    parser.add_argument("--out", type=Path, default=None, help="Write merged JSON to FILE instead of stdout")
    parser.add_argument("--json", action="store_true", help="Emit JSON result on --validate")
    args = parser.parse_args(argv)

    if args.validate:
        try:
            doc = json.loads(args.validate.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"atlas_ir: unreadable {args.validate}: {exc}", file=sys.stderr)
            return 2
        errs = validate_ir(doc)
        if args.json:
            print(json.dumps({"ok": not errs, "errors": errs}, indent=2))
        else:
            for err in errs:
                print(f"ERROR: {err}", file=sys.stderr)
        return 0 if not errs else 1

    frags: list[dict[str, Any]] = []
    for path in args.merge:
        try:
            frags.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            print(f"atlas_ir: unreadable fragment {path}: {exc}", file=sys.stderr)
            return 2
    merged = merge_fragments(frags, workspace_name=args.workspace, baseline=args.baseline, head=args.head)
    errs = validate_ir(merged)
    if errs:
        for err in errs:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    out_text = json.dumps(merged, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.write_text(out_text, encoding="utf-8")
    else:
        sys.stdout.write(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
