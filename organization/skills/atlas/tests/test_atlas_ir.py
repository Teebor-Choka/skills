"""Positive and adversarial tests for Canonical Atlas Graph IR v1 and --ir rendering."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import atlas_ir  # noqa: E402
import render_view  # noqa: E402

SCHEMA_PATH = ATLAS_DIR / "schemas" / "atlas-ir.schema.json"


def _ows_fragment() -> dict:
    return {
        "lenses": ["ows"],
        "nodes": [
            {
                "id": "ows:rollout-flow/rollout",
                "lens": "ows",
                "kind": "task",
                "label": "Rollout Layer 2",
                "summary": "Upgrade Talos cluster nodes after pre-checks.",
                "layer": 1,
                "provenance": [{"path": ".agents/workflows/rollout-flow.yaml", "start_line": 12, "end_line": 40}],
                "overlays": {
                    "live": {"state": "running", "cost_usd": 0.42},
                    "risk": {"tier": "T2", "floor": True},
                },
            }
        ],
        "edges": [
            {
                "id": "ows-touches-apps",
                "source": "ows:rollout-flow/rollout",
                "target": "infra:apps-cluster",
                "relation": "flows_to",
                "label": "upgrades",
            }
        ],
        "decisions": [],
    }


def _infra_fragment() -> dict:
    return {
        "lenses": ["infra"],
        "nodes": [
            {
                "id": "infra:host-01",
                "lens": "infra",
                "kind": "container",
                "label": "host-01",
                "summary": "Hypervisor host running clusters and service VMs.",
                "layer": 0,
                "provenance": [{"path": ".agents/atlas/topology.json", "start_line": 1, "end_line": 25}],
            },
            {
                "id": "infra:apps-cluster",
                "lens": "infra",
                "kind": "cluster",
                "parent": "infra:host-01",
                "label": "apps-cluster",
                "summary": "Workload Kubernetes cluster on LAN.",
                "layer": 1,
                "provenance": [{"path": "tf/dc1/06-k8s-apps/main.tf", "start_line": 1}],
                "overlays": {
                    "diff": {"status": "modified", "summary": "Kubernetes v1.32 bump", "stats": {"files": 2, "insertions": 8, "deletions": 4}},
                    "risk": {"tier": "T2"},
                },
            },
        ],
        "edges": [],
        "decisions": [
            {
                "id": "adr:cluster-zero-replace",
                "title": "Zero VM replacement on cluster upgrades",
                "status": "accepted",
                "hinge": True,
                "summary": "Verify tofu plan shows zero VM replacements before applying.",
                "rejected_footnotes": ["In-place recreate rejected due to node-local storage data loss."],
                "governs": ["infra:apps-cluster"],
                "provenance": [{"path": "docs/decisions/cluster-upgrades.md"}],
            }
        ],
    }


def _memory_fragment() -> dict:
    return {
        "lenses": ["memory"],
        "nodes": [],
        "edges": [],
        "memory": [
            {
                "id": "mem:wiki/cluster-upgrade-lesson",
                "provider": "llm-wiki",
                "title": "Pre-apply CRDs before helm upgrade",
                "summary": "Previous upgrade stalled when ingress CRDs lagged chart version.",
                "source_kind": "memory",
                "updated_at": "2026-12-01",
                "conflict": True,
                "links": ["infra:apps-cluster"],
                "uri": "wiki/infra/cluster-upgrade-lesson.md",
            }
        ],
    }


def test_merge_is_deterministic_stitches_cross_adapter_edges_and_matches_json_schema() -> None:
    m1 = atlas_ir.merge_fragments(
        [_ows_fragment(), _infra_fragment(), _memory_fragment()],
        workspace_name="infra",
        baseline="origin/main",
        head="HEAD",
    )
    m2 = atlas_ir.merge_fragments(
        [_memory_fragment(), _infra_fragment(), _ows_fragment()],
        workspace_name="infra",
        baseline="origin/main",
        head="HEAD",
    )
    assert json.dumps(m1, sort_keys=True) == json.dumps(m2, sort_keys=True)
    assert atlas_ir.validate_ir(m1) == []
    assert [e["id"] for e in m1["edges"]] == ["ows-touches-apps"]

    # Memory overlay attached onto linked infra node
    apps_node = next(n for n in m1["nodes"] if n["id"] == "infra:apps-cluster")
    assert apps_node["overlays"]["memory"]["count"] == 1
    assert apps_node["overlays"]["memory"]["conflict"] is True

    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=m1, schema=schema)


def test_render_view_accepts_ir_and_parent_zoom(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    merged = atlas_ir.merge_fragments([_ows_fragment(), _infra_fragment()], workspace_name="infra")
    ir_file = tmp_path / "ir.json"
    ir_file.write_text(json.dumps(merged), encoding="utf-8")
    out_dir = tmp_path / "views"

    rc = render_view.main(["--ir", str(ir_file), "--slug", "l0", "--out-dir", str(out_dir), "--json"])
    assert rc == 0
    html_l0 = Path(json.loads(capsys.readouterr().out)["path"]).read_text(encoding="utf-8")
    assert "host-01" in html_l0
    assert "FLOOR" in html_l0

    rc_zoom = render_view.main(
        ["--ir", str(ir_file), "--parent", "infra:host-01", "--slug", "l1", "--out-dir", str(out_dir), "--json"]
    )
    assert rc_zoom == 0
    html_l1 = Path(json.loads(capsys.readouterr().out)["path"]).read_text(encoding="utf-8")
    assert "apps-cluster" in html_l1


def test_rejects_parent_cycles_and_disallowed_uris() -> None:
    bad = {
        "schema_version": 1,
        "workspace": {"name": "w"},
        "lenses": ["swe"],
        "nodes": [
            {"id": "swe:a", "lens": "swe", "kind": "mod", "label": "A", "summary": "a", "parent": "swe:b"},
            {"id": "swe:b", "lens": "swe", "kind": "mod", "label": "B", "summary": "b", "parent": "swe:a"},
            {"id": "javascript:alert(1)", "lens": "swe", "kind": "mod", "label": "X", "summary": "x"},
        ],
        "edges": [],
    }
    errs = atlas_ir.validate_ir(bad)
    assert any("cycle" in e for e in errs)
    assert any("invalid canonical URI" in e for e in errs)


def test_rejects_unsafe_provenance_and_secret_patterns_without_leaking_secret() -> None:
    fake_token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
    bad = {
        "schema_version": 1,
        "workspace": {"name": "w"},
        "lenses": ["infra"],
        "nodes": [
            {
                "id": "infra:gw",
                "lens": "infra",
                "kind": "service",
                "label": "Gateway",
                "summary": f"uses token {fake_token}",
                "provenance": [{"path": "../../etc/passwd"}, {"path": "/etc/shadow"}],
            }
        ],
        "edges": [],
    }
    errs = atlas_ir.validate_ir(bad)
    assert any("safe repo-relative path" in e for e in errs)
    assert any("secret pattern detected (github-token)" in e for e in errs)
    assert all(fake_token not in e for e in errs)


def test_merge_turns_dangling_cross_adapter_edges_into_warnings() -> None:
    merged = atlas_ir.merge_fragments([_ows_fragment()], workspace_name="only-ows")
    assert atlas_ir.validate_ir(merged) == []
    assert merged["edges"] == []
    assert any(w["code"] == "dangling-edge" for w in merged["warnings"])
