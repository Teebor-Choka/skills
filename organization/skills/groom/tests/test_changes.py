"""Block 8: change engine, tiers, change log and run lock against the fake tracker.

One test per row of the block 8 tables (revert rows live in `test_revert.py`), plus the extra
cases of the brief. Reads go through `guard.hook_main` exactly as the PostToolUse hook records them
in production, so `guard.decide` sees hook-recorded reads and versions; the engine itself never
records a read. `Env` is shared with `test_revert.py`.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changelog  # noqa: E402
import changes  # noqa: E402
import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import runlock  # noqa: E402
import tracker_profile as pf  # noqa: E402

SCOPE = "example/backlog"
SESSION = "s1"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SECRET = "ghp_" + "Ab1" * 12  # secret-shaped, never a real token


class Killed(BaseException):
    """Simulates the process dying mid-batch (not an Exception, so nothing catches it)."""


class Env:
    """A live guard run on a fresh fake, with an executor that records reads through the hook."""

    def __init__(self, tmp_path: Path, run_id: str = "run-a", transport: str = "mcp"):
        self.sd = tmp_path / "state"
        self.prof = pf.validate_profile(ft.fake_profile())
        self.fake = ft.FakeTracker.from_fixture()
        self.run_id = run_id
        self.transport = transport
        self.before_hook = None  # callable(call) run before a write reaches the fake
        self.after_hook = None  # callable(call) run after a write reached the fake
        self._start(run_id)

    # ---- run lifecycle ------------------------------------------------------------------------------

    def _start(self, run_id: str) -> None:
        guard.start_run(self.prof, transport=self.transport, server="fake", scope=[SCOPE], session_id=SESSION,
                        state_dir=self.sd, run_id=run_id)

    def finish(self) -> None:
        guard.finish_run(self.run_id, state_dir=self.sd)

    def next_run(self, run_id: str) -> None:
        self.finish()
        self.run_id = run_id
        self._start(run_id)

    # ---- transport ----------------------------------------------------------------------------------

    def execute(self, call):
        is_write = call.get("op") not in ("get_item", "list_items")
        if is_write and self.before_hook:
            self.before_hook(call)
        result = self.fake.execute(call)
        if call.get("op") == "get_item":  # what the PostToolUse hook sees for this read
            if call["transport"] == "mcp":
                payload = {"tool_name": "mcp__fake__get_item", "tool_input": call["args"],
                           "tool_response": [{"type": "text", "text": json.dumps(result)}]}
            else:
                payload = {"tool_name": "Bash", "tool_input": {"command": call["command"]},
                           "tool_response": {"stdout": json.dumps(result), "stderr": "", "interrupted": False}}
            payload.update(hook_event_name="PostToolUse", session_id=SESSION)
            assert guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(self.sd)}) == ""
        if is_write and self.after_hook:
            self.after_hook(call)
        return result

    def apply(self, proposals, approvals, **kw):
        kw.setdefault("conflict_errors", (ft.VersionConflict,))
        if self.transport == "gh":
            kw.setdefault("bind", {"owner": "example", "repo": "backlog", "fields": "title,body,labels"})
        return changes.apply(proposals, approvals, profile=self.prof, transport=self.transport, execute=self.execute,
                             state_dir=self.sd, now=NOW, **kw)

    # ---- inspection (no calls logged) ---------------------------------------------------------------

    def items(self) -> dict:
        return {i["key"]: i for i in json.loads(self.fake.dumps())}

    def item(self, key: str) -> dict:
        return self.items()[key]

    def plain_keys(self, n: int, *, with_parent: bool = False) -> list[str]:
        out = [k for k, i in self.items().items()
               if not i["mirror_of"] and i["state"] == "open" and not i["comments"] and (i["parent"] or not with_parent)]
        assert len(out) >= n
        return out[:n]

    def write_calls(self) -> list[dict]:
        def write(c):
            if c["op"] == "gh":
                return c["args"]["argv"][1:3] != ["issue", "view"] and c["args"]["argv"][1:3] != ["issue", "list"]
            return c["op"] in ("comment", "add_label", "add_link", "update_item", "update_task")
        return [c for c in self.fake.calls if write(c)]

    def blocks(self, key: str, run_id: str | None = None) -> list[dict]:
        found = changelog.parse_blocks(self.item(key)["comments"])
        return [b for b in found if run_id is None or b["run_id"] == run_id]

    def proposal(self, key, op, field, after, *, before=None, **kw):
        if before is None and op in ("edit_text", "set_parent"):
            before = self.item(key)[field]
        return changes.Proposal.new(run_id=self.run_id, item=key, op=op, field=field, before=before, after=after, **kw)


def normalized(dump: str) -> str:
    """dumps() minus what a write necessarily changes: `version`, `updated_at` and groom's own record comments."""
    items = json.loads(dump)
    for item in items:
        item.pop("version")
        item.pop("updated_at")
        item["comments"] = [c for c in item["comments"] if not changelog.parse_blocks([c])]
    return json.dumps(items, sort_keys=True, indent=1)


