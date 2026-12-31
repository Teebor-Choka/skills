"""Block 7: clusters and queue.

One test per row of both Block 7 tables, plus the precedence rules, the read-only gates (mirrors, docs,
epics), ask-later (`deferred_ids`), paging boundaries, proposal safety and determinism.
"""

from __future__ import annotations

import copy
import json
import random
import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import clusters  # noqa: E402
import nodes  # noqa: E402

SCOPE = "tracker:example-team"
EPIC = f"{SCOPE}/ENG-1"
EPIC_B = f"{SCOPE}/ENG-2"
PROJECT = f"{SCOPE}/platform"


def nid(n: int) -> str:
    return f"{SCOPE}/ENG-{100 + n}"


def flag(name: str, key: str = "x") -> dict:
    return {"name": name, "evidence": f"{name} evidence for {key}"}


def node(n: int, flags=(), *, kind="item", parent=EPIC, **extra) -> dict:
    node_id = nid(n)
    base = {
        "id": node_id,
        "kind": kind,
        "parent": parent,
        "source": "tracker",
        "flags": [flag(f, node_id) for f in flags],
        "activity": "2026-01-01T00:00:00Z",
        "title": f"Example item {n}",
    }
    base.update(extra)
    return base


def epic(key: str = EPIC) -> dict:
    return {"id": key, "kind": "epic", "parent": PROJECT, "source": "tracker", "flags": [], "title": "Example epic"}


def project() -> dict:
    return {"id": PROJECT, "kind": "project", "parent": None, "source": "tracker", "flags": [], "title": "Example project"}


def base_nodes() -> list[dict]:
    return [project(), epic(EPIC), epic(EPIC_B)]


def build(items, **kw):
    return clusters.build_clusters(base_nodes() + list(items), **kw)


def by_type(result, ctype):
    return [c for c in result["clusters"] if c["type"] == ctype]


def item_ids(cluster) -> list[str]:
    return [i["id"] for i in cluster["items"]]


def homes(result) -> list[str]:
    ids = [i for c in result["clusters"] for i in item_ids(c)]
    ids += [q["id"] for q in result["queue"]]
    ids += [d["id"] for d in result["deferred"]]
    ids += [i for c in result["informational"] for i in item_ids(c)]
    return ids


def all_flag_fixture() -> list[dict]:
    """Every flag type at once, one item each, plus a few combinations."""
    return [
        node(1, ["duplicate-candidate"], parent=None),
        node(2, ["duplicate-candidate", "no-acceptance"]),
        node(3, ["stale"]),
        node(4, ["stale", "no-parent"], parent=None),
        node(5, ["stale", "unverified-ref"]),
        node(6, ["no-problem-statement"], parent=PROJECT),
        node(7, ["no-acceptance"], parent=EPIC),
        node(8, ["no-owner"], parent=EPIC_B),
        node(9, ["no-owner"], parent=PROJECT),
        node(10, ["no-parent"], parent=None),
        node(11, ["unverified-ref"]),
        node(12, ["unmatched-mirror"], parent=None),
        node(13, [], mirror_of=nid(3)),
        node(14, ["no-problem-statement", "no-parent"], parent=None),
        node(15, []),
    ]


FIXTURE_PAIRS = [{"a": nid(1), "b": nid(2), "score": 0.9}]


# ---- Block 7 verification table, positive ----------------------------------------------------------


def test_every_flagged_item_has_exactly_one_home():
    items = all_flag_fixture()
    result = build(items, pairs=FIXTURE_PAIRS, deferred_ids=[nid(9)])
    placed = homes(result)
    assert len(placed) == len(set(placed)), "an item has two homes"
    flagged = {i["id"] for i in items if i["flags"]} | {nid(13)}
    assert set(placed) == flagged
    assert nid(15) not in placed  # an unflagged item has no home


def test_order_is_by_items_affected_descending():
    items = [node(i, ["stale"]) for i in range(1, 13)]  # 12 stale
    items += [node(i, ["no-parent"], parent=None) for i in range(20, 25)]  # 5 orphans
    items += [node(i, ["no-problem-statement"], parent=PROJECT) for i in range(30, 33)]  # 3 unclear
    result = build(items, page_size=50)
    assert [(c["type"], len(c["items"])) for c in result["clusters"]] == [
        ("stale-batch", 12),
        ("needs-epic-single", 5),  # orphans nothing references: one group of one each
        ("unclear", 3),
    ]


def test_equal_size_clusters_are_ordered_by_id():
    items = [node(i, ["stale"]) for i in range(1, 4)] + [node(i, ["no-parent"], parent=None) for i in range(5, 8)]
    ids = [c["id"] for c in build(items)["clusters"]]
    assert ids == sorted(ids) and len(ids) == 2


def test_paging_forty_stale_items_page_size_ten():
    items = [node(i, ["stale"]) for i in range(1, 41)]
    result = build(items, page_size=10)
    assert len(result["pages"]) == 4
    paged = {c["id"]: c for c in result["clusters"]}
    seen = []
    for page in result["pages"]:
        assert sum(len(paged[cid]["items"]) for cid in page) <= 10
        for cid in page:
            seen += item_ids(paged[cid])
    assert len(seen) == 40 and len(set(seen)) == 40
    assert all(c["type"] == "stale-batch" for c in result["clusters"])


# ---- Block 7 verification table, adversarial -------------------------------------------------------


def test_item_both_stale_and_orphan_is_placed_by_precedence_and_keeps_both_flags():
    result = build([node(1, ["no-parent", "stale"], parent=None)])
    assert item_ids(by_type(result, "stale-batch")[0]) == [nid(1)]
    assert by_type(result, "orphans") == []
    entry = by_type(result, "stale-batch")[0]["items"][0]
    assert {f["name"] for f in entry["flags"]} == {"no-parent", "stale"}
    assert all(f["evidence"] for f in entry["flags"])


@pytest.mark.parametrize("given", [[], [project(), epic()], [node(1), node(2)]])
def test_empty_input_is_nothing_to_groom_not_an_error(given):
    result = clusters.build_clusters(given)
    assert result["status"] == "nothing_to_groom"
    assert result["message"]
    assert result["clusters"] == [] and result["pages"] == [] and result["queue"] == []
    assert result["deferred"] == [] and result["informational"] == []


def test_circular_duplicate_candidates_form_one_set_of_three():
    items = [node(i, ["duplicate-candidate"]) for i in (1, 2, 3)]
    ring = [
        {"a": nid(1), "b": nid(2), "score": 0.9},
        {"a": nid(2), "b": nid(3), "score": 0.8},
        {"a": nid(1), "b": nid(3), "score": 0.7},
    ]
    result = build(items, pairs=ring)
    sets = by_type(result, "duplicate-set")
    assert len(sets) == 1
    assert sorted(item_ids(sets[0])) == [nid(1), nid(2), nid(3)]
    assert result["queue"] == []


