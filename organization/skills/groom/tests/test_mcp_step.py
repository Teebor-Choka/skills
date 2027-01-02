"""Unit D: `session.step_collect`, the pure planner behind `groom.py step`, against a live-shaped Kaneo double.

Each test drives the loop the CLI drives: plan a batch, let the agent (and the hook) run it, read the stored
replies, plan again, until the items come back. The planner never sees the tracker: only the hook's store.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402
import session  # noqa: E402
import kaneo_live as kl  # noqa: E402
from kaneo_live import LiveKaneo, task, tid, relation  # noqa: E402
from test_session import NOW, write_manifest  # noqa: E402

TRACKER = {"profile": "kaneo", "server": "kaneo", "scope": kl.PROJECT, "transports": ["mcp"]}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(session, "ADAPTERS_DIR", GROOM_DIR / "adapters")


def prepare(tmp_path, **manifest):
    root = tmp_path / "org"
    root.mkdir(exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(exist_ok=True)
    path = write_manifest(root, tracker=TRACKER, **manifest)
    return session.prepare_run(path, workspace=ws, state_dir=tmp_path / "state", connected_servers=("kaneo",),
                               now=NOW)


def drive(run, server, tmp_path, *, rounds: int = 40):
    """The CLI loop without the CLI. Returns (items, batches): the calls of each batch, in order."""
    agent = kl.Agent(tmp_path / "state", server)
    batches, replies = [], {}
    for _ in range(rounds):
        out = session.step_collect(run, replies)
        if "items" in out:
            return out["items"], batches
        entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]],
                                   state_dir=tmp_path / "state")
        batches.append([(e["tool"], e["args"]) for e in entries])
        agent.run_batch(entries)
        replies = guard.load_replies(run.run_id, state_dir=tmp_path / "state")
    raise AssertionError("the planner never finished")


def by_id(items):
    return {i["id"]: i for i in items}


def test_the_first_batch_is_list_tasks_page_one_and_nothing_else(tmp_path):
    run = prepare(tmp_path)
    out = session.step_collect(run, {})
    assert [(c["tool"], c["args"]) for c in out["needs"]] == [("list_tasks", {"projectId": kl.PROJECT, "page": 1, "limit": 50})]


def test_every_page_is_read_by_total_pages_and_each_open_task_gets_one_relation_and_one_comment_read(tmp_path):
    server = LiveKaneo([task(n) for n in range(1, 251)])
    items, batches = drive(prepare(tmp_path), server, tmp_path, rounds=80)  # batches are 10 calls (#272)
    assert len(items) == 250 and len({i["id"] for i in items}) == 250
    assert [c for b in batches[:1] for c in b][0][1]["page"] == 1
    assert sorted(a["page"] for t, a in server.calls if t == "list_tasks") == [1, 2, 3, 4, 5]
    assert server.count("get_task_relations") == 250 and server.count("list_task_comments") == 250
    assert all(len(b) <= 10 for b in batches)
    assert len(set((t, tuple(sorted(a.items()))) for t, a in server.calls)) == len(server.calls)  # no call twice


def test_closed_means_the_final_column_and_closed_tasks_are_not_read_further(tmp_path):
    server = LiveKaneo([task(1), task(2, column="done"), task(3)])
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert {i["id"]: i["state"] for i in items} == {tid(1): "open", tid(2): "closed", tid(3): "open"}
    assert server.count("get_task_relations") == 2  # the closed task's relations are not read


def test_archived_and_planned_tasks_are_kept_as_closed_with_a_warning(tmp_path):
    server = LiveKaneo([task(1)], archived=[task(8)], planned=[task(9)])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert {i["id"]: i["state"] for i in items} == {tid(1): "open", tid(8): "closed", tid(9): "closed"}
    assert any("archived or planned" in w and "UNVERIFIED" in w for w in run.warnings)
    assert server.count("get_task_relations") == 1


def test_parents_come_from_subtask_relations_the_task_is_the_target_of(tmp_path):
    server = LiveKaneo([task(1, labels=["epic"]), task(2), task(3), task(4)],
                       [relation("rel1", 1, 2), relation("rel2", 2, 3), relation("rel3", 4, 2, "related"),
                        relation("rel4", 3, 4, "blocks")])
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    got = by_id(items)
    assert (got[tid(2)]["parent"], got[tid(2)]["parents"]) == (tid(1), [tid(1)])
    assert got[tid(3)]["parent"] == tid(2) and got[tid(1)]["parent"] is None and got[tid(4)]["parents"] == []
    assert got[tid(1)]["kind"] == "epic" and got[tid(2)]["kind"] == "item"


def test_two_parents_are_kept_as_a_list_and_none_is_chosen(tmp_path):
    server = LiveKaneo([task(1), task(2), task(3)], [relation("rel1", 1, 3), relation("rel2", 2, 3)])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    got = by_id(items)[tid(3)]
    assert got["parents"] == [tid(1), tid(2)] and got["parent"] is None
    assert any("more than one parent" in w for w in run.warnings)


def test_related_pages_are_followed_and_labels_are_the_union(tmp_path):
    names = [f"label-{n}" for n in range(5)]
    server = LiveKaneo([task(1, labels=names), task(2, labels=["epic"])], label_chunk=2)
    items, batches = drive(prepare(tmp_path), server, tmp_path)
    assert sorted(by_id(items)[tid(1)]["labels"]) == sorted(names) and by_id(items)[tid(2)]["kind"] == "epic"
    assert sorted(a.get("relatedPage", 1) for t, a in server.calls if t == "list_tasks") == [1, 2, 3]


def test_labels_are_none_when_the_budget_stops_the_related_pages(tmp_path):
    server = LiveKaneo([task(1, labels=[f"l{n}" for n in range(5)])], label_chunk=2)
    run = prepare(tmp_path, budget={"max_items": 500, "max_pages": 2})
    items, _ = drive(run, server, tmp_path)
    assert items[0]["labels"] is None  # a partial list would feed a wrong replace decision
    assert any("budget reached" in w for w in run.warnings)


def test_a_deferred_description_is_read_with_get_task(tmp_path):
    server = LiveKaneo([task(1, description="Problem. Done when it works.", deferred=True), task(2)])
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert by_id(items)[tid(1)]["description"] == "Problem. Done when it works."
    assert server.count("get_task") == 1


def test_comments_are_normalized_to_body_author_at(tmp_path):
    comment = {"id": "c1", "content": "groom ask-later marker\nrun: r1", "createdAt": "2026-11-02T10:00:00.000Z"}
    server = LiveKaneo([task(1)], comments={tid(1): [comment]})
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert items[0]["comments"] == [{"body": comment["content"], "author": None, "at": "2026-11-02T10:00:00.000Z"}]
    assert run.state["comments_read"] is True


def test_created_at_is_a_floor_for_activity_only_inside_the_stale_window_and_version_is_none(tmp_path):
    """Activity is never older than the creation time, so a task created inside `stale_days` cannot be stale; an older
    one has no known activity (None: the stale check says it cannot verify), never a guessed one."""
    server = LiveKaneo([task(1, createdAt="2026-11-01T10:00:00.000Z"), task(2, createdAt="2025-01-01T10:00:00.000Z")])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    got = by_id(items)
    assert got[tid(1)]["activity"] == "2026-11-01T10:00:00.000Z" and got[tid(2)]["activity"] is None
    assert all(i["version"] is None for i in items)
    flags = {k.rsplit("/", 1)[1]: [f for f in v if f["name"] == "stale"] for k, v in session.analyze(run, items, docs=[])["flags"].items()}
    assert flags[tid(1)] == [] and "cannot be verified" in flags[tid(2)][0]["evidence"]


def test_a_single_get_task_reply_gets_a_version_from_the_fields_a_write_could_clobber():
    base = {"id": tid(1), "title": "T", "description": "D", "status": "open", "columnId": "col-open"}
    v = session.normalize_item("kaneo", "mcp", base)["version"]
    assert v == session.normalize_item("kaneo", "mcp", dict(base, priority="high"))["version"]
    for field, value in (("title", "T2"), ("description", "D2"), ("status", "done"), ("columnId", "col-done")):
        assert session.normalize_item("kaneo", "mcp", dict(base, **{field: value}))["version"] != v, field
    assert session.normalize_item("kaneo", "mcp", base)["state"] is None  # the status slug does not say closed


# ---- refusals: a reply that is missing, bad or unusable is never read as absent ---------------------------


def _first_batch(run, tmp_path, server):
    out = session.step_collect(run, {})
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state")
    return entries, kl.Agent(tmp_path / "state", server)


def test_a_missing_reply_is_not_an_empty_one(tmp_path):
    run = prepare(tmp_path)
    _first_batch(run, tmp_path, LiveKaneo([task(1)]))
    out = session.step_collect(run, guard.load_replies(run.run_id, state_dir=tmp_path / "state"))
    assert [c["args"]["page"] for c in out["needs"]] == [1]  # still asked for, not treated as a project without tasks


@pytest.mark.parametrize("response,kind", [
    ({"isError": True, "content": [{"type": "text", "text": "boom"}]}, "error"),
    ([{"type": "text", "text": "not json"}], "malformed"),
])
def test_an_error_or_malformed_reply_stops_the_planner(tmp_path, response, kind):
    run = prepare(tmp_path)
    entries, agent = _first_batch(run, tmp_path, LiveKaneo([task(1)]))
    import json
    for e in entries:
        payload = {"hook_event_name": "PostToolUse", "tool_name": f"mcp__kaneo__{e['tool']}", "tool_input": e["args"],
                   "tool_response": response}
        guard.hook_main(json.dumps(payload), agent.env)
    records = guard.load_replies(run.run_id, state_dir=tmp_path / "state")
    assert [r["kind"] for r in records.values()] == [kind]
    with pytest.raises(session.StepRefused):
        session.step_collect(run, records)


@pytest.mark.parametrize("reply", [
    {"data": {"columns": "x"}, "pagination": {"totalPages": 1, "relatedTotalPages": 1}},
    {"data": {"columns": []}, "pagination": {"totalPages": "1", "relatedTotalPages": 1}},
    {"data": {"columns": []}},
    [],
    {"data": {"columns": [{"isFinal": "yes", "tasks": []}]}, "pagination": {"totalPages": 1, "relatedTotalPages": 1}},
], ids=["columns-not-a-list", "pages-not-int", "no-pagination", "array", "isfinal-not-bool"])
def test_a_list_reply_of_an_unknown_shape_is_refused_not_guessed(tmp_path, reply):
    run = prepare(tmp_path)
    entries, agent = _first_batch(run, tmp_path, None)
    import json
    e = entries[0]
    payload = {"hook_event_name": "PostToolUse", "tool_name": "mcp__kaneo__list_tasks", "tool_input": e["args"],
               "tool_response": kl.blocks(reply)}
    guard.hook_main(json.dumps(payload), agent.env)
    with pytest.raises(session.NormalizationError):
        session.step_collect(run, guard.load_replies(run.run_id, state_dir=tmp_path / "state"))


def test_a_relation_reply_that_is_not_an_array_of_relations_is_refused(tmp_path):
    server = LiveKaneo([task(1)])
    run = prepare(tmp_path)
    agent = kl.Agent(tmp_path / "state", server)
    out = session.step_collect(run, {})
    agent.run_batch(guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state"))
    out = session.step_collect(run, guard.load_replies(run.run_id, state_dir=tmp_path / "state"))
    entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]], state_dir=tmp_path / "state")
    for e in entries:
        reply = {"oops": 1} if e["tool"] == "get_task_relations" else server.call(e["tool"], e["args"])
        agent.server = type("S", (), {"call": staticmethod(lambda t, a, r=reply: r)})
        agent.run_call(e["tool"], e["args"])
    with pytest.raises(session.NormalizationError):
        session.step_collect(run, guard.load_replies(run.run_id, state_dir=tmp_path / "state"))


def test_a_task_id_the_profile_would_not_accept_is_refused(tmp_path):
    bad = task(1)
    bad["id"] = "bad id;rm"
    run = prepare(tmp_path)
    with pytest.raises(session.NormalizationError):
        drive(run, LiveKaneo([bad]), tmp_path)


def test_the_items_flow_into_analyze_and_the_snapshot(tmp_path):
    server = LiveKaneo([task(1, labels=["epic"]), task(2), task(3, description=""), task(4, column="done")],
                       [relation("rel1", 1, 2)])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    out = session.analyze(run, items, docs=[])
    flags = {k.rsplit("/", 1)[1]: [f["name"] for f in v] for k, v in out["flags"].items()}
    assert "no-problem-statement" in flags[tid(3)] and flags[tid(4)] == []
    assert "no-parent" not in flags[tid(2)] and "no-parent" in flags[tid(3)]  # parents are read now: no-parent is checked
    closed = {n["id"] for n in out["snapshot"]["nodes"] if n.get("closed")}
    assert closed == {f"tracker:{kl.PROJECT}/{tid(4)}"}
    assert not any("parents are not readable" in w for w in run.warnings)
    session.finish(run)


def test_a_task_with_two_parents_is_not_an_orphan_and_gets_no_proposal(tmp_path):
    """`parent` is None (none is chosen), but the task has parents: no `no-parent` flag, no orphan cluster entry."""
    server = LiveKaneo([task(1, labels=["epic"]), task(2, labels=["epic"]), task(3), task(4)],
                       [relation("rel1", 1, 3), relation("rel2", 2, 3), relation("rel3", 1, 4)])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    out = session.analyze(run, items, docs=[])
    node = f"tracker:{kl.PROJECT}/{tid(3)}"
    assert "no-parent" not in [f["name"] for f in out["flags"][node]]
    homes = [c["type"].split(":")[0] for c in out["clusters"]["clusters"] if node in [i["id"] for i in c.get("items", [])]]
    assert not [h for h in homes if "orphan" in h or "needs-epic" in h], homes
    assert not [p for c in out["clusters"]["clusters"] for p in c["proposals"] if p["op"] == "set_parent" and p["item"] == tid(3)]
    assert any("more than one parent" in w for w in run.warnings)


def test_a_mixed_case_random_user_id_does_not_trip_the_secret_scan(tmp_path):
    """Real auth ids can be 32 mixed-case characters: the reply must still be stored, or no real project could be read."""
    server = LiveKaneo([task(1, userId="aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dE")])
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert len(items) == 1


def test_an_item_carries_its_ticket_key_from_the_project_slug_and_the_task_number(tmp_path):
    """#273: `<slug>-<number>`, the tracker's own key (the double's project slug is `example`)."""
    server = LiveKaneo([task(1, number=18), task(2, number=20)])
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert {i["id"]: i["key"] for i in items} == {tid(1): "example-18", tid(2): "example-20"}


