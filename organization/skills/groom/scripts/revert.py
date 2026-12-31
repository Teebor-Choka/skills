"""Block 8: revert a run's changes as a new batch of inverse proposals (INV-6, D11).

`plan_revert` never writes. For each item it reads the run's change blocks from the item's comments
(hash verified), falls back to the run's local log when a block is edited or gone, and accepts a
source only when its records match the item's current state (each changed field still holds the
run's last `after`). When the comment and the log both match but disagree, the log wins: the hash
proves integrity, not authorship, and the log is out of reach of third parties. An item no source
matches refuses the whole revert, so nothing is half planned. The inverse proposals carry the
revert run's id and the original tiers, so they go through the same approvals and guard as any
batch. Additive changes have no inverse op in the contract; they are listed for a manual undo.
See `references/change-log.md`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Mapping

import changelog
from changes import OP_TIER, Proposal

INVERTIBLE = ("edit_text", "set_parent")


class RevertError(RuntimeError):
    """No source matches an item's current state; the message says why, per item. Nothing changed."""


@dataclass
class RevertPlan:
    """`proposals`: inverse proposals for approval. `manual`: additive records with no inverse op
    (`{item, op, field, proposal}`). `sources`: per item, `comment` or `log`. `notes`: warnings."""

    proposals: list[Proposal] = field(default_factory=list)
    manual: list[dict[str, Any]] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _applied_from_log(run_id: str, state_dir) -> list[dict[str, Any]] | None:
    """Applied records of the run in order, one per proposal; None when the log is missing."""
    if not changelog.log_path(run_id, state_dir=state_dir).exists():
        return None
    out, seen = [], set()
    for event in changelog.read_log(run_id, state_dir=state_dir):
        rec = event["record"]
        if event["event"] == "applied" and rec.get("proposal") not in seen:
            seen.add(rec.get("proposal"))
            out.append(rec)
    return out


def changed_items(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> list[str]:
    """Item keys the run's local log shows as changed, in first-change order."""
    keys: list[str] = []
    for rec in _applied_from_log(run_id, state_dir) or []:
        if str(rec.get("item")) not in keys:
            keys.append(str(rec.get("item")))
    return keys


def _fold(records: list[Mapping[str, Any]]) -> dict[str, tuple[Any, Any, str]]:
    """Per invertible field: (first before, last after, op)."""
    out: dict[str, tuple[Any, Any, str]] = {}
    for rec in records:
        if rec.get("op") in INVERTIBLE:
            f = rec.get("field")
            first = out[f][0] if f in out else rec.get("before")
            out[f] = (first, rec.get("after"), rec["op"])
    return out


def _matches(records: list[Mapping[str, Any]], item: Mapping[str, Any]) -> bool:
    return all(f in item and item.get(f) == after for f, (_, after, _) in _fold(records).items())


def _key(records: list[Mapping[str, Any]]) -> list[tuple]:
    return [(r.get("proposal"), r.get("op"), r.get("field"), repr(r.get("before")), repr(r.get("after"))) for r in records]


def _from_comment(run_id: str, key: str, item: Mapping[str, Any]) -> tuple[list | None, str]:
    blocks = [b for b in changelog.parse_blocks(item.get("comments") or [])
              if b["run_id"] == run_id or b["run_id"] is None]
    if not blocks:
        return None, "comment block missing"
    if not all(b["valid"] and b["item"] == key for b in blocks):
        return None, "comment block hash mismatch (edited)"
    records = [r for b in blocks for r in b["records"]]
    if not _matches(records, item):
        return None, "comment records do not match the current state"
    return records, ""


def _from_log(run_id: str, key: str, item: Mapping[str, Any], log: list | None) -> tuple[list | None, str]:
    if log is None:
        return None, "local log missing"
    records = [r for r in log if str(r.get("item")) == key]
    if not records:
        return None, "no record in the local log"
    if not _matches(records, item):
        return None, "log records do not match the current state"
    return records, ""


def plan_revert(run_id: str, items: Mapping[str, Mapping[str, Any]], *, revert_run_id: str,
                state_dir: str | os.PathLike[str] | None = None) -> RevertPlan:
    """Inverse proposals for `run_id` on `items` (key to item as read now). Raises RevertError naming
    each item no source matches; the plan is all or nothing."""
    log = _applied_from_log(run_id, state_dir)
    plan, refused = RevertPlan(), []
    for key in sorted(items, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k))):
        item, key = items[key], str(key)
        from_comment, why_comment = _from_comment(run_id, key, item)
        from_log, why_log = _from_log(run_id, key, item, log)
        if from_comment is not None and from_log is not None and _key(from_comment) != _key(from_log):
            plan.notes.append(f"item {key}: the comment block disagrees with the local log; using the log")
            from_comment = None
        if from_comment is not None:
            records, plan.sources[key] = from_comment, "comment"
        elif from_log is not None:
            records, plan.sources[key] = from_log, "log"
        else:
            refused.append(f"item {key}: {why_comment}; {why_log}")
            continue
        for f, (first, last, op) in _fold(records).items():
            if first == last:
                continue
            if first is None:  # no contract op clears a value (an adopted orphan's parent)
                plan.manual += [{"item": key, "op": r.get("op"), "field": f, "proposal": r.get("proposal")}
                                for r in records if r.get("op") == op and r.get("field") == f]
                continue
            plan.proposals.append(Proposal.new(
                run_id=revert_run_id, item=key, op=op, field=f, before=last, after=first,
                cluster=f"revert:{run_id}" if OP_TIER[op] == "move" else None,
                reason=f"revert of run {run_id}", evidence=(f"source: {plan.sources[key]}",)))
        plan.manual += [{"item": key, "op": r.get("op"), "field": r.get("field"), "proposal": r.get("proposal")}
                        for r in records if r.get("op") not in INVERTIBLE]
    if refused:
        raise RevertError(f"revert of run {run_id} refused, nothing changed: no change record matches the "
                          f"current state of " + " | ".join(refused))
    return plan