def test_circular_duplicate_set_from_evidence_when_no_pairs_are_given():
    def dup(n, others):
        listed = ", ".join(f"{nid(o)} (score 0.80)" for o in others)
        made = node(n)
        made["flags"] = [{"name": "duplicate-candidate", "evidence": f"similar title to {listed}; a candidate for the agent to judge, not a verdict"}]
        return made

    result = build([dup(1, [2, 3]), dup(2, [3, 1]), dup(3, [1, 2])])
    sets = by_type(result, "duplicate-set")
    assert len(sets) == 1 and len(sets[0]["items"]) == 3


def test_separate_duplicate_pairs_are_separate_sets():
    items = [node(i, ["duplicate-candidate"]) for i in (1, 2, 3, 4)]
    pairs = [{"a": nid(1), "b": nid(2), "score": 0.9}, {"a": nid(3), "b": nid(4), "score": 0.9}]
    sets = by_type(build(items, pairs=pairs), "duplicate-set")
    assert [sorted(item_ids(s)) for s in sets] == [[nid(1), nid(2)], [nid(3), nid(4)]]


def test_pairs_are_authoritative_over_truncated_evidence():
    truncated = {"name": "duplicate-candidate", "evidence": f"similar title to {nid(2)} (score 0.90), and 6 more; a candidate for the agent to judge, not a verdict"}
    first = node(1)
    first["flags"] = [truncated]
    items = [first] + [node(i, ["duplicate-candidate"]) for i in (2, 3)]
    pairs = [{"a": nid(1), "b": nid(2), "score": 0.9}, {"a": nid(2), "b": nid(3), "score": 0.8}]
    sets = by_type(build(items, pairs=pairs), "duplicate-set")
    assert len(sets) == 1 and len(sets[0]["items"]) == 3


# ---- precedence (clean-criteria.md rules 1 to 6) ---------------------------------------------------


def test_duplicate_outranks_rewrite_flags_and_both_stay_visible():
    items = [node(1, ["duplicate-candidate", "no-acceptance", "no-owner"]), node(2, ["duplicate-candidate"])]
    result = build(items, pairs=[{"a": nid(1), "b": nid(2), "score": 0.8}])
    (dup,) = by_type(result, "duplicate-set")
    entry = next(i for i in dup["items"] if i["id"] == nid(1))
    assert {f["name"] for f in entry["flags"]} == {"duplicate-candidate", "no-acceptance", "no-owner"}
    assert by_type(result, "unclear") == [] and by_type(result, "epic-children") == []


def test_duplicate_outranks_stale_and_orphan():
    items = [node(1, ["duplicate-candidate", "stale", "no-parent"], parent=None), node(2, ["duplicate-candidate"])]
    result = build(items, pairs=[{"a": nid(1), "b": nid(2), "score": 0.8}])
    assert [c["type"] for c in result["clusters"]] == ["duplicate-set"]


def test_duplicate_flag_without_a_partner_falls_through_to_the_next_rule():
    items = [node(1, ["duplicate-candidate", "stale"]), node(2, ["duplicate-candidate"])]
    result = build(items, pairs=[{"a": nid(1), "b": nid(2), "score": 0.8}], deferred_ids=[nid(2)])
    assert [(c["type"], item_ids(c)) for c in result["clusters"]] == [("stale-batch", [nid(1)])]
    assert [d["id"] for d in result["deferred"]] == [nid(2)]


def test_stale_and_unverified_ref_are_one_likely_abandoned_cluster():
    result = build([node(1, ["stale", "unverified-ref"]), node(2, ["stale"])])
    (batch,) = result["clusters"]
    assert batch["type"] == "stale-batch" and sorted(item_ids(batch)) == [nid(1), nid(2)]
    entry = next(i for i in batch["items"] if i["id"] == nid(1))
    assert "unverified-ref" in entry["evidence"] and "stale" in entry["evidence"]


def test_stale_outranks_rewrite_flags():
    result = build([node(1, ["stale", "no-problem-statement", "no-acceptance"])])
    assert [c["type"] for c in result["clusters"]] == ["stale-batch"]


def test_unverified_ref_alone_goes_to_the_queue():
    result = build([node(1, ["unverified-ref"])])
    assert result["clusters"] == []
    assert [q["id"] for q in result["queue"]] == [nid(1)]


def test_rewrite_flags_under_an_epic_form_one_cluster_per_epic():
    items = [
        node(1, ["no-problem-statement"], parent=EPIC),
        node(2, ["no-owner"], parent=EPIC),
        node(3, ["no-acceptance"], parent=EPIC_B),
    ]
    result = build(items)
    groups = by_type(result, "epic-children")
    assert len(groups) == 2
    by_epic = {c["epic"]: sorted(item_ids(c)) for c in groups}
    assert by_epic == {EPIC: [nid(1), nid(2)], EPIC_B: [nid(3)]}
    assert by_type(result, "unclear") == []


def test_unclear_outside_an_epic_and_unclear_outranks_orphans():
    items = [
        node(1, ["no-problem-statement"], parent=PROJECT),
        node(2, ["no-acceptance", "no-parent"], parent=None),
    ]
    result = build(items)
    (unclear,) = by_type(result, "unclear")
    assert sorted(item_ids(unclear)) == [nid(1), nid(2)]
    assert by_type(result, "orphans") == []
    entry = next(i for i in unclear["items"] if i["id"] == nid(2))
    assert {f["name"] for f in entry["flags"]} == {"no-acceptance", "no-parent"}


def test_no_parent_alone_is_an_orphan_and_no_owner_alone_is_queued():
    items = [node(1, ["no-parent"], parent=None), node(2, ["no-owner"], parent=PROJECT)]
    result = build(items)
    assert [(c["type"], item_ids(c)) for c in result["clusters"]] == [("needs-epic-single", [nid(1)])]
    assert [q["id"] for q in result["queue"]] == [nid(2)]


def test_epic_parent_must_be_present_in_the_input_to_form_epic_children():
    missing_epic = f"{SCOPE}/ENG-99"
    result = clusters.build_clusters([node(1, ["no-problem-statement"], parent=missing_epic)])
    assert by_type(result, "epic-children") == []
    assert [c["type"] for c in result["clusters"]] == ["unclear"]


def test_unknown_flag_only_goes_to_the_queue():
    result = build([node(1, ["something-new"])])
    assert [q["id"] for q in result["queue"]] == [nid(1)]


# ---- read-only nodes -------------------------------------------------------------------------------


def test_unmatched_mirror_goes_to_the_queue_alone_without_proposals():
    mirror = node(1, ["unmatched-mirror"], parent=None, system="github")
    result = build([mirror])
    assert result["clusters"] == []
    (entry,) = result["queue"]
    assert entry["id"] == nid(1) and entry["proposals"] == [] and entry["reason"] and entry["evidence"]


