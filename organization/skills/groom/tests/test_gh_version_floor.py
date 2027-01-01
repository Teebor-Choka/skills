"""The gh version floor of the parent ops.

`gh issue edit --parent` and `--remove-parent` first ship in gh 2.94.0 (Issues 2.0 support); the flags were live-tested
on 2.106.1 only. An older gh fails with an unknown flag in the middle of an apply, so `start` reads `gh --version` and
switches `set_parent` and `clear_parent` off for the run when it is below the profile's `min_version`, or cannot be
read. The run goes on with the other ops; cluster planning proposes no move and lists the orphans by hand.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import changes  # noqa: E402
import groom  # noqa: E402
import session  # noqa: E402
import tracker_profile as pf  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE, isolated, prepare  # noqa: E402,F401
from test_orphan_groups_cli import RECENT, by_type, clean_body, node, open_keys, orphan  # noqa: E402
from test_profile_github import _transport, load  # noqa: E402

FLOOR = "2.94.0"
PARENT_OPS = ["clear_parent", "set_parent"]


def gh_text(version: str) -> str:
    return f"gh version {version} (2026-06-30)\nhttps://github.com/cli/cli/releases/tag/v{version}\n"


# ---- parsing --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, parsed", [
    (gh_text("2.106.1"), (2, 106, 1)),
    (gh_text("2.94.0"), (2, 94, 0)),
    ("gh version 2.94.0\n", (2, 94, 0)),
    ("gh version 10.0.3 (2031-01-01)", (10, 0, 3)),
    ("gh version 2.94.0-rc.1 (2026-06-01)", None),  # a pre-release may lack the flag: not the floor
    ("gh version 2.94 (2026-06-01)", None),
    ("gh version dev", None),
    ("git version 2.94.0", None),
    ("", None),
    ("\n", None),
    ("2.94.0", None),
    (None, None),
    (b"gh version 2.94.0", None),
    ("gh version 2.94.0x", None),
    ("gh version 2.94.0.1", None),
    ("gh version 99999999999999999999.0.0", (99999999999999999999, 0, 0)),
])
def test_parse_gh_version(text, parsed):
    assert pf.parse_gh_version(text) == parsed


def test_the_floor_is_read_as_a_plain_three_part_version():
    assert pf.parse_floor("2.94.0") == (2, 94, 0)
    for bad in ("2.94", "v2.94.0", "2.94.0-rc1", "2.94.0.1", "", " 2.94.0", "2.94.0 ", "a.b.c", 2.94, None, 294):
        assert pf.parse_floor(bad) is None, bad


# ---- the profile ----------------------------------------------------------------------------------------------


def with_floor(op: str, value, transport: str = "gh") -> dict:
    doc = load()
    spec = _transport(doc, transport)["ops"][op]
    spec["min_version"] = value
    return doc


def test_the_shipped_profile_sets_the_floor_on_the_two_parent_ops_only():
    ops = _transport(load(), "gh")["ops"]
    assert {op: spec["min_version"] for op, spec in ops.items() if "min_version" in spec} == {
        "set_parent": FLOOR, "clear_parent": FLOOR}


def test_a_profile_may_carry_a_well_formed_floor_on_a_gh_op():
    assert pf.validate_profile(with_floor("comment", "2.10.0"))


@pytest.mark.parametrize("value", ["2.94", "v2.94.0", "2.94.0-rc1", "2.94.0.1", "", " 2.94.0", "latest", 2.94, 294, None,
                                   ["2.94.0"], True])
def test_a_malformed_floor_is_refused(value):
    with pytest.raises(pf.ProfileError, match="min_version"):
        pf.validate_profile(with_floor("set_parent", value))


def test_a_floor_on_an_mcp_op_is_refused_because_nothing_would_read_it():
    with pytest.raises(pf.ProfileError, match="min_version"):
        pf.validate_profile(with_floor("comment", FLOOR, "mcp"))


# ---- the ops a gh version turns off -----------------------------------------------------------------------------


@pytest.mark.parametrize("version, off", [
    ("2.80.1", True), ("2.93.9", True), ("1.99.99", True), ("2.94.0", False), ("2.94.1", False), ("2.106.1", False),
    ("3.0.0", False), ("10.0.0", False)])
def test_unsupported_ops_below_and_at_the_floor(version, off):
    got = pf.floor_unsupported(load(), "gh", gh_text(version))
    assert sorted(got) == (PARENT_OPS if off else [])
    if off:
        note = got["set_parent"]
        assert version in note and FLOOR in note and "set_parent" in note and "clear_parent" in note and "off" in note


@pytest.mark.parametrize("seen", [None, "", "gh version dev", "nonsense"])
def test_an_unreadable_version_turns_the_floor_ops_off(seen):
    got = pf.floor_unsupported(load(), "gh", seen)
    assert sorted(got) == PARENT_OPS and "could not be read" in got["set_parent"] and FLOOR in got["set_parent"]


def test_the_mcp_transport_has_no_floor():
    assert pf.floor_unsupported(load(), "mcp", None) == {}


def test_ops_with_different_floors_get_their_own_notes():
    doc = with_floor("comment", "3.0.0")
    got = pf.floor_unsupported(doc, "gh", gh_text("2.100.0"))
    assert sorted(got) == ["comment"] and "3.0.0" in got["comment"] and "set_parent" not in got["comment"]


# ---- start reads gh --version ------------------------------------------------------------------------------------


def versions_asked(gh) -> list[list[str]]:
    return [e["argv"] for e in gh.entries() if e["argv"][:1] == ["--version"]]


@pytest.mark.parametrize("text, off", [
    (gh_text("2.80.1"), True),
    (gh_text("2.93.9"), True),
    (gh_text("2.94.0"), False),
    (gh_text("2.94.1"), False),
    (gh_text("2.106.1"), False),
    (None, False),
    ("gh version dev (2026-06-30)\n", True),
    ("this is not a version\n", True),
    ("", True),
    ("FAIL", True),
])
def test_prepare_turns_the_parent_ops_off_below_the_floor_or_when_the_version_is_unknown(tmp_path, gh, text, off):
    gh.set_version(text)
    run = prepare(tmp_path)
    assert sorted(run.unsupported_ops) == (PARENT_OPS if off else [])
    assert versions_asked(gh) == [["--version"]]  # read only, asked once
    notes = [w for w in run.warnings if "set_parent" in w and "clear_parent" in w]
    assert bool(notes) is off


def test_the_note_says_what_is_off_and_why_for_an_old_gh(tmp_path, gh):
    gh.set_version(gh_text("2.80.1"))
    run = prepare(tmp_path)
    assert run.unsupported_ops["set_parent"] == run.unsupported_ops["clear_parent"]
    assert ("gh 2.80.1 is older than 2.94.0, the minimum for set_parent and clear_parent: both are off for this run"
            in run.warnings)


def test_the_run_goes_on_with_the_other_ops_when_the_parent_ops_are_off(tmp_path, gh):
    gh.set_version(gh_text("2.80.1"))
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        items = session.collect(run, ex)
        session.analyze(run, items)
        assert items and run.mode == "write"
    finally:
        session.finish(run)


def test_no_gh_to_ask_is_an_unknown_version():
    assert session.gh_version_text(None) is None


# ---- what a run with them off does ---------------------------------------------------------------------------------


def epic_and_orphans(capsys, gh):
    a, b, epic = open_keys(capsys, 3)
    orphan(gh, a, b)
    orphan(gh, b)
    gh.edit(epic, title="Epic export", body=clean_body(int(a), int(b)), labels=[{"name": "epic"}], parent=None,
            updatedAt=RECENT)
    return a, b, epic


def test_with_a_new_enough_gh_the_orphans_are_proposed_moves(capsys, gh):
    epic_and_orphans(capsys, gh)
    (moves,) = by_type(start(capsys), "orphans")
    assert moves["proposals"] == 2


def test_with_an_old_gh_no_move_is_proposed_and_the_orphans_are_listed_with_the_reason(capsys, gh):
    a, b, epic = epic_and_orphans(capsys, gh)
    gh.set_version(gh_text("2.80.1"))
    doc = start(capsys)
    (moves,) = by_type(doc, "orphans")
    assert moves["proposals"] == 0 and {node(a), node(b)} <= set(moves["items"])
    assert any("2.80.1" in w and "set_parent" in w for w in doc["warnings"])
    code, out, err = cli(capsys, "cluster", moves["n"])
    assert code == 0, err
    assert "the minimum for set_parent and clear_parent: both are off for this run" in out and "by hand" in out
    assert "Recommended: nothing to write" in out
    assert "move:" not in out


def test_an_edit_answer_cannot_bring_the_move_back(capsys, gh, monkeypatch):
    a, b, epic = epic_and_orphans(capsys, gh)
    gh.set_version(gh_text("2.80.1"))
    (moves,) = by_type(start(capsys, "--write"), "orphans")
    payload = json.dumps([{"op": "set_parent", "item": node(a), "field": "parent", "after": node(epic)}])
    code, _, err = cli(capsys, "decide", moves["n"], "edit", "--json", "-", stdin=payload, monkeypatch=monkeypatch)
    assert code == 1 and "set_parent" in err and "2.94.0" in err
    assert not [v for v in gh.verbs() if v == "issue edit"]
    cli(capsys, "finish")


def test_a_hand_built_move_or_clear_is_denied_before_gh_runs_and_nothing_is_sent(tmp_path, gh):
    gh.set_version(gh_text("2.80.1"))
    run = prepare(tmp_path, "write")
    try:
        ex = session.GhExecutor(run)
        session.analyze(run, session.collect(run, ex))
        props = [changes.Proposal.new(run_id=run.run_id, item="54", op="set_parent", field="parent", before=None,
                                      after="5", cluster="c1"),
                 changes.Proposal.new(run_id=run.run_id, item="54", op="clear_parent", field="parent", before="5",
                                      after=None)]
        decision = {"decision_id": f"{run.run_id}-d1", "cluster": "revert:old", "answer": "revert", "proposals": props}
        session.approval_summary(run, [decision])
        result = session.apply_decisions(run, [decision], ex)
        assert [(o["op"], o["status"], o["rule"]) for o in result.outcomes] == [
            ("set_parent", "denied", "unsupported"), ("clear_parent", "denied", "unsupported")]
        assert all("2.94.0" in o["detail"] for o in result.outcomes)
        assert not [v for v in gh.verbs() if v == "issue edit"]
    finally:
        session.finish(run)


def test_the_list_is_kept_in_the_saved_session_and_an_old_session_without_it_loads(capsys, gh):
    gh.set_version(gh_text("2.80.1"))
    start(capsys)
    assert json.loads(groom._session_path().read_text(encoding="utf-8"))["run"]["unsupported_ops"].keys() == set(PARENT_OPS)
    assert cli_json(capsys, "status")[0] == 0  # reloaded with the same profile digest
    state = groom._load()
    state["run"].pop("unsupported_ops")  # a session an older version wrote
    state.pop("digest")
    groom._save(state)
    code, doc, err = cli_json(capsys, "status")
    assert code == 0, err
    assert cli(capsys, "finish")[0] == 0


def test_a_session_of_a_new_enough_gh_keeps_the_list_empty(capsys, gh):
    start(capsys)
    assert json.loads(groom._session_path().read_text(encoding="utf-8"))["run"]["unsupported_ops"] == {}
    cli(capsys, "finish")


# ---- a session saved before the check existed ----------------------------------------------------------------------


def as_saved_by_8_9_1() -> None:
    """Take `unsupported_ops` out of the saved run, as a session an older version wrote has none, and sign it again."""
    state = groom._load()
    state["run"].pop("unsupported_ops")
    state.pop("digest")
    groom._save(state)


def saved_ops():
    return json.loads(groom._session_path().read_text(encoding="utf-8"))["run"].get("unsupported_ops", "absent")


def move_ready_session(capsys, gh):
    a, b, epic = epic_and_orphans(capsys, gh)
    (moves,) = by_type(start(capsys, "--write"), "orphans")
    assert moves["proposals"] == 2
    as_saved_by_8_9_1()
    assert saved_ops() == "absent"
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    return a, b, epic, cli_json(capsys, "summary")[1]["hash"]


def test_a_session_from_before_the_check_is_checked_at_apply_and_a_gh_below_the_floor_denies_the_moves(capsys, gh):
    a, b, epic, digest = move_ready_session(capsys, gh)
    gh.set_version(gh_text("2.80.1"))
    code, out, err = cli(capsys, "apply", "--approve", digest)
    assert code == 0, err
    assert "2 denied" in out and "[unsupported]" in out
    assert not [c for c in gh.calls() if "--parent" in c]
    assert gh.issue(a)["parent"] is None
    assert sorted(saved_ops()) == PARENT_OPS  # kept: the next command does not ask again
    cli(capsys, "finish")


def test_a_session_from_before_the_check_applies_the_moves_when_gh_is_new_enough(capsys, gh):
    a, b, epic, digest = move_ready_session(capsys, gh)
    code, out, err = cli(capsys, "apply", "--approve", digest)
    assert code == 0, err
    assert "2 applied" in out and gh.issue(a)["parent"] == {"number": int(epic)}
    assert saved_ops() == {}  # the check ran and passed
    cli(capsys, "finish")


def test_a_session_from_before_the_check_with_an_unreadable_version_denies_the_moves(capsys, gh):
    a, b, epic, digest = move_ready_session(capsys, gh)
    gh.set_version("FAIL")
    code, out, err = cli(capsys, "apply", "--approve", digest)
    assert code == 0, err
    assert "2 denied" in out and not [c for c in gh.calls() if "--parent" in c]
    cli(capsys, "finish")


def test_a_session_from_before_the_check_is_checked_at_revert_too(capsys, gh):
    a, b, epic = epic_and_orphans(capsys, gh)
    (moves,) = by_type(start(capsys, "--write"), "orphans")
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    assert cli(capsys, "apply", "--approve", cli_json(capsys, "summary")[1]["hash"])[0] == 0
    run_id = json.loads(groom._session_path().read_text(encoding="utf-8"))["run"]["run_id"]
    assert cli(capsys, "finish")[0] == 0
    start(capsys, "--write")
    as_saved_by_8_9_1()
    gh.set_version(gh_text("2.80.1"))
    assert cli(capsys, "revert", run_id)[0] == 0
    assert sorted(saved_ops()) == PARENT_OPS
    code, out, err = cli(capsys, "apply", "--approve", cli_json(capsys, "summary")[1]["hash"])
    assert code == 0, err
    assert "denied" in out and "[unsupported]" in out
    assert gh.issue(a)["parent"] == {"number": int(epic)}  # nothing was cleared
    cli(capsys, "finish")


def test_an_explicit_empty_list_means_the_check_passed_and_is_not_redone(capsys, gh):
    a, b, epic = epic_and_orphans(capsys, gh)
    (moves,) = by_type(start(capsys, "--write"), "orphans")
    assert saved_ops() == {}
    asked = len(versions_asked(gh))
    gh.set_version(gh_text("2.80.1"))  # gh changed after start: the run keeps the answer it got
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    code, out, err = cli(capsys, "apply", "--approve", cli_json(capsys, "summary")[1]["hash"])
    assert code == 0, err
    assert "2 applied" in out and len(versions_asked(gh)) == asked
    cli(capsys, "finish")
