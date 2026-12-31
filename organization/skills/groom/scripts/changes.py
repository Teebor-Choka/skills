"""Block 8: proposals, approval tiers and the guarded apply loop (INV-5, INV-6, INV-8, INV-14).

A proposal is one field change on one item. Its tier follows its op (owner decision D4):
`additive` (comment, label, link) is approved in one batch, `rewrite` (edit_text) per item as a
diff, `move` (set_parent) per cluster with a per-item override. The id is a content hash, so an
approval names exactly what the human saw: editing a proposal after approval voids it.

`apply` never calls a tracker itself. It renders each call with `tracker_profile.render_call`,
passes it through `guard.decide`, and hands it to the injected `execute` (the MCP or `gh` transport).
Reads go through `execute` too; the PostToolUse hook records them into the run state, which is
reloaded before every decision. Each write is preceded by a fresh read (the version check of
INV-8), logged as `pending` before it runs and `applied` after, and the item's applied changes are
then recorded in one change block comment per apply call. A rerun of the same run resumes from the
log and the comment marker; a rerun under a new run drops proposals whose `after` is already in place.
See `references/change-log.md`.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

import changelog
import guard
import secretscan
import tracker_profile

TIERS = ("additive", "rewrite", "move")
OP_TIER = {"comment": "additive", "add_label": "additive", "add_link": "additive", "edit_text": "rewrite",
           "set_parent": "move"}
# Move approval granularity (D4): "cluster" lets one approval cover a cluster's moves, with a per-item
# record overriding it either way; "item" demands a per-item record for every move.
MOVE_APPROVAL = "cluster"
MOVE_GRANULARITIES = ("cluster", "item")
QUEUED = ("stale", "conflict")  # statuses whose proposal returns to the queue


class ProposalError(ValueError):
    """A malformed proposal (unknown op, tier that does not match the op)."""


class BatchError(ValueError):
    """An approval that mixes tiers; the message names the offending proposal ids."""


class StaleWrite(Exception):
    """A transport's version conflict: the item changed since it was read, nothing was written."""


class PartialWrite(Exception):
    """A multi-call op (a Kaneo-style move) stopped after some calls: the item is in between."""


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Proposal:
    id: str
    run_id: str
    item: str
    op: str
    field: str
    before: Any
    after: Any
    tier: str
    reason: str = ""
    evidence: tuple = ()
    cluster: str | None = None

    @staticmethod
    def content_id(run_id: str, item: str, op: str, field: str, before: Any, after: Any, tier: str,
                   cluster: str | None) -> str:
        """The id is a hash of what is approved; reason and evidence are context, not content."""
        return "p-" + _hash([run_id, item, op, field, before, after, tier, cluster])[:16]

    @classmethod
    def new(cls, *, run_id: str, item: str, op: str, field: str, before: Any, after: Any, reason: str = "",
            evidence: Iterable[str] = (), cluster: str | None = None, tier: str | None = None) -> "Proposal":
        if op not in OP_TIER:
            raise ProposalError(f"unknown op {op}")
        if tier is not None and tier != OP_TIER[op]:
            raise ProposalError(f"op {op} is tier {OP_TIER[op]}, not {tier}")
        tier = OP_TIER[op]
        item = str(item)
        pid = cls.content_id(run_id, item, op, field, before, after, tier, cluster)
        return cls(pid, run_id, item, op, field, before, after, tier, reason, tuple(evidence), cluster)

    def intact(self) -> bool:
        return self.tier == OP_TIER.get(self.op) and self.id == self.content_id(
            self.run_id, self.item, self.op, self.field, self.before, self.after, self.tier, self.cluster)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["evidence"] = list(self.evidence)
        return out


@dataclass
class Result:
    """`outcomes`: one `{id, item, op, tier, status, rule, detail}` per proposal, in input order.
    `queue`: proposals to retry after a fresh read. `records`: change records applied this call."""

    outcomes: list[dict[str, Any]] = field(default_factory=list)
    queue: list[Proposal] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)


# ---- approvals ------------------------------------------------------------------------------------


