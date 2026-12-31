"""Block 8: revert from the comment block, from the local log, and refusal when neither matches.

"Byte for byte" is checked on `FakeTracker.dumps()` through `normalized()`, which drops only what a
write necessarily changes and the contract cannot undo: `version`, `updated_at` and groom's own
change record comments (INV-6 records the revert too, and the contract has no comment delete).
Additive changes (label, link, comment) have no inverse op in the contract, so revert lists them for
a manual undo instead of claiming them reverted; the byte-for-byte run therefore uses rewrites and
moves.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changelog  # noqa: E402
import changes  # noqa: E402
import revert  # noqa: E402
from test_changes import Env, normalized, statuses  # noqa: E402


def five_changes(env: Env):
    """Three rewrites and two moves in run-a, applied and finished. Returns the proposals."""
    rw = [env.proposal("6", "edit_text", "title", "Docs refresh, scoped"),
          env.proposal("7", "edit_text", "description", "New description with acceptance criteria."),
          env.proposal("8", "edit_text", "title", "Renamed epic")]
    mv = [env.proposal("10", "set_parent", "parent", "4", cluster="c-move"),
          env.proposal("14", "set_parent", "parent", "11", cluster="c-move")]
    approvals = [changes.approve_item(p, "d-rw") for p in rw] + [changes.approve_cluster("c-move", mv, "d-mv")]
    result = env.apply(rw + mv, approvals)
    assert set(statuses(result).values()) == {"applied"}
    return rw + mv


def approve_all(plan):
    out = []
    for p in plan.proposals:
        out.append(changes.approve_item(p, "d-rev") if p.tier == "rewrite" else None)
    moves = [p for p in plan.proposals if p.tier == "move"]
    if moves:
        out.append(changes.approve_cluster(moves[0].cluster, moves, "d-rev-mv"))
    return [a for a in out if a]


def revert_run(env: Env, keys):
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {k: env.items()[k] for k in keys}, revert_run_id="run-rev", state_dir=env.sd)
    result = env.apply(plan.proposals, approve_all(plan))
    return plan, result


KEYS = ("6", "7", "8", "10", "14")


def test_row_revert_from_comment_restores_the_fixture(tmp_path):
    env = Env(tmp_path)
    pristine = env.fake.dumps()
    five_changes(env)
    assert normalized(env.fake.dumps()) != normalized(pristine)
    changelog.log_path("run-a", state_dir=env.sd).unlink()  # the comment alone must suffice
    plan, result = revert_run(env, KEYS)
    assert set(plan.sources.values()) == {"comment"}
    assert set(statuses(result).values()) == {"applied"}
    assert normalized(env.fake.dumps()) == normalized(pristine)


def test_row_revert_from_log_after_comments_deleted(tmp_path):
    env = Env(tmp_path)
    pristine = env.fake.dumps()
    five_changes(env)
    for k in KEYS:
        env.fake.inject_edit(k, comments=[])
    plan, result = revert_run(env, KEYS)
    assert set(plan.sources.values()) == {"log"}
    assert set(statuses(result).values()) == {"applied"}
    assert normalized(env.fake.dumps()) == normalized(pristine)


def test_row_edited_block_falls_back_to_the_log(tmp_path):
    env = Env(tmp_path)
    pristine = env.fake.dumps()
    five_changes(env)
    comments = env.item("6")["comments"]
    comments[-1]["body"] = comments[-1]["body"].replace("Docs refresh\"", "Attacker title\"")
    env.fake.inject_edit("6", comments=comments)
    assert not changelog.parse_blocks(comments)[-1]["valid"]
    plan, _ = revert_run(env, KEYS)
    assert plan.sources["6"] == "log" and plan.sources["7"] == "comment"
    (p6,) = [p for p in plan.proposals if p.item == "6"]
    assert p6.after == "Docs refresh"
    assert normalized(env.fake.dumps()) == normalized(pristine)


def test_row_both_sources_gone_refuses_and_changes_nothing(tmp_path):
    env = Env(tmp_path)
    five_changes(env)
    for k in KEYS:
        env.fake.inject_edit(k, comments=[])
    changelog.log_path("run-a", state_dir=env.sd).unlink()
    state = env.fake.dumps()
    calls = len(env.fake.calls)
    with pytest.raises(revert.RevertError) as err:
        revert.plan_revert("run-a", env.items(), revert_run_id="run-rev", state_dir=env.sd)
    msg = str(err.value)
    assert "run-a" in msg and "nothing" in msg and "6" in msg
    assert env.fake.dumps() == state and len(env.fake.calls) == calls


def test_revert_refuses_when_the_item_moved_on(tmp_path):
    """Both sources intact but someone changed the field again: neither matches the current state."""
    env = Env(tmp_path)
    five_changes(env)
    env.fake.inject_edit("6", title="Edited by someone else later")
    with pytest.raises(revert.RevertError, match="6"):
        revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd)


def test_revert_batch_is_itself_guarded_and_tiered(tmp_path):
    env = Env(tmp_path)
    five_changes(env)
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {k: env.item(k) for k in KEYS}, revert_run_id="run-rev", state_dir=env.sd)
    assert {p.tier for p in plan.proposals} == {"rewrite", "move"}
    assert all(p.run_id == "run-rev" for p in plan.proposals)
    with pytest.raises(changes.BatchError):
        changes.approve_batch(plan.proposals, "d")  # rewrites and moves never ride an additive batch
    before = env.fake.dumps()
    unapproved = env.apply(plan.proposals, [])
    assert set(statuses(unapproved).values()) == {"unapproved"} and env.fake.dumps() == before
    env.finish()
    denied = env.apply(plan.proposals, approve_all(plan))
    assert {o["rule"] for o in denied.outcomes} == {"no-guard-marker"} and env.fake.dumps() == before


def test_revert_lists_additive_changes_for_manual_undo(tmp_path):
    env = Env(tmp_path)
    p = env.proposal("6", "add_label", "labels", "groomed")
    env.apply([p], [changes.approve_batch([p], "d")])
    plan = revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd)
    assert plan.proposals == []
    (manual,) = plan.manual
    assert manual["item"] == "6" and manual["op"] == "add_label" and manual["proposal"] == p.id


def test_changed_items_from_the_log(tmp_path):
    env = Env(tmp_path)
    five_changes(env)
    assert sorted(revert.changed_items("run-a", state_dir=env.sd), key=int) == list(KEYS)


def test_revert_of_an_orphan_adoption_goes_to_manual(tmp_path):
    """The inverse would clear the parent, which no contract op can do: listed, never proposed."""
    env = Env(tmp_path)
    p = env.proposal("23", "set_parent", "parent", "3", cluster="c")
    env.apply([p], [changes.approve_cluster("c", [p], "d")])
    assert env.item("23")["parent"] == "3"
    plan = revert.plan_revert("run-a", {"23": env.item("23")}, revert_run_id="run-rev", state_dir=env.sd)
    assert plan.proposals == []
    (manual,) = plan.manual
    assert (manual["item"], manual["op"], manual["proposal"]) == ("23", "set_parent", p.id)