def test_orphans_citing_an_epics_ticket_key_are_grouped_under_it_and_the_epic_is_no_orphan(tmp_path):
    """#273 end to end: `Part of example-18` in a description reaches the epic like `#18` would on gh."""
    def body(n, cite):
        return f"## Problem\nThe upload {n} fails after token expiry.\n\n## Acceptance criteria\n- [ ] retry once\n\n{cite}\n"

    server = LiveKaneo([task(1, number=18, labels=["epic"], description=body(1, "")),
                        task(2, number=19, description=body(2, "Part of example-18.")),
                        task(3, number=20, description=body(3, "See EXAMPLE-18 too."))])
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    clusters = session.analyze(run, items, docs=[])["clusters"]["clusters"]
    node = lambda n: f"tracker:{kl.PROJECT}/{tid(n)}"  # noqa: E731
    orphans = [c for c in clusters if c["type"] == "orphans"]
    assert node(1) not in {i["id"] for c in orphans for i in c["items"]}
    moved = {p["item"]: p["after"] for c in orphans for p in c["proposals"] if p["op"] == "set_parent"}
    assert moved == {node(2): node(1), node(3): node(1)}, clusters


def test_a_project_slug_that_cannot_prefix_a_readable_key_gives_no_key_and_a_warning(tmp_path):
    server = LiveKaneo([task(1, number=5)])
    real = server.call

    def call(tool, args):
        out = real(tool, args)
        if tool == "list_tasks":
            out["data"]["slug"] = "my-proj"
        return out

    server.call = call
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert items[0]["key"] is None and any("my-proj" in w and "ticket keys" in w for w in run.warnings)


