"""Orphan grouping through the CLI against the fake `gh`: references in descriptions group the unparented
items, a group with an epic is proposed a move, one without is a "needs an epic" group, and creating the epic
(a human action) is what turns the group into moves on the next run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE  # noqa: E402

RECENT = "2026-11-25T00:00:00Z"


def node(key) -> str:
    return f"tracker:{SCOPE}/{key}"


def clean_body(*cites: int) -> str:
    refs = "".join(f"\nDeferred #{c}" for c in cites)
    return f"Problem: the exporter drops rows without telling anyone.\n\nAcceptance criteria:\n- [ ] rows are kept\n\nOwner: unowned\n{refs}"


WORDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]


def open_keys(capsys, n: int) -> list[str]:
    """Keys of open, editable items that nothing in the fixture hangs under (no mirror, no parent of others)."""
    start(capsys)
    snap = json.loads((Path(".agents") / "groom" / "snapshot.json").read_text(encoding="utf-8"))
    cli(capsys, "finish")
    parents = {x["parent"] for x in snap["nodes"]}
    keys = [x["id"].rsplit("/", 1)[1] for x in snap["nodes"]
            if x["kind"] == "item" and x["editable"] and not x.get("closed") and not x["mirror_of"]
            and x["id"] not in parents]
    assert len(keys) >= n
    return sorted(keys, key=int)[-n:]


def orphan(gh, key, *cites):
    """Make the issue a tidy item with no parent that cites the given issue numbers."""
    gh.edit(key, title=f"Orphan {WORDS[int(key) % len(WORDS)]} {key}", body=clean_body(*map(int, cites)),
            parent=None, updatedAt=RECENT, comments=[])


def by_type(doc, ctype):
    return [c for c in doc["clusters"] if c["type"] == ctype]


def test_references_group_orphans_and_the_epic_less_group_needs_an_epic(capsys, gh):
    a, b, c, lone = open_keys(capsys, 4)
    orphan(gh, a, b)
    orphan(gh, b, c)
    orphan(gh, c)
    orphan(gh, lone)
    doc = start(capsys)
    (group,) = by_type(doc, "needs-epic")
    assert group["items"] == [node(a), node(b), node(c)] and group["proposals"] == 0
    (single,) = by_type(doc, "needs-epic-single")
    assert single["items"] == [node(lone)]
    code, out, err = cli(capsys, "cluster", group["n"])
    assert code == 0, err
    assert "Suggested epic title" in out and "most cited item" in out and node(c) in out
    assert "groom cannot create items" in out
    assert "Recommended: nothing to write" in out


def test_a_description_that_cites_an_issue_does_not_make_it_the_parent(capsys, gh):
    a, b = open_keys(capsys, 2)
    orphan(gh, a, b)
    gh.edit(b, parent=None)  # b stays an orphan too
    orphan(gh, b)
    doc = start(capsys)
    assert not by_type(doc, "orphans") and by_type(doc, "needs-epic")  # citing is not parenting
    assert gh.issue(a)["parent"] is None


def test_once_the_human_creates_and_labels_the_epic_the_group_is_proposed_the_moves(capsys, gh):
    a, b, epic = open_keys(capsys, 3)
    orphan(gh, a, b)
    orphan(gh, b)
    first = start(capsys)
    assert by_type(first, "needs-epic") and not by_type(first, "orphans")
    cli(capsys, "finish")
    # the human's action: an epic that lists the group, labelled as an epic
    gh.edit(epic, body=clean_body(int(a), int(b)), labels=[{"name": "epic"}], parent=None, updatedAt=RECENT)
    again = start(capsys)
    assert not by_type(again, "needs-epic")
    (moves,) = by_type(again, "orphans")
    assert moves["proposals"] == 2 and {node(a), node(b)} <= set(moves["items"])  # the parentless epic is listed too
    code, out, err = cli(capsys, "cluster", moves["n"])
    assert code == 0, err
    assert f"set the parent of {node(a)} to {node(epic)}" in out and "move:" in out
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    code, summary, err = cli(capsys, "summary")
    assert code == 0 and f"{a}: parent (none) -> {epic}" in summary


def test_the_groups_are_the_same_on_every_run_of_unchanged_state(capsys, gh):
    a, b, c = open_keys(capsys, 3)
    orphan(gh, a, b)
    orphan(gh, b)
    orphan(gh, c)
    first = start(capsys)
    cli(capsys, "finish")
    second = start(capsys)
    assert [(x["id"], x["items"]) for x in first["clusters"]] == [(x["id"], x["items"]) for x in second["clusters"]]
    assert set(gh.verbs()) <= {"issue list", "issue view"}


def test_a_group_can_be_dismissed_for_one_member_and_comes_back_when_it_changes(capsys, gh):
    a, b = open_keys(capsys, 2)
    orphan(gh, a, b)
    orphan(gh, b)
    doc = start(capsys)
    (group,) = by_type(doc, "needs-epic")
    assert cli(capsys, "decide", group["n"], "dismiss", "--item", a)[0] == 0
    cli(capsys, "finish")
    again = start(capsys)
    (rest,) = by_type(again, "needs-epic-single") or by_type(again, "needs-epic")
    assert node(a) not in rest["items"]
    cli(capsys, "finish")
    gh.edit(a, body=clean_body(int(b)) + "\nMore detail added.", updatedAt="2026-11-30T00:00:00Z")
    later = start(capsys)
    assert node(a) in [i for c in later["clusters"] for i in c["items"]]


def test_the_moves_apply_through_gh_and_a_rerun_after_apply_proposes_nothing(capsys, gh):
    a, b, epic = open_keys(capsys, 3)
    orphan(gh, a, b)
    orphan(gh, b)
    gh.edit(epic, title="Epic export", body=clean_body(int(a), int(b)), labels=[{"name": "epic"}], parent=None,
            updatedAt=RECENT)
    doc = start(capsys, "--write")
    (moves,) = by_type(doc, "orphans")
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    summary = cli_json(capsys, "summary")[1]
    code, out, err = cli(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert gh.issue(a)["parent"] == {"number": int(epic)} and gh.issue(b)["parent"] == {"number": int(epic)}
    assert "2 applied" in out
    run_id = doc["run_id"]
    again = restart(capsys, "--write")
    assert not [c for c in again["clusters"] if c["type"] in ("orphans", "needs-epic", "needs-epic-single")
                and {node(a), node(b)} & set(c["items"])]
    writes_before = len([v for v in gh.verbs() if v not in ("issue list", "issue view")])
    again2 = restart(capsys, "--write")
    assert [c["id"] for c in again2["clusters"]] == [c["id"] for c in again["clusters"]]
    assert len([v for v in gh.verbs() if v not in ("issue list", "issue view")]) == writes_before  # INV-14
    # the revert gives the adopted orphans their old state: no parent
    code, out, err = cli(capsys, "revert", run_id)
    assert code == 0, err
    assert "clear_parent" in out and "by hand: nothing" in out
    summary = cli_json(capsys, "summary")[1]
    assert f"{a}: parent {epic} -> (none)" in summary["text"]
    code, out, err = cli(capsys, "apply", "--approve", summary["hash"])
    assert code == 0, err
    assert gh.issue(a)["parent"] is None and gh.issue(b)["parent"] is None
    cli(capsys, "finish")


def restart(capsys, *extra):
    assert cli(capsys, "finish")[0] == 0
    return start(capsys, *extra)
