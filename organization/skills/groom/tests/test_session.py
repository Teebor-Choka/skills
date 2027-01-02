"""Block 9: `session.py`, the glue the skill and the dialog contract test drive.

Unit tests per public function: run preparation and the write-mode preflight (INV-7), collection with
paging and the budget, response normalization per profile against the recorded stubs of blocks 4
and 5, analysis into snapshot and clusters, presentation, decisions, the ask-later marker, the
read-only refusal, publishing and the one-item triage handoff.

`Harness` is shared with `test_dialog_contract.py`. Its `execute` is the transport: it runs a planned
call on the fake tracker and, for a `get_item`, feeds the reply to `guard.hook_main` exactly as the
PostToolUse hook does in production for an MCP read, so the guard sees hook-recorded reads. The live
`gh` path, where the session's own executor records its reads, is in `test_live_gh.py`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import yaml

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changelog  # noqa: E402
import changes  # noqa: E402
import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import runlock  # noqa: E402
import session  # noqa: E402
import snapshot  # noqa: E402

SESSION_ID = "s1"
NOW = "2026-12-01T12:00:00+00:00"
SCOPE = "example/backlog"
SECRET = "ghp_" + "Ab1" * 12  # secret-shaped, never a real token

# How the fake tracker's replies map to the normalized item. Registered by the tests only: the fake is
# not a production profile.
FAKE_MAP = {
    "list": "items", "key": "key", "title": "title", "description": "description", "labels": "labels",
    "parent": "parent", "kind": "kind", "mirror_of": "mirror_of", "activity": "updated_at",
    "version": "version", "comments": "comments", "links": ("links", "target", "kind"),
    "state": ("state", ("closed",)),
}
WRITE_OPS = {"comment", "add_label", "add_link", "edit_text", "set_parent", "update_item", "update_task",
             "delete_item", "close_item", "merge_items"}

MANIFEST = {
    "org": "example-org",
    "tracker": {"profile": "fake", "server": "fake", "scope": SCOPE, "transports": ["mcp"]},
    "repos": {"roots": ["./repo"]},
    "segments": [{"id": "backlog", "name": "Backlog", "match": {"repos": ["backlog"]}}],
    "sources": [{"glob": "ideas/*.md", "front_matter": True}, "docs/*.md"],
    "budget": {"max_items": 500, "max_pages": 20},
}
IDEA = "---\ntitle: Faster export\nserves: [tracker:example/backlog/3]\n---\nBody text of the idea.\n"
STRATEGY = "# Strategy\n\nThis year we harden auth, see tracker:example/backlog/4. Also mentions 5 and #6.\n"


def write_manifest(root: Path, **changes_) -> Path:
    doc = json.loads(json.dumps(MANIFEST))
    for key, value in changes_.items():
        doc[key] = value
    (root / "repo").mkdir(exist_ok=True)
    (root / "ideas").mkdir(exist_ok=True)
    (root / "docs").mkdir(exist_ok=True)
    (root / "ideas" / "export.md").write_text(IDEA, encoding="utf-8")
    (root / "docs" / "strategy.md").write_text(STRATEGY, encoding="utf-8")
    path = root / "groom.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


class Harness:
    """A fake tracker, a manifest and a workspace under `tmp_path`, plus the hook-simulating transport."""

    def __init__(self, tmp_path: Path, fake: ft.FakeTracker | None = None, **manifest_changes):
        self.root = tmp_path / "org"
        self.root.mkdir(exist_ok=True)
        self.sd = tmp_path / "state"
        self.ws = tmp_path / "workspace"
        self.ws.mkdir(exist_ok=True)
        self.fake = fake or ft.FakeTracker.from_fixture()
        self.manifest = write_manifest(self.root, **manifest_changes)

    def execute(self, call):
        result = self.fake.execute(call)
        if call.get("op") == "get_item" and call["transport"] == "mcp":
            payload = {"tool_name": "mcp__fake__get_item", "tool_input": call["args"],
                       "tool_response": [{"type": "text", "text": json.dumps(result)}],
                       "hook_event_name": "PostToolUse", "session_id": SESSION_ID}
            assert guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(self.sd)}) == ""
        return result

    def prepare(self, mode: str | None = None, **kw):
        kw.setdefault("state_dir", self.sd)
        kw.setdefault("connected_servers", ("fake",))
        kw.setdefault("live_tools", self.fake.tools())
        kw.setdefault("session_id", SESSION_ID)
        kw.setdefault("now", NOW)
        if mode is not None:
            kw["mode"] = mode
        return session.prepare_run(self.manifest, workspace=self.ws, **kw)

    def write_calls(self) -> list[dict]:
        return [c for c in self.fake.calls if c["op"] in WRITE_OPS]

    def items(self) -> dict:
        return {i["key"]: i for i in json.loads(self.fake.dumps())}


def fake_adapters(tmp_path: Path) -> Path:
    adapters = tmp_path / "adapters"
    adapters.mkdir(exist_ok=True)
    (adapters / "fake.yaml").write_text(yaml.safe_dump(ft.fake_profile(), sort_keys=False), encoding="utf-8")
    return adapters


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Never touch the real guard state, never bind to the session running these tests."""
    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(session, "ADAPTERS_DIR", fake_adapters(tmp_path))
    monkeypatch.setitem(session.NORMALIZATION, ("fake", "mcp"), FAKE_MAP)


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path)


def node(key: str) -> str:
    return f"tracker:{SCOPE}/{key}"


