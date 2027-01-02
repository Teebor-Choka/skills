"""Oversize list replies: the Kaneo connector plans the same page again at half the limit (connector rule 3).

A page number only means something under one limit, so an oversize reply at limit L restarts the whole scope at
L // 2 (the replies read at L are not reused). Below `MIN_LIMIT` there is nothing left to halve: the run ends.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import connector as cn  # noqa: E402
import connector_kit as kit  # noqa: E402
import guard  # noqa: E402
import kaneo_live as kl  # noqa: E402
import session  # noqa: E402
from kaneo_live import LiveKaneo, task  # noqa: E402
from test_connector_contract import setup  # noqa: E402,F401
from test_mcp_step import drive, isolated, prepare  # noqa: E402,F401

SPILL = "the reply was too large and the host saved it to a file instead; lower the page size of the profile's list op"


def limits(server):
    return [a["limit"] for t, a in server.calls if t == "list_tasks"]


def oversize_above(server, cap):
    """A double whose list replies over `cap` tasks a page are refused, as the hook would store them."""
    real = server.call

    def call(tool, args):
        if tool == "list_tasks" and args["limit"] > cap:
            server.calls.append((tool, dict(args)))
            return None
        return real(tool, args)

    return call


def answer_for(server, cap):
    call = oversize_above(server, cap)

    def answer(c):
        value = call(c.tool, dict(c.args))
        return ("refused", None, SPILL) if value is None else kit.ok(value)

    return answer


def test_a_second_oversize_reply_halves_again(tmp_path):
    conn, ctx, _, _ = setup(tmp_path, LiveKaneo([task(1)]))
    first = conn.plan(ctx, {}).calls[0]
    half = cn.Call(first.tool, {**first.args, "limit": 25}, first.op)
    replies = {cn.call_key(c): cn.Reply(f"b{n}c1", c, "refused", None, SPILL) for n, c in enumerate((first, half), 1)}
    assert conn.plan(ctx, replies).calls[0].args["limit"] == 12


def test_the_whole_scope_runs_at_the_smaller_limit(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 61)])
    conn, ctx, _, allowed = setup(tmp_path, server)
    done = kit.check_rules(conn, ctx, answer_for(server, 25), allowed)
    assert len(done.items) == 60
    assert sorted(set(limits(server))) == [25, 50]  # 50 was tried and refused, everything else ran at 25
    assert all(a["limit"] == 25 for t, a in server.calls if t == "list_tasks" and a["page"] > 1)
    assert any("pages of 25 tasks" in w and "instead of 50" in w for w in done.warnings)


def test_a_related_page_that_is_oversize_halves_the_limit_too(tmp_path):
    server = LiveKaneo([task(1, labels=[f"l{n}" for n in range(5)])], label_chunk=2)
    conn, ctx, _, _ = setup(tmp_path, server)
    replies = {}
    for n in (1, 2):
        out = conn.plan(ctx, replies)
        for i, c in enumerate(out.calls, 1):
            replies[cn.call_key(c)] = cn.Reply(f"b{n}c{i}", c, "ok", server.call(c.tool, dict(c.args)))
    related = next(c for c in out.calls if c.args.get("relatedPage") == 2)
    replies[cn.call_key(related)] = cn.Reply("b2c9", related, "refused", None, SPILL)
    assert conn.plan(ctx, replies).calls[0].args == {"projectId": kl.PROJECT, "page": 1, "limit": 25}


def test_at_the_floor_the_run_ends_with_a_reason(tmp_path):
    conn, ctx, _, _ = setup(tmp_path, LiveKaneo([task(1)]))
    replies, call = {}, conn.plan(ctx, {}).calls[0]
    for n in range(1, 12):
        replies[cn.call_key(call)] = cn.Reply(f"b{n}c1", call, "refused", None, SPILL)
        try:
            out = conn.plan(ctx, replies)
        except cn.ReplyUnusable as err:
            assert "smallest page size" in str(err) and n >= 3
            return
        call = out.calls[0]
    raise AssertionError("the limit never reached the floor")


def test_a_refusal_that_is_not_about_size_still_ends_the_run(tmp_path):
    conn, ctx, _, _ = setup(tmp_path, LiveKaneo([task(1)]))
    call = conn.plan(ctx, {}).calls[0]
    with pytest.raises(cn.ReplyUnusable):
        conn.plan(ctx, {cn.call_key(call): cn.Reply("b1c1", call, "refused", None, "the reply is nested too deeply to scan")})


def test_the_hooks_two_size_reasons_are_the_ones_the_connector_reads():
    for reason in (SPILL, f"the reply is over the size limit of {guard.MAX_REPLY_BYTES} bytes"):
        assert any(word in reason for word in cn.OVERSIZE)


def test_a_run_through_the_cli_steps_survives_an_oversize_first_page(tmp_path):
    """`step` must not refuse the spilled list reply before the connector plans it again."""
    server = LiveKaneo([task(n) for n in range(1, 41)])
    real, state = server.call, {"hits": 0}
    run = prepare(tmp_path)
    agent = kl.Agent(tmp_path / "state", server)
    out = session.step_collect(run, {})
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state")
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": entries[0]["args"],
               "tool_response": [{"type": "text", "text": "Error: result exceeds maximum allowed tokens. Output has been saved to /tmp/x.txt"}]}
    import json
    guard.hook_main(json.dumps(payload), agent.env)
    records = guard.load_replies(run.run_id, state_dir=tmp_path / "state")
    assert session.unusable_replies(entries, records) == []
    assert session.step_collect(run, records)["needs"][0]["args"]["limit"] == 25


def test_a_whole_run_with_a_spilled_first_page_finishes_at_the_smaller_limit(tmp_path):
    """A5: the host spills every list reply over 25 tasks; the run halves the limit and completes by itself."""
    server = LiveKaneo([task(n) for n in range(1, 61)])
    real = server.call
    server.call = lambda tool, args: ([{"type": "text", "text": kl.SPILL_TEXT}] if tool == "list_tasks" and args["limit"] > 25
                                      else real(tool, args))
    run = prepare(tmp_path)
    items, batches = drive(run, server, tmp_path, rounds=80)
    assert len(items) == 60 and sorted({b[1]["limit"] for bt in batches for b in bt if b[0] == "list_tasks"}) == [25, 50]
    assert any("pages of 25 tasks" in w for w in run.warnings)
