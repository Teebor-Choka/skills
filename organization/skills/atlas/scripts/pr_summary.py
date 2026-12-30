#!/usr/bin/env python3
"""Compact GitHub PR diff summary generator for Canonical Atlas Graph IR v1 (Phase 6).

Standard library only (Python 3.11+). Emits a terse Markdown block with:
1. Summary table (lenses, changed nodes by status, highest risk tier, unresolved hinge decisions)
2. Compact Mermaid `flowchart TD` capped to `<=12` changed/high-risk nodes + immediate neighbors
   so GitHub PR descriptions stay readable without dumping full workspace graphs.

Usage:
    pr_summary.py --ir merged-ir.json [--max-nodes 12] [--out summary.md]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import atlas_ir  # noqa: E402

MAX_IR_BYTES = 10 * 1024 * 1024
RISK_RANK = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}
CHANGED_STATES = frozenset({"added", "modified", "removed", "replaced", "api-changed", "stale"})


def _read_ir_bounded(path: Path) -> dict[str, Any]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_IR_BYTES:
            raise ValueError("IR file must be a regular file under 10 MiB")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(MAX_IR_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_IR_BYTES:
        raise ValueError("IR file exceeds 10 MiB limit")
    doc = json.loads(raw.decode("utf-8"))
    errs = atlas_ir.validate_ir(doc)
    if errs:
        raise ValueError(f"invalid Atlas IR: {errs[0]}")
    return doc


def _mermaid_id(uri: str, idx: int) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", uri).strip("_")[:32]
    return f"n_{idx}_{slug or 'node'}"


def _mermaid_label(text: str) -> str:
    clean = atlas_ir.scrub_secrets(text)
    clean = clean.replace("%%", " ").replace("<!--", " ").replace("-->", " ")
    clean = re.sub(r"[\r\n\"<>`;|{}\[\]\\]+", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:56] or "node"


def render_pr_summary(doc: dict[str, Any], *, max_nodes: int = 12) -> str:
    """Render a compact, secret-scrubbed Markdown + Mermaid diff summary from validated Atlas IR."""
    cap = max(1, min(int(max_nodes), 20))
    ws = doc.get("workspace") or {}
    ws_name = _mermaid_label(str(ws.get("name") or "workspace"))
    lenses = list(doc.get("lenses") or [])
    nodes = [n for n in (doc.get("nodes") or []) if isinstance(n, dict)]
    edges = [e for e in (doc.get("edges") or []) if isinstance(e, dict)]
    decisions = [d for d in (doc.get("decisions") or []) if isinstance(d, dict)]

    by_id = {n["id"]: n for n in nodes if isinstance(n.get("id"), str)}
    diff_counts: dict[str, int] = {}
    highest_risk = "T0"
    hard_stops: list[str] = []
    priority_ids: list[str] = []

    for n in nodes:
        nid = n["id"]
        ov = n.get("overlays") or {}
        d_st = (ov.get("diff") or {}).get("status")
        if d_st in CHANGED_STATES:
            diff_counts[d_st] = diff_counts.get(d_st, 0) + 1
            priority_ids.append(nid)
        rk = ov.get("risk") or {}
        tier = rk.get("tier")
        if tier in RISK_RANK and RISK_RANK[tier] > RISK_RANK[highest_risk]:
            highest_risk = tier
        if rk.get("hard_stop"):
            hard_stops.append(nid)
        if tier in ("T2", "T3") and nid not in priority_ids:
            priority_ids.append(nid)

    open_hinges = [d for d in decisions if d.get("hinge") and d.get("status") in ("open", "proposed")]

    # Select up to `cap` nodes: changed/risky first, then immediate 1-hop neighbors, else top-layer nodes
    selected: list[str] = []
    for nid in priority_ids:
        if len(selected) >= cap:
            break
        if nid not in selected:
            selected.append(nid)

    if selected and len(selected) < cap:
        seed = set(selected)
        for e in edges:
            if len(selected) >= cap:
                break
            s, t = e.get("source"), e.get("target")
            if s in seed and t in by_id and t not in selected:
                selected.append(t)
            elif t in seed and s in by_id and s not in selected:
                selected.append(s)

    if not selected:
        for n in nodes[:cap]:
            selected.append(n["id"])

    selected_set = set(selected)
    omitted = max(0, len(nodes) - len(selected))

    safe_lenses = [x for x in lenses if isinstance(x, str) and atlas_ir.LENS_RE.match(x)]
    safe_stops = [_mermaid_label(h) for h in hard_stops[:3]]
    diff_str = ", ".join(f"{k}: {v}" for k, v in sorted(diff_counts.items())) or "no diff overlays"
    lines = [
        f"## Atlas Summary: {ws_name}",
        "",
        "| Signal | Value |",
        "| --- | --- |",
        f"| Lenses | `{', '.join(safe_lenses) or 'none'}` |",
        f"| Graph | {len(nodes)} nodes, {len(edges)} edges ({len(selected)} shown) |",
        f"| Diff changes | {diff_str} |",
        f"| Max risk tier | `{highest_risk}`" + (f" (HARD STOP: {', '.join(safe_stops)})" if safe_stops else "") + " |",
        f"| Open hinge decisions | {len(open_hinges)} |",
        "",
    ]

    if selected:
        lines.append("```mermaid")
        lines.append("flowchart TD")
        id_map = {nid: _mermaid_id(nid, i) for i, nid in enumerate(selected)}
        for nid in selected:
            n = by_id[nid]
            ov = n.get("overlays") or {}
            badges: list[str] = []
            d_st = (ov.get("diff") or {}).get("status")
            if d_st in CHANGED_STATES:
                badges.append(d_st)
            tier = (ov.get("risk") or {}).get("tier")
            if tier in ("T1", "T2", "T3"):
                badges.append(tier)
            tag = f" [{' '.join(badges)}]" if badges else ""
            lbl = _mermaid_label(f"{n.get('label') or nid}{tag}")
            lines.append(f'  {id_map[nid]}["{lbl}"]')

        emitted_edges = 0
        for e in edges:
            s, t = e.get("source"), e.get("target")
            if s in selected_set and t in selected_set:
                elbl = _mermaid_label(str(e.get("label") or e.get("relation") or ""))
                if elbl:
                    lines.append(f'  {id_map[s]} -->|"{elbl}"| {id_map[t]}')
                else:
                    lines.append(f"  {id_map[s]} --> {id_map[t]}")
                emitted_edges += 1
        # If no edges exist between selected nodes, show parent links inside selected set
        if emitted_edges == 0:
            for nid in selected:
                p = by_id[nid].get("parent")
                if p in selected_set:
                    lines.append(f"  {id_map[p]} --> {id_map[nid]}")
        lines.append("```")
        if omitted:
            lines.append(f"_{omitted} unchanged node(s) omitted; inspect full graph in `organization:status` `#/atlas`._")
        lines.append("")

    if open_hinges:
        lines.append("### Open hinge decisions")
        for d in open_hinges[:5]:
            lines.append(f"- `{d['id']}` ({d['status']}): {_mermaid_label(str(d.get('title') or ''))}")
        lines.append("")

    return atlas_ir.scrub_secrets("\n".join(lines).rstrip() + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a compact PR Markdown + Mermaid summary from Atlas Graph IR v1")
    parser.add_argument("--ir", type=Path, required=True, help="Validated Atlas IR JSON file")
    parser.add_argument("--max-nodes", type=int, default=12, help="Max nodes in Mermaid diagram (1..20, default 12)")
    parser.add_argument("--out", type=Path, default=None, help="Write Markdown summary to FILE instead of stdout")
    args = parser.parse_args(argv)
    try:
        doc = _read_ir_bounded(args.ir)
    except (OSError, ValueError) as exc:
        print(f"pr_summary: {exc}", file=sys.stderr)
        return 2
    md = render_pr_summary(doc, max_nodes=args.max_nodes)
    if args.out:
        if args.out.is_symlink():
            print(f"pr_summary: refusing symlink output path: {args.out}", file=sys.stderr)
            return 2
        args.out.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(args.out, flags, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fd = -1
                fh.write(md)
        finally:
            if fd >= 0:
                os.close(fd)
    else:
        sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
