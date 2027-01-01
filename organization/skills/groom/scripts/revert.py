"""Block 8: revert a run's changes as a new batch of inverse proposals (INV-6, D11).

`plan_revert` never writes. Trust order: the hash of a change block proves integrity, not authorship,
and anyone who can comment can post a correctly hashed block. So when the run's local log exists, it
is authoritative: only items it records are reverted, from its records; an item's valid comment block
that agrees with the log is noted as the source, an edited or disagreeing one is ignored with a note,
and a valid-looking block on an item the log does not record is listed under `manual` ("block without
a log record"), never turned into a proposal. Only when the log is gone do the comments count, and then
only blocks whose comment author is one of `author_ids` (groom's own identity, supplied by the caller;
without it a comment-only revert refuses). An item with no record in the source is skipped; an item
whose records do not match its current state (each changed field still holds the run's last `after`),
or whose block is edited or foreign, refuses the whole revert, so nothing is half planned. So does an item
with a write the log shows `pending` and nothing after (the run died mid-write): `changes.reconcile`
settles it first.

The inverse proposals carry the revert run's id and the original tiers, so they go through the same
approvals and guard as any batch. A revert move has no cluster, so a cluster approval never covers it:
each needs its own per-item approval. A label groom added is removed again (`remove_label`) only when the local
log shows it, the run was made in the scope being reverted, the item still carries the label, no earlier
revert removed it, and the item's own event history shows groom's `add_label` as the last change to that label
(`label_events`, a time window: see `_label_kept`). A history that cannot be read, or that shows a later change,
leaves the label to a manual look. Links and comments have no inverse op in the contract; they are listed for a manual undo.
See `references/change-log.md`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Iterable, Mapping

import changelog
import guard
import nodes
from changes import Proposal, ProposalError, reverted_already

INVERTIBLE = ("edit_text", "set_parent", "clear_parent")
NO_LOG_RECORD = "block without a log record"
# A label is removed only when the item's last event for it is a `labeled` one inside the window of the run's apply of
# that change, widened by this many seconds each side (clock skew between the tracker and this machine, and the
# seconds a write takes). GitHub's events do not say who labeled, so the window is the test, not the actor.
LABEL_WINDOW_TOLERANCE = 120
LABEL_CHANGED = "label was changed after groom added it; left as is"
LABEL_UNREADABLE = "label history could not be read; left as is"
LABEL_NO_EVENT = "no label event found for it; left as is"
LABEL_UNVERIFIED = "label time cannot be checked against a log stamped at batch start; left as is"


class RevertError(RuntimeError):
    """No source matches an item's current state; the message says why, per item. Nothing changed."""


@dataclass
class RevertPlan:
    """`proposals`: inverse proposals for approval. `manual`: records with no inverse op, and blocks the
    log does not back (`{item, op, field, proposal, reason}`). `sources`: per item, `comment` (the log and
    a valid block agree, or the log is gone) or `log`. `notes`: warnings."""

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


def _unsettled(run_id: str, state_dir) -> set[str]:
    """Items with a write logged `pending` and no outcome: the run died between the write and its log
    line, so the item may hold a change the log does not show as applied."""
    events: dict[str, tuple[str, set[str]]] = {}
    for event in changelog.read_log(run_id, state_dir=state_dir):
        rec = event["record"]
        item, seen = events.setdefault(str(rec.get("proposal")), (str(rec.get("item")), set()))
        seen.add(event["event"])
    return {item for item, seen in events.values()
            if "pending" in seen and not seen & {"applied", "recorded", "conflict", "failed-partial"}}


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


