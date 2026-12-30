"""Positive and adversarial tests for the #/atlas lens mounted in organization:status."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from status_testlib import TESTS, fixture_argv, load

gen = load("gen")
serve = load("serve")


def _rich_atlas_ir() -> dict:
    return {
        "schema_version": 1,
        "workspace": {"name": "demo-infra", "baseline": "origin/main", "head": "HEAD"},
        "lenses": ["infra", "memory", "ows"],
        "nodes": [
            {
                "id": "infra:host-01",
                "lens": "infra",
                "kind": "host",
                "label": "host-01",
                "summary": "Hypervisor host running clusters and service VMs.",
                "layer": 0,
                "attributes": {"ip": "192.168.1.10"},
                "provenance": [{"path": ".agents/atlas/topology.json", "start_line": 1, "end_line": 30}],
            },
            {
                "id": "infra:apps-cluster",
                "lens": "infra",
                "kind": "cluster",
                "parent": "infra:host-01",
                "label": "apps-cluster",
                "summary": "Workload Kubernetes cluster on LAN.",
                "layer": 1,
                "provenance": [{"path": "tf/dc1/06-k8s-apps/main.tf", "start_line": 1, "end_line": 40}],
                "overlays": {
                    "diff": {"status": "modified", "summary": "Kubernetes v1.32 bump"},
                    "risk": {"tier": "T2", "findings": ["Verify zero VM replacement"]},
                    "memory": {"count": 1, "conflict": True, "refs": ["mem:llm-wiki/cluster-crds"]},
                },
            },
            {
                "id": "infra:llm-gateway",
                "lens": "infra",
                "kind": "service",
                "parent": "infra:apps-cluster",
                "label": "LLM Gateway",
                "summary": "Routes model calls over verified internal TLS.",
                "layer": 2,
                "attributes": {"hostname": "llm.internal.example"},
                "provenance": [{"path": "k8s/apps/gateway/app.yaml", "start_line": 1}],
                "overlays": {"diff": {"status": "added"}, "risk": {"tier": "T1"}},
            },
            {
                "id": "ows:rollout-flow/rollout",
                "lens": "ows",
                "kind": "task",
                "label": "Rollout Layer 2",
                "summary": "Runs cluster update workflow with pre-checks.",
                "layer": 1,
                "provenance": [{"path": ".agents/workflows/rollout-flow.yaml", "start_line": 10}],
                "overlays": {
                    "live": {"state": "running", "cost_usd": 0.35},
                    "risk": {"tier": "T2", "floor": True},
                },
            },
        ],
        "edges": [
            {
                "id": "ows-to-apps",
                "source": "ows:rollout-flow/rollout",
                "target": "infra:apps-cluster",
                "relation": "flows_to",
                "label": "upgrades",
            }
        ],
        "decisions": [
            {
                "id": "adr:cluster-zero-replace",
                "title": "Zero VM replacement on cluster upgrades",
                "status": "accepted",
                "hinge": True,
                "summary": "Confirm tofu plan reports zero VM replacements before apply.",
                "rejected_footnotes": ["In-place recreate rejected due to local state loss."],
                "governs": ["infra:apps-cluster"],
                "provenance": [{"path": "docs/decisions/cluster-upgrades.md"}],
            }
        ],
        "memory": [
            {
                "id": "mem:llm-wiki/cluster-crds",
                "provider": "llm-wiki",
                "title": "Pre-apply CRDs before chart upgrade",
                "summary": "Prior upgrade stalled when CRDs lagged the chart.",
                "source_kind": "memory",
                "updated_at": "2026-12-01",
                "conflict": True,
                "links": ["infra:apps-cluster"],
                "uri": "wiki/infra/cluster-crds.md",
            }
        ],
        "warnings": [],
    }


def test_atlas_gen_render_and_routes_via_node(tmp_path: Path) -> None:
    ir_path = tmp_path / "atlas-ir.json"
    ir_path.write_text(json.dumps(_rich_atlas_ir()), encoding="utf-8")
    data_dir = tmp_path / "state"

    rc = gen.main(fixture_argv(data_dir) + ["--atlas-ir", str(ir_path)])
    assert rc == 0
    assert (data_dir / "data" / "atlas.json").is_file()

    node = shutil.which("node")
    if not node:
        pytest.skip("node not on PATH")

    # Run full render.test.js across all routes including #/atlas, lens filters, zoom frames, and drawers
    res = subprocess.run(
        [node, str(TESTS / "render.test.js"), str(data_dir / "data" / "data.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    # Verify zoom parent/Escape chain, searchIndex, and overlay toggles directly
    probe = subprocess.run(
        [
            node,
            "-e",
            """
