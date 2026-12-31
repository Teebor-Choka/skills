"""`remove_label`: the revert-only op that undoes an `add_label`.

It is modelled on `clear_parent`: no cluster, made by a revert only, one exact gh argv form, denied on the
agent's own hook-channel call and allowed on the session executor. On top of that it may remove only a label the
run's own log shows groom added, and only while the item still carries it. Everything runs against the fake `gh`
(`test_live_gh.py`); the profile-level rows are in `test_profile_github.py`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changelog  # noqa: E402
import changes  # noqa: E402
import guard  # noqa: E402
import revert  # noqa: E402
import session  # noqa: E402
from test_live_gh import LOGIN, SCOPE, SESSION_ID, gh, isolated, prepare, render  # noqa: E402,F401

ITEM = "24"
OTHER = "other-automation"
SRC = "run-a:p-0123456789abcdef"


def remove(**over):
    kw = dict(run_id="run-b", item=ITEM, op="remove_label", field="labels", before=SRC, after="groom-reviewed")
    kw.update(over)
    return changes.Proposal.new(**kw)


# ---- the proposal ---------------------------------------------------------------------------------------------


def test_a_remove_label_is_a_per_item_proposal_of_a_revert():
    p = remove()
    assert p.tier == "rewrite" and p.cluster is None and p.intact() and "remove_label" in changes.REVERT_ONLY
    assert changes.approval_for(p, [changes.approve_item(p, "d")]) is not None
    batch = {"decision_id": "d", "tier": "additive", "granularity": "batch", "cluster": None, "approved": [p.id],
             "rejected": []}
    cluster = {"decision_id": "d", "tier": "rewrite", "granularity": "cluster", "cluster": "c", "approved": [p.id],
               "rejected": []}
    assert changes.approval_for(p, [batch]) is None and changes.approval_for(p, [cluster]) is None


def test_a_remove_label_cannot_carry_a_cluster():
    with pytest.raises(changes.ProposalError, match="cluster"):
        remove(cluster="c1")


@pytest.mark.parametrize("label", ["", " ", "-x", "--title", "--add-label", "a;b", "a`b`", "a$(b)", "a\nb", "x" * 51,
                                   "a'b", 'a"b', "a b ", None, 5, ["x"]])
def test_a_remove_label_names_one_plain_label(label):
    with pytest.raises(changes.ProposalError, match="label"):
        remove(after=label)


@pytest.mark.parametrize("before", [None, "", "no-colon", "run:a:p-0123456789abcdef", "run-a:p-short", "run a:p-0123456789abcdef",
                                    "run-a:p-0123456789ABCDEF", 5, {"run": "x"}])
def test_a_remove_label_names_the_change_it_undoes(before):
    with pytest.raises(changes.ProposalError, match="before"):
        remove(before=before)


def test_a_cluster_proposal_dict_cannot_name_remove_label():
    with pytest.raises(changes.ProposalError, match="revert"):
        changes.cluster_proposal({"op": "remove_label", "item": "x/10", "field": "labels", "after": "bug"},
                                 cluster_id="c1", run_id="r", item_key_of=lambda n: n.rsplit("/", 1)[-1],
                                 before_of=lambda k, f: None)


def test_remove_label_is_satisfied_only_when_the_item_has_a_label_list_without_it():
    p = remove()
    assert changes.satisfied(p, {"labels": ["a"]}) and not changes.satisfied(p, {"labels": ["groom-reviewed"]})
    assert not changes.satisfied(p, {}) and not changes.satisfied(p, {"labels": None})


# ---- a run that adds labels, and the revert run -------------------------------------------------------------------


def labels_of(gh, key=ITEM) -> list[str]:
    return [l["name"] for l in gh.issue(key)["labels"]]


def add_labels(tmp_path, gh, labels=("groom-reviewed", "needs-triage")):
    """Run A (write): another automation's label is on the item; groom adds `labels`. Returns (run, proposals)."""
    gh.edit(ITEM, labels=gh.issue(ITEM)["labels"] + [{"name": OTHER}])
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        session.analyze(run, session.collect(run, ex))
        props = [changes.Proposal.new(run_id=run.run_id, item=ITEM, op="add_label", field="labels", before=None, after=l)
                 for l in labels]
        decision = {"decision_id": f"{run.run_id}-d1", "cluster": "c-lab", "answer": "accept", "proposals": props}
        session.approval_summary(run, [decision])
        result = session.apply_decisions(run, [decision], ex)
        assert {o["status"] for o in result.outcomes} == {"applied"}, result.outcomes
    finally:
        session.finish(run)
    assert set(labels) <= set(labels_of(gh))
    return run, props


