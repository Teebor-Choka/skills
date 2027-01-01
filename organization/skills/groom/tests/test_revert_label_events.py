"""The revert removes a label only while the item's own event history says groom's `add_label` is the last
change to it.

GitHub's events cannot tell groom from a person (one login), so the rule is a time window: the LAST event for the
label must be a `labeled` one inside the window of the run's apply of that change, plus or minus
`revert.LABEL_WINDOW_TOLERANCE`. A removal and a later re-add by a person, an `unlabeled` last, no event at all, or a
history that cannot be read: nothing is removed, and the label is listed for a manual look with a reason.
The decision is tested on synthetic events first, then end to end through the fake `gh` (`test_live_gh.py`).
"""

from __future__ import annotations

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
import revert  # noqa: E402
import session  # noqa: E402
from test_live_gh import LOGIN, gh, isolated, prepare  # noqa: E402,F401
from test_remove_label import ITEM, add_labels, labels_of  # noqa: E402

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
LABEL = "groom-reviewed"
TOL = revert.LABEL_WINDOW_TOLERANCE
CHANGED = "label was changed after groom added it; left as is"
NO_EVENT = "no label event found for it; left as is"
UNVERIFIED = "label time cannot be checked against a log stamped at batch start; left as is"


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ev(kind: str, seconds: float, label: str = LABEL) -> dict:
    return {"event": kind, "label": label, "at": iso(T0 + timedelta(seconds=seconds))}


def log_apply(sd, *, at: datetime = T0, pending_at: datetime | None = None, applied_at: datetime | None = None,
              label: str = LABEL, item: str = "24", run: str = "run-a", proposal: str = "p-0123456789abcdef") -> None:
    """The local log of run `run` applying `add_label`: the record is stamped `at` (the batch start), the `pending`
    line `pending_at` (the write start; default 2 s after `at`, as a run that stamps log lines at write time leaves
    it) and the `applied` line `applied_at` (default the pending time). `pending_at=at` is the shape a run before
    8.9.2 left, with every line stamped at the batch start."""
    rec = {"proposal": proposal, "run_id": run, "item": item, "op": "add_label", "field": "labels", "before": None,
           "after": label, "tier": "additive", "decision_id": "d1", "at": iso(at)}
    pending = pending_at or at + timedelta(seconds=2)
    changelog.append(run, "pending", rec, at=iso(pending), state_dir=sd)
    changelog.append(run, "applied", rec, at=iso(applied_at or pending), state_dir=sd)


class Reader:
    """A `label_events` reader that counts its calls."""

    def __init__(self, events):
        self.events, self.calls = events, []

    def __call__(self, key):
        self.calls.append(key)
        if isinstance(self.events, Exception):
            raise self.events
        return self.events


def plan(sd, events, *, labels=(LABEL, "other"), reader=True):
    item = {"id": "24", "labels": list(labels), "comments": []}
    rd = Reader(events)
    kw = {"label_events": rd} if reader else {}
    got = revert.plan_revert("run-a", {"24": item}, revert_run_id="run-b", state_dir=sd, **kw)
    return got, rd


def removals(p):
    return [(x.item, x.op, x.after) for x in p.proposals]


def manual_labels(p):
    return [m for m in p.manual if m["op"] == "add_label"]


@pytest.fixture
def sd(tmp_path):
    return tmp_path / "state"


# ---- the window -----------------------------------------------------------------------------------------------


def test_the_tolerance_is_a_named_constant_of_two_minutes():
    assert revert.LABEL_WINDOW_TOLERANCE == 120


def test_a_label_still_groom_s_is_removed(sd):
    log_apply(sd)
    p, rd = plan(sd, [ev("labeled", 3)])
    assert removals(p) == [("24", "remove_label", LABEL)] and manual_labels(p) == [] and rd.calls == ["24"]


@pytest.mark.parametrize("offset, planned", [(-TOL, True), (-TOL - 1, False), (0, True), (TOL + 2, True), (TOL + 3, False)])
def test_the_window_is_the_apply_time_plus_or_minus_the_tolerance(sd, offset, planned):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", offset)])
    assert bool(p.proposals) is planned
    assert [m["reason"] for m in manual_labels(p)] == ([] if planned else [CHANGED])


