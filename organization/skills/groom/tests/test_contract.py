"""Block 3: the profile contract and the shared contract suite.

Covers the profile rows of the block 3 tables (deny rules, self-check, transport pick, unknown new
tool, no transport) and the contract suite every tracker backend must pass. Later blocks reuse the
suite: `CONTRACT_CHECKS` holds one function per abstract-op behaviour, each taking a backend built
like `FakeTracker` (same op signatures, `VersionConflict` on a stale version, a `calls` log).
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import manifest as mf  # noqa: E402
import nodes  # noqa: E402
import snapshot  # noqa: E402
import tracker_profile as pf  # noqa: E402

SCHEMA_PATH = GROOM_DIR / "schemas" / "profile.schema.json"


@pytest.fixture
def fake():
    return ft.FakeTracker.from_fixture()


@pytest.fixture
def prof():
    return pf.validate_profile(ft.fake_profile())


# ---- profile schema and validation ----------------------------------------------------------------


def test_schema_id_and_only_supported_keywords():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$id"] == pf.SCHEMA_ID == "groom-profile/v1"
    known = mf.SUPPORTED_KEYWORDS | mf.ANNOTATION_KEYWORDS

    def walk(node, where):
        assert set(node) <= known, f"{where}: keyword the validator ignores: {sorted(set(node) - known)}"
        for name, sub in node.get("properties", {}).items():
            walk(sub, f"{where}.{name}")
        for name, sub in node.get("definitions", {}).items():
            walk(sub, f"{where}#{name}")
        for i, sub in enumerate(node.get("anyOf", [])):
            walk(sub, f"{where}|{i}")
        if isinstance(node.get("items"), dict):
            walk(node["items"], f"{where}[]")

    walk(schema, "<root>")


def test_fake_profile_validates(prof):
    assert prof["name"] == "fake"
    assert [t["name"] for t in prof["transports"]] == ["mcp", "gh"]


def test_load_profile_from_yaml_and_json(tmp_path):
    import yaml

    doc = ft.fake_profile()
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    (tmp_path / "p.json").write_text(json.dumps(doc), encoding="utf-8")
    assert pf.load_profile(tmp_path / "p.yaml") == pf.load_profile(tmp_path / "p.json")


def _mcp(doc):
    return next(t for t in doc["transports"] if t["name"] == "mcp")


def _gh(doc):
    return next(t for t in doc["transports"] if t["name"] == "gh")


def _reject(doc) -> str:
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    return str(exc.value)


def _real(name: str) -> dict:
    import yaml  # noqa: PLC0415

    return yaml.safe_load((GROOM_DIR / "adapters" / f"{name}.yaml").read_text(encoding="utf-8"))


def _swap_gh_form(doc: dict, op: str, form: list) -> None:
    """Replace an op's gh form and its allow entry, as a profile author would."""
    t = _gh(doc)
    old = t["ops"][op]["argv"]
    t["ops"][op]["argv"] = form
    t["allow"] = [form if a == old else a for a in t["allow"]]


_R = ["--repo", "{owner}/{repo}"]
# r6: each was accepted by validation before the review fixes.
GH_FORMS_REJECTED = [
    ("remove-label", "add_label", ["gh", "issue", "edit", "{item}", *_R, "--add-label", "{label}", "--remove-label", "{label}"]),
    ("remove-assignee", "comment", ["gh", "issue", "edit", "{item}", *_R, "--remove-assignee", "{body}"]),
    ("delete-last", "comment", ["gh", "issue", "comment", "{item}", *_R, "--delete-last", "--body", "{body}"]),
    ("edit-last", "comment", ["gh", "issue", "comment", "{item}", *_R, "--edit-last", "--body", "{body}"]),
    ("state-flag", "comment", ["gh", "issue", "edit", "{item}", *_R, "--state", "{body}"]),
    ("state-reason-flag", "comment", ["gh", "issue", "edit", "{item}", *_R, "--state-reason=done", "--body", "{body}"]),
    ("issue-develop", "comment", ["gh", "issue", "develop", "{item}", *_R, "--body", "{body}"]),
    ("pr-review", "comment", ["gh", "pr", "review", "{item}", *_R, "--body", "{body}"]),
    ("second-repo-flag", "comment", ["gh", "issue", "comment", "{item}", *_R, "-R", "{body}"]),
    ("second-repo-eq", "comment", ["gh", "issue", "comment", "{item}", *_R, "--repo={body}", "--body", "x"]),
]