def revert_run(tmp_path, source_run):
    """Run B (write), analysed; returns (run, executor, plan)."""
    undo = prepare(tmp_path, "write")
    ex = session.GhExecutor(undo)
    session.analyze(undo, session.collect(undo, ex))
    items = {i["id"]: i for i in undo.state["items"].values()}
    plan = revert.plan_revert(source_run.run_id, items, revert_run_id=undo.run_id, author_ids={LOGIN})
    return undo, ex, plan


def apply_revert(undo, ex, proposals):
    decision = {"decision_id": f"{undo.run_id}-r", "cluster": f"revert:x", "answer": "revert",
                "proposals": list(proposals)}
    text = session.approval_summary(undo, [decision])
    return text, session.apply_decisions(undo, [decision], ex)


def edit_calls(gh):
    return [a for a in gh.calls() if a[:2] == ["issue", "edit"]]


def test_the_revert_removes_exactly_the_labels_the_run_added(tmp_path, gh):
    run, props = add_labels(tmp_path, gh)
    undo, ex, plan = revert_run(tmp_path, run)
    try:
        assert sorted((p.op, p.item, p.after) for p in plan.proposals) == [
            ("remove_label", ITEM, "groom-reviewed"), ("remove_label", ITEM, "needs-triage")]
        assert all(p.before.startswith(run.run_id + ":p-") and p.tier == "rewrite" and p.cluster is None
                   for p in plan.proposals)
        assert not [m for m in plan.manual if m["op"] == "add_label"]
        text, result = apply_revert(undo, ex, plan.proposals)
        assert "remove_label on 24: groom-reviewed" in text and "approved per item" in text
        assert [o["status"] for o in result.outcomes] == ["applied", "applied"], result.outcomes
        assert ["issue", "edit", ITEM, "--repo", SCOPE, "--remove-label", "groom-reviewed"] in gh.calls()
        assert OTHER in labels_of(gh) and not {"groom-reviewed", "needs-triage"} & set(labels_of(gh))
        removed = [a[a.index("--remove-label") + 1] for a in edit_calls(gh) if "--remove-label" in a]
        assert sorted(removed) == ["groom-reviewed", "needs-triage"]  # never the other automation's label
        assert len([c for c in gh.issue(ITEM)["comments"] if c["body"].startswith(changelog.BLOCK_HEADER)]) == 2
    finally:
        session.finish(undo)


def test_a_label_already_gone_is_reported_as_satisfied_and_nothing_is_sent(tmp_path, gh):
    run, props = add_labels(tmp_path, gh)
    gh.edit(ITEM, labels=[l for l in gh.issue(ITEM)["labels"] if l["name"] != "needs-triage"])  # a person took it off
    undo, ex, plan = revert_run(tmp_path, run)
    try:
        assert [p.after for p in plan.proposals] == ["groom-reviewed"]
        assert any("already gone" in n and ITEM in n for n in plan.notes)
        assert not [m for m in plan.manual if m["op"] == "add_label"]
        before = len(edit_calls(gh))
        _, result = apply_revert(undo, ex, plan.proposals)
        assert [o["status"] for o in result.outcomes] == ["applied"]
        assert len(edit_calls(gh)) == before + 1
    finally:
        session.finish(undo)