def analyzed(h: Harness, run=None):
    run = run or h.prepare()
    items = session.collect(run, h.execute)
    return run, items, session.analyze(run, items)


def cluster_of(analysis: dict, key: str) -> dict:
    for c in analysis["clusters"]["clusters"]:
        if node(key) in {i["id"] for i in c["items"]}:
            return c
    raise AssertionError(f"item {key} is in no cluster")


# ---- prepare_run ------------------------------------------------------------------------------------


def test_read_only_is_the_default_and_starts_no_write_run(h):
    run = h.prepare()
    assert run.mode == "read-only" and run.transport == "mcp" and run.profile["name"] == "fake"
    live = guard.load_active_run(h.sd)  # an MCP run has a guard run in read-only mode too: it only denies
    assert live["mode"] == "read-only" and live["run_id"] == run.run_id
    assert runlock.holder(SCOPE, state_dir=h.sd) is None
    assert run.steps[:3] == ["load-manifest", "pick-transport", "self-check"]
    assert "preflight" not in run.steps


def test_mode_cannot_be_changed_after_prepare(h):
    run = h.prepare()
    with pytest.raises(Exception):
        run.mode = "write"
    assert run.mode == "read-only"


def test_unknown_mode_is_refused(h):
    with pytest.raises(ValueError, match="mode"):
        h.prepare(mode="admin")


def test_profile_file_comes_from_the_manifest_profile_name(h, monkeypatch, tmp_path):
    empty = tmp_path / "no-adapters"
    empty.mkdir()
    monkeypatch.setattr(session, "ADAPTERS_DIR", empty)
    with pytest.raises(session.SessionError, match="fake"):
        h.prepare()


def test_no_transport_refuses_naming_the_server(h):
    with pytest.raises(session.SessionError, match="fake"):
        h.prepare(connected_servers=())


def test_write_mode_starts_a_guard_run_and_takes_the_lock(h):
    run = h.prepare(mode="write")
    try:
        live = guard.load_active_run(h.sd)
        assert live is not None and live["run_id"] == run.run_id and live["session_id"] == SESSION_ID
        assert runlock.is_fresh(SCOPE, run.run_id, state_dir=h.sd)
        assert run.steps[:4] == ["load-manifest", "pick-transport", "self-check", "preflight"]
    finally:
        session.finish(run)


def _assert_clean_refusal(h, rule, **kw):
    with pytest.raises(session.SessionError) as err:
        h.prepare(mode="write", **kw)
    assert err.value.rule == rule
    assert guard.load_active_run(h.sd) is None  # the refused run left no marker behind
    assert runlock.holder(SCOPE, state_dir=h.sd) is None
    return err.value


def test_write_mode_refuses_when_the_self_check_was_skipped(h):
    _assert_clean_refusal(h, "self-check-failed", live_tools=None)


def test_write_mode_refuses_when_the_self_check_fails(h):
    h.fake.add_tool("archive_everything")
    err = _assert_clean_refusal(h, "self-check-failed")
    assert "archive_everything" in str(err)


def test_write_mode_refuses_without_a_guard_marker(h, monkeypatch):
    monkeypatch.setattr(guard, "start_run", lambda *a, **k: {"run_id": "ghost"})  # the marker never lands
    _assert_clean_refusal(h, "no-guard-marker")


def test_write_mode_refuses_while_another_run_holds_the_lock(h):
    runlock.acquire(SCOPE, "someone-else", state_dir=h.sd)
    with pytest.raises(session.SessionError) as err:
        h.prepare(mode="write")
    assert err.value.rule == "lock-not-fresh"
    assert guard.load_active_run(h.sd) is None


def test_write_mode_refuses_a_stale_lock(h, monkeypatch):
    monkeypatch.setattr(runlock, "is_fresh", lambda *a, **k: False)
    _assert_clean_refusal(h, "lock-not-fresh")


def test_read_only_self_check_failure_is_a_warning_not_a_refusal(h):
    h.fake.add_tool("archive_everything")
    run = h.prepare()
    assert run.self_check_ok is False and any("archive_everything" in w for w in run.warnings)


# ---- collect ------------------------------------------------------------------------------------------


def test_collect_pages_through_the_profile_and_normalizes(h):
    run = h.prepare()
    items = session.collect(run, h.execute)
    assert len(items) == 60
    lists = [c for c in h.fake.calls if c["op"] == "list_items"]
    assert [c["args"]["cursor"] for c in lists] == [None, "20", "40"]  # page size 20 from the profile
    by_key = {i["id"]: i for i in items}
    ten = by_key["10"]
    assert ten["scope"] == SCOPE and ten["node_id"] == node("10")
    assert (ten["kind"], ten["title"], ten["parent"], ten["mirror_of"]) == ("item", "Export: define formats", "3", None)
    assert ten["activity"] == "2026-11-20T10:00:00+00:00" and ten["version"] == 1
    assert by_key["40"]["mirror_of"] == "20"
    assert h.write_calls() == []


def test_collect_first_page_sends_no_null_cursor(h):
    calls = []

    def spy(call):
        calls.append(call)
        return h.execute(call)

    session.collect(h.prepare(), spy)
    assert "cursor" not in calls[0]["args"]  # a null placeholder would be refused by the guard


def test_collect_stops_at_the_page_budget_and_says_so(tmp_path):
    h = Harness(tmp_path, budget={"max_items": 500, "max_pages": 1})
    run = h.prepare()
    items = session.collect(run, h.execute)
    assert [c["op"] for c in h.fake.calls].count("list_items") == 1
    assert run.state["collect"]["truncated"] is True
    assert any("budget" in w for w in run.warnings)
    keys = {i["id"] for i in items}
    assert all(i["parent"] in keys for i in items if i["parent"])  # missing parents were read one by one


