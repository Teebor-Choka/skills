"""Tests for Atlas IR-to-D2 projector and @import repo exporter."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import atlas_ir  # noqa: E402
import ir_to_d2  # noqa: E402
import render_view  # noqa: E402

_D2_CLI, _D2_VIEWER = ir_to_d2.load_d2_modules()
_HAS_D2_BIN = shutil.which("d2") is not None
_HAS_VIZ_D2 = _D2_CLI is not None and _D2_VIEWER is not None


def _sample_ir() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "workspace": {"name": "AtlasTest"},
        "lenses": ["swe", "infra"],
        "nodes": [
            {
                "id": "infra:cluster-01",
                "kind": "cluster",
                "label": "Prod Cluster",
                "summary": "Main Kubernetes cluster",
                "layer": 0,
                "lens": "infra",
                "overlays": {"risk": {"floor": True}},
                "provenance": [{"path": "infra/k8s/cluster.tf"}],
            },
            {
                "id": "infra:host-01",
                "kind": "host",
                "label": "Ingress Node",
                "summary": "Edge reverse proxy",
                "layer": 1,
                "lens": "infra",
                "parent": "infra:cluster-01",
                "overlays": {
                    "diff": {"status": "modified"},
                    "live": {"state": "waiting-gate"},
                },
                "provenance": [{"path": "infra/hosts/ingress.nix"}],
            },
            {
                "id": "service:api-gw",
                "kind": "service",
                "label": "API Gateway",
                "summary": "Routes incoming traffic",
                "layer": 1,
                "lens": "swe",
                "parent": "infra:cluster-01",
                "overlays": {
                    "diff": {"status": "added"},
                    "risk": {"tier": "T3", "hard_stop": True},
                },
                "provenance": [{"path": "services/gateway/default.nix"}],
            },
            {
                "id": "service:order-svc",
                "kind": "service",
                "label": "Order Service",
                "summary": "Order processing worker",
                "layer": 2,
                "lens": "swe",
                "overlays": {
                    "diff": {"status": "stale"},
                    "memory": {"conflict": True},
                    "live": {"state": "blocked"},
                },
                "provenance": [{"path": "services/order/main.py"}],
            },
        ],
        "edges": [
            {
                "id": "edge:host-to-gw",
                "source": "infra:host-01",
                "target": "service:api-gw",
                "relation": "flows_to",
                "label": "TLS :443",
            },
            {
                "id": "edge:gw-to-order",
                "source": "service:api-gw",
                "target": "service:order-svc",
                "relation": "depends_on",
                "label": "gRPC",
                "inferred": True,
            },
        ],
        "decisions": [],
        "warnings": [],
    }


def test_ir_to_d2_projection_deterministic_and_no_style_fill() -> None:
    ir = _sample_ir()
    d2_code_1 = ir_to_d2.project_ir_to_d2(ir)
    d2_code_2 = ir_to_d2.project_ir_to_d2(ir)

    assert d2_code_1 == d2_code_2
    assert "classes: {" in d2_code_1
    assert "style.fill" not in d2_code_1
    assert "style:" in d2_code_1
    assert 'stroke: "#15803d"' in d2_code_1  # added
    assert 'stroke: "#b45309"' in d2_code_1  # modified
    assert 'stroke: "#b91c1c"' in d2_code_1  # risk/blocked

    # Check parent containment
    assert '"infra:cluster-01": {' in d2_code_1
    assert '"infra:host-01": {' in d2_code_1
    assert '"service:api-gw": {' in d2_code_1

    # Check badges
    assert "[FLOOR]" in d2_code_1
    assert "[~]" in d2_code_1
    assert "[LOCK]" in d2_code_1
    assert "[+]" in d2_code_1
    assert "[T3]" in d2_code_1
    assert "[STALE]" in d2_code_1

    # Check edge addressing with full ancestor paths
    assert '"infra:cluster-01"."infra:host-01" -> "infra:cluster-01"."service:api-gw"' in d2_code_1
    assert '"infra:cluster-01"."service:api-gw" -> "service:order-svc"' in d2_code_1

    # Check multi-layer drill-down block
    assert "layers: {" in d2_code_1
    assert "l0: {" in d2_code_1
    assert "l1: {" in d2_code_1
    assert "l2: {" in d2_code_1


@pytest.mark.skipif(not _HAS_D2_BIN or not _HAS_VIZ_D2, reason="d2 binary or visualization:d2 unavailable")
def test_ir_to_d2_compiles_and_renders_html(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ir = _sample_ir()
    ir_file = tmp_path / "ir.json"
    ir_file.write_text(json.dumps(ir), encoding="utf-8")
    out_dir = tmp_path / "out_html"

    rc = render_view.main([
        "--ir", str(ir_file),
        "--slug", "atlas-d2-test",
        "--out-dir", str(out_dir),
        "--backend", "d2",
        "--json",
    ])
    assert rc == 0
    meta = json.loads(capsys.readouterr().out)
    out_p = Path(meta["path"])
    assert out_p.is_file()
    assert stat.S_IMODE(out_p.stat().st_mode) == 0o600
    assert stat.S_IMODE(out_dir.stat().st_mode) == 0o700

    html_content = out_p.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html_content
    assert "data-board-id" in html_content
    assert "CSP_HEADER" not in html_content  # Rendered cleanly


def test_export_docs_human_edit_preservation(tmp_path: Path) -> None:
    ir = _sample_ir()
    docs_dir = tmp_path / "docs" / "diagrams"

    gen_f, cur_f = ir_to_d2.export_docs(ir, docs_dir, slug="atlas", overwrite=False)
    assert gen_f.is_file()
    assert cur_f.is_file()

    cur_content = cur_f.read_text(encoding="utf-8")
    assert "...@_generated/atlas.d2" in cur_content

    # Simulate human edits in curated file
    human_addition = "\n# Human-added annotation\nhuman_note: {\n  label: \"Verified by Ops\"\n}\n"
    cur_f.write_text(cur_content + human_addition, encoding="utf-8")
    cur_with_edits = cur_f.read_text(encoding="utf-8")

    # Update IR and re-export without --overwrite
    updated_ir = _sample_ir()
    updated_ir["nodes"].append({
        "id": "service:billing",
        "kind": "service",
        "label": "Billing Service",
        "summary": "Handles credit cards",
        "layer": 1,
        "lens": "swe",
        "overlays": {},
        "provenance": [],
    })

    gen_f2, cur_f2 = ir_to_d2.export_docs(updated_ir, docs_dir, slug="atlas", overwrite=False)
    assert gen_f2 == gen_f
    assert cur_f2 == cur_f

    # Generated file reflects new node
    assert '"service:billing"' in gen_f2.read_text(encoding="utf-8")

    # Curated file is untouched and preserved
    assert cur_f2.read_text(encoding="utf-8") == cur_with_edits

    # Now re-export with overwrite=True
    gen_f3, cur_f3 = ir_to_d2.export_docs(updated_ir, docs_dir, slug="atlas", overwrite=True)
    assert human_addition not in cur_f3.read_text(encoding="utf-8")
    assert "...@_generated/atlas.d2" in cur_f3.read_text(encoding="utf-8")


def test_export_docs_rejects_invalid_slug_and_symlinks(tmp_path: Path) -> None:
    ir = _sample_ir()
    docs_dir = tmp_path / "docs" / "diagrams"
    docs_dir.mkdir(parents=True)

    with pytest.raises(ValueError, match="invalid slug"):
        ir_to_d2.export_docs(ir, docs_dir, slug="../escaped")

    with pytest.raises(ValueError, match="invalid slug"):
        ir_to_d2.export_docs(ir, docs_dir, slug="Bad Slug!")

    # Symlink docs_dir
    real_dir = tmp_path / "real_docs"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_docs"
    sym_dir.symlink_to(real_dir)

    with pytest.raises(ir_to_d2.SafetyError):
        ir_to_d2.export_docs(ir, sym_dir, slug="atlas")


def test_secret_scrubbing_and_rejection() -> None:
    bad_ir = _sample_ir()
    bad_ir["nodes"][0]["summary"] = "Secret: ghp_123456789012345678901234567890"

    # Validate rejects raw secret
    with pytest.raises(ValueError, match="invalid Atlas IR"):
        ir_to_d2.project_ir_to_d2(bad_ir)

    # When scrubbed, redaction marker is emitted
    scrubbed_text = ir_to_d2.escape_d2_str("Token ghp_123456789012345678901234567890 here")
    assert "ghp_" not in scrubbed_text
    assert "[REDACTED:github-token]" in scrubbed_text


def test_unsafe_provenance_rejected() -> None:
    bad_ir = _sample_ir()
    bad_ir["nodes"][0]["provenance"] = [{"path": "../../../etc/shadow"}]

    with pytest.raises(ValueError, match="invalid Atlas IR"):
        ir_to_d2.project_ir_to_d2(bad_ir)


def test_backend_override_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents_dir = tmp_path / ".agents" / "atlas"
    agents_dir.mkdir(parents=True)
    cfg_file = agents_dir / "config.yaml"
    cfg_file.write_text("html_backend: svg\n", encoding="utf-8")

    # CLI flag beats config
    assert render_view.resolve_backend(cli_backend="d2-clean", workspace_dir=tmp_path) == "d2-clean"

    # Env beats config
    monkeypatch.setenv("ATLAS_HTML_BACKEND", "mermaid")
    assert render_view.resolve_backend(cli_backend=None, workspace_dir=tmp_path) == "mermaid"

    # Config beats default
    monkeypatch.delenv("ATLAS_HTML_BACKEND", raising=False)
    assert render_view.resolve_backend(cli_backend=None, workspace_dir=tmp_path) == "svg"

    # Default is d2
    empty_dir = tmp_path / "empty_ws"
    empty_dir.mkdir()
    assert render_view.resolve_backend(cli_backend=None, workspace_dir=empty_dir) == "d2"


def test_missing_d2_degrades_visibly_to_legacy_svg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ir = _sample_ir()
    ir_file = tmp_path / "ir.json"
    ir_file.write_text(json.dumps(ir), encoding="utf-8")
    out_dir = tmp_path / "out_html"

    # Force d2 unavailable by pointing PATH to empty directory
    empty_bin = tmp_path / "nobin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.setenv("D2_NO_NIX", "1")

    # Monkeypatch load_d2_modules to return (None, None) simulating missing viz d2 module
    monkeypatch.setattr(ir_to_d2, "load_d2_modules", lambda: (None, None))

    rc = render_view.main([
        "--ir", str(ir_file),
        "--slug", "atlas-fallback-test",
        "--out-dir", str(out_dir),
        "--json",
    ])
    assert rc == 0
    captured = capsys.readouterr()
    assert "warning: d2 unavailable; fell back to legacy SVG" in captured.err

    meta = json.loads(captured.out)
    assert meta.get("path")
    out_files = list(out_dir.glob("*.html"))
    assert len(out_files) == 1
    content = out_files[0].read_text(encoding="utf-8")
    assert "<svg" in content
    assert "prefers-color-scheme: dark" in content


@pytest.mark.skipif(not _HAS_D2_BIN or not _HAS_VIZ_D2, reason="d2 binary or visualization:d2 unavailable")
def test_50_node_synthetic_ir_compile_latency(tmp_path: Path) -> None:
    nodes = []
    edges = []
    for i in range(50):
        nid = f"service:node-{i:02d}"
        parent = f"service:node-{i // 5 * 5:02d}" if i % 5 != 0 else None
        nodes.append({
            "id": nid,
            "kind": "service",
            "label": f"Node {i}",
            "summary": f"Service component {i}",
            "layer": i % 3,
            "lens": "swe",
            "parent": parent,
            "overlays": {"diff": {"status": "added" if i % 4 == 0 else "unchanged"}},
            "provenance": [{"path": f"src/node_{i}.py"}],
        })
        if i > 0:
            edges.append({
                "id": f"edge:node-{i - 1:02d}-to-{i:02d}",
                "source": f"service:node-{i - 1:02d}",
                "target": nid,
                "relation": "flows_to",
            })

    large_ir = {
        "schema_version": 1,
        "workspace": {"name": "Synthetic50"},
        "lenses": ["swe"],
        "nodes": nodes,
        "edges": edges,
        "decisions": [],
        "warnings": [],
    }

    t0 = time.perf_counter()
    d2_code = ir_to_d2.project_ir_to_d2(large_ir)
    t_proj = time.perf_counter() - t0
    assert t_proj < 0.5

    t1 = time.perf_counter()
    bundle = _D2_CLI.compile_boards(d2_code, tmp_path, options=_D2_CLI.CompileOptions(layout="elk", sketch=True))
    t_comp = time.perf_counter() - t1
    assert t_comp < 4.0  # Confirms sub-linear/fast compilation (<3s nominal, 4s budget for CI/VM load)
    assert len(bundle.boards) >= 1


def test_d2_variable_interpolation_escaped(tmp_path: Path) -> None:
    ir = _sample_ir()
    ir["nodes"][0]["label"] = "Node with ${SECRET_VAR}"
    ir["nodes"][0]["summary"] = "Summary with ${LEAK_ME} and $PLAIN_VAR"
    d2_code = ir_to_d2.project_ir_to_d2(ir)

    # Emitted D2 escapes \$
    assert r"\${SECRET_VAR}" in d2_code
    assert r"\${LEAK_ME}" in d2_code
    assert r"\$PLAIN_VAR" in d2_code

    if _HAS_VIZ_D2:
        # Prepend vars block defining SECRET_VAR and LEAK_ME
        wrapped_d2 = (
            'vars: {\n  SECRET_VAR: "LEAKED_VALUE_123"\n  LEAK_ME: "LEAKED_VALUE_456"\n}\n'
            + d2_code
        )
        bundle = _D2_CLI.compile_boards(
            wrapped_d2,
            tmp_path,
            options=_D2_CLI.CompileOptions(layout="elk", sketch=False),
        )
        all_svg = "".join(b.svg for b in bundle.boards)
        assert "LEAKED_VALUE_123" not in all_svg
        assert "LEAKED_VALUE_456" not in all_svg
        assert "${SECRET_VAR}" in all_svg
    elif _HAS_D2_BIN:
        wrapped_d2 = (
            'vars: {\n  SECRET_VAR: "LEAKED_VALUE_123"\n  LEAK_ME: "LEAKED_VALUE_456"\n}\n'
            + d2_code
        )
        d2_file = tmp_path / "test_var.d2"
        d2_file.write_text(wrapped_d2, encoding="utf-8")
        out_dir = tmp_path / "out_var"
        out_dir.mkdir(exist_ok=True)
        subprocess.run(["d2", str(d2_file), str(out_dir)], check=True, capture_output=True)
        all_svg = "".join(f.read_text(encoding="utf-8") for f in out_dir.glob("*.svg"))
        assert "LEAKED_VALUE_123" not in all_svg
        assert "LEAKED_VALUE_456" not in all_svg
        assert "${SECRET_VAR}" in all_svg


def test_d2_id_newlines_and_control_chars_escaped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1. Direct test of escape_d2_id
    raw_id = "service:node\nwith\rnewline\r\nand$dollar\x00\x08\x1f\x7f"
    escaped_id = ir_to_d2.escape_d2_id(raw_id)
    assert "\n" not in escaped_id
    assert "\r" not in escaped_id
    assert "\x00" not in escaped_id
    assert "\x08" not in escaped_id
    assert "\x1f" not in escaped_id
    assert "\x7f" not in escaped_id
    assert escaped_id == r'"service:node\nwith\rnewline\r\nand\$dollar"'

    # 2. Projection test: node ID with newlines / carriage returns safely projected onto one line
    ir = _sample_ir()
    ir["nodes"][0]["id"] = "infra:cluster\n01\rnode"
    ir["nodes"][1]["parent"] = "infra:cluster\n01\rnode"
    ir["edges"][0]["source"] = "infra:host-01"

    monkeypatch.setattr(atlas_ir, "validate_ir", lambda doc: [])
    d2_code = ir_to_d2.project_ir_to_d2(ir)

    # Node header is safely emitted on one line
    assert r'"infra:cluster\n01\rnode": {' in d2_code
    for line in d2_code.splitlines():
        if "infra:cluster" in line:
            assert line.endswith("{") or "->" in line or line.strip().startswith('"infra:cluster')

    if _HAS_VIZ_D2:
        bundle = _D2_CLI.compile_boards(
            d2_code,
            tmp_path,
            options=_D2_CLI.CompileOptions(layout="elk", sketch=False),
        )
        assert len(bundle.boards) >= 1
    elif _HAS_D2_BIN:
        d2_file = tmp_path / "test_id.d2"
        d2_file.write_text(d2_code, encoding="utf-8")
        out_dir = tmp_path / "out_id"
        out_dir.mkdir(exist_ok=True)
        proc = subprocess.run(["d2", str(d2_file), str(out_dir)], capture_output=True)
        assert proc.returncode == 0


def test_export_docs_rejects_intermediate_symlink(tmp_path: Path) -> None:
    ir = _sample_ir()

    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    symlink_parent = tmp_path / "symlink_parent"
    symlink_parent.symlink_to(real_parent)

    target_docs_dir = symlink_parent / "diagrams"

    with pytest.raises(ir_to_d2.SafetyError, match="symlink"):
        ir_to_d2.export_docs(ir, target_docs_dir, slug="atlas")

    # Nothing should be created or written inside real_parent
    assert list(real_parent.iterdir()) == []

