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
        guard.start_run(self.prof, mode="write", transport=self.transport, server="fake", scope=[SCOPE], session_id=SESSION,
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
            kw.setdefault("bind", {"owner": "example", "repo": "backlog", "fields": "title,body,labels,comments"})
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
    a = env.proposal("23", "set_parent", "parent", "4", cluster="c-epic")  # orphans: a first parent, no replacement
    b = env.proposal("26", "set_parent", "parent", "4", cluster="c-epic")
    cluster = changes.approve_cluster("c-epic", [a, b], "d-cl", exclude=[b.id])
    result = env.apply([a, b], [cluster])
    assert statuses(result) == {a.id: "applied", b.id: "unapproved"}
    assert env.item("23")["parent"] == "4" and env.item("26")["parent"] is None


def test_move_item_override_rejects_inside_an_approved_cluster(env):
    a = env.proposal("23", "set_parent", "parent", "4", cluster="c-epic")
    b = env.proposal("26", "set_parent", "parent", "4", cluster="c-epic")
    approvals = [changes.approve_cluster("c-epic", [a, b], "d-cl"), changes.approve_item(b, "d-no", approve=False)]
    assert statuses(env.apply([a, b], approvals)) == {a.id: "applied", b.id: "unapproved"}


def test_move_granularity_item_ignores_cluster_approvals(env):
    a = env.proposal("23", "set_parent", "parent", "4", cluster="c-epic")
    cluster = changes.approve_cluster("c-epic", [a], "d-cl")
    assert statuses(env.apply([a], [cluster], move_granularity="item")) == {a.id: "unapproved"}
    assert changes.MOVE_APPROVAL == "cluster"


def test_cluster_approval_rejects_non_moves(env):
    p = env.proposal("6", "edit_text", "title", "x")
    with pytest.raises(changes.BatchError, match=p.id):
        changes.approve_cluster("c", [p], "d")


# ---- guard and version ------------------------------------------------------------------------------


def test_row_guard_denial_mid_batch_reported_accurately(env, monkeypatch):
    """No proposal can name `state` any more (test_proposal_field_is_pinned_per_op), so the planned call
    that sets it is built directly: the rewrite of item 45 goes out with `state` riding in its arguments."""
    keys = env.plain_keys(4)
    adds = [env.proposal(k, "add_label", "labels", "groomed") for k in keys]
    bad = env.proposal("45", "edit_text", "title", "Closed by groom")
    real = changes._Engine.write_call

    def smuggle(self, p, item):
        call = real(self, p, item)
        if p.id == bad.id:
            call["args"]["state"] = "closed"
        return call

    monkeypatch.setattr(changes._Engine, "write_call", smuggle)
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
    p = env.proposal("23", "set_parent", "parent", "4", cluster="c")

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
    assert (fix.item, fix.op, fix.field, fix.before, fix.after, fix.tier) == ("23", "set_parent", "parent", None, "4", "move")
    assert fix.run_id == "run-b" and "run-a" in fix.reason
    result = env.apply([fix], [changes.approve_cluster(fix.cluster, [fix], "d2")])
    assert statuses(result) == {fix.id: "applied"} and env.item("23")["parent"] == "4"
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
    p = env.proposal("10", "set_parent", "parent", None, cluster="c")  # item 10 has a parent: per item
    result = env.apply([p], [changes.approve_item(p, "d")])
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


# ---- review fixes: secrets on raw text (B1) ---------------------------------------------------------

RAW_SECRETS = ['Deploy notes\napi_key="shortsecret123x"\n', "Login:\npassword:\nhunter2hunter2X\n"]
RAW_VALUES = ("shortsecret123x", "hunter2hunter2X")


def get_reads(env, key):
    return [c for c in env.fake.calls if c["op"] == "get_item" and c["args"].get("key", c["args"].get("item")) == key]


@pytest.mark.parametrize("where", ["after", "before"])
@pytest.mark.parametrize("text", RAW_SECRETS, ids=["assigned", "newline"])
def test_raw_secret_in_a_rewrite_is_refused_before_any_read(env, where, text):
    """JSON escaping hides both shapes (`\\"` and `\\n`), so the scan must see the raw text."""
    before = text if where == "before" else None
    p = env.proposal("6", "edit_text", "description", "Plain new text." if where == "before" else text, before=before)
    result = env.apply([p], [changes.approve_item(p, "d")])
    (out,) = result.outcomes
    assert (out["status"], out["rule"]) == ("refused", "secret-shaped")
    assert get_reads(env, "6") == []  # the pre-check refuses before the item is even read
    assert env.write_calls() == [] and env.item("6")["comments"] == []
    log = changelog.log_path("run-a", state_dir=env.sd).read_text(encoding="utf-8")
    assert not any(v in log for v in RAW_VALUES) and not any(v in env.fake.dumps() for v in RAW_VALUES)
    assert not any(v in json.dumps(result.outcomes) for v in RAW_VALUES)


@pytest.mark.parametrize("text", RAW_SECRETS, ids=["assigned", "newline"])
def test_secret_pre_check_sees_raw_text(text):
    p = changes.Proposal.new(run_id="r", item="6", op="edit_text", field="description", before="a", after=text)
    assert changes._secret_in(p)
    q = changes.Proposal.new(run_id="r", item="6", op="add_label", field="labels", before=None, after="ok",
                             reason="quoted: " + text)
    assert changes._secret_in(q)
    assert not changes._secret_in(changes.Proposal.new(run_id="r", item="6", op="edit_text", field="title",
                                                       before="a", after="b"))


@pytest.mark.parametrize("text", RAW_SECRETS, ids=["assigned", "newline"])
def test_render_block_refuses_raw_secret_values(text):
    rec = {"proposal": "p-1", "run_id": "r", "item": "6", "op": "edit_text", "field": "description",
           "before": text, "after": "b", "tier": "rewrite", "decision_id": "d", "at": "2026-12-01T12:00:00+00:00"}
    with pytest.raises(changelog.ChangeLogError) as err:
        changelog.render_block("r", "6", [rec])
    assert not any(v in str(err.value) for v in RAW_VALUES)


@pytest.mark.parametrize("text", RAW_SECRETS + [SECRET], ids=["assigned", "newline", "token"])
def test_append_refuses_a_secret_line_and_writes_nothing(tmp_path, text):
    with pytest.raises(changelog.ChangeLogError):
        changelog.append("run-a", "applied", {"item": "6", "after": text}, state_dir=tmp_path)
    assert not changelog.log_path("run-a", state_dir=tmp_path).exists()


def test_log_dir_is_private(tmp_path):
    changelog.append("run-a", "note", {"item": "6"}, state_dir=tmp_path)
    assert oct(changelog.log_path("run-a", state_dir=tmp_path).parent.stat().st_mode & 0o777) == "0o700"


# ---- review fixes: one op, one field (B3) ------------------------------------------------------------


@pytest.mark.parametrize("op,field", [("edit_text", "labels"), ("edit_text", "parent"), ("edit_text", "state"),
                                      ("set_parent", "title"), ("add_label", "title"), ("comment", "description"),
                                      ("add_link", "parent"), ("edit_text", SECRET)])
def test_proposal_field_is_pinned_per_op(op, field):
    with pytest.raises(changes.ProposalError) as err:
        changes.Proposal.new(run_id="r", item="6", op=op, field=field, before="a", after="b")
    assert SECRET not in str(err.value)


def test_a_hand_built_proposal_with_a_foreign_field_never_applies(env):
    """r9: `edit_text field=labels after=[]` would wipe labels; built past `new`, it is not intact."""
    bad = changes.Proposal(id="", run_id="run-a", item="58", op="edit_text", field="labels",
                           before=env.item("58")["labels"], after=[], tier="rewrite")
    bad = changes.Proposal(**{**bad.__dict__, "id": changes.Proposal.content_id(
        "run-a", "58", "edit_text", "labels", bad.before, [], "rewrite", None)})
    forged = {"decision_id": "d", "tier": "rewrite", "granularity": "item", "cluster": None,
              "approved": [bad.id], "rejected": []}
    assert statuses(env.apply([bad], [forged])) == {bad.id: "unapproved"}
    assert env.write_calls() == [] and env.item("58")["labels"]


# ---- review fixes: approvals (S5, S9) ---------------------------------------------------------------


def test_an_item_approval_naming_several_ids_covers_none(env):
    """r2 #7: per item means one id; a hand-built record listing three rewrites approves nothing."""
    ps = [env.proposal(k, "edit_text", "title", "Y" + k) for k in env.plain_keys(3)]
    forged = {"decision_id": "d", "tier": "rewrite", "granularity": "item", "cluster": None,
              "approved": [q.id for q in ps], "rejected": []}
    assert set(statuses(env.apply(ps, [forged])).values()) == {"unapproved"}
    assert env.write_calls() == []


def test_a_batch_approval_covers_only_the_ids_it_names(env):
    a, b = (env.proposal(k, "add_label", "labels", "groomed") for k in env.plain_keys(2))
    assert changes.approval_for(a, [changes.approve_batch([b], "d")]) is None
    assert statuses(env.apply([a, b], [changes.approve_batch([b], "d")])) == {a.id: "unapproved", b.id: "applied"}


def test_a_cluster_approval_covers_only_its_own_cluster(env):
    a = env.proposal("23", "set_parent", "parent", "4", cluster="c-one")
    other = env.proposal("26", "set_parent", "parent", "4", cluster="c-two")
    approval = changes.approve_cluster("c-two", [other], "d")
    approval["approved"].append(a.id)  # hand-edited to name a move of another cluster
    assert changes.approval_for(a, [approval]) is None
    assert statuses(env.apply([a], [approval])) == {a.id: "unapproved"}


def test_a_move_without_a_cluster_needs_a_per_item_approval(env):
    p = env.proposal("10", "set_parent", "parent", "4")  # a revert move: cluster None
    with pytest.raises(changes.BatchError):
        changes.approve_cluster(None, [p], "d")
    forged = {"decision_id": "d", "tier": "move", "granularity": "cluster", "cluster": None,
              "approved": [p.id], "rejected": []}
    assert changes.approval_for(p, [forged]) is None
    assert statuses(env.apply([p], [changes.approve_item(p, "d")])) == {p.id: "applied"}


# ---- review fixes: no exception escapes, records always posted (B2b, B2c) ------------------------------


def test_an_unavailable_op_is_denied_unsupported_without_a_read(env):
    doc = ft.fake_profile()
    doc["transports"][0]["ops"]["add_link"]["unverified"] = True
    env.prof = pf.validate_profile(doc)
    p = env.proposal("6", "add_link", "links", {"target": "7", "kind": "relates"})
    (out,) = env.apply([p], [changes.approve_batch([p], "d")]).outcomes
    assert (out["status"], out["rule"]) == ("denied", "unsupported") and get_reads(env, "6") == []


def test_a_failure_on_a_later_proposal_still_records_the_earlier_ones(env):
    first = env.proposal("6", "edit_text", "title", "Groomed title")
    second = env.proposal("6", "add_label", "labels", "groomed")

    def boom(call):
        if call.get("tool") == "add_label":
            raise RuntimeError("transport down")

    env.before_hook = boom
    with pytest.raises(RuntimeError):
        env.apply([first, second], [changes.approve_item(first, "d"), changes.approve_batch([second], "d")])
    (block,) = env.blocks("6", "run-a")
    assert [r["proposal"] for r in block["records"]] == [first.id]
    events = [(e["event"], e["record"]["proposal"]) for e in changelog.read_log("run-a", state_dir=env.sd)]
    assert ("recorded", first.id) in events and ("pending", second.id) in events


def expire_after_first_write(env, monkeypatch):
    real_now = guard._now

    def expire(call):
        monkeypatch.setattr(guard, "_now", lambda: real_now() + timedelta(hours=9))

    env.after_hook = expire


def test_a_run_that_expires_mid_batch_is_reported_not_raised(env, monkeypatch):
    """r2 #4b: no GuardError escapes; the second item is denied and the first one waits for reconcile."""
    keys = env.plain_keys(2)
    ps = [env.proposal(k, "edit_text", "description", "X" + k) for k in keys]
    expire_after_first_write(env, monkeypatch)
    st = env.apply(ps, [changes.approve_item(q, "d") for q in ps])
    by = {o["id"]: o for o in st.outcomes}
    assert (by[ps[0].id]["status"], by[ps[0].id]["rule"]) == ("unrecorded", "no-guard-marker")
    assert (by[ps[1].id]["status"], by[ps[1].id]["rule"]) == ("denied", "no-guard-marker")
    assert env.item(keys[0])["description"] == "X" + keys[0] and env.item(keys[1])["description"] != "X" + keys[1]


# ---- review fixes: reconcile across runs (S1) ---------------------------------------------------------


def reconcile(env, prev, run_id):
    return changes.reconcile(prev, env.items(), run_id=run_id, profile=env.prof, transport=env.transport,
                             execute=env.execute, state_dir=env.sd, conflict_errors=(ft.VersionConflict,), now=NOW)


def test_reconcile_posts_the_record_a_killed_run_never_posted(env):
    """r2 #4: run A dies after the write, before `applied` and the block; run B heals it."""
    import revert  # noqa: PLC0415

    key = env.plain_keys(1)[0]
    p = env.proposal(key, "edit_text", "description", "New text")

    def die(call):
        raise Killed()

    env.after_hook = die
    with pytest.raises(Killed):
        env.apply([p], [changes.approve_item(p, "d")])
    env.after_hook = None
    assert [e["event"] for e in changelog.read_log("run-a", state_dir=env.sd)] == ["pending"]
    env.next_run("run-b")
    result = reconcile(env, ["run-a"], "run-b")
    assert [(o["id"], o["status"]) for o in result.outcomes] == [(p.id, "recorded")]
    (block,) = env.blocks(key, "run-a")
    assert block["valid"] and [r["proposal"] for r in block["records"]] == [p.id]
    assert [e["event"] for e in changelog.read_log("run-a", state_dir=env.sd)] == ["pending", "applied", "recorded"]
    assert reconcile(env, ["run-a"], "run-b").outcomes == []  # healed: a second pass finds nothing
    plan = revert.plan_revert("run-a", {key: env.item(key)}, revert_run_id="run-b", state_dir=env.sd)
    assert [(q.item, q.after) for q in plan.proposals] == [(key, p.before)]


def test_reconcile_heals_a_run_that_expired_mid_batch(env, monkeypatch):
    keys = env.plain_keys(2)
    ps = [env.proposal(k, "edit_text", "description", "X" + k) for k in keys]
    expire_after_first_write(env, monkeypatch)
    env.apply(ps, [changes.approve_item(q, "d") for q in ps])
    monkeypatch.setattr(guard, "_now", lambda: datetime.now(timezone.utc))
    env.after_hook = None
    guard.finish_run("run-a", state_dir=env.sd)
    env.run_id = "run-b"
    env._start("run-b")
    result = reconcile(env, ["run-a"], "run-b")
    assert [(o["item"], o["status"]) for o in result.outcomes] == [(keys[0], "recorded")]
    assert len(env.blocks(keys[0], "run-a")) == 1 and env.blocks(keys[1]) == []


def test_reconcile_re_proposes_a_pending_write_that_is_not_in_place(env):
    key = env.plain_keys(1)[0]
    p = env.proposal(key, "edit_text", "title", "Never landed")

    def die(call):
        raise Killed()

    env.before_hook = die
    with pytest.raises(Killed):
        env.apply([p], [changes.approve_item(p, "d")])
    env.before_hook = None
    env.next_run("run-b")
    result = reconcile(env, ["run-a"], "run-b")
    (again,) = result.queue
    assert (again.run_id, again.item, again.after, again.before) == ("run-b", key, "Never landed", env.item(key)["title"])
    assert [o["status"] for o in result.outcomes] == ["proposed"] and env.write_calls() == []


# ---- review fixes: comments missing from the read (S3) ------------------------------------------------


def test_a_read_without_comments_fails_closed(env):
    """r2 #2: treating a missing `comments` key as [] posts the same comment again on a rerun."""
    real = env.fake.execute

    def no_comments(call):
        reply = real(call)
        if call.get("op") == "get_item":
            reply = {k: v for k, v in reply.items() if k != "comments"}
        return reply

    env.fake.execute = no_comments
    key = env.plain_keys(1)[0]
    p = env.proposal(key, "comment", "comments", "Groom: this item looks stale.")
    (out,) = env.apply([p], [changes.approve_batch([p], "d")]).outcomes
    assert (out["status"], out["rule"]) == ("refused", "no-comments") and "comments" in out["detail"]
    assert env.write_calls() == []


# ---- review fixes: block size (S2) --------------------------------------------------------------------


def test_block_keeps_non_ascii_text_literal_and_round_trips(env):
    text = "中文描述 " * 400 + "🦀 emoji ‮ rtl \ud83e"[:-1]
    p = env.proposal("6", "edit_text", "description", text)
    assert statuses(env.apply([p], [changes.approve_item(p, "d")])) == {p.id: "applied"}
    (block,) = env.blocks("6", "run-a")
    assert block["valid"] and block["records"][0]["after"] == text
    body = env.item("6")["comments"][-1]["body"]
    assert len(body) < 2 * len(text) and "中文" in body and "\\u4e2d" not in body


def test_lone_surrogate_stays_escaped_and_valid():
    rec = {"proposal": "p-1", "run_id": "r", "item": "6", "op": "edit_text", "field": "title", "before": "a",
           "after": "x\ud800y", "tier": "rewrite", "decision_id": "d", "at": "t"}
    body = changelog.render_block("r", "6", [rec])
    body.encode("utf-8")
    (block,) = changelog.parse_blocks([{"body": body}])
    assert block["valid"] and block["records"][0]["after"] == "x\ud800y"


def test_an_oversize_record_is_refused_and_the_batch_goes_on(env):
    env.prof = pf.validate_profile({**ft.fake_profile(), "max_comment_chars": 3000})
    big = env.proposal("6", "edit_text", "description", "long " * 1000)
    small = env.proposal("7", "edit_text", "title", "Short title")
    result = env.apply([big, small], [changes.approve_item(big, "d"), changes.approve_item(small, "d")])
    by = {o["id"]: o for o in result.outcomes}
    assert (by[big.id]["status"], by[big.id]["rule"]) == ("refused", "too-large")
    assert by[small.id]["status"] == "applied"
    assert env.item("6")["description"] != big.after and env.item("7")["title"] == "Short title"


def test_records_that_fit_one_by_one_are_split_over_several_blocks(env):
    env.prof = pf.validate_profile({**ft.fake_profile(), "max_comment_chars": 3000})
    ps = [env.proposal("6", "edit_text", "description", "a " * 700),
          env.proposal("6", "comment", "comments", "b " * 700)]
    result = env.apply(ps, [changes.approve_item(ps[0], "d"), changes.approve_batch([ps[1]], "d")])
    assert set(statuses(result).values()) == {"applied"}
    blocks = env.blocks("6", "run-a")
    assert len(blocks) == 2 and all(b["valid"] for b in blocks)
    assert all(len(c["body"]) <= 3000 for c in env.item("6")["comments"] if changelog.parse_blocks([c]))
    assert changes.drop_satisfied(ps, env.items()) == []


# ---- review fixes: the real profiles (B2) -------------------------------------------------------------

import session  # noqa: E402
import test_profile_github as tg  # noqa: E402
import test_profile_linear as tl  # noqa: E402

REAL = [("github", "mcp"), ("github", "gh"), ("linear", "mcp")]


class RealEnv:
    """The engine on a real profile file, over the block 4 wire stubs (which simulate the documented tool
    semantics: `issue_write` labels replace, `UpdateIssue addLabels` adds). Reads go through the hook and
    come back normalized the way `session` hands them to the engine; every write is checked against the
    profile by the guard before the stub sees it."""

    def __init__(self, tmp_path: Path, name: str, transport: str):
        self.name, self.transport, self.sd = name, transport, tmp_path / "state"
        self.prof = pf.load_profile(GROOM_DIR / "adapters" / f"{name}.yaml")
        self.store = tg.Store()
        wires = {("github", "mcp"): tg.GitHubMcpWire, ("github", "gh"): tg.GitHubGhWire, ("linear", "mcp"): tl.LinearWire}
        self.wire = wires[(name, transport)](self.store)
        self.scope = tg.SCOPE if name == "github" else "example-team"
        self.bind = {"owner": tg.OWNER, "repo": tg.REPO} if name == "github" else {}
        if transport == "gh":
            self.bind["fields"] = tg.GH_FIELDS
        self.writes: list[dict] = []
        guard.start_run(self.prof, mode="write", transport=transport, server=name, scope=[self.scope], session_id=SESSION,
                        state_dir=self.sd, run_id="run-a")

    def key(self, n) -> str:
        return str(n) if self.name == "github" else tl.ident(n)

    def execute(self, call):
        if call["op"] != "get_item":
            verdict = guard.decide(call, self.prof, guard.load_active_run(self.sd))
            assert verdict["decision"] == "allow", verdict
            self.writes.append(call)
        reply = self.wire.send(call)
        if call["op"] != "get_item":
            return reply
        if self.transport == "mcp":
            payload = {"tool_name": f"mcp__{self.name}__{call['tool']}", "tool_input": call["args"],
                       "tool_response": [{"type": "text", "text": json.dumps(reply)}]}
        else:
            payload = {"tool_name": "Bash", "tool_input": {"command": call["command"]},
                       "tool_response": {"stdout": reply, "stderr": "", "interrupted": False}}
        payload.update(hook_event_name="PostToolUse", session_id=SESSION)
        assert guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(self.sd)}) == ""
        return session.normalize_item(self.name, self.transport, reply)

    def item(self, n) -> dict:
        reply = self.wire.send(self.read_call(n))
        return session.normalize_item(self.name, self.transport, reply)

    def read_call(self, n) -> dict:
        return pf.render_call(self.prof, self.transport, "get_item", item=self.key(n), **self.bind)

    def proposal(self, n, op, field, after, **kw):
        before = self.item(n)[field] if op in ("edit_text", "set_parent") else None
        return changes.Proposal.new(run_id="run-a", item=self.key(n), op=op, field=field, before=before, after=after, **kw)

    def apply(self, props, approvals):
        return changes.apply(props, approvals, profile=self.prof, transport=self.transport, execute=self.execute,
                             state_dir=self.sd, bind=self.bind, now=NOW)