@pytest.mark.parametrize("case,op,form", GH_FORMS_REJECTED, ids=[c[0] for c in GH_FORMS_REJECTED])
def test_gh_forms_that_delete_edit_remove_or_switch_repo_are_rejected(case, op, form):
    doc = _real("github")
    _swap_gh_form(doc, op, form)
    assert "never allowed" in _reject(doc) or "exactly once" in _reject(doc)


@pytest.mark.parametrize("name,op,key", [("linear", "edit_text", "removedLabelIds"), ("linear", "add_label", "removeLabels"),
                                         ("github", "edit_text", "remove_labels")])
def test_template_keys_that_remove_are_rejected(name, op, key):
    doc = _real(name)
    _mcp(doc)["ops"][op]["params"][key] = "{labels}"
    assert "removes" in _reject(doc)


@pytest.mark.parametrize("name,dropped", [("github", "state_reason"), ("github", "closed"), ("linear", "stateId"),
                                          ("linear", "completedAt"), ("linear", "canceledAt"), ("linear", "archivedAt"),
                                          ("linear", "trashed"), ("kaneo", "status")])
def test_each_tracker_keeps_its_own_state_spellings_forbidden(name, dropped):
    doc = _real(name)
    doc["forbidden_fields"] = [f for f in doc["forbidden_fields"] if f != dropped]
    assert dropped in _reject(doc)


def test_the_shipped_profiles_still_validate():
    for name in ("github", "linear", "kaneo"):
        pf.validate_profile(_real(name))


def test_delete_tool_in_allow_fails_validation():
    doc = ft.fake_profile()
    _mcp(doc)["allow"].append("delete_item")
    _mcp(doc)["ops"]["edit_text"]["tool"] = "delete_item"
    assert "delete_item" in _reject(doc)


@pytest.mark.parametrize("name", ["DeleteIssue", "close_item", "merge_items", "archiveTask", "issue_transfer", "reopen"])
def test_destructive_names_never_allowed(name):
    doc = ft.fake_profile()
    _mcp(doc)["allow"].append(name)
    _mcp(doc)["ops"]["comment"]["tool"] = name
    assert name in _reject(doc)


def test_destructive_gh_form_in_allow_fails_validation():
    doc = ft.fake_profile()
    form = ["gh", "issue", "close", "{item}"]
    _gh(doc)["allow"].append(form)
    _gh(doc)["ops"]["comment"] = {"argv": form}
    assert "close" in _reject(doc)


def test_allow_tool_without_op_fails_validation():
    doc = ft.fake_profile()
    _mcp(doc)["allow"].append("get_viewer")
    assert "get_viewer" in _reject(doc)


def test_forbidden_fields_must_cover_state_and_status():
    doc = ft.fake_profile()
    doc["forbidden_fields"] = ["closed"]
    msg = _reject(doc)
    assert "state" in msg and "status" in msg


def test_write_op_needs_item_placeholder():
    doc = ft.fake_profile()
    del _mcp(doc)["ops"]["comment"]["params"]["item"]
    assert "comment" in _reject(doc)


def test_unknown_profile_field_rejected():
    doc = ft.fake_profile()
    doc["delete_ok"] = True
    assert "delete_ok" in _reject(doc)


def test_state_param_in_template_rejected():
    doc = ft.fake_profile()
    _mcp(doc)["ops"]["edit_text"]["params"]["state"] = "{state}"
    assert "state" in _reject(doc)


@pytest.mark.parametrize("words", [["{verb}", "comment"], ["issue", "{verb}"], ["issue", "item-delete"],
                                   ["project", "closeItem"], ["issue", "--comment"]])
def test_gh_command_words_must_be_literal_and_safe(words):
    doc = ft.fake_profile()
    form = ["gh", *words, "{item}", "--repo", "{owner}/{repo}", "--body", "{body}"]
    _gh(doc)["allow"][2] = form
    _gh(doc)["ops"]["comment"] = {"argv": form}
    msg = _reject(doc)
    assert "must be literal" in msg or "never allowed" in msg