def test_paired_mirrors_are_informational_and_never_in_an_actionable_cluster():
    primary = node(1, ["stale"])
    mirror = node(2, [], mirror_of=nid(1))
    result = build([primary, mirror])
    assert nid(2) not in [i for c in result["clusters"] for i in item_ids(c)]
    assert nid(2) not in [q["id"] for q in result["queue"]]
    (info,) = result["informational"]
    assert info["type"] == "mirror-pairs" and info["actionable"] is False
    assert item_ids(info) == [nid(2)] and info["proposals"] == []
    assert info["items"][0]["mirror_of"] == nid(1)
    assert all(c["actionable"] is True for c in result["clusters"])


def test_a_paired_mirror_carrying_flags_still_never_joins_an_actionable_cluster():
    mirror = node(2, ["stale", "no-parent", "duplicate-candidate"], parent=None, mirror_of=nid(1))
    result = build([node(1, []), mirror], pairs=[{"a": nid(1), "b": nid(2), "score": 0.9}])
    assert result["clusters"] == []
    assert item_ids(result["informational"][0]) == [nid(2)]
    assert {f["name"] for f in result["informational"][0]["items"][0]["flags"]} >= {"stale"}


def test_a_mirror_listed_in_pairs_does_not_pull_its_primary_into_a_duplicate_set():
    mirror = node(2, ["duplicate-candidate"], mirror_of=nid(1))
    result = build([node(1, ["duplicate-candidate"]), mirror], pairs=[{"a": nid(1), "b": nid(2), "score": 0.9}])
    assert by_type(result, "duplicate-set") == []


def test_docs_and_structure_nodes_never_join_an_actionable_cluster():
    doc = {"id": "doc:example-repo/docs/plan.md", "kind": "doc", "parent": None, "source": "local-doc", "flags": [flag("stale"), flag("no-parent")]}
    flagged_project = dict(project(), flags=[flag("no-parent")])
    result = clusters.build_clusters([doc, flagged_project, epic()])
    assert result["clusters"] == []
    assert sorted(q["id"] for q in result["queue"]) == sorted([doc["id"], PROJECT])
    assert all(q["proposals"] == [] for q in result["queue"])


def test_flagged_epic_has_a_home_but_never_a_proposal():
    flagged = dict(epic(EPIC), flags=[flag("stale"), flag("no-parent")])
    result = clusters.build_clusters([project(), flagged, node(1, ["stale"])])
    (batch,) = result["clusters"]
    assert sorted(item_ids(batch)) == sorted([EPIC, nid(1)])
    assert {p["item"] for p in batch["proposals"]} == {nid(1)}


def test_only_editable_items_ever_receive_proposals():
    result = build(all_flag_fixture(), pairs=FIXTURE_PAIRS)
    editable = {n["id"] for n in all_flag_fixture() if n["kind"] == "item" and not n.get("mirror_of")}
    for cluster in result["clusters"] + result["informational"]:
        for proposal in cluster["proposals"]:
            assert proposal["item"] in editable
    for entry in result["queue"]:
        assert entry["proposals"] == []


# ---- ask-later (deferred_ids) ----------------------------------------------------------------------


def test_deferred_items_are_kept_out_of_clusters_and_listed():
    items = [node(i, ["stale"]) for i in (1, 2, 3)]
    result = build(items, deferred_ids=[nid(2)])
    assert sorted(item_ids(result["clusters"][0])) == [nid(1), nid(3)]
    (deferred,) = result["deferred"]
    assert deferred["id"] == nid(2) and deferred["flags"]


def test_deferred_id_that_is_not_flagged_or_unknown_is_ignored():
    result = build([node(1, ["stale"]), node(2, [])], deferred_ids=[nid(2), "tracker:example-team/ENG-999"])
    assert result["deferred"] == []
    assert item_ids(result["clusters"][0]) == [nid(1)]


def test_everything_deferred_is_nothing_to_groom_with_the_deferred_list_kept():
    result = build([node(1, ["stale"])], deferred_ids=[nid(1)])
    assert result["status"] == "nothing_to_groom"
    assert [d["id"] for d in result["deferred"]] == [nid(1)]


def test_deferring_an_item_never_changes_other_items_homes():
    items = [node(i, ["no-parent"], parent=None) for i in (1, 2, 3)]
    with_all = build(items)
    without = build(items, deferred_ids=[nid(3)])
    assert item_ids(with_all["clusters"][0]) == [nid(1), nid(2), nid(3)]
    assert item_ids(without["clusters"][0]) == [nid(1), nid(2)]


# ---- paging boundaries -----------------------------------------------------------------------------


def test_exactly_page_size_items_is_one_page_and_one_cluster_without_a_part_suffix():
    result = build([node(i, ["stale"]) for i in range(1, 11)], page_size=10)
    assert len(result["pages"]) == 1 and len(result["clusters"]) == 1
    assert result["clusters"][0]["id"] == "stale-batch"


def test_one_over_page_size_splits_into_parts_with_stable_ids():
    result = build([node(i, ["stale"]) for i in range(1, 12)], page_size=10)
    assert [len(c["items"]) for c in result["clusters"]] == [10, 1]
    ids = [c["id"] for c in result["clusters"]]
    assert ids == ["stale-batch:part-1", "stale-batch:part-2"]
    assert [c["part"] for c in result["clusters"]] == [{"index": 1, "of": 2}, {"index": 2, "of": 2}]
    assert len(result["pages"]) == 2


def test_small_clusters_share_a_page_up_to_the_page_size_in_order():
    items = [node(i, ["stale"]) for i in range(1, 7)] + [node(i, ["no-parent"], parent=None) for i in range(10, 14)]
    items += [node(i, ["no-acceptance"], parent=PROJECT) for i in range(20, 22)]
    result = build(items, page_size=10)  # 6 + 4 + 2: pages [6, 4] and [2]
    sizes = {c["id"]: len(c["items"]) for c in result["clusters"]}
    assert [[sizes[cid] for cid in page] for page in result["pages"]] == [[6, 4], [2]]


def test_a_duplicate_set_is_never_split_even_above_the_page_size():
    items = [node(i, ["duplicate-candidate"]) for i in range(1, 8)]
    pairs = [{"a": nid(i), "b": nid(i + 1), "score": 0.9} for i in range(1, 7)]
    result = build(items, pairs=pairs, page_size=3)
    assert len(result["clusters"]) == 1 and len(result["clusters"][0]["items"]) == 7
    assert result["pages"] == [[result["clusters"][0]["id"]]]


@pytest.mark.parametrize("bad", [0, -1, True, "10", 2.5])
def test_invalid_page_size_is_rejected(bad):
    with pytest.raises(ValueError):
        clusters.build_clusters([], page_size=bad)


# ---- proposals -------------------------------------------------------------------------------------