def test_collect_stops_at_the_item_budget(tmp_path):
    h = Harness(tmp_path, budget={"max_items": 25, "max_pages": 20})
    run = h.prepare()
    items = session.collect(run, h.execute)
    assert len(items) <= 25 and run.state["collect"]["truncated"] is True


def test_collect_in_read_only_mode_renders_reads_only(h):
    seen = []

    def spy(call):
        seen.append(call["op"])
        return h.execute(call)

    session.collect(h.prepare(), spy)
    assert set(seen) <= {"list_items", "get_item"}


# ---- normalization against the recorded stubs ---------------------------------------------------------


import test_profile_github as tg  # noqa: E402
import test_profile_kaneo as tk  # noqa: E402
import test_profile_linear as tl  # noqa: E402


def test_normalize_github_mcp_reply():
    wire = tg.GitHubMcpWire()
    raw = wire.send({"tool": "issue_read", "args": {"method": "get", "owner": tg.OWNER, "repo": tg.REPO,
                                                    "issue_number": 10}})
    item = session.normalize_item("github", "mcp", raw)
    assert item["id"] == "10" and item["title"] == "Export: define formats" and item["description"] == "CSV and JSON."
    assert item["parent"] == "3" and item["labels"] == [] and item["kind"] == "item"
    assert item["activity"] == raw["updated_at"] and item["version"] == raw["updated_at"]
    assert item["comments"] == [] and item["links"] == [] and item["mirror_of"] is None


def test_normalize_github_gh_reply_parses_stdout_and_label_objects():
    wire = tg.GitHubGhWire()
    raw = wire.run(["gh", "issue", "view", "59", "--repo", tg.SCOPE, "--json", tg.GH_FIELDS])
    item = session.normalize_item("github", "gh", raw)
    assert item["id"] == "59" and item["labels"] == ["needs-triage", "status:blocked"] and item["parent"] == "1"
    assert item["activity"] == json.loads(raw)["updatedAt"]


def test_normalize_github_epic_kind_comes_from_the_vocabulary_labels():
    raw = {"number": 3, "title": "Export pipeline", "body": "x", "labels": [{"name": "type:epic"}],
           "updated_at": "2026-11-20T10:00:00Z"}
    assert session.normalize_item("github", "mcp", raw, epic_labels=("type:epic",))["kind"] == "epic"
    assert session.normalize_item("github", "mcp", raw)["kind"] == "item"


def test_normalize_linear_reply_with_links():
    store = tg.Store()
    store.rows[10]["links"] = [{"target": "20", "kind": "relates"}]
    raw = tl.LinearWire(store).send({"tool": "RetrieveEntities", "args": {"entityType": "Issue", "id": "ENG-10"}})
    item = session.normalize_item("linear", "mcp", raw)
    assert item["id"] == "ENG-10" and item["parent"] == "ENG-3" and item["description"] == "CSV and JSON."
    assert item["links"] == [{"target": "ENG-20", "kind": "relates"}]


def test_normalize_kaneo_task_has_no_activity_and_a_version_from_its_fields():
    fake = tk.FakeKaneo([tk.make_task(1, labels=["epic"])])
    raw = fake.call("get_task", {"taskId": tk.tid(1)})
    item = session.normalize_item("kaneo", "mcp", raw, epic_labels=("epic",))
    assert item["id"] == tk.tid(1) and item["kind"] == "epic" and item["labels"] == ["epic"]
    assert item["activity"] is None  # a Kaneo task has createdAt only: freshness is unverified, never guessed
    assert len(item["version"]) == 64  # a digest of title, description, status and columnId


def test_normalize_list_replies_per_profile():
    mcp_list = tg.GitHubMcpWire().send({"tool": "list_issues", "args": {"owner": tg.OWNER, "repo": tg.REPO, "perPage": 100}})
    gh_list = tg.GitHubGhWire().run(["gh", "issue", "list", "--repo", tg.SCOPE, "--json", tg.GH_FIELDS, "--limit", "100"])
    lin_list = tl.LinearWire().send({"tool": "ListIssues", "args": {"limit": 50}})
    assert len(session.normalize_list("github", "mcp", mcp_list)) == 60
    assert len(session.normalize_list("github", "gh", gh_list)) == 58  # gh lists open issues only
    assert len(session.normalize_list("linear", "mcp", lin_list)) == 50


@pytest.mark.parametrize("raw", [{"identifier": "ENG-1", "title": "x"}, {"number": 1}, "not json", 7])
def test_unknown_reply_shape_fails_loudly_naming_the_profile(raw):
    with pytest.raises(session.NormalizationError, match="github"):
        session.normalize_item("github", "mcp", raw)


def test_unknown_profile_has_no_mapping():
    with pytest.raises(session.NormalizationError, match="nope"):
        session.normalize_item("nope", "mcp", {"id": "1", "title": "t"})


