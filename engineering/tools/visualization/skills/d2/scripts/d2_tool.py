#!/usr/bin/env python3
"""Standalone CLI entrypoint for visualization:d2.

Exposes subcommands for validation, formatting, rendering (SVG/HTML), and checking
D2 diagram files.

Standard library Python 3.13+ only. Zero third-party dependencies.
Normative contract: engineering/tools/visualization/skills/d2/references/contracts.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

try:
    from engineering.tools.visualization.skills.d2.scripts.d2_cli import (
        CompileError,
        CompileOptions,
        CompileTimeoutError,
        D2Error,
        D2Unavailable,
        FormatResult,
        SafetyError,
        ValidationResult,
        atomic_write,
        compile_boards,
        fmt_d2,
        resolve_d2,
        scan_d2_tree,
        validate_d2,
    )
    from engineering.tools.visualization.skills.d2.scripts.d2_viewer import (
        ViewerError,
        render_viewer_html,
        sanitize_d2_svg,
        write_html_atomic,
    )
except ImportError:
    _script_dir = Path(__file__).resolve().parent
    if str(_script_dir) not in sys.path:
        sys.path.insert(0, str(_script_dir))
    from d2_cli import (
        CompileError,
        CompileOptions,
        CompileTimeoutError,
        D2Error,
        D2Unavailable,
        FormatResult,
        SafetyError,
        ValidationResult,
        atomic_write,
        compile_boards,
        fmt_d2,
        resolve_d2,
        scan_d2_tree,
        validate_d2,
    )
    from d2_viewer import (
        ViewerError,
        render_viewer_html,
        sanitize_d2_svg,
        write_html_atomic,
    )

EXIT_OK = 0
EXIT_ERROR = 1  # validation error, unformatted .d2 under --check, compile failure
EXIT_SAFETY = 2  # safety violation or invalid command line usage
EXIT_UNAVAILABLE = 3  # d2 binary unavailable (skipped-no-d2)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SYSTEM_SYMLINKS = {Path("/tmp"), Path("/var")}


def _validate_slug(slug: str) -> str:
    if not _SLUG_RE.match(slug) or ".." in slug:
        raise SafetyError(
            f"Invalid slug '{slug}': must match ^[a-z0-9][a-z0-9._-]{{0,63}}$ without path traversal"
        )
    return slug


def _check_symlink(path: Path | str, description: str = "output path") -> Path:
    """Validate that path and every existing parent component are not symlinks."""
    p = Path(os.path.abspath(path))
    if p.is_symlink() and p not in _SYSTEM_SYMLINKS:
        raise SafetyError(f"Refusing to write to symlink: {description} '{p}' is a symlink")
    for parent in p.parents:
        if parent.is_symlink() and parent not in _SYSTEM_SYMLINKS:
            raise SafetyError(f"Refusing to write into symlink directory component: '{parent}'")
    return p


class ToolArgumentParser(argparse.ArgumentParser):
    """Custom argument parser exiting with status 2 on syntax or usage errors."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        sys.stderr.write(f"error: {message}\n")
        sys.exit(EXIT_SAFETY)


def _resolve_target(file_arg: str, workspace_arg: str | None) -> tuple[Path, Path]:
    raw_path = Path(file_arg)
    if workspace_arg:
        workspace_root = Path(workspace_arg).resolve()
    else:
        workspace_root = raw_path.parent.resolve() if raw_path.is_file() else Path.cwd().resolve()

    target_p = raw_path if raw_path.is_absolute() else (workspace_root / raw_path)
    if not target_p.exists():
        sys.stderr.write(f"safety error: File '{file_arg}' does not exist\n")
        sys.exit(EXIT_SAFETY)
    return target_p.resolve(), workspace_root


def _handle_validate(args: argparse.Namespace) -> int:
    target_p, workspace_root = _resolve_target(args.file, args.workspace)

    try:
        scan_d2_tree(target_p, workspace_root, allow_remote_icons=False)
    except SafetyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY

    try:
        res = validate_d2(target_p, workspace_root)
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE

    if not res.ok:
        if args.json:
            print(json.dumps({"ok": False, "file": str(target_p), "errors": res.errors, "code": EXIT_ERROR}))
        else:
            for err in res.errors:
                sys.stderr.write(f"validation error: {err}\n")
        return EXIT_ERROR

    if args.json:
        print(json.dumps({"ok": True, "file": str(target_p), "errors": []}))
    else:
        print(f"OK: {target_p}")
    return EXIT_OK