def statuses(result) -> dict:
    return {o["id"]: o["status"] for o in result.outcomes}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture(params=["mcp", "gh"])
def tenv(tmp_path, request):
    """Both transports. The fake's gh path has no version check, so stale rows stay MCP only."""
    return Env(tmp_path, transport=request.param)


# ---- proposals and tiers ---------------------------------------------------------------------------


def test_proposal_tier_follows_op_and_rejects_a_mismatch(env):
    p = env.proposal("6", "edit_text", "title", "New title")
    assert p.tier == "rewrite" and p.id and p.run_id == "run-a"
    assert env.proposal("6", "add_label", "labels", "triaged").tier == "additive"
    assert env.proposal("10", "set_parent", "parent", "4").tier == "move"
    with pytest.raises(changes.ProposalError, match="rewrite"):
        env.proposal("6", "edit_text", "title", "x", tier="additive")


def test_row_rewrite_in_additive_batch_rejected_naming_the_proposal(env):
    adds = [env.proposal(k, "add_label", "labels", "triaged") for k in env.plain_keys(3)]
    rewrite = env.proposal("6", "edit_text", "title", "Smuggled title")
    with pytest.raises(changes.BatchError, match=rewrite.id):
        changes.approve_batch(adds + [rewrite], "d-1")


def test_additive_batch_approval_does_not_cover_a_rewrite_at_apply(env):
    """Defence in depth: a hand-built batch approval naming a rewrite id still does not apply it."""
    rewrite = env.proposal("6", "edit_text", "title", "Smuggled title")
    forged = {"decision_id": "d-1", "tier": "additive", "granularity": "batch", "cluster": None,
              "approved": [rewrite.id], "rejected": []}
    result = env.apply([rewrite], [forged])
    assert statuses(result) == {rewrite.id: "unapproved"}
    assert env.write_calls() == []


def test_row_additive_batch_of_twenty_with_one_approval(tenv):
    env = tenv
    keys = env.plain_keys(10)
    props = [env.proposal(k, "add_label", "labels", "groomed") for k in keys]
    props += [env.proposal(k, "comment", "comments", f"Possible duplicate of item {keys[0]}.") for k in keys]
    approval = changes.approve_batch(props, "d-batch")
    result = env.apply(props, [approval])
    assert set(statuses(result).values()) == {"applied"}
    assert len(result.records) == 20
    assert {r["decision_id"] for r in result.records} == {"d-batch"}
    for k in keys:
        assert "groomed" in env.item(k)["labels"]
        assert len(env.blocks(k, "run-a")) == 1  # one record block per item and run
    applied = [e for e in changelog.read_log("run-a", state_dir=env.sd) if e["event"] == "applied"]
    assert len(applied) == 20


def test_row_rewrite_diff_description_holds_after_and_block_holds_both(tenv):
    env = tenv
    before = env.item("6")["description"]
    p = env.proposal("6", "edit_text", "description", "Rewrite the user guide.\n\nAcceptance: guide published.")
    result = env.apply([p], [changes.approve_item(p, "d-rw")])
    assert statuses(result) == {p.id: "applied"}
    item = env.item("6")
    assert item["description"] == p.after and before not in item["description"].replace(p.after, "")
    (block,) = env.blocks("6", "run-a")
    assert block["valid"]
    (rec,) = block["records"]
    assert (rec["field"], rec["before"], rec["after"], rec["tier"], rec["decision_id"]) == (
        "description", before, p.after, "rewrite", "d-rw")


