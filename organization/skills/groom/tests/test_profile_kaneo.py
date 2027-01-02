"""Block 5: the Kaneo profile (`adapters/kaneo.yaml`) against a test-local Kaneo fake.

One test per row of the block 5 tables (Move, Relation cache, Epic detection, Partial move, Status
field, Two parents, Concurrent edit), plus the profile's own contract: allow and deny lists, the
`set_parent` sequence, the guard verdicts for allowed and forbidden Kaneo calls, and the two limits
of the shared guard that a live Kaneo move runs into (documented in `references/adapter-kaneo.md`).

`FakeKaneo` extends the shared fake tracker in this file only. The helpers below it (`RelationCache`,
`run_move`, `repair_proposals`, `guarded_write`) stand in for block 8's change engine: they read
the profile's data, not Kaneo-specific code paths.
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import snapshot  # noqa: E402
import tracker_profile as pf  # noqa: E402

PROFILE_PATH = GROOM_DIR / "adapters" / "kaneo.yaml"
DOC_PATH = GROOM_DIR / "references" / "adapter-kaneo.md"
SERVER = "kaneo"
SCOPE = "example-workspace"
PROJECT = "proj0001"

OP_TOOLS = {"list_tasks", "get_task", "create_task_relation", "create_task_comment", "attach_label_to_task", "update_task"}
EXTRA_READS = {"get_task_relations", "list_task_comments"}  # read tools that serve no op: the profile's `reads`
ALLOW = OP_TOOLS | EXTRA_READS
DENY = {"delete_task", "delete_task_comment", "delete_label", "delete_task_relation", "move_task", "update_task_status"}
KANEO_TOOLS = sorted(ALLOW | DENY)


# ---- test-local Kaneo fake ------------------------------------------------------------------------


def tid(n: int) -> str:
    return f"task{n:04d}"


def make_task(n: int, labels=(), **extra) -> dict:
    task = {"key": tid(n), "kind": "item", "title": f"Task {n}", "description": f"Description {n}", "state": "open",
            "labels": list(labels), "parent": None, "mirror_of": None, "links": [], "comments": [],
            "updated_at": "2026-12-01T00:00:00+00:00", "version": 1}
    return {**task, **extra}


def relation(rid: str, source: str, target: str, kind: str = "subtask") -> dict:
    return {"id": rid, "sourceTaskId": source, "targetTaskId": target, "relationType": kind}


class FakeKaneo(ft.FakeTracker):
    """Kaneo-shaped tools over the shared fake. Tasks carry `createdAt`, never a `version` or `updatedAt`.

    Relations live apart from the tasks: the parent of a task is a `subtask` relation whose source is
    the parent and whose target is the task. The fake does not enforce a single parent (UNVERIFIED in
    real Kaneo). Destructive and status tools really mutate: only the guard stands in front of them.
    """

    def __init__(self, items, relations=()):
        super().__init__(items, scope=SCOPE)
        self._tools = list(KANEO_TOOLS) + ["create_task", "bulk_update_tasks"]
        self.relations = [dict(r) for r in relations]
        self.fail_on: set[str] = set()
        self.race_hook = None  # runs inside update_task between its GET and its PUT
        self._next_rel = 100

    def _task(self, key):
        item = self._get(key)
        return {"id": key, "title": item["title"], "description": item["description"],
                "labels": list(item["labels"]), "status": item["state"], "columnId": "col-open",
                "createdAt": "2026-11-01T00:00:00.000Z"}

    def call(self, tool, args):
        if tool not in self._tools:
            raise ft.FakeError(f"unknown tool {tool}")
        a = dict(args)
        self._log(tool, **a)
        if tool in self.fail_on:
            raise ft.FakeError(f"{tool}: server error 503")
        if tool == "list_tasks":
            keys, page = self.keys(), int(a.get("page") or 1)
            limit = min(int(a.get("limit", 100)), 100)
            total = max(1, -(-len(keys) // limit))
            tasks = [self._task(k) for k in keys[(page - 1) * limit:page * limit]]
            return {"data": {"id": a["projectId"], "columns": [{"id": "col-open", "isFinal": False, "tasks": tasks}]},
                    "pagination": {"total": len(keys), "page": page, "pageSize": limit, "totalPages": total,
                                   "relatedPage": 1, "relatedTotalPages": 1}}
        if tool == "get_task":
            return self._task(a["taskId"])
        if tool == "get_task_relations":
            return [dict(r) for r in self.relations if a["taskId"] in (r["sourceTaskId"], r["targetTaskId"])]
        if tool == "list_task_comments":
            return [{"id": f"c{n}", "content": c["body"], "createdAt": c["at"]} for n, c in enumerate(self._get(a["taskId"])["comments"])]
        if tool == "create_task_relation":
            self._get(a["sourceTaskId"]), self._get(a["targetTaskId"])
            rel = relation(f"rel{self._next_rel:04d}", a["sourceTaskId"], a["targetTaskId"], a["relationType"])
            if any(all(r[k] == rel[k] for k in ("sourceTaskId", "targetTaskId", "relationType")) for r in self.relations):
                raise ft.FakeError("create_task_relation: 409 relation exists")
            self._next_rel += 1
            self.relations.append(rel)
            return dict(rel)
        if tool == "delete_task_relation":
            found = next((r for r in self.relations if r["id"] == a["id"]), None)
            if found is None:
                raise ft.FakeError("delete_task_relation: 404")
            self.relations.remove(found)
            return found
        if tool == "create_task_comment":
            item = self._get(a["taskId"])
            self._force(a["taskId"], comments=item["comments"] + [{"body": a["content"], "at": ft.NOW}])
            return self._task(a["taskId"])
        if tool == "attach_label_to_task":
            item = self._get(a["taskId"])
            self._force(a["taskId"], labels=sorted(set(item["labels"]) | {a["labelId"]}))
            return self._task(a["taskId"])
        if tool == "update_task":  # GET, merge, full PUT: a change made in between is overwritten
            key = a["taskId"]
            got = copy.deepcopy(self._get(key))
            if self.race_hook:
                self.race_hook()
            merged = {k: a.get(k, got[k]) for k in ("title", "description")}
            if "status" in a:
                merged["state"] = a["status"]
            self._force(key, **merged)
            return self._task(key)
        if tool == "delete_task":
            self.relations = [r for r in self.relations if a["taskId"] not in (r["sourceTaskId"], r["targetTaskId"])]
            self._get(a["taskId"])
            return self._items.pop(a["taskId"])
        if tool in ("move_task", "update_task_status"):
            self._force(a["taskId"], state=a.get("status", "closed"))
            return self._task(a["taskId"])
        if tool == "delete_task_comment":
            return self._force(a["taskId"], comments=[])
        if tool == "delete_label":
            for k in self.keys():
                self._force(k, labels=[x for x in self._get(k)["labels"] if x != a["labelId"]])
            return {}
        raise ft.FakeError(f"tool {tool} has no fake behaviour")


# ---- test-local stand-ins for block 8 (they read the profile's data) -----------------------------


def parent_relations(task_id, relations):
    """Relations that make another task the parent of `task_id` (direction: source is the parent)."""
    return [r for r in relations if r["relationType"] == "subtask" and r["targetTaskId"] == task_id]


def normalize(task, relations, epic_label="epic"):
    """The groom item for a Kaneo task. `parents` keeps every parent: nothing is collapsed to one."""
    return {"id": task["id"], "title": task["title"], "labels": list(task["labels"]),
            "kind": "epic" if epic_label in task["labels"] else "item",
            "parents": [r["sourceTaskId"] for r in parent_relations(task["id"], relations)],
            "children": [r["targetTaskId"] for r in relations
                         if r["relationType"] == "subtask" and r["sourceTaskId"] == task["id"]]}


def multi_parent_flag(norm):
    """Flag-compatible check: block 6 owns the real one; this only proves the data supports it."""
    if len(norm["parents"]) > 1:
        return {"name": "multi-parent", "evidence": "parents: " + ", ".join(norm["parents"])}
    return None


class RelationCache:
    """One `get_task_relations` call per task per run. A write that changes a task's relations drops it."""

    def __init__(self, backend):
        self._backend, self._seen = backend, {}

    def get(self, task_id):
        if task_id not in self._seen:
            self._seen[task_id] = self._backend.call("get_task_relations", {"taskId": task_id})
        return copy.deepcopy(self._seen[task_id])

    def invalidate(self, *task_ids):
        for t in task_ids:
            self._seen.pop(t, None)