def _handle_fmt(args: argparse.Namespace) -> int:
    target_p, workspace_root = _resolve_target(args.file, None)

    try:
        res = fmt_d2(target_p, check_only=args.check)
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE

    if args.check:
        if res.changed:
            if args.json:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "file": str(target_p),
                            "changed": True,
                            "error": f"d2 fmt --check failed: {target_p} is not formatted",
                            "code": EXIT_ERROR,
                        }
                    )
                )
            else:
                sys.stderr.write(f"d2 fmt --check failed: {target_p} is not formatted\n")
            return EXIT_ERROR

        if not res.ok:
            if args.json:
                print(json.dumps({"ok": False, "file": str(target_p), "error": "d2 fmt failed", "code": EXIT_ERROR}))
            else:
                sys.stderr.write(f"d2 fmt failed for {target_p}\n")
            return EXIT_ERROR

        if args.json:
            print(json.dumps({"ok": True, "file": str(target_p), "changed": False}))
        else:
            print(f"OK: {target_p} is formatted")
        return EXIT_OK

    if not res.ok:
        if args.json:
            print(json.dumps({"ok": False, "file": str(target_p), "error": "d2 fmt failed", "code": EXIT_ERROR}))
        else:
            sys.stderr.write(f"d2 fmt failed for {target_p}\n")
        return EXIT_ERROR

    if args.json:
        print(json.dumps({"ok": True, "file": str(target_p), "changed": res.changed}))
    else:
        status_msg = "Formatted" if res.changed else "Unchanged"
        print(f"{status_msg}: {target_p}")
    return EXIT_OK


def _handle_render_svg(args: argparse.Namespace) -> int:
    target_p, workspace_root = _resolve_target(args.file, args.workspace)

    try:
        slug = _validate_slug(args.slug) if args.slug is not None else target_p.stem

        if args.out and args.out != "-":
            out_path = _check_symlink(args.out, "output file")
        elif args.out_dir:
            out_dir = _check_symlink(args.out_dir, "output directory")
        else:
            out_dir = target_p.parent
            out_path = out_dir / f"{slug}.svg"
            if out_path.parent != out_dir:
                raise SafetyError(f"Constructed file '{out_path}' traverses out of parent directory '{out_dir}'")
            _check_symlink(out_path, "output file")

        opts = CompileOptions(
            layout=args.layout,
            sketch=(args.style == "sketch"),
            allow_remote_icons=args.allow_remote_icons,
        )
        bundle = compile_boards(target_p, workspace_root, options=opts)
    except SafetyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE
    except (CompileError, CompileTimeoutError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_ERROR}))
        else:
            sys.stderr.write(f"compile error: {exc}\n")
        return EXIT_ERROR

    sanitized_boards = [
        (b.id, b.label, b.kind, sanitize_d2_svg(b.svg))
        for b in bundle.boards
    ]

    if args.out == "-":
        sys.stdout.write(sanitized_boards[0][3])
        return EXIT_OK

    board_records: list[dict[str, Any]] = []
    try:
        if args.out:
            out_path = _check_symlink(args.out, "output file")
            atomic_write(out_path, sanitized_boards[0][3])
            board_records.append({
                "id": sanitized_boards[0][0],
                "label": sanitized_boards[0][1],
                "kind": sanitized_boards[0][2],
                "path": str(out_path),
            })
        elif args.out_dir:
            out_dir = _check_symlink(args.out_dir, "output directory")
            out_dir.mkdir(parents=True, exist_ok=True)
            for b_id, b_label, b_kind, b_svg in sanitized_boards:
                safe_id = b_id.replace("/", "_")
                b_path = out_dir / (f"{slug}.svg" if safe_id == "root" else f"{slug}_{safe_id}.svg")
                if b_path.parent != out_dir:
                    raise SafetyError(f"Constructed file '{b_path}' traverses out of output directory '{out_dir}'")
                _check_symlink(b_path, "output file")
                atomic_write(b_path, b_svg)
                board_records.append({
                    "id": b_id,
                    "label": b_label,
                    "kind": b_kind,
                    "path": str(b_path),
                })
            out_path = Path(board_records[0]["path"])
        else:
            out_dir = target_p.parent
            out_path = out_dir / f"{slug}.svg"
            if out_path.parent != out_dir:
                raise SafetyError(f"Constructed file '{out_path}' traverses out of parent directory '{out_dir}'")
            out_path = _check_symlink(out_path, "output file")
            atomic_write(out_path, sanitized_boards[0][3])
            board_records.append({
                "id": sanitized_boards[0][0],
                "label": sanitized_boards[0][1],
                "kind": sanitized_boards[0][2],
                "path": str(out_path),
            })
    except SafetyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY

    if args.json:
        res_dict = {
            "ok": True,
            "path": str(out_path),
            "style": bundle.style,
            "layout": bundle.layout,
            "boards": board_records,
        }
        print(json.dumps(res_dict, indent=2))
    else:
        print(f"Rendered SVG ({bundle.style}, {bundle.layout}): {out_path}")
    return EXIT_OK


