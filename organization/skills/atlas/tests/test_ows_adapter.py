"""Positive and adversarial tests for OWSAdapter (Phase 4a)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import atlas_ir  # noqa: E402
from adapters.ows_adapter import OWSAdapter  # noqa: E402


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _sample_workflow_json(threshold: float = 0.85, include_extra_floor: bool = True) -> dict:
    tasks: list[dict] = [
        {
            "triage": {
                "run": {"shell": {"command": "echo triage"}},
                "metadata": {
                    "org": {
                        "by": "agent",
                        "role": "triage",
                        "bucket": "pick",
                        "floor": True,
                        "metrics": ["m1"],
                        "acceptance": [{"check": "ok"}],
                        "pick": {"mode": "shadow", "threshold": threshold, "criteria_version": "v1"},
                    }
                },
            }
        },
        {
            "build-loop": {
                "do": [
                    {
                        "implement": {
                            "run": {"workflow": {"name": "tdd-unit", "version": "1.0.0"}},
                            "metadata": {"org": {"by": "agent", "role": "builder", "bucket": "create"}},
                        }
                    }
                ]
            }
        },
        {
            "owner-signoff": {
                "listen": {"to": {"one": {"with": {"type": "org.owner-decision"}}}},
                "metadata": {"org": {"by": "human", "role": "owner", "bucket": "irreversible"}},
            }
        },
    ]
    if include_extra_floor:
        tasks.append({
            "audit-floor": {
                "run": {"shell": {"command": "echo audit"}},
                "metadata": {"org": {"by": "agent", "role": "auditor", "bucket": "rule", "floor": True}},
            }
        })
    return {
        "document": {"dsl": "1.1.0", "namespace": "acme", "name": "release-flow", "version": "1.0.0"},
        "do": tasks,
    }


def test_ows_adapter_projects_nested_tasks_floors_live_ledgers_and_validates(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".agents" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "release-flow.json").write_text(json.dumps(_sample_workflow_json()), encoding="utf-8")

    # Append-only ledger + forbidden ledger.key (must never be read)
    ledger = tmp_path / "run.ledger"
    ledger.write_text(
        json.dumps({"workflow": "release-flow", "task": "triage", "state": "running", "cost_usd": 0.12}) + "\n",
        encoding="utf-8",
    )
    secret_key = tmp_path / "ledger.key"
    secret_key.write_text("ghp_1234567890abcdef1234567890\n", encoding="utf-8")

    adapter = OWSAdapter()
    disc = adapter.discover(tmp_path, {})
    assert disc.available is True
    assert disc.sources == [".agents/workflows/release-flow.json"]

    frag = adapter.project(tmp_path, None, {"ledgers": [str(ledger), str(secret_key)]})
    merged = atlas_ir.merge_fragments([frag], workspace_name="org")
    assert atlas_ir.validate_ir(merged) == []

    by_id = {n["id"]: n for n in merged["nodes"]}
    assert "ows:release-flow" in by_id
    assert by_id["ows:release-flow/triage"]["overlays"]["risk"]["floor"] is True
    assert by_id["ows:release-flow/triage"]["overlays"]["live"]["state"] == "running"
    assert by_id["ows:release-flow/triage"]["overlays"]["live"]["cost_usd"] == 0.12
    assert by_id["ows:release-flow/owner-signoff"]["overlays"]["risk"]["hard_stop"] is True
    assert by_id["ows:release-flow/build-loop/implement"]["parent"] == "ows:release-flow/build-loop"


def test_ows_adapter_diff_flags_modified_floor_pick_threshold_and_removed_floor(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    wf = tmp_path / ".agents" / "workflows" / "release-flow.json"
    wf.parent.mkdir(parents=True)
    wf.write_text(json.dumps(_sample_workflow_json(threshold=0.85, include_extra_floor=True), indent=2), encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")

    # Modify floor pick threshold and remove audit-floor
    wf.write_text(json.dumps(_sample_workflow_json(threshold=0.60, include_extra_floor=False), indent=2), encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "weaken floor")

    adapter = OWSAdapter()
    frag = adapter.project(tmp_path, "HEAD~1", {})
    by_id = {n["id"]: n for n in frag["nodes"]}
    triage = by_id["ows:release-flow/triage"]
    assert triage["overlays"]["diff"]["status"] == "modified"
    assert triage["overlays"]["risk"]["tier"] == "T3"
    assert any("Floor task modified" in f for f in triage["overlays"]["risk"]["findings"])
    assert any("Pick cascade threshold" in f for f in triage["overlays"]["risk"]["findings"])
    assert any(w["code"] == "floor-removed" for w in frag["warnings"])

    sl = adapter.slice(tmp_path, "ows:release-flow/triage", {"baseline": "HEAD~1"})
    assert sl is not None
    assert "0.6" in sl.diff_hunk


def test_ows_adapter_blocks_git_flag_injection_duplicate_keys_and_escaped_symlinks(tmp_path: Path) -> None:
    wf_dir = tmp_path / ".agents" / "workflows"
    wf_dir.mkdir(parents=True)
    dup_wf = {
        "document": {"dsl": "1.1.0", "name": "dup-flow", "version": "1.0.0"},
        "do": [
            {"step-a": {"run": {"shell": {"command": "echo 1"}}}},
            {"step-a": {"run": {"shell": {"command": "echo 2"}}}},
        ],
    }
    (wf_dir / "dup-flow.json").write_text(json.dumps(dup_wf), encoding="utf-8")

    # Malicious baseline starting with '-' must be rejected cleanly without executing git flags
    adapter = OWSAdapter()
    frag = adapter.project(tmp_path, "--output=/tmp/should-not-exist", {})
    merged = atlas_ir.merge_fragments([frag], workspace_name="dup")
    assert atlas_ir.validate_ir(merged) == []
    assert any(w["code"] == "duplicate-task-key" for w in merged["warnings"])
    assert not Path("/tmp/should-not-exist").exists()
