"""Unit F: the scoped `delete_task_relation` exception.

A Kaneo move deletes each existing parent relation, then creates the new one. `delete_task_relation` has a
destructive name, so the profile never allows it; the guard lets ONE shape through: a non-final `sequence` step
that declares `scoped_delete`, whose id a `get_task_relations` reply of THIS run named as a `subtask` relation
with the child as its target, for a child the agent read in this run, in a write run, with the read still fresh
and not invalidated by a relation write since. Everything else stays denied (`unlisted-tool` or `scoped-delete`).

The hook records the relation reads (PostToolUse); the tests feed it the way the live server replies.
"""

from __future__ import annotations

import copy
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402
import tracker_profile as pf  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402

CHILD, OTHER, PARENT = tk.tid(1), tk.tid(2), tk.tid(3)
REL = "rel0000000000000000000001"


def rel(rid, source, target, kind="subtask"):
    return {"id": rid, "sourceTaskId": source, "targetTaskId": target, "relationType": kind, "createdAt": "2026-11-01T10:00:00.000Z"}


class Rig:
    def __init__(self, tmp_path, mode="write"):
        self.prof = pf.load_profile(tk.PROFILE_PATH)
        self.sd = tmp_path
        self.run = guard.start_run(self.prof, transport="mcp", server="kaneo", scope=[tk.SCOPE], state_dir=tmp_path, mode=mode)
        self.env = {"GROOM_STATE_DIR": str(tmp_path)}

    def post(self, tool, args, reply):
        payload = {"hook_event_name": "PostToolUse", "tool_name": f"mcp__kaneo__{tool}", "tool_input": args,
                   "tool_response": [{"type": "text", "text": json.dumps(reply)}]}
        assert guard.hook_main(json.dumps(payload), self.env) == ""

    def pre(self, tool, args):
        payload = {"hook_event_name": "PreToolUse", "tool_name": f"mcp__kaneo__{tool}", "tool_input": args}
        out = guard.hook_main(json.dumps(payload), self.env)
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""

    def read(self, task, relations=None):
        """The agent reads the task, and (when `relations` is given) its relations, through the hook."""
        self.post("get_task", {"taskId": task}, {"id": task, "title": "T", "description": "D"})
        if relations is not None:
            self.post("get_task_relations", {"taskId": task}, relations)

    def decide(self, args, *, now=None, tool="delete_task_relation"):
        live = guard.load_active_run(self.sd)
        return guard.decide({"transport": "mcp", "tool": tool, "args": args}, self.prof, live,
                            trusted_sources=(guard.HOOK_SOURCE,), now=now)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_relation_read_for_the_child_unlocks_the_delete_of_that_relation(rig):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    verdict = rig.decide({"id": REL})
    assert (verdict["decision"], verdict["rule"]) == ("allow", None), verdict
    assert rig.pre("delete_task_relation", {"id": REL}) == ""


def test_the_delete_is_denied_when_the_id_was_never_read(rig):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    assert rig.decide({"id": "rel-never-read"})["rule"] == "scoped-delete"
    assert "scoped-delete" in rig.pre("delete_task_relation", {"id": "rel-never-read"})


def test_the_delete_is_denied_without_any_relation_read(rig):
    rig.read(CHILD)
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"


def test_a_relation_id_read_for_another_task_does_not_unlock_the_child(rig):
    """The id sits in the read of the PARENT (it is the source there): not a parent relation of that task."""
    rig.read(CHILD)
    rig.read(PARENT, [rel(REL, PARENT, CHILD)])
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"


def test_the_child_itself_must_have_been_read_by_the_agent(rig):
    rig.post("get_task_relations", {"taskId": CHILD}, [rel(REL, PARENT, CHILD)])  # relations read, the task never
    assert rig.decide({"id": REL})["rule"] == "read-before-write"


@pytest.mark.parametrize("kind", ["related", "blocks", "duplicate", ""])
def test_only_a_subtask_relation_can_be_deleted(rig, kind):
    rig.read(CHILD, [rel(REL, PARENT, CHILD, kind)])
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"


def test_a_relation_the_child_is_the_source_of_is_not_its_parent_relation(rig):
    rig.read(CHILD, [rel(REL, CHILD, PARENT)])  # CHILD is the parent here
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"


def test_a_relation_write_since_the_read_requires_a_re_read(rig):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    rig.post("create_task_relation", {"sourceTaskId": OTHER, "targetTaskId": CHILD, "relationType": "subtask"}, rel("rel2", OTHER, CHILD))
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"
    rig.post("get_task_relations", {"taskId": CHILD}, [rel(REL, PARENT, CHILD), rel("rel2", OTHER, CHILD)])
    assert rig.decide({"id": REL})["decision"] == "allow"  # read again: unlocked again


def test_a_delete_is_spent_once(rig):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    assert rig.decide({"id": REL})["decision"] == "allow"
    rig.post("delete_task_relation", {"id": REL}, {})
    assert rig.decide({"id": REL})["rule"] == "scoped-delete"


def test_a_stale_read_is_denied(rig):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    later = guard._now() + timedelta(seconds=guard.DEFAULT_READ_TTL + 5)
    assert rig.decide({"id": REL}, now=later)["rule"] == "stale-version"