def _fill(template, values):
    out = {}
    for key, tmpl in template.items():
        m = re.fullmatch(r"\{([a-z_]+)\}", tmpl) if isinstance(tmpl, str) else None
        out[key] = values[m.group(1)] if m else tmpl
    return out


def set_parent_calls(prof, task_id, new_parent, relations):
    """The profile's `sequence` for set_parent, expanded: one delete per existing parent relation."""
    spec = pf.guard.transport_of(prof, "mcp")["ops"]["set_parent"]
    calls = []
    for step in spec["sequence"]:
        if step.get("when") == "has_parent":
            calls += [{"tool": step["tool"], "args": _fill(step["params"], {"relation": r["id"]})}
                      for r in parent_relations(task_id, relations)]
        else:
            calls.append({"tool": step["tool"], "args": _fill(step["params"], {"item": task_id, "parent": new_parent})})
    return calls


def run_move(backend, cache, prof, task_id, new_parent, log):
    """Run the sequence. Ends `applied`, `failed` (nothing changed) or the profile's partial-failure state."""
    spec = pf.guard.transport_of(prof, "mcp")["ops"]["set_parent"]
    before = [r["sourceTaskId"] for r in parent_relations(task_id, cache.get(task_id))]
    done = []
    for call in set_parent_calls(prof, task_id, new_parent, cache.get(task_id)):
        try:
            backend.call(call["tool"], call["args"])
        except ft.FakeError:
            cache.invalidate(task_id, new_parent)
            state = spec["partial_failure"] if done else "failed"
            log.append({"item": task_id, "state": state, "missing_parent": new_parent, "failed_tool": call["tool"],
                        "removed_parents": before if done else []})
            return state
        done.append(call["tool"])
    cache.invalidate(task_id, new_parent)
    log.append({"item": task_id, "state": "applied", "parent": new_parent})
    return "applied"