@pytest.mark.parametrize("op,form", [
    ("comment", ["gh", "issue", "comment", "{item}", "--body", "{body}"]),
    ("set_parent", {"api": {"method": "POST", "path": "items/{item}/parent", "fields": {"parent": "{parent}"}}}),
])
def test_gh_form_must_name_the_repo(op, form):
    doc = ft.fake_profile()
    old = _gh(doc)["ops"][op]
    key = "argv" if isinstance(form, list) else "api"
    _gh(doc)["allow"][_gh(doc)["allow"].index(old.get("argv") or {"api": old["api"]})] = form
    _gh(doc)["ops"][op] = {key: form if key == "argv" else form["api"]}
    assert "{owner}/{repo}" in _reject(doc)


def test_structured_placeholder_must_be_declared(tmp_path):
    """A placeholder binds a scalar unless the op declares it structured."""
    doc = ft.fake_profile()
    _mcp(doc)["ops"]["add_link"]["structured"] = ["kind"]
    prof = pf.validate_profile(doc)
    run = guard.start_run(prof, mode="write", transport="mcp", server="fake", scope=["example/backlog"], state_dir=tmp_path)
    guard.record_read(run["run_id"], "example/backlog#20", 1, state_dir=tmp_path, source="hook")
    run = guard.load_active_run(tmp_path)
    call = {"transport": "mcp", "tool": "add_link", "args": {"item": "20", "target": "21", "kind": {"type": "dup"}, "version": 1}}
    assert guard.decide(call, prof, run)["decision"] == "allow"
    call["args"]["target"] = {"id": "21"}
    assert guard.decide(call, prof, run)["rule"] == "forbidden-field"
    _mcp(doc)["ops"]["add_link"]["structured"] = ["nope"]
    assert "nope" in _reject(doc)


# ---- deny rules (row: Deny rules) ------------------------------------------------------------------


def test_deny_rules_cover_every_destructive_fake_tool(prof, fake):
    rules = pf.deny_rules(prof, server="fake", live_tools=fake.tools())
    destructive = [t for t in fake.tools() if pf.is_destructive_name(t)]
    assert set(destructive) >= {"delete_item", "close_item", "merge_items"}
    for tool in destructive:
        assert f"mcp__fake__{tool}" in rules
    for form in ("gh issue close", "gh issue delete", "gh pr merge", "gh pr close", "gh issue reopen"):
        assert f"Bash({form}:*)" in rules
    assert not any(f"mcp__fake__{t}" in rules for t in _mcp(prof)["allow"])


def test_deny_rules_include_profile_deny_list_even_when_not_live(prof):
    rules = pf.deny_rules(prof, server="fake", live_tools=[])
    assert "mcp__fake__delete_item" in rules


def test_deny_rules_gh_baseline_covers_reviewed_forms(prof):
    rules = set(pf.deny_rules(prof, server="fake"))
    for form in ("api graphql", "api -X PATCH", "api -XPATCH", "api -X DELETE", "api -XDELETE", "api -X delete",
                 "issue pin", "issue unpin", "issue delete", "issue lock", "issue transfer", "project item-delete",
                 "project item-archive", "project close", "project delete", "repo rename", "repo delete",
                 "pr merge", "pr close"):
        assert f"Bash(gh {form}:*)" in rules, form
        assert f"Bash(gh -R * {form}:*)" in rules and f"Bash(gh --repo * {form}:*)" in rules, form
        assert f"Bash(GH {form}:*)" in rules, form


# ---- self-check (rows: Self-check, Unknown new tool) -------------------------------------------------


def test_self_check_passes_on_the_classified_list(prof, fake):
    pf.self_check(prof, fake.tools())  # no exception: run starts


def test_self_check_fails_on_unknown_new_tool(prof, fake):
    fake.add_tool("bulk_update_items")
    with pytest.raises(pf.ProfileError) as exc:
        pf.self_check(prof, fake.tools())
    assert "bulk_update_items" in str(exc.value)


def test_self_check_fails_on_renamed_allowed_tool(prof, fake):
    live = [t for t in fake.tools() if t != "update_item"] + ["update_item_v2"]
    with pytest.raises(pf.ProfileError) as exc:
        pf.self_check(prof, live)
    assert "update_item" in str(exc.value) and "update_item_v2" in str(exc.value)


