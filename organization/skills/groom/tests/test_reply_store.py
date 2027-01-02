"""Unit C: the step batch and the reply store in the hook (MCP step protocol, INV-8, INV-9, INV-10).

`start` plans a batch of independent read calls; the hook lets through exactly those calls while the batch is
open, denies every other call on the tracker server, and stores each planned call's reply (PostToolUse) under
its entry id. The agent never relays a reply. Every row of the adversarial table is a way a reply could get
into the store that the planner did not ask for, or stay out of it unnoticed.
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
import tracker_profile as pf  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402

PROJECT = "proj0000000000000000000001"
LIST_P1 = {"projectId": PROJECT, "page": 1, "limit": 100}
LIST_P2 = {"projectId": PROJECT, "page": 2, "limit": 100}
TASK_ID = "cm0task00000000000000001x"  # the shape of a real id: opaque, lowercase, digits


class Hook:
    def __init__(self, tmp_path, prof):
        self.sd = tmp_path
        self.run = guard.start_run(prof, transport="mcp", server="kaneo", scope=[PROJECT], state_dir=tmp_path,
                                   mode="read-only")
        self.id = self.run["run_id"]
        self.prof = prof

    def env(self):
        return {"GROOM_STATE_DIR": str(self.sd)}

    def batch(self, *calls):
        return guard.open_batch(self.id, [{"tool": t, "args": a} for t, a in calls], state_dir=self.sd)

    def pre(self, tool, args, server="kaneo"):
        payload = {"hook_event_name": "PreToolUse", "tool_name": f"mcp__{server}__{tool}", "tool_input": args}
        out = guard.hook_main(json.dumps(payload), self.env())
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""

    def post(self, tool, args, response, server="kaneo", named=None):
        payload = {"hook_event_name": "PostToolUse", "tool_name": f"mcp__{server}__{tool}", "tool_input": args,
                   "tool_response": response, "mcp_server": {"name": named or server, "source": "user"}}
        assert guard.hook_main(json.dumps(payload), self.env()) == ""

    def replies(self):
        return guard.load_replies(self.id, state_dir=self.sd)


def blocks(obj) -> list:
    return [{"type": "text", "text": json.dumps(obj)}]


@pytest.fixture
def hk(tmp_path):
    return Hook(tmp_path, pf.load_profile(tk.PROFILE_PATH))


def test_the_planned_call_passes_and_its_reply_is_stored_under_the_entry_id(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    assert hk.pre("list_tasks", LIST_P1) == ""
    assert hk.replies() == {}  # not read yet: no record at all, which is not the same as an empty reply
    hk.post("list_tasks", LIST_P1, blocks({"data": {"columns": []}, "pagination": {"totalPages": 1}}))
    rec = hk.replies()[entry["id"]]
    assert rec["kind"] == "ok" and rec["value"]["pagination"]["totalPages"] == 1
    assert (rec["tool"], rec["args"]) == ("list_tasks", LIST_P1)


def test_an_empty_array_reply_is_a_stored_empty_reply_not_a_missing_one(hk):
    [entry] = hk.batch(("get_task", {"taskId": TASK_ID}))
    hk.post("get_task", {"taskId": TASK_ID}, [{"type": "text", "text": "[]"}])
    assert hk.replies()[entry["id"]] == dict(hk.replies()[entry["id"]], kind="ok", value=[])


def test_an_array_reply_is_kept_as_an_array(hk):
    [entry] = hk.batch(("get_task", {"taskId": TASK_ID}))
    rows = [{"id": "r1", "relationType": "subtask"}]
    hk.post("get_task", {"taskId": TASK_ID}, blocks(rows))
    assert hk.replies()[entry["id"]]["value"] == rows


# ---- adversarial: what must not get in, or must not pass ----------------------------------------------


def test_an_extra_list_call_is_denied_while_a_batch_is_open_and_its_reply_is_not_stored(hk):
    hk.batch(("list_tasks", LIST_P1))
    assert "unplanned-call" in hk.pre("list_tasks", LIST_P2)
    hk.post("list_tasks", LIST_P2, blocks({"data": {}}))  # a call that ran anyway (another permission path)
    assert hk.replies() == {}


def test_any_tracker_tool_is_denied_while_a_batch_is_open_even_an_allowed_read(hk):
    hk.batch(("list_tasks", LIST_P1))
    assert "unplanned-call" in hk.pre("get_task", {"taskId": TASK_ID})
    assert "unplanned-call" in hk.pre("update_task", {"taskId": TASK_ID, "title": "x"})


def test_a_replayed_call_is_denied_and_its_second_reply_does_not_replace_the_first(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, blocks({"first": True}))
    assert "replayed-call" in hk.pre("list_tasks", LIST_P1)
    hk.post("list_tasks", LIST_P1, blocks({"second": True}))
    assert hk.replies()[entry["id"]]["value"] == {"first": True}


@pytest.mark.parametrize("args", [
    {**LIST_P1, "limit": 101},
    {**LIST_P1, "relatedPage": 1},
    {"projectId": PROJECT, "page": 1},
    {**LIST_P1, "page": "1"},
    {**LIST_P1, "projectId": PROJECT + "x"},
], ids=["value", "extra-field", "missing-field", "type", "other-project"])
def test_args_differing_by_one_field_are_not_the_planned_call(hk, args):
    hk.batch(("list_tasks", LIST_P1))
    assert "unplanned-call" in hk.pre("list_tasks", args)
    hk.post("list_tasks", args, blocks({"x": 1}))
    assert hk.replies() == {}


def test_a_reply_from_another_server_is_not_stored_and_the_call_is_not_bound(hk):
    hk.batch(("list_tasks", LIST_P1))
    assert hk.pre("list_tasks", LIST_P1, server="other") == ""  # not the tracker: the hook does not gate it
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}), server="other")
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}), named="other")  # the payload names another server
    assert hk.replies() == {}


def test_an_oversize_reply_is_recorded_as_refused_without_its_content(hk, monkeypatch):
    monkeypatch.setattr(guard, "MAX_REPLY_BYTES", 200)
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, blocks({"pad": "x" * 500}))
    rec = hk.replies()[entry["id"]]
    assert rec["kind"] == "refused" and "size" in rec["reason"] and "value" not in rec


SPILL = ("Error: result (99,750 characters across 2,803 lines) exceeds maximum allowed tokens. Output has been saved "
         "to /tmp/mcp-kaneo-list_tasks.txt\nFormat: Plain text")


def test_the_host_spill_notice_is_oversize_and_names_the_page_size(hk):
    """Issue #270: a reply the host saved to a file is too large, not merely unparseable."""
    kind, value, reason = guard.parse_reply(SPILL)
    assert kind == "refused" and value is None
    assert "page size" in reason and "too large" in reason