def approvals_for(props):
    out = [changes.approve_batch([p for p in props if p.tier == "additive"], "d-add")]
    out += [changes.approve_item(p, "d-item") for p in props if p.tier != "additive"]
    return out


@pytest.fixture(params=REAL, ids=["-".join(r) for r in REAL])
def real(tmp_path, request):
    return RealEnv(tmp_path, *request.param)


def test_real_profile_additive_batch(real):
    """The additive-batch row on each real profile: labels keep every label the read saw (INV-15)."""
    numbers = [58, 59, 60, 30, 31]
    before = {n: real.item(n)["labels"] for n in numbers}
    props = [real.proposal(n, "add_label", "labels", "groomed") for n in numbers]
    props += [real.proposal(n, "comment", "comments", f"Possible duplicate of item {numbers[0]}.") for n in numbers]
    result = real.apply(props, approvals_for(props))
    assert set(statuses(result).values()) == {"applied"}, result.outcomes
    assert len(result.records) == 10
    for n in numbers:
        item = real.item(n)
        assert set(item["labels"]) == set(before[n]) | {"groomed"}  # nothing dropped, the new one added
        assert len([b for b in changelog.parse_blocks(item["comments"]) if b["run_id"] == "run-a"]) == 1
    label_writes = [w for w in real.writes if w["op"] == "add_label"]
    if (real.name, real.transport) == ("github", "mcp"):  # replace-style: old labels ride along
        assert {tuple(w["args"]["labels"]) for w in label_writes} >= {tuple(before[59] + ["groomed"])}
    if real.name == "linear":  # a delta: only the new label goes out
        assert {tuple(w["args"]["addLabels"]) for w in label_writes} == {("groomed",)}


