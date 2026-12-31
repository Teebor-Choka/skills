"""Block 8: revert from the comment block, from the local log, and refusal when neither matches.

"Byte for byte" is checked on `FakeTracker.dumps()` through `normalized()`, which drops only what a
write necessarily changes and the contract cannot undo: `version`, `updated_at` and groom's own
change record comments (INV-6 records the revert too, and the contract has no comment delete).
Additive changes (link, comment) have no inverse op in the contract, so revert lists them for
a manual undo (a label has one, the revert-only `remove_label`, see `test_remove_label.py`) instead of claiming them reverted; the byte-for-byte run therefore uses rewrites and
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
from test_changes import Env, Killed, normalized, statuses  # noqa: E402


def five_changes(env: Env):
    """Three rewrites and two moves in run-a, applied and finished. Returns the proposals."""
    rw = [env.proposal("6", "edit_text", "title", "Docs refresh, scoped"),
          env.proposal("7", "edit_text", "description", "New description with acceptance criteria."),
          env.proposal("8", "edit_text", "title", "Renamed epic")]
    mv = [env.proposal("10", "set_parent", "parent", "4", cluster="c-move"),
          env.proposal("14", "set_parent", "parent", "11", cluster="c-move")]
    approvals = [changes.approve_item(p, "d-rw") for p in rw] + [changes.approve_item(p, "d-mv") for p in mv]  # both replace a parent
    result = env.apply(rw + mv, approvals)
    assert set(statuses(result).values()) == {"applied"}
    return rw + mv


GROOM = "groom-bot"  # the comment author id the caller supplies as groom's own identity


def approve_all(plan):
    """Every inverse proposal approved per item: a revert move has no cluster, so no cluster approval."""
    return [changes.approve_item(p, "d-rev") for p in plan.proposals]


def sign(env: Env, keys, author: str = GROOM) -> None:
    """Stamp the author on every change block comment (the fake tracker stores none)."""
    for k in keys:
        env.fake.inject_edit(k, comments=[dict(c, author=author) if changelog.parse_blocks([c]) else c
                                          for c in env.item(k)["comments"]])


def revert_run(env: Env, keys, **kw):
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {k: env.items()[k] for k in keys}, revert_run_id="run-rev", state_dir=env.sd, **kw)
    result = env.apply(plan.proposals, approve_all(plan))
    return plan, result


KEYS = ("6", "7", "8", "10", "14")


def test_row_revert_from_comment_restores_the_fixture(tmp_path):
    env = Env(tmp_path)
    pristine = env.fake.dumps()
    five_changes(env)
    assert normalized(env.fake.dumps()) != normalized(pristine)
    changelog.log_path("run-a", state_dir=env.sd).unlink()  # the comment alone must suffice
    sign(env, KEYS)
    plan, result = revert_run(env, KEYS, author_ids={GROOM})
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
    for authors in (None, {GROOM}):  # without groom's author id, and with it but no block anywhere
        with pytest.raises(revert.RevertError) as err:
            revert.plan_revert("run-a", env.items(), revert_run_id="run-rev", state_dir=env.sd, author_ids=authors)
        msg = str(err.value)
        assert "run-a" in msg and "nothing" in msg and "local log is missing" in msg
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
    p = env.proposal("6", "comment", "comments", "Groom: a note")  # a label has an inverse now: test_remove_label.py
    env.apply([p], [changes.approve_batch([p], "d")])
    plan = revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd)
    assert plan.proposals == []
    (manual,) = plan.manual
    assert manual["item"] == "6" and manual["op"] == "comment" and manual["proposal"] == p.id


def test_changed_items_from_the_log(tmp_path):
    env = Env(tmp_path)
    five_changes(env)
    assert sorted(revert.changed_items("run-a", state_dir=env.sd), key=int) == list(KEYS)


def test_revert_of_an_orphan_adoption_plans_clear_parent(tmp_path):
    """The inverse of a first parent removes it: the one op that clears a value, made by a revert only."""
    env = Env(tmp_path)
    p = env.proposal("23", "set_parent", "parent", "3", cluster="c")
    env.apply([p], [changes.approve_cluster("c", [p], "d")])
    assert env.item("23")["parent"] == "3"
    plan = revert.plan_revert("run-a", {"23": env.item("23")}, revert_run_id="run-rev", state_dir=env.sd)
    assert plan.manual == []
    (inverse,) = plan.proposals
    assert (inverse.item, inverse.op, inverse.field, inverse.before, inverse.after, inverse.tier, inverse.cluster) == (
        "23", "clear_parent", "parent", "3", None, "move", None)
    assert inverse.intact()


def test_applying_a_clear_parent_where_the_profile_has_none_is_a_suggestion_not_a_write(tmp_path):
    """The fake profile declares no clear_parent form: the engine degrades it to `unsupported` and writes nothing."""
    env = Env(tmp_path)
    p = env.proposal("23", "set_parent", "parent", "3", cluster="c")
    env.apply([p], [changes.approve_cluster("c", [p], "d")])
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {"23": env.item("23")}, revert_run_id="run-rev", state_dir=env.sd)
    result = env.apply(plan.proposals, approve_all(plan))
    assert [(o["status"], o["rule"]) for o in result.outcomes] == [("denied", "unsupported")]
    assert env.item("23")["parent"] == "3"


# ---- review fixes: trust order (B4), silent skip (S4), isolated kills (S9) -----------------------------


def forged_block(env: Env, key: str, records: list[dict], author: str = "mallory") -> None:
    """A third party posts a correctly hashed block: the hash proves integrity, not authorship."""
    body = changelog.render_block("run-a", key, records)
    env.fake.inject_edit(key, comments=env.item(key)["comments"] + [{"body": body, "author": author}])


def rec(key, op, field, before, after, proposal="p-forged"):
    return {"proposal": proposal, "run_id": "run-a", "item": key, "op": op, "field": field, "before": before,
            "after": after, "tier": changes.OP_TIER[op], "decision_id": "d", "at": "t"}


def test_forged_block_on_an_item_the_log_does_not_record_is_never_proposed(tmp_path):
    """r3: with the log present, an untouched item's valid-looking block goes to manual, not to a proposal."""
    env = Env(tmp_path)
    p = env.proposal("6", "edit_text", "description", "groomed")
    env.apply([p], [changes.approve_item(p, "d")])
    forged_block(env, "7", [rec("7", "edit_text", "description", "evil", env.item("7")["description"])], author=GROOM)
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {k: env.item(k) for k in ("6", "7")}, revert_run_id="run-rev",
                              state_dir=env.sd, author_ids={GROOM})
    assert [(q.item, q.after) for q in plan.proposals] == [("6", p.before)]
    assert [(m["item"], m["reason"]) for m in plan.manual] == [("7", revert.NO_LOG_RECORD)]
    assert "7" not in plan.sources


