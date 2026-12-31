#!/usr/bin/env python3
"""Block 2: build the normalized groom snapshot (`groom-snapshot/v1`).

Input is normalized items (org, segment, project, epic, item nodes) and docs. Doc-to-item links are
`serves` edges, given on the doc as `serves: [<node id>, ...]`. The builder checks the node budget,
then scans every key and value of every record with the shared `secretscan` module before anything
else (INV-9: an error names the node id and the field path, with secret-shaped keys redacted, never a
value), then checks single parent, graph integrity and acyclicity. Output is deterministic: sorted
nodes, sorted edges, sorted keys.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import secretscan  # noqa: E402
from nodes import RANK, RELATION, SERVES_TARGET_KINDS, STRUCTURE_KINDS, Node, NodeError, label  # noqa: E402

SCHEMA_ID = "groom-snapshot/v1"
SNAPSHOT_FILE = "snapshot.json"


class SnapshotError(NodeError):
    """The input cannot form a valid snapshot."""


def secret_kinds(text: str) -> list[str]:
    """Labels of the secret patterns found in `text`; never the matched text."""
    return secretscan.scan_text(text)


def _check_secrets(records: list[Mapping[str, Any]]) -> None:
    for index, raw in enumerate(records):
        findings = secretscan.scan_mapping(raw)
        if findings:
            raw_id = raw.get("id")
            name = raw_id if isinstance(raw_id, str) and not secretscan.scan_text(raw_id) else f"#{index}"
            kind, path = findings[0]
            raise SnapshotError(f"node {label(name)}: secret-shaped string ({kind}) in field {path}; value not shown")


def _check_graph(by_id: Mapping[str, Node]) -> None:
    for node in by_id.values():
        if node.parent is not None:
            parent = by_id.get(node.parent)
            if parent is None:
                raise SnapshotError(f"node {node.id}: parent is not in the snapshot")
            if parent.kind == "doc":
                raise SnapshotError(f"node {node.id}: parent is a doc; a doc is never a parent")
            if node.kind == "doc":
                if parent.kind not in STRUCTURE_KINDS:
                    raise SnapshotError(f"node {node.id}: a doc's parent is null or one of {', '.join(STRUCTURE_KINDS)}")
            elif RANK[node.kind] < RANK[parent.kind]:
                raise SnapshotError(
                    f"node {node.id}: kind {node.kind} cannot sit under kind {parent.kind} "
                    "(rank org < segment < project < epic < item; a child never ranks above its parent)"
                )
        if node.mirror_of is not None:
            if node.kind != "item":
                raise SnapshotError(f"node {node.id}: only an item can carry mirror_of")
            if node.mirror_of not in by_id:
                raise SnapshotError(f"node {node.id}: mirror_of is not a node in the snapshot")


def _check_acyclic(by_id: Mapping[str, Node]) -> None:
    acyclic: set[str] = set()  # nodes whose whole parent chain is verified
    for start in sorted(by_id):
        path: list[str] = []
        on_path: set[str] = set()
        current: str | None = start
        while current is not None and current not in acyclic:
            if current in on_path:
                cycle = sorted(path[path.index(current):])
                raise SnapshotError(f"parent cycle among nodes {', '.join(cycle)}")
            on_path.add(current)
            path.append(current)
            current = by_id[current].parent
        acyclic.update(path)


def build_snapshot(
    items: Iterable[Mapping[str, Any]],
    docs: Iterable[Mapping[str, Any]] = (),
    *,
    budget: int | None = None,
) -> dict[str, Any]:
    items, docs = list(items), list(docs)
    if budget is not None and len(items) + len(docs) > budget:
        raise SnapshotError(f"node count {len(items) + len(docs)} exceeds the budget of {budget}; nothing written")
    for index, raw in enumerate(items + docs):
        if not isinstance(raw, Mapping):
            raise SnapshotError(f"record #{index} is not an object")
    _check_secrets(items + docs)

    by_id: dict[str, Node] = {}
    serves: list[tuple[str, str]] = []
    for raw, expect_doc in [(r, False) for r in items] + [(r, True) for r in docs]:
        node = Node.from_dict({k: v for k, v in raw.items() if k != "serves"})
        if (node.kind == "doc") != expect_doc:
            raise SnapshotError(f"node {node.id}: kind {node.kind} is not allowed in the {'docs' if expect_doc else 'items'} input")
        if "serves" in raw and node.kind != "doc":
            raise SnapshotError(f"node {node.id}: serves is only allowed on a doc")
        if node.id in by_id:
            raise SnapshotError(f"duplicate node id {node.id}")
        by_id[node.id] = node
        links = raw.get("serves", [])
        if not isinstance(links, (list, tuple)) or not all(isinstance(t, str) for t in links):
            raise SnapshotError(f"node {node.id}: serves must be a list of node ids")
        serves += [(node.id, target) for target in links]

    _check_graph(by_id)
    _check_acyclic(by_id)
    for src, dst in serves:
        if dst not in by_id or by_id[dst].kind not in SERVES_TARGET_KINDS:
            raise SnapshotError(f"node {src}: a serves target is not an epic or item in the snapshot")

    return {
        "schema": SCHEMA_ID,
        "nodes": [by_id[i].to_dict() for i in sorted(by_id)],
        "edges": [{"from": s, "to": d, "relation": RELATION} for s, d in sorted(set(serves))],
    }


def dumps(snap: Mapping[str, Any]) -> str:
    return json.dumps(snap, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def write_snapshot(snap: Mapping[str, Any], out_dir: str | os.PathLike[str]) -> Path:
    """Write `snapshot.json` atomically so a failure never leaves a truncated file."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    target = out / SNAPSHOT_FILE
    fd, tmp = tempfile.mkstemp(dir=out, prefix=".snapshot-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(dumps(snap))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the groom snapshot from normalized items and docs.")
    parser.add_argument("--input", required=True, help='JSON file: {"items": [...], "docs": [...]}')
    parser.add_argument("--out-dir", required=True, help="directory that receives snapshot.json")
    parser.add_argument("--budget", type=int, default=None, help="maximum node count")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        snap = build_snapshot(data.get("items", []), data.get("docs", []), budget=args.budget)
    except (NodeError, OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(write_snapshot(snap, args.out_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