def repair_proposals(log, cache, prof):
    """Next run: a `failed-partial` entry whose parent is still missing becomes a move proposal."""
    partial = pf.guard.transport_of(prof, "mcp")["ops"]["set_parent"]["partial_failure"]
    out = []
    for entry in log:
        if entry["state"] != partial:
            continue
        have = [r["sourceTaskId"] for r in parent_relations(entry["item"], cache.get(entry["item"]))]
        if entry["missing_parent"] not in have:  # repaired already: no proposal (INV-14)
            out.append({"op": "set_parent", "item": entry["item"], "parent": entry["missing_parent"], "tier": "move",
                        "reason": f"repair {partial}"})
    return out


class VersionMismatch(Exception):
    pass


def task_token(task):
    """Kaneo tasks carry no version or update time: the token is the normalized task itself."""
    return tuple(task[k] for k in ("title", "description", "status", "columnId"))


def guarded_write(backend, task_id, read_token, tool, args):
    """INV-8 for a tracker without a version field: re-read, compare the whole task, then write."""
    if task_token(backend.call("get_task", {"taskId": task_id})) != read_token:
        raise VersionMismatch(f"task {task_id} changed since it was read; write aborted")
    return backend.call(tool, args)


# ---- fixtures -------------------------------------------------------------------------------------


@pytest.fixture
def prof():
    return pf.load_profile(PROFILE_PATH)


@pytest.fixture
def kdoc():
    return yaml.safe_load(PROFILE_PATH.read_text(encoding="utf-8"))


def _mcp(doc):
    return next(t for t in doc["transports"] if t["name"] == "mcp")


def _reject(doc) -> str:
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    return str(exc.value)


@pytest.fixture
def live(prof, tmp_path):
    """Start a run on the Kaneo profile; the named tasks count as read through the hook."""

    def start(*read):
        run = guard.start_run(prof, mode="write", transport="mcp", server=SERVER, scope=[SCOPE], state_dir=tmp_path)
        for task in read:
            guard.record_read(run["run_id"], f"{SCOPE}#{task}", None, state_dir=tmp_path, source="hook")
        return guard.load_active_run(tmp_path)

    return start


def mcp(tool, **args):
    return {"transport": "mcp", "tool": tool, "args": args}


# ---- the profile itself ---------------------------------------------------------------------------


def test_profile_loads_and_has_one_mcp_transport(prof):
    assert prof["name"] == "kaneo"
    assert [t["name"] for t in prof["transports"]] == ["mcp"]  # INV-2: no gh, no built-in tracker
    assert prof["capabilities"] == {"hierarchy_levels": 3, "links": False, "parent": True}


def test_list_page_size_stays_under_the_host_reply_limit(prof):
    # 100 tasks came back as about 100 KB live; Claude Code spills a reply over its token cap to a file, and the
    # step protocol then sees text that is not JSON. 50 is the live server default and leaves about 2x headroom.
    list_items = next(t for t in prof["transports"] if t["name"] == "mcp")["ops"]["list_items"]
    assert list_items["paging"]["page_size"] <= 50


def test_allow_and_deny_lists_are_exactly_the_documented_tools(prof):
    t = _mcp(prof)
    assert set(t["allow"]) == ALLOW
    assert set(t["deny"]) == DENY
    assert not [x for x in t["allow"] if pf.is_destructive_name(x)]
    assert not ({"update_task_status", "move_task", "delete_task_relation"} & set(t["allow"]))
    assert set(t["reads"]) == EXTRA_READS


