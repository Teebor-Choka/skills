"""`checks.verify_refs` stays linear and keeps its output.

`LegacyRefs` is the quadratic implementation as it was before the index (it rebuilt the key set and the
prefix set for every item), frozen here as the reference. The golden test runs it and the live code on
the committed fixtures and compares every result; the counting test fails when a per-item pass over the
whole item set comes back.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import checks  # noqa: E402
import mirrors  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-31T00:00:00Z"


class LegacyRefs:
    """The pre-index `verify_refs`, byte for byte, built on the live extractors."""

    @staticmethod
    def path_resolves(rel, roots):
        if os.path.isabs(rel) or rel.startswith("~") or ".." in rel.split("/"):
            return False
        for root in roots:
            real_root = os.path.realpath(root)
            candidate = os.path.realpath(os.path.join(real_root, rel))
            if os.path.commonpath([real_root, candidate]) == real_root and os.path.exists(candidate):
                return True
        return False

    @classmethod
    def verify_refs(cls, item, manifest, items):
        data = getattr(manifest, "data", manifest) or {}
        roots = list((data.get("repos") or {}).get("roots") or [])
        known = {mirrors.item_key(i["id"]) for i in items}
        prefixes = {k.rsplit("-", 1)[0] for k in known if checks._KEY.match(k)}
        own = mirrors.item_key(item["id"])
        description = checks._text(item, "description")
        backticked = {t.strip() for t in checks._BACKTICKED.findall(description)}
        paths, keys, symbols = checks._extract_refs(description)
        keys = {k for k in keys if k != own and (k in backticked or k.rsplit("-", 1)[0] in prefixes)}
        verified = [p for p in paths if cls.path_resolves(p, roots)] + [k for k in keys if k in known]
        unverified = ([p for p in paths if not cls.path_resolves(p, roots)] + [k for k in keys if k not in known]
                      + list(symbols))
        return sorted(verified), sorted(unverified)


def nodes_of(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Fixture items as node-shaped dicts, as `session._check_nodes` builds them."""
    prefix = f"tracker:{doc['scope']}/"
    return [
        {
            "id": prefix + i["key"], "kind": i["kind"], "title": i["title"], "description": i["description"],
            "parent": prefix + i["parent"] if i.get("parent") else None,
            "mirror_of": prefix + i["mirror_of"] if i.get("mirror_of") else None,
            "owner": None, "system": None, "activity": i.get("updated_at"),
            "labels": list(i.get("labels") or []), "repo": doc["scope"],
        }
        for i in doc["items"]
    ]


def with_cited_refs(items: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
    """Append items that cite real paths, missing paths, escapes, symbols and keys, so every branch runs."""
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "a.py").write_text("x", encoding="utf-8")
    (root / "README.md").write_text("x", encoding="utf-8")
    first, second = items[0]["id"], items[1]["id"]
    body = (
        "Cites `src/a.py:12`, `README.md`, `src/gone.py`, `../outside.md`, `/etc/passwd`, `~/x.md`, "
        f"`Widget.run()`, `{first.rsplit('/', 1)[-1]}`, `ZZZ-9`, and bare {second.rsplit('/', 1)[-1]} and QQQ-5."
    )
    extra = {"id": "tracker:fixture/EXTRA-1", "kind": "item", "title": "Extra", "description": body,
             "parent": None, "mirror_of": None, "owner": None, "system": None, "activity": None,
             "labels": [], "repo": "fixture"}
    return items + [extra]


@pytest.mark.parametrize("name", ["messy_backlog", "messy_backlog_large"])
def test_the_index_gives_the_legacy_refs_on_the_committed_fixtures(name, tmp_path):
    items = with_cited_refs(nodes_of(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))), tmp_path)
    data = {"stale_days": 90, "repos": {"roots": [str(tmp_path)]}, "mirrors": []}
    index = checks.ref_index(data, items)
    seen_verified = 0
    for item in items:
        expected = LegacyRefs.verify_refs(item, data, items)
        assert checks.verify_refs(item, data, items) == expected
        assert checks.verify_refs(item, data, items, index) == expected
        seen_verified += len(expected[0])
    assert seen_verified  # the golden run did cover the verified branch


@pytest.mark.parametrize("name", ["messy_backlog", "messy_backlog_large"])
def test_check_items_flags_equal_the_legacy_refs_flags(name, tmp_path):
    items = with_cited_refs(nodes_of(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))), tmp_path)
    data = {"stale_days": 90, "repos": {"roots": [str(tmp_path)]}, "mirrors": []}
    flags = checks.check_items(items, data, NOW)
    paired = mirrors.pair_mirrors(items, data)
    skip = set(paired.pairs) | set(paired.unmatched) | {i["id"] for i in paired.items if i.get("mirror_of")}
    for item in paired.items:
        if item.get("kind") not in checks.CHECKED_KINDS or item["id"] in skip:
            continue
        _, unverified = LegacyRefs.verify_refs(item, data, items)
        got = [f for f in flags[item["id"]] if f["name"] == "unverified-ref"]
        assert bool(got) == bool(unverified), item["id"]
        if unverified:
            listed = ", ".join(checks._short(u) for u in unverified[:10])
            assert listed in got[0]["evidence"]


def synthetic(n: int) -> list[dict[str, Any]]:
    return [
        {"id": f"tracker:example-team/ENG-{i}", "kind": "item", "title": f"Subject {i} alpha{i}",
         "description": f"See `src/a{i}.py` and ENG-{(i + 1) % n}.", "parent": None, "activity": "2026-12-20T00:00:00Z"}
        for i in range(n)
    ]


def test_verify_refs_does_not_walk_the_item_set_per_item(tmp_path, monkeypatch):
    """The key set and the prefix set are built once per run, not once per item (the quadratic cost)."""
    calls = 0
    real = mirrors.item_key

    def counting(node_id):
        nonlocal calls
        calls += 1
        return real(node_id)

    monkeypatch.setattr(mirrors, "item_key", counting)
    n = 300
    items = synthetic(n)
    data = {"stale_days": 90, "repos": {"roots": [str(tmp_path)]}, "mirrors": []}
    checks.check_items(items, data, NOW)
    assert calls < 20 * n, f"{calls} key lookups for {n} items"
    calls = 0
    index = checks.ref_index(data, items)
    for item in items:
        checks.verify_refs(item, data, items, index)
    assert calls < 3 * n, f"{calls} key lookups for {n} items with a shared index"


def test_path_lookups_are_cached_per_index(tmp_path):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    index = checks.ref_index({"repos": {"roots": [str(tmp_path)]}}, [])
    assert index.path_resolves("a.md") and not index.path_resolves("b.md")
    (tmp_path / "b.md").write_text("x", encoding="utf-8")
    assert not index.path_resolves("b.md")  # answered once per run; a new index sees the file
    assert checks.ref_index({"repos": {"roots": [str(tmp_path)]}}, []).path_resolves("b.md")