def _handle_render_html(args: argparse.Namespace) -> int:
    target_p, workspace_root = _resolve_target(args.file, args.workspace)

    try:
        slug = _validate_slug(args.slug) if args.slug is not None else target_p.stem

        if args.out:
            out_path = _check_symlink(args.out, "output file")
        else:
            out_dir = _check_symlink(args.out_dir, "output directory") if args.out_dir else target_p.parent
            out_path = out_dir / f"{slug}.html"
            if out_path.parent != out_dir:
                raise SafetyError(f"Constructed file '{out_path}' traverses out of output directory '{out_dir}'")
            _check_symlink(out_path, "output file")

        opts = CompileOptions(
            layout=args.layout,
            sketch=(args.style == "sketch"),
            allow_remote_icons=args.allow_remote_icons,
        )
        bundle = compile_boards(target_p, workspace_root, options=opts)
    except SafetyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE
    except (CompileError, CompileTimeoutError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_ERROR}))
        else:
            sys.stderr.write(f"compile error: {exc}\n")
        return EXIT_ERROR

    title = args.title or target_p.stem
    html_content = render_viewer_html(bundle, title=title)
    try:
        written_path = write_html_atomic(out_path, html_content)
    except (SafetyError, ViewerError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY

    uri = written_path.resolve().as_uri()

    if args.json:
        res_dict = {
            "ok": True,
            "path": str(written_path.resolve()),
            "uri": uri,
            "style": bundle.style,
            "layout": bundle.layout,
            "title": title,
            "boards": [
                {"id": b.id, "label": b.label, "kind": b.kind}
                for b in bundle.boards
            ],
        }
        print(json.dumps(res_dict, indent=2))
    else:
        print(f"Rendered HTML ({bundle.style}, {bundle.layout}): {written_path}")
    return EXIT_OK


def _handle_check(args: argparse.Namespace) -> int:
    target_p, workspace_root = _resolve_target(args.file, args.workspace)
    opts = CompileOptions(
        layout=args.layout,
        sketch=(args.style == "sketch"),
        allow_remote_icons=args.allow_remote_icons,
    )

    # 1. Static safety scan
    try:
        scan_d2_tree(target_p, workspace_root, allow_remote_icons=args.allow_remote_icons)
    except SafetyError as exc:
        if args.json:
            print(json.dumps({"ok": False, "gate": "scan_d2_tree", "error": str(exc), "code": EXIT_SAFETY}))
        else:
            sys.stderr.write(f"safety error: {exc}\n")
        return EXIT_SAFETY

    # 2. Validation
    try:
        val = validate_d2(target_p, workspace_root)
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE

    if not val.ok:
        if args.json:
            print(json.dumps({"ok": False, "gate": "validate_d2", "errors": val.errors, "code": EXIT_ERROR}))
        else:
            for e in val.errors:
                sys.stderr.write(f"validate error: {e}\n")
        return EXIT_ERROR

    # 3. Formatting check
    try:
        fmt = fmt_d2(target_p, check_only=True)
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE

    if fmt.changed or not fmt.ok:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "gate": "fmt_d2",
                        "error": f"d2 fmt --check failed: {target_p} is not formatted",
                        "code": EXIT_ERROR,
                    }
                )
            )
        else:
            sys.stderr.write(f"d2 fmt --check failed: {target_p} is not formatted\n")
        return EXIT_ERROR

    # 4. Board compilation
    try:
        bundle = compile_boards(target_p, workspace_root, options=opts)
    except D2Unavailable as exc:
        if args.json:
            print(json.dumps({"ok": False, "status": "skipped-no-d2", "error": str(exc), "code": EXIT_UNAVAILABLE}))
        else:
            sys.stderr.write(f"skipped-no-d2: {exc}\n")
        return EXIT_UNAVAILABLE
    except (CompileError, CompileTimeoutError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "gate": "compile_boards", "error": str(exc), "code": EXIT_ERROR}))
        else:
            sys.stderr.write(f"compile error: {exc}\n")
        return EXIT_ERROR

    if args.json:
        res_dict = {
            "ok": True,
            "file": str(target_p.resolve()),
            "boards": len(bundle.boards),
            "style": bundle.style,
            "layout": bundle.layout,
        }
        print(json.dumps(res_dict, indent=2))
    else:
        print(f"OK check: {target_p} (valid, formatted, compiled {len(bundle.boards)} board(s))")
    return EXIT_OK