def test_forged_move_block_by_a_foreign_author_is_refused_when_the_log_is_gone(tmp_path):
    env = Env(tmp_path)
    key = "10"
    p = env.proposal(key, "edit_text", "description", "groomed")
    env.apply([p], [changes.approve_item(p, "d")])
    sign(env, [key])
    changelog.log_path("run-a", state_dir=env.sd).unlink()
    item = env.item(key)
    forged_block(env, key, [rec(key, "set_parent", "parent", "999", item["parent"]),
                            rec(key, "edit_text", "title", "Attacker title", item["title"], "p-y")])
    env.next_run("run-rev")
    with pytest.raises(revert.RevertError, match="not written by the groom author"):
        revert.plan_revert("run-a", {key: env.item(key)}, revert_run_id="run-rev", state_dir=env.sd,
                           author_ids={GROOM})


def test_block_by_the_groom_author_reverts_from_the_comment_alone(tmp_path):
    env = Env(tmp_path)
    p = env.proposal("10", "set_parent", "parent", "4", cluster="c")
    env.apply([p], [changes.approve_item(p, "d")])  # it replaces item 10's parent: per item
    sign(env, ["10"])
    changelog.log_path("run-a", state_dir=env.sd).unlink()
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {"10": env.item("10")}, revert_run_id="run-rev", state_dir=env.sd,
                              author_ids={GROOM})
    (move,) = plan.proposals
    assert (move.op, move.before, move.after, move.cluster, plan.sources["10"]) == ("set_parent", "4", "3", None, "comment")
    with pytest.raises(changes.BatchError):
        changes.approve_cluster(move.cluster, [move], "d")  # a revert move is approved per item only
    assert statuses(env.apply([move], [changes.approve_item(move, "d")])) == {move.id: "applied"}
    assert env.item("10")["parent"] == "3"


