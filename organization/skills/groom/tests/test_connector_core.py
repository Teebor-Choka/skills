"""L1 interface: the core (`session.step_collect`) against a fake groom-connector/v1 connector.

The fake plans what the test tells it to, so these tests prove what the core does around a connector: the batch
cap, the no-widening check, the refusal mapping, applying `Done`, and the api check. No tracker is involved.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import connector as cn  # noqa: E402
import guard  # noqa: E402
import session  # noqa: E402
from test_mcp_step import NOW, isolated, prepare  # noqa: E402,F401


class Fake:
    api = cn.API
    name = "kaneo"

    def __init__(self, result, *, burst=25):
        self.result, self.burst = result, burst
        self.seen = None

    def capabilities(self):
        return cn.Capabilities(page_max_items=100, burst=self.burst)

    def plan(self, ctx, replies):
        self.seen = (ctx, replies)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def render(self, op, item, args):
        raise cn.OpNotOffered(op)


def use(monkeypatch, fake):
    monkeypatch.setitem(session.CONNECTORS, "kaneo", lambda run: fake)
    return fake


def list_call(page):
    return cn.Call("list_tasks", {"projectId": "p", "page": page, "limit": 50}, "list_items")


def test_a_batch_is_cut_at_the_connectors_burst(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.Needs(tuple(list_call(n) for n in range(1, 6))), burst=2))
    out = session.step_collect(prepare(tmp_path), {})
    assert [c["args"]["page"] for c in out["needs"]] == [1, 2]


def test_a_batch_is_never_longer_than_the_guards_maximum(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.Needs(tuple(list_call(n) for n in range(1, 60))), burst=500))
    assert len(session.step_collect(prepare(tmp_path), {})["needs"]) == guard.MAX_BATCH


def test_a_planned_call_keeps_its_op_tool_and_arguments(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.Needs((list_call(1),))))
    assert session.step_collect(prepare(tmp_path), {})["needs"] == [
        {"transport": "mcp", "op": "list_items", "tool": "list_tasks", "args": {"projectId": "p", "page": 1, "limit": 50}}]


def test_a_call_outside_the_profiles_allow_list_is_refused(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.Needs((cn.Call("delete_task", {"taskId": "t"}, "delete_item"),))))
    with pytest.raises(session.SessionError, match="unlisted-tool|delete_task"):
        session.step_collect(prepare(tmp_path), {})


def test_any_other_connector_error_is_a_session_error(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.ConnectorError("boom")))
    with pytest.raises(session.SessionError, match="connector kaneo: boom"):
        session.step_collect(prepare(tmp_path), {})


def test_the_clock_is_resolved_by_the_core_when_the_run_has_none(tmp_path, monkeypatch):
    fake = use(monkeypatch, Fake(cn.Done(())))
    run = prepare(tmp_path)
    object.__setattr__(run, "now", None)
    session.step_collect(run, {})
    assert session.nodes.parse_timestamp(fake.seen[0].now).tzinfo is not None


def test_done_is_applied_to_the_run_and_returned_as_items(tmp_path, monkeypatch):
    items = ({"id": "a", "node_id": "tracker:p/a", "scope": "p"},)
    use(monkeypatch, Fake(cn.Done(items, ("w1",), {"pages": 2, "truncated": True, "comments_read": False})))
    run = prepare(tmp_path)
    out = session.step_collect(run, {})
    assert out == {"items": list(items)}
    assert run.steps[-1] == "collect" and run.warnings[-1] == "w1"
    assert run.state["collect"] == {"pages": 2, "items": 1, "truncated": True}
    assert run.state["comments_read"] is False and list(run.state["items"]) == ["tracker:p/a"]


def test_the_connector_sees_run_facts_and_replies_by_call(tmp_path, monkeypatch):
    fake = use(monkeypatch, Fake(cn.Done(())))
    run = prepare(tmp_path, budget={"max_items": 7, "max_pages": 3})
    records = {"b1c1": {"id": "b1c1", "tool": "list_tasks", "args": {"page": 1}, "kind": "ok", "value": [1]}}
    session.step_collect(run, records)
    ctx, replies = fake.seen
    assert (ctx.scope, ctx.now, dict(ctx.budget)) == (run.scope, NOW, {"max_items": 7, "max_pages": 3})
    assert ctx.withheld_marker == guard.WITHHELD and ctx.reply_ledger == guard.MAX_RUN_REPLIES
    reply = replies[guard.call_key("list_tasks", {"page": 1})]
    assert (reply.id, reply.kind, reply.value, reply.call.tool) == ("b1c1", "ok", [1], "list_tasks")


def test_the_newest_reply_answers_a_call_planned_again(tmp_path, monkeypatch):
    fake = use(monkeypatch, Fake(cn.Done(())))
    args = {"page": 1}
    records = {f"b{n}c1": {"id": f"b{n}c1", "tool": "list_tasks", "args": args, "kind": "ok", "value": n} for n in (2, 10, 3)}
    session.step_collect(prepare(tmp_path), records)
    assert fake.seen[1][guard.call_key("list_tasks", args)].value == 10


def test_an_unusable_reply_is_a_step_refusal(tmp_path, monkeypatch):
    use(monkeypatch, Fake(cn.ReplyUnusable("the reply to b1c1 (list_tasks) is unusable: error")))
    with pytest.raises(session.StepRefused, match="b1c1"):
        session.step_collect(prepare(tmp_path), {})


def test_a_connector_of_another_api_is_refused(tmp_path, monkeypatch):
    fake = use(monkeypatch, Fake(cn.Done(())))
    fake.api = "groom-connector/v0"
    with pytest.raises(session.SessionError, match="groom-connector/v0"):
        session.step_collect(prepare(tmp_path), {})


def test_step_profiles_are_the_registered_connectors():
    assert session.STEP_PROFILES == tuple(session.CONNECTORS) == ("kaneo",)