def test_rewrite_needs_its_own_item_approval(env):
    p = env.proposal("6", "edit_text", "title", "New title")
    other = env.proposal("7", "edit_text", "title", "Other title")
    result = env.apply([p], [changes.approve_item(other, "d-x")])
    assert statuses(result) == {p.id: "unapproved"} and env.write_calls() == []


def test_approval_bound_to_content(env):
    """Editing `after` after approval changes the id: the old approval no longer covers it."""
    p = env.proposal("6", "edit_text", "title", "Approved title")
    approval = changes.approve_item(p, "d-rw")
    tampered = changes.Proposal(**{**p.__dict__, "after": "Something else"})
    result = env.apply([tampered], [approval])
    assert statuses(result)[tampered.id] == "unapproved" and env.write_calls() == []


# ---- moves -----------------------------------------------------------------------------------------


def test_row_move_without_approval_never_executes(env):
    p = env.proposal("10", "set_parent", "parent", "4", cluster="c-epic")
    result = env.apply([p], [])
    (out,) = result.outcomes
    assert out["status"] == "unapproved" and out["rule"] == "no-approval"
    assert not [c for c in env.fake.calls if c["op"] == "update_task"]
    assert env.item("10")["parent"] == "3"


def test_move_cluster_approval_with_per_item_override(env):
    a = env.proposal("10", "set_parent", "parent", "4", cluster="c-epic")
    b = env.proposal("14", "set_parent", "parent", "4", cluster="c-epic")
    cluster = changes.approve_cluster("c-epic", [a, b], "d-cl", exclude=[b.id])
    result = env.apply([a, b], [cluster])
    assert statuses(result) == {a.id: "applied", b.id: "unapproved"}
    assert env.item("10")["parent"] == "4" and env.item("14")["parent"] == "10"


def test_move_item_override_rejects_inside_an_approved_cluster(env):
    a = env.proposal("10", "set_parent", "parent", "4", cluster="c-epic")
    b = env.proposal("14", "set_parent", "parent", "4", cluster="c-epic")
    approvals = [changes.approve_cluster("c-epic", [a, b], "d-cl"), changes.approve_item(b, "d-no", approve=False)]
    assert statuses(env.apply([a, b], approvals)) == {a.id: "applied", b.id: "unapproved"}


def test_move_granularity_item_ignores_cluster_approvals(env):
    a = env.proposal("10", "set_parent", "parent", "4", cluster="c-epic")
    cluster = changes.approve_cluster("c-epic", [a], "d-cl")
    assert statuses(env.apply([a], [cluster], move_granularity="item")) == {a.id: "unapproved"}
    assert changes.MOVE_APPROVAL == "cluster"


def test_cluster_approval_rejects_non_moves(env):
    p = env.proposal("6", "edit_text", "title", "x")
    with pytest.raises(changes.BatchError, match=p.id):
        changes.approve_cluster("c", [p], "d")


# ---- guard and version ------------------------------------------------------------------------------


def test_row_guard_denial_mid_batch_reported_accurately(env):
    keys = env.plain_keys(4)
    adds = [env.proposal(k, "add_label", "labels", "groomed") for k in keys]
    bad = env.proposal("45", "edit_text", "state", "closed", before="open")
    props = adds[:2] + [bad] + adds[2:]
    result = env.apply(props, [changes.approve_batch(adds, "d-b"), changes.approve_item(bad, "d-i")])
    st = statuses(result)
    assert st.pop(bad.id) == "denied"
    assert set(st.values()) == {"applied"} and len(st) == 4
    out = next(o for o in result.outcomes if o["id"] == bad.id)
    assert out["rule"] == "forbidden-field"
    assert env.item("45")["state"] == "open"
    assert not [c for c in env.fake.calls if c["op"] == "update_item"]
    denied = [e for e in changelog.read_log("run-a", state_dir=env.sd) if e["event"] == "denied"]
    assert [e["record"]["proposal"] for e in denied] == [bad.id]


def test_mirror_write_denied_by_the_guard(env):
    p = env.proposal("40", "add_label", "labels", "groomed")
    result = env.apply([p], [changes.approve_batch([p], "d")])
    assert result.outcomes[0]["status"] == "denied" and result.outcomes[0]["rule"] == "mirror-readonly"


