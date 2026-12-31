"""Unit and integration tests for visualization:d2 standalone CLI (d2_tool.py).

Normative contracts:
- engineering/tools/visualization/skills/d2/references/contracts.md
- docs/design/d2-visualization/d2-visualization-spec.md (Block 3)
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

# Ensure scripts/ is on sys.path
_scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
if str(_scripts_dir) not in sys.path:
    sys.path.insert(0, str(_scripts_dir))

from d2_tool import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SAFETY,
    EXIT_UNAVAILABLE,
    main,
)

HAS_D2 = shutil.which("d2") is not None
requires_d2 = pytest.mark.skipif(not HAS_D2, reason="d2 not on PATH")


def make_executable(path: Path, script_content: str) -> None:
    path.write_text(script_content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def generate_synthetic_50_nodes() -> str:
    """Generate a deterministic synthetic 50-node graph."""
    lines = ["direction: right"]
    num_containers = 5
    per_container = 10
    node_idx = 0
    for c in range(num_containers):
        lines.append(f"cluster_{c}: {{")
        for i in range(per_container):
            lines.append(f'  node_{node_idx}: "Node {node_idx}"')
            if i > 0:
                lines.append(f"  node_{node_idx-1} -> node_{node_idx}")
            node_idx += 1
        lines.append("}")
        if c > 0:
            prev_last = (c * per_container) - 1
            curr_first = c * per_container
            lines.append(f"cluster_{c-1}.node_{prev_last} -> cluster_{c}.node_{curr_first}")
    return "\n".join(lines)


# ==============================================================================
# Positive & Adversarial Tests from Issue #246 / Spec
# ==============================================================================


@requires_d2
def test_e2e_check_and_render_html(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """End-to-end d2_tool.py check & render-html with multi-board fixture."""
    d2_file = tmp_path / "system.d2"
    d2_file.write_text(
        """direction: right
api: "API Gateway"
db: "PostgreSQL"
api -> db: "Query"

layers: {
  cache: {
    redis: "Redis Cache"
    api -> redis: "Cache lookup"
  }
}

scenarios: {
  degraded: {
    fallback: "Static Storage"
    api -> fallback: "Read-only"
  }
}
""",
        encoding="utf-8",
    )

    # First format it cleanly so check passes
    code = main(["fmt", str(d2_file)])
    assert code == EXIT_OK
    capsys.readouterr()

    # Run check
    code = main(["check", str(d2_file), "--json"])
    assert code == EXIT_OK
    captured = capsys.readouterr()
    check_data = json.loads(captured.out)
    assert check_data["ok"] is True
    assert check_data["boards"] == 3

    # Run render-html --json
    code = main(["render-html", str(d2_file), "--json"])
    assert code == EXIT_OK
    captured = capsys.readouterr()
    html_data = json.loads(captured.out)
    assert html_data["ok"] is True
    assert "path" in html_data
    assert "uri" in html_data
    assert html_data["style"] == "sketch"
    assert html_data["layout"] == "elk"
    assert len(html_data["boards"]) == 3

    # Verify HTML file exists, is mode 0600, and passes sanitizer invariants
    out_html = Path(html_data["path"])
    assert out_html.is_file()
    mode = stat.S_IMODE(out_html.stat().st_mode)
    assert mode == 0o600
    html_text = out_html.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html_text
    assert "default-src 'none'" in html_text
    assert "<foreignObject" not in html_text
    assert "javascript:" not in html_text
    assert "board-tabs" in html_text


def test_graceful_unavailable_exit_av4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """AV-4: When d2 is unavailable, render-html exits 3 with skipped-no-d2 without touching files."""
    d2_file = tmp_path / "simple.d2"
    original_content = "a -> b: test\n"
    d2_file.write_text(original_content, encoding="utf-8")
    mtime_before = d2_file.stat().st_mtime_ns

    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.setenv("D2_NO_NIX", "1")

    # Plain invocation (stderr warning)
    code = main(["render-html", str(d2_file)])
    assert code == EXIT_UNAVAILABLE
    captured = capsys.readouterr()
    assert "skipped-no-d2" in captured.err

    # JSON invocation
    code = main(["render-html", str(d2_file), "--json"])
    assert code == EXIT_UNAVAILABLE
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is False
    assert data["status"] == "skipped-no-d2"
    assert data["code"] == EXIT_UNAVAILABLE

    # Ensure source file is untouched and no HTML file was written
    assert d2_file.read_text(encoding="utf-8") == original_content
    assert d2_file.stat().st_mtime_ns == mtime_before
    html_candidates = list(tmp_path.glob("*.html"))
    assert len(html_candidates) == 0


@requires_d2
def test_unformatted_d2_caught_by_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Syntactically valid but unformatted .d2 file causes check to exit 1 naming fmt check failure."""
    d2_file = tmp_path / "unformatted.d2"
    # Unformatted: excess whitespace and non-standard spacing
    d2_file.write_text("a    ->    b   :    hello   \n\n\n", encoding="utf-8")

    code = main(["check", str(d2_file)])
    assert code == EXIT_ERROR
    captured = capsys.readouterr()
    assert "d2 fmt --check" in captured.err or "d2 fmt --check" in captured.out


