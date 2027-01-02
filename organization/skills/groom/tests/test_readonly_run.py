"""Unit B: a read-only MCP run has a guard run too, so the hook sees its calls, and that run never unlocks a write.

The hook denies by what a run file says; a read-only run file carries `mode: read-only`. A prior read in
the same run (recorded by the hook) unlocks nothing there: the write tools are denied whatever was read.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402
import session  # noqa: E402
import tracker_profile as pf  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402
import test_session as ts  # noqa: E402
from test_session import isolated  # noqa: E402,F401  (autouse: a private state directory)

SD_ENV = "GROOM_STATE_DIR"
TASK = tk.tid(1)


@pytest.fixture
def prof():
    return pf.load_profile(tk.PROFILE_PATH)


def start(prof, tmp_path, mode, *read):
    kw = {} if mode is None else {"mode": mode}
    run = guard.start_run(prof, transport="mcp", server=tk.SERVER, scope=[tk.SCOPE], state_dir=tmp_path, **kw)
    for task in read:
        guard.record_read(run["run_id"], f"{tk.SCOPE}#{task}", None, state_dir=tmp_path, source="hook")
    return guard.load_active_run(tmp_path)


WRITES = [
    ("update_task", {"taskId": TASK, "title": "x"}),
    ("create_task_comment", {"taskId": TASK, "content": "x"}),
    ("create_task_relation", {"sourceTaskId": tk.tid(2), "targetTaskId": TASK, "relationType": "subtask"}),
    ("attach_label_to_task", {"taskId": TASK, "labelId": "label0001"}),
]


def test_a_run_has_a_mode_and_read_only_is_the_default(prof, tmp_path):
    assert start(prof, tmp_path / "a", "read-only")["mode"] == "read-only"
    assert start(prof, tmp_path / "b", None)["mode"] == "read-only"
    assert start(prof, tmp_path / "c", "write")["mode"] == "write"


def test_an_unknown_mode_is_refused(prof, tmp_path):
    with pytest.raises(guard.GuardError):
        guard.start_run(prof, transport="mcp", server=tk.SERVER, scope=[tk.SCOPE], state_dir=tmp_path, mode="admin")


@pytest.mark.parametrize("tool,args", WRITES, ids=[w[0] for w in WRITES])
def test_a_read_only_run_denies_every_write_even_after_a_read_of_the_item(prof, tmp_path, tool, args):
    """Adversarial: the hook-recorded read of the task would unlock this write in a write run."""
    run = start(prof, tmp_path, "read-only", TASK, tk.tid(2))
    call = {"transport": "mcp", "tool": tool, "args": args}
    verdict = guard.decide(call, prof, run, trusted_sources=(guard.HOOK_SOURCE,))
    assert (verdict["decision"], verdict["rule"]) == ("deny", "read-only-run")
    twin = start(prof, tmp_path / "w", "write", TASK, tk.tid(2))
    assert guard.decide(call, prof, twin, trusted_sources=(guard.HOOK_SOURCE,))["decision"] == "allow"


def test_a_read_only_run_still_allows_the_reads(prof, tmp_path):
    run = start(prof, tmp_path, "read-only")
    for op in ("list_items", "get_item"):
        call = pf.render_call(prof, "mcp", op, **tk.VALUES)
        assert guard.decide(call, prof, run)["decision"] == "allow", op


def test_a_read_only_run_is_denied_a_write_by_the_hook_process_path(prof, tmp_path):
    start(prof, tmp_path, "read-only", TASK)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "mcp__kaneo__update_task",
               "tool_input": {"taskId": TASK, "title": "x"}}
    out = json.loads(guard.hook_main(json.dumps(payload), {SD_ENV: str(tmp_path)}))
    assert "read-only-run" in out["hookSpecificOutput"]["permissionDecisionReason"]
    payload["tool_name"], payload["tool_input"] = "mcp__kaneo__get_task", {"taskId": TASK}
    assert guard.hook_main(json.dumps(payload), {SD_ENV: str(tmp_path)}) == ""


def test_the_write_preflight_refuses_a_read_only_run(prof, tmp_path):
    run = start(prof, tmp_path, "read-only")
    verdict = guard.write_mode_preflight(run, self_check_ok=True, lock_fresh=True)
    assert (verdict["decision"], verdict["rule"]) == ("deny", "no-guard-marker")


def test_a_run_file_without_a_mode_is_a_write_run(prof, tmp_path):
    """Only write runs existed before `mode`: the safe reading of an old run file keeps its write semantics
    (and its write-mode checks), it never turns a write run into an unchecked one."""
    run = start(prof, tmp_path, None)
    path = tmp_path / guard.RUNS_DIR / f"{run['run_id']}.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["mode"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    old = guard.load_active_run(tmp_path)
    assert guard.run_mode(old) == "write"
    assert guard.write_mode_preflight(old, self_check_ok=True, lock_fresh=True)["decision"] == "allow"


def test_an_unknown_mode_in_a_run_file_is_read_as_read_only(prof, tmp_path):
    assert guard.run_mode({"mode": "surprise"}) == "read-only"


def test_prepare_run_starts_a_read_only_guard_run_for_mcp_and_finish_ends_it(tmp_path):
    h = ts.Harness(tmp_path)
    run = h.prepare("read-only")
    live = guard.load_active_run(h.sd)
    assert (live["mode"], live["run_id"], live["transport"]) == ("read-only", run.run_id, "mcp")
    assert guard.write_mode_preflight(live, self_check_ok=True, lock_fresh=True)["decision"] == "deny"
    session.finish(run)
    assert guard.load_active_run(h.sd) is None


def test_a_write_run_cannot_start_while_a_read_only_run_is_live(tmp_path):
    h = ts.Harness(tmp_path)
    h.prepare("read-only")
    with pytest.raises(session.SessionError):
        h.prepare("write")
