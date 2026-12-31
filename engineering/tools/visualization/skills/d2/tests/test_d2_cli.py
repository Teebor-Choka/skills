"""Unit and integration tests for visualization:d2 CLI resolver, scanner, and compiler.

Normative contract: engineering/tools/visualization/skills/d2/references/contracts.md
Schema: engineering/tools/visualization/skills/d2/schemas/board-bundle.schema.json
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import sys
from pathlib import Path

import pytest

# Ensure scripts/ is on sys.path
_scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
if str(_scripts_dir) not in sys.path:
    sys.path.insert(0, str(_scripts_dir))

from d2_cli import (
    BoardBundle,
    BoardItem,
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

HAS_D2 = shutil.which("d2") is not None
requires_d2 = pytest.mark.skipif(not HAS_D2, reason="d2 not on PATH")

BOARD_ID_RE = re.compile(r"^(?!.*\.\.)[a-z0-9][a-z0-9._/-]{0,127}$")


# ==============================================================================
# Helper functions for tests
# ==============================================================================


def make_executable(path: Path, script_content: str) -> None:
    path.write_text(script_content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def generate_synthetic_graph(num_nodes: int) -> str:
    """Generate a deterministic synthetic D2 graph with nested containers."""
    lines = ["direction: right"]
    num_containers = max(1, num_nodes // 10)
    per_container = num_nodes // num_containers
    node_idx = 0
    for c in range(num_containers):
        lines.append(f"container_{c}: {{")
        for i in range(per_container):
            lines.append(f'  node_{node_idx}: "Node {node_idx}"')
            if i > 0:
                lines.append(f"  node_{node_idx-1} -> node_{node_idx}")
            node_idx += 1
        lines.append("}")
        if c > 0:
            prev_last = (c * per_container) - 1
            curr_first = c * per_container
            lines.append(f"container_{c-1}.node_{prev_last} -> container_{c}.node_{curr_first}")
    return "\n".join(lines)


# ==============================================================================
# Resolver tests (positive + adversarial)
# ==============================================================================


def test_resolve_d2_bin_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D2_BIN takes highest precedence when executable and passes Crun check."""
    custom_bin = tmp_path / "my_d2"
    make_executable(custom_bin, '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "v0.7.1"; exit 0; fi\nexit 0\n')
    monkeypatch.setenv("D2_BIN", str(custom_bin))
    res = resolve_d2()
    assert res == [str(custom_bin)]


def test_resolve_d2_path_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH d2 takes precedence over nix when D2_BIN is unset."""
    monkeypatch.delenv("D2_BIN", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    d2_bin = bin_dir / "d2"
    make_executable(d2_bin, '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "v0.7.1"; exit 0; fi\nexit 0\n')
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    res = resolve_d2()
    assert res == [str(d2_bin)]


def test_resolve_d2_nix_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When PATH lacks d2, resolve_d2 falls back to nix run nixpkgs#d2 --."""
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.delenv("D2_NO_NIX", raising=False)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nix_bin = bin_dir / "nix"
    make_executable(
        nix_bin,
        '#!/bin/sh\nif [ "$1" = "run" ] && [ "$2" = "nixpkgs#d2" ] && [ "$3" = "--" ] && [ "$4" = "--version" ]; then echo "v0.7.1"; exit 0; fi\nexit 0\n',
    )
    monkeypatch.setenv("PATH", str(bin_dir))
    res = resolve_d2()
    assert res == ["nix", "run", "nixpkgs#d2", "--"]


def test_resolve_d2_no_nix_env_blocks_nix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D2_NO_NIX=1 skips nix fallback and raises D2Unavailable if d2 not on PATH."""
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.setenv("D2_NO_NIX", "1")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nix_bin = bin_dir / "nix"
    make_executable(nix_bin, '#!/bin/sh\necho "v0.7.1"\nexit 0\n')
    monkeypatch.setenv("PATH", str(bin_dir))
    with pytest.raises(D2Unavailable) as exc_info:
        resolve_d2()
    assert "not found" in str(exc_info.value).lower() or "unavailable" in str(exc_info.value).lower()


def test_resolve_d2_crun_capability_check_rejects_broken_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Capability check Crun: binary failing --version exit code or version output is rejected."""
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.setenv("D2_NO_NIX", "1")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    broken_d2 = bin_dir / "d2"
    make_executable(broken_d2, '#!/bin/sh\necho "error: broken"\nexit 1\n')
    monkeypatch.setenv("PATH", str(bin_dir))
    with pytest.raises(D2Unavailable):
        resolve_d2()