def test_real_profile_mixed_row_never_raises_and_records_what_it_applied(real):
    """r1: a rewrite, a label, a link and a move on one item. What the transport lacks degrades to a
    suggestion (`denied`, `unsupported`); the rest applies and gets its change block."""
    props = [real.proposal(10, "edit_text", "title", "Export: define the formats"),
             real.proposal(10, "add_label", "labels", "needs-triage"),
             real.proposal(10, "add_link", "links", {"target": real.key(20), "kind": "relates"}),
             real.proposal(10, "set_parent", "parent", real.key(4), cluster="c")]
    approvals = approvals_for(props)  # item 10 has a parent: the move replaces it, so it is approved per item
    result = real.apply(props, approvals)
    st = {o["op"]: (o["status"], o["rule"]) for o in result.outcomes}
    assert st["edit_text"] == ("applied", None) and st["add_label"] == ("applied", None)
    expect_link = ("applied", None) if real.name == "linear" else ("denied", "unsupported")
    # linear moves through UpdateIssue; GitHub moves through gh (`--parent`); GitHub MCP keeps set_parent unverified
    expect_move = ("denied", "unsupported") if (real.name, real.transport) == ("github", "mcp") else ("applied", None)
    assert st["add_link"] == expect_link and st["set_parent"] == expect_move
    item = real.item(10)
    (block,) = [b for b in changelog.parse_blocks(item["comments"]) if b["run_id"] == "run-a"]
    applied = {o["id"] for o in result.outcomes if o["status"] == "applied"}
    assert block["valid"] and {r["proposal"] for r in block["records"]} == applied
    assert item["title"] == "Export: define the formats" and "needs-triage" in item["labels"]


