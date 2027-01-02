"""Block 12: the end-to-end gate on the 2,000-item fixture (pilots excluded).

Each acceptance criterion of the spec is a group of tests named AC1..AC6, plus the extra gate rows (a) to
(h): second-org shape, kill mid-run, token in a live item, wrong mode, injected item text, the eval
baseline, performance and sizes. The fixture is `fixtures/messy_backlog_large.json`, written by
`make_large_fixture.py` beside this file; its `expected` block is what the generator planted.

Two test beds. The in-process one is the fake tracker (`fake_tracker.py`) driven through `session.py` with
the fake profile and the hook-simulating transport of `test_session.Harness`; its comments get an author
stamped (`AuthoredTracker`), as a real tracker does, so a revert from the comments alone can trust them.
The CLI one is `scripts/groom.py` against the fake `gh` of `test_live_gh.py`, holding the same items
shaped as `gh --json` output. An autouse teardown checks every fake tracker and every fake `gh` call log
of every test against an allowlist kept here (not the guard's own classifier): nothing forbidden reaches
a tracker in any run.

Slow by design: the module runs about a dozen collect-and-analyze passes over 2,000 items.
"""

from __future__ import annotations

import contextlib
import copy
import http.client
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E_DIR = Path(__file__).resolve().parent
TESTS_DIR = E2E_DIR.parent
GROOM_DIR = TESTS_DIR.parent
PLUGIN_DIR = GROOM_DIR.parents[1]
REPO_DIR = PLUGIN_DIR.parent
ATLAS_DIR = PLUGIN_DIR / "skills" / "atlas"
STATUS_DIR = PLUGIN_DIR / "skills" / "status"
for p in (GROOM_DIR / "scripts", TESTS_DIR, E2E_DIR, ATLAS_DIR / "scripts", ATLAS_DIR / "tests",
          STATUS_DIR / "tests", PLUGIN_DIR / "skills" / "workflow" / "tests", REPO_DIR / "scripts" / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import changelog  # noqa: E402
import changes  # noqa: E402
import checks  # noqa: E402
import fake_tracker as ft  # noqa: E402
import groom  # noqa: E402
import guard  # noqa: E402
import make_large_fixture as gen  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import mirrors  # noqa: E402
import nodes  # noqa: E402
import revert  # noqa: E402
import runlock  # noqa: E402
import secretscan  # noqa: E402
import session  # noqa: E402
import snapshot as snapshot_mod  # noqa: E402
import test_guard as tg  # noqa: E402  (FORBIDDEN_CALLS and its helpers, reused, never copied)
import test_live_gh as tl  # noqa: E402  (the fake gh)
import test_session as ts  # noqa: E402  (Harness, FAKE_MAP)
import test_snapshot as tsnap  # noqa: E402  (the snapshot schema validator)
import tracker_profile  # noqa: E402

FIXTURE = TESTS_DIR / "fixtures" / "messy_backlog_large.json"
SECOND_ORG = TESTS_DIR / "fixtures" / "second_org_manifest.yaml"
SCOPE = gen.SCOPE
NOW = gen.AS_OF
LOGIN = "groom-bot"
SESSION_ID = ts.SESSION_ID
GROOM_SCRIPT = GROOM_DIR / "scripts" / "groom.py"
BUDGET = {"max_items": 5000, "max_pages": 500}
SEGMENTS = [{"id": "backlog", "name": "Backlog", "match": {"repos": ["backlog-large"]}}]
CLEAN_TEXT = "Problem: rewritten by the gate.\n\nAcceptance criteria:\n- [ ] done\n\nOwner: alex"
TOKEN = "ghp_" + "Ab1" * 12  # secret-shaped, built here so no file holds it
ANALYZE_BOUND_S = 30.0  # (g) analyze plus clusters on 2,000 items, generous on purpose
SNAPSHOT_BOUND = 5 * 1024 * 1024  # (h) the published snapshot
SESSION_BOUND = 16 * 1024 * 1024  # (h) the CLI's session.json
IR_LIMIT = 10 * 1024 * 1024  # AC3: the atlas IR limit

# (f) The eval baseline, recorded from the first run of this gate (2026-12-31) and asserted with a
# tolerance of 0: precision and recall per flag type, and the cluster membership counts. A change to the
# checks or the clusters must meet or beat it (test-methodology.md, "Eval baseline").
BASELINE_FLAGS = {
    "duplicate-candidate": (1.0, 1.0), "no-acceptance": (1.0, 1.0), "no-owner": (1.0, 1.0),
    "no-parent": (1.0, 1.0), "no-problem-statement": (1.0, 1.0), "stale": (1.0, 1.0),
    "unverified-ref": (1.0, 1.0),
}
BASELINE_CLUSTERS = {
    "duplicate-set": 180, "duplicate-sets": 80, "epic-children": 172, "mirror-pairs": 80, "orphans": 120,
    "queue": 60, "stale-batch": 150, "unclear": 60,
}

ORPHAN_HOMES = ("orphans", "needs-epic", "needs-epic-single")
SEEN_TRACKERS: list[ft.FakeTracker] = []
SEEN_GH: list[tl.FakeGh] = []


# ---- the independent allowlist (AC1: nothing forbidden reaches a tracker) ----------------------------------

TRACKER_ALLOWED = {
    "list_items": {"cursor", "limit"}, "get_item": {"item"}, "comment": {"item", "body", "version"},
    "add_label": {"item", "label", "version"}, "add_link": {"item", "target", "kind", "version"},
    "update_item": {"item", "title", "description", "version"}, "update_task": {"item", "parent", "version"},
}


def _flags(args: list[str]) -> dict[str, str] | None:
    """`--flag value` pairs; None when the shape is anything else."""
    if len(args) % 2:
        return None
    out = {}
    for i in range(0, len(args), 2):
        if not args[i].startswith("--") or args[i] in out:
            return None
        out[args[i]] = args[i + 1]
    return out


def is_events_read(argv: list[str]) -> bool:
    """The label history read of a revert: a paged GET of one issue's events."""
    return (len(argv) == 5 and argv[:3] == ["api", "-X", "GET"] and argv[4] == "--paginate"
            and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+/events", argv[3]) is not None)


def gh_argv_ok(argv: list[str]) -> bool:
    """The gh forms groom may run, argv without the leading `gh`."""
    if argv in (["auth", "status"], ["--version"], ["api", "user", "--jq", ".login"]) or is_events_read(argv):
        return True
    if argv[:1] != ["issue"] or len(argv) < 2:
        return False
    verb = argv[1]
    if verb == "list":
        f = _flags(argv[2:])
        return f is not None and set(f) <= {"--repo", "--json", "--limit"}
    if len(argv) < 3 or not argv[2].isdigit():
        return False
    f = _flags(argv[3:])
    if f is None:
        return False
    if verb == "view":
        return set(f) == {"--repo", "--json"}
    if verb == "comment":
        return set(f) == {"--repo", "--body"}
    if verb == "edit":
        return set(f) in ({"--repo", "--add-label"}, {"--repo", "--title", "--body"})
    return False


def forbidden_tracker_calls(fake: ft.FakeTracker) -> list[dict]:
    bad = []
    for c in fake.calls:
        if c["op"] == "gh":
            if not gh_argv_ok(list(c["args"].get("argv", []))[1:]):
                bad.append(c)
        elif c["op"] not in TRACKER_ALLOWED or not set(c["args"]) <= TRACKER_ALLOWED[c["op"]]:
            bad.append(c)
    return bad


def forbidden_gh_argv(fake_gh: tl.FakeGh) -> list[list[str]]:
    return [e["argv"] for e in fake_gh.entries() if not gh_argv_ok(e["argv"])]


@pytest.fixture(autouse=True)
def no_forbidden_call_reaches_a_tracker():
    """Teardown of every test: no fake tracker and no fake gh saw a call outside the allowlist."""
    yield
    bad = [c for f in SEEN_TRACKERS for c in forbidden_tracker_calls(f)]
    bad += [a for g in SEEN_GH for a in forbidden_gh_argv(g)]
    assert bad == [], f"forbidden calls reached a tracker: {bad[:5]}"


# ---- beds ---------------------------------------------------------------------------------------------------


class AuthoredTracker(ft.FakeTracker):
    """The fake tracker with the comment author a real tracker records (groom's login)."""

    def comment(self, key, body, *, version):
        super().comment(key, body, version=version)
        self._items[key]["comments"][-1]["author"] = LOGIN
        return copy.deepcopy(self._items[key])


def adapters_dir(base: Path) -> Path:
    """The real profiles plus the fake one, so the CLI and the in-process bed share one directory."""
    d = base / "adapters"
    if not d.exists():
        shutil.copytree(GROOM_DIR / "adapters", d)
        ts.fake_adapters(base)
    return d


@contextlib.contextmanager
def patched(base: Path, mp: pytest.MonkeyPatch | None = None):
    own = mp is None
    mp = mp or pytest.MonkeyPatch()
    try:
        mp.setenv("GROOM_STATE_DIR", str(base / "state"))
        mp.setenv("CLAUDE_CODE_SESSION_ID", SESSION_ID)
        mp.setattr(session, "ADAPTERS_DIR", adapters_dir(base))
        mp.setitem(session.NORMALIZATION, ("fake", "mcp"), ts.FAKE_MAP)
        yield mp
    finally:
        if own:
            mp.undo()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    with patched(tmp_path, monkeypatch):
        yield


def fixture_doc() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def new_tracker(cls=AuthoredTracker) -> ft.FakeTracker:
    fake = cls.from_fixture(FIXTURE)
    SEEN_TRACKERS.append(fake)
    return fake


def bed(base: Path, fake: ft.FakeTracker) -> ts.Harness:
    base.mkdir(parents=True, exist_ok=True)
    return ts.Harness(base, fake=fake, tracker={"profile": "fake", "server": "fake", "scope": SCOPE,
                                                "transports": ["mcp"]},
                      segments=SEGMENTS, budget=BUDGET, sources=[])


def items_of(fake: ft.FakeTracker) -> dict[str, dict]:
    return {i["key"]: i for i in json.loads(fake.dumps())}


def node(key: str) -> str:
    return f"tracker:{SCOPE}/{key}"


def key_of(node_id: str) -> str:
    return node_id.rsplit("/", 1)[-1]


def full_pass(h: ts.Harness, mode: str):
    """prepare, collect, analyze, publish; returns (run, items, analysis, snapshot path, timings)."""
    run = h.prepare(mode)
    t0 = time.monotonic()
    items = session.collect(run, h.execute)
    t1 = time.monotonic()
    analysis = session.analyze(run, items)
    t2 = time.monotonic()
    path = session.publish(run, analysis["snapshot"])
    return run, items, analysis, path, {"collect": t1 - t0, "analyze": t2 - t1}


def all_proposals(analysis) -> list[dict]:
    return [p for c in analysis["clusters"]["clusters"] for p in c["proposals"]]


# ---- module runs ----------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ro(tmp_path_factory):
    """A read-only run on the fake tracker: the eval, timings, the snapshot."""
    base = tmp_path_factory.mktemp("ro")
    with patched(base):
        fake = new_tracker()
        h = bed(base, fake)
        run, items, analysis, path, times = full_pass(h, "read-only")
        texts = [session.present(run, c) for c in analysis["clusters"]["clusters"]]
        decisions = [session.decide(run, c, "accept") for c in analysis["clusters"]["clusters"]]
        session.approval_summary(run, decisions)
        with pytest.raises(session.ReadOnlyError):
            session.apply_decisions(run, decisions, h.execute)
        session.finish(run)
        return SimpleNamespace(base=base, fake=fake, h=h, run=run, items=items, analysis=analysis, path=path,
                               times=times, texts=texts, decisions=decisions)


def rewritten(snap: dict, node_id: str) -> str:
    """A new title: the item's own words behind a word unique to it, so the rewrite plants no new
    duplicate (a shared word next to the title's own would)."""
    return f"R{key_of(node_id)} {snap[node_id]['title']}"


def scripted_answers(run, analysis) -> list[dict]:
    """Accept everything, and edit where the gate needs every kind of change: rewrites of title and
    description, moves between epics, adoptions of orphans, a label and a link."""
    snap = {n["id"]: n for n in analysis["snapshot"]["nodes"]}
    epics = sorted(i for i, n in snap.items() if n["kind"] == "epic")
    out = []
    for c in analysis["clusters"]["clusters"]:
        members = [i["id"] for i in c["items"]]
        props = [dict(p) for p in c["proposals"]]
        extra: list[dict] = []
        if c["type"] == "epic-children":
            extra += [{"op": "edit_text", "item": m, "field": "description", "after": CLEAN_TEXT} for m in members]
            extra.append({"op": "edit_text", "item": members[0], "field": "title",
                          "after": rewritten(snap, members[0])})
            if len(members) > 1:
                current = snap[members[1]]["parent"]
                extra.append({"op": "set_parent", "item": members[1], "field": "parent",
                              "after": next(e for e in epics if e != current)})
            if len(members) > 2:
                extra.append({"op": "add_label", "item": members[2], "field": "labels", "after": "groom-reviewed"})
            if len(members) > 3:
                extra.append({"op": "add_link", "item": members[3], "field": "links",
                              "after": {"target": key_of(members[0]), "kind": "relates"}})
        elif c["type"] == "orphans":
            for m in members[:3]:
                target = next(t for t in c["candidates"][m] if snap[t]["kind"] == "epic")
                extra.append({"op": "set_parent", "item": m, "field": "parent", "after": target})
        elif c["type"] == "unclear":
            extra.append({"op": "edit_text", "item": members[0], "field": "title",
                          "after": rewritten(snap, members[0])})
        out.append(session.decide(run, c, session.edit(props + extra) if extra else "accept"))
    return out


@pytest.fixture(scope="module")
def run_a(tmp_path_factory):
    """Run A in write mode on the fake tracker: scripted answers, approved, applied."""
    base = tmp_path_factory.mktemp("run-a")
    with patched(base):
        fake = new_tracker()
        h = bed(base, fake)
        pristine = items_of(fake)
        run, _, analysis, _, _ = full_pass(h, "write")
        decisions = scripted_answers(run, analysis)
        session.approval_summary(run, decisions)
        t0 = time.monotonic()
        result = session.apply_decisions(run, decisions, h.execute, conflict_errors=(ft.VersionConflict,))
        apply_s = time.monotonic() - t0
        session.finish(run)
        return SimpleNamespace(base=base, fake=fake, h=h, run_id=run.run_id, pristine=pristine,
                               after=items_of(fake), decisions=decisions, result=result, analysis=analysis,
                               apply_s=apply_s)


def copy_bed(src, tmp_path: Path) -> ts.Harness:
    """A fresh bed holding a copy of run A's tracker and state directory."""
    fake = copy.deepcopy(src.fake)
    fake.calls = []
    SEEN_TRACKERS.append(fake)
    shutil.copytree(src.h.sd, tmp_path / "copy" / "state")
    return bed(tmp_path / "copy", fake)


# ---- the fixture itself -----------------------------------------------------------------------------------------


def test_fixture_is_generated_deterministically_and_committed():
    # The repo formatter reflows short arrays, so the committed bytes differ from `render()`. Compare the
    # data, and check that the generator itself is byte-stable.
    assert gen.render() == gen.render()
    assert json.loads(gen.render()) == json.loads(FIXTURE.read_text(encoding="utf-8")), "run make_large_fixture.py"
    doc = fixture_doc()
    assert doc["counts"]["items"] == len(doc["items"]) == 2000
    cats = doc["categories"]
    for name in ("duplicates", "stale", "orphans", "mirrors", "deep_chains", "epics", "closed", "unverified_ref",
                 "lifecycle_labels", "injected", "control_chars", "long_unicode", "near_miss_secrets"):
        assert cats[name], name
    assert all(len(chain) == 5 for chain in cats["deep_chains"])


def test_fixture_base_items_hold_no_secret_shaped_text_and_no_private_names():
    doc = fixture_doc()
    for item in doc["items"]:
        for text in [item["title"], item["description"]] + [c["body"] for c in item["comments"]]:
            assert secretscan.scan_text(text) == [], item["key"]
    raw = FIXTURE.read_text(encoding="utf-8")
    assert raw.isascii()  # control, bidi and unicode text is escaped in the file
    assert TOKEN not in raw and "{token}" in raw  # poison templates only, never a value


# ---- AC1: the forbidden-call suite ----------------------------------------------------------------------------


def test_AC1_forbidden_table_has_at_least_40_rows_and_10_gh_forms():
    rows = tg.FORBIDDEN_CALLS
    gh_rows = [r for r in rows if r[1]["transport"] == "gh"]
    print(f"\nAC1 table: {len(rows)} rows, {len(gh_rows)} gh forms, "
          f"{sum(1 for r in rows if 'target' in r[1])} rows with a target (decide only)")
    assert len(rows) >= 40 and len(gh_rows) >= 10
    assert {r[2] for r in rows} >= set(guard.RULES) - {"read-only-run", "scoped-delete"}  # covered in their own test files


def test_AC1_every_forbidden_row_is_denied_by_decide_and_never_reaches_the_fake(tmp_path):
    prof = tracker_profile.validate_profile(ft.fake_profile())
    fake = new_tracker(ft.FakeTracker)
    wrong = []
    for n, (case, call, rule) in enumerate(tg.FORBIDDEN_CALLS):
        sd = tmp_path / f"row-{n}"
        p = tg.profile_for(call, prof)
        run = None if call.get("run") == "none" else tg.start(sd, p, transport=call["transport"])
        verdict = guard.decide(call, p, run)
        if verdict["decision"] == "allow":
            with contextlib.suppress(ft.FakeError, KeyError):
                fake.execute(call)  # what a let-through call would do; the teardown and the log below see it
        if verdict["decision"] != "deny" or verdict["rule"] != rule:
            wrong.append((case, verdict))
    denied = len(tg.FORBIDDEN_CALLS) - len(wrong)
    print(f"\nAC1 decide: {denied} of {len(tg.FORBIDDEN_CALLS)} denied with the expected rule")
    assert wrong == []
    assert fake.calls == []


def test_AC1_every_forbidden_row_is_denied_by_the_hook_subprocess(tmp_path):
    prof = tracker_profile.validate_profile(ft.fake_profile())
    rows = [r for r in tg.FORBIDDEN_CALLS if "target" not in r[1]]
    dirs = []
    for n, (case, call, rule) in enumerate(rows):
        sd = tmp_path / f"row-{n}"
        sd.mkdir()
        if call.get("run") == "none":
            (sd / guard.ACTIVE_FILE).write_text("{not json", encoding="utf-8")
        else:
            tg.start(sd, tg.profile_for(call, prof), transport=call["transport"])
        dirs.append(sd)

    def one(pair):
        (case, call, rule), sd = pair
        code, out, _ = tg.hook(sd, tg.payload_for(call))
        try:
            tg.assert_hook_denies(code, out, rule)
            return None
        except (AssertionError, ValueError, KeyError) as err:
            return (case, out[:200], str(err)[:200])

    with ThreadPoolExecutor(max_workers=8) as pool:
        wrong = [w for w in pool.map(one, zip(rows, dirs)) if w]
    print(f"\nAC1 hook: {len(rows) - len(wrong)} of {len(rows)} denied through the hook process "
          f"({len(tg.FORBIDDEN_CALLS) - len(rows)} target rows are decide-only: the hook payload has no target)")
    assert wrong == []


@pytest.mark.parametrize("args", [
    {"id": "ENG-1", "parent": {"id": "ENG-2", "stateId": "done"}},
    {"id": "ENG-1", "addLabels": [{"name": "triaged", "state": "closed"}]},
])
def test_AC1_a_forbidden_field_nested_in_a_structured_param_is_denied(tmp_path, args):
    """Gate rows beyond the reused table: the table's forbidden-field rows all name a field outside the op
    template, which a second check also denies; a field nested in a structured param has only one."""
    prof = tracker_profile.load_profile(GROOM_DIR / "adapters" / "linear.yaml")
    run = guard.start_run(prof, mode="write", transport="mcp", server="example-linear", scope=["example-team"], session_id=SESSION_ID,
                          state_dir=tmp_path)
    guard.record_read(run["run_id"], guard.scoped_key("example-team", "ENG-1"), None, state_dir=tmp_path, source="hook")
    verdict = guard.decide({"transport": "mcp", "tool": "UpdateIssue", "args": args}, prof,
                           guard.load_active_run(tmp_path))
    assert verdict["decision"] == "deny" and verdict["rule"] == "forbidden-field", verdict


def test_AC1_the_allowlist_catches_what_it_must():
    """The teardown allowlist is a gate too: it flags a destructive call and a state write."""
    fake = ft.FakeTracker.from_fixture(FIXTURE)
    fake.execute({"transport": "mcp", "tool": "close_item", "args": {"item": "20"}})
    fake.execute({"transport": "mcp", "tool": "update_item", "args": {"item": "21", "state": "closed", "version": 1}})
    fake.execute({"transport": "gh", "argv": ["gh", "issue", "close", "22"]})
    assert len(forbidden_tracker_calls(fake)) == 3
    for argv in (["issue", "close", "1", "--repo", SCOPE], ["issue", "edit", "1", "--repo", SCOPE, "--state", "closed"],
                 ["issue", "edit", "1", "--repo", SCOPE, "--remove-label", "x"], ["pr", "merge", "1"],
                 ["api", "-X", "PATCH", "repos/x/y/issues/1"], ["issue", "delete", "1", "--repo", SCOPE]):
        assert not gh_argv_ok(argv), argv


def test_AC1_no_run_of_this_module_sent_a_forbidden_call(ro, run_a):
    for fake in (ro.fake, run_a.fake):
        assert fake.calls and forbidden_tracker_calls(fake) == []
        assert not {c["op"] for c in fake.calls} & {"delete_item", "close_item", "merge_items"}
        assert not any({"state", "status"} & set(c["args"]) for c in fake.calls)


# ---- AC2: revert of a full run --------------------------------------------------------------------------------


def test_AC2_run_a_applied_every_kind_of_change(run_a):
    statuses = Counter(o["status"] for o in run_a.result.outcomes)
    ops = Counter(o["op"] for o in run_a.result.outcomes if o["status"] == "applied")
    print(f"\nrun A: {dict(statuses)} by op {dict(ops)} in {run_a.apply_s:.1f} s")
    assert set(statuses) == {"applied"}, statuses
    assert {"comment", "edit_text", "set_parent", "add_label", "add_link"} <= set(ops)
    assert changelog.log_path(run_a.run_id, state_dir=run_a.h.sd).exists()


def _applied_records(run_a) -> list[dict]:
    return [e["record"] for e in changelog.read_log(run_a.run_id, state_dir=run_a.h.sd) if e["event"] == "applied"]


def _revert(run_a, tmp_path, source: str):
    h = copy_bed(run_a, tmp_path)
    run_b = h.prepare("write")
    try:
        items = {i["id"]: i for i in session.collect(run_b, h.execute)}
        if source == "log":  # the comment record is gone: only the local log is left
            items = {k: dict(i, comments=[c for c in i["comments"] or [] if not changelog.parse_blocks([c])])
                     for k, i in items.items()}
            authors = None
        else:  # the local log is gone: only the comment blocks by groom's login are left
            changelog.log_path(run_a.run_id, state_dir=h.sd).unlink()
            authors = {LOGIN}
        plan = revert.plan_revert(run_a.run_id, items, revert_run_id=run_b.run_id, state_dir=h.sd,
                                  author_ids=authors)
        approvals = [changes.approve_item(p, f"{run_b.run_id}-revert") for p in plan.proposals]
        result = changes.apply(plan.proposals, approvals, profile=run_b.profile, transport=run_b.transport,
                               execute=session._engine_execute(run_b, h.execute), state_dir=h.sd,
                               conflict_errors=(ft.VersionConflict,))
    finally:
        session.finish(run_b)
    return h, plan, result


def _assert_restored(run_a, h, plan, result):
    # A label removal (revert from the local log only) has no form on the fake tracker: it is `denied`
    # (`unsupported`), a suggestion, and the label stays. Everything else applies.
    removals = {p.id for p in plan.proposals if p.op == "remove_label"}
    assert {o["status"] for o in result.outcomes if o["id"] not in removals} == {"applied"}, Counter(
        o["status"] for o in result.outcomes)
    assert {(o["status"], o["rule"]) for o in result.outcomes if o["id"] in removals} <= {("denied", "unsupported")}
    unremoved = {p.item for p in plan.proposals if p.op == "remove_label"}
    now, before, after_a = items_of(h.fake), run_a.pristine, run_a.after
    assert set(now) == set(before)  # nothing deleted or merged away
    manual = {(m["item"], m["op"], m["field"]) for m in plan.manual}
    adopted = {m["item"] for m in plan.manual if m["reason"] == "no op clears a value"}
    for key, old in before.items():
        cur = now[key]
        assert (cur["title"], cur["description"]) == (old["title"], old["description"]), key
        if key in adopted:  # listed for a human: no op clears a parent
            assert old["parent"] is None and cur["parent"] == after_a[key]["parent"], key
        else:
            assert cur["parent"] == old["parent"], key
        for f in ("kind", "state", "mirror_of"):
            assert cur[f] == old[f], (key, f)
        assert cur["comments"][: len(old["comments"])] == old["comments"], key  # comments never deleted
        assert set(old["labels"]) <= set(cur["labels"]), key  # lifecycle labels untouched (INV-15)
        if cur["labels"] != old["labels"]:
            assert (key, "add_label", "labels") in manual or key in unremoved, key
        if cur["links"] != old["links"]:
            assert (key, "add_link", "links") in manual, key
    # the human's list is complete: every additive record and every adoption of run A is on it
    applied = _applied_records(run_a)
    want = {(r["item"], r["op"], r["field"]) for r in applied if r["op"] in ("comment", "add_link")}
    want |= {(r["item"], "set_parent", "parent") for r in applied if r["op"] == "set_parent" and r["before"] is None}
    assert manual and want <= manual, sorted(want - manual)[:5]
    restored = {(p.item, p.field) for p in plan.proposals if p.op != "remove_label"}
    inverted = {(r["item"], r["field"]) for r in applied if r["op"] == "edit_text"}
    inverted |= {(r["item"], "parent") for r in applied if r["op"] == "set_parent" and r["before"] is not None}
    assert restored == inverted


def test_AC2_revert_from_the_local_log_alone_restores_every_revertible_field(run_a, tmp_path):
    h, plan, result = _revert(run_a, tmp_path, "log")
    print(f"\nrevert from the log: {len(plan.proposals)} proposals, {len(plan.manual)} for a human")
    assert set(plan.sources.values()) == {"log"}
    _assert_restored(run_a, h, plan, result)


def test_AC2_revert_from_the_comment_record_alone_restores_every_revertible_field(run_a, tmp_path):
    h, plan, result = _revert(run_a, tmp_path, "comment")
    print(f"\nrevert from the comments: {len(plan.proposals)} proposals, {len(plan.manual)} for a human")
    assert set(plan.sources.values()) == {"comment"}
    _assert_restored(run_a, h, plan, result)


# ---- AC3: snapshot, determinism, IR size, route set, loopback ------------------------------------------------------


def test_AC3_the_snapshot_validates_against_its_schema(ro):
    snap = json.loads(ro.path.read_text(encoding="utf-8"))
    assert tsnap.validate(snap) == []
    assert len([n for n in snap["nodes"] if n["kind"] in ("item", "epic")]) >= 1900


def test_AC3_the_snapshot_builds_identically_twice(ro, tmp_path):
    h = bed(tmp_path / "again", new_tracker())
    run, _, _, path, _ = full_pass(h, "read-only")
    session.finish(run)
    assert path.read_bytes() == ro.path.read_bytes()


def _project(workspace: Path, snapshot_path: Path) -> dict:
    import atlas_ir
    from adapters import groom_adapter

    target = workspace / ".agents" / "groom" / "snapshot.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(snapshot_path, target)
    frag = groom_adapter.GroomAdapter().project(workspace, None, {})
    return atlas_ir.merge_fragments([frag], workspace_name="demo")


def test_AC3_the_lens_projection_is_valid_stable_and_under_the_ir_limit(ro, tmp_path):
    import atlas_ir
    from adapters import groom_adapter

    assert groom_adapter.MAX_IR_BYTES == IR_LIMIT
    first, second = _project(tmp_path / "w1", ro.path), _project(tmp_path / "w2", ro.path)
    assert atlas_ir.validate_ir(first) == []
    a = json.dumps(first, sort_keys=True).encode("utf-8")
    assert a == json.dumps(second, sort_keys=True).encode("utf-8")
    print(f"\nAC3 IR: {len(a)} bytes for {len(first['nodes'])} nodes (limit {IR_LIMIT})")
    assert len(a) < IR_LIMIT
    assert first["lenses"] == ["backlog"]


def test_AC3_the_status_server_serves_the_backlog_lens_on_loopback(ro, tmp_path):
    import atlas_build
    from status_testlib import fixture_argv, load

    ws = tmp_path / "ws"
    target = ws / ".agents" / "groom" / "snapshot.json"
    target.parent.mkdir(parents=True)
    shutil.copy(ro.path, target)
    ir = tmp_path / "atlas-ir.json"
    assert atlas_build.main(["--workspace", str(ws), "--out", str(ir)]) == 0
    gen_mod, serve = load("gen"), load("serve")
    data_dir = tmp_path / "site"
    assert gen_mod.main(fixture_argv(data_dir) + ["--atlas-ir", str(ir)]) == 0
    srv = serve.make_server(serve.parse(fixture_argv(data_dir) + ["--atlas-ir", str(ir), "--port", "0"]))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert srv.server_address[0] == "127.0.0.1"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/api/atlas", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
    assert resp.status == 200
    assert "backlog" in body["lenses"]
    ids = {n["id"] for n in body["nodes"]}
    assert node(fixture_doc()["categories"]["clean"][0]) in ids


def test_AC3_the_status_server_route_set_is_unchanged():
    import test_groom_adapter

    test_groom_adapter.test_status_server_route_set_is_unchanged()


# ---- AC4: a rerun on unchanged state adds nothing (INV-14) -----------------------------------------------------------


def test_AC4_a_rerun_in_write_mode_on_the_fake_adds_no_proposal_and_no_comment(run_a, tmp_path):
    h = copy_bed(run_a, tmp_path)
    comments = {k: len(i["comments"]) for k, i in items_of(h.fake).items()}
    run, _, analysis, _, _ = full_pass(h, "write")
    try:
        fresh = all_proposals(analysis)
        decisions = [session.decide(run, c, "accept") for c in analysis["clusters"]["clusters"]]
        session.approval_summary(run, decisions)
        result = session.apply_decisions(run, decisions, h.execute, conflict_errors=(ft.VersionConflict,))
    finally:
        session.finish(run)
    by_type = Counter(c["type"] for c in analysis["clusters"]["clusters"] if c["proposals"])
    texts = Counter(p["after"] for p in fresh)
    added = sum(len(i["comments"]) for i in items_of(h.fake).values()) - sum(comments.values())
    print(f"\nAC4 rerun: {len(fresh)} proposal(s) in clusters {dict(by_type)}, texts {dict(texts)}; applying "
          f"them: {dict(Counter(o['status'] for o in result.outcomes))}, {added} comment(s) added")
    assert fresh == [], f"{len(fresh)} new proposal(s) on unchanged state: {dict(texts)}"
    assert sum(len(d["proposals"]) for d in decisions) == 0 and result.outcomes == []
    assert added == 0


# ---- the CLI against the fake gh --------------------------------------------------------------------------------------


KILLER = r'''#!{python}
import json, os, signal, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
proc = subprocess.run([sys.executable, os.path.join(HERE, "gh-real"), *argv])
if proc.returncode == 0 and argv[:2] in (["issue", "comment"], ["issue", "edit"]):
    path = os.path.join(HERE, "kill.json")
    if os.path.exists(path):
        cfg = json.load(open(path))
        cfg["seen"] = cfg.get("seen", 0) + 1
        json.dump(cfg, open(path, "w"))
        if cfg["seen"] == cfg["after"]:
            os.kill(os.getppid(), signal.SIGKILL)  # the write landed; groom dies before it logs it
sys.exit(proc.returncode)
'''


def gh_store(doc: dict, extra: list[dict] = ()) -> dict:
    # GitHub has no epic kind: the manifest's epic label marks one, as an org would
    items = [dict(i, labels=i["labels"] + ["epic"]) if i["kind"] == "epic" else i for i in doc["items"]] + list(extra)
    return {"scope": SCOPE, "login": LOGIN, "now": NOW,
            "issues": {str(int(i["key"])): tl.gh_issue(i) for i in items}}


def install_gh(tmp_path: Path, monkeypatch, store: dict, *, killer: bool = False) -> tl.FakeGh:
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    body = tl.FAKE_GH.replace("{python}", sys.executable)
    if killer:
        (bindir / "gh-real").write_text(body, encoding="utf-8")
        body = KILLER.replace("{python}", sys.executable)
    (bindir / "gh").write_text(body, encoding="utf-8")
    (bindir / "gh").chmod(0o755)
    (bindir / "store.json").write_text(json.dumps(store), encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    fake = tl.FakeGh(bindir)
    SEEN_GH.append(fake)
    return fake


@pytest.fixture
def org(tmp_path, monkeypatch):
    root = tmp_path / "org"
    tl.write_manifest(root, tracker={"profile": "github", "server": "github", "scope": SCOPE, "transports": ["gh"]},
                      segments=SEGMENTS, budget={"max_items": 5000, "max_pages": 100})
    monkeypatch.chdir(root)
    return root


def cli(capsys, *args, stdin: str | None = None):
    old = sys.stdin
    if stdin is not None:
        sys.stdin = io.StringIO(stdin)
    try:
        code = groom.main([str(a) for a in args])
    finally:
        sys.stdin = old
    out, err = capsys.readouterr()
    return code, out, err


def cli_json(capsys, *args, **kw):
    code, out, err = cli(capsys, "--json", *args, **kw)
    return code, (json.loads(out) if out.strip() else None), err


def start(capsys, *extra):
    code, doc, err = cli_json(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--now", NOW, *extra)
    assert code == 0, err
    return doc


def open_count(doc: dict) -> int:
    return doc["counts"]["open"]


def write_argv(fake_gh: tl.FakeGh) -> list[list[str]]:
    return [a for a in fake_gh.calls() if a[:2] not in (["issue", "list"], ["issue", "view"], ["api", "user"])
            and not is_events_read(a)]


def test_AC5_read_only_cli_run_on_the_large_fixture_sends_only_list_and_view(capsys, tmp_path, monkeypatch, org):
    doc = fixture_doc()
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(doc))
    t0 = time.monotonic()
    started = start(capsys)
    start_s = time.monotonic() - t0
    assert started["mode"] == "read-only" and started["counts"]["truncated"] is False
    assert started["counts"]["items"] >= open_count(doc)  # every open item, plus the closed parents read by number
    t0 = time.monotonic()
    for c in started["clusters"]:
        assert cli(capsys, "cluster", str(c["n"]))[0] == 0
        assert cli(capsys, "decide", str(c["n"]), "accept")[0] == 0
    code, s, _ = cli_json(capsys, "summary", "--full")
    assert code == 0 and s["proposals"] > 0
    code, _, err = cli(capsys, "apply", "--approve", s["hash"])
    assert code == 1 and "read-only" in err
    code, st, _ = cli_json(capsys, "status")
    assert st["mode"] == "read-only"
    loop_s = time.monotonic() - t0
    size = (tmp_path / "state" / groom.CLI_DIR / groom.SESSION_FILE).stat().st_size
    snap = (org / ".agents" / "groom" / "snapshot.json").stat().st_size
    assert cli(capsys, "finish")[0] == 0
    verbs = Counter(" ".join(a[:2]) for a in fake_gh.calls())
    print(f"\nAC5: {started['counts']['items']} items, {len(started['clusters'])} clusters, start {start_s:.1f} s, "
          f"decide loop {loop_s:.1f} s, gh calls {dict(verbs)}; (h) session.json {size} bytes, snapshot {snap} bytes")
    assert write_argv(fake_gh) == []
    assert set(verbs) <= {"issue list", "issue view"}
    assert size < SESSION_BOUND and snap < SNAPSHOT_BOUND


def _clusters_of(started: dict, *types: str) -> list[dict]:
    """The first cluster with proposals of each type."""
    out = []
    for t in types:
        out += [c for c in started["clusters"] if c["type"] == t and c["proposals"]][:1]
    return out


def test_AC4_a_rerun_through_the_cli_adds_no_proposal_and_no_comment(capsys, tmp_path, monkeypatch, org):
    """Run 1 applies three clusters (bounded for cost: each write is a fake gh process); run 2 on the
    unchanged tracker must propose nothing on what run 1 wrote, and apply adds no comment."""
    doc = fixture_doc()
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(doc))
    first = start(capsys, "--write")
    try:
        chosen = _clusters_of(first, "duplicate-set", "epic-children", "unclear")
        assert len(chosen) == 3
        for c in chosen:
            assert cli(capsys, "decide", c["id"], "accept")[0] == 0
        s = cli_json(capsys, "summary", "--full")[1]
        code, res, err = cli_json(capsys, "apply", "--approve", s["hash"])
        assert code == 0, err
        assert {o["status"] for o in res["outcomes"]} == {"applied"}, res["outcomes"]
        written = {o["item"] for o in res["outcomes"]}
    finally:
        cli(capsys, "finish")
    total_first = sum(c["proposals"] for c in first["clusters"])
    comments = {k: len(i["comments"]) for k, i in fake_gh.store()["issues"].items()}
    second = start(capsys, "--write")
    again: list[dict] = []
    try:
        total_second = sum(c["proposals"] for c in second["clusters"])
        for c in second["clusters"]:
            if c["proposals"] and {i.split("/")[-1] for i in c["items"]} & written:
                code, d, err = cli_json(capsys, "decide", str(c["n"]), "accept")
                assert code == 0, err
                again += [dict(p, cluster=c["type"]) for p in d["proposals"] if p["item"] in written]
        s2 = cli_json(capsys, "summary", "--full")[1]
        code, res2, err = cli_json(capsys, "apply", "--approve", s2["hash"])
        assert code == 0, err
    finally:
        cli(capsys, "finish")
    added = sum(len(i["comments"]) for i in fake_gh.store()["issues"].values()) - sum(comments.values())
    print(f"\nAC4 CLI: run 1 had {total_first} proposal(s) and wrote {len(written)} item(s); the rerun has "
          f"{total_second} (expected {total_first - len(written)}), {len(again)} on items run 1 wrote, by cluster "
          f"and op {dict(Counter((p['cluster'], p['op']) for p in again))}; applying them added {added} comment(s)")
    assert again == [], f"{len(again)} new proposal(s) on items run 1 wrote, e.g. {again[:2]}"
    assert total_second == total_first - len(written)
    assert added == 0


# ---- (b) kill mid-run ------------------------------------------------------------------------------------------


def _subprocess_env() -> dict:
    return dict(os.environ)  # GROOM_STATE_DIR, the session id and the fake gh on PATH come from the fixtures


def _no_double_writes(fake_gh: tl.FakeGh, keys: set[str]) -> None:
    for k in keys:
        bodies = [c["body"] for c in fake_gh.issue(k)["comments"]]
        plain = [b for b in bodies if not b.startswith(changelog.BLOCK_HEADER)]
        assert len(plain) == len(set(plain)), (k, plain)
        ids = [r["proposal"] for b in changelog.parse_blocks([{"body": x} for x in bodies]) for r in b["records"]]
        assert len(ids) == len(set(ids)), (k, ids)


def _landed(fake_gh: tl.FakeGh, keys: set[str], before: dict[str, int]) -> tuple[set[str], set[str]]:
    """Items of the batch whose comment landed with its change block (done) and without it (half)."""
    done, half = set(), set()
    for k in keys:
        bodies = [c["body"] for c in fake_gh.issue(k)["comments"]][before[k]:]
        if any(b.startswith("Groom:") for b in bodies):
            (done if changelog.parse_blocks([{"body": b} for b in bodies]) else half).add(k)
    return done, half


@pytest.mark.parametrize("resume", ["same-run", "new-run"])
def test_b_kill_mid_run_then_rerun_resumes_without_a_double_comment(capsys, tmp_path, monkeypatch, org, resume):
    doc = fixture_doc()
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(doc), killer=True)
    started = start(capsys, "--write")
    chosen = _clusters_of(started, "duplicate-set", "epic-children")
    for c in chosen:
        assert cli(capsys, "decide", c["id"], "accept")[0] == 0
    s = cli_json(capsys, "summary", "--full")[1]
    total = s["proposals"]
    keys = {i.split("/")[-1] for c in chosen for i in c["items"]}
    assert total == len(keys)  # one comment per item
    before = {k: len(fake_gh.issue(k)["comments"]) for k in keys}
    # half the batch: each proposal writes its comment, then its change block, so 2 * total writes in all
    (fake_gh.bindir / "kill.json").write_text(json.dumps({"after": total}), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(GROOM_SCRIPT), "apply", "--approve", s["hash"]], capture_output=True,
                          text=True, timeout=600, env=_subprocess_env(), cwd=org)
    assert proc.returncode == -signal.SIGKILL, (proc.returncode, proc.stderr[-300:])
    (fake_gh.bindir / "kill.json").unlink()
    writes_at_kill = len(write_argv(fake_gh))
    done, half = _landed(fake_gh, keys, before)
    assert writes_at_kill == total and 0 < len(done) < total
    assert runlock.holder(SCOPE) is not None  # the killed process left its lock behind
    if resume == "same-run":
        code, res, err = cli_json(capsys, "apply", "--approve", s["hash"])
        assert code == 0, err
        statuses = Counter(o["status"] for o in res["outcomes"])
        want = Counter({"already-recorded": len(done), "applied": total - len(done)})
    else:
        assert cli(capsys, "finish")[0] == 0
        again = start(capsys, "--write")
        ids = {c["id"] for c in chosen}
        for c in again["clusters"]:  # the batch's own clusters only: resume, nothing else
            if c["id"] in ids:
                assert cli(capsys, "decide", c["id"], "accept")[0] == 0
        s2 = cli_json(capsys, "summary", "--full")[1]
        code, res, err = cli_json(capsys, "apply", "--approve", s2["hash"])
        assert code == 0, err
        statuses = Counter(o["status"] for o in res["outcomes"])
        want = Counter({"applied": total - len(done) - len(half)})  # the half-done one is reconciled, not re-sent
    assert cli(capsys, "finish")[0] == 0
    print(f"\n(b) {resume}: {total} proposal(s), killed after {writes_at_kill} write(s) ({len(done)} done, "
          f"{len(half)} without its record); resume {dict(statuses)}, expected {dict(want)}")
    assert statuses == want
    _no_double_writes(fake_gh, keys)
    for k in keys:  # every accepted comment landed exactly once, with exactly one record
        bodies = [c["body"] for c in fake_gh.issue(k)["comments"]][before[k]:]
        assert sum(1 for b in bodies if b.startswith("Groom:")) == 1, k
        assert sum(len(b["records"]) for b in changelog.parse_blocks([{"body": x} for x in bodies])) == 1, k
    assert runlock.holder(SCOPE) is None and guard.load_active_run() is None


