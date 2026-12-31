"""Verdict memory through the CLI against the fake `gh`: `decide N dismiss`, restart on the same state,
the stale clock, lifting, withdrawing, and the guarantees around them (INV-1, INV-9, INV-14).

Each test finishes a run and starts a new one in the same workspace, as a person coming back would.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import secretscan  # noqa: E402
import verdicts  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import NOW, SCOPE  # noqa: E402

VERDICT_FILE = Path(".agents") / "groom" / verdicts.FILE


def days_after(days: int) -> str:
    return (datetime.fromisoformat(NOW) + timedelta(days=days)).isoformat()


def node(key) -> str:
    return f"tracker:{SCOPE}/{key}"


def of_type(doc, ctype):
    return [c for c in doc["clusters"] if c["type"] == ctype]


def cluster_items(doc, ctype) -> list[str]:
    return [i for c in of_type(doc, ctype) for i in c["items"]]


def restart(capsys, *extra):
    assert cli(capsys, "finish")[0] == 0
    return start(capsys, *extra)


def snapshot_node(key):
    snap = json.loads((Path(".agents") / "groom" / "snapshot.json").read_text(encoding="utf-8"))
    return next(n for n in snap["nodes"] if n["id"] == node(key))


def stale_batch(doc):
    (batch,) = of_type(doc, "stale-batch")
    return batch


def dismiss_one_stale(capsys, doc):
    batch = stale_batch(doc)
    target = batch["items"][0]
    code, out, err = cli_json(capsys, "decide", batch["n"], "dismiss", "--item", target)
    assert code == 0, err
    return target, batch, out


# ---- dismiss ----------------------------------------------------------------------------------------


def test_dismissing_one_stale_item_is_remembered_and_its_siblings_stay(capsys, gh):
    doc = start(capsys)
    target, batch, out = dismiss_one_stale(capsys, doc)
    assert out["answer"] == "dismiss" and out["proposals"] == [] and len(out["verdicts"]) == 1
    again = restart(capsys)
    assert target not in cluster_items(again, "stale-batch")
    assert stale_batch(again)["items"] == [i for i in batch["items"] if i != target]
    assert all(c["proposals"] for c in of_type(again, "stale-batch"))
    # it is no longer stale, so its other flags may place it in another cluster: nothing is hidden
    assert "stale" not in {f["name"] for f in snapshot_node(target.rsplit("/", 1)[1])["flags"]}
    assert again["counts"]["dismissed"] == 1


def test_dismissing_a_whole_cluster_is_the_default(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    code, out, err = cli_json(capsys, "decide", batch["n"], "dismiss")
    assert code == 0, err
    assert len(out["verdicts"]) == len(batch["items"])
    assert of_type(restart(capsys), "stale-batch") == []


def test_a_dismissed_proposal_that_is_not_stale_stays_gone_while_the_item_is_unchanged(capsys, gh):
    doc = start(capsys)
    cluster = of_type(doc, "duplicate-set")[0]
    target = cluster["items"][0]
    assert cli(capsys, "decide", cluster["n"], "dismiss", "--item", target)[0] == 0
    again = restart(capsys)
    assert target not in [i for c in again["clusters"] for i in c["items"] if c["type"] == "duplicate-set"]
    third = restart(capsys)  # a second restart on unchanged state changes nothing (INV-14)
    assert [c["id"] for c in third["clusters"]] == [c["id"] for c in again["clusters"]]
    assert not [v for v in gh.verbs() if v not in ("issue list", "issue view")]  # nothing was written


def test_new_tracker_activity_lifts_a_dismissal(capsys, gh):
    doc = start(capsys)
    cluster = of_type(doc, "duplicate-set")[0]
    target = cluster["items"][0]
    cli(capsys, "decide", cluster["n"], "dismiss", "--item", target)
    key = target.rsplit("/", 1)[1]
    gh.edit(key, updatedAt=days_after(1))
    again = restart(capsys)
    assert target in [i for c in again["clusters"] for i in c["items"]]
    assert again["counts"]["dismissed"] == 0


def test_a_change_of_the_text_lifts_a_dismissal_even_with_the_same_activity(capsys, gh):
    doc = start(capsys)
    cluster = of_type(doc, "unclear")[0]
    target = cluster["items"][0]
    cli(capsys, "decide", cluster["n"], "dismiss", "--item", target)
    key = target.rsplit("/", 1)[1]
    gh.edit(key, body=gh.issue(key)["body"] + " plus an edit")  # updatedAt untouched
    assert target in cluster_items(restart(capsys), "unclear")


def test_skip_records_nothing_and_the_cluster_comes_back(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    assert cli(capsys, "decide", batch["n"], "skip")[0] == 0
    assert not VERDICT_FILE.exists()
    assert stale_batch(restart(capsys))["items"] == batch["items"]


# ---- the stale clock ----------------------------------------------------------------------------------


def test_a_stale_dismissal_means_still_active_and_restarts_the_clock(capsys, gh):
    doc = start(capsys)
    target, batch, _ = dismiss_one_stale(capsys, doc)
    key = target.rsplit("/", 1)[1]
    cli(capsys, "finish")
    same_day = start_at(capsys, days_after(0))
    assert target not in cluster_items(same_day, "stale-batch")
    cli(capsys, "finish")
    near = start_at(capsys, days_after(89))
    assert target not in cluster_items(near, "stale-batch")
    assert set(batch["items"]) - {target} <= set(cluster_items(near, "stale-batch"))  # the siblings are still stale
    cli(capsys, "finish")
    past = start_at(capsys, days_after(91))
    assert target in cluster_items(past, "stale-batch"), "flagged again after stale_days more days"
    assert snapshot_node(key)["activity"] == gh.issue(key)["updatedAt"]  # the real tracker activity is shown


def start_at(capsys, now):
    code, doc, err = cli_json(capsys, "start", "--manifest", "groom.yaml", "--workspace", ".", "--now", now)
    assert code == 0, err
    return doc


def test_new_activity_after_a_stale_dismissal_restarts_the_clock_from_that_activity(capsys, gh):
    doc = start(capsys)
    target, _, _ = dismiss_one_stale(capsys, doc)
    cli(capsys, "finish")
    key = target.rsplit("/", 1)[1]
    gh.edit(key, updatedAt=days_after(20))
    assert target not in cluster_items(start_at(capsys, days_after(100)), "stale-batch")  # 80 days after the edit
    cli(capsys, "finish")
    assert target in cluster_items(start_at(capsys, days_after(111)), "stale-batch")  # 91 days after it


# ---- visibility -----------------------------------------------------------------------------------------


def test_a_dismissed_item_stays_in_the_snapshot_with_the_verdict_visible(capsys, gh):
    doc = start(capsys)
    target, _, _ = dismiss_one_stale(capsys, doc)
    restart(capsys)
    flags = {f["name"]: f["evidence"] for f in snapshot_node(target.rsplit("/", 1)[1])["flags"]}
    assert "verdict" in flags and "still active" in flags["verdict"] and "stale" not in flags


def test_a_dismissed_proposal_shows_in_the_snapshot_with_its_flags_intact(capsys, gh):
    doc = start(capsys)
    cluster = of_type(doc, "duplicate-set")[0]
    target = cluster["items"][0]
    cli(capsys, "decide", cluster["n"], "dismiss", "--item", target)
    restart(capsys)
    flags = {f["name"] for f in snapshot_node(target.rsplit("/", 1)[1])["flags"]}
    assert {"verdict", "duplicate-candidate"} <= flags


def test_summary_and_status_count_the_active_verdicts(capsys, gh):
    doc = start(capsys)
    dismiss_one_stale(capsys, doc)
    code, out, err = cli(capsys, "summary")
    assert code == 0 and "Active verdicts: 1" in out and "never written to the tracker" in out
    assert cli_json(capsys, "status")[1]["counts"]["verdicts"] == 1


# ---- guarantees ----------------------------------------------------------------------------------------


def test_the_verdict_file_holds_no_item_text_and_passes_the_secret_scan(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    cli(capsys, "decide", batch["n"], "dismiss")
    text = VERDICT_FILE.read_text(encoding="utf-8")
    assert secretscan.scan_text(text) == []
    titles = [gh.issue(i.rsplit("/", 1)[1])["title"] for i in batch["items"]]
    assert not any(t in text for t in titles)
    records = [json.loads(line) for line in text.splitlines()]
    assert {r["op"] for r in records} == {"dismiss"} and all(r["item"].startswith("tracker:") for r in records)


def test_a_dismissal_never_reaches_the_tracker(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    cli(capsys, "decide", batch["n"], "dismiss")
    restart(capsys)
    assert set(gh.verbs()) <= {"issue list", "issue view"}


def test_an_item_outside_the_cluster_is_refused_and_records_nothing(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    other = of_type(doc, "duplicate-set")[0]["items"][0]
    code, _, err = cli(capsys, "decide", batch["n"], "dismiss", "--item", other)
    assert code == 1 and "not in cluster" in err and len(err.strip().splitlines()) == 1
    assert not VERDICT_FILE.exists()


def test_item_goes_with_dismiss_only(capsys, gh):
    doc = start(capsys)
    code, _, err = cli(capsys, "decide", stale_batch(doc)["n"], "accept", "--item", "30")
    assert code == 1 and "dismiss" in err


def test_an_item_can_be_named_by_its_key(capsys, gh):
    doc = start(capsys)
    target = stale_batch(doc)["items"][0]
    key = target.rsplit("/", 1)[1]
    assert cli(capsys, "decide", stale_batch(doc)["n"], "dismiss", "--item", f"#{key}")[0] == 0
    assert target not in cluster_items(restart(capsys), "stale-batch")


def test_answering_the_cluster_again_withdraws_the_dismissal_it_replaces(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    cli(capsys, "decide", batch["n"], "dismiss")
    assert cli(capsys, "decide", batch["n"], "accept")[0] == 0
    assert verdicts.load(Path(".agents") / "groom").active() == []
    assert stale_batch(restart(capsys))["items"] == batch["items"]


def test_a_second_dismiss_on_the_same_cluster_replaces_the_first(capsys, gh):
    doc = start(capsys)
    batch = stale_batch(doc)
    first, second = batch["items"][0], batch["items"][1]
    cli(capsys, "decide", batch["n"], "dismiss", "--item", first)
    cli(capsys, "decide", batch["n"], "dismiss", "--item", second)
    active = {v["item"] for v in verdicts.load(Path(".agents") / "groom").active()}
    assert active == {second}


# ---- list and withdraw ------------------------------------------------------------------------------------


def test_verdicts_lists_and_withdraws_one_locally(capsys, gh):
    doc = start(capsys)
    target, batch, out = dismiss_one_stale(capsys, doc)
    cli(capsys, "finish")
    code, listing, err = cli_json(capsys, "verdicts")
    assert code == 0, err
    (row,) = listing["verdicts"]
    assert row["id"] == out["verdicts"][0] and row["item"] == target and row["kind"] == "stale"
    code, text, err = cli(capsys, "verdicts")
    assert code == 0 and row["id"] in text
    code, text, err = cli(capsys, "verdicts", "withdraw", row["id"])
    assert code == 0 and "withdrew 1" in text
    assert cli_json(capsys, "verdicts")[1]["verdicts"] == []
    assert target in cluster_items(start(capsys), "stale-batch")
    assert set(gh.verbs()) <= {"issue list", "issue view"}


def test_withdrawing_an_unknown_verdict_is_refused(capsys, gh):
    code, _, err = cli(capsys, "verdicts", "withdraw", "v-nope")
    assert code == 1 and "no verdict" in err and len(err.strip().splitlines()) == 1


def test_withdraw_needs_an_id(capsys, gh):
    code, _, err = cli(capsys, "verdicts", "withdraw")
    assert code == 1 and "id" in err


def test_a_garbled_verdict_line_warns_and_the_run_goes_on(capsys, gh):
    doc = start(capsys)
    dismiss_one_stale(capsys, doc)
    with open(VERDICT_FILE, "a", encoding="utf-8") as fh:
        fh.write("not json at all\n")
    again = restart(capsys)
    assert any("verdicts file line" in w for w in again["warnings"])
    assert again["counts"]["dismissed"] == 1


def test_a_dismissal_in_a_write_run_writes_nothing_and_the_rerun_stays_quiet(capsys, gh):
    doc = start(capsys, "--write")
    target, _, _ = dismiss_one_stale(capsys, doc)
    summary = cli_json(capsys, "summary")[1]
    assert summary["proposals"] == 0 and "Active verdicts: 1" in summary["text"]
    code, _, err = cli(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert set(gh.verbs()) <= {"issue list", "issue view"}
    again = restart(capsys, "--write")
    assert target not in cluster_items(again, "stale-batch")
    assert set(gh.verbs()) <= {"issue list", "issue view"}
    cli(capsys, "finish")


def test_a_dismissal_late_in_a_read_only_run_is_not_refused_as_secret_shaped(capsys, gh, monkeypatch):
    """`ro-<stamp>-<hex>-d10` is one 32-character run that the opaque-run rule flags for some hex values. The
    record keeps the decision as `d<seq>` only, because the run id is already a field of it."""
    import session
    unlucky = "ro-20261201T120000Z-c6d07ef7"
    assert secretscan.scan_text(f"{unlucky}-d10") == ["opaque-run"]  # the premise: the long form would be refused
    monkeypatch.setattr(session, "_new_run_id", lambda mode: unlucky)
    doc = start(capsys)
    batch = stale_batch(doc)
    for _ in range(9):
        assert cli(capsys, "decide", batch["n"], "skip")[0] == 0
    code, out, err = cli_json(capsys, "decide", batch["n"], "dismiss", "--item", batch["items"][0])
    assert code == 0, err
    (rec,) = verdicts.load(Path(".agents") / "groom").active()
    assert rec["decision"] == "d10" and rec["run"] == unlucky
    assert secretscan.scan_text(VERDICT_FILE.read_text(encoding="utf-8")) == []


# ---- status honesty ---------------------------------------------------------------------------------------


def dismiss_then_grow_the_set(capsys, gh):
    """Dismiss a duplicate pair member, then give the pair a third twin. The member's own text and activity
    are untouched, but the proposal ("possible duplicate of ...") now names someone else too: the fingerprint
    moved, so the dismissal no longer applies and the item is back in a cluster."""
    doc = start(capsys)
    cluster = next(c for c in of_type(doc, "duplicate-set") if len(c["items"]) == 2)
    target = cluster["items"][0]
    assert cli(capsys, "decide", cluster["n"], "dismiss", "--item", target)[0] == 0
    key = target.rsplit("/", 1)[1]
    updated = gh.issue(key)["updatedAt"]
    twin = next(k for k in ("21", "25", "45") if node(k) not in cluster["items"])
    gh.edit(twin, title=gh.issue(key)["title"])  # the twin's edit is not an edit of the target
    again = restart(capsys)
    assert gh.issue(key)["updatedAt"] == updated
    return again, target


def test_a_dismissal_whose_finding_changed_is_neither_counted_nor_noted_as_active(capsys, gh):
    again, target = dismiss_then_grow_the_set(capsys, gh)
    assert target in cluster_items(again, "duplicate-set"), "the item is back in a cluster"
    assert again["counts"]["verdicts"] == 0 and again["counts"]["dismissed"] == 0
    flags = {f["name"] for f in snapshot_node(target.rsplit("/", 1)[1])["flags"]}
    assert "verdict" not in flags
    assert "Active verdicts" not in cli(capsys, "summary")[1]


def test_verdicts_list_shows_a_lifted_verdict_as_lifted_while_a_run_holds_the_items(capsys, gh):
    dismiss_then_grow_the_set(capsys, gh)
    code, listing, err = cli_json(capsys, "verdicts")
    assert code == 0, err
    (row,) = listing["verdicts"]
    assert row["status"] == "lifted"
    code, text, _ = cli(capsys, "verdicts")
    assert "lifted" in text


def test_verdicts_list_shows_an_unchanged_verdict_as_active_and_counts_it(capsys, gh):
    doc = start(capsys)
    dismiss_one_stale(capsys, doc)
    restart(capsys)
    (row,) = cli_json(capsys, "verdicts")[1]["verdicts"]
    assert row["status"] == "active"
    assert cli_json(capsys, "status")[1]["counts"]["verdicts"] == 1


def test_verdicts_list_shows_an_expired_stale_verdict_as_expired(capsys, gh):
    doc = start(capsys)
    dismiss_one_stale(capsys, doc)
    cli(capsys, "finish")
    start_at(capsys, days_after(120))
    (row,) = cli_json(capsys, "verdicts")[1]["verdicts"]
    assert row["status"] == "expired"
    assert cli_json(capsys, "status")[1]["counts"]["verdicts"] == 0


def test_verdicts_list_without_a_held_run_says_unchecked_rather_than_in_force(capsys, gh):
    doc = start(capsys)
    dismiss_one_stale(capsys, doc)
    cli(capsys, "finish")
    code, listing, err = cli_json(capsys, "verdicts")
    assert code == 0, err
    assert [r["status"] for r in listing["verdicts"]] == ["unchecked"]
    assert "unchecked" in cli(capsys, "verdicts")[1]