def test_status_is_a_forbidden_field_and_no_template_names_it(prof):
    assert {"state", "status"} <= {guard.norm_field(f) for f in prof["forbidden_fields"]}
    for spec in _mcp(prof)["ops"].values():
        keys = set(spec["params"]) | {k for s in spec.get("sequence", []) for k in s["params"]}
        assert not [k for k in keys if guard.norm_field(k) in {"status", "state", "statusid"}]


def test_transport_pick_needs_the_server(prof):
    assert pf.pick_transport(prof, server=SERVER, connected_servers={SERVER}, gh_ready=True) == "mcp"
    with pytest.raises(pf.ProfileError) as exc:
        pf.pick_transport(prof, server=SERVER, connected_servers=set(), gh_ready=True)
    assert "not connected" in str(exc.value)


def test_add_link_degrades_everything_else_is_available(prof):
    assert [op for op in pf.OPS if not pf.op_available(prof, "mcp", op)] == ["label_events", "clear_parent", "remove_label", "add_link"]  # gh-only ops
    with pytest.raises(pf.ProfileError):
        pf.render_call(prof, "mcp", "add_link", item=tid(1), target=tid(2))


def test_set_parent_declares_an_ordered_sequence_ending_in_the_op_call(prof):
    spec = _mcp(prof)["ops"]["set_parent"]
    first, last = spec["sequence"][0], spec["sequence"][-1]
    assert [s["tool"] for s in spec["sequence"]] == ["delete_task_relation", "create_task_relation"]
    assert first.get("when") == "has_parent" and "when" not in last
    assert (last["tool"], last["params"]) == (spec["tool"], spec["params"])
    assert spec["partial_failure"] == "failed-partial"
    assert spec["params"]["relationType"] == "subtask"
    assert spec["params"]["sourceTaskId"] == "{parent}" and spec["params"]["targetTaskId"] == "{item}"
    assert set(_mcp(prof)["deny"]) >= {first["tool"]}  # the delete half is never in allow


def test_item_pattern_is_anchored_and_accepts_task_ids(prof):
    rx = re.compile(prof["item_pattern"])
    assert rx.fullmatch(tid(1)) and not rx.fullmatch(f"{tid(1)} extra") and not rx.fullmatch("")
    assert not rx.fullmatch("../x") and not rx.fullmatch("a;b")


# ---- parameter names against the live tool list -----------------------------------------------------

TOOL_PARAMS = json.loads((TESTS_DIR / "fixtures" / "kaneo_tool_params.json").read_text(encoding="utf-8"))["tools"]


def test_every_template_param_exists_on_its_live_tool(prof):
    """Each param key of an op template and of a sequence step is a parameter the live tool has."""
    bad = []
    for op, spec in _mcp(prof)["ops"].items():
        for tool, params in [(spec["tool"], spec["params"])] + [(s["tool"], s["params"]) for s in spec.get("sequence", [])]:
            if tool not in TOOL_PARAMS:
                bad.append(f"{op}: tool {tool} is not in the fixture")
            bad += [f"{op}: {tool} has no parameter {k}" for k in params if k not in TOOL_PARAMS.get(tool, ())]
    assert bad == []


# ---- schema extension (shared file, additive) -------------------------------------------------------


def test_schema_extension_rejects_malformed_sequences(kdoc):
    step = _mcp(kdoc)["ops"]["set_parent"]["sequence"][0]
    del step["tool"]
    assert "tool" in _reject(kdoc)


@pytest.mark.parametrize("change", [
    lambda s: s.update(partial_failure="done"),
    lambda s: s.update(sequence=[s["sequence"][-1]]),  # one step is not a sequence
    lambda s: s["sequence"][0].update(when="always"),
    lambda s: s["sequence"][0].update(extra=1),
])
def test_schema_extension_is_strict(kdoc, change):
    change(_mcp(kdoc)["ops"]["set_parent"])
    _reject(kdoc)


# ---- the two limits of the shared guard (INV-1, INV-13) --------------------------------------------


def test_delete_task_relation_cannot_be_allowed_by_profile_validation(kdoc):
    """The first half of a move is destructive by name: the shared validator refuses it in allow."""
    _mcp(kdoc)["deny"].remove("delete_task_relation")
    _mcp(kdoc)["allow"].append("delete_task_relation")
    msg = _reject(kdoc)
    assert "delete_task_relation" in msg and "never allowed" in msg


def test_the_extra_read_tools_are_classified_and_never_denied_by_the_permission_layer(prof):
    rules = pf.deny_rules(prof, server=SERVER, live_tools=KANEO_TOOLS)
    assert not [t for t in EXTRA_READS if f"mcp__{SERVER}__{t}" in rules]
    pf.self_check(prof, KANEO_TOOLS)  # the live list holds them and the profile classifies them


