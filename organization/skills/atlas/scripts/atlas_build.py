#!/usr/bin/env python3
"""Per-launch CLI that projects all available Atlas adapters into Canonical Graph IR v1.

Usage:
    atlas_build.py [--workspace DIR] [--baseline REF] [--out FILE] [--render] [--json]
                   [--tofu-plan FILE] [--ledger FILE]...
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402
import ir_to_d2  # noqa: E402
import pr_summary  # noqa: E402
import render_view  # noqa: E402
from adapters.design_adapter import DesignAdapter  # noqa: E402
from adapters.groom_adapter import GroomAdapter  # noqa: E402
from adapters.infra_adapter import InfraAdapter  # noqa: E402
from adapters.ows_adapter import OWSAdapter  # noqa: E402
from adapters.swe_adapter import SWEAdapter  # noqa: E402


def default_registry() -> ap.AdapterRegistry:
    reg = ap.AdapterRegistry()
    reg.register(OWSAdapter())
    reg.register(InfraAdapter())
    reg.register(SWEAdapter())
    reg.register(DesignAdapter())
    reg.register(GroomAdapter())
    return reg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Canonical Atlas Graph IR v1 from workspace adapters")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(), help="Workspace directory (default: cwd)")
    parser.add_argument("--baseline", default=None, help="Git baseline ref for diff overlays")
    parser.add_argument("--tofu-plan", default=None, help="Optional tofu plan -json file for Infra adapter")
    parser.add_argument("--codebase-graph", default=None, help="Optional codebase-memory-mcp JSON export for SWE adapter")
    parser.add_argument("--ledger", action="append", default=[], help="Optional OWS ledger file (repeatable)")
    parser.add_argument("--only", action="append", default=None, help="Restrict to named lens(es)")
    parser.add_argument("--out", type=Path, default=None, help="Write merged IR JSON to FILE")
    parser.add_argument("--render", action="store_true", help="Also render a randomized per-repo/branch /tmp HTML view")
    parser.add_argument("--backend", choices=["d2", "d2-clean", "svg", "mermaid"], default=None, help="HTML viewer backend for --render")
    parser.add_argument(
        "--export-docs",
        nargs="?",
        const="docs/diagrams",
        default=None,
        help="Export D2 diagram to docs directory (default: docs/diagrams)",
    )
    parser.add_argument("--name", default=None, help="Diagram slug/name for --export-docs (default: 'atlas')")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing curated docs diagram")
    parser.add_argument("--pr-summary", action="store_true", help="Emit compact Markdown + Mermaid PR diff summary")
    parser.add_argument("--max-nodes", type=int, default=12, help="Max nodes in --pr-summary Mermaid graph (default 12)")
    parser.add_argument("--slug", default="atlas", help="Slug for --render HTML filename")
    parser.add_argument("--json", action="store_true", help="Emit merged IR JSON to stdout")
    args = parser.parse_args(argv)

    workspace = args.workspace.resolve()
    if not workspace.is_dir():
        print(f"atlas_build: workspace not found: {workspace}", file=sys.stderr)
        return 2

    cfg: dict[str, Any] = {"ledgers": list(args.ledger)}
    if args.tofu_plan:
        cfg["tofu_plan"] = args.tofu_plan
    if args.codebase_graph:
        cfg["codebase_graph"] = args.codebase_graph

    reg = default_registry()
    merged = reg.project_all(workspace, baseline=args.baseline, config=cfg, only=args.only)
    errs = atlas_ir.validate_ir(merged)
    if errs:
        for err in errs:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if args.export_docs is not None:
        docs_p = Path(args.export_docs)
        docs_dir = docs_p if docs_p.is_absolute() else (workspace / docs_p)
        export_slug = args.name or args.slug or "atlas"
        try:
            gen_f, cur_f = ir_to_d2.export_docs(
                merged, docs_dir, slug=export_slug, overwrite=args.overwrite
            )
            print(f"atlas_build: exported docs diagram to {gen_f} and {cur_f}")
        except Exception as exc:
            print(f"atlas_build: export-docs failed: {exc}", file=sys.stderr)
            return 2

    if args.pr_summary:
        sys.stdout.write(pr_summary.render_pr_summary(merged, max_nodes=args.max_nodes))
    elif args.render:
        if not merged["nodes"]:
            print("atlas_build: no nodes discovered to render", file=sys.stderr)
            return 1
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            tmp_ir = Path(fh.name)
            json.dump(merged, fh)
        try:
            render_args = ["--ir", str(tmp_ir), "--slug", args.slug]
            if args.backend:
                render_args.extend(["--backend", args.backend])
            rc = render_view.main(render_args)
            if rc != 0:
                return rc
        finally:
            tmp_ir.unlink(missing_ok=True)
    elif args.json or (not args.out and args.export_docs is None):
        sys.stdout.write(json.dumps(merged, indent=2, sort_keys=True) + "\n")
    else:
        print(
            f"atlas_build: {len(merged['nodes'])} nodes, {len(merged['edges'])} edges, "
            f"lenses={merged['lenses']}, warnings={len(merged['warnings'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
