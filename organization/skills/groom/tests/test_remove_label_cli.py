"""The revert of a label through the CLI: plan, summary, apply, against the fake `gh`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE  # noqa: E402


def labels(gh, key):
    return [l["name"] for l in gh.issue(key)["labels"]]


def add_a_label_in_run_a(capsys, gh, monkeypatch, label="groom-reviewed"):
    doc = start(capsys, "--write")
    cluster = next(c for c in doc["clusters"] if c["type"] == "unclear")
    item = cluster["items"][0]
    key = item.rsplit("/", 1)[1]
    payload = json.dumps([{"op": "add_label", "item": item, "field": "labels", "after": label}])
    assert cli(capsys, "decide", cluster["n"], "edit", "--json", "-", stdin=payload, monkeypatch=monkeypatch)[0] == 0
    assert cli(capsys, "apply", "--approve", cli_json(capsys, "summary")[1]["hash"])[0] == 0
    assert cli(capsys, "finish")[0] == 0
    assert label in labels(gh, key)
    return doc["run_id"], key


def test_a_revert_plans_removes_and_reports_the_label_it_added(capsys, gh, monkeypatch):
    run_a, key = add_a_label_in_run_a(capsys, gh, monkeypatch)
    start(capsys, "--write")
    code, plan, err = cli_json(capsys, "revert", run_a)
    assert code == 0, err
    assert [(p["item"], p["op"], p["tier"]) for p in plan["proposals"]] == [(key, "remove_label", "rewrite")]
    assert not [m for m in plan["manual"] if m["op"] == "add_label"]
    summary = cli_json(capsys, "summary")[1]
    assert f"remove_label on {key}: groom-reviewed" in summary["text"]
    code, res, err = cli_json(capsys, "apply", "--approve", summary["hash"])
    assert code == 0 and [o["status"] for o in res["outcomes"]] == ["applied"], (err, res)
    assert ["issue", "edit", key, "--repo", SCOPE, "--remove-label", "groom-reviewed"] in gh.calls()
    assert "groom-reviewed" not in labels(gh, key)
    cli(capsys, "finish")


def test_a_label_a_person_already_removed_is_noted_and_not_sent(capsys, gh, monkeypatch):
    run_a, key = add_a_label_in_run_a(capsys, gh, monkeypatch)
    gh.edit(key, labels=[l for l in gh.issue(key)["labels"] if l["name"] != "groom-reviewed"])
    start(capsys, "--write")
    code, plan, err = cli_json(capsys, "revert", run_a)
    assert code == 0, err
    assert plan["proposals"] == [] and any("already gone" in n for n in plan["notes"])
    assert not [a for a in gh.calls() if "--remove-label" in a]
    cli(capsys, "finish")


def test_the_cli_refuses_a_revert_of_a_run_made_in_another_scope(capsys, gh, monkeypatch, sd):
    """Item numbers repeat across repos: a log of one repo must not remove a label on another repo's item."""
    run_a, key = add_a_label_in_run_a(capsys, gh, monkeypatch)
    path = sd / "runs" / f"{run_a}.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(dict(doc, scope=["other-owner/other-repo"])), encoding="utf-8")
    start(capsys, "--write")
    code, _, err = cli(capsys, "revert", run_a)
    assert code == 1 and "other-owner/other-repo" in err and "scope" in err and len(err.strip().splitlines()) == 1
    assert "groom-reviewed" in labels(gh, key) and not [a for a in gh.calls() if "--remove-label" in a]
    cli(capsys, "finish")


def test_a_label_a_person_took_off_and_put_back_is_left_and_listed(capsys, gh, monkeypatch):
    """The history shows a later change to the label: the revert lists it with the reason and removes nothing."""
    from datetime import datetime, timedelta, timezone

    run_a, key = add_a_label_in_run_a(capsys, gh, monkeypatch)
    now = datetime.now(timezone.utc)
    gh.add_event(key, "unlabeled", "groom-reviewed", (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    gh.add_event(key, "labeled", "groom-reviewed", (now + timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    start(capsys, "--write")
    code, plan, err = cli_json(capsys, "revert", run_a)
    assert code == 0, err
    assert plan["proposals"] == []
    assert [(m["item"], m["op"], m["reason"]) for m in plan["manual"]] == [
        (key, "add_label", "label was changed after groom added it; left as is")]
    assert not [a for a in gh.calls() if "--remove-label" in a] and "groom-reviewed" in labels(gh, key)
    cli(capsys, "finish")
