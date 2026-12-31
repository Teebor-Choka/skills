"""How many comments one apply leaves on an item, against the fake `gh`.

An item with several applied proposals gets its own comment proposal (if it has one) and exactly one change
record for the apply: the records of all its applied proposals share one block. An item on which nothing
applied gets no record. A second apply on the same item is a second block, once.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changelog  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE  # noqa: E402

GOOD_TEXT = "Problem: rewritten by the gate.\n\nAcceptance criteria:\n- [ ] done\n\nOwner: alex"


def record_comments(gh, key) -> list[dict]:
    return [c for c in gh.issue(key)["comments"] if c["body"].startswith(changelog.BLOCK_HEADER)]


def several_proposals_on_one_item(doc):
    """An `unclear` cluster member and an edit answer that holds four proposals for it."""
    cluster = next(c for c in doc["clusters"] if c["type"] == "unclear")
    item = cluster["items"][0]
    key = item.rsplit("/", 1)[1]
    payload = [
        {"op": "comment", "item": item, "field": "comments", "after": "Groom: please add acceptance criteria."},
        {"op": "edit_text", "item": item, "field": "description", "after": GOOD_TEXT},
        {"op": "add_label", "item": item, "field": "labels", "after": "groom-reviewed"},
        {"op": "add_label", "item": item, "field": "labels", "after": "needs-triage"},
    ]
    return cluster, item, key, payload


def decide_edit(capsys, cluster, payload, monkeypatch):
    code, out, err = cli_json(capsys, "decide", cluster["n"], "edit", "--json", "-", stdin=json.dumps(payload),
                              monkeypatch=monkeypatch)
    assert code == 0, err


def test_an_item_with_several_applied_proposals_gets_one_record_per_apply(capsys, gh, monkeypatch):
    doc = start(capsys, "--write")
    cluster, item, key, payload = several_proposals_on_one_item(doc)
    before = len(gh.issue(key)["comments"])
    decide_edit(capsys, cluster, payload, monkeypatch)
    summary = cli_json(capsys, "summary")[1]
    code, res, err = cli_json(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert [o["status"] for o in res["outcomes"]] == ["applied"] * 4
    comments = gh.issue(key)["comments"]
    records = record_comments(gh, key)
    assert len(records) == 1 and len(comments) - before == 2  # the proposal comment, and the one record
    blocks = changelog.parse_blocks(records)
    assert len(blocks) == 1 and len(blocks[0]["records"]) == 4  # every applied proposal is in that one block
    assert {r["op"] for r in blocks[0]["records"]} == {"comment", "edit_text", "add_label"}
    cli(capsys, "finish")


def test_a_second_apply_on_the_item_adds_one_more_record_and_a_repeat_adds_none(capsys, gh, monkeypatch):
    doc = start(capsys, "--write")
    cluster, item, key, payload = several_proposals_on_one_item(doc)
    decide_edit(capsys, cluster, payload[2:3], monkeypatch)  # one label
    first = cli_json(capsys, "summary")[1]
    assert cli(capsys, "apply", "--approve", first["hash"])[0] == 0
    assert len(record_comments(gh, key)) == 1
    decide_edit(capsys, cluster, payload[3:], monkeypatch)  # a second batch: another label
    second = cli_json(capsys, "summary")[1]
    assert cli(capsys, "apply", "--approve", second["hash"])[0] == 0
    assert len(record_comments(gh, key)) == 2
    snapshot = gh.issue(key)["comments"]
    again = cli_json(capsys, "summary")[1]
    code, res, _ = cli_json(capsys, "apply", "--approve", again["hash"])  # the same batch again
    assert gh.issue(key)["comments"] == snapshot, "a repeat of an applied batch adds nothing"
    cli(capsys, "finish")


def test_an_item_on_which_nothing_applied_gets_no_record(capsys, gh, monkeypatch):
    doc = start(capsys, "--write")
    cluster, item, key, payload = several_proposals_on_one_item(doc)
    decide_edit(capsys, cluster, [payload[1], payload[2]], monkeypatch)
    summary = cli_json(capsys, "summary")[1]
    gh.edit(key, body=gh.issue(key)["body"] + " edited after the read")  # the before-value no longer holds
    gh.edit(key, labels=gh.issue(key)["labels"] + [{"name": "groom-reviewed"}])  # the label is already there
    before = gh.issue(key)["comments"]
    code, res, err = cli_json(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert {o["status"] for o in res["outcomes"]} <= {"stale", "noop", "denied", "conflict"}
    assert gh.issue(key)["comments"] == before and not record_comments(gh, key)
    cli(capsys, "finish")


def test_a_run_that_applies_nothing_writes_nothing(capsys, gh):
    start(capsys, "--write")
    summary = cli_json(capsys, "summary")[1]
    assert summary["proposals"] == 0
    writes = [a for a in gh.calls() if a[:2] in (["issue", "comment"], ["issue", "edit"])]
    assert cli(capsys, "apply", "--approve", summary["hash"])[0] == 0
    assert [a for a in gh.calls() if a[:2] in (["issue", "comment"], ["issue", "edit"])] == writes
    cli(capsys, "finish")