PROPOSAL_KEYS = {"op", "item", "field", "after", "tier", "reason", "evidence"}
OPS = {"comment", "set_parent", "edit_text", "add_label", "add_link"}  # the profile contract's ops
TIERS = {"additive", "rewrite", "move"}


def every_proposal(result):
    return [p for c in result["clusters"] + result["informational"] for p in c["proposals"]]


def test_proposals_have_a_typed_documented_shape():
    result = build(all_flag_fixture(), pairs=FIXTURE_PAIRS)
    proposals = every_proposal(result)
    assert proposals
    for p in proposals:
        assert set(p) == PROPOSAL_KEYS
        assert p["op"] in OPS and p["tier"] in TIERS
        assert p["reason"] and p["evidence"] and p["item"]


def test_proposals_never_close_delete_merge_set_state_or_remove_labels():
    result = build(all_flag_fixture(), pairs=FIXTURE_PAIRS, parent_hints={nid(10): EPIC})
    for p in every_proposal(result):
        assert p["op"] not in {"close", "delete", "merge", "cancel", "complete", "remove_label", "set_state"}
        assert p["field"] not in {"state", "status", "labels"}
        text = json.dumps(p).lower()
        assert "remove_label" not in text and "--remove-label" not in text


def test_duplicate_set_proposes_additive_comments_naming_the_other_members():
    items = [node(i, ["duplicate-candidate"]) for i in (1, 2)]
    (dup,) = by_type(build(items, pairs=[{"a": nid(1), "b": nid(2), "score": 0.9}]), "duplicate-set")
    assert {p["item"] for p in dup["proposals"]} == {nid(1), nid(2)}
    for p in dup["proposals"]:
        other = nid(2) if p["item"] == nid(1) else nid(1)
        assert (p["op"], p["field"], p["tier"]) == ("comment", "comments", "additive")  # changes.FIELDS
        assert other in p["after"]


def test_stale_and_unclear_clusters_propose_additive_comments_only():
    result = build([node(1, ["stale"]), node(2, ["no-acceptance"], parent=PROJECT), node(3, ["no-owner"], parent=EPIC)])
    proposals = every_proposal(result)
    assert {p["item"] for p in proposals} == {nid(1), nid(2), nid(3)}
    assert {(p["op"], p["tier"]) for p in proposals} == {("comment", "additive")}
    missing = next(p for p in proposals if p["item"] == nid(2))
    assert "acceptance" in missing["after"]


def test_orphans_list_same_scope_parent_candidates_and_propose_no_move_without_a_hint():
    other_scope_epic = {"id": "tracker:other-team/ENG-7", "kind": "epic", "parent": None, "source": "tracker", "flags": []}
    doc = {"id": "doc:example-repo/docs/plan.md", "kind": "doc", "parent": None, "source": "local-doc", "flags": []}
    items = [node(1, ["no-parent"], parent=None), other_scope_epic, doc]
    result = build(items)
    (orphans,) = result["clusters"]
    assert orphans["candidates"][nid(1)] == [EPIC, EPIC_B, PROJECT]  # same scope epics and projects only: no other scope, no doc
    assert orphans["proposals"] == []


def test_a_parent_hint_in_the_same_scope_becomes_a_move_proposal():
    result = build([node(1, ["no-parent"], parent=None)], parent_hints={nid(1): EPIC})
    (move,) = every_proposal(result)
    assert (move["op"], move["field"], move["after"], move["tier"]) == ("set_parent", "parent", EPIC, "move")


@pytest.mark.parametrize(
    "target",
    ["tracker:other-team/ENG-7", "doc:example-repo/docs/plan.md", nid(2), "tracker:example-team/ENG-404"],
)
def test_a_parent_hint_outside_the_candidates_is_never_proposed(target):
    extra = [
        {"id": "tracker:other-team/ENG-7", "kind": "epic", "parent": None, "source": "tracker", "flags": []},
        {"id": "doc:example-repo/docs/plan.md", "kind": "doc", "parent": None, "source": "local-doc", "flags": []},
        node(2, []),
    ]
    result = build([node(1, ["no-parent"], parent=None)] + extra, parent_hints={nid(1): target})
    assert every_proposal(result) == []


def test_a_parent_hint_for_a_mirror_or_doc_is_never_proposed():
    mirror = node(2, ["no-parent"], parent=None, mirror_of=nid(1))
    result = build([node(1, []), mirror], parent_hints={nid(2): EPIC, "doc:example-repo/docs/plan.md": EPIC})
    assert every_proposal(result) == []


# ---- determinism and hygiene -----------------------------------------------------------------------


def dump(result) -> str:
    return json.dumps(result, sort_keys=True)


def test_shuffled_input_gives_identical_output():
    items = base_nodes() + all_flag_fixture()
    expected = dump(clusters.build_clusters(items, pairs=FIXTURE_PAIRS, page_size=3, deferred_ids=[nid(9)]))
    rng = random.Random(7)
    for _ in range(10):
        shuffled = items[:]
        rng.shuffle(shuffled)
        again = dump(clusters.build_clusters(shuffled, pairs=list(reversed(FIXTURE_PAIRS)), page_size=3, deferred_ids=[nid(9)]))
        assert again == expected


def test_same_flags_in_a_different_order_give_identical_output():
    first = [node(1, ["stale", "no-parent", "unverified-ref"], parent=None)]
    second = [node(1, ["unverified-ref", "no-parent", "stale"], parent=None)]
    assert dump(build(first)) == dump(build(second))


def test_cluster_ids_do_not_depend_on_input_order_or_other_clusters():
    a = build([node(i, ["duplicate-candidate"]) for i in (5, 3, 4)], pairs=[{"a": nid(3), "b": nid(4), "score": 0.9}, {"a": nid(4), "b": nid(5), "score": 0.9}])
    assert a["clusters"][0]["id"] == f"duplicate-set:{nid(3)}"
    b = build([node(1, ["no-parent"], parent=None)] + [node(i, ["duplicate-candidate"]) for i in (5, 3, 4)], pairs=[{"a": nid(3), "b": nid(4), "score": 0.9}, {"a": nid(4), "b": nid(5), "score": 0.9}])
    assert f"duplicate-set:{nid(3)}" in [c["id"] for c in b["clusters"]]
    assert [c["id"] for c in by_type(build(all_flag_fixture()), "epic-children")] == [f"epic-children:{EPIC}", f"epic-children:{EPIC_B}"]


def test_input_is_not_mutated():
    items = base_nodes() + all_flag_fixture()
    snapshot = copy.deepcopy(items)
    clusters.build_clusters(items, pairs=copy.deepcopy(FIXTURE_PAIRS), parent_hints={nid(10): EPIC})
    assert items == snapshot


