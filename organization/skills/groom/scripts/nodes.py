"""Block 2: the groom node model.

One node shape for tracker items and local docs. Validation lives here; the graph checks (single
parent, acyclicity, rank, budget, secrets) live in `snapshot.py`. Editability is derived, never trusted
from input: only a tracker item that is not a synced mirror is editable (INV-4, D10).

Messages name a node by its id only when the id is a string that passes the secret scan; parent,
`mirror_of` and other field values are never quoted (INV-9).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from secretscan import key_label, scan_text

KINDS = ("org", "segment", "project", "epic", "item", "doc")
SOURCES = ("tracker", "local-doc")
RELATION = "serves"
RANK = {"org": 0, "segment": 1, "project": 2, "epic": 3, "item": 4}  # a doc has no rank: it is never a parent
STRUCTURE_KINDS = ("org", "segment", "project", "epic")
SERVES_TARGET_KINDS = ("epic", "item")

_INPUT_FIELDS = frozenset(
    {"id", "kind", "editable", "parent", "source", "mirror_of", "flags", "activity", "refs", "title", "description",
     "closed"}
)
_URI = re.compile(r"[a-z][a-z0-9+.-]*:\S+")  # the schema's `uri` pattern, matched in full


class NodeError(ValueError):
    """A node or an edge is malformed, or a write targets a node that is read-only."""


def _is_uri(value: Any) -> bool:
    return isinstance(value, str) and _URI.fullmatch(value) is not None


def label(node_id: Any) -> str:
    """A node id as it may appear in a message: anything but a clean string id is withheld."""
    if isinstance(node_id, str) and len(node_id) <= 512 and not scan_text(node_id):
        return node_id
    return "<id withheld>"


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO 8601 timestamp with a UTC offset; `Z` is accepted on every Python 3 version."""
    text = value[:-1] + "+00:00" if value[-1:] in ("Z", "z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("is not an ISO 8601 timestamp") from None
    if parsed.tzinfo is None:  # naive or date-only: the instant is ambiguous, so it is rejected
        raise ValueError("needs a time and a UTC offset (Z or +HH:MM)")
    return parsed


def _text(value: Any, what: str, node_id: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise NodeError(f"node {label(node_id)}: {what} must be a string or null")
    return value


def _string_list(value: Any, what: str, node_id: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
        raise NodeError(f"node {label(node_id)}: {what} must be a list of strings")
    return sorted(set(value))


def _editable(kind: str, source: str, mirror_of: str | None) -> bool:
    return kind == "item" and source == "tracker" and mirror_of is None


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    parent: str | None
    source: str
    mirror_of: str | None = None
    flags: tuple[tuple[str, str], ...] = ()  # (name, evidence)
    activity: str | None = None
    refs_verified: tuple[str, ...] = ()
    refs_unverified: tuple[str, ...] = ()
    title: str | None = None
    description: str | None = None
    closed: bool = False  # the tracker says the item is closed; kept in the snapshot, never groomed
    editable: bool = field(init=False)

    def __post_init__(self) -> None:
        # Validated here, not only in from_dict, so a directly constructed node cannot be inconsistent.
        if not _is_uri(self.id):
            raise NodeError(f"node id {label(self.id)} is not a URI such as tracker:<scope>/<key>")
        if self.kind not in KINDS:
            raise NodeError(f"node {label(self.id)}: kind must be one of {', '.join(KINDS)}")
        if self.source not in SOURCES:
            raise NodeError(f"node {label(self.id)}: source must be one of {', '.join(SOURCES)}")
        if (self.kind == "doc") != (self.source == "local-doc") or (self.kind == "doc") != self.id.startswith("doc:"):
            raise NodeError(f"node {label(self.id)}: a doc node needs source local-doc and a doc: id, and only a doc does")
        if self.parent is not None and not _is_uri(self.parent):
            raise NodeError(f"node {label(self.id)}: parent must be a node id or null")
        if self.mirror_of is not None and not _is_uri(self.mirror_of):
            raise NodeError(f"node {label(self.id)}: mirror_of must be a node id or null")
        if self.mirror_of == self.id:
            raise NodeError(f"node {label(self.id)}: mirror_of names the node itself")
        if not isinstance(self.closed, bool):
            raise NodeError(f"node {label(self.id)}: closed must be true or false")
        object.__setattr__(self, "editable", _editable(self.kind, self.source, self.mirror_of))

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Node":
        node_id = raw.get("id")
        if not _is_uri(node_id):
            raise NodeError(f"node id {label(node_id)} is not a URI such as tracker:<scope>/<key>")
        unknown = sorted(key_label(k) for k in set(raw) - _INPUT_FIELDS)
        if unknown:
            raise NodeError(f"node {label(node_id)}: unknown field(s) {', '.join(unknown)}")

        kind = raw.get("kind")
        parent = raw.get("parent")
        if isinstance(parent, (list, tuple, set)):
            raise NodeError(f"node {label(node_id)}: exactly one parent allowed, got {len(parent)}")

        activity = _text(raw.get("activity"), "activity", node_id)
        if activity is not None:
            try:
                parse_timestamp(activity)
            except ValueError as exc:
                raise NodeError(f"node {label(node_id)}: activity {exc}") from None

        flags = []
        for entry in raw.get("flags", []):
            if not isinstance(entry, Mapping) or set(entry) != {"name", "evidence"}:
                raise NodeError(f"node {label(node_id)}: a flag is an object with name and evidence")
            if not all(isinstance(entry[k], str) and entry[k] for k in ("name", "evidence")):
                raise NodeError(f"node {label(node_id)}: a flag needs a name and non-empty evidence")
            flags.append((entry["name"], entry["evidence"]))

        refs = raw.get("refs", {})
        if not isinstance(refs, Mapping) or not set(refs) <= {"verified", "unverified"}:
            raise NodeError(f"node {label(node_id)}: refs is an object with verified and unverified lists")

        node = cls(
            id=node_id,
            kind=kind,
            parent=parent,
            source=raw.get("source", "local-doc" if kind == "doc" else "tracker"),
            mirror_of=raw.get("mirror_of"),
            flags=tuple(sorted(set(flags))),
            activity=activity,
            refs_verified=tuple(_string_list(refs.get("verified", []), "refs.verified", node_id)),
            refs_unverified=tuple(_string_list(refs.get("unverified", []), "refs.unverified", node_id)),
            title=_text(raw.get("title"), "title", node_id),
            description=_text(raw.get("description"), "description", node_id),
            closed=raw.get("closed", False),
        )
        if "editable" in raw and raw["editable"] is not node.editable:
            raise NodeError(f"node {label(node_id)}: editable is derived ({node.editable}); the input claims otherwise")
        return node

    def to_dict(self) -> dict[str, Any]:
        out = {
            "id": self.id,
            "kind": self.kind,
            "editable": self.editable,
            "parent": self.parent,
            "source": self.source,
            "mirror_of": self.mirror_of,
            "flags": [{"name": n, "evidence": e} for n, e in self.flags],
            "activity": self.activity,
            "refs": {"verified": list(self.refs_verified), "unverified": list(self.refs_unverified)},
            "title": self.title,
            "description": self.description,
        }
        if self.closed:  # optional: absent means open, so snapshots of open items keep their bytes
            out["closed"] = True
        return out


_DECIDING_FIELDS = ("editable", "kind", "source", "mirror_of")


def assert_editable(node: Node | Mapping[str, Any]) -> None:
    """Reject a write proposal that targets a node groom may not edit. Fails closed: every field that
    decides editability must be present, and the stored flag must agree with the derived value."""
    if isinstance(node, Mapping):
        node_id = node.get("id")
        missing = [k for k in _DECIDING_FIELDS if k not in node]
        if missing:
            raise NodeError(f"node {label(node_id)} is read-only: missing {', '.join(missing)}")
        editable, kind, source, mirror_of = (node[k] for k in _DECIDING_FIELDS)
    elif isinstance(node, Node):
        node_id, editable, kind, source, mirror_of = node.id, node.editable, node.kind, node.source, node.mirror_of
    else:
        raise NodeError("write target is not a node")
    if not (editable is True and _editable(kind, source, mirror_of)):
        why = "synced mirror" if mirror_of else f"{kind} node from {source}"
        raise NodeError(f"node {label(node_id)} is read-only ({why}); only tracker items can be written")
