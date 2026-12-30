"""Positive and adversarial tests for SWEAdapter, DesignAdapter, pr_summary, and MeshMemoryProvider (Phase 6)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import atlas_build  # noqa: E402
import atlas_ir  # noqa: E402
import memory_protocol as mp  # noqa: E402
import mesh_memory as mm  # noqa: E402
import pr_summary  # noqa: E402
from adapters.design_adapter import DesignAdapter  # noqa: E402
from adapters.swe_adapter import SWEAdapter  # noqa: E402


def _init_git(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)


def test_swe_adapter_manifests_docs_api_changed_and_missing_test_risk(tmp_path: Path) -> None:
    _init_git(tmp_path)
    (tmp_path / "crates" / "core" / "src").mkdir(parents=True)
    (tmp_path / "crates" / "api" / "src").mkdir(parents=True)
    (tmp_path / "docs" / "components").mkdir(parents=True)

    (tmp_path / "crates" / "core" / "Cargo.toml").write_text('[package]\nname = "core"\nversion = "0.1.0"\n', encoding="utf-8")
    (tmp_path / "crates" / "core" / "src" / "lib.rs").write_text("pub fn route() -> u8 { 1 }\n", encoding="utf-8")
    (tmp_path / "crates" / "api" / "Cargo.toml").write_text(
        '[package]\nname = "api"\nversion = "0.1.0"\n\n[dependencies]\ncore = { path = "../core" }\n',
        encoding="utf-8",
    )
    (tmp_path / "crates" / "api" / "src" / "handler.rs").write_text("fn handle() {}\n", encoding="utf-8")
    (tmp_path / "docs" / "components" / "core.md").write_text("# Core Engine\n\nRouting primitives.\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    # Modify public API in crates/core/src/lib.rs without adding/modifying tests
    (tmp_path / "crates" / "core" / "src" / "lib.rs").write_text("pub fn route(x: u8) -> u8 { x }\n", encoding="utf-8")

    adapter = SWEAdapter()
    disc = adapter.discover(tmp_path, {})
    assert disc.available is True

    frag = adapter.project(tmp_path, None, {})
    merged = atlas_ir.merge_fragments([frag], workspace_name="demo")
    assert atlas_ir.validate_ir(merged) == []

    core_node = next(n for n in merged["nodes"] if n["id"] == "swe:core")
    assert core_node["overlays"]["diff"]["status"] == "api-changed"
    assert core_node["overlays"]["risk"]["tier"] == "T2"
    assert any("without accompanying test changes" in f for f in core_node["overlays"]["risk"]["findings"])
    assert any(e["source"] == "swe:api" and e["target"] == "swe:core" for e in merged["edges"])

    # Adversarial: malicious baseline starting with '-' must not cause flag injection
    frag_safe = adapter.project(tmp_path, "--output=/tmp/pwn", {})
    assert frag_safe["lenses"] == ["swe"]


def test_swe_adapter_codebase_graph_symlink_and_secret_slice_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"nodes":[{"id":"x"}]}', encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / ".agents" / "atlas").mkdir(parents=True)
    (ws / ".agents" / "atlas" / "codebase-graph.json").symlink_to(outside)

    adapter = SWEAdapter()
    assert adapter.discover(ws, {}).available is False

    # Valid codebase-graph pointing to a .env file must skip slicing the secret file
    (ws / ".agents" / "atlas" / "codebase-graph.json").unlink()
    (ws / ".env").write_text("TOKEN=ghp_1234567890abcdef1234567890\n", encoding="utf-8")
    (ws / ".agents" / "atlas" / "codebase-graph.json").write_text(
        json.dumps({"nodes": [{"id": "auth", "path": ".env", "summary": "Auth module"}], "edges": []}),
        encoding="utf-8",
    )
    sl = adapter.slice(ws, "swe:auth", {})
    assert sl is not None
    assert all(s["path"] != ".env" for s in sl.snippets)
    assert "ghp_" not in json.dumps(sl.snippets)


def test_design_adapter_work_package_hinge_blast_radius_and_rejected_alternatives(tmp_path: Path) -> None:
    pkg = tmp_path / "docs" / "design" / "atlas-v1"
    pkg.mkdir(parents=True)
    (pkg / "proposal.md").write_text("---\ntitle: Atlas Visual Engine\n---\n\nVisual-first architecture explorer.\n", encoding="utf-8")
    (pkg / "status-units.json").write_text(
        json.dumps({
            "units": [
                {"id": "ir", "title": "Graph IR", "status": "done", "depends_on": []},
                {"id": "shell", "title": "Loopback Shell", "status": "in_progress", "depends_on": ["ir"]},
                {"id": "bridge", "title": "LLM Bridge", "status": "pending", "depends_on": ["shell"]},
            ]
        }),
        encoding="utf-8",
    )
    (pkg / "decision-log.md").write_text(
        "## D1: Canonical URI Scheme\n"
        "Status: open\n"
        "Hinge decision governing `ir` across all adapters.\n"
        "- Rejected: ad-hoc per-adapter IDs\n",
        encoding="utf-8",
    )

    adapter = DesignAdapter()
    assert adapter.discover(tmp_path, {}).available is True
    frag = adapter.project(tmp_path, None, {})
    merged = atlas_ir.merge_fragments([frag], workspace_name="design-ws")
    assert atlas_ir.validate_ir(merged) == []

    dec = next(d for d in merged["decisions"] if d["id"] == "adr:atlas-v1/d1")
    assert dec["hinge"] is True
    assert dec["rejected_footnotes"] == ["ad-hoc per-adapter IDs"]
    # Transitive blast radius: ir -> shell -> bridge
    assert set(dec["governs"]) == {"design:atlas-v1/ir", "design:atlas-v1/shell", "design:atlas-v1/bridge"}

    bridge = next(n for n in merged["nodes"] if n["id"] == "design:atlas-v1/bridge")
    assert bridge["overlays"]["risk"]["tier"] == "T2"
    assert any("unresolved hinge decision" in f for f in bridge["overlays"]["risk"]["findings"])


def test_pr_summary_compact_mermaid_escaping_and_atlas_build_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "docs" / "design" / "demo").mkdir(parents=True)
    (tmp_path / "docs" / "design" / "demo" / "proposal.md").write_text(
        '---\ntitle: Demo "Quoted" <script>\n---\n\nSummary text.\n',
        encoding="utf-8",
    )
    (tmp_path / "docs" / "design" / "demo" / "decision-log.md").write_text(
        "## D1: Storage\nStatus: open\nHinge decision.\n",
        encoding="utf-8",
    )
    rc = atlas_build.main(["--workspace", str(tmp_path), "--pr-summary", "--max-nodes", "6"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "## Atlas Summary:" in out
    assert "```mermaid" in out
    assert "flowchart TD" in out
    assert "<script>" not in out
    assert "### Open hinge decisions" in out

    # Symlinked IR refused by pr_summary CLI
    real_ir = tmp_path / "real.json"
    real_ir.write_text("{}", encoding="utf-8")
    link_ir = tmp_path / "link.json"
    link_ir.symlink_to(real_ir)
    assert pr_summary.main(["--ir", str(link_ir)]) == 2


def test_mesh_memory_provider_allowlist_fail_open_and_staged_promote() -> None:
    # Unallowlisted / HTTP endpoint denied cleanly by both provider and MemoryHub
    bad_http = mm.MeshMemoryProvider(
        name="mesh-bad",
        endpoint="http://memory.internal.example",
        allowed_endpoints=["https://memory.internal.example"],
    )
    assert bad_http.probe().status == "denied"
    with pytest.raises(PermissionError):
        bad_http.query(["infra:host-01"], ["host-01"])
    with pytest.raises(PermissionError):
        bad_http.draft_promote(mp.PromotionDraft(target_kind="memory", title="Note", summary="Body"))

    # Allowlisted but unreachable HTTPS endpoint fails open as offline within deadline
    offline = mm.MeshMemoryProvider(
        name="demo-mesh",
        endpoint="https://127.0.0.1:1",
        allowed_endpoints=["https://127.0.0.1:1"],
    )
    hub = mp.MemoryHub(allowed_endpoints=["https://127.0.0.1:1"], timeout_ms=250)
    hub.register(offline)
    statuses = hub.probe_all()
    assert statuses[0].status == "offline"
    items, q_statuses = hub.query_all(["infra:host-01"], ["host-01"])
    assert items == []
    assert q_statuses[0].status in ("connected", "offline")

    staged = hub.stage_promotion(
        "demo-mesh",
        mp.PromotionDraft(target_kind="memory", title="Note", summary="Secret ghp_1234567890abcdef1234567890", node_ids=["infra:host-01"]),
    )
    assert staged["staged_only"] is True
    assert "ghp_" not in staged["payload"]["summary"]
    assert "[REDACTED:github-token]" in staged["payload"]["summary"]


def test_adversarial_mermaid_backslash_lens_injection_and_redirect_denial() -> None:
    # Backslash and table-breaking lens strings are sanitized in pr_summary
    ir_doc = {
        "schema_version": 1,
        "workspace": {"name": "demo"},
        "lenses": ["swe", "evil|row\n|injected|"],
        "nodes": [
            {
                "id": "swe:a",
                "lens": "swe",
                "kind": "module",
                "label": 'Module A \\',
                "summary": "A",
                "layer": 1,
                "overlays": {"diff": {"status": "modified"}},
            }
        ],
        "edges": [],
        "decisions": [],
        "memory": [],
        "warnings": [],
    }
    md = pr_summary.render_pr_summary(ir_doc)
    assert "\\" not in md
    assert "evil|row" not in md

    # _NoRedirectHandler refuses HTTP 302 redirects
    import urllib.error
    import urllib.request

    handler = mm._NoRedirectHandler()
    req = urllib.request.Request("https://memory.internal.example/health")
    with pytest.raises(urllib.error.HTTPError, match="redirects are disallowed"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/")