def test_every_item_and_queue_entry_carries_an_evidence_line():
    result = build(all_flag_fixture(), pairs=FIXTURE_PAIRS)
    entries = [i for c in result["clusters"] + result["informational"] for i in c["items"]] + result["queue"]
    assert entries and all(isinstance(e["evidence"], str) and e["evidence"] for e in entries)
    assert all(c["title"] and c["id"] for c in result["clusters"])


def test_output_is_json_serializable_and_node_objects_are_accepted():
    raw = [project(), epic(), node(1, ["stale"])]
    objects = [nodes.Node.from_dict(r) for r in raw]
    assert dump(clusters.build_clusters(objects)) == dump(clusters.build_clusters(raw))


def test_unflagged_items_are_not_placed_anywhere():
    result = build([node(1, []), node(2, ["stale"])])
    assert homes(result) == [nid(2)]


def test_status_is_ok_when_there_is_something_to_groom():
    assert build([node(1, ["stale"])])["status"] == "ok"
    assert build([node(1, ["unverified-ref"])])["status"] == "ok"  # a queue entry alone is work


# ---- review fixes -------------------------------------------------------------------------------------


def test_duplicate_node_ids_are_refused():
    """r5: with two nodes on one id, the input order decided which one counted."""
    a = node(1, ["stale"])
    b = dict(node(1, ["no-parent"], parent=None), title="other")
    for order in ([a, b], [b, a]):
        with pytest.raises(ValueError, match="more than once"):
            build(order)


def test_a_split_part_carries_only_its_own_items_proposals():
    """Kills `_split keeps every proposal in every part`."""
    result = build([node(n, ["stale"]) for n in range(1, 6)], page_size=2)
    parts = by_type(result, "stale-batch")
    assert len(parts) == 3
    for part in parts:
        assert part["proposals"] and {p["item"] for p in part["proposals"]} <= set(item_ids(part))
    assert sum(len(p["proposals"]) for p in parts) == 5


def test_a_mirror_epic_in_the_same_scope_is_never_an_orphan_candidate():
    """Kills `orphan candidates include mirrors`: a synced copy is read-only, never a parent to attach to."""
    mirror_epic = dict(epic(f"{SCOPE}/ENG-3"), mirror_of=EPIC)
    result = build([node(1, ["no-parent"], parent=None), mirror_epic], parent_hints={nid(1): f"{SCOPE}/ENG-3"})
    (orphans,) = by_type(result, "needs-epic-single")  # the hint is refused, so nothing moves it
    assert f"{SCOPE}/ENG-3" not in orphans["candidates"][nid(1)]
    assert orphans["candidates"][nid(1)] == [EPIC, EPIC_B, PROJECT] and orphans["proposals"] == []


def test_unknown_freshness_is_a_flag_but_never_a_stale_cluster():
    """INV-14: an item whose age cannot be read (groom's own comment was the last write) must not be
    proposed a "looks stale" comment on every run."""
    unknown = node(1, [], parent=EPIC)
    unknown["flags"] = [("stale", "no activity timestamp recorded, so freshness cannot be verified")]
    unknown["flags"] = [{"name": n, "evidence": e} for n, e in unknown["flags"]]
    measured = node(2, ["stale"])
    result = build([unknown, measured])
    assert item_ids(by_type(result, "stale-batch")[0]) == [nid(2)]
    assert nid(1) not in [i for c in result["clusters"] if c["type"] == "stale-batch" for i in item_ids(c)]
    carried = build([unknown, measured], stale_carried=[nid(1)])  # groom already called it stale
    assert item_ids(by_type(carried, "stale-batch")[0]) == [nid(1), nid(2)]


# ---- dismissed items (a human verdict, see verdicts.py) ---------------------------------------------------


def fingerprint_of(result, ctype, item_id):
    (cluster,) = [c for c in by_type(result, ctype) if item_id in item_ids(c)]
    return cluster["fingerprints"][item_id]


def test_every_cluster_item_has_a_fingerprint_that_is_stable_across_builds_and_input_order():
    items = all_flag_fixture()
    a = build(items, pairs=FIXTURE_PAIRS)
    b = build(list(reversed(items)), pairs=FIXTURE_PAIRS)
    for cluster in a["clusters"]:
        assert set(cluster["fingerprints"]) == set(item_ids(cluster))
        assert all(isinstance(f, str) and len(f) == 16 for f in cluster["fingerprints"].values())
    assert {c["id"]: c["fingerprints"] for c in a["clusters"]} == {c["id"]: c["fingerprints"] for c in b["clusters"]}


def test_a_fingerprint_follows_the_proposal_not_the_run():
    one = build([node(i, ["duplicate-candidate"]) for i in (1, 2)], pairs=[{"a": nid(1), "b": nid(2), "score": 0.9}])
    three = build([node(i, ["duplicate-candidate"]) for i in (1, 2, 3)],
                  pairs=[{"a": nid(1), "b": nid(2), "score": 0.9}, {"a": nid(2), "b": nid(3), "score": 0.9}])
    # item 1 is told about different partners, so a "no" to the first proposal is not a "no" to the second
    assert fingerprint_of(one, "duplicate-set", nid(1)) != fingerprint_of(three, "duplicate-set", nid(1))
    assert fingerprint_of(one, "duplicate-set", nid(1)) == fingerprint_of(one, "duplicate-set", nid(1))


def test_a_dismissed_item_leaves_its_cluster_and_is_listed_under_dismissed():
    items = [node(i, ["stale"]) for i in (1, 2, 3)]
    full = build(items)
    fp = fingerprint_of(full, "stale-batch", nid(2))
    result = build(items, dismissed={nid(2): {fp}})
    (batch,) = by_type(result, "stale-batch")
    assert item_ids(batch) == [nid(1), nid(3)] and {p["item"] for p in batch["proposals"]} == {nid(1), nid(3)}
    assert set(batch["fingerprints"]) == {nid(1), nid(3)}
    assert [d["id"] for d in result["dismissed"]] == [nid(2)]
    assert result["dismissed"][0]["fingerprint"] == fp and result["dismissed"][0]["cluster"] == "stale-batch"
    assert nid(2) not in homes(result)


def test_a_verdict_for_another_proposal_does_not_hide_the_item():
    items = [node(i, ["stale"]) for i in (1, 2)]
    result = build(items, dismissed={nid(1): {"0" * 16}})
    assert item_ids(by_type(result, "stale-batch")[0]) == [nid(1), nid(2)] and result["dismissed"] == []


def test_a_cluster_whose_items_are_all_dismissed_disappears_and_the_run_has_nothing_to_groom():
    items = [node(i, ["no-acceptance"], parent=PROJECT) for i in (1, 2)]
    full = build(items)
    dismissed = {i: {fingerprint_of(full, "unclear", i)} for i in (nid(1), nid(2))}
    result = build(items, dismissed=dismissed)
    assert result["clusters"] == [] and result["pages"] == []
    assert result["status"] == "nothing_to_groom" and "2 dismissed" in result["message"]
    assert len(result["dismissed"]) == 2


