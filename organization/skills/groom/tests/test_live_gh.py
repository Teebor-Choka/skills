"""Live `gh` execution: `session.GhExecutor` and `guard.record_session_read` against a fake `gh`.

The fake is a Python script written as `gh` into a temp directory that goes first on PATH. It keeps its
issues in `store.json` beside itself (the messy fixture shaped as `gh --json` output), appends every
argv and the names of the environment it saw to `calls.jsonl`, and can be told to sleep, flood stdout,
print garbage or fail (`mode.json`). It finds those files from its own path, because the executor
scrubs the environment. No test runs a real `gh` or touches the network. `test_cli.py` reuses
`FakeGh` and `install_fake_gh`.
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

import changes  # noqa: E402
import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import session  # noqa: E402
import tracker_profile  # noqa: E402

OWNER, REPO = "example-owner", "example-repo"
SCOPE = f"{OWNER}/{REPO}"
NOW = "2026-12-01T12:00:00+00:00"
SESSION_ID = "s1"
LOGIN = "groom-bot"
FAKE_GH = r'''#!{python}
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, default):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def save(store):
    with open(os.path.join(HERE, "store.json"), "w", encoding="utf-8") as fh:
        json.dump(store, fh)


def flags(args):
    out, pos, i = {}, [], 0
    while i < len(args):
        if args[i].startswith("--"):
            out[args[i]] = args[i + 1] if i + 1 < len(args) else ""
            i += 2
        else:
            pos.append(args[i])
            i += 1
    return out, pos


argv = sys.argv[1:]
with open(os.path.join(HERE, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": argv, "env": sorted(os.environ),
                         "prompt": os.environ.get("GH_PROMPT_DISABLED")}) + "\n")
mode = load("mode.json", {})
if argv[:2] == ["auth", "status"]:
    sys.exit(0)
how = mode.get("behaviour")
if how == "sleep":
    time.sleep(30)
elif how == "big":
    sys.stdout.write("[" + " " * mode["size"] + "]")
    sys.exit(0)
elif how == "garbage":
    sys.stdout.write("this is not json at all\n")
    sys.exit(0)
elif how == "fail":
    sys.stderr.write("secret-ish failure text\n")
    sys.exit(1)
store = load("store.json", {})
if how == "fail-writes-after" and argv[:2] in (["issue", "comment"], ["issue", "edit"]):
    if store.get("writes", 0) >= mode["n"]:
        sys.stderr.write("HTTP 502\n")
        sys.exit(1)
    store["writes"] = store.get("writes", 0) + 1
if argv[:2] == ["api", "user"]:
    sys.stdout.write(store["login"] + "\n")
    sys.exit(0)
if argv[:1] != ["issue"] or len(argv) < 2:
    sys.stderr.write("unknown command\n")
    sys.exit(1)
verb = argv[1]
opts, pos = flags(argv[2:])
if opts.get("--repo") != store["scope"]:
    sys.stderr.write("could not resolve to a repository\n")
    sys.exit(1)
issues = store["issues"]


def view(issue, fields):
    return {f: issue[f] for f in fields.split(",")}


if verb == "list":
    rows = sorted((i for i in issues.values() if i["state"] == "OPEN"), key=lambda i: -i["number"])
    print(json.dumps([view(i, opts["--json"]) for i in rows[: int(opts["--limit"])]]))
    sys.exit(0)
issue = issues.get(pos[0]) if pos else None
if issue is None:
    sys.stderr.write("issue not found\n")
    sys.exit(1)
if verb == "view":
    print(json.dumps(view(issue, opts["--json"])))
    sys.exit(0)
if verb == "comment":
    issue["comments"].append({"body": opts["--body"], "author": {"login": store["login"]},
                              "createdAt": store["now"]})
elif verb == "edit" and "--add-label" in opts:
    if opts["--add-label"] not in [l["name"] for l in issue["labels"]]:
        issue["labels"].append({"name": opts["--add-label"]})
elif verb == "edit" and "--title" in opts and "--body" in opts and len(opts) == 3:
    issue["title"], issue["body"] = opts["--title"], opts["--body"]
elif verb == "edit" and "--parent" in opts and len(opts) == 2:
    issue["parent"] = {"number": int(opts["--parent"])}
else:
    sys.stderr.write("not simulated\n")
    sys.exit(1)
issue["updatedAt"] = store["now"]
save(store)
print("issue " + pos[0] + " updated")
'''


def gh_issue(item: dict) -> dict:
    return {
        "number": int(item["key"]), "title": item["title"], "body": item["description"],
        "state": item["state"].upper(), "labels": [{"name": n} for n in item["labels"]],
        "updatedAt": item["updated_at"], "parent": {"number": int(item["parent"])} if item["parent"] else None,
        "comments": [{"body": c["body"], "author": {"login": "someone"}, "createdAt": c.get("at")}
                     for c in item["comments"]],
        "assignees": [],
    }


class FakeGh:
    """The fake `gh` on disk: its store, its call log and its behaviour switch."""

    def __init__(self, bindir: Path):
        self.bindir = bindir

    def entries(self) -> list[dict]:
        path = self.bindir / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def calls(self) -> list[list[str]]:
        """Every argv except `auth status` (the readiness probe)."""
        return [e["argv"] for e in self.entries() if e["argv"][:2] != ["auth", "status"]]

    def verbs(self) -> list[str]:
        return [" ".join(a[:2]) for a in self.calls()]

    def store(self) -> dict:
        return json.loads((self.bindir / "store.json").read_text(encoding="utf-8"))

    def issue(self, number) -> dict:
        return self.store()["issues"][str(number)]

    def edit(self, number, **fields) -> None:
        store = self.store()
        store["issues"][str(number)].update(fields)
        (self.bindir / "store.json").write_text(json.dumps(store), encoding="utf-8")

    def behave(self, behaviour: str | None, **extra) -> None:
        (self.bindir / "mode.json").write_text(json.dumps(dict(extra, behaviour=behaviour)), encoding="utf-8")


def install_fake_gh(tmp_path: Path, monkeypatch, *, extra: int = 0, parents: dict | None = None) -> FakeGh:
    """Write the fake `gh` and its store, and put it first on PATH. `extra` adds open issues 100.. (for
    paging); `parents` overrides issue parents ({key: parent key})."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    exe = bindir / "gh"
    exe.write_text(FAKE_GH.replace("{python}", sys.executable), encoding="utf-8")
    exe.chmod(0o755)
    doc = json.loads(ft.FIXTURE.read_text(encoding="utf-8"))
    items = doc["items"] + [dict(doc["items"][20], key=str(100 + n), parent=None) for n in range(extra)]
    issues = {str(int(i["key"])): gh_issue(i) for i in items}
    for key, parent in (parents or {}).items():
        issues[str(key)]["parent"] = {"number": int(parent)} if parent else None
    store = {"scope": SCOPE, "login": LOGIN, "now": NOW, "issues": issues}
    (bindir / "store.json").write_text(json.dumps(store), encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return FakeGh(bindir)


def write_manifest(root: Path, **changes_) -> Path:
    doc = {
        "org": "example-org",
        "tracker": {"profile": "github", "server": "github", "scope": SCOPE, "transports": ["gh"]},
        "repos": {"roots": ["./repo"]},
        "segments": [{"id": "repo", "name": "Repo", "match": {"repos": [REPO]}}],
        "budget": {"max_items": 500, "max_pages": 20},
    }
    doc.update(changes_)
    (root / "repo").mkdir(parents=True, exist_ok=True)
    path = root / "groom.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Real adapters, a temp state dir, no session binding from the environment running the tests."""
    monkeypatch.setenv("GROOM_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture
def gh(tmp_path, monkeypatch):
    return install_fake_gh(tmp_path, monkeypatch)


def prepare(tmp_path, mode="read-only", **manifest):
    path = write_manifest(tmp_path / "org", **manifest)
    ws = tmp_path / "workspace"
    ws.mkdir(exist_ok=True)
    return session.prepare_run(path, mode=mode, workspace=ws, gh_ready_fn=session.gh_ready, live_tools=[],
                               session_id=SESSION_ID, now=NOW)


def render(run, op, **values):
    return tracker_profile.render_call(run.profile, "gh", op, owner=OWNER, repo=REPO, fields=session.GH_FIELDS,
                                       **values)


def read_set():
    run = guard.load_active_run()
    return run["read_set"] if run else {}


@pytest.fixture
def write_run(tmp_path, gh):
    run = prepare(tmp_path, "write")
    yield run
    session.finish(run)


# ---- reads -----------------------------------------------------------------------------------------


def test_read_only_collect_pages_through_gh_with_two_list_calls(tmp_path, monkeypatch):
    gh = install_fake_gh(tmp_path, monkeypatch, extra=70)
    run = prepare(tmp_path)
    items = session.collect(run, session.GhExecutor(run))
    lists = [a for a in gh.calls() if a[:2] == ["issue", "list"]]
    assert [a[a.index("--limit") + 1] for a in lists] == ["100", "200"]
    assert {a[a.index("--repo") + 1] for a in gh.calls()} == {SCOPE}
    assert set(gh.verbs()) <= {"issue list", "issue view"}
    assert len(items) == len({i["id"] for i in items}) and len(items) >= 128
    assert guard.load_active_run() is None  # read-only: no guard run, nothing recorded


def test_collect_stops_at_the_page_budget_and_says_so(tmp_path, monkeypatch):
    gh = install_fake_gh(tmp_path, monkeypatch, extra=70)
    run = prepare(tmp_path, budget={"max_items": 500, "max_pages": 1})
    session.collect(run, session.GhExecutor(run))
    assert [a[:2] for a in gh.calls()].count(["issue", "list"]) == 1
    assert run.state["collect"]["truncated"] is True
    assert any("budget reached" in w for w in run.warnings)


def test_a_read_in_write_mode_is_recorded_with_source_session(write_run, gh):
    session.GhExecutor(write_run)(render(write_run, "get_item", item="24"))
    entry = read_set()[f"{SCOPE}#24"]
    assert entry["source"] == "session" and entry["at"]
    assert gh.calls()[-1][:3] == ["issue", "view", "24"]


def test_a_read_then_a_comment_is_allowed_and_reaches_gh(write_run, gh):
    ex = session.GhExecutor(write_run)
    ex(render(write_run, "get_item", item="24"))
    call = render(write_run, "comment", item="24", body="Groom: hello")
    assert guard.decide(call, write_run.profile, guard.load_active_run())["decision"] == "allow"
    out = ex(call)
    assert isinstance(out, str)  # a write form has no --json: its text comes back as is
    assert gh.calls()[-1] == ["issue", "comment", "24", "--repo", SCOPE, "--body", "Groom: hello"]
    assert gh.issue(24)["comments"][-1]["body"] == "Groom: hello"


def test_a_write_without_a_prior_session_read_is_denied_before_gh_runs(write_run, gh):
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(write_run)(render(write_run, "comment", item="24", body="Groom: hello"))
    assert err.value.rule == "read-before-write"
    assert gh.calls() == []


def test_a_read_of_one_item_does_not_unlock_another(write_run, gh):
    ex = session.GhExecutor(write_run)
    ex(render(write_run, "get_item", item="24"))
    with pytest.raises(session.SessionError, match="read-before-write"):
        ex(render(write_run, "comment", item="25", body="x"))
    assert "issue comment" not in gh.verbs()


FORBIDDEN = [
    ["gh", "issue", "close", "24", "--repo", SCOPE],
    ["gh", "issue", "edit", "24", "--repo", SCOPE, "--state", "closed"],
    ["gh", "issue", "edit", "24", "--repo", SCOPE, "--remove-label", "bug"],
    ["gh", "pr", "merge", "24", "--repo", SCOPE],
    ["gh", "issue", "delete", "24", "--repo", SCOPE],
    ["gh", "api", "-X", "PATCH", f"repos/{SCOPE}/issues/24", "-f", "state=closed"],
    ["gh", "issue", "view", "24", "--repo", SCOPE, "--json", "number", "--web"],
]


@pytest.mark.parametrize("argv", FORBIDDEN, ids=[" ".join(a[1:4]) for a in FORBIDDEN])
@pytest.mark.parametrize("mode", ["write", "read-only"])
def test_forbidden_forms_never_reach_gh(tmp_path, gh, argv, mode):
    run = prepare(tmp_path, mode)
    try:
        ex = session.GhExecutor(run)
        if mode == "write":
            ex(render(run, "get_item", item="24"))  # a real read first: the form alone must refuse
        before = len(gh.calls())
        with pytest.raises(session.SessionError):
            ex({"transport": "gh", "op": "get_item", "argv": list(argv)})  # a lying op label changes nothing
        assert len(gh.calls()) == before
        assert not any(a[:2] in (["issue", "close"], ["pr", "merge"], ["issue", "delete"]) for a in gh.calls())
        assert not any("--state" in a or "--remove-label" in a for a in gh.calls())
    finally:
        session.finish(run)


def test_read_only_refuses_a_write_before_spawning(tmp_path, gh):
    run = prepare(tmp_path)
    call = render(run, "comment", item="24", body="Groom: hello")
    with pytest.raises(session.ReadOnlyError):
        session.GhExecutor(run)(dict(call, op="get_item"))
    assert gh.calls() == []


def test_a_call_outside_the_scope_is_refused_in_read_only_mode_too(tmp_path, gh):
    run = prepare(tmp_path)
    call = tracker_profile.render_call(run.profile, "gh", "get_item", owner="other", repo="thing",
                                       fields=session.GH_FIELDS, item="1")
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(run)(call)
    assert err.value.rule == "scope-mismatch" and gh.calls() == []


@pytest.mark.parametrize("call", [
    {"transport": "mcp", "op": "get_item", "tool": "issue_read", "args": {}},
    {"transport": "gh", "op": "get_item", "command": "gh issue view 24"},
    {"transport": "gh", "op": "get_item", "argv": ["/usr/bin/gh", "issue", "view", "24"]},
])
def test_only_a_gh_argv_list_is_executed(tmp_path, gh, call):
    run = prepare(tmp_path)
    with pytest.raises(session.SessionError):
        session.GhExecutor(run)(call)
    assert gh.calls() == []


# ---- the subprocess ---------------------------------------------------------------------------------


def test_the_environment_is_scrubbed(tmp_path, gh, monkeypatch):
    monkeypatch.setenv("GROOM_TEST_SECRET", "hunter2-value")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "not-a-real-key")
    monkeypatch.setenv("GH_TOKEN", "fake-token-for-the-test")
    monkeypatch.setenv("GH_PROMPT_DISABLED", "0")
    run = prepare(tmp_path)
    session.GhExecutor(run)(render(run, "get_item", item="24"))
    seen = [e for e in gh.entries() if e["argv"][:2] == ["issue", "view"]][-1]
    assert {"PATH", "HOME", "GH_TOKEN", "GH_PROMPT_DISABLED"} <= set(seen["env"])
    assert seen["prompt"] == "1"
    # nothing beyond the pass-through list and gh's own settings; the platform and the fake's own
    # interpreter wrapper may add locale and PYTHON* names in the child
    extra = set(seen["env"]) - set(session.GH_ENV_KEEP) - set(session.GH_ENV_SET)
    assert {e for e in extra if not e.startswith(("__CF", "PYTHON")) and e != "LC_CTYPE"} == set()
    assert not {"GROOM_TEST_SECRET", "AWS_SECRET_ACCESS_KEY", "GROOM_STATE_DIR"} & set(seen["env"])


def test_gh_token_is_not_invented_when_unset(tmp_path, gh, monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    run = prepare(tmp_path)
    session.GhExecutor(run)(render(run, "get_item", item="24"))
    assert not {"GH_TOKEN", "GITHUB_TOKEN"} & set(gh.entries()[-1]["env"])


def test_a_hanging_gh_times_out(tmp_path, gh):
    run = prepare(tmp_path)
    gh.behave("sleep")
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(run, timeout=1)(render(run, "get_item", item="24"))
    assert err.value.rule == "gh-timeout" and "gh issue view" in str(err.value)


def test_oversize_output_is_refused(tmp_path, gh):
    run = prepare(tmp_path)
    gh.behave("big", size=200_000)
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(run, max_bytes=4096)(render(run, "get_item", item="24"))
    assert err.value.rule == "gh-output-too-large" and "gh issue view" in str(err.value)


def test_non_json_output_on_a_read_names_the_form_not_the_content(tmp_path, gh):
    run = prepare(tmp_path)
    gh.behave("garbage")
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(run)(render(run, "list_items", limit=100, cursor=None))
    assert "gh issue list" in str(err.value) and "not json at all" not in str(err.value)
    assert err.value.rule == "gh-not-json"


def test_a_failing_gh_names_the_form_and_exit_code_only(tmp_path, gh):
    run = prepare(tmp_path)
    gh.behave("fail")
    with pytest.raises(session.SessionError) as err:
        session.GhExecutor(run)(render(run, "get_item", item="24"))
    assert "gh issue view" in str(err.value) and "exit 1" in str(err.value)
    assert "secret-ish" not in str(err.value) and err.value.rule == "gh-failed"


def test_a_failed_read_records_nothing_and_unlocks_nothing(write_run, gh):
    gh.behave("fail")
    ex = session.GhExecutor(write_run)
    with pytest.raises(session.SessionError):
        ex(render(write_run, "get_item", item="24"))
    assert read_set() == {}
    gh.behave(None)
    with pytest.raises(session.SessionError, match="read-before-write"):
        ex(render(write_run, "comment", item="24", body="x"))
    assert "issue comment" not in gh.verbs()


# ---- guard.record_session_read and the trusted sources -------------------------------------------------


def _write_call(run, key="24"):
    return dict(render(run, "comment", item=key, body="x"), target={"id": key, "kind": "item", "mirror_of": None})


@pytest.mark.parametrize("source", ["skill", "forged", "", None, "HOOK", "Session", "session "])
def test_a_read_recorded_with_any_other_source_does_not_unlock_a_write(write_run, source):
    guard.record_read(write_run.run_id, f"{SCOPE}#24", None, source=source)
    verdict = guard.decide(_write_call(write_run), write_run.profile, guard.load_active_run())
    assert verdict["decision"] == "deny" and verdict["rule"] == "read-before-write"


@pytest.mark.parametrize("source", ["hook", "session"])
def test_hook_and_session_reads_unlock_a_write(write_run, source):
    guard.record_read(write_run.run_id, f"{SCOPE}#24", None, source=source)
    assert guard.decide(_write_call(write_run), write_run.profile, guard.load_active_run())["decision"] == "allow"


def test_record_session_read_records_a_get_item_read_as_session(write_run):
    key = guard.record_session_read(write_run.run_id, render(write_run, "get_item", item="24"), {"number": 24})
    assert key == f"{SCOPE}#24"
    assert read_set()[key]["source"] == "session"


@pytest.mark.parametrize("response", [None, "", "text", [], {}, [{"number": 24}], 24])
def test_record_session_read_needs_an_object_reply(write_run, response):
    assert guard.record_session_read(write_run.run_id, render(write_run, "get_item", item="24"), response) is None
    assert read_set() == {}


def test_record_session_read_refuses_a_write_list_or_foreign_call(write_run):
    for call in (render(write_run, "comment", item="24", body="x"),
                 render(write_run, "list_items", limit=100, cursor=None),
                 tracker_profile.render_call(write_run.profile, "gh", "get_item", owner="other", repo="thing",
                                             fields=session.GH_FIELDS, item="24"),
                 {"transport": "mcp", "tool": "issue_read", "args": {"method": "get", "owner": OWNER, "repo": REPO,
                                                                       "issue_number": "24"}},
                 {"transport": "gh", "argv": ["gh", "issue", "view", "24", "--json", session.GH_FIELDS]}):
        assert guard.record_session_read(write_run.run_id, call, {"number": 24}) is None
    assert read_set() == {}


def test_record_session_read_never_writes_into_another_run_file(write_run, tmp_path):
    runs = tmp_path / "state" / guard.RUNS_DIR
    other = "20260101T000000Z-0badc0de"
    doc = json.loads((runs / f"{write_run.run_id}.json").read_text(encoding="utf-8"))
    (runs / f"{other}.json").write_text(json.dumps(dict(doc, run_id=other)), encoding="utf-8")
    with pytest.raises(guard.GuardError):
        guard.record_session_read(other, render(write_run, "get_item", item="24"), {"number": 24})
    assert json.loads((runs / f"{other}.json").read_text(encoding="utf-8"))["read_set"] == {}
    assert read_set() == {}


def test_record_session_read_needs_the_live_run(write_run):
    with pytest.raises(guard.GuardError):
        guard.record_session_read("20260101T000000Z-deadbeef", render(write_run, "get_item", item="24"), {"n": 1})
    session.finish(write_run)
    with pytest.raises(guard.GuardError):
        guard.record_session_read(write_run.run_id, render(write_run, "get_item", item="24"), {"n": 1})


def test_the_hook_path_still_records_source_hook(write_run):
    call = render(write_run, "get_item", item="24")
    payload = {"hook_event_name": "PostToolUse", "session_id": SESSION_ID, "tool_name": "Bash",
               "tool_input": {"command": call["command"]}, "tool_response": {"stdout": json.dumps({"number": 24})}}
    assert guard.hook_main(json.dumps(payload)) == ""
    assert read_set()[f"{SCOPE}#24"]["source"] == "hook"


# ---- a whole run against the fake gh, both modes ---------------------------------------------------------


@pytest.mark.parametrize("mode", ["read-only", "write"])
def test_a_full_run_against_the_fake_gh(tmp_path, gh, mode):
    run = prepare(tmp_path, mode)
    try:
        ex = session.GhExecutor(run)
        analysis = session.analyze(run, session.collect(run, ex))
        session.publish(run, analysis["snapshot"])
        actionable = [c for c in analysis["clusters"]["clusters"] if c["proposals"]]
        assert actionable
        decisions = [session.decide(run, actionable[0], "accept")]
        session.approval_summary(run, decisions)
        if mode == "read-only":
            with pytest.raises(session.ReadOnlyError):
                session.apply_decisions(run, decisions, ex)
            assert set(gh.verbs()) <= {"issue list", "issue view"}
            return
        result = session.apply_decisions(run, decisions, ex)
        assert result.outcomes and {o["status"] for o in result.outcomes} == {"applied"}, result.outcomes
        written = [a for a in gh.calls() if a[:2] == ["issue", "comment"]]
        assert len(written) >= 2 * len(result.outcomes) - 1  # each change, plus its change block
        for p in decisions[0]["proposals"]:
            bodies = [c["body"] for c in gh.issue(p.item)["comments"]]
            assert p.after in bodies and any("groom" in b for b in bodies)
        assert set(gh.verbs()) <= {"issue list", "issue view", "issue comment", "issue edit"}
    finally:
        session.finish(run)


def test_a_cluster_less_rewrite_applies_through_the_executor(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        session.analyze(run, session.collect(run, ex))
        before = run.state["items"][f"tracker:{SCOPE}/55"]["description"]
        rewrite = changes.Proposal.new(run_id=run.run_id, item="55", op="edit_text", field="description",
                                       before=before, after="Problem: x.\n\nAcceptance criteria:\n- [ ] y")
        decision = {"decision_id": f"{run.run_id}-r", "cluster": "revert:x", "answer": "revert",
                    "proposals": [rewrite]}
        session.approval_summary(run, [decision])
        result = session.apply_decisions(run, [decision], ex)
        assert [o["status"] for o in result.outcomes] == ["applied"], result.outcomes
        assert gh.issue(55)["body"].startswith("Problem: x.")
    finally:
        session.finish(run)


def test_session_approvals_take_a_move_without_a_cluster_per_item(tmp_path, gh):
    run = prepare(tmp_path, "write")
    try:
        move = changes.Proposal.new(run_id=run.run_id, item="54", op="set_parent", field="parent", before="5",
                                    after="4", cluster=None)
        approvals = session._approvals(run, [({"decision_id": "d-1"}, move)], set(changes.TIERS))
        assert changes.approval_for(move, approvals) is not None
        assert approvals[0]["granularity"] == "item"
    finally:
        session.finish(run)