def test_two_items_with_one_key_make_that_key_cite_nothing(tmp_path):
    """The double gives every task without a `number` the number 1: one key, two items, so no edge."""
    run = prepare(tmp_path)
    items, _ = drive(run, LiveKaneo([task(1, labels=["epic"]), task(2), task(3, number=7)]), tmp_path)
    own = {i["id"]: dict(i, description="Part of example-1.") for i in items}
    refs = session._references(list(own.values()), set())
    assert refs == {}


def comment(text, at):
    return {"content": text, "createdAt": at}


def test_activity_is_the_newest_comment_even_when_it_is_older_than_the_stale_window(tmp_path):
    """A7/C8: a known old time is said as it is, so the stale check flags the task as stale, not as unverifiable."""
    server = LiveKaneo([task(1, createdAt="2025-01-01T10:00:00.000Z")],
                       comments={tid(1): [comment("a", "2025-03-01T10:00:00.000Z"), comment("b", "2025-06-01T10:00:00.000Z")]})
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert items[0]["activity"] == "2025-06-01T10:00:00.000Z"
    flag = [f for f in session.analyze(run, items, docs=[])["flags"][items[0]["node_id"]] if f["name"] == "stale"][0]
    assert "cannot be verified" not in flag["evidence"]


def test_groom_own_comment_does_not_count_as_activity(tmp_path):
    import changelog
    block = changelog.render_block("r", "1", [{"proposal": "p-1", "run_id": "r", "item": "1", "op": "comment", "field": "comments",
                                               "before": None, "after": "Groom: stale?", "tier": "additive", "decision_id": "d", "at": "t"}])
    server = LiveKaneo([task(1, createdAt="2025-01-01T10:00:00.000Z")],
                       comments={tid(1): [comment("Still needed.", "2025-06-01T10:00:00.000Z"),
                                          comment("Groom: stale?", "2026-12-20T10:00:00.000Z"),
                                          comment(block, "2026-12-20T10:00:00.000Z")]})
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert items[0]["activity"] == "2025-06-01T10:00:00.000Z"


