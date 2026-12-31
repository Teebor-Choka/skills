"""Local human verdicts: what a person decided about a finding, kept next to the snapshot, never in the tracker.

`decide N dismiss` records one verdict per item of a cluster in `<workspace>/.agents/groom/verdicts.jsonl`,
an append-only file of one JSON object per line. A line is a `dismiss` record or a `withdraw` tombstone
naming a verdict id; nothing is ever rewritten. A record holds ids, a fingerprint, a content hash, the
activity the item had when it was read, the run, the decision and a timestamp: no item text, so the file
holds nothing a reader of the tracker could not already see (INV-9). Every line passes the secret scan
before it is written. Stdlib only.

Two kinds, by the cluster the verdict was given in:

- `stale`: "still active". The item's activity clock restarts at the verdict time (`Effects.stale_floor`),
  so it is flagged stale again only after `stale_days` more days. It suppresses nothing else.
- `proposal`: "not this". The proposal (its fingerprint, computed by `clusters.py`) is not made again while
  the item is unchanged: same content hash and no tracker activity newer than the activity recorded at the
  verdict, and the run still makes that finding (same fingerprint). A change to either lifts it.

Every verdict has one status, decided in `status`: active, lifted, expired or absent. Only active verdicts
are counted, noted in the snapshot or applied.

`skip` records nothing; it stays "not now".
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import nodes
import secretscan

FILE = "verdicts.jsonl"
SCHEMA = 1
KINDS = ("stale", "proposal")


class VerdictError(RuntimeError):
    """A verdict could not be written or withdrawn; the message never holds a value that failed the scan."""


def content_hash(item: Mapping[str, Any]) -> str:
    """What a person reads of an item: title, description and parent. Labels and activity are not content."""
    body = json.dumps([item.get("title"), item.get("description"), item.get("parent")], ensure_ascii=True)
    return hashlib.sha256(body.encode("ascii")).hexdigest()[:16]


def make_record(*, item: str, kind: str, cluster: str, fingerprint: str, flags: Iterable[str], content: str,
                activity: str | None, run: str, decision: str, at: str) -> dict[str, Any]:
    if kind not in KINDS:
        raise VerdictError(f"a verdict kind is one of {', '.join(KINDS)}")
    stamp = json.dumps([item, kind, fingerprint, run, decision, at], ensure_ascii=True)
    return {"v": SCHEMA, "op": "dismiss", "id": "v-" + hashlib.sha256(stamp.encode("ascii")).hexdigest()[:10],
            "item": item, "kind": kind, "cluster": cluster, "fingerprint": fingerprint, "flags": sorted(set(flags)),
            "content": content, "activity": activity, "run": run, "decision": decision, "at": at}


def _check(rec: Mapping[str, Any]) -> str:
    line = json.dumps(rec, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    kinds = secretscan.scan_text(line)
    if kinds:
        raise VerdictError(f"verdict for {nodes.label(rec.get('item'))}: secret-shaped string ({kinds[0]}) in the "
                           "record; nothing written, value not shown")
    return line


def _write(workspace_dir: str | os.PathLike[str], lines: Sequence[str]) -> Path:
    path = Path(workspace_dir) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write("".join(line + "\n" for line in lines))
    return path


def check(records: Iterable[Mapping[str, Any]]) -> list[str]:
    """The lines of these records, each scanned for secrets; raises before anything is written."""
    return [_check(r) for r in records]


def append(workspace_dir: str | os.PathLike[str], records: Iterable[Mapping[str, Any]]) -> Path | None:
    """Append dismiss records; all pass the secret scan first, or none is written."""
    lines = check(records)
    return _write(workspace_dir, lines) if lines else None


@dataclass
class Store:
    records: list[dict[str, Any]] = field(default_factory=list)
    withdrawn: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def active(self) -> list[dict[str, Any]]:
        """Dismiss records not withdrawn, in file order."""
        return [r for r in self.records if r["id"] not in self.withdrawn]


_ID = re.compile(r"v-[0-9a-f]{10}")
_FINGERPRINT = re.compile(r"[0-9a-f]{16}")
CLUSTER_TYPES = ("stale-batch", "duplicate-set", "epic-children", "unclear", "orphans", "needs-epic",
                 "needs-epic-single")


def _well_formed(doc: Mapping[str, Any]) -> bool:
    """Every field a later step reads has its shape, so a hand-edited or damaged line is skipped, never trusted."""
    texts = all(isinstance(doc.get(k), str) and doc[k] for k in ("item", "run", "decision"))
    return (texts and _ID.fullmatch(doc["id"]) is not None and doc.get("kind") in KINDS
            and doc.get("cluster") in CLUSTER_TYPES and isinstance(doc.get("fingerprint"), str)
            and _FINGERPRINT.fullmatch(doc["fingerprint"]) is not None
            and isinstance(doc.get("content"), str) and _instant(doc.get("at")) is not None
            and (doc.get("activity") is None or isinstance(doc["activity"], str))
            and isinstance(doc.get("flags"), list) and all(isinstance(f, str) for f in doc["flags"]))


def load(workspace_dir: str | os.PathLike[str]) -> Store:
    """Read the file. A line that is not a v1 object is skipped with a warning, never trusted."""
    store = Store()
    path = Path(workspace_dir) / FILE
    if not path.exists():
        return store
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            doc = None
        ok = isinstance(doc, dict) and doc.get("v") == SCHEMA and isinstance(doc.get("id"), str)
        if ok and doc.get("op") == "dismiss" and _well_formed(doc):
            store.records.append(doc)
        elif ok and doc.get("op") == "withdraw" and _ID.fullmatch(doc["id"]):
            store.withdrawn[doc["id"]] = doc
        else:
            store.warnings.append(f"verdicts file line {n} is not a readable v{SCHEMA} record; ignored")
    return store


def withdraw(workspace_dir: str | os.PathLike[str], ids: Iterable[str], *, run: str, at: str) -> list[str]:
    """Append a tombstone for each id; an id that names no active verdict refuses the whole call."""
    ids = list(dict.fromkeys(ids))
    active = {r["id"] for r in load(workspace_dir).active()}
    missing = [i for i in ids if i not in active]
    if missing:
        raise VerdictError("no verdict " + ", ".join(nodes.label(i) for i in missing) + " to withdraw; `verdicts` lists them")
    lines = [_check({"v": SCHEMA, "op": "withdraw", "id": i, "run": run, "at": at}) for i in ids]
    if lines:
        _write(workspace_dir, lines)
    return ids


# ---- effect ------------------------------------------------------------------------------------------


@dataclass
class Effects:
    """`dismissed`: node id -> {fingerprint: record} of proposal verdicts still in force. `stale_floor`:
    node id -> the latest in-force stale verdict time. `statuses`: verdict id -> its status, set once per
    verdict by `status`. `active`, `lifted` and `expired` count those statuses (`absent` is not counted)."""

    dismissed: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    stale_floor: dict[str, str] = field(default_factory=dict)
    statuses: dict[str, str] = field(default_factory=dict)
    active: int = 0
    lifted: int = 0
    expired: int = 0


def _instant(value: Any) -> datetime | None:
    try:
        return nodes.parse_timestamp(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def _newer(activity: Any, recorded: Any) -> bool:
    """Activity the verdict did not see. No activity now is not a change (groom's own comments leave None); an
    activity that cannot be read, or one where there was none at the verdict, counts as changed: showing more is safe."""
    if activity is None:
        return False
    a, r = _instant(activity), _instant(recorded)
    return True if a is None or r is None else a > r


ACTIVE, LIFTED, EXPIRED, ABSENT = "active", "lifted", "expired", "absent"


def status(rec: Mapping[str, Any], current: Mapping[str, Any] | None, *, now: str, stale_days: int,
           live: Mapping[str, Iterable[str]] | None = None) -> str:
    """The one place a verdict's status is decided.

    - `absent`: the item is not in this run (closed, or outside the scope).
    - `expired`: a stale verdict past `stale_days`, or dated after this run's clock (a future `--now` is no
      verdict of this moment: it would push the activity floor, and so the next stale flag, into the future).
    - `lifted`: a proposal verdict the item has moved past: its text changed, it has activity the verdict did
      not see, or, when `live` is given, the run no longer makes the finding that was dismissed.
    - `active`: in force.

    `live`: node id -> the fingerprints the run now makes or hides, known only after the clusters are built.
    Without it the fingerprint is not compared, which is what the clustering itself needs as input."""
    if current is None:
        return ABSENT
    if rec["kind"] == "stale":
        at, moment = _instant(rec["at"]), _instant(now)
        if at is None or moment is None or at > moment or moment - at > timedelta(days=stale_days):
            return EXPIRED
        return ACTIVE
    if current.get("content") != rec.get("content") or _newer(current.get("activity"), rec.get("activity")):
        return LIFTED
    if live is not None and rec["fingerprint"] not in set(live.get(rec["item"], ())):
        return LIFTED
    return ACTIVE


def effects(records: Iterable[Mapping[str, Any]], items: Mapping[str, Mapping[str, Any]], *, now: str,
            stale_days: int, live: Mapping[str, Iterable[str]] | None = None) -> Effects:
    """What the in-force verdicts do to this run. `items`: node id -> `{content, activity}` as read now.
    `live`: see `status`; pass it once the clusters exist, to count only the verdicts that still apply."""
    out = Effects()
    for rec in records:
        out.statuses[rec["id"]] = state = status(rec, items.get(rec["item"]), now=now, stale_days=stale_days, live=live)
        if state == ABSENT:
            continue
        setattr(out, state, getattr(out, state) + 1)
        if state != ACTIVE:
            continue
        if rec["kind"] == "stale":
            prior = out.stale_floor.get(rec["item"])
            if prior is None or _instant(rec["at"]) > _instant(prior):
                out.stale_floor[rec["item"]] = rec["at"]
        else:
            out.dismissed.setdefault(rec["item"], {})[rec["fingerprint"]] = dict(rec)
    return out