def _approval(decision_id: str, tier: str, granularity: str, cluster: str | None, approved: Iterable[Proposal],
              rejected: Iterable[str] = ()) -> dict[str, Any]:
    if not isinstance(decision_id, str) or not decision_id:
        raise BatchError("an approval needs a decision id")
    return {"decision_id": decision_id, "tier": tier, "granularity": granularity, "cluster": cluster,
            "approved": [p.id for p in approved], "rejected": list(rejected)}


def _only(proposals: Iterable[Proposal], tier: str, what: str) -> list[Proposal]:
    proposals = list(proposals)
    wrong = [p.id for p in proposals if p.tier != tier or not p.intact()]
    if wrong:
        raise BatchError(f"{what} takes {tier} proposals only; rejected: {', '.join(wrong)}")
    return proposals


def approve_batch(proposals: Iterable[Proposal], decision_id: str) -> dict[str, Any]:
    """One approval for a batch of additive proposals. Any other tier rejects the whole batch."""
    return _approval(decision_id, "additive", "batch", None, _only(proposals, "additive", "an additive batch"))


def approve_item(proposal: Proposal, decision_id: str, *, approve: bool = True) -> dict[str, Any]:
    """A per-item record: approves a rewrite or a move, or (approve=False) rejects one inside a cluster."""
    if proposal.tier not in ("rewrite", "move") or not proposal.intact():
        raise BatchError(f"per-item approval is for rewrites and moves; rejected: {proposal.id}")
    if approve:
        return _approval(decision_id, proposal.tier, "item", None, [proposal])
    return _approval(decision_id, proposal.tier, "item", None, [], [proposal.id])


def approve_cluster(cluster: str, proposals: Iterable[Proposal], decision_id: str, *,
                    exclude: Iterable[str] = ()) -> dict[str, Any]:
    """One approval for the moves of a cluster; `exclude` lists proposal ids the human rejected."""
    moves = _only(proposals, "move", "a cluster approval")
    stray = [p.id for p in moves if p.cluster != cluster]
    if stray:
        raise BatchError(f"proposals outside cluster {cluster}: {', '.join(stray)}")
    exclude = set(exclude)
    return _approval(decision_id, "move", "cluster", cluster, [p for p in moves if p.id not in exclude], sorted(exclude))


def approval_for(proposal: Proposal, approvals: Iterable[Mapping[str, Any]], *,
                 move_granularity: str = MOVE_APPROVAL) -> Mapping[str, Any] | None:
    """The approval that lets `proposal` run, or None. Tier, granularity and content must all match."""
    if move_granularity not in MOVE_GRANULARITIES:
        raise ValueError(f"move_granularity is one of {MOVE_GRANULARITIES}")
    if not proposal.intact():
        return None
    mine = [a for a in approvals if isinstance(a, Mapping) and a.get("tier") == proposal.tier]
    if proposal.tier == "additive":
        return next((a for a in mine if a.get("granularity") == "batch" and proposal.id in a.get("approved", ())), None)
    items = [a for a in mine if a.get("granularity") == "item"
             and (proposal.id in a.get("approved", ()) or proposal.id in a.get("rejected", ()))]
    if items:  # a per-item record overrides a cluster approval, both ways; the last one wins
        last = items[-1]
        return last if proposal.id in last.get("approved", ()) else None
    if proposal.tier == "move" and move_granularity == "cluster":
        return next((a for a in mine if a.get("granularity") == "cluster" and a.get("cluster") == proposal.cluster
                     and proposal.id in a.get("approved", ()) and proposal.id not in a.get("rejected", ())), None)
    return None


# ---- state comparison -----------------------------------------------------------------------------


def _link(after: Any) -> dict[str, Any] | None:
    if isinstance(after, Mapping) and isinstance(after.get("target"), str):
        return {"target": after["target"], "kind": after.get("kind", "relates")}
    return None


