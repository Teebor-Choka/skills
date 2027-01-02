"""`groom.py start` and `step` over an MCP transport (Kaneo), against the live-shaped double.

`start` saves the run and prints a batch of planned calls; the agent (here `kaneo_live.Agent`, with the hook) runs
them; `step` reads the hook's stored replies and prints the next batch, or finishes the collection and the run
continues as on `gh`. The agent never relays a reply.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import groom  # noqa: E402
import guard  # noqa: E402
import kaneo_live as kl  # noqa: E402
import session  # noqa: E402
from kaneo_live import LiveKaneo, relation, task, tid  # noqa: E402
from test_session import NOW, write_manifest  # noqa: E402

SESSION_ID = "s1"
TRACKER = {"profile": "kaneo", "server": "kaneo", "scope": kl.PROJECT, "transports": ["mcp"]}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION_ID)
    monkeypatch.setattr(session, "ADAPTERS_DIR", GROOM_DIR / "adapters")
    root = tmp_path / "org"
    root.mkdir()
    write_manifest(root, tracker=TRACKER)
    monkeypatch.chdir(root)


@pytest.fixture
def sd(tmp_path):
    return tmp_path / "state"


def cli(capsys, *args):
    code = groom.main([str(a) for a in args])
    out, err = capsys.readouterr()
    return code, out, err


def cli_json(capsys, *args):
    code, out, err = cli(capsys, "--json", *args)
    return code, (json.loads(out) if out.strip() else None), err


START = ("start", "--manifest", "groom.yaml", "--workspace", ".", "--now", NOW, "--connected-server", "kaneo")


def drive(capsys, server, sd, *extra, max_steps=30):
    """start, then step until the collection is done. Returns (done doc, number of batches)."""
    code, doc, err = cli_json(capsys, *START, *extra)
    assert code == 0, err
    agent = kl.Agent(sd, server, session_id=SESSION_ID)
    for n in range(1, max_steps):
        if doc["status"] == "done":
            return doc, n
        assert doc["status"] == "needs-calls"
        agent.run_batch(doc["calls"])
        code, doc, err = cli_json(capsys, "step")
        assert code == 0, err
    raise AssertionError("step never finished")


def test_start_on_mcp_saves_the_run_and_returns_the_first_batch(capsys, sd):
    code, doc, err = cli_json(capsys, *START)
    assert code == 0, err
    assert doc["status"] == "needs-calls" and doc["mode"] == "read-only" and doc["transport"] == "mcp"
    [call] = doc["calls"]
    assert call["tool"] == "list_tasks" and call["args"] == {"projectId": kl.PROJECT, "page": 1, "limit": 50}
    live = guard.load_active_run()
    assert live["mode"] == "read-only" and live["run_id"] == doc["run_id"] and live["session_id"] == SESSION_ID
    assert [e["id"] for e in guard.load_batch(doc["run_id"])["entries"]] == [call["id"]]


def test_the_text_output_lists_each_call_with_its_id_and_tells_the_agent_to_leave_replies_alone(capsys, sd):
    code, out, err = cli(capsys, *START)
    assert code == 0, err
    assert "b1c0" in out and "list_tasks" in out and "`step`" in out and "never copy or edit" in out


def test_step_reads_the_stored_replies_and_the_run_then_continues_as_on_gh(capsys, sd):
    server = LiveKaneo([task(1, labels=["epic"]), task(2), task(3, description=""), task(4, column="done")],
                       [relation("rel1", 1, 2)])
    doc, batches = drive(capsys, server, sd)
    assert doc["status"] == "done" and batches >= 3  # list, then relations and comments
    assert doc["counts"]["items"] == 4 and doc["counts"]["closed"] == 1 and doc["clusters"]
    assert guard.load_batch(doc["run_id"]) is None  # closed: the tracker is under the normal guard again
    code, doc2, err = cli_json(capsys, "status")
    assert code == 0, err
    assert doc2["transport"] == "mcp" and doc2["counts"]["items"] == 4
    code, out, err = cli(capsys, "cluster", "1")
    assert code == 0, err
    code, out, err = cli(capsys, "finish")
    assert code == 0 and guard.load_active_run() is None


def test_step_names_the_calls_that_have_no_stored_reply(capsys, sd):
    cli_json(capsys, *START)
    code, out, err = cli(capsys, "step")
    assert code == 1 and "no stored reply" in err and "b1c0" in err and "list_tasks" in err
    # the refusal reprints the arguments, so a lost first print does not force a restart (issue #271)
    assert '"page": 1' in err and '"projectId"' in err and "exactly those calls" in err


def test_other_commands_wait_for_the_collection(capsys, sd):
    cli_json(capsys, *START)
    for cmd in ("status", "summary", "cluster 1", "apply --approve x", "decide 1 accept"):
        code, out, err = cli(capsys, *cmd.split())
        assert code == 1 and "step" in err, cmd


def test_an_error_reply_stops_the_run_with_its_entry_named(capsys, sd):
    code, doc, _ = cli_json(capsys, *START)
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": doc["calls"][0]["args"],
               "tool_response": {"isError": True, "content": [{"type": "text", "text": "boom"}]}, "session_id": SESSION_ID}
    guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(sd)})
    code, out, err = cli(capsys, "step")
    assert code == 1 and "b1c0" in err and "error" in err and "boom" not in err


def test_a_reply_the_agent_made_up_is_not_in_the_store_so_step_refuses(capsys, sd):
    """The agent cannot supply a reply: only the hook writes one, and the hook stores only a run planned call."""
    code, doc, _ = cli_json(capsys, *START)
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks",
               "tool_input": dict(doc["calls"][0]["args"], page=2), "tool_response": kl.blocks({"x": 1}),
               "session_id": SESSION_ID}
    guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(sd)})
    assert cli(capsys, "step")[0] == 1


def test_step_without_a_collection_in_progress_refuses(capsys, sd):
    code, out, err = cli(capsys, "step")
    assert code == 1 and "no active run" in err
    drive(capsys, LiveKaneo([task(1)]), sd)
    code, out, err = cli(capsys, "step")
    assert code == 1 and "no tracker reads in progress" in err


def test_another_session_cannot_step(capsys, sd, monkeypatch):
    cli_json(capsys, *START)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "other")
    code, out, err = cli(capsys, "step")
    assert code == 1 and "another agent session" in err


def test_finish_during_collection_ends_the_guard_run_and_removes_the_store(capsys, sd):
    code, doc, _ = cli_json(capsys, *START)
    kl.Agent(sd, LiveKaneo([task(1)]), session_id=SESSION_ID).run_batch(doc["calls"])
    assert cli(capsys, "finish")[0] == 0
    assert guard.load_active_run() is None and guard.load_batch(doc["run_id"]) is None
    assert guard.load_replies(doc["run_id"]) == {}
    assert cli(capsys, *START)[0] == 0  # the next start is not blocked by a leftover run


def test_finish_after_done_also_ends_the_read_only_guard_run(capsys, sd):
    drive(capsys, LiveKaneo([task(1)]), sd)
    assert guard.load_active_run() is not None  # read-only run stays live until finish
    assert cli(capsys, "finish")[0] == 0 and guard.load_active_run() is None
    assert not (sd / "cli" / "session.json").exists()


def test_write_mode_over_mcp_is_refused_at_start(capsys, sd):
    code, out, err = cli(capsys, *START, "--write")
    assert code == 1 and "write mode over MCP" in err
    assert guard.load_active_run() is None and not (sd / "cli" / "session.json").exists()


def test_a_profile_without_a_step_flow_is_refused(capsys, sd, tmp_path):
    (tmp_path / "org" / "groom.yaml").write_text(
        (tmp_path / "org" / "groom.yaml").read_text().replace("profile: kaneo", "profile: linear").replace("server: kaneo", "server: linear"),
        encoding="utf-8")
    code, out, err = cli(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--connected-server", "linear")
    assert code == 1 and "no MCP step flow" in err


def test_live_tools_pass_the_self_check_and_a_missing_list_warns(capsys, sd):
    tools = ["list_tasks", "get_task", "create_task_relation", "create_task_comment", "attach_label_to_task",
             "update_task", "get_task_relations", "list_task_comments", "delete_task", "delete_task_comment",
             "delete_label", "delete_task_relation", "move_task", "update_task_status"]
    code, doc, err = cli_json(capsys, *START, *[x for t in tools for x in ("--live-tool", t)])
    assert code == 0 and not any("self-check" in w for w in doc["warnings"])
    cli(capsys, "finish")
    code, doc, err = cli_json(capsys, *START)
    assert any("self-check skipped" in w for w in doc["warnings"])


def test_an_oversize_batch_is_never_planned(capsys, sd):
    server = LiveKaneo([task(n) for n in range(1, 101)])
    doc, batches = drive(capsys, server, sd)
    assert doc["counts"]["items"] == 100 and batches >= 1 + 1 + 100 * 2 // guard.MAX_BATCH


LIMITED = {"isError": True, "content": [{"type": "text", "text": "RATE_LIMITED: too many requests, retry later"}]}


def limited_once(server, tool, task_id):
    real, hits = server.call, []

    def call(name, args):
        if name == tool and args.get("taskId") == task_id and not hits:
            hits.append(1)
            return LIMITED
        return real(name, args)

    server.call = call
    return hits


def test_step_runs_a_rate_limited_call_again_once_and_the_run_finishes(capsys, sd):
    """#272 through the CLI: `step` must not refuse the rate-limited reply before the connector can plan it again."""
    server = LiveKaneo([task(n) for n in range(1, 31)])
    hits = limited_once(server, "list_task_comments", tid(7))
    doc, _ = drive(capsys, server, sd, max_steps=60)
    assert doc["status"] == "done" and doc["counts"]["items"] == 30 and hits == [1]
    # the rate-limited run never reached the double, so it saw the call once: the retry, and it answered
    assert sum(1 for t, a in server.calls if t == "list_task_comments" and a["taskId"] == tid(7)) == 1