def test_safety_error_exit_code_remote_icon(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Remote icon without --allow-remote-icons exits 2 naming offending URL with 0 d2 subprocess calls."""
    d2_file = tmp_path / "remote_icon.d2"
    d2_file.write_text('bad: {\n  icon: "https://evil.example.com/icon.svg"\n}\n', encoding="utf-8")

    code = main(["render-html", str(d2_file)])
    assert code == EXIT_SAFETY
    captured = capsys.readouterr()
    assert "https://evil.example.com/icon.svg" in captured.err or "Remote icon URL" in captured.err

    # With --json flag
    code = main(["render-html", str(d2_file), "--json"])
    assert code == EXIT_SAFETY
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is False
    assert data["code"] == EXIT_SAFETY
    assert "https://evil.example.com/icon.svg" in data["error"]


def test_safety_error_path_traversal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Path traversal import exits 2 with safety error."""
    d2_file = tmp_path / "traversal.d2"
    d2_file.write_text('@../../outside.d2\n', encoding="utf-8")

    code = main(["validate", str(d2_file)])
    assert code == EXIT_SAFETY
    captured = capsys.readouterr()
    assert "travers" in captured.err.lower() or "outside" in captured.err.lower()


def test_brace_adjacent_remote_icon_caught_by_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """x: {icon: 'https://evil.com/icon.png'} in d2_tool.py check exits 2 before spawning d2."""
    d2_file = tmp_path / "brace_icon.d2"
    d2_file.write_text('x: {icon: "https://evil.com/icon.png"}\n', encoding="utf-8")

    # Verify check exits 2 with SafetyError even if d2 is completely unavailable on PATH
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("D2_BIN", raising=False)
    monkeypatch.setenv("D2_NO_NIX", "1")

    code = main(["check", str(d2_file)])
    assert code == EXIT_SAFETY
    captured = capsys.readouterr()
    assert "evil.com" in captured.err

    # With --json flag
    code = main(["check", str(d2_file), "--json"])
    assert code == EXIT_SAFETY
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is False
    assert data["gate"] == "scan_d2_tree"
    assert data["code"] == EXIT_SAFETY
    assert "evil.com" in data["error"]


def test_render_svg_and_html_symlink_out_rejected(tmp_path: Path) -> None:
    """Symlink passed to render-svg --out, render-html --out, or --out-dir exits 2 and leaves target untouched."""
    d2_file = tmp_path / "simple.d2"
    d2_file.write_text("a -> b\n", encoding="utf-8")

    # 1. render-svg --out <symlink>
    secret_svg = tmp_path / "secret.svg"
    secret_svg.write_text("<svg>secret</svg>", encoding="utf-8")
    sym_svg = tmp_path / "sym.svg"
    sym_svg.symlink_to(secret_svg)

    code = main(["render-svg", str(d2_file), "--out", str(sym_svg)])
    assert code == EXIT_SAFETY
    assert secret_svg.read_text(encoding="utf-8") == "<svg>secret</svg>"

    # 2. render-html --out <symlink>
    secret_html = tmp_path / "secret.html"
    secret_html.write_text("<p>secret</p>", encoding="utf-8")
    sym_html = tmp_path / "sym.html"
    sym_html.symlink_to(secret_html)

    code = main(["render-html", str(d2_file), "--out", str(sym_html)])
    assert code == EXIT_SAFETY
    assert secret_html.read_text(encoding="utf-8") == "<p>secret</p>"

    # 3. render-svg --out-dir <symlink_dir>
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)

    code = main(["render-svg", str(d2_file), "--out-dir", str(sym_dir)])
    assert code == EXIT_SAFETY
    assert list(real_dir.iterdir()) == []