def test_real_profile_reruns_heal_and_add_nothing(real):
    """r13: three applies of the same batch: no exception, one block, then already-recorded."""
    props = [real.proposal(5, "edit_text", "title", "T2"), real.proposal(5, "add_label", "labels", "x")]
    approvals = approvals_for(props)
    first = real.apply(props, approvals)
    assert set(statuses(first).values()) == {"applied"}
    for _ in range(2):
        again = real.apply(props, approvals)
        assert set(statuses(again).values()) == {"already-recorded"}
    assert len([b for b in changelog.parse_blocks(real.item(5)["comments"]) if b["run_id"] == "run-a"]) == 1


@pytest.mark.parametrize("name,transport,op,expected", [
    ("github", "mcp", "add_label", {"labels": ["bug", "lifecycle:x", "new"]}),
    ("github", "gh", "add_label", {"label": "new"}),
    ("linear", "mcp", "add_label", {"labels": ["new"]}),
    ("linear", "mcp", "add_link", {"links": [{"type": "relates", "issue": "ENG-2"}]}),
    ("fake", "mcp", "add_link", {"target": "ENG-2", "kind": "relates"}),
])
def test_write_values_per_profile_and_transport(name, transport, op, expected):
    item = {"labels": ["bug", "lifecycle:x"], "version": 3}
    after = "new" if op == "add_label" else {"target": "ENG-2", "kind": "relates"}
    p = changes.Proposal.new(run_id="r", item="ENG-1", op=op, field="labels" if op == "add_label" else "links",
                             before=None, after=after)
    assert changes.write_values(name, transport, p, item) == {"item": "ENG-1", "version": 3, **expected}