def test_collect_github_mcp_stub_with_cursor_paging(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "ADAPTERS_DIR", GROOM_DIR / "adapters")
    doc = json.loads(ft.FIXTURE.read_text(encoding="utf-8"))
    extra = [dict(doc["items"][20], key=str(100 + n), parent=None) for n in range(70)]
    store = tg.Store({"items": doc["items"] + extra})
    wire = tg.GitHubMcpWire(store)
    h = Harness(tmp_path, tracker={"profile": "github", "server": "github", "scope": tg.SCOPE, "transports": ["mcp"]},
                segments=[{"id": "repo", "name": "Repo", "match": {"repos": [tg.REPO]}}])
    run = session.prepare_run(h.manifest, workspace=h.ws, state_dir=h.sd, connected_servers=("github",),
                              live_tools=wire.tools())
    items = session.collect(run, lambda call: wire.send(call))
    assert len(items) == 130
    lists = [a for t, a in wire.requests if t == "list_issues"]
    assert len(lists) == 2 and "after" not in lists[0] and lists[1]["after"] == "c100"
    assert {i["scope"] for i in items} == {tg.SCOPE}
    assert all(t in ("list_issues", "issue_read") for t, _ in wire.requests)


def test_collect_github_gh_stub_with_limit_paging(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "ADAPTERS_DIR", GROOM_DIR / "adapters")
    monkeypatch.setattr(session, "GH_FIELDS", tg.GH_FIELDS)  # the stub knows no `assignees` field
    doc = json.loads(ft.FIXTURE.read_text(encoding="utf-8"))
    extra = [dict(doc["items"][20], key=str(100 + n), parent=None) for n in range(70)]
    wire = tg.GitHubGhWire(tg.Store({"items": doc["items"] + extra}))
    h = Harness(tmp_path, tracker={"profile": "github", "scope": tg.SCOPE, "transports": ["gh"]})
    run = session.prepare_run(h.manifest, workspace=h.ws, state_dir=h.sd, gh_ready_fn=lambda: True,
                              live_tools=[])
    assert run.transport == "gh"
    items = session.collect(run, lambda call: wire.send(call))
    lists = [r for r in wire.requests if r[2] == "list"]
    assert [r[r.index("--limit") + 1] for r in lists] == ["100", "200"]
    assert len(items) == len({i["id"] for i in items}) and len(items) >= 128  # open issues, plus parents read


def test_collect_linear_stub_with_offset_paging(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "ADAPTERS_DIR", GROOM_DIR / "adapters")
    wire = tl.LinearWire()
    h = Harness(tmp_path, tracker={"profile": "linear", "server": "linear", "scope": "example-team"})
    run = session.prepare_run(h.manifest, workspace=h.ws, state_dir=h.sd, connected_servers=("linear",),
                              live_tools=wire.tools())
    items = session.collect(run, lambda call: wire.send(call))
    lists = [a for t, a in wire.requests if t == "ListIssues"]
    assert len(lists) == 2 and "skip" not in lists[0] and str(lists[1]["skip"]) == "50"
    assert len(items) == 60 and items[0]["node_id"].startswith("tracker:example-team/ENG-")


# ---- analyze ------------------------------------------------------------------------------------------


def test_analyze_builds_a_valid_snapshot_with_structure_and_docs(h):
    run, items, analysis = analyzed(h)
    snap = analysis["snapshot"]
    by_id = {n["id"]: n for n in snap["nodes"]}
    assert by_id["org:example-org"]["kind"] == "org"
    assert by_id["segment:backlog"]["parent"] == "org:example-org"
    assert by_id[node("1")]["parent"] == "segment:backlog"  # a top-level tracker node hangs under its segment
    assert by_id[node("10")]["parent"] == node("3")
    assert by_id[node("40")]["mirror_of"] == node("20") and by_id[node("40")]["editable"] is False
    docs = {n["id"]: n for n in snap["nodes"] if n["kind"] == "doc"}
    assert set(docs) == {"doc:org/ideas/export.md", "doc:org/docs/strategy.md"}
    assert docs["doc:org/ideas/export.md"]["title"] == "Faster export" and docs["doc:org/ideas/export.md"]["editable"] is False
    assert docs["doc:org/docs/strategy.md"]["title"] == "Strategy"
    assert {(e["from"], e["to"]) for e in snap["edges"]} == {
        ("doc:org/ideas/export.md", node("3")), ("doc:org/docs/strategy.md", node("4"))}  # no guessing from "5" or "#6"
    assert snapshot.build_snapshot([n for n in snap["nodes"] if n["kind"] != "doc"], []) is not None
    assert "analyze" in run.steps


def test_analyze_flags_and_clusters(h):
    _, _, analysis = analyzed(h)
    flags = {n["id"]: {f["name"] for f in n["flags"]} for n in analysis["snapshot"]["nodes"]}
    assert "duplicate-candidate" in flags[node("24")]
    assert "stale" in flags[node("30")]
    assert flags[node("40")] == set()  # a paired mirror gets no flags
    clusters = analysis["clusters"]
    assert clusters["status"] == "ok" and clusters["clusters"]
    homes = [i["id"] for c in clusters["clusters"] for i in c["items"]] + [q["id"] for q in clusters["queue"]]
    assert len(homes) == len(set(homes))


def test_analyze_drops_proposals_already_in_place(h):
    run, items, analysis = analyzed(h)
    dup = cluster_of(analysis, "20")
    body = next(p["after"] for p in dup["proposals"] if p["item"] == node("20"))
    h.fake.inject_edit("20", comments=[{"body": body, "at": NOW}])
    _, _, again = analyzed(h, run)
    assert not [p for p in cluster_of(again, "20")["proposals"] if p["item"] == node("20")]


def test_analyze_fails_naming_the_item_on_a_secret(h):
    h.fake.inject_edit("35", description=f"token {SECRET}")
    run = h.prepare()
    items = session.collect(run, h.execute)
    with pytest.raises(Exception) as err:
        session.analyze(run, items)
    assert node("35") in str(err.value) and SECRET not in str(err.value)