def test_a_long_batch_still_works_because_each_change_s_own_pending_line_is_its_write_time(sd):
    """The record keeps the batch start, but the `pending` line of a change is stamped when its write starts, so the
    window of a change late in a long batch is anchored there (batch start to write start, plus the tolerance). Only
    the first `pending` line bounds it: a late `applied` line (a resumed apply, a reconcile from a later run) is
    stamped when that happened and widens nothing."""
    log_apply(sd, at=T0, pending_at=T0 + timedelta(seconds=300))
    assert removals(plan(sd, [ev("labeled", 340)])[0]) == [("24", "remove_label", LABEL)]
    assert removals(plan(sd, [ev("labeled", 300 + TOL)])[0]) == [("24", "remove_label", LABEL)]  # the edge: pending + tolerance
    assert plan(sd, [ev("labeled", 300 + TOL + 1)])[0].proposals == []


def test_a_late_applied_line_does_not_stretch_the_window_over_a_person_s_relabel(sd):
    """A resumed apply or a reconcile stamps an `applied` line days later; a person's unlabel and relabel inside that
    stretch must not read as groom's add."""
    rec_at = datetime(2026, 12, 1, 9, 59, 58, tzinfo=timezone.utc)
    log_apply(sd, at=rec_at, pending_at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc),
              applied_at=datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc))
    history = [{"event": "labeled", "label": LABEL, "at": "2026-12-01T10:00:01Z"},
               {"event": "unlabeled", "label": LABEL, "at": "2026-12-02T08:00:00Z"},
               {"event": "labeled", "label": LABEL, "at": "2026-12-02T12:00:00Z"}]
    p, _ = plan(sd, history)
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]
    assert removals(plan(sd, history[:1])[0]) == [("24", "remove_label", LABEL)]  # groom's own add still is


def test_the_same_scenario_with_every_line_stamped_at_the_batch_start_is_also_left_as_is(sd):
    t = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    log_apply(sd, at=t, pending_at=t, applied_at=datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc))
    p, _ = plan(sd, [{"event": "labeled", "label": LABEL, "at": "2026-12-01T10:00:01Z"},
                     {"event": "unlabeled", "label": LABEL, "at": "2026-12-02T08:00:00Z"},
                     {"event": "labeled", "label": LABEL, "at": "2026-12-02T12:00:00Z"}])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_a_log_with_no_pending_line_is_windowed_by_the_record_stamp_alone(sd):
    rec = {"proposal": "p-0123456789abcdef", "run_id": "run-a", "item": "24", "op": "add_label", "field": "labels",
           "before": None, "after": LABEL, "tier": "additive", "decision_id": "d1", "at": iso(T0)}
    changelog.append("run-a", "applied", rec, at=iso(T0 + timedelta(days=2)), state_dir=sd)
    assert removals(plan(sd, [ev("labeled", 5)])[0]) == [("24", "remove_label", LABEL)]
    assert plan(sd, [ev("labeled", TOL + 1)])[0].proposals == []


# ---- the reason names what was found -------------------------------------------------------------------------------


def test_no_event_at_all_for_the_label_is_not_reported_as_a_change(sd):
    log_apply(sd)
    for events in ([], [ev("labeled", 3, "another-label")]):
        p, _ = plan(sd, events)
        assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [NO_EVENT]


def test_a_write_after_the_window_in_a_log_stamped_at_batch_start_is_unverifiable_not_a_change(sd):
    """Before 8.9.2 every log line carried the batch start: a label written 3 minutes into a batch looks late, and
    nothing says anyone changed it."""
    log_apply(sd, pending_at=T0)
    p, _ = plan(sd, [ev("labeled", 180)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [UNVERIFIED]
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 400), ev("labeled", 500)])  # a removal is a change in any log
    assert [m["reason"] for m in manual_labels(p)] == [CHANGED]
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 30)])
    assert [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_a_late_label_in_a_log_stamped_at_the_write_is_a_change(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3600)])
    assert [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_a_label_removed_and_added_again_later_is_left_as_is(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 600), ev("labeled", 1200)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]
    assert [m["item"] for m in manual_labels(p)] == ["24"]


def test_a_label_added_again_after_the_window_with_no_removal_is_left_as_is(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3), ev("labeled", 3600)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_an_unlabeled_last_event_is_left_as_is(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 30)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_no_event_for_the_label_is_left_as_is(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3, "another-label")])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [NO_EVENT]
    p, _ = plan(sd, [])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [NO_EVENT]


def test_an_older_runs_labeled_event_before_the_window_is_not_this_runs(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", -86400)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_an_older_run_s_event_followed_by_this_runs_is_this_runs(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", -86400), ev("unlabeled", -3600), ev("labeled", 2)])
    assert removals(p) == [("24", "remove_label", LABEL)]