def test_text_that_is_not_json_and_not_the_spill_notice_stays_malformed(hk):
    assert guard.parse_reply("Internal Server Error")[0] == "malformed"


def test_a_malformed_reply_is_recorded_as_malformed(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, [{"type": "text", "text": "not json at all"}])
    rec = hk.replies()[entry["id"]]
    assert rec["kind"] == "malformed" and "value" not in rec


@pytest.mark.parametrize("resp", [None, "", [], [{"type": "image", "data": "x"}], 42],
                         ids=["none", "empty-string", "no-blocks", "no-text-block", "number"])
def test_a_reply_with_no_text_is_malformed_not_empty(hk, resp):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, resp)
    assert hk.replies()[entry["id"]]["kind"] == "malformed"


def test_an_error_reply_is_stored_as_an_error_and_keeps_no_text(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, {"isError": True, "content": [{"type": "text", "text": "boom detail"}]})
    rec = hk.replies()[entry["id"]]
    assert rec["kind"] == "error" and "value" not in rec and "boom" not in json.dumps(rec)


def test_a_secret_shaped_string_is_withheld_and_never_reaches_disk(hk):
    secret = "gh" + "p_" + "Ab1" * 12
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, blocks({"data": {"description": f"the token is {secret}", "title": "fine"}}))
    rec = hk.replies()[entry["id"]]
    assert rec["kind"] == "ok" and rec["withheld"] == 1 and rec["value"]["data"] == {"description": guard.WITHHELD, "title": "fine"}
    assert all(secret not in p.read_text(encoding="utf-8") for p in hk.sd.rglob("*") if p.is_file())


