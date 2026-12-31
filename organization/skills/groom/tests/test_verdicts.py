"""The local verdict store: an append-only file of human verdicts (`dismiss`), never sent to the tracker.

Records hold ids, hashes and timestamps only (no item text), pass the secret scan, and are withdrawn by
a tombstone line, never by rewriting the file.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import secretscan  # noqa: E402
import verdicts  # noqa: E402

ITEM = "tracker:example-owner/example-repo/24"
NOW = "2026-12-01T12:00:00+00:00"
LATER = "2026-12-11T12:00:00+00:00"


def record(**over):
    base = dict(item=ITEM, kind="proposal", cluster="unclear", fingerprint="f" * 16, flags=["no-acceptance"],
                content="c" * 16, activity="2026-11-01T00:00:00+00:00", run="ro-1", decision="ro-1-d1", at=NOW)
    base.update(over)
    return verdicts.make_record(**base)


def test_append_then_load_returns_the_record_and_the_file_is_one_json_line(tmp_path):
    rec = record()
    verdicts.append(tmp_path, [rec])
    lines = (tmp_path / verdicts.FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0]) == rec
    store = verdicts.load(tmp_path)
    assert [r["id"] for r in store.active()] == [rec["id"]] and store.warnings == []


def test_a_missing_file_is_an_empty_store(tmp_path):
    store = verdicts.load(tmp_path)
    assert store.active() == [] and store.warnings == []


def test_withdraw_appends_a_tombstone_and_keeps_the_original_line(tmp_path):
    rec = record()
    verdicts.append(tmp_path, [rec])
    before = (tmp_path / verdicts.FILE).read_text(encoding="utf-8")
    verdicts.withdraw(tmp_path, [rec["id"]], run="ro-2", at=LATER)
    after = (tmp_path / verdicts.FILE).read_text(encoding="utf-8")
    assert after.startswith(before) and len(after.splitlines()) == 2
    assert verdicts.load(tmp_path).active() == []


def test_withdrawing_an_unknown_id_is_refused_and_writes_nothing(tmp_path):
    verdicts.append(tmp_path, [record()])
    with pytest.raises(verdicts.VerdictError, match="no verdict"):
        verdicts.withdraw(tmp_path, ["v-nope"], run="ro-2", at=LATER)
    assert len((tmp_path / verdicts.FILE).read_text(encoding="utf-8").splitlines()) == 1


def test_a_secret_shaped_field_is_refused_and_nothing_is_written(tmp_path):
    secret = "ghp_" + "a" * 36
    for field in ("item", "run", "decision", "cluster"):
        with pytest.raises(verdicts.VerdictError, match="secret-shaped"):
            verdicts.append(tmp_path, [record(**{field: secret})])
    assert not (tmp_path / verdicts.FILE).exists()


def test_the_error_never_echoes_the_secret_value(tmp_path):
    secret = "ghp_" + "a" * 36
    with pytest.raises(verdicts.VerdictError) as err:
        verdicts.append(tmp_path, [record(run=secret)])
    assert secret not in str(err.value)


def test_a_written_file_passes_the_secret_scan(tmp_path):
    verdicts.append(tmp_path, [record(), record(item=ITEM + "5", kind="stale", cluster="stale-batch")])
    assert secretscan.scan_text((tmp_path / verdicts.FILE).read_text(encoding="utf-8")) == []


def test_an_unreadable_line_is_skipped_with_a_warning_not_trusted(tmp_path):
    rec = record()
    verdicts.append(tmp_path, [rec])
    with open(tmp_path / verdicts.FILE, "a", encoding="utf-8") as fh:
        fh.write("{not json\n" + json.dumps({"v": 99, "op": "dismiss"}) + "\n")
    store = verdicts.load(tmp_path)
    assert [r["id"] for r in store.active()] == [rec["id"]]
    assert len(store.warnings) == 2 and all("verdicts" in w for w in store.warnings)


def test_content_hash_follows_title_description_and_parent_only():
    base = {"title": "t", "description": "d", "parent": "p", "labels": ["x"], "activity": "a"}
    h = verdicts.content_hash(base)
    assert verdicts.content_hash(dict(base, labels=["y"], activity="b")) == h
    for field in ("title", "description", "parent"):
        assert verdicts.content_hash(dict(base, **{field: "changed"})) != h


# ---- effect -----------------------------------------------------------------------------------------


def item(**over):
    return dict({"content": "c" * 16, "activity": "2026-11-01T00:00:00+00:00"}, **over)


def test_an_unchanged_item_keeps_its_proposal_verdict_active():
    effect = verdicts.effects([record()], {ITEM: item()}, now=NOW, stale_days=90)
    assert effect.dismissed == {ITEM: {"f" * 16: effect.dismissed[ITEM]["f" * 16]}}
    assert effect.active == 1 and effect.lifted == 0


def test_new_activity_after_the_verdict_lifts_a_proposal_verdict():
    effect = verdicts.effects([record()], {ITEM: item(activity="2026-11-20T00:00:00+00:00")}, now=NOW, stale_days=90)
    assert effect.dismissed == {} and effect.lifted == 1 and effect.active == 0


def test_changed_content_lifts_a_proposal_verdict():
    effect = verdicts.effects([record()], {ITEM: item(content="d" * 16)}, now=NOW, stale_days=90)
    assert effect.dismissed == {} and effect.lifted == 1


def test_activity_that_appears_where_there_was_none_lifts():
    effect = verdicts.effects([record(activity=None)], {ITEM: item()}, now=NOW, stale_days=90)
    assert effect.dismissed == {} and effect.lifted == 1


def test_a_stale_verdict_sets_the_floor_of_the_activity_clock_and_is_never_a_suppression():
    rec = record(kind="stale", cluster="stale-batch", flags=["stale"])
    effect = verdicts.effects([rec], {ITEM: item(activity="2026-01-01T00:00:00+00:00")}, now=NOW, stale_days=90)
    assert effect.dismissed == {} and effect.stale_floor == {ITEM: NOW} and effect.active == 1


def test_a_stale_verdict_older_than_stale_days_has_expired():
    rec = record(kind="stale", cluster="stale-batch", flags=["stale"])
    effect = verdicts.effects([rec], {ITEM: item()}, now="2027-03-15T00:00:00+00:00", stale_days=90)
    assert effect.stale_floor == {} and effect.active == 0 and effect.expired == 1


def test_the_latest_stale_verdict_wins_the_floor():
    first = record(kind="stale", cluster="stale-batch", at=NOW, decision="d1")
    second = record(kind="stale", cluster="stale-batch", at=LATER, decision="d2")
    effect = verdicts.effects([first, second], {ITEM: item()}, now=LATER, stale_days=90)
    assert effect.stale_floor == {ITEM: LATER}


def test_a_verdict_for_an_item_not_in_the_run_is_ignored():
    effect = verdicts.effects([record()], {}, now=NOW, stale_days=90)
    assert effect.dismissed == {} and effect.stale_floor == {} and effect.active == 0


# ---- review findings ---------------------------------------------------------------------------------------


def test_a_stale_verdict_dated_after_now_has_expired_not_pushed_the_clock_into_the_future():
    rec = record(kind="stale", cluster="stale-batch", at="2031-01-01T00:00:00+00:00")
    effect = verdicts.effects([rec], {ITEM: item()}, now=NOW, stale_days=90)
    assert effect.stale_floor == {} and effect.expired == 1 and effect.active == 0


@pytest.mark.parametrize("damage", [
    {"at": None}, {"at": "not a time"}, {"fingerprint": None}, {"fingerprint": "xyz"}, {"id": "v-zz"},
    {"cluster": "no-such-cluster"}, {"content": None}, {"run": 5},
])
def test_a_line_with_a_wrong_field_is_skipped_with_a_warning_never_trusted(tmp_path, damage):
    good = record()
    bad = dict(record(item=ITEM + "9"), **damage)
    path = tmp_path / verdicts.FILE
    path.write_text(json.dumps(good) + "\n" + json.dumps(bad) + "\n", encoding="utf-8")
    store = verdicts.load(tmp_path)
    assert [r["id"] for r in store.active()] == [good["id"]] and len(store.warnings) == 1
    verdicts.effects(store.active(), {ITEM: item()}, now=NOW, stale_days=90)  # never raises


def test_prepare_checks_every_record_before_anything_is_written(tmp_path):
    secret = "ghp_" + "a" * 36
    ok = record()
    with pytest.raises(verdicts.VerdictError):
        verdicts.check([ok, record(run=secret)])
    assert not (tmp_path / verdicts.FILE).exists()


# ---- status ---------------------------------------------------------------------------------------------------


def test_each_verdict_gets_one_status_and_the_counts_follow_it():
    stale = record(kind="stale", cluster="stale-batch", flags=["stale"], item=ITEM + "1", decision="d1")
    old = record(kind="stale", cluster="stale-batch", flags=["stale"], item=ITEM + "2", decision="d2", at="2026-01-01T00:00:00+00:00")
    changed = record(item=ITEM + "3", decision="d3")
    kept = record(item=ITEM + "4", decision="d4")
    items = {ITEM + "1": item(), ITEM + "2": item(), ITEM + "3": item(content="d" * 16), ITEM + "4": item()}
    effect = verdicts.effects([stale, old, changed, kept], items, now=NOW, stale_days=90)
    assert effect.statuses == {stale["id"]: "active", old["id"]: "expired", changed["id"]: "lifted", kept["id"]: "active"}
    assert (effect.active, effect.lifted, effect.expired) == (2, 1, 1)


def test_a_verdict_for_an_item_not_in_the_run_has_the_status_absent_and_is_not_counted():
    rec = record()
    effect = verdicts.effects([rec], {}, now=NOW, stale_days=90)
    assert effect.statuses == {rec["id"]: "absent"} and effect.active == effect.lifted == effect.expired == 0


def test_a_proposal_verdict_whose_fingerprint_the_run_no_longer_makes_is_lifted_not_active():
    rec = record()
    live = {ITEM: {"0" * 16}}  # the item is back in a cluster, with a finding that is not the one dismissed
    effect = verdicts.effects([rec], {ITEM: item()}, now=NOW, stale_days=90, live=live)
    assert effect.dismissed == {} and effect.statuses == {rec["id"]: "lifted"}
    assert (effect.active, effect.lifted) == (0, 1)


def test_a_proposal_verdict_whose_fingerprint_the_run_still_makes_stays_active():
    rec = record()
    effect = verdicts.effects([rec], {ITEM: item()}, now=NOW, stale_days=90, live={ITEM: {"f" * 16}})
    assert effect.statuses == {rec["id"]: "active"} and ITEM in effect.dismissed


def test_an_item_the_run_makes_no_finding_for_lifts_its_proposal_verdict():
    rec = record()
    effect = verdicts.effects([rec], {ITEM: item()}, now=NOW, stale_days=90, live={})
    assert effect.statuses == {rec["id"]: "lifted"}


def test_live_fingerprints_never_touch_a_stale_verdict():
    rec = record(kind="stale", cluster="stale-batch", flags=["stale"])
    effect = verdicts.effects([rec], {ITEM: item()}, now=NOW, stale_days=90, live={})
    assert effect.statuses == {rec["id"]: "active"} and effect.stale_floor == {ITEM: NOW}
