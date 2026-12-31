"""Block 6: pair synced mirror items with their primary (D17).

`pair_mirrors(items, manifest)` applies the manifest's `mirrors` rules to plain item dicts. A mirror is an
item that belongs to a configured mirror system (its `system` field equals the rule's system, or its id
sits under one of the rule's scopes). It pairs with the primary item whose key appears in the mirror's
title, body or a link, as the rule's `pair_by` says. Only one distinct key may match: two keys are
ambiguous and nothing is guessed (INV-13). A paired mirror gets `mirror_of` set, which makes it read-only
(INV-4). An unpaired one is reported in `unmatched` with the reason.

Pure and deterministic: no I/O, no clock, inputs are never mutated. Item text is only searched, never
interpreted (INV-10). Stdlib only.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, NamedTuple, Sequence

_PRIMARY_KINDS = ("item", "epic")
_DEFAULT_FIELDS = ("title", "description")  # a rule without `pair_by` searches both
_FIELDS = {"key_in_title": ("title",), "key_in_body": ("description",), "link": ("description",)}
_FIELD_LABEL = {"title": "title", "description": "body"}


class MirrorResult(NamedTuple):
    items: list[dict]  # copies of the input, in input order, with mirror_of set on paired mirrors
    pairs: dict[str, str]  # mirror id -> primary id, sorted by mirror id
    unmatched: dict[str, str]  # mirror id -> evidence, sorted by mirror id


def _body(node_id: str) -> str:
    return node_id.split(":", 1)[1] if ":" in node_id else node_id


def item_key(node_id: str) -> str:
    """The tracker key of an id such as `tracker:<scope>/<key>`: its last segment."""
    return re.split(r"[/#]", _body(node_id))[-1]


def mirror_rule(item: Mapping[str, Any], rules: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The first rule whose mirror system the item belongs to, or None."""
    body = _body(str(item.get("id", "")))
    for rule in rules:
        system = item.get("system")
        if system is not None and system == rule.get("system"):
            return rule
        scope = rule.get("scope", [])
        scopes = [scope] if isinstance(scope, str) else scope
        if any(body.startswith(s + sep) for s in scopes for sep in ("/", "#")):
            return rule
    return None


def _mentions(text: str, key: str, link: bool) -> bool:
    if link:
        return bool(re.search(r"https?://[^\s<>()\[\]]*/" + re.escape(key) + r"(?![A-Za-z0-9-])", text))
    if key.isdigit():  # a bare number is too ambiguous: require `#12`
        return bool(re.search(r"(?<![\w/])#" + key + r"(?!\w)", text))
    return bool(re.search(r"(?<![A-Za-z0-9-])" + re.escape(key) + r"(?![A-Za-z0-9-])", text))


def pair_mirrors(items: Sequence[Mapping[str, Any]], manifest: Any) -> MirrorResult:
    """Pair mirror items with primaries. `manifest` is a `Manifest` or its `data` mapping."""
    data = getattr(manifest, "data", manifest) or {}
    rules = list(data.get("mirrors") or [])
    copies = [dict(i) for i in items]
    if not rules:
        return MirrorResult(copies, {}, {})

    ids = {i["id"] for i in copies}
    # Only an item can be a mirror: the snapshot rejects mirror_of on any other kind.
    member = {i["id"]: (mirror_rule(i, rules) if i.get("kind") == "item" else None) for i in copies}
    primaries: dict[str, list[str]] = {}  # key -> ids: one key can name several items across repos
    for i in sorted(copies, key=lambda i: i["id"]):
        if i.get("kind") in _PRIMARY_KINDS and member[i["id"]] is None and not i.get("mirror_of"):
            primaries.setdefault(item_key(i["id"]), []).append(i["id"])

    pairs: dict[str, str] = {}
    unmatched: dict[str, str] = {}
    for item in sorted(copies, key=lambda i: i["id"]):
        rule = member[item["id"]]
        if rule is None:
            continue
        if item.get("mirror_of") in ids:  # already linked to a present primary: keep it (INV-14)
            pairs[item["id"]] = item["mirror_of"]
            continue
        pair_by = rule.get("pair_by")
        fields = _FIELDS.get(pair_by, _DEFAULT_FIELDS)
        found = sorted(
            pid
            for key, owners in primaries.items()
            if any(_mentions(item.get(f) or "", key, pair_by == "link") for f in fields)
            for pid in owners
        )
        system = rule.get("system", "mirror")
        if len(found) == 1:
            pairs[item["id"]] = found[0]
        elif found:
            unmatched[item["id"]] = f"{system} mirror: ambiguous, text names several primaries ({', '.join(found)})"
        else:
            where = " or ".join(_FIELD_LABEL[f] for f in fields)
            unmatched[item["id"]] = f"{system} mirror: no primary key found in the {where}"

    for item in copies:
        if item["id"] in pairs:
            item["mirror_of"] = pairs[item["id"]]
    return MirrorResult(copies, pairs, unmatched)