const fs = require('fs'), vm = require('vm');
global.G = require(process.argv[1]);
const V = require(process.argv[2]);
const sb = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sb);
const D = sb.window.ORG_DATA;
const rLeaf = V.parse('#/atlas/z/infra%3Aapps-cluster/n/infra%3Allm-gateway');
if (rLeaf.view !== 'atlas' || rLeaf.zoom !== 'infra:apps-cluster' || rLeaf.sel !== 'infra:llm-gateway') throw new Error('parse fail');
if (V.parent(rLeaf, D) !== '#/atlas/z/infra%3Aapps-cluster') throw new Error('parent sel fail');
const rZoom = V.parse('#/atlas/z/infra%3Aapps-cluster');
if (V.parent(rZoom, D) !== '#/atlas/z/infra%3Ahost-01') throw new Error('parent zoom fail');
const idx = V.searchIndex(D);
if (!idx.some(x => x.label.includes('LLM Gateway'))) throw new Error('searchIndex missing node');
if (!idx.some(x => x.label.includes('Pre-apply CRDs'))) throw new Error('searchIndex missing memory');
const htmlOn = V.render(V.parse('#/atlas/z/infra%3Ahost-01/n/infra%3Aapps-cluster'), D, { width: 1200, overlays: { diff: true, live: true, risk: true, memory: true } });
if (!htmlOn.includes('Recalled memory (non-authoritative)') || !htmlOn.includes('Zero VM replacement')) throw new Error('drawer missing sections');
const htmlNoMem = V.render(V.parse('#/atlas/z/infra%3Ahost-01/n/infra%3Aapps-cluster'), D, { width: 1200, overlays: { diff: true, live: true, risk: true, memory: false } });
if (htmlNoMem.includes('Recalled memory (non-authoritative)')) throw new Error('memory toggle did not hide memory');
""",
            str(TESTS.parent / "assets" / "js" / "graph.js"),
            str(TESTS.parent / "assets" / "js" / "views.js"),
            str(data_dir / "data" / "data.js"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr


def test_atlas_api_security_and_invalid_ir_rejection(tmp_path: Path) -> None:
    ir_path = tmp_path / "atlas-ir.json"
    ir_path.write_text(json.dumps(_rich_atlas_ir()), encoding="utf-8")
    data_dir = tmp_path / "state"
    assert gen.main(fixture_argv(data_dir) + ["--atlas-ir", str(ir_path)]) == 0

    args = serve.parse(fixture_argv(data_dir) + ["--atlas-ir", str(ir_path), "--port", "0"])
    srv = serve.make_server(args)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # Valid loopback request succeeds with hardened headers
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/atlas", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert resp.getheader("X-Frame-Options") == "DENY"
        assert resp.getheader("X-Content-Type-Options") == "nosniff"
        assert resp.getheader("Cache-Control") == "no-store"
        assert body["workspace"]["name"] == "demo-infra"
        conn.close()

        # Foreign Origin / Sec-Fetch-Site blocked with 403
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "GET",
            "/api/atlas",
            headers={"Host": f"127.0.0.1:{port}", "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 403
        conn.close()

        # Tampered secret-bearing IR (including inside an invalid structural field) rejected with 422 and zero leakage
        bad = _rich_atlas_ir()
        bad["nodes"][0]["id"] = "bad ghp_1234567890abcdef1234567890"
        ir_path.write_text(json.dumps(bad), encoding="utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/atlas", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        err_text = resp.read().decode("utf-8")
        assert resp.status == 422
        assert "ghp_" not in err_text
        conn.close()

        # Replacing IR file with a symlink post-startup is refused via O_NOFOLLOW (404)
        victim = tmp_path / "victim.json"
        victim.write_text(json.dumps(_rich_atlas_ir()), encoding="utf-8")
        ir_path.unlink()
        ir_path.symlink_to(victim)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/atlas", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 404
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_atlas_ir_rejects_symlink_in_config(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_rich_atlas_ir()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    data_dir = tmp_path / "state"
    with pytest.raises(SystemExit):
        serve.parse(fixture_argv(data_dir) + ["--atlas-ir", str(link), "--port", "0"])


def test_atlas_ask_pins_and_promote_http_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    ir_path = tmp_path / "atlas-ir.json"
    ir_path.write_text(json.dumps(_rich_atlas_ir()), encoding="utf-8")
    data_dir = tmp_path / "state"
    assert gen.main(fixture_argv(data_dir) + ["--atlas-ir", str(ir_path)]) == 0

    stub = tmp_path / "stub_cli.py"
    stub.write_text("import sys; _ = sys.stdin.read(); print('Cited answer from live truth')\n", encoding="utf-8")

    args = serve.parse(
        fixture_argv(data_dir) + ["--atlas-ir", str(ir_path), "--atlas-workspace", str(ws), "--port", "0"]
    )
    srv = serve.make_server(args)
    srv.app.atlas_llm_config = {"driver": "local-cli", "cli_command": [shutil.which("python3") or "python3", str(stub)]}
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        hdrs = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}

        # POST /api/atlas/ask
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/atlas/ask", body=json.dumps({"node_id": "infra:apps-cluster", "probe": "explain-diff"}), headers=hdrs)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert "Cited answer" in data["answer"]
        conn.close()

        # POST + GET /api/atlas/pins
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/atlas/pins", body=json.dumps({"node_id": "infra:apps-cluster", "kind": "flag", "note": "Check VM replace"}), headers=hdrs)
        resp = conn.getresponse()
        pin = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 201 and pin["seq"] == 1
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/atlas/pins?node_id=infra%3Aapps-cluster", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        listed = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200 and len(listed["pins"]) == 1
        conn.close()

        # POST /api/atlas/promote returns staged_only draft without writing disk
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/atlas/promote",
            body=json.dumps({"provider": "repo-adrs", "target_kind": "adr", "title": "Check VM", "summary": "Always plan", "node_id": "infra:apps-cluster"}),
            headers=hdrs,
        )
        resp = conn.getresponse()
        staged = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200 and staged["staged_only"] is True
        assert not (ws / staged["target_path"]).exists()
        conn.close()

        # Foreign Origin blocked with 403
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/atlas/pins", body="{}", headers={**hdrs, "Origin": "https://evil.example"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 403
        conn.close()

        # Invalid node_id rejected with 400 before slicing
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/atlas/ask", body=json.dumps({"node_id": "../escape"}), headers=hdrs)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 400
        conn.close()

        # Failing CLI returns 502 with generic message and zero subprocess stderr leakage
        fail_stub = tmp_path / "fail_cli.py"
        fail_stub.write_text("import sys; sys.stderr.write('INTERNAL_TRACEBACK_SENTINEL'); sys.exit(1)\n", encoding="utf-8")
        srv.app.atlas_llm_config = {"driver": "local-cli", "cli_command": [shutil.which("python3") or "python3", str(fail_stub)]}
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", "/api/atlas/ask", body=json.dumps({"node_id": "infra:apps-cluster", "probe": "explain-diff"}), headers=hdrs)
        resp = conn.getresponse()
        err_body = resp.read().decode("utf-8")
        assert resp.status == 502
        assert "INTERNAL_TRACEBACK_SENTINEL" not in err_body
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