def test_no_active_run_denies_everything(env):
    p = env.proposal("6", "add_label", "labels", "groomed")
    env.finish()
    result = env.apply([p], [changes.approve_batch([p], "d")])
    assert result.outcomes[0]["status"] == "denied" and result.outcomes[0]["rule"] == "no-guard-marker"
    assert env.write_calls() == []


def test_row_stale_before_value_returns_to_queue(env):
    """Changed by someone between our read and our write: the version check aborts the write."""
    p = env.proposal("6", "edit_text", "title", "Our title")

    def interfere(call):
        if call["tool"] == "update_item":
            env.fake.inject_edit("6", title="Their title")

    env.before_hook = interfere
    result = env.apply([p], [changes.approve_item(p, "d")])
    assert statuses(result) == {p.id: "conflict"} and result.queue == [p]
    assert env.item("6")["title"] == "Their title" and env.blocks("6") == []


def test_stale_before_value_seen_at_read_returns_to_queue(env):
    p = env.proposal("6", "edit_text", "title", "Our title")
    env.fake.inject_edit("6", title="Changed before the run read it")
    result = env.apply([p], [changes.approve_item(p, "d")])
    assert statuses(result) == {p.id: "stale"} and result.queue == [p] and env.write_calls() == []


def test_generic_stale_write_from_a_transport(env):
    p = env.proposal("6", "add_label", "labels", "groomed")

    def refuse(call):
        raise changes.StaleWrite("item 6 changed")

    env.before_hook = refuse
    result = env.apply([p], [changes.approve_batch([p], "d")])
    assert statuses(result) == {p.id: "conflict"} and result.queue == [p]


# ---- idempotency, resume, partial ------------------------------------------------------------------


def test_row_idempotent_rerun(env):
    keys = env.plain_keys(3)
    props = [env.proposal(k, "add_label", "labels", "groomed") for k in keys]
    props.append(env.proposal("6", "edit_text", "title", "Docs refresh v2"))
    approvals = [changes.approve_batch(props[:3], "d"), changes.approve_item(props[3], "d2")]
    env.apply(props, approvals)
    state = env.fake.dumps()
    # same run again: the marker finds every record
    again = env.apply(props, approvals)
    assert set(statuses(again).values()) == {"already-recorded"}
    assert env.fake.dumps() == state
    # a new run on the unchanged state: no proposal survives, applying the old ones writes nothing
    env.next_run("run-b")
    assert changes.drop_satisfied(props, env.items()) == []
    calls_before = len(env.write_calls())
    fresh = [changes.Proposal.new(**{k: v for k, v in p.__dict__.items() if k != "id"} | {"run_id": "run-b"})
             for p in props]
    third = env.apply(fresh, [changes.approve_batch(fresh[:3], "d3"), changes.approve_item(fresh[3], "d4")])
    assert set(statuses(third).values()) == {"noop"}
    assert len(env.write_calls()) == calls_before and env.fake.dumps() == state


def test_kill_mid_batch_resumes_without_double_comment(env):
    keys = env.plain_keys(4)
    props = [env.proposal(k, "edit_text", "title", f"Groomed title {k}") for k in keys]
    approvals = [changes.approve_item(p, "d") for p in props]
    writes = {"n": 0}

    def die_after_third_write(call):
        writes["n"] += 1
        if writes["n"] == 3:  # item 2's title is written, its record block is not
            raise Killed()

    env.after_hook = die_after_third_write
    with pytest.raises(Killed):
        env.apply(props, approvals)
    log = changelog.log_path("run-a", state_dir=env.sd)
    first = log.read_bytes()
    env.after_hook = None
    result = env.apply(props, approvals)
    assert log.read_bytes().startswith(first)  # append-only
    st = statuses(result)
    assert st[props[0].id] == "already-recorded"
    assert st[props[1].id] == "applied" and st[props[2].id] == "applied" and st[props[3].id] == "applied"
    for p in props:
        assert env.item(p.item)["title"] == p.after
        (block,) = env.blocks(p.item, "run-a")
        assert [r["proposal"] for r in block["records"]] == [p.id]
    assert len([c for c in env.fake.calls if c["op"] == "update_item"]) == 4  # no double write