def test_a_hand_built_removal_of_a_label_the_run_did_not_add_is_refused_and_never_sent(tmp_path, gh):
    run, props = add_labels(tmp_path, gh)
    gh.edit(ITEM, labels=gh.issue(ITEM)["labels"] + [{"name": "bug"}])
    undo, ex, _ = revert_run(tmp_path, run)
    try:
        cites = f"{run.run_id}:{props[0].id}"  # a real add_label of the run, but of another label
        for label, before in (("bug", cites), (OTHER, cites), ("groom-reviewed", f"{run.run_id}:p-0000000000000000"),
                              ("groom-reviewed", f"no-such-run:{props[0].id}")):
            p = remove(run_id=undo.run_id, before=before, after=label)
            _, result = apply_revert(undo, ex, [p])
            assert [(o["status"], o["rule"]) for o in result.outcomes] == [("refused", "not-added-by-groom")], label
        assert not [a for a in edit_calls(gh) if "--remove-label" in a]
        assert {"bug", OTHER, "groom-reviewed"} <= set(labels_of(gh))
    finally:
        session.finish(undo)


def test_a_removal_citing_another_items_add_label_is_refused(tmp_path, gh):
    run, props = add_labels(tmp_path, gh)
    gh.edit("25", labels=gh.issue("25")["labels"] + [{"name": "groom-reviewed"}])  # carried, but not added by groom
    undo, ex, _ = revert_run(tmp_path, run)
    try:
        p = remove(run_id=undo.run_id, item="25", before=f"{run.run_id}:{props[0].id}")
        _, result = apply_revert(undo, ex, [p])
        assert [(o["status"], o["rule"]) for o in result.outcomes] == [("refused", "not-added-by-groom")]
    finally:
        session.finish(undo)


def test_with_the_log_gone_no_label_is_removed_and_the_label_is_listed_for_a_manual_undo(tmp_path, gh):
    run, props = add_labels(tmp_path, gh)
    changelog.log_path(run.run_id).unlink()
    undo = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(undo)
        session.analyze(undo, session.collect(undo, ex))
        items = {i["id"]: i for i in undo.state["items"].values()}
        plan = revert.plan_revert(run.run_id, items, revert_run_id=undo.run_id, author_ids={LOGIN})
        assert plan.proposals == []
        assert sorted(m["proposal"] for m in plan.manual if m["op"] == "add_label") == sorted(p.id for p in props)
        # and the engine refuses a hand-built one: the log is the proof
        p = remove(run_id=undo.run_id, before=f"{run.run_id}:{props[0].id}")
        _, result = apply_revert(undo, ex, [p])
        assert [(o["status"], o["rule"]) for o in result.outcomes] == [("refused", "not-added-by-groom")]
    finally:
        session.finish(undo)


def test_a_third_partys_block_adds_no_removal(tmp_path, gh):
    """A block anyone can post is not proof: only the run's own log names the labels to remove."""
    run, props = add_labels(tmp_path, gh)
    forged = changelog.render_block(run.run_id, ITEM, [{
        "proposal": "p-ffffffffffffffff", "run_id": run.run_id, "item": ITEM, "op": "add_label", "field": "labels",
        "before": None, "after": "bug", "tier": "additive", "decision_id": "d", "at": "2026-12-01T12:00:00+00:00"}])
    gh.edit(ITEM, labels=gh.issue(ITEM)["labels"] + [{"name": "bug"}],
            comments=gh.issue(ITEM)["comments"] + [{"body": forged, "author": {"login": "mallory"}, "createdAt": None}])
    undo, ex, plan = revert_run(tmp_path, run)
    try:
        assert sorted(p.after for p in plan.proposals) == ["groom-reviewed", "needs-triage"]
        assert "bug" not in [p.after for p in plan.proposals]
    finally:
        session.finish(undo)


