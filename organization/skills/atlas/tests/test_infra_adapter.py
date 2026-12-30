"""Positive and adversarial tests for InfraAdapter (Phase 4b) and atlas_build.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import atlas_build  # noqa: E402
import atlas_ir  # noqa: E402
from adapters.infra_adapter import InfraAdapter  # noqa: E402


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _fireworks_topology(include_broken_ref: bool = False) -> dict:
    gw_refs = [{"path": "k8s/apps/gateway.yaml", "line": 1, "end_line": 3}]
    if include_broken_ref:
        gw_refs = [{"path": "k8s/apps/missing.yaml", "line": 99}]
    return {
        "schema_version": 1,
        "mode": "architecture",
        "style": 9,
        "title": "Platform Topology",
        "containers": [
            {"id": "host-01", "label": "host-01", "subtitle": "Hypervisor host in dc-1"},
        ],
        "nodes": [
            {
                "id": "apps-cluster",
                "parent": "host-01",
                "c4_type": "container",
                "label": "apps-cluster",
                "description": "Workload Kubernetes cluster",
                "technology": "Kubernetes",
                "source_refs": [{"path": "tf/06-k8s-apps/main.tf", "line": 1, "end_line": 2}],
            },
            {
                "id": "llm-gateway",
                "parent": "host-01",
                "c4_type": "container",
                "label": "LLM Gateway",
                "description": "Proxies model calls over internal TLS",
                "technology": "gateway",
                "source_refs": gw_refs,
            },
        ],
        "arrows": [
            {
                "id": "apps-to-gw",
                "source": "apps-cluster",
                "target": "llm-gateway",
                "label": "LLM API",
                "protocol": "HTTPS",
                "source_refs": [{"path": "k8s/apps/gateway.yaml", "line": 1}],
            }
        ],
        "removal_refs": {"legacy-proxy": [{"path": "k8s/old.yaml", "line": 1}]},
    }


def _seed_infra_repo(tmp_path: Path, *, broken_ref: bool = False) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "tf" / "06-k8s-apps").mkdir(parents=True)
    (tmp_path / "tf" / "06-k8s-apps" / "main.tf").write_text("# k8s apps\nresource {}\n", encoding="utf-8")
    (tmp_path / "k8s" / "apps").mkdir(parents=True)
    (tmp_path / "k8s" / "apps" / "gateway.yaml").write_text("kind: Deployment\nmetadata:\n  name: gw\n", encoding="utf-8")
    (tmp_path / "docs" / "decisions").mkdir(parents=True)
    (tmp_path / "docs" / "decisions" / "cluster-upgrades.md").write_text(
        "---\ntitle: Zero VM replacement on cluster upgrades\nstatus: accepted\n---\nApplies to apps-cluster.\n",
        encoding="utf-8",
    )
    topo = tmp_path / ".agents" / "atlas" / "topology.json"
    topo.parent.mkdir(parents=True)
    topo.write_text(json.dumps(_fireworks_topology(include_broken_ref=broken_ref), indent=2), encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init infra")


def test_infra_adapter_projects_fireworks_json_git_diff_tofu_replace_and_adrs(tmp_path: Path) -> None:
    _seed_infra_repo(tmp_path)

    # Modify gateway.yaml to exercise git diff overlay
    (tmp_path / "k8s" / "apps" / "gateway.yaml").write_text(
        "kind: Deployment\nmetadata:\n  name: gw\n  labels:\n    v: '2'\n", encoding="utf-8"
    )
    # Provide a tofu plan with a destructive VM replacement on apps-cluster
    tofu_plan = tmp_path / ".agents" / "atlas" / "tofu-plan.json"
    tofu_plan.write_text(
        json.dumps({
            "resource_changes": [
                {
                    "address": "module.k8s_apps.vm_instance.apps_cluster_cp",
                    "change": {"actions": ["delete", "create"]},
                }
            ]
        }),
        encoding="utf-8",
    )

    adapter = InfraAdapter()
    assert adapter.discover(tmp_path, {}).available is True
    frag = adapter.project(tmp_path, "HEAD", {})
    merged = atlas_ir.merge_fragments([frag], workspace_name="infra")
    assert atlas_ir.validate_ir(merged) == []

    by_id = {n["id"]: n for n in merged["nodes"]}
    assert by_id["infra:apps-cluster"]["parent"] == "infra:host-01"
    assert by_id["infra:apps-cluster"]["overlays"]["diff"]["status"] == "replaced"
    assert by_id["infra:apps-cluster"]["overlays"]["risk"]["tier"] == "T3"
    assert by_id["infra:apps-cluster"]["overlays"]["risk"]["hard_stop"] is True
    assert by_id["infra:llm-gateway"]["overlays"]["diff"]["status"] == "modified"
    assert any(d["id"] == "adr:cluster-upgrades" and "infra:apps-cluster" in d["governs"] for d in merged["decisions"])
    assert any(w["code"] == "removed-element" for w in merged["warnings"])

    sl = adapter.slice(tmp_path, "infra:llm-gateway", {})
    assert sl is not None
    assert "infra:apps-cluster" in sl.neighbors
    assert any(s["path"] == "k8s/apps/gateway.yaml" for s in sl.snippets)


def test_infra_adapter_flags_broken_source_refs_as_stale_never_silent_green(tmp_path: Path) -> None:
    _seed_infra_repo(tmp_path, broken_ref=True)
    frag = InfraAdapter().project(tmp_path, None, {})
    by_id = {n["id"]: n for n in frag["nodes"]}
    gw = by_id["infra:llm-gateway"]
    assert gw["overlays"]["diff"]["status"] == "stale"
    assert any("missing source_ref file" in f for f in gw["overlays"]["risk"]["findings"])


def test_atlas_build_cli_combines_ows_and_infra_adapters(tmp_path: Path) -> None:
    _seed_infra_repo(tmp_path)
    wf = tmp_path / ".agents" / "workflows" / "rollout-flow.json"
    wf.parent.mkdir(parents=True)
    wf.write_text(
        json.dumps({
            "document": {"dsl": "1.1.0", "name": "rollout-flow", "version": "1.0.0"},
            "do": [{"check-plan": {"run": {"shell": {"command": "tofu plan"}}, "metadata": {"org": {"floor": True}}}}],
        }),
        encoding="utf-8",
    )
    out_ir = tmp_path / "merged.json"
    rc = atlas_build.main(["--workspace", str(tmp_path), "--out", str(out_ir)])
    assert rc == 0
    doc = json.loads(out_ir.read_text(encoding="utf-8"))
    assert {"design", "infra", "ows"}.issubset(set(doc["lenses"]))
    assert atlas_ir.validate_ir(doc) == []


def test_infra_adapter_blocks_symlink_topology_outside_tofu_plan_git_flags_and_secret_slices(tmp_path: Path) -> None:
    _seed_infra_repo(tmp_path)
    outside = tmp_path / "outside-plan.json"
    outside.write_text(
        json.dumps({"resource_changes": [{"address": "apps_cluster", "change": {"actions": ["delete", "create"]}}]}),
        encoding="utf-8",
    )
    # Absolute custom tofu_plan path outside workspace must be ignored
    frag = InfraAdapter().project(tmp_path, "--output=/tmp/pwn-infra", {"tofu_plan": str(outside)})
    by_id = {n["id"]: n for n in frag["nodes"]}
    assert by_id["infra:apps-cluster"].get("overlays", {}).get("diff", {}).get("status") != "replaced"
    assert not Path("/tmp/pwn-infra").exists()

    # Symlink custom topology_path must be ignored
    sym = tmp_path / "sym-topo.json"
    sym.symlink_to(tmp_path / ".agents" / "atlas" / "topology.json")
    assert InfraAdapter().discover(tmp_path, {"topology_path": "sym-topo.json"}).sources == [".agents/atlas/topology.json"]

    # Secret filenames in source_refs must not be read into ContextSlice snippets
    env_file = tmp_path / ".env.local"
    env_file.write_text("SECRET_TOKEN=supersecret\n", encoding="utf-8")
    topo = tmp_path / ".agents" / "atlas" / "topology.json"
    data = json.loads(topo.read_text(encoding="utf-8"))
    data["nodes"][1]["source_refs"] = [{"path": ".env.local", "line": 1}]
    topo.write_text(json.dumps(data), encoding="utf-8")
    sl = InfraAdapter().slice(tmp_path, "infra:llm-gateway", {})
    assert sl is not None
    assert sl.snippets == []
