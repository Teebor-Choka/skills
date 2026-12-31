"""Block 8: change records in the item comment and in the per-run local log (INV-6, INV-9, INV-14).

A change record is a flat dict: `proposal`, `run_id`, `item`, `op`, `field`, `before`, `after`,
`tier`, `decision_id`, `at`. It never holds a proposal's `reason` or `evidence`, so no item text
beyond the changed fields reaches a comment. `render_block` puts the records of one run and item
into a comment body: a fixed header line, then a fenced `groom-change` block holding canonical JSON
with a `sha256:` content hash. The JSON keeps non-ASCII text as is (no `\\u` inflation) but escapes
every backtick and lone surrogate, so item text cannot close the fence. `parse_blocks` reads blocks
only from comment bodies that start with the header line.

The local log is `<state dir>/logs/<run_id>.jsonl`: one JSON object per line
(`{"event", "at", "record"}`), opened for append only, flushed and synced per line. It sits beside
the guard's `runs/` directory (mode 0700) and survives `finish_run`, so a later revert can read it.
Every raw string of a record (keys and values, before any JSON escaping) is secret-scanned before a
comment body or a log line is built, and the serialized text is scanned again; a finding refuses with
the item id only (INV-9).
See `references/change-log.md`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

import guard
import secretscan

BLOCK_TAG = "groom-change"
BLOCK_SCHEMA = "groom-change/v1"
BLOCK_HEADER = "groom change record"
LOG_DIR = "logs"
RECORD_FIELDS = ("proposal", "run_id", "item", "op", "field", "before", "after", "tier", "decision_id", "at")

_SURROGATE = re.compile(r"[\ud800-\udfff]")
_BLOCK_RE = re.compile(r"\A" + re.escape(BLOCK_HEADER) + r"\n```" + BLOCK_TAG + r"\n(?P<json>[^`]*)\n```\s*\Z")
_RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class ChangeLogError(RuntimeError):
    """A record cannot be written (secret-shaped content, bad run id). Never holds the value."""


def _canonical(value: Any) -> str:
    # Non-ASCII stays literal (CJK would grow 6x as \\u escapes); backticks and lone surrogates are
    # escaped, so the text holds no backtick (it cannot end the fence) and always encodes as UTF-8.
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).replace("`", "\\u0060")
    return _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def _digest(run_id: str, item: str, records: list[Mapping[str, Any]]) -> str:
    body = _canonical({"schema": BLOCK_SCHEMA, "run_id": run_id, "item": item, "records": records})
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for v in value:
            yield from _strings(v)


def has_secret(*values: Any) -> bool:
    """True when any raw string leaf (a key or a value, at any depth) is secret-shaped. Scanning the
    raw text matters: JSON escaping hides `api_key="..."` and `password:` followed by a newline."""
    return any(secretscan.scan_text(text) for v in values for text in _strings(v))


def _refuse_secrets(text: str, item: Any, where: str, *raw: Any) -> None:
    if has_secret(*raw) or secretscan.scan_text(text):
        raise ChangeLogError(f"item {item}: the {where} holds a secret-shaped string; refused")


def make_record(proposal: Any, decision_id: str, *, at: str) -> dict[str, Any]:
    """The change record of an approved proposal (only the changed field, never reason or evidence)."""
    return {"proposal": proposal.id, "run_id": proposal.run_id, "item": proposal.item, "op": proposal.op,
            "field": proposal.field, "before": proposal.before, "after": proposal.after, "tier": proposal.tier,
            "decision_id": decision_id, "at": at}


def render_block(run_id: str, item: str, records: list[Mapping[str, Any]]) -> str:
    """The comment body for `records` of one run and item. Raises ChangeLogError on a secret finding."""
    records = [{k: r.get(k) for k in RECORD_FIELDS} for r in records]
    doc = {"schema": BLOCK_SCHEMA, "run_id": run_id, "item": item, "records": records,
           "hash": _digest(run_id, item, records)}
    body = f"{BLOCK_HEADER}\n```{BLOCK_TAG}\n{_canonical(doc)}\n```"
    _refuse_secrets(body, item, "change record comment", run_id, item, records)
    return body


def parse_blocks(comments: Iterable[Any]) -> list[dict[str, Any]]:
    """Change blocks in comment order: `{run_id, item, records, hash, valid}`.

    `valid` is False when the hash does not match the content (an edited block). A comment that does
    not start with the header line is not a block, so a block quoted elsewhere never counts.
    """
    out = []
    for comment in comments:
        body = comment.get("body") if isinstance(comment, Mapping) else None
        m = _BLOCK_RE.match(body) if isinstance(body, str) else None
        if not m:
            continue
        try:
            doc = json.loads(m.group("json"))
        except ValueError:
            doc = None
        if not (isinstance(doc, dict) and doc.get("schema") == BLOCK_SCHEMA and isinstance(doc.get("records"), list)
                and all(isinstance(r, dict) for r in doc["records"])):
            out.append({"run_id": None, "item": None, "records": [], "hash": None, "valid": False})
            continue
        run_id, item, records = doc.get("run_id"), doc.get("item"), doc["records"]
        valid = isinstance(run_id, str) and isinstance(item, str) and doc.get("hash") == _digest(run_id, item, records)
        out.append({"run_id": run_id, "item": item, "records": records, "hash": doc.get("hash"), "valid": valid})
    return out


def recorded_ids(item: Mapping[str, Any], run_id: str) -> set[str]:
    """Proposal ids already recorded on `item` for `run_id` (the per run and item marker, INV-14).

    An edited block still counts: its change was made, and posting a second block would duplicate it.
    """
    ids: set[str] = set()
    for block in parse_blocks(item.get("comments") or []):
        if block["run_id"] == run_id:
            ids |= {r.get("proposal") for r in block["records"] if isinstance(r.get("proposal"), str)}
    return ids


def log_path(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        raise ChangeLogError("bad run id")
    base = Path(state_dir) if state_dir is not None else guard.resolve_state_dir()
    return base / LOG_DIR / f"{run_id}.jsonl"


def append(run_id: str, event: str, record: Mapping[str, Any], *, at: str | None = None,
           state_dir: str | os.PathLike[str] | None = None) -> None:
    """Append one event line to the run's log, synced to disk before returning."""
    line = json.dumps({"event": event, "at": at, "record": dict(record)}, sort_keys=True, ensure_ascii=True)
    _refuse_secrets(line, record.get("item"), "run log line", event, at, dict(record))
    path = log_path(run_id, state_dir=state_dir)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (line + "\n").encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)


def run_ids(*, state_dir: str | os.PathLike[str] | None = None) -> list[str]:
    """Run ids that have a local log, sorted."""
    base = (Path(state_dir) if state_dir is not None else guard.resolve_state_dir()) / LOG_DIR
    try:
        names = os.listdir(base)
    except OSError:
        return []
    return sorted(n[:-len(".jsonl")] for n in names if n.endswith(".jsonl") and _RUN_ID.match(n[:-len(".jsonl")]))


def read_log(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Every event of the run, in order; [] when the log is missing. A torn or undecodable line is skipped."""
    try:
        text = log_path(run_id, state_dir=state_dir).read_text(encoding="ascii", errors="replace")
    except FileNotFoundError:
        return []
    out = []
    for line in text.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("record"), dict):
            out.append(doc)
    return out
