"""Unit E: the extra-read class. A read tool that serves no op (`get_task_relations`, `list_task_comments`) is
listed in the transport's `allow` and described under `reads`; the validator accepts it, the guard treats it as a
read, and the hook records its reply like any planned call. Nothing in the class can write."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402
import tracker_profile as pf  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402


@pytest.fixture
def kdoc():
    return copy.deepcopy(__import__("yaml").safe_load(tk.PROFILE_PATH.read_text(encoding="utf-8")))


def mcp_of(doc):
    return next(t for t in doc["transports"] if t["name"] == "mcp")


def rejected(doc) -> str:
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    return str(exc.value)


def test_the_kaneo_profile_validates_with_its_extra_reads(kdoc):
    pf.validate_profile(kdoc)
    assert set(mcp_of(kdoc)["reads"]) == {"get_task_relations", "list_task_comments"}


def test_an_allowed_tool_serving_no_op_and_not_read_listed_is_still_refused(kdoc):
    del mcp_of(kdoc)["reads"]["get_task_relations"]
    assert "serves no op" in rejected(kdoc)


@pytest.mark.parametrize("change,needle", [
    (lambda t: t["reads"].update(get_task_comments_x={"params": {"taskId": "{item}"}}), "not in allow"),
    (lambda t: (t["allow"].append("delete_note_list"), t["reads"].update(delete_note_list={"params": {"taskId": "{item}"}})),
     "never a read"),
    (lambda t: t["reads"]["get_task_relations"]["params"].update(removeId="{item}"), "removes"),
    (lambda t: t["reads"]["get_task_relations"]["params"].update(status="{status}"), "forbidden field"),
    (lambda t: t["reads"].update(get_task={"params": {"taskId": "{item}"}}), "serves an op"),
    (lambda t: (t["deny"].append("list_task_comments")), "both allowed and denied"),
    (lambda t: t["reads"]["get_task_relations"].pop("params"), "params"),
    (lambda t: t["reads"]["get_task_relations"].update(extra=1), "extra"),
], ids=["not-allowed", "destructive-name", "remove-key", "forbidden-field", "op-tool", "denied", "no-params", "unknown-key"])
def test_reads_validation(kdoc, change, needle):
    change(mcp_of(kdoc))
    assert needle in rejected(kdoc)


def test_reads_belong_to_an_mcp_transport(kdoc):
    gh = pf.load_profile(GROOM_DIR / "adapters" / "github.yaml")
    doc = copy.deepcopy(gh)
    next(t for t in doc["transports"] if t["name"] == "gh")["reads"] = {"x": {"params": {"a": "{item}"}}}
    assert "reads" in rejected(doc)


@pytest.mark.parametrize("mode", ["none", "read-only", "write"])
def test_the_guard_allows_an_extra_read_in_every_mode(tmp_path, mode):
    prof = pf.load_profile(tk.PROFILE_PATH)
    run = None if mode == "none" else guard.start_run(prof, transport="mcp", server="kaneo", scope=["p"], state_dir=tmp_path, mode=mode)
    run = guard.load_active_run(tmp_path) if run else None
    for tool in ("get_task_relations", "list_task_comments"):
        assert guard.decide(tk.mcp(tool, taskId=tk.tid(9)), prof, run)["decision"] == "allow", tool


@pytest.mark.parametrize("call,rule", [
    (tk.mcp("get_task_relations", taskId=tk.tid(1), status="done"), "forbidden-field"),
    (tk.mcp("get_task_relations", taskId=tk.tid(1), extra="x"), "forbidden-field"),
    (tk.mcp("get_task_relations", taskId={"a": 1}), "forbidden-field"),
    (tk.mcp("get_task_relations", taskId=True), "forbidden-field"),
], ids=["status", "extra-param", "object", "bool"])
def test_an_extra_read_is_typed_like_any_call(call, rule):
    prof = pf.load_profile(tk.PROFILE_PATH)
    assert guard.decide(call, prof, None)["rule"] == rule


def test_an_extra_read_never_unlocks_a_write(tmp_path):
    """The class is a read of the tracker, not a read of an item: no read-set entry comes of it."""
    prof = pf.load_profile(tk.PROFILE_PATH)
    run = guard.start_run(prof, mode="write", transport="mcp", server="kaneo", scope=["p"], state_dir=tmp_path)
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__get_task_relations",
               "tool_input": {"taskId": tk.tid(1)}, "tool_response": [{"type": "text", "text": "[]"}]}
    guard.hook_main(__import__("json").dumps(payload), {"GROOM_STATE_DIR": str(tmp_path)})
    call = tk.mcp("create_task_comment", taskId=tk.tid(1), content="x")
    assert guard.decide(call, prof, guard.load_active_run(tmp_path), trusted_sources=(guard.HOOK_SOURCE,))["rule"] == "read-before-write"


def test_a_batch_may_plan_extra_reads_and_the_hook_stores_their_replies(tmp_path):
    prof = pf.load_profile(tk.PROFILE_PATH)
    run = guard.start_run(prof, transport="mcp", server="kaneo", scope=["p"], state_dir=tmp_path, mode="read-only")
    [a, b] = guard.open_batch(run["run_id"], [{"tool": "get_task_relations", "args": {"taskId": tk.tid(1)}},
                                              {"tool": "list_task_comments", "args": {"taskId": tk.tid(1)}}], state_dir=tmp_path)
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__get_task_relations",
               "tool_input": {"taskId": tk.tid(1)}, "tool_response": [{"type": "text", "text": "[]"}]}
    guard.hook_main(__import__("json").dumps(payload), {"GROOM_STATE_DIR": str(tmp_path)})
    assert guard.load_replies(run["run_id"], state_dir=tmp_path)[a["id"]]["value"] == []
    assert b["id"] not in guard.load_replies(run["run_id"], state_dir=tmp_path)


def test_render_read_builds_the_planned_call_from_the_reads_template():
    prof = pf.load_profile(tk.PROFILE_PATH)
    assert pf.render_read(prof, "get_task_relations", item=tk.tid(3)) == {
        "transport": "mcp", "op": "extra_read", "tool": "get_task_relations", "args": {"taskId": tk.tid(3)}}
    with pytest.raises(pf.ProfileError):
        pf.render_read(prof, "update_task", item=tk.tid(3))