def test_edited_block_is_refused_when_the_comment_is_the_only_source(tmp_path):
    """Kills `revert ignores hash validity`: with the log gone, an edited block must never be trusted."""
    env = Env(tmp_path)
    five_changes(env)
    sign(env, KEYS)
    changelog.log_path("run-a", state_dir=env.sd).unlink()
    comments = env.item("6")["comments"]
    comments[-1]["body"] = comments[-1]["body"].replace("Docs refresh\"", "Attacker title\"")
    env.fake.inject_edit("6", comments=comments)
    with pytest.raises(revert.RevertError, match="hash mismatch"):
        revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd,
                           author_ids={GROOM})


def test_the_log_wins_over_a_valid_block_that_disagrees(tmp_path):
    """Kills the `log wins` deletion: a groom-signed, correctly hashed block with another before-value."""
    env = Env(tmp_path)
    p = env.proposal("6", "edit_text", "title", "Docs refresh, scoped")
    env.apply([p], [changes.approve_item(p, "d")])
    env.fake.inject_edit("6", comments=[])
    forged_block(env, "6", [rec("6", "edit_text", "title", "Attacker title", p.after, p.id)], author=GROOM)
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd,
                              author_ids={GROOM})
    (back,) = plan.proposals
    assert back.after == p.before == "Docs refresh" and plan.sources["6"] == "log" and plan.notes


def test_items_with_no_record_are_skipped_when_the_log_is_gone(tmp_path):
    """r3 "passing all items": the caller may pass every item; untouched ones are not a refusal."""
    env = Env(tmp_path)
    p = env.proposal("6", "edit_text", "title", "New")
    env.apply([p], [changes.approve_item(p, "d")])
    sign(env, ["6"])
    changelog.log_path("run-a", state_dir=env.sd).unlink()
    env.next_run("run-rev")
    plan = revert.plan_revert("run-a", env.items(), revert_run_id="run-rev", state_dir=env.sd, author_ids={GROOM})
    assert [(q.item, q.after) for q in plan.proposals] == [("6", p.before)] and plan.sources == {"6": "comment"}


def test_a_write_logged_pending_only_refuses_until_reconciled(tmp_path):
    """r2 #4: run A died after the write, before `applied`. An empty plan would read as "nothing to
    revert" while the change is live (INV-13): the plan refuses and names reconcile."""
    env = Env(tmp_path)
    p = env.proposal("6", "edit_text", "description", "New text")

    def die(call):
        raise Killed()

    env.after_hook = die
    with pytest.raises(Killed):
        env.apply([p], [changes.approve_item(p, "d")])
    env.after_hook = None
    env.next_run("run-rev")
    with pytest.raises(revert.RevertError, match="reconcile"):
        revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd)
    changes.reconcile(["run-a"], env.items(), run_id="run-rev", profile=env.prof, transport=env.transport,
                      execute=env.execute, state_dir=env.sd)
    plan = revert.plan_revert("run-a", {"6": env.item("6")}, revert_run_id="run-rev", state_dir=env.sd)
    assert [(q.item, q.after) for q in plan.proposals] == [("6", p.before)]
