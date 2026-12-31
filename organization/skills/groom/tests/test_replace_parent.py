"""A `set_parent` on an item that already has a parent replaces it (gh does it silently, no error), so it is
shown as `REPLACES parent X` and approved per item, never by a cluster approval.

Orphan adoption (no parent before) is unchanged: a cluster approval still covers it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changes  # noqa: E402
import session  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE  # noqa: E402
from test_live_gh import prepare  # noqa: E402


def move(item="10", before="3", after="4", cluster="c-move", run_id="r1"):
    return changes.Proposal.new(run_id=run_id, item=item, op="set_parent", field="parent", before=before, after=after,
                                cluster=cluster)


# ---- the engine: a cluster approval never covers a replacement ------------------------------------------------


def test_a_cluster_approval_does_not_cover_a_move_that_replaces_a_parent():
    replace, adopt = move(item="10", before="3"), move(item="11", before=None)
    cluster = {"decision_id": "d", "tier": "move", "granularity": "cluster", "cluster": "c-move",
               "approved": [replace.id, adopt.id], "rejected": []}
    assert changes.approval_for(replace, [cluster]) is None
    assert changes.approval_for(adopt, [cluster]) is cluster  # an orphan's first parent keeps its cluster approval
    assert changes.approval_for(replace, [changes.approve_item(replace, "d")]) is not None


def test_approve_cluster_refuses_a_replacement_and_names_it():
    replace, adopt = move(item="10", before="3"), move(item="11", before=None)
    with pytest.raises(changes.BatchError, match=replace.id):
        changes.approve_cluster("c-move", [replace, adopt], "d")
    assert changes.approve_cluster("c-move", [adopt], "d")["approved"] == [adopt.id]


def test_a_per_item_rejection_still_overrides(tmp_path):
    replace = move(item="10", before="3")
    rejected = changes.approve_item(replace, "d", approve=False)
    assert changes.approval_for(replace, [changes.approve_item(replace, "d"), rejected]) is None


def test_the_session_approves_a_replacement_per_item_and_an_adoption_per_cluster(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        replace, adopt = move(item="10", before="3", run_id=run.run_id), move(item="11", before=None, run_id=run.run_id)
        approvals = session._approvals(
            run, [({"decision_id": "d-1"}, replace), ({"decision_id": "d-1"}, adopt)], set(changes.TIERS))
        assert changes.approval_for(replace, approvals)["granularity"] == "item"
        assert changes.approval_for(adopt, approvals)["granularity"] == "cluster"
    finally:
        session.finish(run)


# ---- the summary ---------------------------------------------------------------------------------------------


def test_the_summary_says_replaces_for_a_replacement_and_not_for_an_adoption(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        replace, adopt = move(item="10", before="3", run_id=run.run_id), move(item="11", before=None, run_id=run.run_id)
        decision = {"decision_id": "d-1", "cluster": "c-move", "answer": "accept", "proposals": [replace, adopt]}
        text = session.render_summary(run, [decision])[0]
        assert "10: REPLACES parent 3 with 4" in text and "per-item approval record" in text
        assert "11: parent (none) -> 4" in text and "REPLACES parent" not in text.split("11:")[1]
    finally:
        session.finish(run)


# ---- through the CLI and the fake gh: an `edit` answer on an item that has a parent, and its revert -------------


def an_item_with_a_parent(doc, gh):
    """A member of the `unclear` cluster that has a parent, another member as the new parent, and the old parent."""
    cluster = next(c for c in doc["clusters"] if c["type"] == "unclear")
    for member in cluster["items"]:
        key = member.rsplit("/", 1)[1]
        parent = gh.issue(key)["parent"]
        if parent is None:
            continue
        target = next(m for m in cluster["items"] if m != member and m.rsplit("/", 1)[1] != str(parent["number"]))
        return cluster, member, key, str(parent["number"]), target
    raise AssertionError("the fixture has no unclear item with a parent")


def decide_move(capsys, monkeypatch, cluster, member, target):
    payload = json.dumps([{"op": "set_parent", "item": member, "field": "parent", "after": target}])
    assert cli(capsys, "decide", cluster["n"], "edit", "--json", "-", stdin=payload, monkeypatch=monkeypatch)[0] == 0


def test_an_edit_move_of_an_item_that_has_a_parent_is_shown_as_replaces_and_applies_per_item(capsys, gh, monkeypatch):
    doc = start(capsys, "--write")
    cluster, member, key, old, target = an_item_with_a_parent(doc, gh)
    new = target.rsplit("/", 1)[1]
    decide_move(capsys, monkeypatch, cluster, member, target)
    summary = cli_json(capsys, "summary")[1]
    assert f"{key}: REPLACES parent {old} with {new}" in summary["text"]
    code, res, err = cli_json(capsys, "apply", "--approve", summary["hash"])
    assert code == 0 and [o["status"] for o in res["outcomes"]] == ["applied"], (err, res)
    assert ["issue", "edit", key, "--repo", SCOPE, "--parent", new] in gh.calls()
    assert gh.issue(key)["parent"] == {"number": int(new)}
    cli(capsys, "finish")


def test_the_revert_that_restores_the_old_parent_replaces_too_and_is_approved_per_item(capsys, gh, monkeypatch):
    doc = start(capsys, "--write")
    run_a = doc["run_id"]
    cluster, member, key, old, target = an_item_with_a_parent(doc, gh)
    new = target.rsplit("/", 1)[1]
    decide_move(capsys, monkeypatch, cluster, member, target)
    assert cli(capsys, "apply", "--approve", cli_json(capsys, "summary")[1]["hash"])[0] == 0
    cli(capsys, "finish")
    start(capsys, "--write")
    code, plan, err = cli_json(capsys, "revert", run_a)
    assert code == 0, err
    assert [(p["item"], p["op"], p["tier"]) for p in plan["proposals"]] == [(key, "set_parent", "move")]
    summary = cli_json(capsys, "summary")[1]
    assert f"{key}: REPLACES parent {new} with {old}" in summary["text"]
    code, res, err = cli_json(capsys, "apply", "--approve", summary["hash"])
    assert code == 0 and [o["status"] for o in res["outcomes"]] == ["applied"], (err, res)
    assert gh.issue(key)["parent"] == {"number": int(old)}
    cli(capsys, "finish")


def test_a_repair_that_replaces_a_parent_is_not_covered_by_a_cluster_approval(tmp_path):
    from test_changes import Env
    env = Env(tmp_path)
    p = changes.Proposal.new(run_id="run-a", item="10", op="set_parent", field="parent", before="3", after="4",
                             cluster="c")
    import changelog
    changelog.append("run-a", "failed-partial", changelog.make_record(p, "d", at="2026-12-01T12:00:00+00:00"),
                     state_dir=env.sd)
    env.next_run("run-b")
    (fix,) = changes.repairs("run-a", env.items(), run_id="run-b", state_dir=env.sd)
    assert fix.before == "3" and fix.cluster == "repair:run-a"
    with pytest.raises(changes.BatchError):
        changes.approve_cluster(fix.cluster, [fix], "d2")
    forged = {"decision_id": "d2", "tier": "move", "granularity": "cluster", "cluster": fix.cluster,
              "approved": [fix.id], "rejected": []}
    assert changes.approval_for(fix, [forged]) is None
    assert changes.approval_for(fix, [changes.approve_item(fix, "d2")]) is not None