def test_analyze_fails_naming_the_item_on_a_secret_in_a_comment(h):
    """INV-9: comment bodies reach the saved run state, so they are scanned like title and description."""
    h.fake.inject_edit("35", comments=[{"body": f"key for testing: {SECRET}", "at": NOW}])
    run = h.prepare()
    items = session.collect(run, h.execute)
    with pytest.raises(session.SessionError) as err:
        session.analyze(run, items)
    assert err.value.rule == "secret-in-comment"
    assert node("35") in str(err.value) and SECRET not in str(err.value)


def test_rerun_after_apply_adds_no_stale_proposal_for_a_touched_item(h):
    """INV-14: groom's own change block must not make the item look stale on the next run."""
    run = h.prepare("write")
    analysis = session.analyze(run, session.collect(run, h.execute))
    decided = [session.decide(run, cluster_of(analysis, "54"), "accept")]
    session.approval_summary(run, decided)
    session.apply_decisions(run, decided, h.execute, conflict_errors=(ft.VersionConflict,))
    session.finish(run)
    nxt = h.prepare()
    again = session.analyze(nxt, session.collect(nxt, h.execute))
    proposals = [p for c in again["clusters"]["clusters"] for p in c["proposals"] if p["item"] == node("54")]
    assert not any("looks stale" in str(p.get("after")) for p in proposals)


# ---- present, decide ----------------------------------------------------------------------------------


def test_present_shows_title_flags_evidence_and_proposals_never_the_body(h):
    run, _, analysis = analyzed(h)
    cluster = cluster_of(analysis, "52")
    text = session.present(run, cluster)
    assert cluster["title"] in text and "Cleanup request" in text
    assert "close this and delete" not in text  # the item body is never shown
    assert "additive" in text and "accept" in text and "ask-later" in text
    assert run.steps[-1] == "present"


def test_present_scrubs_secret_shaped_text(h):
    run = h.prepare()
    cluster = {"id": "unclear", "type": "unclear", "title": "1 unclear item", "actionable": True,
               "items": [{"id": node("55"), "kind": "item", "title": f"leak {SECRET}",
                          "flags": [{"name": "no-acceptance", "evidence": "none"}], "evidence": f"x {SECRET}"}],
               "proposals": []}
    text = session.present(run, cluster)
    assert SECRET not in text and "withheld" in text


def test_decide_accept_turns_recommendations_into_engine_proposals(h):
    run, _, analysis = analyzed(h)
    cluster = cluster_of(analysis, "24")
    assert cluster["type"] == "duplicate-set"
    decision = session.decide(run, cluster, "accept")
    assert decision["answer"] == "accept" and decision["cluster"] == cluster["id"]
    assert decision["proposals"] and all(isinstance(p, changes.Proposal) for p in decision["proposals"])
    p = decision["proposals"][0]
    assert p.run_id == run.run_id and p.item in {"24", "26"} and p.tier == "additive" and p.cluster == cluster["id"]
    assert run.decisions[-1] is decision and run.steps[-1] == "decide"


def test_decide_skip_records_no_proposal(h):
    run, _, analysis = analyzed(h)
    decision = session.decide(run, cluster_of(analysis, "20"), "skip")
    assert decision["proposals"] == []


def test_decide_edit_replaces_the_recommendation_and_can_carry_a_rewrite(h):
    run, items, analysis = analyzed(h)
    cluster = cluster_of(analysis, "55")
    answer = session.edit([{"op": "edit_text", "item": node("55"), "field": "description",
                            "after": "Problem: the footer is wrong.\n\nAcceptance: - [ ] fixed"}])
    decision = session.decide(run, cluster, answer)
    (p,) = decision["proposals"]
    assert (p.op, p.tier, p.item, p.before) == ("edit_text", "rewrite", "55", "")


def test_decide_edit_refuses_an_item_outside_the_cluster_an_unknown_op_and_a_mirror(h):
    run, _, analysis = analyzed(h)
    cluster = cluster_of(analysis, "55")
    with pytest.raises(session.SessionError) as err:
        session.decide(run, cluster, session.edit([{"op": "comment", "item": node("10"), "field": "comment",
                                                    "after": "x"}]))
    assert err.value.rule == "outside-cluster"
    with pytest.raises(session.SessionError) as err:
        session.decide(run, cluster, session.edit([{"op": "close", "item": node("55"), "field": "state",
                                                    "after": "closed"}]))
    assert err.value.rule == "unknown-op"
    (mirror_pairs,) = analysis["clusters"]["informational"]
    with pytest.raises(session.SessionError) as err:
        session.decide(run, mirror_pairs, session.edit([{"op": "comment", "item": node("40"), "field": "comment",
                                                         "after": "x"}]))
    assert err.value.rule == "read-only-node"
    assert run.decisions == []


def test_a_second_answer_on_a_cluster_replaces_the_first(h):
    run, _, analysis = analyzed(h)
    cluster = cluster_of(analysis, "24")
    first = session.decide(run, cluster, "accept")
    assert first["proposals"]
    session.decide(run, cluster, "skip")
    assert [(d["cluster"], d["answer"]) for d in run.decisions] == [(cluster["id"], "skip")]
    assert "Additive batch (0 change(s)" in session.approval_summary(run, run.decisions)


def test_decide_rejects_an_unknown_answer(h):
    run, _, analysis = analyzed(h)
    with pytest.raises(ValueError):
        session.decide(run, cluster_of(analysis, "20"), "close them all")


