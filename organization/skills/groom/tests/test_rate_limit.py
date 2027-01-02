"""Issue #272: a rate-limit reply on a planned read must not end the run.

The hook classes an error reply whose text says rate limit (it keeps no tracker text, only the class), the core
tells the connector how many times a call was tried, and the Kaneo connector plans the call again, in a smaller
batch, once. A batch is at most 10 calls, so a burst stays under the limit Kaneo answered RATE_LIMITED at.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import connector as cn  # noqa: E402
import guard  # noqa: E402
import kaneo_live as kl  # noqa: E402
import session  # noqa: E402
from kaneo_live import LiveKaneo, task, tid  # noqa: E402
from test_mcp_step import drive, isolated, prepare  # noqa: E402,F401

LIMITED = {"isError": True, "content": [{"type": "text", "text": "RATE_LIMITED: too many requests, retry later"}]}


def store(tmp_path, response):
    """Plan the first batch, give the hook `response` for its only call, return the stored record."""
    run = prepare(tmp_path)
    out = session.step_collect(run, {})
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]],
                               state_dir=tmp_path / "state")
    agent = kl.Agent(tmp_path / "state", LiveKaneo([]))
    payload = {"hook_event_name": "PostToolUse", "tool_name": f"mcp__kaneo__{entries[0]['tool']}",
               "tool_input": entries[0]["args"], "tool_response": response}
    guard.hook_main(json.dumps(payload), agent.env)
    return next(iter(guard.load_replies(run.run_id, state_dir=tmp_path / "state").values()))


def test_the_hook_classes_a_rate_limit_error_and_keeps_none_of_its_text(tmp_path):
    rec = store(tmp_path, LIMITED)
    assert rec["kind"] == "error" and rec["reason"].startswith("rate limited")
    assert "too many" not in json.dumps(rec)


@pytest.mark.parametrize("text", ["boom", "internal error 500", "not found", "task 429 not found", "project_id limit=429 invalid",
                                  "moderate limit exceeded", 'title "separate limits" invalid'])
def test_any_other_error_keeps_the_plain_reason(tmp_path, text):
    rec = store(tmp_path, {"isError": True, "content": [{"type": "text", "text": text}]})
    assert (rec["kind"], rec["reason"]) == ("error", "the tool reported an error")


@pytest.mark.parametrize("text", ["RATE_LIMITED", "Rate limit exceeded", "rate-limited, retry", "Too Many Requests", "HTTP 429", "status: 429"])
def test_the_usual_rate_limit_texts_are_classed(tmp_path, text):
    rec = store(tmp_path, {"isError": True, "content": [{"type": "text", "text": text}]})
    assert rec["reason"] == guard.RATE_LIMITED


def test_the_reason_the_hook_writes_is_the_one_the_connector_reads():
    assert guard.RATE_LIMITED.startswith(cn.RATE_LIMITED)


def test_an_error_reply_with_no_text_keeps_the_plain_reason(tmp_path):
    assert store(tmp_path, {"isError": True})["reason"] == "the tool reported an error"


def ctx_and_conn(tmp_path):
    run = prepare(tmp_path)
    return session.CONNECTORS["kaneo"](run), session.collect_ctx(run)


def limited(call, attempts):
    return cn.Reply("b2c1", call, "error", None, "rate limited: the tracker asked to slow down", attempts)


def replies_for(conn, ctx, server, *, limit_tool="list_task_comments", attempts=1):
    """Answer the first two batches; the first `limit_tool` call of the second batch is rate limited."""
    replies = {}
    for batch in (1, 2):
        out = conn.plan(ctx, replies)
        for n, c in enumerate(out.calls, 1):
            replies[cn.call_key(c)] = cn.Reply(f"b{batch}c{n}", c, "ok", server.call(c.tool, dict(c.args)))
    planned = out.calls
    hit = next(c for c in planned if c.tool == limit_tool)
    replies[cn.call_key(hit)] = limited(hit, attempts)
    return replies, planned, hit


def test_a_rate_limited_read_is_planned_again_in_a_smaller_batch(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 13)])
    conn, ctx = ctx_and_conn(tmp_path)
    replies, planned, hit = replies_for(conn, ctx, server)
    again = conn.plan(ctx, replies)
    assert isinstance(again, cn.Needs) and hit in again.calls
    assert len(again.calls) == conn.capabilities().burst // 2


def test_a_second_rate_limit_on_the_same_call_ends_the_run(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 13)])
    conn, ctx = ctx_and_conn(tmp_path)
    replies, _, _ = replies_for(conn, ctx, server, attempts=2)
    with pytest.raises(cn.ReplyUnusable, match="rate limit"):
        conn.plan(ctx, replies)


def test_another_error_still_ends_the_run_at_once(tmp_path):
    server = LiveKaneo([task(1)])
    conn, ctx = ctx_and_conn(tmp_path)
    call = conn.plan(ctx, {}).calls[0]
    with pytest.raises(cn.ReplyUnusable):
        conn.plan(ctx, {cn.call_key(call): cn.Reply("b1c1", call, "error", None, "the tool reported an error", 1)})


def test_the_core_counts_the_times_a_call_was_tried():
    args = {"taskId": "t"}
    records = {f"b{n}c1": {"id": f"b{n}c1", "tool": "list_task_comments", "args": args, "kind": "error", "reason": "x"}
               for n in (1, 2)}
    (reply,) = session._replies_of(records).values()
    assert (reply.id, reply.attempts) == ("b2c1", 2)


def test_a_batch_is_at_most_ten_calls(tmp_path):
    assert ctx_and_conn(tmp_path)[0].capabilities().burst == 10


def test_a_run_survives_one_rate_limit_and_runs_the_call_twice(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 31)])
    real, state = server.call, {"hits": 0}

    def call(tool, args):
        if tool == "list_task_comments" and args["taskId"] == tid(7) and state["hits"] == 0:
            state["hits"] += 1
            return LIMITED
        return real(tool, args)

    server.call = call
    items, batches = drive(prepare(tmp_path), server, tmp_path)
    assert len(items) == 30 and state["hits"] == 1
    assert all(len(b) <= 10 for b in batches)
    assert sum(1 for b in batches for t, a in b if t == "list_task_comments" and a["taskId"] == tid(7)) == 2
