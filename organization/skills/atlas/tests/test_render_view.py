"""Tests for atlas render_view.py (positive and adversarial)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import render_view  # noqa: E402


def _sample_graph() -> dict:
    return {
        "title": "Infra Diff",
        "subtitle": "PR #42 impact",
        "nodes": [
            {"id": "edge", "label": "Edge Proxy", "detail": "SNI :443", "group": "L0 Entry"},
            {"id": "gw", "label": "LLM Gateway", "detail": "agentgateway", "group": "L1 Apps", "badge": "modified"},
            {"id": "bao", "label": "OpenBao", "detail": "secrets", "group": "L1 Apps", "badge": "floor"},
        ],
        "edges": [
            {"from": "edge", "to": "gw", "label": "TLS"},
            {"from": "gw", "to": "bao", "label": "JWT", "style": "dashed"},
        ],
    }


def test_graph_render_deterministic_private_and_offline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    graph_file = tmp_path / "g.json"
    graph_file.write_text(json.dumps(_sample_graph()), encoding="utf-8")
    out_dir = tmp_path / "views"

    rc1 = render_view.main(["--graph", str(graph_file), "--slug", "infra-diff", "--out-dir", str(out_dir), "--json"])
    assert rc1 == 0
    meta1 = json.loads(capsys.readouterr().out)

    rc2 = render_view.main(["--graph", str(graph_file), "--slug", "infra-diff", "--out-dir", str(out_dir), "--json"])
    assert rc2 == 0
    meta2 = json.loads(capsys.readouterr().out)

    assert meta1 == meta2
    assert meta1["uri"].startswith("file://")
    out_path = Path(meta1["path"])
    assert out_path.is_file()
    assert stat.S_IMODE(out_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600

    html_text = out_path.read_text(encoding="utf-8")
    assert "prefers-color-scheme: dark" in html_text
    assert "paint-order: stroke" in html_text
    assert "LLM Gateway" in html_text
    assert "FLOOR" in html_text
    # Zero external network URLs in output (only the W3C SVG XML namespace is allowed)
    stripped = html_text.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in stripped
    assert "https://" not in stripped


def test_xss_escaped_in_graph_labels(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    evil = {
        "title": "<script>alert(1)</script>",
        "nodes": [{"id": "n1", "label": "<img src=x onerror=alert(2)>", "detail": "a & b"}],
        "edges": [],
    }
    graph_file = tmp_path / "evil.json"
    graph_file.write_text(json.dumps(evil), encoding="utf-8")
    out_dir = tmp_path / "views"

    rc = render_view.main(["--graph", str(graph_file), "--slug", "xss", "--out-dir", str(out_dir), "--json"])
    assert rc == 0
    out_path = Path(json.loads(capsys.readouterr().out)["path"])
    body = out_path.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in body
    assert "<img src=x" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_sanitize_svg_strips_scripts_handlers_and_foreign_urls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    evil_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)" viewBox="0 0 100 100">
      <script>alert('xss')</script>
      <foreignObject><div xmlns="http://www.w3.org/1999/xhtml">bad</div></foreignObject>
      <rect x="0" y="0" width="50" height="50" onclick="evil()" style="background:url(https://evil.example/x)"/>
      <a href="https://evil.example"><text x="10" y="20">hi</text></a>
    </svg>
    """
    svg_file = tmp_path / "bad.svg"
    svg_file.write_text(evil_svg, encoding="utf-8")
    out_dir = tmp_path / "views"

    rc = render_view.main(["--svg", str(svg_file), "--slug", "clean", "--out-dir", str(out_dir), "--json"])
    assert rc == 0
    out_path = Path(json.loads(capsys.readouterr().out)["path"])
    body = out_path.read_text(encoding="utf-8")
    assert "alert(" not in body
    assert "foreignObject" not in body
    assert "onclick" not in body
    assert "onload" not in body
    assert "evil.example" not in body
    assert "<rect" in body


def test_refuses_symlink_out_dir_and_bad_slug(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)

    graph_file = tmp_path / "g.json"
    graph_file.write_text(json.dumps(_sample_graph()), encoding="utf-8")

    assert render_view.main(["--graph", str(graph_file), "--slug", "ok", "--out-dir", str(link_dir)]) == 2
    assert render_view.main(["--graph", str(graph_file), "--slug", "../escape", "--out-dir", str(real_dir)]) == 2


def test_rejects_empty_or_invalid_graph(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"nodes": []}), encoding="utf-8")
    assert render_view.main(["--graph", str(bad), "--out-dir", str(tmp_path / "v")]) == 2


def test_check_width_enforces_column_limit(tmp_path: Path) -> None:
    ok_file = tmp_path / "ok.txt"
    ok_file.write_text("+" + "-" * 60 + "+\n", encoding="utf-8")
    assert render_view.main(["--check-width", "--max-cols", "68", str(ok_file)]) == 0

    wide_file = tmp_path / "wide.txt"
    wide_file.write_text("x" * 75 + "\n", encoding="utf-8")
    assert render_view.main(["--check-width", "--max-cols", "68", str(wide_file)]) == 1


def test_default_out_dir_creates_random_per_repo_branch_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tmp_root = tmp_path / "tmproot"
    tmp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_root))

    graph_file = tmp_path / "g.json"
    graph_file.write_text(json.dumps(_sample_graph()), encoding="utf-8")

    rc1 = render_view.main(["--graph", str(graph_file), "--slug", "topo", "--repo", "infra", "--branch", "feat/tls", "--json"])
    assert rc1 == 0
    path1 = Path(json.loads(capsys.readouterr().out)["path"])

    rc2 = render_view.main(["--graph", str(graph_file), "--slug", "topo", "--repo", "infra", "--branch", "feat/tls", "--json"])
    assert rc2 == 0
    path2 = Path(json.loads(capsys.readouterr().out)["path"])

    rc3 = render_view.main(["--graph", str(graph_file), "--slug", "topo", "--repo", "infra", "--branch", "main", "--json"])
    assert rc3 == 0
    path3 = Path(json.loads(capsys.readouterr().out)["path"])

    assert path1.parent != path2.parent
    assert path1.parent.name.startswith("atlas-infra-feat-tls-")
    assert path3.parent.name.startswith("atlas-infra-main-")
    assert path1.parent.parent == tmp_root.resolve()
    assert stat.S_IMODE(path1.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path1.stat().st_mode) == 0o600
