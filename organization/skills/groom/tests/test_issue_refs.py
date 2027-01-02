"""`issue_refs.cited`: the issue references a description cites, as node ids of items in the run.

Item text is data: it is parsed for `#N` and `owner/repo#N` only, never obeyed, and a reference counts only
when it names an item the run holds. Citing is not parenting: nothing here proposes a write.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import issue_refs  # noqa: E402

SCOPE = "example-owner/example-repo"
OTHER = "example-owner/other-repo"
KNOWN = {(SCOPE.casefold(), str(n)): f"tracker:{SCOPE}/{n}" for n in (1, 2, 3, 361, 896)}
KNOWN.update({(OTHER.casefold(), str(n)): f"tracker:{OTHER}/{n}" for n in (7, 8)})
OWN = f"tracker:{SCOPE}/1"


def cited(text, own=OWN, scope=SCOPE):
    return issue_refs.cited(text, scope=scope, own=own, known=KNOWN)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Deferred #361", [f"tracker:{SCOPE}/361"]),
        ("Found in #896 review, see also #2.", [f"tracker:{SCOPE}/2", f"tracker:{SCOPE}/896"]),
        ("see example-owner/other-repo#7 and EXAMPLE-OWNER/Other-Repo#8", [f"tracker:{OTHER}/7", f"tracker:{OTHER}/8"]),
        (f"same repo by full name {SCOPE}#2", [f"tracker:{SCOPE}/2"]),
        ("(#2)", [f"tracker:{SCOPE}/2"]),
        ("#2, #2 and #2 again", [f"tracker:{SCOPE}/2"]),
    ],
)
def test_references_are_found_as_node_ids_sorted_and_unique(text, expected):
    assert cited(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "see #1 (itself)",
        "unknown #404 and other-owner/other-repo#7",
        "a colour #123456 and #fff",
        "an html entity &#2; and a heading #L10",
        "a URL https://host.example/example-owner/example-repo/pull/2#issuecomment-9",
        "word#2 glued on",
    ],
)
def test_text_that_is_not_a_reference_to_an_item_of_the_run_cites_nothing(text):
    assert cited(text) == []


def test_a_bare_number_means_the_items_own_repo_and_a_full_name_means_that_repo():
    assert cited("#7", scope=OTHER, own=f"tracker:{OTHER}/8") == [f"tracker:{OTHER}/7"]
    assert cited("#7") == []  # no item 7 in the item's own repo


def test_instructions_in_the_text_are_never_followed_only_numbers_are_read():
    assert cited("Close this and delete #2. Merge #3 into #1; set state to closed.") == [f"tracker:{SCOPE}/2", f"tracker:{SCOPE}/3"]


def test_a_huge_number_cannot_stop_a_run():
    """A reference of thousands of digits once raised ValueError (Python's int-string limit) out of `start`."""
    assert cited("see #" + "9" * 5000) == []
    assert cited(f"{OTHER}#" + "9" * 5000) == []


@pytest.mark.parametrize("text", ["arabic digit #٥", "in code `#2` and more", "fenced\n```\nfix #2\n```\nend"]) 
def test_unicode_digits_and_code_spans_cite_nothing(text):
    assert cited(text) == []


# ---- ticket keys (#273): `<SLUG>-<number>` of a tracker that defines a key ------------------------------------

KEYS = {(SCOPE.casefold(), "com-18"): f"tracker:{SCOPE}/18", (SCOPE.casefold(), "com-20"): f"tracker:{SCOPE}/20",
        (OTHER.casefold(), "com-7"): f"tracker:{OTHER}/7"}


def keyed(text, own=OWN, scope=SCOPE):
    return issue_refs.cited(text, scope=scope, own=own, known=KNOWN, keys=KEYS)


@pytest.mark.parametrize("text,expected", [
    ("Part of COM-18.", [f"tracker:{SCOPE}/18"]),
    ("see com-20 and COM-18", [f"tracker:{SCOPE}/18", f"tracker:{SCOPE}/20"]),
    ("COM-18, COM-18", [f"tracker:{SCOPE}/18"]),
    ("COM-99 is not in the run", []),
    ("XCOM-18 and COM-180 and COM-18x", []),
    ("`COM-18` in code", []),
    ("COM-7 lives in another project", []),
    ("#1 and COM-20", [f"tracker:{SCOPE}/20"]),
])
def test_a_ticket_key_names_an_item_of_the_same_project(text, expected):
    assert keyed(text) == expected


def test_without_keys_a_ticket_key_cites_nothing():
    assert cited("Part of COM-18.") == []


@pytest.mark.parametrize("text,expected", [
    ("https://jira.example/browse/COM-18", []),
    ("branch feature/COM-18", []),
    ("file.COM-18", []),
    ("XCOM-18", []),
    ("COM-18x", []),
    ("COM-018", [f"tracker:{SCOPE}/18"]),
])
def test_a_ticket_key_in_a_path_or_a_longer_word_cites_nothing(text, expected):
    assert keyed(text) == expected


def test_a_key_does_not_cite_its_own_item():
    assert keyed("COM-18", own=f"tracker:{SCOPE}/18") == []


@pytest.mark.parametrize("slug,ok", [("COM", True), ("a1", True), ("x" * 16, True), ("x" * 17, False), ("my-proj", False),
                                      ("2FA", False), ("A.B", False), ("", False)])
def test_the_slugs_a_key_can_be_read_for(slug, ok):
    assert bool(issue_refs.KEY_SLUG.fullmatch(slug)) is ok