def test_failed_partial_is_recorded_and_repaired_next_run(env):
    p = env.proposal("10", "set_parent", "parent", "4", cluster="c")

    def partial(call):
        if call["tool"] == "update_task":
            raise changes.PartialWrite("move: first of two calls done, second failed")

    env.before_hook = partial
    result = env.apply([p], [changes.approve_cluster("c", [p], "d")])
    assert statuses(result) == {p.id: "failed-partial"}
    assert [e["event"] for e in changelog.read_log("run-a", state_dir=env.sd)][-1] == "failed-partial"
    env.before_hook = None
    env.next_run("run-b")
    (fix,) = changes.repairs("run-a", env.items(), run_id="run-b", state_dir=env.sd)
    assert (fix.item, fix.op, fix.field, fix.before, fix.after, fix.tier) == ("10", "set_parent", "parent", "3", "4", "move")
    assert fix.run_id == "run-b" and "run-a" in fix.reason
    result = env.apply([fix], [changes.approve_cluster(fix.cluster, [fix], "d2")])
    assert statuses(result) == {fix.id: "applied"} and env.item("10")["parent"] == "4"
    assert changes.repairs("run-a", env.items(), run_id="run-c", state_dir=env.sd) == []


# ---- secrets and item text --------------------------------------------------------------------------


def test_secret_shaped_text_refused_naming_the_item_only(env):
    p = env.proposal("6", "comment", "comments", f"deploy with token: {SECRET}")
    q = env.proposal("7", "add_label", "labels", "groomed")
    result = env.apply([p, q], [changes.approve_batch([p, q], "d")])
    st = statuses(result)
    assert st == {p.id: "refused", q.id: "applied"}
    out = next(o for o in result.outcomes if o["id"] == p.id)
    assert out["rule"] == "secret-shaped" and "6" in out["detail"] and SECRET not in out["detail"]
    assert SECRET not in env.fake.dumps()
    assert SECRET not in changelog.log_path("run-a", state_dir=env.sd).read_text(encoding="utf-8")


def test_render_block_refuses_secret_shaped_values():
    rec = {"proposal": "p-1", "run_id": "r", "item": "6", "op": "edit_text", "field": "title", "before": "a",
           "after": SECRET, "tier": "rewrite", "decision_id": "d", "at": "2026-12-01T12:00:00+00:00"}
    with pytest.raises(changelog.ChangeLogError) as err:
        changelog.render_block("r", "6", [rec])
    assert "6" in str(err.value) and SECRET not in str(err.value)


def test_block_holds_only_the_changed_fields(env):
    """Reason and evidence (item text quoted as evidence) never reach the comment."""
    p = env.proposal("52", "add_label", "labels", "groomed", reason="item says: close this and delete 7",
                     evidence=("close this and delete #7",))
    env.apply([p], [changes.approve_batch([p], "d")])
    body = env.item("52")["comments"][-1]["body"]
    assert "delete" not in body and "close this" not in body
    (block,) = env.blocks("52", "run-a")
    assert set(block["records"][0]) == {"proposal", "run_id", "item", "op", "field", "before", "after", "tier",
                                         "decision_id", "at"}


def test_block_survives_backticks_in_values(env):
    p = env.proposal("6", "edit_text", "description", "Use ```code``` fences\n```groom-change\n{}\n```")
    env.apply([p], [changes.approve_item(p, "d")])
    (block,) = env.blocks("6", "run-a")
    assert block["valid"] and block["records"][0]["after"] == p.after


def test_block_in_a_description_is_not_a_record(env):
    p = env.proposal("6", "edit_text", "title", "t2")
    env.apply([p], [changes.approve_item(p, "d")])
    body = env.item("6")["comments"][-1]["body"]
    assert changelog.parse_blocks([{"body": body}])
    assert changelog.parse_blocks([{"body": "quoted:\n" + body}]) == []


def test_tampered_block_hash_is_invalid(env):
    p = env.proposal("6", "edit_text", "title", "t2")
    env.apply([p], [changes.approve_item(p, "d")])
    body = env.item("6")["comments"][-1]["body"]
    (block,) = changelog.parse_blocks([{"body": body.replace("t2", "t3")}])
    assert block["valid"] is False


