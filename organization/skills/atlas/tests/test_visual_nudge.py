"""Tests for organization/hooks/visual-nudge.py (positive and adversarial)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[3] / "hooks" / "visual-nudge.py"


def _run_hook(payload: dict | str, env_extra: dict[str, str] | None = None) -> tuple[int, str]:
    env = os.environ.copy()
    env.pop("ATLAS_VISUAL_MODE", None)
    if env_extra:
        env.update(env_extra)
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    res = subprocess.run(
        [sys.executable, str(HOOK)],
        input=raw,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    return res.returncode, res.stdout.strip()


def test_prompt_triggers_on_infra_architecture_and_ows(tmp_path: Path) -> None:
    for prompt in (
        "Explain the kubernetes ingress architecture",
        "Review .agents/workflows/rollout-flow.yaml floors",
        "Check blast radius of tf/net/01-vpc changes",
    ):
        rc, out = _run_hook({"session_id": "s1", "cwd": str(tmp_path), "prompt": prompt})
        assert rc == 0
        data = json.loads(out)
        assert data["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
        assert "organization:atlas" in data["hookSpecificOutput"]["additionalContext"]


def test_prompt_stays_silent_on_routine_questions_and_slash_commands(tmp_path: Path) -> None:
    for prompt in (
        "fix typo in line 12",
        "what time is it?",
        "/organization:visual-mode off",
        "run pytest",
    ):
        rc, out = _run_hook({"session_id": "s2", "cwd": str(tmp_path), "prompt": prompt})
        assert rc == 0
        assert out == ""


def test_config_yaml_and_env_off_disable_hook(tmp_path: Path) -> None:
    cfg = tmp_path / ".agents" / "atlas" / "config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("visual_mode: off\n", encoding="utf-8")

    rc, out = _run_hook({"session_id": "s3", "cwd": str(tmp_path), "prompt": "Explain OWS architecture"})
    assert rc == 0
    assert out == ""

    # Env override re-enables strict mode even when config.yaml says off
    rc, out = _run_hook(
        {"session_id": "s3", "cwd": str(tmp_path), "prompt": "explain helper function"},
        env_extra={"ATLAS_VISUAL_MODE": "strict"},
    )
    assert rc == 0
    assert "organization:atlas" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_edit_hook_fires_once_per_session_on_structural_paths(tmp_path: Path) -> None:
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    env = {"TMPDIR": str(tmpdir)}

    # Non-structural path stays silent
    rc, out = _run_hook(
        {"session_id": "ed1", "cwd": str(tmp_path), "tool_name": "Edit", "tool_input": {"file_path": "src/util.py"}},
        env_extra=env,
    )
    assert rc == 0 and out == ""

    # First structural edit nudges
    rc, out = _run_hook(
        {
            "session_id": "ed1",
            "cwd": str(tmp_path),
            "tool_name": "Edit",
            "tool_input": {"file_path": "/repo/k8s/apps/gateway.yaml"},
        },
        env_extra=env,
    )
    assert rc == 0
    assert json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PreToolUse"

    # Second structural edit in same session stays silent (throttled)
    rc, out = _run_hook(
        {
            "session_id": "ed1",
            "cwd": str(tmp_path),
            "tool_name": "Write",
            "tool_input": {"file_path": "/repo/tf/net/main.tf"},
        },
        env_extra=env,
    )
    assert rc == 0 and out == ""


def test_malformed_input_and_symlink_marker_fail_open(tmp_path: Path) -> None:
    rc, out = _run_hook("not-valid-json{{{")
    assert rc == 0 and out == ""

    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep", encoding="utf-8")
    (tmpdir / "atlas-visual-edit-sym").symlink_to(victim)

    rc, out = _run_hook(
        {
            "session_id": "sym",
            "cwd": str(tmp_path),
            "tool_name": "Edit",
            "tool_input": {"file_path": "/repo/.agents/workflows/run.yaml"},
        },
        env_extra={"TMPDIR": str(tmpdir)},
    )
    assert rc == 0
    assert out == ""
    assert victim.read_text(encoding="utf-8") == "keep"