def test_render_svg_and_html_slug_traversal_rejected(tmp_path: Path) -> None:
    """render-svg and render-html with path traversal or invalid slugs exit 2 and write nothing."""
    d2_file = tmp_path / "simple.d2"
    d2_file.write_text("a -> b\n", encoding="utf-8")
    out_dir = tmp_path / "out_dir"
    out_dir.mkdir()

    # --slug "../../../tmp/evil"
    code = main(["render-svg", str(d2_file), "--out-dir", str(out_dir), "--slug", "../../../tmp/evil"])
    assert code == EXIT_SAFETY
    assert list(out_dir.iterdir()) == []

    # --slug "../evil"
    code = main(["render-svg", str(d2_file), "--out-dir", str(out_dir), "--slug", "../evil"])
    assert code == EXIT_SAFETY
    assert list(out_dir.iterdir()) == []

    # render-html with --slug "../evil"
    code = main(["render-html", str(d2_file), "--out-dir", str(out_dir), "--slug", "../evil"])
    assert code == EXIT_SAFETY
    assert list(out_dir.iterdir()) == []

    # invalid slugs: empty, leading dot, slashes
    for bad_slug in ["", ".hidden", "a/b", "a\\b"]:
        code = main(["render-svg", str(d2_file), "--out-dir", str(out_dir), "--slug", bad_slug])
        assert code == EXIT_SAFETY
        assert list(out_dir.iterdir()) == []



# ==============================================================================
# Subcommand Specific Tests (validate, fmt, render-svg, render-html, check)
# ==============================================================================


@requires_d2
def test_validate_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """validate subcommand passes valid file and fails syntax errors."""
    valid_file = tmp_path / "valid.d2"
    valid_file.write_text("x -> y: hello\n", encoding="utf-8")
    assert main(["validate", str(valid_file)]) == EXIT_OK

    bad_file = tmp_path / "bad.d2"
    bad_file.write_text("x -> y: { invalid_d2_syntax %%%\n", encoding="utf-8")
    assert main(["validate", str(bad_file)]) == EXIT_ERROR


@requires_d2
def test_fmt_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """fmt subcommand formats in-place, and --check flags unformatted content."""
    d2_file = tmp_path / "test_fmt.d2"
    d2_file.write_text("a   ->   b:   label\n", encoding="utf-8")

    # Under --check, exits 1
    assert main(["fmt", str(d2_file), "--check"]) == EXIT_ERROR

    # In-place format, exits 0
    assert main(["fmt", str(d2_file)]) == EXIT_OK

    # Now under --check, exits 0
    assert main(["fmt", str(d2_file), "--check"]) == EXIT_OK


@requires_d2
def test_render_svg_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """render-svg produces valid sanitized SVG file and supports clean style and dagre."""
    d2_file = tmp_path / "render_svg.d2"
    d2_file.write_text("a -> b: edge\n", encoding="utf-8")
    out_svg = tmp_path / "out.svg"

    code = main(["render-svg", str(d2_file), "--out", str(out_svg), "--style", "clean", "--layout", "dagre", "--json"])
    assert code == EXIT_OK
    assert out_svg.is_file()
    svg_text = out_svg.read_text(encoding="utf-8")
    assert "<svg" in svg_text
    assert "</svg>" in svg_text

    # Test stdout streaming when -o - is supplied
    code = main(["render-svg", str(d2_file), "-o", "-"])
    assert code == EXIT_OK
    captured = capsys.readouterr()
    assert "<svg" in captured.out