def test_the_last_event_is_the_latest_by_time_not_the_first_in_the_reply(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("unlabeled", 600), ev("labeled", 3)])  # replied out of order
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


@pytest.mark.parametrize("seen", [LABEL.upper(), f"  {LABEL}  ", "Groom-Reviewed\t"])
def test_a_label_name_matches_casefolded_and_trimmed_as_github_does(sd, seen):
    log_apply(sd)
    assert removals(plan(sd, [ev("labeled", 3, seen)])[0]) == [("24", "remove_label", LABEL)]
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 600, seen)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] == [CHANGED]


def test_another_labels_later_event_does_not_count(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3), ev("unlabeled", 600, "other"), ev("labeled", 900, "other")])
    assert removals(p) == [("24", "remove_label", LABEL)]


def test_a_log_line_is_stamped_as_written_and_a_fixed_clock_stays_fixed(sd):
    """The window of a long batch rests on this: the record keeps the batch stamp, the log line the write time."""
    live = changes._engine({}, "gh", None, sd, None, (), None)
    live.at = "2020-01-01T00:00:00+00:00"
    live.log("run-a", "applied", {"item": "1", "proposal": "p-0123456789abcdef"})
    fixed = changes._engine({}, "gh", None, sd, None, (), T0)
    fixed.log("run-b", "applied", {"item": "1", "proposal": "p-0123456789abcdef"})
    (a,), (b,) = (changelog.read_log(r, state_dir=sd) for r in ("run-a", "run-b"))
    assert abs((datetime.now(timezone.utc) - datetime.fromisoformat(a["at"])).total_seconds()) < 30
    assert b["at"] == T0.isoformat(timespec="seconds")


# ---- fail closed ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("events", [None, RuntimeError("boom"), "not a list", {"event": "labeled"}, [None],
                                    [{"event": "labeled", "label": LABEL}], [{"event": "labeled", "label": LABEL, "at": "soon"}],
                                    [{"event": "labeled", "label": 5, "at": iso(T0)}],
                                    [{"event": "flagged", "label": LABEL, "at": iso(T0)}]])
def test_a_history_that_cannot_be_read_removes_nothing_and_says_why(sd, events):
    log_apply(sd)
    p, _ = plan(sd, events)
    assert p.proposals == []
    (m,) = manual_labels(p)
    assert m["item"] == "24" and "could not be read" in m["reason"] and "left as is" in m["reason"]


def test_no_reader_is_the_same_as_an_unreadable_history(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3)], reader=False)
    assert p.proposals == [] and "could not be read" in manual_labels(p)[0]["reason"]


def test_an_unreadable_apply_time_removes_nothing(sd):
    log_apply(sd)
    path = changelog.log_path("run-a", state_dir=sd)
    path.write_text(path.read_text(encoding="ascii").replace(iso(T0), "sometime"), encoding="ascii")
    p, _ = plan(sd, [ev("labeled", 3)])
    assert p.proposals == [] and [m["reason"] for m in manual_labels(p)] and "left as is" in manual_labels(p)[0]["reason"]


def test_only_one_manual_line_per_label_not_also_the_generic_one(sd):
    log_apply(sd)
    p, _ = plan(sd, [ev("labeled", 3), ev("labeled", 3600)])
    assert len([m for m in p.manual if m["item"] == "24"]) == 1


# ---- what the history is not asked for -------------------------------------------------------------------------


def test_a_label_that_is_already_gone_reads_no_history(sd):
    log_apply(sd)
    p, rd = plan(sd, [ev("labeled", 3)], labels=("other",))
    assert p.proposals == [] and rd.calls == [] and any("already gone" in n for n in p.notes)


def test_the_history_is_read_once_per_item_however_many_labels_it_has(sd):
    log_apply(sd, label="a", proposal="p-aaaaaaaaaaaaaaaa")
    log_apply(sd, label="b", proposal="p-bbbbbbbbbbbbbbbb")
    item = {"id": "24", "labels": ["a", "b"], "comments": []}
    rd = Reader([ev("labeled", 1, "a"), ev("labeled", 2, "b")])
    got = revert.plan_revert("run-a", {"24": item}, revert_run_id="run-b", state_dir=sd, label_events=rd)
    assert sorted(removals(got)) == [("24", "remove_label", "a"), ("24", "remove_label", "b")] and rd.calls == ["24"]