def test_ask_later_marker_round_trip(h):
    run, _, analysis = analyzed(h)
    cluster = cluster_of(analysis, "55")
    decision = session.decide(run, cluster, "ask-later")
    bodies = {p.item: p.after for p in decision["proposals"]}
    assert bodies and all(p.tier == "additive" and p.op == "comment" for p in decision["proposals"])
    assert all(b.startswith(session.ASK_LATER_HEADER) and run.run_id in b for b in bodies.values())
    for key, body in bodies.items():  # as if the batch was applied
        h.fake.inject_edit(key, comments=h.items()[key]["comments"] + [{"body": body, "at": NOW}])
    _, _, again = analyzed(h, run)
    deferred = {d["id"] for d in again["clusters"]["deferred"]}
    assert {node(k) for k in bodies} <= deferred
    placed = {i["id"] for c in again["clusters"]["clusters"] for i in c["items"]}
    assert not placed & deferred


def test_marker_text_elsewhere_in_a_comment_does_not_defer(h):
    h.fake.inject_edit("55", comments=[{"body": "quote: " + session.ASK_LATER_HEADER + "\nrun: x", "at": NOW}])
    _, _, analysis = analyzed(h)
    assert node("55") not in {d["id"] for d in analysis["clusters"]["deferred"]}


# ---- apply_decisions ----------------------------------------------------------------------------------


def test_apply_decisions_refuses_in_read_only_mode_with_zero_writes(h):
    run, _, analysis = analyzed(h)
    decisions = [session.decide(run, c, "accept") for c in analysis["clusters"]["clusters"]]
    session.approval_summary(run, decisions)
    with pytest.raises(session.ReadOnlyError):
        session.apply_decisions(run, decisions, h.execute)
    assert h.write_calls() == []


def test_apply_decisions_needs_the_tier_summary_first(h):
    run = h.prepare(mode="write")
    try:
        items = session.collect(run, h.execute)
        analysis = session.analyze(run, items)
        decisions = [session.decide(run, cluster_of(analysis, "20"), "accept")]
        with pytest.raises(session.SessionError, match="summary"):
            session.apply_decisions(run, decisions, h.execute)
        assert h.write_calls() == []
    finally:
        session.finish(run)


def test_apply_decisions_rechecks_the_marker(h):
    run = h.prepare(mode="write")
    items = session.collect(run, h.execute)
    analysis = session.analyze(run, items)
    decisions = [session.decide(run, cluster_of(analysis, "20"), "accept")]
    session.approval_summary(run, decisions)
    guard.finish_run(run.run_id, state_dir=h.sd)  # the marker is gone before apply
    with pytest.raises(session.SessionError) as err:
        session.apply_decisions(run, decisions, h.execute)
    assert err.value.rule == "no-guard-marker" and h.write_calls() == []
    session.finish(run)


def test_approval_summary_groups_by_tier(h):
    run, _, analysis = analyzed(h)
    decisions = [session.decide(run, cluster_of(analysis, "20"), "accept"),
                 session.decide(run, cluster_of(analysis, "55"), session.edit([
                     {"op": "edit_text", "item": node("55"), "field": "title", "after": "Footer typo fixed"}]))]
    text = session.approval_summary(run, decisions)
    assert "Additive batch" in text and "Rewrite" in text and "- Stuff" in text and "+ Footer typo fixed" in text
    assert run.steps[-1] == "approve"


# ---- publish, finish ----------------------------------------------------------------------------------


def test_publish_writes_the_snapshot_where_the_atlas_adapter_reads_it(h):
    run, _, analysis = analyzed(h)
    path = session.publish(run, analysis["snapshot"])
    assert path == h.ws / ".agents" / "groom" / "snapshot.json"
    assert path.read_text(encoding="utf-8") == snapshot.dumps(analysis["snapshot"])


def test_published_snapshot_projects_through_the_atlas_adapter(h):
    atlas = GROOM_DIR.parent / "atlas" / "scripts"
    sys.path.insert(0, str(atlas))
    import atlas_ir  # noqa: PLC0415
    from adapters.groom_adapter import GroomAdapter  # noqa: PLC0415

    run, _, analysis = analyzed(h)
    session.publish(run, analysis["snapshot"])
    adapter = GroomAdapter()
    assert adapter.discover(h.ws, {}).available
    frag = adapter.project(h.ws, None, {})
    ir = {"schema_version": atlas_ir.SCHEMA_VERSION, "workspace": {"name": "backlog"}, **frag}
    assert atlas_ir.validate_ir(ir) == []
    doc = next(n for n in frag["nodes"] if n["id"] == "doc:org/ideas/export.md")
    assert {"path": "ideas/export.md"} in doc["provenance"]  # doc:<repo>/<path>: the path is repo-relative
    assert {e["relation"] for e in frag["edges"]} == {"governs"}


def test_publish_refuses_an_invalid_snapshot_and_keeps_the_old_file(h):
    run, _, analysis = analyzed(h)
    path = session.publish(run, analysis["snapshot"])
    before = path.read_bytes()
    bad = json.loads(json.dumps(analysis["snapshot"]))
    next(n for n in bad["nodes"] if n["id"] == node("40"))["editable"] = True  # a mirror claiming to be editable
    with pytest.raises(session.SessionError, match="invalid"):
        session.publish(run, bad)
    assert path.read_bytes() == before


def test_publish_is_atomic(h, monkeypatch):
    run, _, analysis = analyzed(h)
    path = session.publish(run, analysis["snapshot"])
    before = path.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(snapshot.os, "replace", boom)
    changed = json.loads(json.dumps(analysis["snapshot"]))
    changed["nodes"][0]["title"] = "changed"
    with pytest.raises(OSError):
        session.publish(run, changed)
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["snapshot.json"]