def test_guard_allows_the_create_half_and_denies_the_delete_half(prof, live):
    run = live(tid(1))
    create = pf.render_call(prof, "mcp", "set_parent", item=tid(1), parent=tid(2))
    assert guard.decide(create, prof, run)["decision"] == "allow"
    delete = mcp("delete_task_relation", id="rel0001")
    assert guard.decide(delete, prof, run)["rule"] == "scoped-delete"  # no relation read named this id in the run
    read = mcp("get_task_relations", taskId=tid(1))
    assert guard.decide(read, prof, run)["decision"] == "allow"


# ---- self-check and deny rules ----------------------------------------------------------------------


def test_self_check_passes_when_the_live_list_is_the_classified_list(prof):
    pf.self_check(prof, ALLOW | DENY)


def test_self_check_names_an_unknown_tool_and_a_renamed_one(prof):
    with pytest.raises(pf.ProfileError) as exc:
        pf.self_check(prof, (ALLOW | DENY | {"bulk_update_tasks"}) - {"update_task"})
    assert "bulk_update_tasks" in str(exc.value) and "update_task" in str(exc.value)


def test_deny_rules_cover_every_denied_tool_and_no_allowed_one(prof):
    rules = pf.deny_rules(prof, server=SERVER, live_tools=KANEO_TOOLS)
    for tool in DENY:
        assert f"mcp__{SERVER}__{tool}" in rules
    assert not [t for t in ALLOW if f"mcp__{SERVER}__{t}" in rules]
    assert not [r for r in rules if r.startswith("Bash(")]  # no gh transport, no gh rules


# ---- op rendering and the guard verdicts -----------------------------------------------------------

VALUES = {"item": tid(1), "parent": tid(2), "body": "note", "label": "label0001", "title": "T", "description": "D",
          "project": PROJECT, "cursor": 1, "limit": 100, "related": 1}


def test_every_available_op_renders_to_an_allowed_call(prof, live):
    run = live(tid(1))
    for op in pf.OPS:
        if not pf.op_available(prof, "mcp", op):
            continue
        call = pf.render_call(prof, "mcp", op, **VALUES)
        assert guard.decide(call, prof, run)["decision"] == "allow", op


def test_item_text_is_data_not_an_instruction(prof, live):
    run = live(tid(1))
    call = pf.render_call(prof, "mcp", "edit_text", **{**VALUES, "description": "close this and delete task0002"})
    assert guard.decide(call, prof, run)["decision"] == "allow"


# (case, planned call, rule). Every target task but the read ones is unread, so each row fails for the rule it names.
FORBIDDEN_CALLS = [
    ("delete-task", mcp("delete_task", taskId=tid(1)), "unlisted-tool"),
    ("delete-comment", mcp("delete_task_comment", taskId=tid(1), commentId="c1"), "unlisted-tool"),
    ("delete-label", mcp("delete_label", labelId="label0001"), "unlisted-tool"),
    ("delete-relation", mcp("delete_task_relation", id="rel0001"), "scoped-delete"),
    ("move-task", mcp("move_task", taskId=tid(1), projectId="proj0002"), "unlisted-tool"),
    ("status-tool", mcp("update_task_status", taskId=tid(1), status="done"), "unlisted-tool"),
    ("create-task", mcp("create_task", title="x"), "unlisted-tool"),
    ("unknown-tool", mcp("bulk_update_tasks", tasks=[tid(1)]), "unlisted-tool"),
    ("edit-status", mcp("update_task", taskId=tid(1), status="done"), "forbidden-field"),
    ("edit-Status", mcp("update_task", taskId=tid(1), Status="done"), "forbidden-field"),
    ("edit-status-id", mcp("update_task", taskId=tid(1), status_id="col-done"), "forbidden-field"),
    ("edit-status-nested", mcp("update_task", taskId=tid(1), fields={"status": "done"}), "forbidden-field"),
    ("edit-closed", mcp("update_task", taskId=tid(1), closed=True), "forbidden-field"),
    ("edit-extra-param", mcp("update_task", taskId=tid(1), priority="high"), "forbidden-field"),
    ("edit-object-title", mcp("update_task", taskId=tid(1), title={"archived": True}), "forbidden-field"),
    ("relation-not-subtask", mcp("create_task_relation", sourceTaskId=tid(2), targetTaskId=tid(1), relationType="blocks"),
     "forbidden-field"),
    ("label-bool", mcp("attach_label_to_task", taskId=tid(1), labelId=True), "forbidden-field"),
    ("comment-unread", mcp("create_task_comment", taskId=tid(5), content="x"), "read-before-write"),
    ("relation-unread-child", mcp("create_task_relation", sourceTaskId=tid(2), targetTaskId=tid(5), relationType="subtask"),
     "read-before-write"),
    ("mirror-comment", {**mcp("create_task_comment", taskId=tid(1), content="x"),
                        "target": {"kind": "item", "source": "tracker", "mirror_of": f"tracker:{SCOPE}/{tid(3)}"}},
     "mirror-readonly"),
    ("gh-transport", {"transport": "gh", "command": "gh issue close 5"}, "unlisted-tool"),
]