def test_dismissing_an_item_does_not_break_up_its_duplicate_set():
    items = [node(i, ["duplicate-candidate"]) for i in (1, 2, 3)]
    pairs = [{"a": nid(1), "b": nid(2), "score": 0.9}, {"a": nid(2), "b": nid(3), "score": 0.9}]
    fp = fingerprint_of(build(items, pairs=pairs), "duplicate-set", nid(3))
    result = build(items, pairs=pairs, dismissed={nid(3): {fp}})
    (dup,) = by_type(result, "duplicate-set")
    assert item_ids(dup) == [nid(1), nid(2)]
    assert all(nid(3) in p["after"] for p in dup["proposals"] if p["item"] == nid(2))  # the set is still the set


def test_dismissed_items_are_removed_before_a_cluster_is_split_into_pages():
    items = [node(n, ["stale"]) for n in range(1, 7)]
    full = build(items, page_size=2)
    dismissed = {nid(n): {fingerprint_of(full, "stale-batch", nid(n))} for n in (1, 2)}
    result = build(items, page_size=2, dismissed=dismissed)
    parts = by_type(result, "stale-batch")
    assert [item_ids(p) for p in parts] == [[nid(3), nid(4)], [nid(5), nid(6)]]
    assert [p["part"] for p in parts] == [{"index": 1, "of": 2}, {"index": 2, "of": 2}]
    assert all(set(p["fingerprints"]) == set(item_ids(p)) for p in parts)


def test_dismissed_output_is_deterministic_and_the_input_is_not_mutated():
    items = [node(i, ["stale"]) for i in (3, 1, 2)]
    fp = fingerprint_of(build(items), "stale-batch", nid(2))
    dismissed = {nid(2): {fp}}
    snapshot = copy.deepcopy(items)
    a = dump(build(items, dismissed=dismissed))
    assert a == dump(build(list(reversed(items)), dismissed=dismissed))
    assert items == snapshot and dismissed == {nid(2): {fp}}


def test_an_item_that_is_deferred_or_mirrored_is_never_listed_as_dismissed():
    result = build([node(1, ["stale"]), node(2, ["stale"])], deferred_ids=[nid(1)], dismissed={nid(1): {"f" * 16}})
    assert result["dismissed"] == [] and [d["id"] for d in result["deferred"]] == [nid(1)]


# ---- orphans: grouping by the issue references items cite ---------------------------------------------------
#
# `refs` is `{node id: [node ids it cites]}`, read from descriptions by `issue_refs.py`; clusters.py never
# reads text. Components are taken over all open, non-mirror items and epics, flagged or not.


def orphan(n, **extra):
    return node(n, ["no-parent"], parent=None, **extra)


def refs_of(*pairs):
    out: dict[str, list[str]] = {}
    for a, b in pairs:
        out.setdefault(a, []).append(b)
    return out


def moves(result):
    return [(p["item"], p["after"]) for p in every_proposal(result) if p["op"] == "set_parent"]


def test_a_component_that_cites_an_epic_moves_every_orphan_member_under_it():
    items = [orphan(1), orphan(2), orphan(3)]
    refs = refs_of((nid(1), nid(2)), (nid(2), EPIC), (nid(3), nid(1)))
    result = build(items, refs=refs)
    assert sorted(moves(result)) == [(nid(1), EPIC), (nid(2), EPIC), (nid(3), EPIC)]
    (cluster,) = result["clusters"]
    assert cluster["type"] == "orphans"
    for p in cluster["proposals"]:
        assert (p["op"], p["field"], p["tier"]) == ("set_parent", "parent", "move") and EPIC in p["evidence"]


def test_an_epic_that_cites_its_members_is_in_the_component_and_gets_them():
    items = [orphan(1), orphan(2)]
    result = build(items, refs=refs_of((EPIC, nid(1)), (EPIC, nid(2))))
    assert sorted(moves(result)) == [(nid(1), EPIC), (nid(2), EPIC)]


def test_a_component_with_no_epic_is_a_needs_epic_group_with_no_proposal():
    items = [orphan(1, title="Wrapper"), orphan(2, title="Child A"), orphan(3, title="Child B")]
    result = build(items, refs=refs_of((nid(2), nid(1)), (nid(3), nid(1))))
    (group,) = result["clusters"]
    assert group["type"] == "needs-epic" and group["id"] == f"needs-epic:{nid(1)}"
    assert item_ids(group) == [nid(1), nid(2), nid(3)] and group["proposals"] == [] and moves(result) == []
    assert group["suggested_epic"] == {"from": nid(1), "title": "Wrapper"}  # cited twice, the others never
    assert "groom cannot create" in group["note"] and "epic" in group["note"]
    assert group["actionable"] is True and set(group["fingerprints"]) == set(item_ids(group))


def test_the_most_cited_member_names_the_epic_and_ties_go_to_the_smallest_id():
    items = [orphan(1, title="First"), orphan(2, title="Second")]
    result = build(items, refs=refs_of((nid(1), nid(2)), (nid(2), nid(1))))
    assert by_type(result, "needs-epic")[0]["suggested_epic"]["from"] == nid(1)
    chain = build([orphan(i, title=f"T{i}") for i in (1, 2, 3)], refs=refs_of((nid(1), nid(2)), (nid(3), nid(2))))
    assert by_type(chain, "needs-epic")[0]["suggested_epic"] == {"from": nid(2), "title": "T2"}


def test_a_lone_orphan_is_its_own_group_of_one_in_one_single_cluster():
    result = build([orphan(1), orphan(2), orphan(3)])
    (single,) = result["clusters"]
    assert single["type"] == "needs-epic-single" and item_ids(single) == [nid(1), nid(2), nid(3)]
    assert single["proposals"] == [] and "groom cannot create" in single["note"] and "suggested_epic" not in single


def test_lone_orphans_and_a_needs_epic_group_are_split_by_page_size():
    singles = build([orphan(i) for i in range(1, 6)], page_size=2)
    assert [item_ids(c) for c in by_type(singles, "needs-epic-single")] == [[nid(1), nid(2)], [nid(3), nid(4)], [nid(5)]]
    members = [orphan(i) for i in range(10, 15)]
    refs = refs_of(*[(nid(i), nid(10)) for i in range(11, 15)])
    group = build(members, page_size=2, refs=refs)
    assert [len(c["items"]) for c in by_type(group, "needs-epic")] == [2, 2, 1]  # split like the others


def test_a_cycle_is_one_component():
    items = [orphan(i) for i in (1, 2, 3)]
    ring = refs_of((nid(1), nid(2)), (nid(2), nid(3)), (nid(3), nid(1)))
    (group,) = build(items, refs=ring)["clusters"]
    assert group["type"] == "needs-epic" and len(group["items"]) == 3
    assert sorted(moves(build(items, refs=dict(ring, **{nid(3): [nid(1), EPIC]})))) == [(nid(i), EPIC) for i in (1, 2, 3)]