def satisfied(proposal: Proposal, item: Mapping[str, Any]) -> bool:
    """True when the item already holds the proposal's `after` (nothing to write)."""
    op, after = proposal.op, proposal.after
    if op == "comment":
        return any(isinstance(c, Mapping) and c.get("body") == after for c in item.get("comments") or [])
    if op == "add_label":
        return after in (item.get("labels") or [])
    if op == "add_link":
        return _link(after) in (item.get("links") or [])
    return proposal.field in item and item.get(proposal.field) == after


def _before_holds(proposal: Proposal, item: Mapping[str, Any]) -> bool:
    if proposal.tier == "additive":
        return True  # additive ops add to what is there; `satisfied` already ruled out a repeat
    return item.get(proposal.field) == proposal.before


def drop_satisfied(proposals: Iterable[Proposal], items: Mapping[str, Mapping[str, Any]]) -> list[Proposal]:
    """Proposals still needed against the current items (a rerun on unchanged state yields none)."""
    return [p for p in proposals if p.item not in items or not satisfied(p, items[p.item])]


# ---- apply ----------------------------------------------------------------------------------------


def _outcome(p: Proposal, status: str, rule: str | None = None, detail: str = "") -> dict[str, Any]:
    return {"id": p.id, "item": p.item, "op": p.op, "tier": p.tier, "status": status, "rule": rule, "detail": detail}


def _secret_in(p: Proposal) -> bool:
    return bool(secretscan.scan_text(json.dumps([p.field, p.before, p.after], ensure_ascii=False)))


class _Engine:
    def __init__(self, profile, transport, execute, state_dir, bind, conflict_errors, at):
        self.profile, self.transport, self.execute = profile, transport, execute
        self.state_dir, self.bind, self.at = state_dir, dict(bind or {}), at
        self.conflicts = (StaleWrite, *conflict_errors)

    def run(self) -> dict[str, Any] | None:
        return guard.load_active_run(self.state_dir)

    def render(self, op: str, **values: Any) -> dict[str, Any]:
        return tracker_profile.render_call(self.profile, self.transport, op, **{**self.bind, **values})

    def read(self, key: str) -> dict[str, Any]:
        call = self.render("get_item", item=key)
        verdict = guard.decide(call, self.profile, self.run())
        if verdict["decision"] != "allow":
            raise _Denied(verdict)
        item = self.execute(call)
        if not isinstance(item, Mapping):
            raise _Denied({"rule": "read-failed", "detail": f"get_item on item {key} returned no item"})
        return dict(item)

    def write_call(self, p: Proposal, item: Mapping[str, Any]) -> dict[str, Any] | None:
        """The planned call, or None when the contract cannot express it: no op clears a value (a
        placeholder binds a string or an integer only), and a gh form carries no extra field."""
        if p.after is None:
            return None
        version = item.get("version")
        if p.op == "comment":
            call = self.render("comment", item=p.item, body=p.after, version=version)
        elif p.op == "add_label":
            call = self.render("add_label", item=p.item, label=p.after, version=version)
        elif p.op == "add_link":
            link = _link(p.after)
            if link is None:
                return None
            call = self.render("add_link", item=p.item, version=version, **link)
        elif p.op == "set_parent":
            call = self.render("set_parent", item=p.item, parent=p.after, version=version)
        else:  # edit_text: both text fields go out, the unchanged one as read
            values = {"title": item.get("title"), "description": item.get("description")}
            extra = p.field not in values
            if not extra:
                values[p.field] = p.after
            if None in values.values():
                return None
            call = self.render("edit_text", item=p.item, version=version, **values)
            if extra:  # any other field rides in the arguments so the guard sees and judges it
                if call["transport"] != "mcp":
                    return None
                call["args"][p.field] = p.after
        call["target"] = {"id": p.item, "kind": item.get("kind"), "mirror_of": item.get("mirror_of")}
        return call

    def decide(self, call: Mapping[str, Any]) -> dict[str, Any]:
        return guard.decide(call, self.profile, self.run())

    def log(self, run_id: str, event: str, record: Mapping[str, Any]) -> None:
        changelog.append(run_id, event, record, at=self.at, state_dir=self.state_dir)


class _Denied(Exception):
    def __init__(self, verdict: Mapping[str, Any]):
        super().__init__(verdict.get("detail", ""))
        self.verdict = verdict