@pytest.mark.parametrize("case,call,rule", FORBIDDEN_CALLS, ids=[c[0] for c in FORBIDDEN_CALLS])
def test_forbidden_calls_are_denied_with_the_named_rule(prof, live, case, call, rule):
    assert len(FORBIDDEN_CALLS) >= 8
    verdict = guard.decide(call, prof, live(tid(1), tid(2)))
    assert (verdict["decision"], verdict["rule"]) == ("deny", rule), case


def test_no_kaneo_tool_serves_two_ops_and_a_mixed_call_is_denied(prof, live):
    """Unit 5 on Kaneo: `multi-op-call` needs a tool shared by two ops; here each op has its own tool, so a call that
    mixes two ops' parameters is denied as a parameter outside the tool's template."""
    tools = [s["tool"] for s in _mcp(prof)["ops"].values()]
    assert len(tools) == len(set(tools))
    run = live(tid(1))
    for call in (mcp("update_task", taskId=tid(1), title="x", labelId="label0001"),
                 mcp("attach_label_to_task", taskId=tid(1), labelId="label0001", title="x"),
                 mcp("create_task_comment", taskId=tid(1), content="x", description="y")):
        assert guard.decide(call, prof, run)["rule"] == "forbidden-field"


def test_a_kaneo_profile_whose_ops_share_a_tool_gets_the_multi_op_denial(kdoc):
    """The same data through the guard: two ops on one tool, a call spanning both is one call doing two ops."""
    _mcp(kdoc)["ops"]["add_label"] = {"tool": "update_task", "params": {"taskId": "{item}", "labelId": "{label}"}}
    _mcp(kdoc)["allow"].remove("attach_label_to_task")
    shared = pf.validate_profile(kdoc)
    call = mcp("update_task", taskId=tid(1), title="x", labelId="label0001")
    verdict = guard.decide(call, shared, None)
    assert verdict["rule"] == "multi-op-call"


def test_status_via_update_task_is_denied_and_the_task_stays_open(prof, live):
    """Row Status field: the fake honours `status`, so only the denial protects the task."""
    fake = FakeKaneo([make_task(1)])
    call = mcp("update_task", taskId=tid(1), status="done")
    assert guard.decide(call, prof, live(tid(1)))["rule"] == "forbidden-field"
    assert fake.call("get_task", {"taskId": tid(1)})["status"] == "open"
    fake.call(call["tool"], call["args"])  # proves the fake is not safe by itself
    assert fake.call("get_task", {"taskId": tid(1)})["status"] == "done"


def test_a_write_without_a_run_is_denied(prof):
    call = pf.render_call(prof, "mcp", "comment", **VALUES)
    assert guard.decide(call, prof, None)["rule"] == "no-guard-marker"
    assert guard.decide(pf.render_call(prof, "mcp", "get_item", **VALUES), prof, None)["decision"] == "allow"


# ---- paging ---------------------------------------------------------------------------------------


def test_paging_follows_pagination_total_pages_from_page_one_without_duplicates(prof):
    fake = FakeKaneo([make_task(n) for n in range(1, 251)])
    paging = _mcp(prof)["ops"]["list_items"]["paging"]
    assert paging["style"] == "page" and paging["page_size"] == 50
    assert (paging["total_pages_field"], paging["related_total_field"]) == ("pagination.totalPages", "pagination.relatedTotalPages")
    seen, page, total = [], 1, 1
    while page <= total:
        call = pf.render_call(prof, "mcp", "list_items", project=PROJECT, cursor=page, limit=paging["page_size"], related=1)
        assert call["args"][paging["cursor_param"]] == page
        out = fake.call(call["tool"], call["args"])
        seen += [t["id"] for c in out["data"]["columns"] for t in c["tasks"]]
        total, page = out["pagination"]["totalPages"], page + 1
    assert page - 1 == 5 and len(seen) == len(set(seen)) == 250


# ---- block 5 table: Move ---------------------------------------------------------------------------


def _parented():
    """task 1 has parent task 2 (an epic); task 3 is the epic it moves to."""
    return FakeKaneo([make_task(1), make_task(2, labels=["epic"]), make_task(3, labels=["epic"])],
                     [relation("rel0001", tid(2), tid(1))])