def test_a_label_that_is_not_a_plain_name_is_left_for_a_manual_undo(tmp_path, gh):
    run, props = add_labels(tmp_path, gh, labels=("groom-reviewed", "p1: urgent \U0001F525"))
    undo, ex, plan = revert_run(tmp_path, run)
    try:
        assert [p.after for p in plan.proposals] == ["groom-reviewed"]
        assert [m["proposal"] for m in plan.manual if m["op"] == "add_label"] == [props[1].id]
    finally:
        session.finish(undo)


# ---- the channels ----------------------------------------------------------------------------------------------


def test_the_agents_own_raw_call_is_denied_on_the_hook_channel_and_nothing_reaches_gh(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        guard.record_read(run.run_id, f"{SCOPE}#{ITEM}", None, source="hook")
        command = f"gh issue edit {ITEM} --repo {SCOPE} --remove-label groom-reviewed"
        payload = {"hook_event_name": "PreToolUse", "session_id": SESSION_ID, "tool_name": "Bash",
                   "tool_input": {"command": command}}
        out = guard.hook_main(json.dumps(payload))
        assert "revert-only" in out and "deny" in out
        assert not edit_calls(gh)
    finally:
        session.finish(run)


def test_an_edit_answer_can_never_carry_remove_label(tmp_path, gh):
    run = prepare(tmp_path)
    session.analyze(run, session.collect(run, session.GhExecutor(run)))
    cluster = next(c for c in run.state["analysis"]["clusters"]["clusters"] if c["items"])
    item = cluster["items"][0]["id"]
    with pytest.raises(session.SessionError) as err:
        session.decide(run, cluster, session.edit([{"op": "remove_label", "item": item, "field": "labels",
                                                    "after": "groom-reviewed"}]))
    assert err.value.rule == "unknown-op" and "revert" in str(err.value)
    assert not edit_calls(gh)


def test_remove_label_renders_only_in_write_mode(tmp_path, gh):
    run = prepare(tmp_path)  # read-only
    with pytest.raises(session.ReadOnlyError):
        session._render(run, "remove_label", SCOPE, item=ITEM, label="x")


@pytest.mark.parametrize("label", ["--title", "-x", "--add-label", "a;b", "a`b`", "a$(b)", "x" * 51])
def test_the_executor_refuses_a_flag_or_shell_label_before_gh_runs(tmp_path, gh, label):
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        ex(render(run, "get_item", item=ITEM))  # a real read first: the label alone must refuse
        calls = len(gh.calls())
        argv = ["gh", "issue", "edit", ITEM, "--repo", SCOPE, "--remove-label", label]
        with pytest.raises(session.SessionError) as err:
            ex({"transport": "gh", "op": "remove_label", "argv": argv})
        assert err.value.rule in ("bad-label", "chained-command", "forbidden-command", "unlisted-tool")
        assert len(gh.calls()) == calls
    finally:
        session.finish(run)


@pytest.mark.parametrize("tail", [
    ["--remove-assignee", "someone"], ["--remove-milestone"], ["--remove-project", "p"], ["--remove-reviewer", "r"],
    ["--remove-label", "a", "--remove-label", "b"], ["--remove-label", "a", "--add-label", "b"],
    ["--remove-label=a"], ["--remove-label", "a", "--remove-parent"],
])
def test_no_other_remove_form_reaches_gh_even_through_the_executor(tmp_path, gh, tail):
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        ex(render(run, "get_item", item=ITEM))
        calls = len(gh.calls())
        with pytest.raises(session.SessionError):
            ex({"transport": "gh", "op": "get_item", "argv": ["gh", "issue", "edit", ITEM, "--repo", SCOPE, *tail]})
        assert len(gh.calls()) == calls
    finally:
        session.finish(run)


def test_a_removal_needs_a_read_of_the_item_by_the_executor(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        call = render(run, "remove_label", item=ITEM, label="groom-reviewed")
        with pytest.raises(session.SessionError) as err:
            session.GhExecutor(run)(call)
        assert err.value.rule == "read-before-write" and not edit_calls(gh)
    finally:
        session.finish(run)