def test_an_item_with_no_label_to_remove_reads_no_history(sd):
    rec = {"proposal": "p-0123456789abcdef", "run_id": "run-a", "item": "24", "op": "comment", "field": "comments",
           "before": None, "after": "note", "tier": "additive", "decision_id": "d", "at": iso(T0)}
    changelog.append("run-a", "applied", rec, at=iso(T0), state_dir=sd)
    rd = Reader([])
    got = revert.plan_revert("run-a", {"24": {"id": "24", "labels": [LABEL], "comments": []}}, revert_run_id="run-b",
                             state_dir=sd, label_events=rd)
    assert rd.calls == [] and got.proposals == []


# ---- end to end through the fake gh ------------------------------------------------------------------------------


def run_revert(tmp_path, source):
    undo = prepare(tmp_path, "write")
    ex = session.GhExecutor(undo)
    session.analyze(undo, session.collect(undo, ex))
    items = {i["id"]: i for i in undo.state["items"].values()}
    got = revert.plan_revert(source.run_id, items, revert_run_id=undo.run_id, author_ids={LOGIN},
                             label_events=session.label_events_reader(undo, ex))
    return undo, got


def test_a_label_the_run_added_is_removed_after_reading_only_the_events(tmp_path, gh):
    run, _ = add_labels(tmp_path, gh, ("groom-reviewed",))
    before = len(gh.calls())
    undo, got = run_revert(tmp_path, run)
    try:
        assert removals(got) == [(ITEM, "remove_label", "groom-reviewed")]
        issued = gh.calls()[before:]
        assert [c for c in issued if c[:2] == ["api", "-X"]] == [["api", "-X", "GET", f"repos/{gh.store()['scope']}/issues/{ITEM}/events", "--paginate"]]
        assert not [c for c in issued if c[:2] == ["issue", "edit"]]  # planning wrote nothing
    finally:
        session.finish(undo)


def test_a_person_re_adding_the_label_after_the_run_keeps_it(tmp_path, gh):
    run, _ = add_labels(tmp_path, gh, ("groom-reviewed",))
    later = iso(datetime.now(timezone.utc) + timedelta(hours=1))
    gh.add_event(ITEM, "unlabeled", "groom-reviewed", iso(datetime.now(timezone.utc) + timedelta(minutes=30)))
    gh.add_event(ITEM, "labeled", "groom-reviewed", later)
    undo, got = run_revert(tmp_path, run)
    try:
        assert got.proposals == [] and CHANGED in [m["reason"] for m in got.manual]
        assert "groom-reviewed" in labels_of(gh)
    finally:
        session.finish(undo)


def test_an_older_run_s_event_in_the_history_is_not_this_run_s(tmp_path, gh):
    run, _ = add_labels(tmp_path, gh, ("groom-reviewed",))
    gh.set_events(ITEM, [dict(e, created_at=iso(datetime.now(timezone.utc) - timedelta(days=1))) for e in gh.events(ITEM)])
    undo, got = run_revert(tmp_path, run)
    try:
        assert got.proposals == [] and CHANGED in [m["reason"] for m in got.manual]
    finally:
        session.finish(undo)


def test_events_over_several_pages_are_all_read(tmp_path, gh):
    run, _ = add_labels(tmp_path, gh, ("groom-reviewed", "needs-triage"))
    old = iso(datetime.now(timezone.utc) - timedelta(days=2))
    gh.set_events(ITEM, [{"event": "labeled", "created_at": old, "label": {"name": f"x{n}"}} for n in range(5)]
                  + gh.events(ITEM), page=2)
    undo, got = run_revert(tmp_path, run)
    try:
        assert sorted(x.after for x in got.proposals) == ["groom-reviewed", "needs-triage"]
    finally:
        session.finish(undo)


@pytest.mark.parametrize("behaviour", ["events-fail", "events-garbage"])
def test_an_events_read_that_fails_leaves_the_label_for_a_manual_look(tmp_path, gh, behaviour):
    run, _ = add_labels(tmp_path, gh, ("groom-reviewed",))
    undo = prepare(tmp_path, "write")
    ex = session.GhExecutor(undo)
    session.analyze(undo, session.collect(undo, ex))
    gh.behave(behaviour)
    try:
        items = {i["id"]: i for i in undo.state["items"].values()}
        got = revert.plan_revert(run.run_id, items, revert_run_id=undo.run_id, author_ids={LOGIN},
                                 label_events=session.label_events_reader(undo, ex))
        assert got.proposals == [] and any("could not be read" in m["reason"] for m in got.manual)
    finally:
        session.finish(undo)