def test_step_still_refuses_a_second_rate_limit_on_the_same_call(capsys, sd):
    server = LiveKaneo([task(n) for n in range(1, 4)])
    real = server.call
    server.call = lambda name, args: LIMITED if (name == "list_task_comments" and args["taskId"] == tid(2)) else real(name, args)
    code, doc, err = cli_json(capsys, *START)
    agent = kl.Agent(sd, server, session_id=SESSION_ID)
    for _ in range(12):
        agent.run_batch(doc["calls"])
        code, doc, err = cli_json(capsys, "step")
        if code != 0:
            break
    assert code != 0 and "unusable reply" in err and "rate limited" in err


def spill_above(server, cap):
    real = server.call
    server.call = lambda tool, args: ([{"type": "text", "text": kl.SPILL_TEXT}] if tool == "list_tasks" and args["limit"] > cap
                                      else real(tool, args))


def test_step_finishes_a_run_whose_list_pages_the_host_spills_above_25(capsys, sd):
    server = LiveKaneo([task(n) for n in range(1, 61)])
    spill_above(server, 25)
    doc, _ = drive(capsys, server, sd, max_steps=80)
    assert doc["status"] == "done" and doc["counts"]["items"] == 60
    assert any("pages of 25 tasks" in w for w in doc["warnings"])


def test_step_ends_with_a_reason_when_every_page_size_is_spilled_and_finish_still_works(capsys, sd):
    server = LiveKaneo([task(n) for n in range(1, 6)])
    spill_above(server, 0)
    code, doc, err = cli_json(capsys, *START)
    agent = kl.Agent(sd, server, session_id=SESSION_ID)
    for _ in range(12):
        agent.run_batch(doc["calls"])
        code, doc, err = cli_json(capsys, "step")
        if code != 0:
            break
    assert code != 0 and "smallest size tried" in err
    assert cli(capsys, "finish")[0] == 0