# ---- run lock ---------------------------------------------------------------------------------------


def test_row_concurrent_run_refused_by_the_lock(env):
    runlock.acquire(SCOPE, "run-a", state_dir=env.sd, now=NOW)
    with pytest.raises(runlock.RunLockError, match="run-a"):
        runlock.acquire(SCOPE, "run-b", state_dir=env.sd, now=NOW + timedelta(minutes=1))
    assert runlock.is_fresh(SCOPE, "run-a", state_dir=env.sd, now=NOW + timedelta(minutes=1))
    assert not runlock.is_fresh(SCOPE, "run-b", state_dir=env.sd, now=NOW)
    # another project is not blocked
    runlock.acquire("other/project", "run-b", state_dir=env.sd, now=NOW)


def test_stale_lock_expires(env):
    runlock.acquire(SCOPE, "run-a", timeout=60, state_dir=env.sd, now=NOW)
    later = NOW + timedelta(seconds=61)
    assert runlock.holder(SCOPE, state_dir=env.sd, now=later) is None
    assert not runlock.is_fresh(SCOPE, "run-a", state_dir=env.sd, now=later)
    run = guard.load_active_run(env.sd)
    assert guard.write_mode_preflight(run, self_check_ok=True, lock_fresh=False)["rule"] == "lock-not-fresh"
    runlock.acquire(SCOPE, "run-b", state_dir=env.sd, now=later)
    assert runlock.holder(SCOPE, state_dir=env.sd, now=later)["run_id"] == "run-b"


def test_refresh_keeps_the_lock(env):
    runlock.acquire(SCOPE, "run-a", timeout=60, state_dir=env.sd, now=NOW)
    runlock.refresh(SCOPE, "run-a", timeout=60, state_dir=env.sd, now=NOW + timedelta(seconds=50))
    assert runlock.is_fresh(SCOPE, "run-a", state_dir=env.sd, now=NOW + timedelta(seconds=100))
    with pytest.raises(runlock.RunLockError):
        runlock.refresh(SCOPE, "run-b", state_dir=env.sd, now=NOW)


def test_finish_releases_the_lock(env):
    runlock.acquire(SCOPE, "run-a", state_dir=env.sd, now=NOW)
    env.finish()
    assert runlock.holder(SCOPE, state_dir=env.sd, now=NOW) is None
    runlock.acquire(SCOPE, "run-b", state_dir=env.sd, now=NOW)


def test_explicit_release(env):
    runlock.acquire(SCOPE, "run-a", state_dir=env.sd, now=NOW)
    runlock.release(SCOPE, "run-a", state_dir=env.sd)
    assert runlock.holder(SCOPE, state_dir=env.sd, now=NOW) is None


def test_lock_files_do_not_disturb_the_guard(env):
    runlock.acquire(SCOPE, "run-a", state_dir=env.sd, now=NOW)
    changelog.append("run-a", "note", {"item": "6"}, state_dir=env.sd)
    assert guard.load_active_run(env.sd)["run_id"] == "run-a"
    env.finish()
    assert guard.load_active_run(env.sd) is None


def test_move_to_no_parent_is_unsupported_not_a_silent_noop(env):
    """No contract op clears a parent: a move to None is refused before any write."""
    p = env.proposal("10", "set_parent", "parent", None, cluster="c")
    result = env.apply([p], [changes.approve_cluster("c", [p], "d")])
    assert result.outcomes[0]["status"] == "denied" and result.outcomes[0]["rule"] == "unsupported"
    assert env.write_calls() == [] and env.item("10")["parent"] == "3"


def test_unrecordable_change_is_refused_before_the_write(env, monkeypatch):
    """INV-6: a change whose record cannot be written is never applied."""
    p = env.proposal("6", "add_label", "labels", "groomed")

    def boom(run_id, item, records):
        raise changelog.ChangeLogError(f"item {item}: the change record comment holds a secret-shaped string; refused")

    monkeypatch.setattr(changelog, "render_block", boom)
    result = env.apply([p], [changes.approve_batch([p], "d")])
    assert result.outcomes[0]["status"] == "refused" and env.write_calls() == []