def _blocks(run_id: str, item: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The run's blocks on the item (an unparseable block counts: it may be an edited one), each with
    the author of the comment that holds it."""
    out = []
    for comment in item.get("comments") or []:
        for block in changelog.parse_blocks([comment]):
            if block["run_id"] == run_id or block["run_id"] is None:
                out.append(dict(block, author=comment.get("author") if isinstance(comment, Mapping) else None))
    return out


def _valid(block: Mapping[str, Any], key: str) -> bool:
    return bool(block["valid"]) and block["item"] == key


def _from_log(key: str, item: Mapping[str, Any], log: list, blocks: list, plan: RevertPlan) -> tuple[list | None, str]:
    records = [r for r in log if str(r.get("item")) == key]
    if not records:
        if any(_valid(b, key) for b in blocks):
            plan.manual.append({"item": key, "op": None, "field": None, "proposal": None, "reason": NO_LOG_RECORD})
            plan.notes.append(f"item {key}: a change block of this run that the local log does not back; not reverted")
        return None, ""
    if not _matches(records, item):
        return None, "log records do not match the current state"
    comment = [r for b in blocks if _valid(b, key) for r in b["records"]]
    if comment and _key(comment) == _key(records):
        plan.sources[key] = "comment"
    else:
        plan.sources[key] = "log"
        if blocks:
            plan.notes.append(f"item {key}: the comment block is edited or disagrees with the local log; using the log")
    return records, ""


def _from_comment(key: str, item: Mapping[str, Any], blocks: list, authors: set[str],
                  plan: RevertPlan) -> tuple[list | None, str]:
    if not blocks:
        return None, ""  # nothing recorded on this item for the run: skipped, not a refusal
    if not all(_valid(b, key) for b in blocks):
        return None, "comment block hash mismatch (edited)"
    if not all(isinstance(b["author"], str) and b["author"] in authors for b in blocks):
        return None, "comment block not written by the groom author"
    records = [r for b in blocks for r in b["records"]]
    if not _matches(records, item):
        return None, "comment records do not match the current state"
    plan.sources[key] = "comment"
    return records, ""


def _window(run_id: str, proposal: Any, state_dir) -> tuple[Any, Any, bool] | None:
    """`(start, end, write_stamped)` for one applied change, or None when the log holds no readable time for it.
    The span is the record's stamp (the start of its apply batch) and the FIRST `pending` line of the change (when
    its write started), widened by the tolerance each side; no `applied` line bounds it, because a resumed apply or a
    reconcile of a later run stamps one days later. Without a `pending` line the record stamp stands alone.
    `write_stamped` is False when the pending line carries the batch stamp too (a log of 8.9.1 or earlier, or a write
    in the same second), so the time of the write itself is not known."""
    try:
        events = changelog.read_log(run_id, state_dir=state_dir)
    except (changelog.ChangeLogError, OSError):
        return None
    mine = [e for e in events if e.get("event") in ("pending", "applied") and e["record"].get("proposal") == proposal]
    first = next((e for e in mine if e["event"] == "pending"), None)
    source = first or next(iter(mine), None)
    if source is None:
        return None
    try:
        batch = nodes.parse_timestamp(source["record"].get("at"))
        wrote = nodes.parse_timestamp(first["at"]) if first else batch
    except (ValueError, TypeError, IndexError, KeyError):
        return None
    slack = timedelta(seconds=LABEL_WINDOW_TOLERANCE)
    return min(batch, wrote) - slack, max(batch, wrote) + slack, wrote != batch


def _same_label(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()  # GitHub label names are case-insensitive


def _label_kept(events: Any, label: str, window: tuple[Any, Any, bool] | None) -> str | None:
    """Why groom's label is left alone (the manual reason), or None when it may be removed: the last event for
    `label` in `events` is a `labeled` one inside `window`. `events`: `[{event, label, at}]`, in any order. The reason
    names what was found: no event, a removal or a late label in a log that stamps the write (a change), or a late
    label in a log stamped at batch start with no removal (nothing says anyone changed it: unverifiable)."""
    if not isinstance(events, list) or window is None:
        return LABEL_UNREADABLE
    mine = []
    for n, e in enumerate(events):
        if (not isinstance(e, Mapping) or e.get("event") not in ("labeled", "unlabeled")
                or not isinstance(e.get("label"), str) or not isinstance(e.get("at"), str)):
            return LABEL_UNREADABLE
        try:
            at = nodes.parse_timestamp(e["at"])
        except ValueError:
            return LABEL_UNREADABLE
        if _same_label(e["label"], label):
            mine.append((at, n, e["event"]))
    if not mine:
        return LABEL_NO_EVENT
    at, _, kind = max(mine)
    if kind == "labeled" and window[0] <= at <= window[1]:
        return None
    if kind == "unlabeled" or any(k == "unlabeled" and t >= window[0] for t, _, k in mine) or window[2] or at < window[0]:
        return LABEL_CHANGED  # taken off since, before the apply began, or the log stamps the write and it is not there
    return LABEL_UNVERIFIED


def _plan_label_removals(run_id: str, key: str, item: Mapping[str, Any], records: list[Mapping[str, Any]],
                         revert_run_id: str, plan: RevertPlan, state_dir,
                         label_events: Callable[[str], Any] | None = None) -> set[str]:
    """`remove_label` for each label the run's own log shows groom added to this item, while the item still
    carries it and its event history (`label_events`, read once per item and only when a removal would be planned)
    shows groom's add as the last change to it. Only labels the log names are ever removed: never one the item holds
    from other automation or a person, or one a person took off and put back. A label that is already gone is noted
    as satisfied; one changed since, or whose history cannot be read, is listed for a manual look. Returns the ids of
    the `add_label` records that need no manual undo (removed, already gone, or listed here)."""
    history: list[Any] = []

    def events() -> Any:
        if not history:
            try:
                history.append(label_events(key) if label_events is not None else None)
            except Exception:  # noqa: BLE001 - whatever the reader raised, an unreadable history removes nothing
                history.append(None)
        return history[0]

    done: set[str] = set()
    planned: set[str] = set()
    for rec in records:
        label = rec.get("after")
        if rec.get("op") != "add_label" or rec.get("field") != "labels" or not isinstance(label, str):
            continue
        labels = item.get("labels")
        if not isinstance(labels, list):
            continue  # the read holds no label list: nothing can be said to still be there; listed for a manual undo
        source = f"{run_id}:{rec.get('proposal')}"
        if label not in labels:
            plan.notes.append(f"item {key}: label {label} added by run {run_id} is already gone; nothing to remove")
            done.add(rec.get("proposal"))
        elif reverted_already(source, key, state_dir):
            plan.notes.append(f"item {key}: label {label} added by run {run_id} was already reverted; the label there "
                              "now was put back by someone else and is left alone")
            done.add(rec.get("proposal"))
        elif label in planned:
            done.add(rec.get("proposal"))
        else:
            why = _label_kept(events(), label, _window(run_id, rec.get("proposal"), state_dir))
            if why:
                plan.manual.append({"item": key, "op": "add_label", "field": "labels",
                                    "proposal": rec.get("proposal"), "reason": why})
                done.add(rec.get("proposal"))
                continue
            try:
                plan.proposals.append(Proposal.new(
                    run_id=revert_run_id, item=key, op="remove_label", field="labels",
                    before=source, after=label, cluster=None,
                    reason=f"revert of run {run_id}", evidence=(f"source: {plan.sources[key]}",)))
            except ProposalError:
                continue  # not a plain label name or a record id this revert cannot cite: a manual undo
            planned.add(label)
            done.add(rec.get("proposal"))
    return done


def plan_revert(run_id: str, items: Mapping[str, Mapping[str, Any]], *, revert_run_id: str,
                state_dir: str | os.PathLike[str] | None = None,
                author_ids: Iterable[str] | None = None, scope: str | None = None,
                label_events: Callable[[str], Any] | None = None) -> RevertPlan:
    """Inverse proposals for `run_id` on `items` (key to item as read now, `comments[].author` set).

    `author_ids`: groom's own comment author ids (session `Run.groom_author`); needed only when the
    local log is gone. Raises RevertError naming each item no source matches; the plan is all or nothing.
    `scope`: the one repo of `items` (the revert run's scope entry). When the source run's guard file names other
    scopes only, the revert is refused: item numbers repeat across repos, so its records prove nothing here. When the
    file is gone, no label is removed (the labels go to `manual`); other changes revert as before.
    `label_events`: item key to the item's label events (`[{event, label, at}]`, `session.label_events_reader`), or
    None when they cannot be read. Without it no label is removed: each goes to `manual` as unreadable.
    """
    log = _applied_from_log(run_id, state_dir)
    authors = {a for a in (author_ids or ()) if isinstance(a, str) and a}
    if log is None and not authors:
        raise RevertError(f"revert of run {run_id} refused, nothing changed: the local log is missing, and a revert "
                          "from the comments alone needs groom's own comment author (author_ids), so a block a third "
                          "party posted is never trusted")
    plan, refused = RevertPlan(), []
    held = guard.run_scope(run_id, state_dir=state_dir) if scope is not None else None
    if held is not None and scope.casefold() not in {s.casefold() for s in held}:
        raise RevertError(f"revert of run {run_id} refused, nothing changed: that run was made in scope "
                          f"{', '.join(held) or '(none)'}, not {scope}; item numbers mean nothing across repos")
    labels_ok = log is not None and (scope is None or held is not None)
    unsettled = _unsettled(run_id, state_dir) if log is not None else set()
    for key in sorted(items, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k))):
        item, key = items[key], str(key)
        blocks = _blocks(run_id, item)
        if log is not None and key in unsettled:
            refused.append(f"item {key}: a write of the run is logged pending with no outcome; run reconcile "
                           "(a write run's apply_decisions) first")
            continue
        if log is not None:
            records, why = _from_log(key, item, log, blocks, plan)
        else:
            records, why = _from_comment(key, item, blocks, authors, plan)
        if why:
            refused.append(f"item {key}: {why}")
        if not records:
            continue
        for f, (first, last, op) in _fold(records).items():
            if first == last:
                continue
            if first is None and op == "set_parent" and f == "parent":
                # an adopted orphan: the inverse removes its parent, the one value an op may clear
                plan.proposals.append(Proposal.new(
                    run_id=revert_run_id, item=key, op="clear_parent", field=f, before=last, after=None, cluster=None,
                    reason=f"revert of run {run_id}", evidence=(f"source: {plan.sources[key]}",)))
                continue
            if first is None:  # no other op clears a value
                plan.manual += [{"item": key, "op": r.get("op"), "field": f, "proposal": r.get("proposal"),
                                 "reason": "no op clears a value"}
                                for r in records if r.get("op") == op and r.get("field") == f]
                continue
            plan.proposals.append(Proposal.new(
                run_id=revert_run_id, item=key, op="set_parent" if op == "clear_parent" else op, field=f,
                before=last, after=first, cluster=None,
                reason=f"revert of run {run_id}", evidence=(f"source: {plan.sources[key]}",)))
        undone = (_plan_label_removals(run_id, key, item, records, revert_run_id, plan, state_dir, label_events)
                  if labels_ok else set())
        plan.manual += [{"item": key, "op": r.get("op"), "field": r.get("field"), "proposal": r.get("proposal"),
                         "reason": ("a label is removed only from the local log, in a known scope"
                                    if r.get("op") == "add_label" else "no inverse op")}
                        for r in records if r.get("op") not in INVERTIBLE and r.get("proposal") not in undone]
    if refused:
        raise RevertError(f"revert of run {run_id} refused, nothing changed: no change record matches the "
                          f"current state of " + " | ".join(refused))
    if log is None and not plan.sources:
        raise RevertError(f"revert of run {run_id} refused, nothing changed: the local log is missing and no item "
                          "carries a change block of the run")
    return plan