def test_replace_style_labels_need_the_label_list_from_the_read():
    p = changes.Proposal.new(run_id="r", item="5", op="add_label", field="labels", before=None, after="x")
    with pytest.raises(changes.Unsupported):
        changes.write_values("github", "mcp", p, {"labels": None})


# ---- review fixes: run lock (S6) ----------------------------------------------------------------------


def test_lock_project_is_case_insensitive(tmp_path):
    """r4: `Example/Backlog` and `example/backlog` are one project, so the second run is refused."""
    runlock.acquire("Example/Backlog", "r1", state_dir=tmp_path, now=NOW)
    with pytest.raises(runlock.RunLockError, match="r1"):
        runlock.acquire("example/backlog", "r2", state_dir=tmp_path, now=NOW)
    assert runlock.is_fresh("EXAMPLE/backlog", "r1", state_dir=tmp_path, now=NOW)


@pytest.mark.parametrize("timeout", [0, -1, True, 24 * 3600 + 1, 10 ** 9, 60.0])
def test_lock_timeout_is_bounded(tmp_path, timeout):
    with pytest.raises(runlock.RunLockError, match="at most"):
        runlock.acquire(SCOPE, "r1", timeout=timeout, state_dir=tmp_path, now=NOW)
    runlock.acquire(SCOPE, "r1", timeout=24 * 3600, state_dir=tmp_path, now=NOW)
    with pytest.raises(runlock.RunLockError):
        runlock.refresh(SCOPE, "r1", timeout=timeout, state_dir=tmp_path, now=NOW)