def apply(proposals: Iterable[Proposal], approvals: Iterable[Mapping[str, Any]], *, profile: Mapping[str, Any],
          transport: str, execute: Callable[[dict[str, Any]], Any], state_dir: str | os.PathLike[str] | None = None,
          bind: Mapping[str, Any] | None = None, conflict_errors: tuple[type[BaseException], ...] = (),
          move_granularity: str = MOVE_APPROVAL, now: datetime | None = None) -> Result:
    """Apply approved proposals through the guard; see the module docstring and `references/change-log.md`.

    `bind` adds render values the profile needs (`owner`, `repo`, `fields` for `gh`). `conflict_errors`
    are the transport's version-conflict exceptions, besides `StaleWrite`. Exceptions other than those,
    `PartialWrite` and guard denials propagate: the log already holds every completed step.
    """
    proposals, approvals = list(proposals), list(approvals)
    at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    eng = _Engine(profile, transport, execute, state_dir, bind, conflict_errors, at)
    result = Result()
    by_id: dict[str, dict[str, Any]] = {}
    groups: dict[str, list[Proposal]] = {}
    for p in proposals:
        groups.setdefault(p.item, []).append(p)
    for key, props in groups.items():
        to_record: list[tuple[Proposal, dict[str, Any]]] = []
        for p in props:
            by_id[p.id] = _apply_one(p, approvals, move_granularity, eng, to_record)
        if to_record:
            _record(key, to_record, eng, by_id, result)
    result.outcomes = [by_id[p.id] for p in proposals]
    result.queue = [p for p in proposals if by_id[p.id]["status"] in QUEUED]
    return result


def _apply_one(p: Proposal, approvals: list, move_granularity: str, eng: _Engine,
               to_record: list) -> dict[str, Any]:
    approval = approval_for(p, approvals, move_granularity=move_granularity)
    if approval is None:
        return _outcome(p, "unapproved", "no-approval", f"{p.tier} proposal on item {p.item} has no matching approval")
    run = eng.run()
    if run is None:
        return _outcome(p, "denied", "no-guard-marker", "no active groom run")
    if run.get("run_id") != p.run_id:
        return _outcome(p, "denied", "run-mismatch", f"proposal belongs to run {p.run_id}, not the active run")
    record = changelog.make_record(p, approval["decision_id"], at=eng.at)
    if _secret_in(p):
        safe = dict(record, before=None, after=None)
        eng.log(p.run_id, "refused", safe)
        return _outcome(p, "refused", "secret-shaped", f"item {p.item}: the change holds a secret-shaped string")
    try:
        item = eng.read(p.item)
    except _Denied as d:
        return _outcome(p, "denied", d.verdict.get("rule"), d.verdict.get("detail", ""))
    if p.id in changelog.recorded_ids(item, p.run_id):
        return _outcome(p, "already-recorded", None, f"item {p.item} already holds this run's record")
    if satisfied(p, item):
        earlier = [e for e in changelog.read_log(p.run_id, state_dir=eng.state_dir)
                   if e["record"].get("proposal") == p.id and e["event"] in ("pending", "applied")]
        if not earlier:
            return _outcome(p, "noop", None, f"item {p.item} already holds the change")
        if not any(e["event"] == "applied" for e in earlier):  # killed between the write and its log line
            eng.log(p.run_id, "applied", earlier[0]["record"])
        to_record.append((p, earlier[0]["record"]))
        return _outcome(p, "applied", None, f"{p.op} on item {p.item} (resumed: record pending)")
    if not _before_holds(p, item):
        eng.log(p.run_id, "stale", dict(record, before=None, after=None))
        return _outcome(p, "stale", "stale-version", f"item {p.item} no longer holds the before-value; re-read it")
    call = eng.write_call(p, item)
    if call is None:
        return _outcome(p, "denied", "unsupported", f"{p.op} on field {p.field} cannot be expressed by this transport")
    verdict = eng.decide(call)
    if verdict["decision"] != "allow":
        eng.log(p.run_id, "denied", dict(record, before=None, after=None, rule=verdict["rule"]))
        return _outcome(p, "denied", verdict["rule"], verdict["detail"])
    try:  # INV-6: a change whose record cannot be written is never applied
        changelog.render_block(p.run_id, p.item, [record])
    except changelog.ChangeLogError as err:
        eng.log(p.run_id, "refused", dict(record, before=None, after=None))
        return _outcome(p, "refused", "secret-shaped", str(err))
    eng.log(p.run_id, "pending", record)
    try:
        eng.execute(call)
    except eng.conflicts:
        eng.log(p.run_id, "conflict", dict(record, before=None, after=None))
        return _outcome(p, "conflict", "stale-version", f"item {p.item} changed after the read; write aborted")
    except PartialWrite:
        eng.log(p.run_id, "failed-partial", record)
        return _outcome(p, "failed-partial", "failed-partial", f"{p.op} on item {p.item} stopped part way")
    eng.log(p.run_id, "applied", record)
    to_record.append((p, record))
    return _outcome(p, "applied", None, f"{p.op} on item {p.item}")