@requires_d2
def test_render_svg_out_dir_multi_board(tmp_path: Path) -> None:
    """render-svg with --out-dir outputs distinct SVG files for multi-board diagrams."""
    d2_file = tmp_path / "multi.d2"
    d2_file.write_text(
        """direction: right
a -> b
layers: {
  detail: {
    a -> b -> c
  }
}
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "svg_out"
    code = main(["render-svg", str(d2_file), "--out-dir", str(out_dir), "--slug", "arch"])
    assert code == EXIT_OK
    svgs = list(out_dir.glob("*.svg"))
    assert len(svgs) == 2


# ==============================================================================
# 8-Fixture Eval Baseline
# ==============================================================================

EVAL_FIXTURES: dict[str, str] = {
    "1_context": """direction: right
user: "User" {
  shape: person
}
app: "Web Application" {
  shape: rectangle
}
db: "Primary Database" {
  shape: cylinder
}
user -> app: "HTTPS request"
app -> db: "SQL query"
""",
    "2_nested_fleet": """direction: right
cloud: "Cloud Fleet" {
  region_a: "Region A" {
    api: "API Gateway"
    worker: "Worker Node"
    api -> worker: "Job dispatch"
  }
  region_b: "Region B" {
    backup: "Standby Worker"
  }
}
cloud.region_a.worker -> cloud.region_b.backup: "Replication"
""",
    "3_sequence": """shape: sequence_diagram
client: Client
auth: Auth Service
api: Backend API

client -> auth: "Authenticate(credentials)"
auth -> client: "JWT Token"
client -> api: "Request(Token)"
api -> client: "200 OK"
""",
    "4_sql_table": """users: {
  shape: sql_table
  id: int {constraint: primary_key}
  email: string {constraint: unique}
  created_at: timestamp
}
orders: {
  shape: sql_table
  id: int {constraint: primary_key}
  user_id: int {constraint: foreign_key}
  total: decimal
}
users.id -> orders.user_id: "1:N"
""",
    "5_class": """Order: {
  shape: class
  +id: string
  +total: float
  -status: string
  +submit(): void
  +cancel(): boolean
}
Customer: {
  shape: class
  +name: string
  +email: string
  +placeOrder(o: Order): void
}
Customer -> Order: "places"
""",
    "6_grid": """grid-rows: 2
grid-columns: 2
grid-gap: 20

box1: "Service 1"
box2: "Service 2"
box3: "Service 3"
box4: "Service 4"
""",
    "7_multi_board": """direction: right
primary: "Primary Service"
cache: "Redis Cache"
primary -> cache: "Read/Write"

layers: {
  metrics: {
    monitor: "Prometheus"
    primary -> monitor: "Scrape"
  }
}

scenarios: {
  cache_down: {
    db: "Fallback DB"
    primary -> db: "Fallback Read"
  }
}

steps: {
  init: {
    primary: "Starting up"
  }
  ready: {
    primary: "Serving traffic"
  }
}
""",
    "8_synthetic_50": generate_synthetic_50_nodes(),
}


@requires_d2
@pytest.mark.parametrize("fixture_name,d2_source", list(EVAL_FIXTURES.items()))
def test_eval_baseline_8_fixtures(fixture_name: str, d2_source: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify full check, render-html, and render-svg across all 8 eval baseline fixtures."""
    d2_file = tmp_path / f"{fixture_name}.d2"
    d2_file.write_text(d2_source, encoding="utf-8")

    # 1. Format file cleanly
    fmt_code = main(["fmt", str(d2_file)])
    assert fmt_code == EXIT_OK, f"fmt failed for {fixture_name}"
    capsys.readouterr()

    # 2. Run full check gate
    t0 = time.perf_counter()
    check_code = main(["check", str(d2_file), "--json"])
    elapsed_check = time.perf_counter() - t0
    assert check_code == EXIT_OK, f"check failed for {fixture_name}"
    capsys.readouterr()

    if fixture_name == "8_synthetic_50":
        # Charter budget: < 3.0s for 50-node ELK sketch compile
        assert elapsed_check < 3.0, f"50-node check exceeded budget: {elapsed_check:.3f}s >= 3.0s"

    # 3. Run render-html --json
    html_code = main(["render-html", str(d2_file), "--json"])
    assert html_code == EXIT_OK, f"render-html failed for {fixture_name}"
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["ok"] is True
    out_html = Path(data["path"])
    assert out_html.is_file()
    content = out_html.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in content
    assert "<svg" in content
    assert "<foreignObject" not in content

    # 4. Run render-svg --json
    svg_code = main(["render-svg", str(d2_file), "--json"])
    assert svg_code == EXIT_OK, f"render-svg failed for {fixture_name}"
    captured = capsys.readouterr()
    svg_data = json.loads(captured.out)
    assert svg_data["ok"] is True
    assert Path(svg_data["path"]).is_file()


# ==============================================================================
# Skill Spec Conformance (< 8192 bytes, valid frontmatter)
# ==============================================================================


def test_skill_spec_conformance() -> None:
    """engineering/tools/visualization/skills/d2 satisfies Anthropic Agent Skills spec with 0 warnings."""
    repo_root = Path(__file__).resolve().parents[6]
    skill_dir = repo_root / "engineering" / "tools" / "visualization" / "skills" / "d2"
    skill_md = skill_dir / "SKILL.md"

    assert skill_md.is_file(), f"Missing SKILL.md at {skill_md}"
    size = skill_md.stat().st_size
    assert size < 8192, f"SKILL.md size {size} exceeds 8192 bytes (would warn in validate-skills.py)"

    validate_script = repo_root / "scripts" / "validate-skills.py"
    assert validate_script.is_file()

    proc = subprocess.run(
        [sys.executable, str(validate_script), str(skill_dir)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"validate-skills.py failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "warning" not in proc.stdout.lower()
    assert "error" not in proc.stdout.lower()