def test_finish_releases_lock_and_marker_and_is_idempotent(h):
    run = h.prepare(mode="write")
    session.finish(run)
    session.finish(run)
    assert guard.load_active_run(h.sd) is None and runlock.holder(SCOPE, state_dir=h.sd) is None
    assert run.steps[-1] == "finish"
    session.finish(h.prepare(mode="write"))  # the next write run can start


# ---- triage handoff -------------------------------------------------------------------------------------


def test_triage_handoff_is_one_item_text(h):
    run, _, _ = analyzed(h)
    text = session.triage_handoff(run, node("55"))
    assert node("55") in text and "Stuff" in text and "triage" in text
    assert "swe-" not in text


def test_triage_handoff_refuses_several_items_and_offers_a_queue(h):
    run, _, _ = analyzed(h)
    many = [node(str(k)) for k in range(10, 15)]
    with pytest.raises(session.TriageRefused) as err:
        session.triage_handoff(run, many)
    assert err.value.queue == many and "one item" in str(err.value)
    assert session.triage_handoff(run, [node("55")])  # a list of exactly one is fine


def test_triage_handoff_refuses_an_unknown_item(h):
    run, _, _ = analyzed(h)
    with pytest.raises(session.SessionError):
        session.triage_handoff(run, node("999"))


# ---- review fixes: state, comments, closed items, own activity -----------------------------------------


def test_normalize_reads_the_state_per_profile():
    mcp_raw = tg.GitHubMcpWire().send({"tool": "issue_read", "args": {"method": "get", "owner": tg.OWNER,
                                                                      "repo": tg.REPO, "issue_number": 50}})
    gh_raw = tg.GitHubGhWire().run(["gh", "issue", "view", "50", "--repo", tg.SCOPE, "--json", tg.GH_FIELDS])
    lin_raw = tl.LinearWire().send({"tool": "RetrieveEntities", "args": {"entityType": "Issue", "id": "ENG-50"}})
    kaneo_raw = tk.FakeKaneo([tk.make_task(1, state="closed")]).call("get_task", {"taskId": tk.tid(1)})
    assert session.normalize_item("github", "mcp", mcp_raw)["state"] == "closed"
    assert session.normalize_item("github", "gh", gh_raw)["state"] == "closed"  # gh says CLOSED
    assert session.normalize_item("linear", "mcp", lin_raw)["state"] == "closed"
    assert session.normalize_item("kaneo", "mcp", kaneo_raw)["state"] is None  # closed is the column's `isFinal`
    open_raw = tg.GitHubMcpWire().send({"tool": "issue_read", "args": {"method": "get", "owner": tg.OWNER,
                                                                       "repo": tg.REPO, "issue_number": 10}})
    assert session.normalize_item("github", "mcp", open_raw)["state"] == "open"
    assert session.normalize_item("github", "mcp", {"number": 1, "title": "t"})["state"] is None  # unknown


def test_normalize_keeps_missing_comments_and_labels_as_none():
    raw = {"number": 1, "title": "t", "updated_at": "2026-11-20T10:00:00Z"}
    item = session.normalize_item("github", "mcp", raw)
    assert item["comments"] is None and item["labels"] is None
    kaneo = tk.FakeKaneo([tk.make_task(1)]).call("get_task", {"taskId": tk.tid(1)})
    assert session.normalize_item("kaneo", "mcp", kaneo)["comments"] is None  # the profile cannot read them


def test_normalize_comment_author_and_time():
    raw = {"number": 1, "title": "t", "comments": [
        {"body": "a", "author": {"login": "groom-bot"}, "createdAt": "2026-11-20T10:00:00Z"},
        {"body": "b", "user": {"login": "someone"}, "created_at": "2026-11-21T10:00:00Z"},
        {"body": "c"}]}
    assert session.normalize_item("github", "gh", raw)["comments"] == [
        {"body": "a", "author": "groom-bot", "at": "2026-11-20T10:00:00Z"},
        {"body": "b", "author": "someone", "at": "2026-11-21T10:00:00Z"},
        {"body": "c", "author": None, "at": None}]


def test_own_activity_ignores_groom_comments_only():
    block = changelog.render_block("r", "1", [{"proposal": "p-1", "run_id": "r", "item": "1", "op": "comment",
                                               "field": "comments", "before": None, "after": "Groom: stale?",
                                               "tier": "additive", "decision_id": "d", "at": "t"}])
    at = "2026-12-01T12:00:00+00:00"
    ours = [{"body": "Groom: stale?", "at": at}, {"body": block, "at": at}]
    assert session.own_activity(ours, at) is None
    human = [{"body": "Still needed.", "at": "2026-11-01T00:00:00+00:00"}]
    assert session.own_activity(human + ours, at) == "2026-11-01T00:00:00+00:00"
    assert session.own_activity(ours, "2026-12-02T00:00:00+00:00") == "2026-12-02T00:00:00+00:00"  # later edit
    assert session.own_activity([{"body": block, "at": None}], at) == at  # no time: cannot tell, stands