def test_a_reference_to_an_item_that_is_not_in_the_run_connects_nothing():
    """Closed items and items past the budget are not passed in, so they neither join nor bridge."""
    gone = f"{SCOPE}/ENG-999"
    result = build([orphan(1), orphan(2)], refs=refs_of((nid(1), gone), (nid(2), gone)))
    (single,) = result["clusters"]
    assert single["type"] == "needs-epic-single" and item_ids(single) == [nid(1), nid(2)]


def test_a_parented_item_can_bridge_two_orphans_and_is_shown_as_related_but_is_not_a_member():
    bridge = node(2, [], parent=PROJECT)
    result = build([orphan(1), bridge, orphan(3)], refs=refs_of((nid(1), nid(2)), (nid(3), nid(2))))
    (group,) = result["clusters"]
    assert group["type"] == "needs-epic" and item_ids(group) == [nid(1), nid(3)]
    assert group["related"] == [nid(2)] and moves(result) == []


def test_an_epic_in_another_scope_cannot_be_the_target_and_says_so():
    other_epic = {"id": "tracker:other-team/ENG-7", "kind": "epic", "parent": None, "source": "tracker", "flags": []}
    result = build([orphan(1), other_epic], refs=refs_of((nid(1), other_epic["id"])))
    (group,) = result["clusters"]
    assert group["type"] == "needs-epic" and moves(result) == [] and "another scope" in group["note"]


def test_a_cross_scope_component_moves_each_member_under_an_epic_of_its_own_scope():
    other_epic = {"id": "tracker:other-team/ENG-7", "kind": "epic", "parent": None, "source": "tracker", "flags": []}
    far = dict(node(1, ["no-parent"], parent=None), id="tracker:other-team/ENG-8")
    result = build([orphan(1), far, other_epic], refs=refs_of((nid(1), far["id"]), (far["id"], other_epic["id"])))
    assert moves(result) == [("tracker:other-team/ENG-8", "tracker:other-team/ENG-7")]
    (group,) = by_type(result, "needs-epic")
    assert item_ids(group) == [nid(1)] and "another scope" in group["note"]
    assert group["related"] == []  # the member that moved has no parent yet, so it is not an item to look at


def test_a_component_that_reaches_two_epics_in_scope_gets_no_automatic_move():
    result = build([orphan(1)], refs=refs_of((nid(1), EPIC), (nid(1), EPIC_B)))
    (cluster,) = result["clusters"]
    assert cluster["type"] == "orphans" and cluster["proposals"] == []
    (entry,) = cluster["items"]
    assert EPIC in entry["evidence"] and EPIC_B in entry["evidence"] and "several" in entry["evidence"]


def test_an_epic_is_a_target_never_a_member():
    flagged_epic = dict(epic(EPIC), flags=[flag("no-parent")])
    result = clusters.build_clusters([project(), flagged_epic, orphan(1)], refs=refs_of((nid(1), EPIC)))
    assert moves(result) == [(nid(1), EPIC)]
    assert all(p["item"] != EPIC for p in every_proposal(result))


def test_a_parent_hint_still_wins_over_the_component():
    result = build([orphan(1)], refs=refs_of((nid(1), EPIC)), parent_hints={nid(1): EPIC_B})
    assert moves(result) == [(nid(1), EPIC_B)]


def test_mirrors_do_not_join_components():
    mirror = node(2, [], mirror_of=nid(3))
    result = build([orphan(1), mirror, node(3, [])], refs=refs_of((nid(1), nid(2)), (nid(2), nid(1))))
    (single,) = result["clusters"]
    assert single["type"] == "needs-epic-single" and item_ids(single) == [nid(1)]


def test_after_the_human_creates_the_epic_the_next_run_proposes_the_moves():
    items = [orphan(1), orphan(2)]
    refs = refs_of((nid(2), nid(1)))
    assert by_type(build(items, refs=refs), "needs-epic")
    created = {"id": f"{SCOPE}/ENG-50", "kind": "epic", "parent": PROJECT, "source": "tracker", "flags": []}
    with_epic = build(items + [created], refs=dict(refs, **{created["id"]: [nid(1), nid(2)]}))
    assert sorted(moves(with_epic)) == [(nid(1), created["id"]), (nid(2), created["id"])]
    assert by_type(with_epic, "needs-epic") == []


def test_a_rerun_after_the_moves_proposes_nothing():
    moved = [node(1, [], parent=EPIC), node(2, [], parent=EPIC)]
    result = build(moved, refs=refs_of((nid(2), nid(1)), (nid(1), EPIC)))
    assert result["clusters"] == [] and result["status"] == "nothing_to_groom"


def test_orphan_groups_are_deterministic_whatever_the_input_order():
    items = base_nodes() + [orphan(i) for i in (4, 1, 3, 2, 8, 9)]
    refs = refs_of((nid(1), nid(2)), (nid(3), nid(2)), (nid(8), EPIC))
    expected = dump(clusters.build_clusters(items, refs=refs))
    rng = random.Random(3)
    for _ in range(10):
        shuffled = items[:]
        rng.shuffle(shuffled)
        reordered = {k: list(reversed(v)) for k, v in refs.items()}
        assert dump(clusters.build_clusters(shuffled, refs=reordered)) == expected


def test_every_item_still_has_exactly_one_home_with_references_in_play():
    items = all_flag_fixture()
    refs = refs_of((nid(10), nid(14)), (nid(14), EPIC), (nid(4), nid(10)))
    result = build(items, pairs=FIXTURE_PAIRS, deferred_ids=[nid(9)], refs=refs)
    placed = homes(result)
    assert len(placed) == len(set(placed))


def test_a_dismissed_member_leaves_a_needs_epic_group_and_the_group_keeps_its_suggestion():
    items = [orphan(1, title="Wrapper"), orphan(2), orphan(3)]
    refs = refs_of((nid(2), nid(1)), (nid(3), nid(1)))
    full = build(items, refs=refs)
    fp = full["clusters"][0]["fingerprints"][nid(2)]
    result = build(items, refs=refs, dismissed={nid(2): {fp}})
    (group,) = result["clusters"]
    assert item_ids(group) == [nid(1), nid(3)] and group["suggested_epic"]["from"] == nid(1)
    assert [d["id"] for d in result["dismissed"]] == [nid(2)]


def test_the_fingerprint_of_an_orphan_changes_when_an_epic_appears():
    items = [orphan(1), orphan(2)]
    before = build(items, refs=refs_of((nid(2), nid(1))))
    created = {"id": f"{SCOPE}/ENG-50", "kind": "epic", "parent": PROJECT, "source": "tracker", "flags": []}
    after = build(items + [created], refs=refs_of((nid(2), nid(1)), (nid(1), created["id"])))
    assert before["clusters"][0]["fingerprints"][nid(1)] != after["clusters"][0]["fingerprints"][nid(1)]