def test_resolve_d2_unavailable_empty_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty PATH and D2_NO_NIX=1 raises D2Unavailable."""
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.setenv("D2_NO_NIX", "1")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(D2Unavailable):
        resolve_d2()


# ==============================================================================
# Static Scanner tests (AV-1: imports, paths, symlinks, icons)
# ==============================================================================


def test_scan_d2_tree_single_file(tmp_path: Path) -> None:
    """Scanning a single valid D2 file without imports returns that file in set."""
    main = tmp_path / "main.d2"
    main.write_text("x -> y\n")
    visited = scan_d2_tree(main, tmp_path)
    assert visited == {main.resolve()}


def test_scan_d2_tree_recursive_imports(tmp_path: Path) -> None:
    """Recursively walks both ...@path and @path imports and returns all visited paths."""
    sub1 = tmp_path / "sub1.d2"
    sub1.write_text("a -> b\n")
    sub2 = tmp_path / "sub2.d2"
    sub2.write_text("container: @sub1.d2\n")
    main = tmp_path / "main.d2"
    main.write_text("...@sub2.d2\nx -> y\n")

    visited = scan_d2_tree(main, tmp_path)
    assert visited == {main.resolve(), sub1.resolve(), sub2.resolve()}


def test_scan_d2_tree_path_traversal_rejected(tmp_path: Path) -> None:
    """AV-1: @import with .. traversing outside workspace_root raises SafetyError."""
    outside = tmp_path.parent / "secret.d2"
    outside.write_text("secret: 1\n")
    main = tmp_path / "main.d2"
    main.write_text("...@../secret.d2\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path)
    assert "outside workspace root" in str(exc_info.value).lower() or "travers" in str(exc_info.value).lower()


def test_scan_d2_tree_absolute_path_rejected(tmp_path: Path) -> None:
    """AV-1: @import with absolute path raises SafetyError."""
    main = tmp_path / "main.d2"
    main.write_text("...@/etc/passwd\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path)
    assert "absolute" in str(exc_info.value).lower()


def test_scan_d2_tree_symlink_escape_rejected(tmp_path: Path) -> None:
    """AV-1: Symlink pointing outside workspace_root raises SafetyError."""
    outside = tmp_path.parent / "outside.d2"
    outside.write_text("outside: 1\n")
    sym = tmp_path / "sym.d2"
    sym.symlink_to(outside)
    main = tmp_path / "main.d2"
    main.write_text("...@sym.d2\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path)
    assert "symlink" in str(exc_info.value).lower()


def test_scan_d2_tree_symlink_non_regular_file(tmp_path: Path) -> None:
    """AV-1: Symlink pointing to directory or non-file raises SafetyError."""
    sub_dir = tmp_path / "dir"
    sub_dir.mkdir()
    sym = tmp_path / "sym_dir.d2"
    sym.symlink_to(sub_dir)
    main = tmp_path / "main.d2"
    main.write_text("...@sym_dir.d2\n")

    with pytest.raises(SafetyError):
        scan_d2_tree(main, tmp_path)


def test_scan_d2_tree_cyclic_import_rejected(tmp_path: Path) -> None:
    """AV-1: Cyclic @import raises SafetyError naming the cycle chain."""
    a = tmp_path / "a.d2"
    b = tmp_path / "b.d2"
    a.write_text("...@b.d2\n")
    b.write_text("...@a.d2\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(a, tmp_path)
    err = str(exc_info.value)
    assert "cyclic" in err.lower() or "cycle" in err.lower()
    assert "a.d2" in err
    assert "b.d2" in err


def test_scan_d2_tree_remote_icon_blocked_by_default(tmp_path: Path) -> None:
    """AV-1: icon: with https:// raises SafetyError naming file and URL."""
    main = tmp_path / "main.d2"
    main.write_text('node: "Node" {\n  icon: https://attacker.example/p.svg\n}\n')

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    err = str(exc_info.value)
    assert "attacker.example/p.svg" in err
    assert "main.d2" in err