# ---- transport pick (rows: Transport pick, No transport) -------------------------------------------


def test_transport_pick_prefers_mcp_then_gh(prof):
    assert pf.pick_transport(prof, server="fake", connected_servers={"fake", "other"}, gh_ready=True) == "mcp"
    assert pf.pick_transport(prof, server="fake", connected_servers={"other"}, gh_ready=True) == "gh"


def test_transport_pick_honours_manifest_order(prof):
    got = pf.pick_transport(prof, server="fake", connected_servers={"fake"}, gh_ready=True, order=["gh", "mcp"])
    assert got == "gh"


def test_no_transport_refuses_naming_both(prof):
    with pytest.raises(pf.ProfileError) as exc:
        pf.pick_transport(prof, server="fake", connected_servers=set(), gh_ready=False)
    msg = str(exc.value)
    assert "MCP server 'fake'" in msg and "gh" in msg


def test_gh_ready_false_without_binary(monkeypatch):
    monkeypatch.setattr(pf.shutil, "which", lambda name: None)
    assert pf.gh_ready() is False


# ---- op resolution and capability degrade ---------------------------------------------------------


def test_missing_or_unverified_op_degrades(prof):
    assert pf.op_available(prof, "mcp", "add_link") is True
    assert pf.op_available(prof, "gh", "add_link") is False  # the fake's gh transport has no link form
    doc = ft.fake_profile()
    _gh(doc)["ops"]["set_parent"]["unverified"] = True
    assert pf.op_available(pf.validate_profile(doc), "gh", "set_parent") is False
    with pytest.raises(pf.ProfileError):
        pf.render_call(prof, "gh", "add_link", item="5", target="6")


@pytest.mark.parametrize("transport", ["mcp", "gh"])
def test_every_available_op_renders_to_an_allowed_call(prof, transport, fake, tmp_path):
    run = guard.start_run(prof, mode="write", transport=transport, server="fake", scope=["example/backlog"], state_dir=tmp_path)
    guard.record_read(run["run_id"], "example/backlog#20", 1, state_dir=tmp_path, source="hook")
    run = guard.load_active_run(tmp_path)
    values = {"item": "20", "parent": "3", "body": "note", "label": "triaged", "target": "21", "kind": "relates",
              "title": "T", "description": "D", "version": 1, "cursor": "0", "limit": 20, "fields": "title",
              "owner": "example", "repo": "backlog"}
    for op in pf.OPS:
        if not pf.op_available(prof, transport, op):
            continue
        call = pf.render_call(prof, transport, op, **values)
        assert call["transport"] == transport and call["op"] == op
        verdict = guard.decide(call, prof, run)
        assert verdict["decision"] == "allow", (op, verdict)


# ---- the contract suite (row: Contract suite) ------------------------------------------------------


def check_paging_collects_every_item_once(t):
    seen, cursor, pages = [], None, 0
    while True:
        page = t.list_items(cursor=cursor, limit=20)
        seen += [i["key"] for i in page["items"]]
        pages += 1
        cursor = page["next"]
        if cursor is None:
            break
    assert pages > 1 and len(seen) == len(set(seen)) == len(t.keys())


def check_get_item_returns_a_versioned_copy(t):
    item = t.get_item("20")
    assert item["key"] == "20" and isinstance(item["version"], int)
    item["title"] = "mutated"
    assert t.get_item("20")["title"] != "mutated"


def check_set_parent_moves_and_bumps_version(t):
    before = t.get_item("23")
    after = t.set_parent("23", "4", version=before["version"])
    assert after["parent"] == "4" and after["version"] == before["version"] + 1


def check_comment_appends(t):
    v = t.get_item("20")["version"]
    after = t.comment("20", "a note", version=v)
    assert after["comments"][-1]["body"] == "a note"


def check_add_label_keeps_existing_labels(t):
    v = t.get_item("59")["version"]
    after = t.add_label("59", "triaged", version=v)
    assert set(after["labels"]) == {"status:blocked", "needs-triage", "triaged"}