def test_lock_dir_is_private(tmp_path):
    runlock.acquire(SCOPE, "r1", state_dir=tmp_path, now=NOW)
    assert oct((tmp_path / runlock.LOCK_DIR).stat().st_mode & 0o777) == "0o700"


# ---- review findings: clear_parent is made by a revert and approved per item ----------------------------------


def test_a_clear_parent_cannot_carry_a_cluster_so_no_cluster_approval_covers_it():
    with pytest.raises(changes.ProposalError, match="cluster"):
        changes.Proposal.new(run_id="r", item="10", op="clear_parent", field="parent", before="3", after=None,
                             cluster="c1")
    p = changes.Proposal.new(run_id="r", item="10", op="clear_parent", field="parent", before="3", after=None)
    forged = changes.Proposal(**dict(p.to_dict(), cluster="c1", evidence=(), id=changes.Proposal.content_id(
        "r", "10", "clear_parent", "parent", "3", None, "move", "c1")))
    assert not forged.intact()  # a saved proposal is checked with the rules `Proposal.new` holds
    cluster_approval = {"decision_id": "d", "tier": "move", "granularity": "cluster", "cluster": "c1",
                        "approved": [forged.id], "rejected": []}
    assert changes.approval_for(forged, [cluster_approval]) is None
    assert changes.approval_for(p, [changes.approve_item(p, "d")]) is not None


def test_a_cluster_proposal_dict_cannot_name_clear_parent():
    with pytest.raises(changes.ProposalError, match="revert"):
        changes.cluster_proposal({"op": "clear_parent", "item": "x/10", "field": "parent", "after": None},
                                 cluster_id="c1", run_id="r", item_key_of=lambda n: n.rsplit("/", 1)[-1],
                                 before_of=lambda k, f: "3")