def build_parser() -> ToolArgumentParser:
    parser = ToolArgumentParser(
        prog="d2_tool.py",
        description="Standalone CLI for authoring, validating, formatting, and rendering D2 diagrams.",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # validate
    val_p = subparsers.add_parser("validate", help="Validate D2 syntax and static safety rules.")
    val_p.add_argument("file", help="Path to .d2 file to validate.")
    val_p.add_argument("-w", "--workspace", help="Workspace root directory.")
    val_p.add_argument("--json", action="store_true", help="Output JSON result.")

    # fmt
    fmt_p = subparsers.add_parser("fmt", help="Format D2 source code.")
    fmt_p.add_argument("file", help="Path to .d2 file to format.")
    fmt_p.add_argument("--check", action="store_true", help="Verify formatting without modifying file.")
    fmt_p.add_argument("--json", action="store_true", help="Output JSON result.")

    # render-svg
    svg_p = subparsers.add_parser("render-svg", help="Render D2 source to sanitized SVG.")
    svg_p.add_argument("file", help="Path to .d2 file to render.")
    svg_p.add_argument("-w", "--workspace", help="Workspace root directory.")
    svg_p.add_argument("--style", choices=["sketch", "clean"], default="sketch", help="Rendering style (default: sketch).")
    svg_p.add_argument("--layout", choices=["elk", "dagre"], default="elk", help="Layout engine (default: elk).")
    svg_p.add_argument("--allow-remote-icons", action="store_true", help="Permit remote http(s) icon URLs.")
    svg_p.add_argument("-o", "--out", help="Output SVG file path (or '-' for stdout).")
    svg_p.add_argument("--out-dir", help="Output directory for multi-board SVGs.")
    svg_p.add_argument("--slug", help="Diagram slug for generated SVG files.")
    svg_p.add_argument("--json", action="store_true", help="Output JSON result.")

    # render-html
    html_p = subparsers.add_parser("render-html", help="Render D2 source to offline HTML viewer.")
    html_p.add_argument("file", help="Path to .d2 file to render.")
    html_p.add_argument("-w", "--workspace", help="Workspace root directory.")
    html_p.add_argument("--style", choices=["sketch", "clean"], default="sketch", help="Rendering style (default: sketch).")
    html_p.add_argument("--layout", choices=["elk", "dagre"], default="elk", help="Layout engine (default: elk).")
    html_p.add_argument("--allow-remote-icons", action="store_true", help="Permit remote http(s) icon URLs.")
    html_p.add_argument("--title", help="Title for viewer HTML page.")
    html_p.add_argument("-o", "--out", help="Output HTML file path.")
    html_p.add_argument("--out-dir", help="Output directory for HTML viewer.")
    html_p.add_argument("--slug", help="Diagram slug for output HTML file.")
    html_p.add_argument("--json", action="store_true", help="Output JSON result.")

    # check
    chk_p = subparsers.add_parser("check", help="Full gate: static scan, validate, fmt --check, and compile.")
    chk_p.add_argument("file", help="Path to .d2 file to check.")
    chk_p.add_argument("-w", "--workspace", help="Workspace root directory.")
    chk_p.add_argument("--style", choices=["sketch", "clean"], default="sketch", help="Rendering style (default: sketch).")
    chk_p.add_argument("--layout", choices=["elk", "dagre"], default="elk", help="Layout engine (default: elk).")
    chk_p.add_argument("--allow-remote-icons", action="store_true", help="Permit remote http(s) icon URLs.")
    chk_p.add_argument("--json", action="store_true", help="Output JSON result.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    handlers = {
        "validate": _handle_validate,
        "fmt": _handle_fmt,
        "render-svg": _handle_render_svg,
        "render-html": _handle_render_html,
        "check": _handle_check,
    }

    handler = handlers.get(args.subcommand)
    if not handler:
        sys.stderr.write(f"error: Unknown subcommand '{args.subcommand}'\n")
        return EXIT_SAFETY

    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