def test_realistic_cuid_ids_and_timestamps_pass_the_secret_scan(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    task = {"id": TASK_ID, "projectId": PROJECT, "createdAt": "2026-11-01T10:20:30.123Z", "title": "Fix login"}
    hk.post("list_tasks", LIST_P1, blocks({"data": {"columns": [{"id": "col00000000000000000000001", "tasks": [task]}]}}))
    assert hk.replies()[entry["id"]]["kind"] == "ok"


def test_the_batch_refuses_a_write_call_a_duplicate_and_an_oversize_plan(hk):
    with pytest.raises(guard.GuardError):
        hk.batch(("update_task", {"taskId": TASK_ID, "title": "x"}))
    with pytest.raises(guard.GuardError):
        hk.batch(("list_tasks", LIST_P1), ("list_tasks", LIST_P1))
    with pytest.raises(guard.GuardError):
        hk.batch(*[("get_task", {"taskId": f"t{n:024d}"}) for n in range(guard.MAX_BATCH + 1)])
    with pytest.raises(guard.GuardError):
        hk.batch(("delete_task", {"taskId": TASK_ID}))


def test_closing_the_batch_returns_the_tracker_to_the_normal_guard(hk):
    hk.batch(("list_tasks", LIST_P1))
    guard.close_batch(hk.id, state_dir=hk.sd)
    assert hk.pre("list_tasks", LIST_P2) == ""  # an ordinary read again
    assert "read-only-run" in hk.pre("update_task", {"taskId": TASK_ID, "title": "x"})


def test_finishing_the_run_removes_the_store(hk):
    [entry] = hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}))
    guard.finish_run(hk.id, state_dir=hk.sd)
    assert guard.load_batch(hk.id, state_dir=hk.sd) is None and guard.load_replies(hk.id, state_dir=hk.sd) == {}


def test_another_session_is_not_gated_and_stores_nothing(tmp_path):
    prof = pf.load_profile(tk.PROFILE_PATH)
    run = guard.start_run(prof, transport="mcp", server="kaneo", scope=[PROJECT], state_dir=tmp_path,
                          mode="read-only", session_id="s1")
    guard.open_batch(run["run_id"], [{"tool": "list_tasks", "args": LIST_P1}], state_dir=tmp_path)
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": LIST_P1,
               "tool_response": blocks({"x": 1}), "session_id": "s2"}
    assert guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(tmp_path)}) == ""
    assert guard.load_replies(run["run_id"], state_dir=tmp_path) == {}


# ---- the known routes to the store are denied (string matching: see references/adapter-kaneo.md, not a sandbox) ----


def _files(hk):
    hk.batch(("list_tasks", LIST_P1))
    hk.post("list_tasks", LIST_P1, blocks({"x": 1}))
    return [p for p in hk.sd.rglob("*") if p.is_file() and hk.id in str(p) and p.suffix == ".json"]


def test_the_store_files_exist_under_the_run_id_the_guard_protects(hk):
    names = {p.name for p in _files(hk)}
    assert f"{hk.id}{guard.BATCH_SUFFIX}" in names and any(n.startswith("b1c0") for n in names)


@pytest.mark.parametrize("tool,field", [("Read", "file_path"), ("Write", "file_path"), ("Edit", "file_path"),
                                        ("Grep", "path"), ("Glob", "path")])
def test_file_tools_on_the_state_directory_are_denied(hk, tool, field):
    files = _files(hk)
    for target in (str(hk.sd), str(files[0]), str(hk.sd / guard.RUNS_DIR)):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {field: target, "pattern": "x"}}
        out = guard.hook_main(json.dumps(payload), hk.env())
        assert out and "state-protected" in out, (tool, target)


def test_a_glob_pattern_naming_the_state_directory_is_denied(hk):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Glob", "tool_input": {"pattern": f"{hk.sd}/runs/*"}}
    assert "state-protected" in guard.hook_main(json.dumps(payload), hk.env())


def test_bash_naming_a_store_file_is_denied(hk):
    files = _files(hk)
    for command in (f"cat {files[0]}", f"cat {hk.sd}/runs/{hk.id}.replies/b1c0.json", "ls $GROOM_STATE_DIR/runs"):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        assert "state-protected" in guard.hook_main(json.dumps(payload), hk.env()), command


def test_file_tools_elsewhere_pass(hk):
    _files(hk)
    for tool, field in (("Read", "file_path"), ("Grep", "path"), ("Glob", "path")):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {field: "/work/tree/x.py"}}
        assert guard.hook_main(json.dumps(payload), hk.env()) == "", tool


def test_a_relative_path_into_the_state_directory_is_denied(hk, monkeypatch):
    _files(hk)
    monkeypatch.chdir(hk.sd)
    for tool, field, value in (("Grep", "path", "runs"), ("Read", "file_path", f"runs/{hk.id}.json"), ("Glob", "path", ".")):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {field: value}}
        assert "state-protected" in guard.hook_main(json.dumps(payload), hk.env()), (tool, value)
