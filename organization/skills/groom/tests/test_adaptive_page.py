"""Oversize list replies: the Kaneo connector plans the same page again at half the limit (connector rule 3).

A page number only means something under one limit, so an oversize reply at limit L restarts the whole scope at
L // 2 (the replies read at L are not reused). Below `MIN_LIMIT` there is nothing left to halve: the run ends.
"""

from __future__ import annotations

import sys
from pathlib import Path

import json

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

SPILL = guard.parse_reply([{"type": "text", "text": kl.SPILL_TEXT}])[2]  # what the hook writes for a host spill
OVER_CAP = guard.parse_reply([{"type": "text", "text": '"' + "x" * guard.MAX_REPLY_BYTES + '"'}])[2]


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
    replies, call, seen = {}, conn.plan(ctx, {}).calls[0], []
    with pytest.raises(cn.ReplyUnusable, match="smallest size tried"):
        for n in range(1, 12):
            seen.append(call.args["limit"])
            replies[cn.call_key(call)] = cn.Reply(f"b{n}c1", call, "refused", None, SPILL)
            call = conn.plan(ctx, replies).calls[0]
    assert seen == [50, 25, 12, 6]


def test_a_refusal_that_is_not_about_size_still_ends_the_run(tmp_path):
    conn, ctx, _, _ = setup(tmp_path, LiveKaneo([task(1)]))
    call = conn.plan(ctx, {}).calls[0]
    nested = guard.parse_reply([{"type": "text", "text": "[" * 200 + "]" * 200}])
    assert nested[0] == "refused" and not session.is_oversize(nested[2])
    with pytest.raises(cn.ReplyUnusable):
        conn.plan(ctx, {cn.call_key(call): cn.Reply("b1c1", call, nested[0], None, nested[2])})


def test_the_hooks_size_reasons_are_the_ones_the_connector_reads():
    assert session.is_oversize(SPILL) and session.is_oversize(OVER_CAP)


def test_a_spill_the_host_flags_as_an_error_is_oversize_too():
    kind, value, reason = guard.parse_reply({"isError": True, "content": [{"type": "text", "text": kl.SPILL_TEXT}]})
    assert (kind, value) == ("refused", None) and session.is_oversize(reason)


def test_unusable_replies_lets_an_oversize_list_page_through(tmp_path):
    run = prepare(tmp_path)
    out = session.step_collect(run, {})
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state")
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": entries[0]["args"],
               "tool_response": [{"type": "text", "text": kl.SPILL_TEXT}]}
    guard.hook_main(json.dumps(payload), kl.Agent(tmp_path / "state", LiveKaneo([])).env)
    records = guard.load_replies(run.run_id, state_dir=tmp_path / "state")
    assert session.unusable_replies(run, entries, records) == []
    assert session.step_collect(run, records)["needs"][0]["args"]["limit"] == 25


def test_a_tight_ledger_still_holds_after_a_restart(tmp_path):
    """The call ledger counts the pages read at the larger limit: 300 deferred tasks, a tiny ledger, a restart."""
    server = LiveKaneo([task(n, deferred=True) for n in range(1, 301)])
    conn, ctx, _, _ = setup(tmp_path, server)
    import dataclasses
    ctx = dataclasses.replace(ctx, reply_ledger=200, budget={"max_items": 10000, "max_pages": 1000})
    answer = answer_for(server, 25)
    replies, planned = {}, 0
    for batch in range(1, 200):
        out = conn.plan(ctx, replies)
        if isinstance(out, cn.Done):
            break
        planned += len(out.calls)
        for n, c in enumerate(out.calls, 1):
            kind, value, reason = answer(c)
            replies[cn.call_key(c)] = cn.Reply(f"b{batch}c{n}", c, kind, value, reason)
    assert planned <= 200, planned