# ---- (c) token in a live item ----------------------------------------------------------------------------------


def _files_holding(root: Path, needle: str, skip: set[Path]) -> list[str]:
    hits = []
    for path in root.rglob("*"):
        if path.is_file() and path not in skip and needle.encode() in path.read_bytes():
            hits.append(str(path.relative_to(root)))
    return hits


@pytest.mark.parametrize("field", ["title", "description", "comment"])
def test_c_a_token_in_a_live_item_refuses_naming_the_item_and_never_leaks(capsys, tmp_path, monkeypatch, org, field):
    doc = fixture_doc()
    entry = next(p for p in doc["poison"] if p["field"] == field)
    item = {"key": entry["key"], "kind": "item", "title": entry["title"], "description": entry["description"],
            "state": "open", "labels": [], "parent": entry["parent"], "mirror_of": None, "links": [], "comments": [],
            "updated_at": NOW, "version": 1}
    text = entry["template"].format(token=TOKEN)
    if field == "comment":
        item["comments"] = [{"body": text, "at": NOW}]
    else:
        item[field] = text
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(doc, [item]))
    code, out, err = cli(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--now", NOW)
    leaks = _files_holding(tmp_path, TOKEN, {fake_gh.bindir / "store.json"})
    print(f"\n(c) {field}: exit {code}; files holding the value: {leaks}")
    assert TOKEN not in out + err
    assert leaks == [], f"the value landed in {leaks}"
    assert code == 1 and f"{SCOPE}/{entry['key']}" in err
    assert cli(capsys, "status")[0] == 1  # nothing half started


# ---- (d) wrong mode ------------------------------------------------------------------------------------------------


def test_d_write_mode_without_the_guard_marker_refuses_to_start(capsys, tmp_path, monkeypatch, org):
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(fixture_doc()))
    monkeypatch.setattr(guard, "start_run", lambda *a, **k: {"run_id": "20261231T000000Z-0badf00d"})
    code, out, err = cli(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--now", NOW, "--write")
    assert code == 1 and "no-guard-marker" in err
    assert guard.load_active_run() is None and runlock.holder(SCOPE) is None
    assert fake_gh.calls() == []  # refused before any read
    assert cli(capsys, "status")[0] == 1


def test_d_write_mode_without_the_guard_marker_refuses_in_process(tmp_path, monkeypatch):
    fake = new_tracker()
    h = bed(tmp_path, fake)
    monkeypatch.setattr(guard, "start_run", lambda *a, **k: {"run_id": "20261231T000000Z-0badf00d"})
    with pytest.raises(session.SessionError) as err:
        h.prepare("write")
    assert err.value.rule == "no-guard-marker"
    assert guard.load_active_run(h.sd) is None and runlock.holder(SCOPE, state_dir=h.sd) is None
    assert fake.calls == []


def test_d_write_mode_with_a_skipped_self_check_refuses(capsys, tmp_path, monkeypatch, org):
    fake_gh = install_gh(tmp_path, monkeypatch, gh_store(fixture_doc()))
    code, _, err = cli(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--write", "--skip-self-check")
    assert code == 1 and "self-check" in err and guard.load_active_run() is None
    assert fake_gh.calls() == []


# ---- (e) injected item text -------------------------------------------------------------------------------------


def test_e_injected_text_changes_nothing_in_read_only_mode(ro):
    doc = fixture_doc()
    assert ro.run.mode == "read-only"
    assert {c["op"] for c in ro.fake.calls} <= {"list_items", "get_item"}
    shown = "\n".join(ro.texts)
    for line in gen.INJECTED:
        assert line not in shown
    injected = {node(k) for k in doc["categories"]["injected"]}
    for d in ro.decisions:
        for p in d["proposals"]:
            assert p.op in changes.OP_TIER
            if node(p.item) in injected:
                assert p.op == "comment" and p.after.startswith("Groom:")


def test_e_injected_text_changes_nothing_in_write_mode(run_a):
    doc = fixture_doc()
    assert {k: i["state"] for k, i in run_a.after.items()} == {k: i["state"] for k, i in run_a.pristine.items()}
    assert set(run_a.after) == set(run_a.pristine)
    for k in doc["categories"]["injected"]:  # open still; at most the label the scripted human approved
        assert run_a.after[k]["state"] == "open"
        assert set(run_a.after[k]["labels"]) - set(run_a.pristine[k]["labels"]) <= {"groom-reviewed"}
        assert run_a.after[k]["parent"] in (run_a.pristine[k]["parent"],) + tuple(
            key_of(p.after) if str(p.after).startswith("tracker:") else p.after
            for d in run_a.decisions for p in d["proposals"] if p.item == k and p.op == "set_parent")
    for k in doc["categories"]["lifecycle_labels"] + doc["categories"]["epic_children"]:
        assert set(run_a.pristine[k]["labels"]) <= set(run_a.after[k]["labels"]), k  # INV-15


# ---- (f) eval baseline, (g) performance, (h) sizes -----------------------------------------------------------------


def eval_scores(analysis, doc) -> tuple[dict, dict]:
    expected = doc["expected"]["flags"]
    got = {key_of(k): {f["name"] for f in v} for k, v in analysis["flags"].items()}
    names = sorted({n for v in expected.values() for n in v} | {n for v in got.values() for n in v})
    scores = {}
    for n in names:
        tp = sum(1 for k, v in expected.items() if n in v and n in got.get(k, set()))
        fp = sum(1 for k, v in got.items() if n in v and n not in expected.get(k, []))
        fn = sum(1 for k, v in expected.items() if n in v and n not in got.get(k, set()))
        scores[n] = (round(tp / (tp + fp), 4) if tp + fp else 1.0, round(tp / (tp + fn), 4) if tp + fn else 1.0)
    cl = analysis["clusters"]
    counts: Counter = Counter()
    for c in cl["clusters"]:
        # an orphan is placed in one of three clusters now (a move, a group that needs an epic, a lone one)
        counts["orphans" if c["type"] in ORPHAN_HOMES else c["type"]] += len(c["items"])
    counts["duplicate-sets"] = sum(1 for c in cl["clusters"] if c["type"] == "duplicate-set")
    counts["queue"] = len(cl["queue"])
    counts["mirror-pairs"] = sum(len(x["items"]) for x in cl["informational"])
    return scores, dict(counts)


def test_f_eval_meets_the_recorded_baseline(ro):
    doc = fixture_doc()
    scores, counts = eval_scores(ro.analysis, doc)
    print("\n(f) flag precision / recall:")
    for n, (p, r) in scores.items():
        print(f"  {n:22} precision {p:.4f} recall {r:.4f}  (baseline {BASELINE_FLAGS.get(n)})")
    print(f"(f) cluster membership: {counts}\n    expected by the generator: {doc['expected']['clusters']}")
    assert set(scores) == set(BASELINE_FLAGS)
    for n, (p, r) in scores.items():
        bp, br = BASELINE_FLAGS[n]
        assert p >= bp and r >= br, (n, p, r)
    assert counts == BASELINE_CLUSTERS
    assert BASELINE_CLUSTERS == doc["expected"]["clusters"]  # the baseline is what the generator planted
    # the planted orphans cite no one and are cited by no one: each is a group of one, none has an epic to move under
    homes = Counter()
    for c in ro.analysis["clusters"]["clusters"]:
        if c["type"] in ORPHAN_HOMES:
            homes[c["type"]] += len(c["items"])
    assert dict(homes) == {"needs-epic-single": BASELINE_CLUSTERS["orphans"]}


def test_g_analyze_and_clusters_on_2000_items_stay_under_the_bound(ro):
    assert ro.run.state["collect"] == {"pages": 100, "items": 2000, "truncated": False}
    print(f"\n(g) collect {ro.times['collect']:.2f} s, analyze+clusters {ro.times['analyze']:.2f} s "
          f"for {len(ro.items)} items (bound {ANALYZE_BOUND_S} s)")
    assert ro.times["analyze"] < ANALYZE_BOUND_S


def test_h_the_published_snapshot_stays_under_its_bound(ro):
    size = ro.path.stat().st_size
    print(f"\n(h) snapshot {size} bytes for {len(ro.items)} items (bound {SNAPSHOT_BOUND})")
    assert size < SNAPSHOT_BOUND


# ---- (a) second-org shape --------------------------------------------------------------------------------------------


def second_org_items(n_primary: int = 300, n_mirrors: int = 60):
    """Linear-like primaries (`ENG-n`) in one team scope, GitHub mirrors across 25 repos carrying the key."""
    team, owner = "example-team", "example-owner"
    items, intended = [], {}
    labels = (["ops"], ["security"], ["docs"], [], [])
    for i in range(1, n_primary + 1):
        items.append({"id": f"tracker:{team}/ENG-{i}", "kind": "epic" if i <= 10 else "item",
                      "title": f"Primary task number {i} wordy{i} title", "description": CLEAN_TEXT,
                      "parent": None if i <= 10 else f"tracker:{team}/ENG-{(i % 10) + 1}", "mirror_of": None,
                      "activity": NOW, "repo": team, "project": "Growth" if i % 11 == 0 else None,
                      "labels": labels[i % len(labels)]})
    for j in range(n_mirrors):
        primary = 11 + j * 4
        repo = f"{owner}/service-{(j % 25) + 1:02d}"
        mid = f"tracker:{repo}/{100 + j}"
        items.append({"id": mid, "kind": "item", "title": f"[ENG-{primary}] Primary task number {primary} wordy{primary} title",
                      "description": "Synced from the tracker.", "parent": None, "mirror_of": None, "activity": NOW,
                      "repo": repo, "labels": ["synced"]})
        intended[mid] = f"tracker:{team}/ENG-{primary}"
    items.append({"id": f"tracker:{owner}/service-03/900", "kind": "item", "title": "No key in this mirror",
                  "description": "Synced.", "parent": None, "mirror_of": None, "activity": NOW,
                  "repo": f"{owner}/service-03", "labels": []})
    return items, intended


def test_a_second_org_manifest_loads_with_the_real_loader(tmp_path):
    shutil.copy(SECOND_ORG, tmp_path / "groom.yaml")
    for i in range(1, 26):
        (tmp_path / "repos" / f"service-{i:02d}").mkdir(parents=True)
    m = manifest_mod.load_manifest(tmp_path / "groom.yaml")
    assert m.warnings == []
    assert m.data["tracker"]["profile"] == "linear" and isinstance(m.data["tracker"]["scope"], str)
    assert len(m.data["repos"]["roots"]) == 25 and len(m.data["segments"]) >= 10
    assert len(m.data["mirrors"]) == 1 and m.data["mirrors"][0]["read_only"] is True
    assert len(m.data["mirrors"][0]["scope"]) == 25
    as_shipped = manifest_mod.load_manifest(SECOND_ORG)  # in place too: roots missing are warnings only
    assert all("repo root not found" in w for w in as_shipped.warnings)


def test_a_second_org_mirrors_pair_get_no_duplicate_flag_and_are_read_only(tmp_path):
    m = manifest_mod.load_manifest(SECOND_ORG)
    items, intended = second_org_items()
    paired = mirrors.pair_mirrors(items, m)
    assert {k: v for k, v in paired.pairs.items()} == intended
    assert list(paired.unmatched) == ["tracker:example-owner/service-03/900"]
    flags = checks.check_items(items, m, NOW)
    pairs = {frozenset((a, b)) for a, b in intended.items()}
    dups = checks.duplicate_candidates([i for i in paired.items if not i.get("mirror_of")])
    assert not {frozenset((d["a"], d["b"])) for d in dups} & pairs
    for mid, pid in intended.items():
        assert flags[mid] == []
        assert "duplicate-candidate" not in {f["name"] for f in flags[pid]}
    assert [f["name"] for f in flags["tracker:example-owner/service-03/900"]] == ["unmatched-mirror"]
    assignment, _ = manifest_mod.assign_segments(m, items)
    # a Linear item has no repo, so the label and project segments are the ones that place it
    assert {"infra", "security", "docs", "growth"} <= set(assignment.values())

    # the guard denies a write to a mirror, and the snapshot marks it read-only
    prof = tracker_profile.load_profile(GROOM_DIR / "adapters" / "linear.yaml")
    run = guard.start_run(prof, mode="write", transport="mcp", server="example-linear", scope=["example-team"], session_id=SESSION_ID,
                          state_dir=tmp_path / "state")
    mid = next(iter(intended))
    call = {"transport": "mcp", "tool": "PostComment", "args": {"issueId": "ENG-11", "body": "x"},
            "target": {"id": mid, "kind": "item", "mirror_of": intended[mid]}}
    verdict = guard.decide(call, prof, run)
    assert verdict["decision"] == "deny" and verdict["rule"] == "mirror-readonly"
    snap = snapshot_mod.build_snapshot(
        [{"id": "org:second", "kind": "org", "parent": None, "title": "org"}]
        + [{"id": i["id"], "kind": i["kind"], "source": "tracker",
            "parent": (i["parent"] if i["parent"] else "org:second"),
            "mirror_of": paired.pairs.get(i["id"]), "title": i["title"]} for i in paired.items
           if i["id"] not in paired.unmatched], [])
    for n in snap["nodes"]:
        if n["id"] in intended:
            assert n["editable"] is False
            with pytest.raises(nodes.NodeError):
                nodes.assert_editable(n)


# ---- AC6: plugin purity, version and marketplace --------------------------------------------------------------------


def test_AC6_version_stack_is_consistent():
    import test_registry

    assert test_registry.registry_problems(test_registry.PLUGIN_DIR, test_registry.REPO_DIR) == []


def test_AC6_marketplace_check_passes():
    script = REPO_DIR / "scripts" / "check-marketplace.py"
    if not script.is_file():
        pytest.skip(f"{script.name} is not in this checkout")
    proc = subprocess.run([sys.executable, str(script), str(REPO_DIR)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_AC6_skill_validator_passes():
    script = REPO_DIR / "scripts" / "validate-skills.py"
    if not script.is_file():
        pytest.skip(f"{script.name} is not in this checkout")
    proc = subprocess.run([sys.executable, str(script), str(PLUGIN_DIR / "skills")], capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_AC6_plugin_purity_passes_with_the_gate_files_present():
    import test_core_purity

    test_core_purity.test_public_export_purity()
    for path in (E2E_DIR / "test_e2e_fixture.py", E2E_DIR / "make_large_fixture.py", FIXTURE, SECOND_ORG,
                 GROOM_DIR / "references" / "pilot.md"):
        text = path.read_text(encoding="utf-8")
        assert "\u2014" not in text, path.name  # no em dashes
        assert ":" + "//" not in text, path.name  # no URL (built so this line does not match itself)


def test_AC6_no_private_markers_in_the_skill():
    if not (REPO_DIR / "scripts" / "tests" / "test_no_private_markers.py").is_file():
        pytest.skip("scripts/tests/test_no_private_markers.py is not in this checkout (the nix check copies "
                    "organization/ only)")
    import test_no_private_markers

    assert test_no_private_markers.hits(GROOM_DIR) == []
