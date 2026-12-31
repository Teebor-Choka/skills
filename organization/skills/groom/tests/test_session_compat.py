"""A `session.json` written by 8.7.0 and read after the upgrade to 8.8.0 and later.

The fixture is built the way an old file would look: a session this version wrote, with every key that 8.8.0
added taken out (verdicts on decisions and in the analysis, the dismissed list and fingerprints of the
clusters, the orphan-group fields, the needs-epic cluster types) and the digest signed again. Each command
that reads a saved session must run on it, and the ones that need a new key must refuse in one line.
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

import groom  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401

# keys 8.8.0 added to a cluster; an 8.7.0 cluster has none of them
CLUSTER_KEYS_ADDED = ("fingerprints", "suggested_epic", "related", "note")
NEW_TYPES = ("needs-epic", "needs-epic-single")


def as_written_by_8_7_0() -> dict:
    """Rewrite the saved session into the shape 8.7.0 wrote, and sign it again."""
    state = groom._load()
    analysis = state["analysis"]
    analysis.pop("verdicts", None)
    analysis["clusters"].pop("dismissed", None)
    for cluster in analysis["clusters"]["clusters"]:
        for key in CLUSTER_KEYS_ADDED:
            cluster.pop(key, None)
        if cluster["type"] in NEW_TYPES:
            cluster["type"] = "orphans"
    for decision in state["decisions"]:
        decision.pop("verdicts", None)
    state.pop("digest", None)
    groom._save(state)
    saved = json.loads(groom._session_path().read_text(encoding="utf-8"))
    assert "verdicts" not in saved["analysis"] and all("verdicts" not in d for d in saved["decisions"])
    return saved


def numbered(doc, ctype):
    return next(c for c in doc["clusters"] if c["type"] == ctype and c["proposals"])


@pytest.mark.parametrize("command", [("status",), ("cluster", "1"), ("summary",), ("summary", "--full")])
def test_a_read_only_old_session_reads_through_every_reader(capsys, gh, command):
    start(capsys)
    as_written_by_8_7_0()
    code, out, err = cli_json(capsys, *command)
    assert code == 0, err


def test_status_counts_an_old_session_without_the_verdict_keys(capsys, gh):
    start(capsys)
    as_written_by_8_7_0()
    code, doc, err = cli_json(capsys, "status")
    assert code == 0, err
    assert doc["counts"]["dismissed"] == 0 and doc["counts"]["verdicts"] == 0


def test_a_write_run_saved_by_the_old_version_decides_summarises_applies_and_finishes(capsys, gh):
    doc = start(capsys, "--write")
    stale = numbered(doc, "stale-batch")
    assert cli(capsys, "decide", stale["n"], "accept")[0] == 0
    as_written_by_8_7_0()
    assert cli_json(capsys, "status")[0] == 0
    assert cli_json(capsys, "cluster", stale["n"])[0] == 0
    second = numbered(doc, "duplicate-set")
    assert cli(capsys, "decide", second["n"], "accept")[0] == 0  # a decision after the upgrade
    code, summary, err = cli_json(capsys, "summary")
    assert code == 0 and summary["proposals"] > 0, err
    code, _, err = cli(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert any(v == "issue comment" for v in gh.verbs())
    assert cli(capsys, "finish")[0] == 0


def test_dismissing_on_an_old_session_is_refused_in_one_line_not_a_crash(capsys, gh):
    doc = start(capsys)
    as_written_by_8_7_0()
    code, _, err = cli(capsys, "decide", numbered(doc, "stale-batch")["n"], "dismiss")
    assert code == 1 and len(err.strip().splitlines()) == 1 and "Traceback" not in err
    assert "start" in err and "older version" in err


def test_an_old_session_with_a_decision_finishes(capsys, gh):
    doc = start(capsys, "--write")
    assert cli(capsys, "decide", numbered(doc, "stale-batch")["n"], "accept")[0] == 0
    as_written_by_8_7_0()
    assert cli(capsys, "finish")[0] == 0
    assert groom._session_path().exists() is False