# ---- review findings: dismissal and orphan grouping --------------------------------------------------------------


def test_dismissing_one_proposal_does_not_hide_the_items_other_finding():
    """Unclear and no-parent on one item that cites an epic: dismissing the unclear comment leaves the move."""
    a = node(1, ["no-acceptance", "no-parent"], parent=None)
    refs = refs_of((nid(1), EPIC))
    first = build([a], refs=refs)
    assert [c["type"] for c in first["clusters"]] == ["unclear"]
    fp = first["clusters"][0]["fingerprints"][nid(1)]
    second = build([a], refs=refs, dismissed={nid(1): {fp}})
    assert [c["type"] for c in second["clusters"]] == ["orphans"]
    assert moves(second) == [(nid(1), EPIC)] and [d["id"] for d in second["dismissed"]] == [nid(1)]


def test_dismissing_a_duplicate_set_member_leaves_its_orphan_finding():
    items = [node(1, ["duplicate-candidate", "no-parent"], parent=None), node(2, ["duplicate-candidate"])]
    pairs = [{"a": nid(1), "b": nid(2), "score": 0.9}]
    fp = build(items, pairs=pairs)["clusters"][0]["fingerprints"][nid(1)]
    result = build(items, pairs=pairs, dismissed={nid(1): {fp}})
    assert sorted(c["type"] for c in result["clusters"]) == ["duplicate-set", "needs-epic-single"] or \
        any(nid(1) in item_ids(c) for c in result["clusters"] if c["type"].startswith("needs-epic"))


def test_an_epic_does_not_bridge_two_components():
    refs = refs_of((nid(1), EPIC), (nid(2), EPIC_B), (EPIC, EPIC_B))
    result = build([orphan(1), orphan(2)], refs=refs)
    assert sorted(moves(result)) == [(nid(1), EPIC), (nid(2), EPIC_B)]


def test_the_epic_move_names_the_items_that_link_the_orphan_to_it():
    bridge = node(3, [], parent=PROJECT)
    result = build([orphan(1), bridge], refs=refs_of((nid(3), nid(1)), (nid(3), EPIC)))
    (p,) = [x for x in every_proposal(result) if x["op"] == "set_parent"]
    assert nid(3) in p["evidence"] and "linked by" in p["evidence"]


def test_related_lists_only_parented_items_and_the_suggestion_is_never_an_epic():
    other_epic = {"id": "tracker:other-team/ENG-7", "kind": "epic", "parent": None, "source": "tracker", "flags": []}
    items = [orphan(1, title="Alpha"), orphan(2, title="Beta"), node(3, [], parent=PROJECT), other_epic]
    refs = refs_of((nid(1), nid(2)), (nid(2), nid(3)), (nid(1), other_epic["id"]), (nid(2), other_epic["id"]))
    (group,) = by_type(build(items, refs=refs), "needs-epic")
    assert group["related"] == [nid(3)]
    assert not group["suggested_epic"]["from"].startswith("tracker:other-team")


def test_a_needs_epic_group_is_split_by_page_size_and_each_part_keeps_the_note():
    members = [orphan(i) for i in range(10, 15)]
    refs = refs_of(*[(nid(i), nid(10)) for i in range(11, 15)])
    result = build(members, page_size=2, refs=refs)
    parts = by_type(result, "needs-epic")
    assert [len(p["items"]) for p in parts] == [2, 2, 1] and all(len(p["items"]) <= 2 for p in parts)
    assert all("groom cannot create" in p["note"] and p["suggested_epic"]["from"] == nid(10) for p in parts)
    assert len({p["id"] for p in parts}) == 3 and result["pages"] == [[p["id"]] for p in parts]


# ---- the suggested epic comes from one repo ---------------------------------------------------------------------


def elsewhere(n, scope="other-team", **extra):
    """An orphan of another tracker scope (a repo); its id is `tracker:<scope>/ENG-<100+n>`."""
    rec = orphan(n, **extra)
    return dict(rec, id=f"tracker:{scope}/ENG-{100 + n}")


def other(n, scope="other-team"):
    return f"tracker:{scope}/ENG-{100 + n}"


def test_the_suggested_epic_comes_from_the_repo_holding_most_of_the_group():
    # the home repo's member is the most cited, but two members sit in the other repo
    items = [orphan(1, title="Home hub"), elsewhere(2, title="Away A"), elsewhere(3, title="Away B")]
    refs = refs_of((other(2), nid(1)), (other(3), nid(1)), (nid(1), other(2)))
    (group,) = by_type(build(items, refs=refs), "needs-epic")
    assert group["suggested_epic"]["from"] == other(2)  # the more cited of the repo with two members
    assert group["suggested_epic"]["title"] == "Away A"


def test_a_tie_between_repos_goes_to_the_most_cited_member_then_the_lowest_id():
    items = [orphan(1, title="Home"), elsewhere(2, title="Away")]
    even = build(items, refs=refs_of((nid(1), other(2)), (other(2), nid(1))))  # one member each, cited once each
    assert by_type(even, "needs-epic")[0]["suggested_epic"]["from"] == min(nid(1), other(2))
    bystander = node(4, [], parent=PROJECT, title="Bystander")  # not an orphan, so it adds no member to a repo
    busy = build(items + [bystander], refs=refs_of((nid(1), other(2)), (nid(4), other(2))))
    assert by_type(busy, "needs-epic")[0]["suggested_epic"]["from"] == other(2)  # cited twice, the home one never


def test_the_note_says_when_the_members_span_repos_and_where_the_suggestion_comes_from():
    items = [orphan(1), elsewhere(2), elsewhere(3)]
    (group,) = by_type(build(items, refs=refs_of((nid(1), other(2)), (other(3), other(2)))), "needs-epic")
    assert "span" in group["note"] and "other-team" in group["note"] and "example-team" in group["note"]
    assert "2 of 3" in group["note"]
    same = [orphan(1), orphan(2)]
    (calm,) = by_type(build(same, refs=refs_of((nid(1), nid(2)))), "needs-epic")
    assert "span" not in calm["note"]


def test_the_suggestion_does_not_depend_on_input_order():
    items = [orphan(1, title="Home"), elsewhere(2, title="Away A"), elsewhere(3, title="Away B")]
    refs = refs_of((nid(1), other(2)), (other(3), other(2)))
    forward = by_type(build(items, refs=refs), "needs-epic")[0]
    backward = by_type(build(list(reversed(items)), refs=refs), "needs-epic")[0]
    assert forward["suggested_epic"] == backward["suggested_epic"] and forward["note"] == backward["note"]