def _record(key: str, to_record: list[tuple[Proposal, dict[str, Any]]], eng: _Engine,
            by_id: dict[str, dict[str, Any]], result: Result) -> None:
    """Post one change block for the item's applied proposals. A failure leaves them `unrecorded`;
    the log still holds them as applied, so a rerun of the run posts the block."""
    run_id = to_record[0][0].run_id
    records = [r for _, r in to_record]
    problem = None
    try:
        body = changelog.render_block(run_id, key, records)
        item = eng.read(key)
        call = eng.render("comment", item=key, body=body, version=item.get("version"))
        call["target"] = {"id": key, "kind": item.get("kind"), "mirror_of": item.get("mirror_of")}
        verdict = eng.decide(call)
        if verdict["decision"] != "allow":
            problem = (verdict["rule"], verdict["detail"])
        else:
            eng.execute(call)
    except changelog.ChangeLogError as err:
        problem = ("secret-shaped", str(err))
    except _Denied as d:
        problem = (d.verdict.get("rule"), d.verdict.get("detail", ""))
    except eng.conflicts:
        problem = ("stale-version", f"item {key} changed before its change record was posted")
    if problem:
        for p, rec in to_record:
            eng.log(run_id, "unrecorded", dict(rec, before=None, after=None))
            by_id[p.id] = _outcome(p, "unrecorded", problem[0], f"applied, but the change record was not posted: {problem[1]}")
        return
    for _, rec in to_record:
        eng.log(run_id, "recorded", dict(rec, before=None, after=None))
    result.records.extend(records)


# ---- repair ---------------------------------------------------------------------------------------


def repairs(prev_run_id: str, items: Mapping[str, Mapping[str, Any]], *, run_id: str,
            state_dir: str | os.PathLike[str] | None = None) -> list[Proposal]:
    """Repair proposals for writes of `prev_run_id` that ended `failed-partial`.

    Each re-applies the original `after`, with the item's current value as `before`, under `run_id`
    and the original tier, so it needs a fresh approval. An item already holding `after` needs none.
    """
    out, seen = [], set()
    for event in changelog.read_log(prev_run_id, state_dir=state_dir):
        rec = event["record"]
        if event["event"] != "failed-partial" or rec.get("proposal") in seen:
            continue
        seen.add(rec.get("proposal"))
        item = items.get(str(rec.get("item")))
        if item is None or rec.get("op") not in OP_TIER:
            continue
        probe = Proposal.new(run_id=run_id, item=rec["item"], op=rec["op"], field=rec["field"], before=None,
                             after=rec["after"])
        if satisfied(probe, item):
            continue
        before = None if OP_TIER[rec["op"]] == "additive" else item.get(rec["field"])
        out.append(Proposal.new(run_id=run_id, item=rec["item"], op=rec["op"], field=rec["field"], before=before,
                                after=rec["after"], cluster=f"repair:{prev_run_id}",
                                reason=f"repair: run {prev_run_id} left {rec['op']} on item {rec['item']} failed-partial"))
    return out
