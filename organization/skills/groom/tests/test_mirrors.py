"""Block 6: mirror matching (D17).

One test per mirror row of the Block 6 tables, plus boundaries: ambiguous keys stay unpaired, a key
that is a prefix of another key does not match, the input is never mutated, and the output is stable.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import mirrors  # noqa: E402
import nodes  # noqa: E402

EPIC = "tracker:example-team/ENG-1"
PRIMARY = "tracker:example-team/ENG-12"
OTHER = "tracker:example-team/ENG-120"
GH = "tracker:example-owner/service-a/7"

MANIFEST = {
    "mirrors": [
        {
            "system": "github",
            "scope": ["example-owner/service-a", "example-owner/service-b"],
            "pair_by": "key_in_title",
            "read_only": True,
        }
    ]
}


def item(node_id, **extra):
    base = {"id": node_id, "kind": "item", "parent": EPIC, "source": "tracker"}
    base.update(extra)
    return base


def backlog():
    return [
        item(PRIMARY, title="Retry failed uploads"),
        item(OTHER, title="Cache upload tokens"),
    ]


def by_id(items):
    return {i["id"]: i for i in items}


def test_mirror_pair_sets_mirror_of_from_title():
    items = backlog() + [item(GH, title="[ENG-12] Retry failed uploads")]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert by_id(result.items)[GH]["mirror_of"] == PRIMARY
    assert result.pairs == {GH: PRIMARY}
    assert result.unmatched == {}
    assert by_id(result.items)[PRIMARY].get("mirror_of") is None


def test_paired_mirror_becomes_read_only_node():
    items = backlog() + [item(GH, title="ENG-12 retry")]
    paired = by_id(mirrors.pair_mirrors(items, MANIFEST).items)[GH]
    assert nodes.Node.from_dict(paired).editable is False


def test_key_in_body_rule_reads_the_body_not_the_title():
    manifest = {"mirrors": [dict(MANIFEST["mirrors"][0], pair_by="key_in_body")]}
    in_title = item(GH, title="ENG-12 retry", description="no key here")
    in_body = item(GH, title="retry", description="Synced from ENG-12.")
    assert mirrors.pair_mirrors(backlog() + [in_title], manifest).pairs == {}
    assert mirrors.pair_mirrors(backlog() + [in_body], manifest).pairs == {GH: PRIMARY}


def test_link_rule_needs_a_link_ending_in_the_key():
    manifest = {"mirrors": [dict(MANIFEST["mirrors"][0], pair_by="link")]}
    linked = item(GH, title="retry", description="Tracked at https://tracker.example.org/team/issue/ENG-12 ok")
    bare = item(GH, title="retry", description="see ENG-12")
    assert mirrors.pair_mirrors(backlog() + [linked], manifest).pairs == {GH: PRIMARY}
    assert mirrors.pair_mirrors(backlog() + [bare], manifest).pairs == {}


def test_mirror_rule_absent_stays_unpaired_with_evidence():
    items = backlog() + [item(GH, title="Retry failed uploads", description="no key anywhere")]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert result.pairs == {}
    assert by_id(result.items)[GH].get("mirror_of") is None
    assert set(result.unmatched) == {GH}
    assert result.unmatched[GH]


def test_key_that_prefixes_another_key_does_not_match():
    # ENG-120 is in the set; a mirror naming only ENG-1200 must not pair with ENG-12 or ENG-120.
    items = backlog() + [item(GH, title="ENG-1200 something")]
    assert mirrors.pair_mirrors(items, MANIFEST).pairs == {}
    items = backlog() + [item(GH, title="ENG-120 something")]
    assert mirrors.pair_mirrors(items, MANIFEST).pairs == {GH: OTHER}


def test_two_different_keys_are_ambiguous_and_not_guessed():
    items = backlog() + [item(GH, title="ENG-12 and ENG-120 together")]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert result.pairs == {}
    assert "ambiguous" in result.unmatched[GH]
    assert ("ENG-12" in result.unmatched[GH]) and ("ENG-120" in result.unmatched[GH])


def test_key_for_item_outside_the_set_is_unmatched():
    items = backlog() + [item(GH, title="ENG-999 gone")]
    assert set(mirrors.pair_mirrors(items, MANIFEST).unmatched) == {GH}


def test_numeric_keys_need_a_hash_prefix():
    primary = item("tracker:example-owner/primary-repo/12", title="Primary")
    manifest = {"mirrors": [dict(MANIFEST["mirrors"][0], scope="example-owner/service-a")]}
    plain = item(GH, title="Bump to version 12")
    hashed = item(GH, title="Follow-up of #12")
    assert mirrors.pair_mirrors([primary, plain], manifest).pairs == {}
    assert mirrors.pair_mirrors([primary, hashed], manifest).pairs == {GH: primary["id"]}


def test_a_mirror_system_item_is_never_a_primary():
    other_mirror = "tracker:example-owner/service-b/3"
    items = backlog() + [
        item(other_mirror, title="ENG-12 copy"),
        item(GH, title="see example-owner/service-b/3 and 3"),
    ]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert result.pairs == {other_mirror: PRIMARY}
    assert GH in result.unmatched


def test_items_outside_every_mirror_scope_are_untouched():
    items = backlog() + [item("tracker:example-team/ENG-30", title="mentions ENG-12")]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert result.pairs == {} and result.unmatched == {}
    assert result.items == items


def test_existing_mirror_of_with_present_primary_is_kept():
    items = backlog() + [item(GH, title="no key", mirror_of=PRIMARY)]
    result = mirrors.pair_mirrors(items, MANIFEST)
    assert result.pairs == {GH: PRIMARY} and result.unmatched == {}


def test_system_field_marks_mirror_membership():
    manifest = {"mirrors": [{"system": "github", "scope": "example-owner/elsewhere", "pair_by": "key_in_title"}]}
    gh = item("tracker:example-owner/odd-scope#4", title="ENG-12 retry", system="github")
    assert mirrors.pair_mirrors(backlog() + [gh], manifest).pairs == {gh["id"]: PRIMARY}


def test_no_mirror_rules_changes_nothing():
    items = backlog() + [item(GH, title="ENG-12")]
    result = mirrors.pair_mirrors(items, {})
    assert result.items == items and result.pairs == {} and result.unmatched == {}


def test_input_is_not_mutated_and_output_is_stable():
    items = backlog() + [item(GH, title="ENG-12 retry")]
    before = copy.deepcopy(items)
    first = mirrors.pair_mirrors(items, MANIFEST)
    assert items == before
    assert mirrors.pair_mirrors(list(reversed(items)), MANIFEST).pairs == first.pairs
    # a second pass over the paired output adds nothing (INV-14)
    again = mirrors.pair_mirrors(first.items, MANIFEST)
    assert again.items == first.items and again.pairs == first.pairs


def test_accepts_a_loaded_manifest(tmp_path):
    import manifest as mf

    path = tmp_path / "groom.yaml"
    path.write_text(
        "org: example-org\n"
        "tracker: {profile: linear, server: example-linear, scope: example-team}\n"
        "repos: {roots: [./repo]}\n"
        "mirrors:\n"
        "  - {system: github, scope: example-owner/service-a, pair_by: key_in_title}\n",
        encoding="utf-8",
    )
    loaded = mf.load_manifest(path)
    result = mirrors.pair_mirrors(backlog() + [item(GH, title="ENG-12 retry")], loaded)
    assert result.pairs == {GH: PRIMARY}


def test_one_key_naming_two_primaries_is_ambiguous_in_any_input_order():
    # A multi-repo scope can give two primaries the same number; the last one must not win silently.
    repo_a = item("tracker:example-owner/repo-a/12", title="Primary in repo a")
    repo_b = item("tracker:example-owner/repo-b/12", title="Primary in repo b")
    mirror = item(GH, title="Follow-up of #12")
    manifest = {"mirrors": [dict(MANIFEST["mirrors"][0], scope="example-owner/service-a")]}
    forward = mirrors.pair_mirrors([repo_a, repo_b, mirror], manifest)
    backward = mirrors.pair_mirrors([mirror, repo_b, repo_a], manifest)
    assert forward.pairs == {} and set(forward.unmatched) == {GH}
    assert repo_a["id"] in forward.unmatched[GH] and repo_b["id"] in forward.unmatched[GH]
    assert forward.pairs == backward.pairs and forward.unmatched == backward.unmatched


def test_only_an_item_can_be_a_mirror():
    """The snapshot lets only an item carry mirror_of, so an epic in a mirror scope stays unpaired."""
    epic_copy = {"id": GH, "kind": "epic", "parent": EPIC, "source": "tracker", "title": "Plan for ENG-12"}
    result = mirrors.pair_mirrors([item(PRIMARY, title="Primary"), epic_copy], MANIFEST)
    assert "mirror_of" not in next(i for i in result.items if i["id"] == GH)
    assert GH not in result.pairs