def test_comments_with_no_times_leave_the_created_floor(tmp_path):
    server = LiveKaneo([task(1, createdAt="2026-11-01T10:00:00.000Z")], comments={tid(1): [{"content": "no time"}]})
    items, _ = drive(prepare(tmp_path), server, tmp_path)
    assert items[0]["activity"] == "2026-11-01T10:00:00.000Z"


def test_a_comment_older_than_the_in_window_creation_never_lowers_the_activity(tmp_path):
    """Activity is never older than creation: a back-dated comment must not make a fresh task stale."""
    server = LiveKaneo([task(1, createdAt="2026-11-20T10:00:00.000Z")], comments={tid(1): [comment("old", "2024-01-01T10:00:00.000Z")]})
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert items[0]["activity"] == "2026-11-20T10:00:00.000Z"
    assert [f for f in session.analyze(run, items, docs=[])["flags"][items[0]["node_id"]] if f["name"] == "stale"] == []


def test_a_lowercase_z_comment_time_is_read_like_an_uppercase_one(tmp_path):
    server = LiveKaneo([task(1, createdAt="2025-01-01T10:00:00.000Z")],
                       comments={tid(1): [comment("a", "2026-11-25T10:00:00Z"), comment("b", "2026-11-26T10:00:00z")]})
    run = prepare(tmp_path)
    items, _ = drive(run, server, tmp_path)
    assert items[0]["activity"] == "2026-11-26T10:00:00Z"
    assert [f for f in session.analyze(run, items, docs=[])["flags"][items[0]["node_id"]] if f["name"] == "stale"] == []