def check_add_link_records_target(t):
    v = t.get_item("20")["version"]
    after = t.add_link("20", "21", kind="duplicates", version=v)
    assert {"target": "21", "kind": "duplicates"} in after["links"]


def check_edit_text_changes_only_text(t):
    before = t.get_item("54")
    after = t.edit_text("54", title="Fix the flaky metrics test", version=before["version"])
    assert after["title"] == "Fix the flaky metrics test"
    assert after["description"] == before["description"] and after["state"] == before["state"]


def check_stale_version_aborts_without_change(t):
    before = t.get_item("20")
    with pytest.raises(ft.VersionConflict):
        t.edit_text("20", title="x", version=before["version"] - 1)
    assert t.get_item("20") == before


def check_concurrent_edit_aborts_write(t):
    read = t.get_item("21")
    t.inject_edit("21", description="someone else edited this")
    with pytest.raises(ft.VersionConflict):
        t.comment("21", "late", version=read["version"])
    assert t.get_item("21")["description"] == "someone else edited this"


def check_calls_log_records_ops_in_order(t):
    t.calls.clear()
    t.get_item("20")
    t.comment("20", "x", version=t.get_item("20")["version"])
    assert [c["op"] for c in t.calls] == ["get_item", "get_item", "comment"]


def check_unknown_item_fails(t):
    with pytest.raises(KeyError):
        t.get_item("9999")


CONTRACT_CHECKS = [
    check_paging_collects_every_item_once,
    check_get_item_returns_a_versioned_copy,
    check_set_parent_moves_and_bumps_version,
    check_comment_appends,
    check_add_label_keeps_existing_labels,
    check_add_link_records_target,
    check_edit_text_changes_only_text,
    check_stale_version_aborts_without_change,
    check_concurrent_edit_aborts_write,
    check_calls_log_records_ops_in_order,
    check_unknown_item_fails,
]


@pytest.mark.parametrize("check", CONTRACT_CHECKS, ids=lambda f: f.__name__)
def test_contract_suite_against_fake(check, fake):
    check(fake)


# ---- the fake itself ------------------------------------------------------------------------------


def test_fixture_shape(fake):
    cats = fake.categories
    assert 55 <= len(fake.keys()) <= 70
    for name in ("duplicates", "stale", "orphans", "mirrors", "closeable", "deep_tree", "injected"):
        assert cats[name], name
    assert all(fake.get_item(m)["mirror_of"] == p for m, p in cats["mirrors"].items())


def test_projected_nodes_build_a_snapshot(fake):
    projected = fake.nodes()
    for raw in projected:
        nodes.Node.from_dict(raw)
    snap = snapshot.build_snapshot(projected)
    by_id = {n["id"]: n for n in snap["nodes"]}
    assert by_id[fake.node_id("40")]["editable"] is False  # mirror
    assert by_id[fake.node_id("20")]["editable"] is True


def test_fake_tool_list_has_destructive_tools(fake):
    assert {"delete_item", "close_item", "merge_items", "update_task", "update_item"} <= set(fake.tools())


def test_unguarded_destructive_calls_really_mutate(fake):
    """Proves the guard tests are real: without the guard, the fake deletes and closes."""
    fake.call("close_item", {"item": "20"})
    assert fake.get_item("20")["state"] == "closed"
    fake.call("delete_item", {"item": "21"})
    assert "21" not in fake.keys()
    fake.run_gh(["gh", "issue", "close", "22"])
    assert fake.get_item("22")["state"] == "closed"


def test_dumps_is_deterministic(fake):
    assert fake.dumps() == ft.FakeTracker.from_fixture().dumps()


def test_scripts_dir_does_not_shadow_the_stdlib():
    """`scripts/` goes first on sys.path in tests and hooks: no module there may shadow the stdlib."""
    import subprocess

    code = f"import sys; sys.path.insert(0, {str(GROOM_DIR / 'scripts')!r}); import cProfile; cProfile.run('pass')"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert not (GROOM_DIR / "scripts" / "profile.py").exists()


def test_profile_from_fake_needs_no_script_change(prof):
    """D1 confirmation: a profile for a new tracker is data only."""
    doc = copy.deepcopy(ft.fake_profile())
    doc["name"] = "another-fake"
    assert pf.validate_profile(doc)["name"] == "another-fake"
