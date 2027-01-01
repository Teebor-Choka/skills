"""A move stays in one repo, and the only `--parent` value groom sends is a bare issue number of the item's own repo.

The cross-repo `--parent` URL form of gh is intentionally unused and untested: an epic in another repo is never a
parent candidate (`clusters.OTHER_SCOPE_NOTE`), an `edit` answer may name only an item this run read in the item's own
scope, and the guard binds `{parent}` to `item_pattern`. These tests pin each of the three.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import clusters  # noqa: E402
import guard  # noqa: E402
import issue_refs  # noqa: E402
import session  # noqa: E402
from test_cli import cli, cli_json, env, gh, sd, start  # noqa: E402,F401
from test_live_gh import SCOPE, isolated, prepare  # noqa: E402,F401
from test_orphan_groups_cli import RECENT, by_type, clean_body, node as cli_node, open_keys, orphan  # noqa: E402
from test_profile_github import load  # noqa: E402

HERE = "example-owner/example-repo"
THERE = "example-owner/other-repo"


def tid(scope: str, n: int) -> str:
    return f"tracker:{scope}/{n}"


def item(scope: str, n: int, *, kind="item", body="") -> dict:
    return {"id": tid(scope, n), "kind": kind, "parent": None, "source": "tracker", "title": f"T{n}",
            "description": body, "flags": [{"name": "no-parent", "evidence": "no parent"}] if kind == "item" else []}


def refs_from(nodes: list[dict]) -> dict[str, list[str]]:
    """The citation edges `issue_refs` finds in the descriptions, as the session builds them."""
    known = {(n["id"].split(":", 1)[1].rsplit("/", 1)[0].casefold(), n["id"].rsplit("/", 1)[1]): n["id"] for n in nodes}
    out = {}
    for n in nodes:
        scope = n["id"].split(":", 1)[1].rsplit("/", 1)[0]
        found = issue_refs.cited(n["description"], scope=scope, own=n["id"], known=known)
        if found:
            out[n["id"]] = found
    return out


def set_parents(result) -> list[tuple[str, str]]:
    return [(p["item"], p["after"]) for c in result["clusters"] for p in c["proposals"] if p["op"] == "set_parent"]


# ---- planning ---------------------------------------------------------------------------------------------------


def test_an_orphan_citing_an_epic_of_another_repo_is_proposed_no_move_and_gets_the_note():
    nodes = [item(HERE, 1, body=f"Part of {THERE}#7"), item(THERE, 7, kind="epic")]
    result = clusters.build_clusters(nodes, refs=refs_from(nodes))
    assert refs_from(nodes) == {tid(HERE, 1): [tid(THERE, 7)]}  # the citation is read as a reference...
    assert set_parents(result) == []  # ...and still no move
    (group,) = result["clusters"]
    assert group["type"] == "needs-epic" and clusters.OTHER_SCOPE_NOTE.strip() in group["note"]
    assert "another scope" in group["note"]


def test_the_epic_of_the_items_own_repo_is_the_target_even_when_another_repo_has_one_too():
    nodes = [item(HERE, 1, body=f"Part of {THERE}#7 and #5"), item(THERE, 7, kind="epic"), item(HERE, 5, kind="epic")]
    assert set_parents(clusters.build_clusters(nodes, refs=refs_from(nodes))) == [(tid(HERE, 1), tid(HERE, 5))]


@pytest.mark.parametrize("other", ["example-owner/other-repo", "another-owner/example-repo", "example-owner/example-repo-2"])
def test_no_planned_move_ever_crosses_a_repo(other):
    nodes = [item(HERE, 1, body=f"a {other}#7 b"), item(HERE, 2, body=f"a {other}#8"), item(other, 7, kind="epic"),
             item(other, 8, kind="epic"), item(other, 9, body=f"c {HERE}#5"), item(HERE, 5, kind="epic")]
    result = clusters.build_clusters(nodes, refs=refs_from(nodes))
    for child, parent in set_parents(result):
        assert child.rsplit("/", 1)[0] == parent.rsplit("/", 1)[0], (child, parent)


def test_a_repo_name_that_differs_only_by_case_is_the_same_repo():
    nodes = [item(HERE, 1, body="Part of Example-Owner/Example-Repo#5"), item(HERE, 5, kind="epic")]
    assert set_parents(clusters.build_clusters(nodes, refs=refs_from(nodes))) == [(tid(HERE, 1), tid(HERE, 5))]


# ---- the proposal and the call --------------------------------------------------------------------------------------


def test_every_parent_a_run_sends_is_a_bare_issue_number_of_the_items_own_repo(capsys, gh):
    a, b, epic = open_keys(capsys, 3)
    orphan(gh, a, b)
    orphan(gh, b)
    gh.edit(epic, title="Epic export", body=clean_body(int(a), int(b)), labels=[{"name": "epic"}], parent=None,
            updatedAt=RECENT)
    doc = start(capsys, "--write")
    (moves,) = by_type(doc, "orphans")
    assert cli(capsys, "decide", moves["n"], "accept")[0] == 0
    summary = cli_json(capsys, "summary")[1]
    assert cli(capsys, "apply", "--approve", summary["hash"])[0] == 0
    sent = [c for c in gh.calls() if "--parent" in c]
    assert len(sent) == 2
    for call in sent:
        value = call[call.index("--parent") + 1]
        assert re.fullmatch(r"[0-9]+", value) and value == epic
        assert call[call.index("--repo") + 1] == SCOPE and not any("/" in a or "#" in a or ":" in a for a in [value])
    cli(capsys, "finish")


# ---- an edit answer ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("target", [
    f"{THERE}#7",
    f"https://github.com/{HERE}/issues/3",
    f"https://github.com/{THERE}/issues/7",
    f"{HERE}#3",
    "3",
    "#3",
    tid(THERE, 7),  # a node of another repo, even one the run holds
])
def test_an_edit_answer_can_name_no_parent_that_is_not_an_item_of_the_same_repo_the_run_read(tmp_path, gh, target):
    run = prepare(tmp_path)
    session.analyze(run, session.collect(run, session.GhExecutor(run)))
    cluster = next(c for c in run.state["analysis"]["clusters"]["clusters"] if len(c["items"]) > 1)
    first = cluster["items"][0]["id"]
    held = next(i for i in run.state["items"].values() if i["node_id"] == first)
    run.state["items"][tid(THERE, 7)] = dict(held, id="7", scope=THERE, node_id=tid(THERE, 7))  # read in another scope
    with pytest.raises(session.SessionError) as err:
        session.decide(run, cluster, session.edit([{"op": "set_parent", "item": first, "field": "parent", "after": target}]))
    assert err.value.rule == "bad-parent"


# ---- the guard ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("parent", [
    f"https://github.com/{HERE}/issues/3", f"https://github.com/{THERE}/issues/7", f"{THERE}#7", f"{HERE}#3",
    f"{THERE}/7", "#3", "3x", "-3", "03 ", "",
])
def test_the_guard_refuses_any_parent_value_that_is_not_a_bare_number(parent):
    argv = ["gh", "issue", "edit", "20", "--repo", HERE, "--parent", parent]
    op, _, verdict = guard.classify({"transport": "gh", "argv": argv}, load())
    assert op is None and verdict["decision"] == "deny"


@pytest.mark.parametrize("parent", ["3", "20", "1234567"])
def test_the_guard_accepts_a_bare_number_parent(parent):
    argv = ["gh", "issue", "edit", "20", "--repo", HERE, "--parent", parent]
    op, bound, verdict = guard.classify({"transport": "gh", "argv": argv}, load())
    assert verdict is None and op == "set_parent" and bound["parent"] == parent
