#!/usr/bin/env python3
"""Block 2: build the normalized groom snapshot (`groom-snapshot/v1`).

Input is normalized items (org, segment, project, epic, item nodes) and docs. Doc-to-item links are
`serves` edges, given on the doc as `serves: [<node id>, ...]`. The builder checks the node budget,
rejects secret-shaped strings in any text field (INV-9: the error names the node id, never the
value), and checks single parent and acyclicity. Output is deterministic: sorted nodes, sorted
edges, sorted keys.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

from nodes import RELATION, Node, NodeError  # noqa: E402

SCHEMA_ID = "groom-snapshot/v1"
SNAPSHOT_FILE = "snapshot.json"


class SnapshotError(NodeError):
    """The input cannot form a valid snapshot."""


SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[abeprs]-[0-9A-Za-z-]{10,}")),
    # 48+ hex chars: above a 40-char git SHA-1, which backlog text cites constantly.
    ("hex-run", re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{48,}(?![0-9A-Za-z])")),
)
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


def secret_kinds(text: str) -> list[str]:
    """Labels of the secret patterns found in `text`; never the matched text."""
    kinds = [kind for kind, rx in SECRET_PATTERNS if rx.search(text)]
    # Base64 needs upper, lower and a digit so long lowercase paths and words do not trip it.
    for run in _BASE64_RUN.findall(text):
        if re.search(r"[a-z]", run) and re.search(r"[A-Z]", run) and re.search(r"\d", run):
            kinds.append("base64-run")
            break
    return kinds


def _walk_strings(value: Any, path: str) -> Iterable[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key, sub in value.items():
            yield from _walk_strings(sub, f"{path}.{key}" if path else str(key))
    elif isinstance(value, (list, tuple)):
        for i, sub in enumerate(value):
            yield from _walk_strings(sub, f"{path}[{i}]")


def _check_secrets(records: list[Mapping[str, Any]]) -> None:
    for index, raw in enumerate(records):
        raw_id = raw.get("id")
        label = raw_id if isinstance(raw_id, str) and not secret_kinds(raw_id) else f"#{index}"
        for path, text in _walk_strings(raw, ""):
            kinds = secret_kinds(text)
            if kinds:
                raise SnapshotError(f"node {label}: secret-shaped string ({kinds[0]}) in field {path}; value not shown")


def _check_parents(by_id: Mapping[str, Node]) -> None:
    for node in by_id.values():
        if node.parent is not None and node.parent not in by_id:
            raise SnapshotError(f"node {node.id}: parent {node.parent} is not in the snapshot")
    for start in sorted(by_id):
        seen: list[str] = []
        current: str | None = start
        while current is not None and current not in seen:
            seen.append(current)
            current = by_id[current].parent
        if current is not None:
            cycle = sorted(seen[seen.index(current):])
            raise SnapshotError(f"parent cycle among nodes {', '.join(cycle)}")


def build_snapshot(
    items: Iterable[Mapping[str, Any]],
    docs: Iterable[Mapping[str, Any]] = (),
    *,
    budget: int | None = None,
) -> dict[str, Any]:
    items, docs = list(items), list(docs)
    if budget is not None and len(items) + len(docs) > budget:
        raise SnapshotError(f"node count {len(items) + len(docs)} exceeds the budget of {budget}; nothing written")
    _check_secrets(items + docs)

    by_id: dict[str, Node] = {}
    serves: list[tuple[str, str]] = []
    for raw, expect_doc in [(r, False) for r in items] + [(r, True) for r in docs]:
        links = raw.get("serves", []) if expect_doc else []
        node = Node.from_dict({k: v for k, v in raw.items() if k != "serves"})
        if (node.kind == "doc") != expect_doc:
            raise SnapshotError(f"node {node.id}: kind {node.kind} is not allowed in the {'docs' if expect_doc else 'items'} input")
        if node.id in by_id:
            raise SnapshotError(f"duplicate node id {node.id}")
        by_id[node.id] = node
        if not isinstance(links, (list, tuple)):
            raise SnapshotError(f"node {node.id}: serves must be a list of node ids")
        serves += [(node.id, target) for target in links]

    _check_parents(by_id)
    for src, dst in serves:
        if dst not in by_id or by_id[dst].kind == "doc":
            raise SnapshotError(f"node {src}: serves target {dst} is not an item or epic in the snapshot")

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
    except (NodeError, OSError, ValueError, AttributeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(write_snapshot(snap, args.out_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