def test_closed_items_are_kept_but_never_groomed(h):
    """Fixture items 50 and 51 are closed (51 is also stale): in the snapshot, nowhere else."""
    run, items, analysis = analyzed(h)
    closed = {node("50"), node("51")}
    assert set(analysis["closed"]) == closed
    snap = {n["id"]: n for n in analysis["snapshot"]["nodes"]}
    assert closed <= set(snap) and all(snap[c]["flags"] == [] for c in closed)
    assert all(analysis["flags"].get(c, []) == [] for c in closed)
    built = analysis["clusters"]
    placed = {i["id"] for c in built["clusters"] + built["informational"] for i in c["items"]}
    placed |= {q["id"] for q in built["queue"]} | {d["id"] for d in built["deferred"]}
    assert not closed & placed
    assert not {p["item"] for c in built["clusters"] for p in c["proposals"]} & closed
    assert not {x for pair in analysis["pairs"] for x in (pair["a"], pair["b"])} & closed
    assert not [w for w in run.warnings if "readable state" in w]
    assert {i for i, n in snap.items() if n.get("closed")} == closed  # the status site can tell them apart
    assert all(n.get("closed") is True for i, n in snap.items() if i in closed)


def test_items_with_no_state_are_open_with_a_warning(h, monkeypatch):
    monkeypatch.setitem(session.NORMALIZATION, ("fake", "mcp"), {k: v for k, v in FAKE_MAP.items() if k != "state"})
    run, items, analysis = analyzed(h)
    assert analysis["closed"] == [] and any("readable state" in w for w in run.warnings)


def test_analyze_drops_comment_proposals_when_the_profile_reads_no_comments(h, monkeypatch):
    monkeypatch.setitem(session.NORMALIZATION, ("fake", "mcp"), dict(FAKE_MAP, comments=None))
    run, items, analysis = analyzed(h)
    assert not [p for c in analysis["clusters"]["clusters"] for p in c["proposals"] if p["op"] == "comment"]
    assert any("degrade to the local log" in w for w in run.warnings)


def test_a_list_reply_without_comments_keeps_the_proposals_for_the_engine_to_judge(h, monkeypatch):
    """A list reply may leave comment bodies out while get_item carries them: apply re-reads each item."""
    real = h.fake.execute

    def list_without_comments(call):
        reply = real(call)
        if call.get("op") == "list_items":
            reply = dict(reply, items=[{k: v for k, v in i.items() if k != "comments"} for i in reply["items"]])
        return reply

    monkeypatch.setattr(h.fake, "execute", list_without_comments)
    run, items, analysis = analyzed(h)
    assert all(i["comments"] is None for i in items)
    assert [p for c in analysis["clusters"]["clusters"] for p in c["proposals"] if p["op"] == "comment"]


def test_prepare_run_keeps_the_groom_author(h):
    first = h.prepare(groom_author="groom-bot")
    assert first.groom_author == "groom-bot"
    session.finish(first)
    assert h.prepare().groom_author is None


# ---- review fixes: block 7 to block 8 (S8), reconcile through the session (S1) --------------------------


def test_cluster_output_converts_and_applies_end_to_end(h):
    """build_clusters output (node ids, `comments` field) through changes.from_cluster into apply()."""
    run = h.prepare("write")
    try:
        items = session.collect(run, h.execute)
        analysis = session.analyze(run, items)
        cluster = next(c for c in analysis["clusters"]["clusters"] if c["type"] == "duplicate-set")
        by_node = {i["node_id"]: i for i in items}
        props = changes.from_cluster(cluster, run.run_id, lambda nid: by_node[nid]["id"],
                                     lambda key, fld: next(i for i in items if i["id"] == key).get(fld))
        assert props and {(p.op, p.field, p.tier, p.cluster) for p in props} == {
            ("comment", "comments", "additive", cluster["id"])}
        assert {p.item for p in props} == {by_node[p["item"]]["id"] for p in cluster["proposals"]}
        result = changes.apply(props, [changes.approve_batch(props, "d")], profile=run.profile,
                               transport=run.transport, execute=session._engine_execute(run, h.execute),
                               state_dir=h.sd, conflict_errors=(ft.VersionConflict,))
        assert {o["status"] for o in result.outcomes} == {"applied"}
        for p in props:
            assert p.after in [c["body"] for c in h.items()[p.item]["comments"]]
    finally:
        session.finish(run)


def test_apply_decisions_reconciles_an_earlier_run_of_the_scope(h):
    run_a = h.prepare("write")
    items = session.collect(run_a, h.execute)
    session.analyze(run_a, items)
    p = changes.Proposal.new(run_id=run_a.run_id, item="6", op="edit_text", field="title",
                             before=h.items()["6"]["title"], after="Groomed before the crash")
    def crash_after_write(call):
        out = h.execute(call)
        if call["op"] == "edit_text":
            raise KeyboardInterrupt  # the session dies between the write and its log line
        return out

    with pytest.raises(KeyboardInterrupt):
        changes.apply([p], [changes.approve_item(p, "d")], profile=run_a.profile, transport=run_a.transport,
                      execute=session._engine_execute(run_a, crash_after_write), state_dir=h.sd)
    session.finish(run_a)
    assert changelog.parse_blocks(h.items()["6"]["comments"]) == []
    run_b = h.prepare("write")
    try:
        analysis = session.analyze(run_b, session.collect(run_b, h.execute))
        session.approval_summary(run_b, [])
        session.apply_decisions(run_b, [], h.execute, conflict_errors=(ft.VersionConflict,))
        (got,) = run_b.state["reconcile"]
        assert [(o["id"], o["status"]) for o in got.outcomes] == [(p.id, "recorded")]
        (block,) = changelog.parse_blocks(h.items()["6"]["comments"])
        assert block["run_id"] == run_a.run_id and block["valid"]
        assert analysis["closed"] == [node("50"), node("51")]
    finally:
        session.finish(run_b)