@pytest.mark.parametrize("args", [
    {"relationId": REL}, {"id": REL, "extra": "x"}, {"id": {"a": REL}}, {"id": True}, {}, {"id": REL, "status": "done"},
], ids=["old-name", "extra-param", "object", "bool", "missing", "forbidden"])
def test_the_delete_args_are_exactly_the_profile_step(rig, args):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    assert rig.decide(args)["decision"] == "deny"


def test_the_exception_needs_a_write_run(tmp_path):
    ro = Rig(tmp_path / "ro", mode="read-only")
    ro.read(CHILD, [rel(REL, PARENT, CHILD)])
    assert ro.decide({"id": REL})["rule"] == "read-only-run"
    assert guard.decide({"transport": "mcp", "tool": "delete_task_relation", "args": {"id": REL}}, ro.prof, None)["rule"] == "no-guard-marker"


@pytest.mark.parametrize("tool,args", [
    ("delete_task", {"taskId": CHILD}), ("delete_task_comment", {"taskId": CHILD, "commentId": "c1"}),
    ("delete_label", {"labelId": "l1"}), ("move_task", {"taskId": CHILD, "projectId": "p"}),
    ("update_task_status", {"taskId": CHILD, "status": "done"}),
])
def test_every_other_destructive_tool_stays_denied_even_after_the_reads(rig, tool, args):
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    assert rig.decide(args, tool=tool)["rule"] == "unlisted-tool"
    assert "unlisted-tool" in rig.pre(tool, args)


def test_a_profile_without_the_declaration_still_denies_the_delete(rig):
    doc = copy.deepcopy(yaml.safe_load(tk.PROFILE_PATH.read_text(encoding="utf-8")))
    for t in doc["transports"]:
        for step in t["ops"]["set_parent"]["sequence"]:
            step.pop("scoped_delete", None)
    bare = pf.validate_profile(doc)
    rig.read(CHILD, [rel(REL, PARENT, CHILD)])
    live = guard.load_active_run(rig.sd)
    call = {"transport": "mcp", "tool": "delete_task_relation", "args": {"id": REL}}
    assert guard.decide(call, bare, live, trusted_sources=(guard.HOOK_SOURCE,))["rule"] == "unlisted-tool"


def test_a_failing_create_after_the_delete_still_ends_failed_partial(tmp_path):
    """The guard cannot force the create: the change engine's sequence and `failed-partial` log stay the net."""
    prof = pf.load_profile(tk.PROFILE_PATH)
    fake = tk.FakeKaneo([tk.make_task(1), tk.make_task(2), tk.make_task(3)], [tk.relation("rel0001", tk.tid(2), tk.tid(1))])
    fake.fail_on = {"create_task_relation"}
    log = []
    calls = tk.set_parent_calls(prof, tk.tid(1), tk.tid(3), fake.relations)
    assert calls[0] == {"tool": "delete_task_relation", "args": {"id": "rel0001"}}
    assert tk.run_move(fake, tk.RelationCache(fake), prof, tk.tid(1), tk.tid(3), log) == "failed-partial"


# ---- the profile declaration ------------------------------------------------------------------------------


@pytest.fixture
def kdoc():
    return copy.deepcopy(yaml.safe_load(tk.PROFILE_PATH.read_text(encoding="utf-8")))


def step(doc, i=0):
    return next(t for t in doc["transports"] if t["name"] == "mcp")["ops"]["set_parent"]["sequence"][i]


def rejected(doc):
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    return str(exc.value)


def test_the_kaneo_step_declares_the_exception(kdoc):
    assert step(kdoc)["scoped_delete"] == {"read": "get_task_relations", "id_field": "id", "item_field": "targetTaskId",
                                           "match": {"relationType": "subtask"}}
    pf.validate_profile(kdoc)


@pytest.mark.parametrize("change,needle", [
    (lambda d: step(d, 1).update(scoped_delete=copy.deepcopy(step(d)["scoped_delete"])), "non-final"),
    (lambda d: step(d)["scoped_delete"].update(read="update_task"), "reads"),
    (lambda d: step(d)["scoped_delete"].update(match={}), "match"),
    (lambda d: step(d).update(params={"id": "{relation}", "relationType": "subtask"}), "exactly"),
    (lambda d: step(d).update(params={"id": "abc"}), "exactly"),
    (lambda d: next(t for t in d["transports"] if t["name"] == "mcp")["deny"].remove("delete_task_relation"), "deny"),
    (lambda d: step(d, 1).update(tool="delete_task_relation"), "final step"),
    (lambda d: step(d)["scoped_delete"].update(extra=1), "extra"),
], ids=["final-step", "read-not-declared", "no-match", "extra-param", "literal-id", "not-denied", "final-destructive", "unknown-key"])
def test_scoped_delete_validation(kdoc, change, needle):
    change(kdoc)
    assert needle in rejected(kdoc)


def test_the_delete_tool_is_still_never_allowed(kdoc):
    mcp = next(t for t in kdoc["transports"] if t["name"] == "mcp")
    mcp["deny"].remove("delete_task_relation")
    mcp["allow"].append("delete_task_relation")
    assert "never allowed" in rejected(kdoc)


def test_the_permission_layer_still_emits_the_deny_rule_for_it():
    """The hook-level exception only takes effect when the human leaves this one rule out (see the report)."""
    prof = pf.load_profile(tk.PROFILE_PATH)
    assert "mcp__kaneo__delete_task_relation" in pf.deny_rules(prof, server="kaneo", live_tools=tk.KANEO_TOOLS)