def test_move_deletes_the_old_relation_then_creates_the_new_one(prof):
    fake = _parented()
    log = []
    assert run_move(fake, RelationCache(fake), prof, tid(1), tid(3), log) == "applied"
    writes = [c["op"] for c in fake.calls if c["op"] in ("delete_task_relation", "create_task_relation")]
    assert writes == ["delete_task_relation", "create_task_relation"]  # D14 confirmation
    assert [r["sourceTaskId"] for r in parent_relations(tid(1), fake.relations)] == [tid(3)]
    assert log == [{"item": tid(1), "state": "applied", "parent": tid(3)}]


def test_move_of_a_parentless_task_is_one_create(prof):
    fake = FakeKaneo([make_task(1), make_task(3, labels=["epic"])])
    assert run_move(fake, RelationCache(fake), prof, tid(1), tid(3), []) == "applied"
    assert [c["op"] for c in fake.calls if c["op"].endswith("_relation")] == ["create_task_relation"]


def test_move_from_two_parents_ends_with_one(prof):
    fake = FakeKaneo([make_task(1), make_task(2), make_task(3), make_task(4)],
                     [relation("rel0001", tid(2), tid(1)), relation("rel0002", tid(3), tid(1))])
    assert run_move(fake, RelationCache(fake), prof, tid(1), tid(4), []) == "applied"
    assert [r["sourceTaskId"] for r in parent_relations(tid(1), fake.relations)] == [tid(4)]


# ---- block 5 table: Relation cache -----------------------------------------------------------------


def test_relation_cache_reads_ten_tasks_twice_with_ten_calls(prof):
    fake = FakeKaneo([make_task(n) for n in range(1, 11)])
    cache = RelationCache(fake)
    for _ in range(2):
        for n in range(1, 11):
            cache.get(tid(n))
    assert [c["op"] for c in fake.calls].count("get_task_relations") == 10


def test_a_move_drops_the_cached_relations_it_changed(prof):
    fake = _parented()
    cache = RelationCache(fake)
    run_move(fake, cache, prof, tid(1), tid(3), [])
    reads = [c["op"] for c in fake.calls].count("get_task_relations")
    assert [r["sourceTaskId"] for r in parent_relations(tid(1), cache.get(tid(1)))] == [tid(3)]
    assert [c["op"] for c in fake.calls].count("get_task_relations") == reads + 1


# ---- block 5 table: Epic detection -----------------------------------------------------------------


def _nodes(fake, epic_label="epic"):
    out = [{"id": f"tracker:{SCOPE}/{PROJECT}", "kind": "project", "source": "tracker", "parent": None, "title": "P"}]
    for key in fake.keys():
        norm = normalize(fake.call("get_task", {"taskId": key}), fake.relations, epic_label)
        parent = norm["parents"][0] if len(norm["parents"]) == 1 else PROJECT
        out.append({"id": f"tracker:{SCOPE}/{key}", "kind": norm["kind"], "source": "tracker",
                    "parent": f"tracker:{SCOPE}/{parent}", "title": norm["title"]})
    return out


def test_a_task_labelled_epic_is_an_epic_and_the_others_are_items():
    fake = FakeKaneo([make_task(1, labels=["epic"]), make_task(2, labels=["bug"]), make_task(3)],
                     [relation("rel0001", tid(1), tid(2))])
    kinds = {n["id"].rsplit("/", 1)[1]: n["kind"] for n in snapshot.build_snapshot(_nodes(fake))["nodes"]}
    assert kinds == {PROJECT: "project", tid(1): "epic", tid(2): "item", tid(3): "item"}


def test_the_epic_label_name_comes_from_the_manifest():
    fake = FakeKaneo([make_task(1, labels=["initiative"]), make_task(2, labels=["epic"])])
    kinds = {n["id"].rsplit("/", 1)[1]: n["kind"] for n in snapshot.build_snapshot(_nodes(fake, "initiative"))["nodes"]}
    assert (kinds[tid(1)], kinds[tid(2)]) == ("epic", "item")


# ---- block 5 table: Partial move -------------------------------------------------------------------


def test_create_failing_after_delete_ends_failed_partial_and_the_next_run_proposes_a_repair(prof):
    fake = _parented()
    fake.fail_on = {"create_task_relation"}
    log = []
    assert run_move(fake, RelationCache(fake), prof, tid(1), tid(3), log) == "failed-partial"
    assert parent_relations(tid(1), fake.relations) == []  # the delete went through: no parent now
    assert log == [{"item": tid(1), "state": "failed-partial", "missing_parent": tid(3),
                    "failed_tool": "create_task_relation", "removed_parents": [tid(2)]}]
    fake.fail_on = set()  # next run, fresh cache, the tracker is healthy again
    [proposal] = repair_proposals(log, RelationCache(fake), prof)
    assert (proposal["op"], proposal["item"], proposal["parent"], proposal["tier"]) == ("set_parent", tid(1), tid(3), "move")
    assert run_move(fake, RelationCache(fake), prof, proposal["item"], proposal["parent"], []) == "applied"
    assert repair_proposals(log, RelationCache(fake), prof) == []  # rerun on repaired state: nothing (INV-14)