def test_scan_d2_tree_transitive_remote_icon_blocked(tmp_path: Path) -> None:
    """AV-1: Transitive remote icon declared in imported sub.d2 is detected and blocked."""
    sub = tmp_path / "sub.d2"
    sub.write_text('node: "SubNode" {\n  icon: "https://attacker.example/evil.svg"\n}\n')
    main = tmp_path / "main.d2"
    main.write_text("...@sub.d2\nx -> y\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    err = str(exc_info.value)
    assert "attacker.example/evil.svg" in err
    assert "sub.d2" in err


def test_scan_d2_tree_remote_icon_allowed_when_opted_in(tmp_path: Path) -> None:
    """Remote icon passes when allow_remote_icons=True."""
    main = tmp_path / "main.d2"
    main.write_text('node: "Node" {\n  icon: https://trusted.example/icon.svg\n}\n')
    visited = scan_d2_tree(main, tmp_path, allow_remote_icons=True)
    assert visited == {main.resolve()}


def test_scan_d2_tree_local_icon_allowed(tmp_path: Path) -> None:
    """Local icon references (e.g. icon: ./assets/icon.svg) pass without error."""
    assets = tmp_path / "assets"
    assets.mkdir()
    icon = assets / "server.svg"
    icon.write_text("<svg></svg>")
    main = tmp_path / "main.d2"
    main.write_text('server: {\n  icon: ./assets/server.svg\n}\n')
    visited = scan_d2_tree(main, tmp_path)
    assert visited == {main.resolve()}


# ==============================================================================
# Atomic Write tests (AV-5)
# ==============================================================================


def test_atomic_write_success(tmp_path: Path) -> None:
    """Atomic write creates file with specified content and permissions."""
    target = tmp_path / "output.svg"
    written = atomic_write(target, "<svg>ok</svg>", mode=0o644)
    assert written == target
    assert target.read_text() == "<svg>ok</svg>"


def test_atomic_write_refuses_symlink(tmp_path: Path) -> None:
    """INV-4 / AV-5: atomic write refuses to overwrite symlink target, raising SafetyError."""
    real_file = tmp_path / "real.svg"
    real_file.write_text("<svg>real</svg>")
    sym = tmp_path / "sym.svg"
    sym.symlink_to(real_file)

    with pytest.raises(SafetyError) as exc_info:
        atomic_write(sym, "<svg>attack</svg>")
    assert "symlink" in str(exc_info.value).lower()
    assert real_file.read_text() == "<svg>real</svg>"


def test_atomic_write_refuses_intermediate_symlink(tmp_path: Path) -> None:
    """atomic_write refuses to write through intermediate symlink directory docs/generated."""
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret_file = outside_dir / "architecture.md"
    secret_file.write_text("original secret")

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    generated_symlink = docs_dir / "generated"
    generated_symlink.symlink_to(outside_dir)

    target = generated_symlink / "architecture.md"
    with pytest.raises(SafetyError) as exc_info:
        atomic_write(target, "overwritten content")

    assert "symlink" in str(exc_info.value).lower()
    assert secret_file.read_text() == "original secret"


# ==============================================================================
# Validation and Formatting tests (live d2)
# ==============================================================================


@requires_d2
def test_validate_d2_valid(tmp_path: Path) -> None:
    """validate_d2 returns ok=True on clean syntax."""
    res = validate_d2("x -> y: hello\n", tmp_path)
    assert res.ok is True
    assert res.errors == []


@requires_d2
def test_validate_d2_syntax_error(tmp_path: Path) -> None:
    """validate_d2 returns ok=False and error list on invalid syntax."""
    res = validate_d2("x -> -> y invalid %%%\n", tmp_path)
    assert res.ok is False
    assert len(res.errors) > 0


@requires_d2
def test_validate_d2_catches_safety_violation(tmp_path: Path) -> None:
    """validate_d2 catches safety violation (e.g. remote icon) before compile."""
    bad = tmp_path / "bad.d2"
    bad.write_text("x: { icon: https://evil.example/a.svg }\n")
    res = validate_d2(bad, tmp_path)
    assert res.ok is False
    assert any("evil.example" in e for e in res.errors)


@requires_d2
def test_fmt_d2_formats_source(tmp_path: Path) -> None:
    """fmt_d2 formats unformatted source."""
    res = fmt_d2("x->y\n")
    assert res.ok is True
    assert res.changed is True
    assert res.formatted_text.strip() == "x -> y"


@requires_d2
def test_fmt_d2_check_only(tmp_path: Path) -> None:
    """fmt_d2 with check_only=True reports unformatted without changing."""
    res = fmt_d2("x->y\n", check_only=True)
    assert res.ok is False
    assert res.changed is True

    res2 = fmt_d2("x -> y\n", check_only=True)
    assert res2.ok is True
    assert res2.changed is False


# ==============================================================================
# Compilation tests (live d2: positive + adversarial)
# ==============================================================================


@requires_d2
def test_compile_boards_default_elk_sketch(tmp_path: Path) -> None:
    """Default ELK sketch compile returns 1-board bundle with valid SVG."""
    src = "c: {\n  x -> y\n}\n"
    bundle = compile_boards(src, tmp_path)
    assert bundle.schema_version == 1
    assert bundle.style == "sketch"
    assert bundle.layout == "elk"
    assert len(bundle.boards) == 1

    board = bundle.boards[0]
    assert board.id == "root"
    assert board.label == "root"
    assert board.kind == "root"
    assert "<svg" in board.svg
    assert "</svg>" in board.svg
    # Check board ID conforms to schema pattern
    assert BOARD_ID_RE.match(board.id) is not None

    d = bundle.to_dict()
    assert d["schema_version"] == 1
    assert d["boards"][0]["id"] == "root"
    roundtrip = BoardBundle.from_dict(d)
    assert roundtrip == bundle


@requires_d2
def test_compile_boards_clean_mode_and_diagram_types(tmp_path: Path) -> None:
    """Clean mode (sketch=False) compiles sequence, sql_table, class diagrams without sketch."""
    diagrams = {
        "sequence": "shape: sequence_diagram\na -> b: call\nb -> a: return\n",
        "sql_table": 'users: {\n  shape: sql_table\n  id: int {constraint: primary_key}\n  name: string\n}\n',
        "class": "Order: {\n  shape: class\n  +total: float\n  +submit(): void\n}\n",
        "standard": "x -> y -> z\n",
    }
    opts = CompileOptions(sketch=False, layout="elk")
    for name, code in diagrams.items():
        bundle = compile_boards(code, tmp_path, opts)
        assert bundle.style == "clean"
        assert len(bundle.boards) >= 1
        assert "<svg" in bundle.boards[0].svg


@requires_d2
def test_compile_boards_multi_board_extraction_oi2(tmp_path: Path) -> None:
    """OI-2: Live multi-board fixture with layers + scenarios + steps compiles deterministically."""
    multi_d2 = """
direction: right
x -> y: initial

layers: {
  detailed: {
    x -> y: detailed hello
    z: extra
  }
}

scenarios: {
  failure: {
    x -> y: failed connection
  }
}

steps: {
  1: {
    x: step 1 state
  }
  2: {
    x -> y: step 2 state
  }
}
"""
    bundle = compile_boards(multi_d2, tmp_path)
    assert bundle.schema_version == 1
    assert len(bundle.boards) == 5  # root + layer + scenario + 2 steps

    board_ids = [b.id for b in bundle.boards]
    # Root must always be first
    assert board_ids[0] == "root"
    assert bundle.boards[0].kind == "root"

    # All IDs must satisfy schema pattern
    for b in bundle.boards:
        assert BOARD_ID_RE.match(b.id) is not None, f"Invalid board id: {b.id}"
        assert b.kind in {"root", "layer", "scenario", "step"}
        assert len(b.svg) > 0

    # Check presence of all expected boards
    assert "layers/detailed" in board_ids or any(b.kind == "layer" for b in bundle.boards)
    assert "scenarios/failure" in board_ids or any(b.kind == "scenario" for b in bundle.boards)
    assert any(b.kind == "step" for b in bundle.boards)


@requires_d2
def test_compile_boards_local_icon_bundling(tmp_path: Path) -> None:
    """Local icon reference compiles cleanly and bundles icon data without network access."""
    assets = tmp_path / "assets"
    assets.mkdir()
    icon = assets / "db.svg"
    icon.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>')

    d2_file = tmp_path / "db.d2"
    d2_file.write_text(f'database: "DB" {{\n  icon: {icon}\n}}\n')

    bundle = compile_boards(d2_file, tmp_path)
    assert len(bundle.boards) == 1
    svg = bundle.boards[0].svg
    assert "<svg" in svg


@requires_d2
def test_compile_boards_timeout_kills_subprocess(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AV-4: Subprocess sleeping past timeout is killed and CompileTimeoutError is raised."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    slow_d2 = bin_dir / "d2"
    make_executable(
        slow_d2,
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "v0.7.1"; exit 0; fi\nsleep 10\nexit 0\n',
    )
    monkeypatch.setenv("D2_BIN", str(slow_d2))

    opts = CompileOptions(timeout_s=0.5)
    with pytest.raises(CompileTimeoutError):
        compile_boards("x -> y\n", tmp_path, opts)


@requires_d2
def test_compile_boards_syntax_error_raises_compile_error(tmp_path: Path) -> None:
    """Compilation failure raises CompileError naming the error."""
    with pytest.raises(CompileError):
        compile_boards("x -> -> y %%%\n", tmp_path)


# ==============================================================================
# Pilot Latency Benchmark (OI-1)
# ==============================================================================


@requires_d2
def test_pilot_latency_benchmark_oi1(tmp_path: Path) -> None:
    """OI-1: Benchmark 50-node and 100-node synthetic graphs with ELK sketch."""
    # 50 nodes
    g50 = generate_synthetic_graph(50)
    t0 = time.perf_counter()
    b50 = compile_boards(g50, tmp_path, CompileOptions(layout="elk", sketch=True))
    d50 = time.perf_counter() - t0

    assert len(b50.boards) == 1
    assert "<svg" in b50.boards[0].svg
    # Strict performance budget from charter: <3 s for 50-node ELK sketch
    assert d50 < 3.0, f"50-node compile took {d50:.3f}s (budget <3.0s)"

    # 100 nodes
    g100 = generate_synthetic_graph(100)
    t0 = time.perf_counter()
    b100 = compile_boards(g100, tmp_path, CompileOptions(layout="elk", sketch=True))
    d100 = time.perf_counter() - t0

    assert len(b100.boards) == 1
    assert "<svg" in b100.boards[0].svg
    # Hard cap headroom from charter: <30 s timeout
    assert d100 < 30.0, f"100-node compile took {d100:.3f}s (timeout cap 30s)"

    # Print timings for evidence recording
    print(f"\n[OI-1 Benchmark Results] 50-node: {d50:.3f}s (budget <3.0s), 100-node: {d100:.3f}s (cap <30.0s)")


# ==============================================================================
# Adversarial Review Regression Tests (Finding 1, 2, 3, 4)
# ==============================================================================


@pytest.mark.parametrize(
    "icon_decl,expected_err_part",
    [
        ("icon: //example.com/a.svg", "protocol-relative"),
        ("icon: /etc/passwd", "travers"),
        ("icon: ../../../secret.svg", "travers"),
    ],
)
def test_scan_d2_tree_local_icon_confinement_and_protocol_relative(
    tmp_path: Path, icon_decl: str, expected_err_part: str
) -> None:
    """Finding 1: Local icon path traversal and protocol-relative icon URLs raise SafetyError."""
    main = tmp_path / "main.d2"
    main.write_text(f"node: {{\n  {icon_decl}\n}}\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    assert expected_err_part in str(exc_info.value).lower()

    # Protocol-relative and path traversal must NOT be overridable by allow_remote_icons=True
    with pytest.raises(SafetyError):
        scan_d2_tree(main, tmp_path, allow_remote_icons=True)


def test_scan_d2_tree_symlink_icon_escape_rejected(tmp_path: Path) -> None:
    """Finding 1: Symlink icon resolving outside workspace_root raises SafetyError."""
    outside = tmp_path.parent / "outside_icon.svg"
    outside.write_text("<svg>outside</svg>")
    sym_icon = tmp_path / "sym_icon.svg"
    sym_icon.symlink_to(outside)

    main = tmp_path / "main.d2"
    main.write_text("node: {\n  icon: ./sym_icon.svg\n}\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    assert "symlink" in str(exc_info.value).lower() or "outside workspace root" in str(exc_info.value).lower()

    with pytest.raises(SafetyError):
        scan_d2_tree(main, tmp_path, allow_remote_icons=True)


@pytest.mark.parametrize(
    "block_str_icon",
    [
        "icon: |\n  https://evil.example/a.svg\n|",
        "icon: |md\n  https://evil.example/a.svg\n|",
        "icon: ||\n  https://evil.example/a.svg\n||",
        'icon: """\n  https://evil.example/a.svg\n"""',
        "icon: '''\n  https://evil.example/a.svg\n'''",
        "icon:\n  https://evil.example/a.svg",
    ],
)
def test_scan_d2_tree_block_string_remote_icon_rejected(tmp_path: Path, block_str_icon: str) -> None:
    """Finding 2: D2 block strings and multiline icon values reject remote icons when allow_remote_icons=False."""
    main = tmp_path / "main.d2"
    main.write_text(f"node: {{\n  {block_str_icon}\n}}\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    assert "evil.example" in str(exc_info.value)


@pytest.mark.parametrize(
    "block_str_traversal",
    [
        "icon: |\n  ../../../secret.svg\n|",
        "icon: |\n  /etc/passwd\n|",
        "icon: |\n  //evil.example/a.svg\n|",
    ],
)
def test_scan_d2_tree_block_string_traversal_rejected(tmp_path: Path, block_str_traversal: str) -> None:
    """Finding 2: D2 block strings containing local traversal or protocol-relative icon paths are rejected."""
    main = tmp_path / "main.d2"
    main.write_text(f"node: {{\n  {block_str_traversal}\n}}\n")

    with pytest.raises(SafetyError):
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    with pytest.raises(SafetyError):
        scan_d2_tree(main, tmp_path, allow_remote_icons=True)


@requires_d2
def test_diamond_import_succeeds_and_compiles(tmp_path: Path) -> None:
    """Finding 3: Diamond import (A -> B and C; C -> B) passes scan_d2_tree and compiles cleanly."""
    b = tmp_path / "b.d2"
    b.write_text('b_node: "Shared B"\n')

    c = tmp_path / "c.d2"
    c.write_text('...@b.d2\nc_node: "C"\nc_node -> b_node\n')

    a = tmp_path / "a.d2"
    a.write_text('...@b.d2\n...@c.d2\na_node: "A"\na_node -> c_node\n')

    visited = scan_d2_tree(a, tmp_path)
    assert visited == {a.resolve(), b.resolve(), c.resolve()}

    bundle = compile_boards(a, tmp_path)
    assert len(bundle.boards) >= 1
    assert "<svg" in bundle.boards[0].svg


def test_true_cycle_raises_safety_error(tmp_path: Path) -> None:
    """Finding 3: True cyclic import (X -> Y -> X) raises SafetyError naming the cycle."""
    x = tmp_path / "x.d2"
    y = tmp_path / "y.d2"
    x.write_text("...@y.d2\n")
    y.write_text("...@x.d2\n")

    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(x, tmp_path)
    err = str(exc_info.value)
    assert "cyclic" in err.lower() or "cycle" in err.lower()
    assert "x.d2" in err
    assert "y.d2" in err


@requires_d2
def test_implicit_d2_extension_import_succeeds_and_compiles(tmp_path: Path) -> None:
    """Finding 4: Implicit .d2 extension (@sub/part where only sub/part.d2 exists) passes scan and compiles."""
    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    part = sub_dir / "part.d2"
    part.write_text('sub_node: "SubPart"\n')

    main = tmp_path / "main.d2"
    main.write_text('...@sub/part\nroot_node: "Root"\nroot_node -> sub_node\n')

    visited = scan_d2_tree(main, tmp_path)
    assert visited == {main.resolve(), part.resolve()}

    bundle = compile_boards(main, tmp_path)
    assert len(bundle.boards) >= 1
    assert "<svg" in bundle.boards[0].svg


def test_scan_d2_tree_brace_adjacent_remote_icon_blocked(tmp_path: Path) -> None:
    """Brace-adjacent remote icon x: {icon: 'https://evil.com/icon.png'} raises SafetyError."""
    main = tmp_path / "main.d2"
    main.write_text('x: {icon: "https://evil.com/icon.png"}\n')
    with pytest.raises(SafetyError) as exc_info:
        scan_d2_tree(main, tmp_path, allow_remote_icons=False)
    assert "evil.com" in str(exc_info.value)

