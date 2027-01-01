"""`label_events`: the read op behind the revert's "was this label left by groom" check.

It is a gh `api` GET of an issue's events, paged by `--paginate`, and it is a read: it writes nothing, is
never recorded as a read that unlocks a write, and the profile accepts it in exactly one form. The
revert rule that uses it is in `test_revert_label_events.py`.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import guard  # noqa: E402
import session  # noqa: E402
import tracker_profile as pf  # noqa: E402
from test_live_gh import SCOPE, gh, isolated, prepare  # noqa: E402,F401
from test_profile_github import OWN, SERVER, _transport, env_for, gh as gh_call, gh_wire_item, load, start_run  # noqa: E402

FORM = {"method": "GET", "path": "repos/{owner}/{repo}/issues/{item}/events", "paginate": True}
ARGV = ["gh", "api", "-X", "GET", f"repos/{SCOPE}/issues/20/events", "--paginate"]


def with_form(api: dict) -> dict:
    """The shipped profile with the `label_events` form (and its allow entry) replaced."""
    doc = load()
    t = _transport(doc, "gh")
    old = t["ops"]["label_events"]["api"]
    t["ops"]["label_events"] = {"api": api}
    t["allow"] = [{"api": api} if f == {"api": old} else f for f in t["allow"]]
    return doc


# ---- the profile ----------------------------------------------------------------------------------------------


def test_the_shipped_profile_declares_label_events_as_a_gh_read_only():
    doc = load()
    assert "label_events" in pf.OPS and "label_events" in pf.READ_OPS and "label_events" in guard.READ_OPS
    assert "label_events" not in _transport(doc, "mcp")["ops"]
    assert _transport(doc, "gh")["ops"]["label_events"] == {"api": FORM}
    assert {"api": FORM} in _transport(doc, "gh")["allow"]
    assert pf.op_available(doc, "gh", "label_events") and not pf.op_available(doc, "mcp", "label_events")


def test_label_events_renders_one_paginated_get_of_the_issue_events():
    call = pf.render_call(load(), "gh", "label_events", item="20", **OWN)
    assert call["argv"] == ARGV


@pytest.mark.parametrize("api", [
    {**FORM, "method": "POST"},
    {**FORM, "method": "PATCH"},
    {k: v for k, v in FORM.items() if k != "paginate"},
    {**FORM, "paginate": False},
    {**FORM, "path": "repos/{owner}/{repo}/issues/{item}/comments"},
    {**FORM, "path": "repos/{owner}/{repo}/issues/{item}/events/{item}"},
    {**FORM, "path": "repos/{owner}/{repo}/issues/events"},
    {**FORM, "path": "repos/{owner}/{repo}/issues/{item}/labels"},
    {**FORM, "fields": {"per_page": "100"}},
])
def test_the_validator_accepts_only_the_exact_label_events_form(api):
    with pytest.raises(pf.ProfileError, match="label_events"):
        pf.validate_profile(with_form(api))


def test_label_events_is_a_gh_api_form_only():
    doc = load()
    doc["transports"][0]["ops"]["label_events"] = {"tool": "issue_read", "params": {"method": "get_labels"}}
    with pytest.raises(pf.ProfileError, match="label_events"):
        pf.validate_profile(doc)
    doc = load()
    _transport(doc, "gh")["ops"]["label_events"] = {"argv": ["gh", "issue", "view", "{item}", "--repo", "{owner}/{repo}"]}
    with pytest.raises(pf.ProfileError, match="label_events"):
        pf.validate_profile(doc)


def test_paginate_is_a_flag_of_an_api_form_that_names_it_and_a_bool():
    doc = load()
    _transport(doc, "gh")["ops"]["list_items"] = {"api": {**FORM, "paginate": "yes"}}
    with pytest.raises(pf.ProfileError):
        pf.validate_profile(doc)


# ---- the guard ------------------------------------------------------------------------------------------------


def classify(command: str):
    return guard.classify({"transport": "gh", "command": command}, load())


def test_the_exact_events_call_classifies_as_label_events_and_binds_its_repo_and_item():
    op, bound, verdict = classify(" ".join(ARGV))
    assert verdict is None and op == "label_events"
    assert (bound["owner"], bound["repo"], bound["item"]) == ("example-owner", "example-repo", "20")


@pytest.mark.parametrize("command", [
    f"gh api -X GET repos/{SCOPE}/issues/20/events",  # no --paginate: not the form
    f"gh api -X POST repos/{SCOPE}/issues/20/events --paginate",
    f"gh api -X DELETE repos/{SCOPE}/issues/20/events --paginate",
    f"gh api repos/{SCOPE}/issues/20/events --paginate -f labels=x",
    f"gh api -X GET repos/{SCOPE}/issues/20/events --paginate --slurp",
    f"gh api -X GET repos/{SCOPE}/issues/20/events --paginate --jq .",
    f"gh api -X GET repos/{SCOPE}/issues/20/events --paginate --input x",
    f"gh api -X GET repos/{SCOPE}/issues/20/events --paginate -H Accept:x",
    f"gh api -X GET repos/{SCOPE}/issues/20/events --paginate --paginate",
    f"gh api -X GET repos/{SCOPE}/issues/20/events?per_page=1 --paginate",
    f"gh api -X GET repos/{SCOPE}/issues/x/events --paginate",
    f"gh api -X GET repos/{SCOPE}/issues/20/comments --paginate",
    f"gh api -X GET repos/{SCOPE}/issues/20/timeline --paginate",
    f"gh api -X GET user --paginate",
    f"gh api -X GET repos/{SCOPE}/issues --paginate",
])
def test_any_other_api_call_is_not_label_events(command):
    op, _, verdict = classify(command)
    assert op is None and verdict["decision"] == "deny"
    assert verdict["rule"] in ("api-not-allowlisted", "chained-command")  # `?` is shell syntax: denied before the form


def test_paginate_is_denied_on_a_form_that_does_not_declare_it():
    doc = load()
    api = {"method": "GET", "path": "repos/{owner}/{repo}/issues/{item}/events"}
    _transport(doc, "gh")["ops"]["label_events"] = {"api": api}
    _transport(doc, "gh")["allow"] = [f for f in _transport(doc, "gh")["allow"] if f != {"api": FORM}] + [{"api": api}]
    assert guard.classify({"transport": "gh", "command": " ".join(ARGV)}, doc)[0] is None
    assert guard.classify({"transport": "gh", "command": " ".join(ARGV[:-1])}, doc)[0] == "label_events"


def test_a_label_events_read_is_allowed_without_a_run_and_never_unlocks_a_write(tmp_path):
    profile = load()
    verdict = guard.decide({"transport": "gh", "command": " ".join(ARGV)}, profile, None)
    assert verdict["decision"] == "allow" and "read" in verdict["detail"]
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["5"], wire_item=gh_wire_item, base=OWN)
    payload = {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Bash",
               "tool_input": {"command": " ".join(ARGV)},
               "tool_response": {"stdout": json.dumps([]), "stderr": "", "interrupted": False}}
    assert guard.hook_main(json.dumps(payload), env_for(tmp_path)) == ""
    assert guard.load_active_run(tmp_path)["read_set"] == run["read_set"]  # nothing recorded for item 20
    write = gh_call(f"gh issue edit 20 --repo {SCOPE} --add-label x")
    assert guard.decide(write, profile, guard.load_active_run(tmp_path))["rule"] == "read-before-write"


def test_a_label_events_read_of_another_repo_is_outside_the_run_scope(tmp_path):
    profile = load()
    start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["5"], wire_item=gh_wire_item, base=OWN)
    verdict = guard.decide({"transport": "gh", "command": "gh api -X GET repos/other/repo/issues/20/events --paginate"},
                           profile, guard.load_active_run(tmp_path))
    assert verdict["decision"] == "deny" and verdict["rule"] == "scope-mismatch"


# ---- the reader -----------------------------------------------------------------------------------------------


def read_events(tmp_path, gh, key="24", mode="read-only"):
    run = prepare(tmp_path, mode)
    try:
        return session.label_events_reader(run, session.GhExecutor(run))(key)
    finally:
        session.finish(run)


def test_the_reader_returns_the_label_events_of_the_item_and_issues_one_get(tmp_path, gh):
    gh.set_events(24, [
        {"event": "labeled", "created_at": "2026-12-01T10:00:00Z", "label": {"name": "Bug"}, "actor": {"login": "a"}},
        {"event": "assigned", "created_at": "2026-12-01T10:01:00Z", "assignee": {"login": "a"}},
        {"event": "unlabeled", "created_at": "2026-12-01T10:02:00Z", "label": {"name": "Bug"}},
    ])
    assert read_events(tmp_path, gh) == [
        {"event": "labeled", "label": "Bug", "at": "2026-12-01T10:00:00Z"},
        {"event": "unlabeled", "label": "Bug", "at": "2026-12-01T10:02:00Z"}]
    assert gh.calls() == [["api", "-X", "GET", f"repos/{SCOPE}/issues/24/events", "--paginate"]]


def test_the_reader_joins_the_pages_gh_prints_one_after_the_other(tmp_path, gh):
    gh.set_events(24, [{"event": "labeled", "created_at": f"2026-12-01T10:0{n}:00Z", "label": {"name": f"l{n}"}}
                       for n in range(5)], page=2)
    assert [e["label"] for e in read_events(tmp_path, gh)] == ["l0", "l1", "l2", "l3", "l4"]


def test_an_item_with_no_events_reads_as_an_empty_history(tmp_path, gh):
    assert read_events(tmp_path, gh) == []


@pytest.mark.parametrize("bad", [
    {"event": "labeled", "created_at": "2026-12-01T10:00:00Z"},  # no label
    {"event": "labeled", "created_at": "2026-12-01T10:00:00Z", "label": {"name": ""}},
    {"event": "labeled", "created_at": "2026-12-01T10:00:00Z", "label": "bug"},
    {"event": "labeled", "created_at": "yesterday", "label": {"name": "x"}},
    {"event": "labeled", "created_at": "2026-12-01T10:00:00", "label": {"name": "x"}},  # no offset: ambiguous
    {"event": "labeled", "label": {"name": "x"}},
    {"event": "unlabeled", "created_at": 5, "label": {"name": "x"}},
    {"event": "labeled", "created_at": "2026-12-01T10:00:00Z", "label": {"name": "ghp_" + "a1" * 20}},  # secret-shaped
    "not an object",
])
def test_a_malformed_label_event_makes_the_whole_history_unreadable(tmp_path, gh, bad):
    gh.set_events(24, [{"event": "labeled", "created_at": "2026-12-01T09:00:00Z", "label": {"name": "ok"}}, bad])
    assert read_events(tmp_path, gh) is None


@pytest.mark.parametrize("behaviour", ["events-fail", "events-garbage"])
def test_a_failed_or_unparsable_read_is_unreadable_not_an_empty_history(tmp_path, gh, behaviour):
    gh.behave(behaviour)
    assert read_events(tmp_path, gh) is None


def test_an_oversized_read_is_unreadable(tmp_path, gh):
    run = prepare(tmp_path)
    gh.set_events(24, [{"event": "labeled", "created_at": "2026-12-01T10:00:00Z", "label": {"name": "x" * 40}}] * 200)
    small = session.GhExecutor(run, max_bytes=1000)
    assert session.label_events_reader(run, small)("24") is None


def test_an_item_that_is_not_an_issue_number_is_never_read(tmp_path, gh):
    run = prepare(tmp_path)
    reader = session.label_events_reader(run, session.GhExecutor(run))
    assert reader("24/../../user") is None and reader("x") is None
    assert gh.calls() == []


def test_a_run_without_the_op_reads_nothing(tmp_path, gh):
    run = prepare(tmp_path)
    doc = copy.deepcopy(run.profile)
    del _transport(doc, "gh")["ops"]["label_events"]
    bare = dataclasses.replace(run, profile=doc)
    assert session.label_events_reader(bare, session.GhExecutor(bare))("24") is None
    assert gh.calls() == []