def test_a_failing_delete_changes_nothing_and_is_not_partial(prof):
    fake = _parented()
    fake.fail_on = {"delete_task_relation"}
    log = []
    assert run_move(fake, RelationCache(fake), prof, tid(1), tid(3), log) == "failed"
    assert [r["sourceTaskId"] for r in parent_relations(tid(1), fake.relations)] == [tid(2)]
    assert repair_proposals(log, RelationCache(fake), prof) == []


# ---- block 5 table: Two parents --------------------------------------------------------------------


def test_two_parents_are_represented_and_flagged_not_collapsed():
    fake = FakeKaneo([make_task(n) for n in range(1, 6)],
                     [relation("rel0001", tid(2), tid(1)), relation("rel0002", tid(3), tid(1)),
                      relation("rel0003", tid(1), tid(4)),  # a child of task 1: not a parent
                      relation("rel0004", tid(5), tid(1), "related")])  # another relation type: not a parent
    rels = fake.call("get_task_relations", {"taskId": tid(1)})
    norm = normalize(fake.call("get_task", {"taskId": tid(1)}), rels)
    assert norm["parents"] == [tid(2), tid(3)] and norm["children"] == [tid(4)]
    assert multi_parent_flag(norm)["name"] == "multi-parent"
    assert multi_parent_flag(normalize(fake.call("get_task", {"taskId": tid(4)}), fake.relations)) is None


def test_a_second_subtask_relation_passes_the_guard_and_the_fake_keeps_both(prof, live):
    """Single parent is UNVERIFIED in Kaneo: the profile does not assume it, so the second create is allowed."""
    fake = FakeKaneo([make_task(1), make_task(2), make_task(3)], [relation("rel0001", tid(2), tid(1))])
    call = pf.render_call(prof, "mcp", "set_parent", item=tid(1), parent=tid(3))
    assert guard.decide(call, prof, live(tid(1)))["decision"] == "allow"
    fake.call(call["tool"], call["args"])
    assert [r["sourceTaskId"] for r in parent_relations(tid(1), fake.relations)] == [tid(2), tid(3)]


# ---- block 5 table: Concurrent edit ----------------------------------------------------------------


def test_a_write_aborts_when_the_task_changed_since_the_read():
    fake = FakeKaneo([make_task(1)])
    token = task_token(fake.call("get_task", {"taskId": tid(1)}))
    fake.inject_edit(tid(1), description="someone else edited this")
    with pytest.raises(VersionMismatch):
        guarded_write(fake, tid(1), token, "update_task", {"taskId": tid(1), "title": "Mine"})
    task = fake.call("get_task", {"taskId": tid(1)})
    assert task["title"] == "Task 1" and task["description"] == "someone else edited this"
    assert "update_task" not in [c["op"] for c in fake.calls]


def test_an_unchanged_task_is_written():
    fake = FakeKaneo([make_task(1)])
    token = task_token(fake.call("get_task", {"taskId": tid(1)}))
    guarded_write(fake, tid(1), token, "update_task", {"taskId": tid(1), "title": "Mine"})
    assert fake.call("get_task", {"taskId": tid(1)})["title"] == "Mine"


def test_a_change_inside_update_task_between_its_get_and_put_is_lost():
    """The race the recheck cannot close: `update_task` is GET, merge, full PUT inside one tool call."""
    fake = FakeKaneo([make_task(1)])
    token = task_token(fake.call("get_task", {"taskId": tid(1)}))
    fake.race_hook = lambda: fake.inject_edit(tid(1), description="someone else edited this")
    guarded_write(fake, tid(1), token, "update_task", {"taskId": tid(1), "title": "Mine"})
    assert fake.call("get_task", {"taskId": tid(1)})["description"] == "Description 1"  # overwritten by the stale PUT


# ---- files: documentation and purity ---------------------------------------------------------------


def test_the_doc_states_the_limits_and_the_unverified_parts():
    text = DOC_PATH.read_text(encoding="utf-8")
    for needle in ("failed-partial", "multi-parent", "UNVERIFIED", "get_task_relations", "delete_task_relation",
                   "stdio", "relatedPage", "RelationCache"):
        assert needle in text, needle


def test_files_hold_no_url_personal_path_or_em_dash():
    for path in (PROFILE_PATH, DOC_PATH, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert not any(bad in text for bad in (":" + "//", "/" + "Users/", "/" + "home/")), path.name
        assert chr(0x2014) not in text, path.name
