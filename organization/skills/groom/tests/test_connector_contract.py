"""L2 contract scenarios C1 to C10 for the Kaneo connector (`skill-groom-impls/docs/connector-interface.md`).

C3, C4 and C8 describe behaviour that lands in step 2 (adaptive page size, the rate-limit retry, activity from
comments); they are strict xfails until then, so the red-first record is in git and the suite stays green.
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
from kaneo_live import LiveKaneo, relation, task, tid  # noqa: E402
from test_mcp_step import prepare  # noqa: E402,F401
from test_mcp_step import isolated  # noqa: E402,F401  (autouse fixture)

def step_2(raises):
    return pytest.mark.xfail(strict=True, raises=raises, reason="lands in step 2 of the connector extraction (issue #272)")



def setup(tmp_path, server, **manifest):
    run = prepare(tmp_path, **manifest)
    conn = session.CONNECTORS["kaneo"](run)
    transport = guard.transport_of(run.profile, "mcp")
    allowed = set(transport["reads"]) | {s["tool"] for op, s in transport["ops"].items() if op in guard.READ_OPS}

    def answer(call):
        return kit.ok(server.call(call.tool, dict(call.args)))

    return conn, session.collect_ctx(run), answer, allowed


def by_id(done):
    return {i["id"]: i for i in done.items}


def test_c1_an_empty_project_is_one_list_call_then_done_with_no_items(tmp_path):
    conn, ctx, answer, allowed = setup(tmp_path, LiveKaneo([]))
    first = conn.plan(ctx, {})
    assert [(c.tool, c.args) for c in first.calls] == [("list_tasks", {"projectId": kl.PROJECT, "page": 1, "limit": 50})]
    done = kit.check_rules(conn, ctx, answer, allowed)
    assert done.items == ()


def test_c2_three_pages_are_planned_once_each(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 121)])
    conn, ctx, answer, allowed = setup(tmp_path, server)
    done = kit.check_rules(conn, ctx, answer, allowed)
    assert len(done.items) == 120
    assert sorted(a["page"] for t, a in server.calls if t == "list_tasks") == [1, 1, 2, 2, 3, 3]  # the kit plays twice


@step_2(cn.ReplyUnusable)
def test_c3_an_oversize_page_is_planned_again_with_half_the_limit(tmp_path):
    conn, ctx, _, _ = setup(tmp_path, LiveKaneo([task(1)]))
    page = conn.plan(ctx, {}).calls[0]
    refused = {cn.call_key(page): cn.Reply("b1c1", page, "refused", None, "reply saved to a file by the host")}
    again = conn.plan(ctx, refused)
    assert isinstance(again, cn.Needs) and [(c.tool, c.args["page"], c.args["limit"]) for c in again.calls] == [("list_tasks", 1, 25)]


@step_2(cn.ReplyUnusable)
def test_c4_a_rate_limited_comment_read_shrinks_the_batch_and_is_retried_once(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 11)])
    conn, ctx, answer, _ = setup(tmp_path, server)
    replies, batch = {}, conn.plan(ctx, {}).calls
    for n, c in enumerate(batch, 1):
        replies[cn.call_key(c)] = cn.Reply(f"b1c{n}", c, "ok", server.call(c.tool, dict(c.args)))
    reads = conn.plan(ctx, replies).calls
    limited = next(c for c in reads if c.tool == "list_task_comments")
    replies[cn.call_key(limited)] = cn.Reply("b2c1", limited, "error", None, "429 rate limit")
    retry = conn.plan(ctx, replies)
    assert isinstance(retry, cn.Needs) and limited in retry.calls and len(retry.calls) < len(reads)


def test_c5_a_secret_shaped_comment_leaves_the_item_out_and_the_warning_names_it(tmp_path):
    server = LiveKaneo([task(1), task(2)], comments={tid(2): [{"content": "x"}]})
    conn, ctx, _, allowed = setup(tmp_path, server)

    def answer(call):
        if call.tool == "list_task_comments" and call.args["taskId"] == tid(2):
            return kit.ok([{"content": ctx.withheld_marker}])
        return kit.ok(server.call(call.tool, dict(call.args)))

    done = kit.check_rules(conn, ctx, answer, allowed)
    assert [i["id"] for i in done.items] == [tid(1)]
    assert any(tid(2) in w and "secret-shaped" in w for w in done.warnings)


def test_c6_two_parents_leave_parent_empty_keep_both_and_warn(tmp_path):
    server = LiveKaneo([task(1), task(2), task(3)], [relation("rel1", 1, 3), relation("rel2", 2, 3)])
    conn, ctx, answer, allowed = setup(tmp_path, server)
    done = kit.check_rules(conn, ctx, answer, allowed)
    got = by_id(done)[tid(3)]
    assert got["parent"] is None and got["parents"] == [tid(1), tid(2)]
    assert any("more than one parent" in w for w in done.warnings)


def test_c7_a_task_in_the_final_column_is_closed_and_gets_no_relation_or_comment_read(tmp_path):
    server = LiveKaneo([task(1, column="done")])
    conn, ctx, answer, allowed = setup(tmp_path, server)
    done = kit.check_rules(conn, ctx, answer, allowed)
    assert by_id(done)[tid(1)]["state"] == "closed"  # the design doc's `closed: true` is `state` in the item shape
    assert server.count("get_task_relations") == 0 and server.count("list_task_comments") == 0


@step_2(AssertionError)
def test_c8_the_activity_of_a_task_with_comments_is_the_newest_comment_time(tmp_path):
    comments = {tid(1): [{"content": "a", "createdAt": "2026-12-01T10:00:00.000Z"},
                         {"content": "b", "createdAt": "2026-12-05T10:00:00.000Z"}]}
    server = LiveKaneo([task(1, createdAt="2025-01-01T10:00:00.000Z")], comments=comments)
    conn, ctx, answer, allowed = setup(tmp_path, server)
    done = kit.check_rules(conn, ctx, answer, allowed)
    assert by_id(done)[tid(1)]["activity"] == "2026-12-05T10:00:00.000Z"


def test_c9_the_same_replies_twice_give_identical_bytes(tmp_path):
    server = LiveKaneo([task(1, labels=["epic"]), task(2), task(3)], [relation("rel1", 1, 2)])
    conn, ctx, answer, _ = setup(tmp_path, server)
    one, _ = kit.play(conn, ctx, answer)
    two, _ = kit.play(conn, ctx, answer)
    assert kit.encode(one) == kit.encode(two)


def test_c10_a_write_op_that_is_not_offered_raises(tmp_path):
    conn, _, _, _ = setup(tmp_path, LiveKaneo([]))
    assert conn.capabilities().ops == ()
    with pytest.raises(cn.OpNotOffered):
        conn.render("update_item", {"id": tid(1)}, {"title": "x"})


def test_the_kaneo_capabilities_keep_the_batch_the_core_always_used(tmp_path):
    conn, _, _, _ = setup(tmp_path, LiveKaneo([]))
    caps = conn.capabilities()
    assert (conn.api, conn.name, caps.burst) == (cn.API, "kaneo", guard.MAX_BATCH)
    assert cn.call_key(cn.Call("t", {"b": 1, "a": 2})) == guard.call_key("t", {"b": 1, "a": 2})
