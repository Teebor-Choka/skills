"""Block 8: proposals, approval tiers and the guarded apply loop (INV-5, INV-6, INV-8, INV-9, INV-14).

A proposal is one field change on one item. Its op pins its field (`FIELDS`) and its tier (owner
decision D4): `additive` (comment, label, link) is approved in one batch, `rewrite` (edit_text) per
item as a diff, `move` (set_parent) per cluster with a per-item override; a move with no cluster (a
revert move) takes a per-item approval only. The id is a content hash, so an approval names exactly
what the human saw: editing a proposal after approval voids it.

`apply` never calls a tracker itself. It renders each call with `tracker_profile.render_call`, binding
the op's values per profile and transport (`write_values`), passes it through `guard.decide`, and
hands it to the injected `execute` (the MCP or `gh` transport). Reads go through `execute` too; the
PostToolUse hook records them into the run state, which is reloaded before every decision. Each write
is preceded by a fresh read (the version check of INV-8), logged as `pending` before it runs and
`applied` after, and the item's applied changes are recorded in change block comments when the item
is done, even when a later proposal on it fails. Nothing a proposal can raise (an op the transport
lacks, a run that expired mid-batch) escapes as an exception: it becomes that proposal's outcome. A
rerun of the same run resumes from the log and the comment marker; a rerun under a new run drops
proposals whose `after` is already in place, and `reconcile` posts the records an earlier run left
unposted. See `references/change-log.md`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

import changelog
import guard
import tracker_profile

TIERS = ("additive", "rewrite", "move")
OP_TIER = {"comment": "additive", "add_label": "additive", "add_link": "additive", "edit_text": "rewrite",
           "set_parent": "move", "clear_parent": "move", "remove_label": "rewrite"}
# `clear_parent` removes a parent (`gh issue edit --remove-parent`). It exists to undo a move that gave an
# orphan its first parent, so only a revert makes it, enforced in four places: a proposal of it takes no cluster
# (`Proposal.new`, so `cluster_proposal` and a cluster approval cannot reach it), an `edit` answer is refused
# (`session._check_edit`), the profile validator accepts it only as the exact gh argv form, and the guard
# denies it on the hook channel, the agent's own call (`guard.REVERT_ONLY_OPS`).
# `remove_label` (`--remove-label`) undoes an `add_label` and is confined the same way, with two more rules. Its
# tier is `rewrite`: a per-item approval, never a batch. Its `after` is the label, a plain name
# (`guard.LABEL_PATTERN`); its `before` names the change it undoes as `<run id>:<proposal id>`, and `apply`
# refuses it unless that run's local log shows groom applied that `add_label` on that item (`_added_by_groom`).
REVERT_ONLY = guard.REVERT_ONLY_OPS
_SOURCE = re.compile(r"([A-Za-z0-9._-]{1,80}):(p-[0-9a-f]{16})")
# The field each op may write (the name the normalized item and the change record use). A rewrite never
# reaches labels or the parent, and a move never records a text field as its before-value.
FIELDS = {"comment": ("comments",), "add_label": ("labels",), "add_link": ("links",),
          "edit_text": ("title", "description"), "set_parent": ("parent",), "clear_parent": ("parent",),
          "remove_label": ("labels",)}
# Move approval granularity (D4): "cluster" lets one approval cover a cluster's moves, with a per-item
# record overriding it either way; "item" demands a per-item record for every move. A move whose
# `cluster` is None (revert moves) is per item whatever this says.
MOVE_APPROVAL = "cluster"
MOVE_GRANULARITIES = ("cluster", "item")
QUEUED = ("stale", "conflict")  # statuses whose proposal returns to the queue
# UNVERIFIED against the real trackers: a conservative cap on one change block comment, used when a
# profile sets no `max_comment_chars`. An oversize record refuses its proposal before the write.
DEFAULT_MAX_COMMENT_CHARS = 60000
WITHHELD = "<withheld: secret-shaped>"


class ProposalError(ValueError):
    """A malformed proposal (unknown op, a field the op does not write, a tier that does not match)."""


class BatchError(ValueError):
    """An approval that mixes tiers; the message names the offending proposal ids."""


class StaleWrite(Exception):
    """A transport's version conflict: the item changed since it was read, nothing was written."""


class PartialWrite(Exception):
    """A multi-call op (a Kaneo-style move) stopped after some calls: the item is in between."""


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def _revert_only_problem(op: str, before: Any, after: Any, cluster: str | None) -> str | None:
    """Why a proposal of a revert-only op is malformed, or None. Held by `Proposal.new` and `Proposal.intact`, so a
    proposal rebuilt from a saved session carries the same rules as one built fresh."""
    if op not in REVERT_ONLY:
        return None
    if cluster is not None:
        return f"{op} is made by a revert: it belongs to no cluster"
    if op == "clear_parent" and after is not None:
        return f"{op} is made by a revert: its after value is None"
    if op == "remove_label":
        if not (isinstance(after, str) and guard.LABEL_PATTERN.fullmatch(after)):
            return ("remove_label names one plain label (letters, digits, space and . : / + @ - _; 50 characters at "
                    "most, not starting with a dash)")
        if not (isinstance(before, str) and _SOURCE.fullmatch(before)):
            return "remove_label names the change it undoes in before, as `<run id>:<proposal id>`"
    return None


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
        if field not in FIELDS[op]:  # the field is never echoed: it may be anything
            raise ProposalError(f"op {op} writes only the field {' or '.join(FIELDS[op])}")
        if tier is not None and tier != OP_TIER[op]:
            raise ProposalError(f"op {op} is tier {OP_TIER[op]}, not {tier}")
        tier = OP_TIER[op]
        problem = _revert_only_problem(op, before, after, cluster)
        if problem:
            raise ProposalError(problem)
        item = str(item)
        pid = cls.content_id(run_id, item, op, field, before, after, tier, cluster)
        return cls(pid, run_id, item, op, field, before, after, tier, reason, tuple(evidence), cluster)

    def intact(self) -> bool:
        return (self.tier == OP_TIER.get(self.op) and self.field in FIELDS.get(self.op, ())
                and _revert_only_problem(self.op, self.before, self.after, self.cluster) is None
                and self.id == self.content_id(self.run_id, self.item, self.op, self.field, self.before,
                                               self.after, self.tier, self.cluster))

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["evidence"] = list(self.evidence)
        return out


@dataclass
class Result:
    """`outcomes`: one `{id, item, op, tier, status, rule, detail}` per proposal, in input order.
    `queue`: proposals to retry after a fresh read (and, from `reconcile`, earlier-run writes to
    re-approve). `records`: change records posted this call."""

    outcomes: list[dict[str, Any]] = field(default_factory=list)
    queue: list[Proposal] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)


# ---- cluster proposals ----------------------------------------------------------------------------


def cluster_proposal(p: Mapping[str, Any], *, cluster_id: str | None, run_id: str,
                     item_key_of: Callable[[str], str], before_of: Callable[[str, str], Any],
                     decision_id: str = "") -> Proposal:
    """One block 7 proposal (`{op, item, field, after, reason, evidence}` with node ids) as an engine
    proposal: item (and a move's `after`) as tracker keys, `before` from the read item, the cluster
    named. Raises ProposalError on an op or field the engine does not take."""
    op = p.get("op")
    if op not in OP_TIER:
        raise ProposalError(f"unknown op {op}")
    if op in REVERT_ONLY:
        raise ProposalError(f"{op} comes from a revert, not from a cluster")
    key = item_key_of(p["item"])
    after = item_key_of(p["after"]) if op == "set_parent" and isinstance(p.get("after"), str) else p.get("after")
    before = None if OP_TIER[op] == "additive" else before_of(key, p.get("field"))
    return Proposal.new(run_id=run_id, item=key, op=op, field=p.get("field"), before=before, after=after,
                        reason=p.get("reason", ""), cluster=cluster_id,
                        evidence=[e for e in [p.get("evidence"), decision_id] if e])


def from_cluster(cluster: Mapping[str, Any], run_id: str, item_key_of: Callable[[str], str],
                 before_of: Callable[[str, str], Any]) -> list[Proposal]:
    """Every proposal of a `clusters.build_clusters` cluster as engine proposals (see `cluster_proposal`)."""
    return [cluster_proposal(p, cluster_id=cluster["id"], run_id=run_id, item_key_of=item_key_of,
                             before_of=before_of) for p in cluster.get("proposals", [])]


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
    if not isinstance(cluster, str) or not cluster:
        raise BatchError("a cluster approval needs a cluster name; a move with no cluster is approved per item")
    moves = _only(proposals, "move", "a cluster approval")
    replacing = [p.id for p in moves if replaces_parent(p)]
    if replacing:
        raise BatchError(f"a move that replaces an existing parent is approved per item, never per cluster; "
                         f"rejected: {', '.join(replacing)}")
    stray = [p.id for p in moves if p.cluster != cluster]
    if stray:
        raise BatchError(f"proposals outside cluster {cluster}: {', '.join(stray)}")
    exclude = set(exclude)
    return _approval(decision_id, "move", "cluster", cluster, [p for p in moves if p.id not in exclude], sorted(exclude))


def replaces_parent(p: Proposal) -> bool:
    """A `set_parent` on an item that already has a parent. gh replaces the parent without an error (confirmed on
    gh 2.106.1), so it is shown as a replacement and approved per item, never by a cluster approval."""
    return p.op == "set_parent" and p.before not in (None, "")


def _ids(a: Mapping[str, Any], key: str) -> list:
    value = a.get(key, ())
    return list(value) if isinstance(value, (list, tuple)) else []


def approval_for(proposal: Proposal, approvals: Iterable[Mapping[str, Any]], *,
                 move_granularity: str = MOVE_APPROVAL) -> Mapping[str, Any] | None:
    """The approval that lets `proposal` run, or None. Tier, granularity and content must all match; a
    per-item record names exactly one proposal."""
    if move_granularity not in MOVE_GRANULARITIES:
        raise ValueError(f"move_granularity is one of {MOVE_GRANULARITIES}")
    if not proposal.intact():
        return None
    mine = [a for a in approvals if isinstance(a, Mapping) and a.get("tier") == proposal.tier]
    if proposal.tier == "additive":
        return next((a for a in mine if a.get("granularity") == "batch" and proposal.id in _ids(a, "approved")), None)
    items = [a for a in mine if a.get("granularity") == "item"
             and len(_ids(a, "approved")) + len(_ids(a, "rejected")) == 1
             and (proposal.id in _ids(a, "approved") or proposal.id in _ids(a, "rejected"))]
    if items:  # a per-item record overrides a cluster approval, both ways; the last one wins
        last = items[-1]
        return last if proposal.id in _ids(last, "approved") else None
    if proposal.tier == "move" and move_granularity == "cluster" and proposal.cluster is not None \
            and proposal.op not in REVERT_ONLY and not replaces_parent(proposal):
        return next((a for a in mine if a.get("granularity") == "cluster" and a.get("cluster") == proposal.cluster
                     and proposal.id in _ids(a, "approved") and proposal.id not in _ids(a, "rejected")), None)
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
    if op == "remove_label":
        labels = item.get("labels")
        return isinstance(labels, list) and after not in labels
    if op == "add_link":
        return _link(after) in (item.get("links") or [])
    return proposal.field in item and item.get(proposal.field) == after


def _before_holds(proposal: Proposal, item: Mapping[str, Any]) -> bool:
    if proposal.tier == "additive" or proposal.op == "remove_label":
        return True  # additive ops add to what is there; `satisfied` already ruled out a repeat
    return item.get(proposal.field) == proposal.before


def drop_satisfied(proposals: Iterable[Proposal], items: Mapping[str, Mapping[str, Any]]) -> list[Proposal]:
    """Proposals still needed against the current items (a rerun on unchanged state yields none)."""
    return [p for p in proposals if p.item not in items or not satisfied(p, items[p.item])]


# ---- value binding --------------------------------------------------------------------------------


class Unsupported(Exception):
    """The op cannot be expressed for this item through this profile and transport (a suggestion only)."""


def _labels_replace(p: Proposal, item: Mapping[str, Any]) -> dict[str, Any]:
    # A replace-style label write sends the whole set: everything the read saw (other automation's
    # lifecycle labels included, INV-15) plus the new one. Without a label list in the read, refuse.
    current = item.get("labels")
    if not isinstance(current, list) or not all(isinstance(x, str) for x in current):
        raise Unsupported("the read holds no label list, and a replace-style label write would drop labels")
    return {"labels": current + ([p.after] if p.after not in current else [])}


def _labels_delta(p: Proposal, item: Mapping[str, Any]) -> dict[str, Any]:
    return {"labels": [p.after]}


def _links_delta(p: Proposal, item: Mapping[str, Any]) -> dict[str, Any]:
    link = _link(p.after)
    return {"links": [{"type": link["kind"], "issue": link["target"]}]}


# How an op's value binds to a profile's template, per (profile name, transport), where it differs from
# the defaults in `write_values` (`{body}`, `{label}`, `{target}` and `{kind}`, `{parent}`, `{title}` and
# `{description}`). Same keying as session.py's NORMALIZATION; see references/adapter-contract.md.
VALUE_BINDING: dict[tuple[str, str], dict[str, Callable[[Proposal, Mapping[str, Any]], dict[str, Any]]]] = {
    ("github", "mcp"): {"add_label": _labels_replace},   # issue_write replaces the label set
    ("linear", "mcp"): {"add_label": _labels_delta,      # UpdateIssue addLabels: a delta
                        "add_link": _links_delta},       # UpdateIssue addLinks: [{type, issue}]
}


def write_values(profile_name: str, transport: str, p: Proposal, item: Mapping[str, Any]) -> dict[str, Any]:
    """The render values of `p` against the read `item`. Raises Unsupported when the contract cannot
    express it: no op clears a value (but `clear_parent`, a revert's), and edit_text needs both text fields."""
    if p.op == "clear_parent":
        return {"item": p.item, "version": item.get("version")}
    if p.after is None:
        raise Unsupported("no op clears a value")
    values: dict[str, Any] = {"item": p.item, "version": item.get("version")}
    if p.op in ("comment", "add_label", "remove_label", "set_parent", "edit_text") and not isinstance(p.after, str):
        raise Unsupported(f"{p.op} takes a text value")
    if p.op == "add_link" and _link(p.after) is None:
        raise Unsupported("add_link takes {target, kind}")
    if p.op == "edit_text":  # both text fields go out, the unchanged one as read
        text = {"title": item.get("title"), "description": item.get("description")}
        text[p.field] = p.after
        if not all(isinstance(v, str) for v in text.values()):
            raise Unsupported("the read holds no title or description to send alongside the rewrite")
        return {**values, **text}
    custom = VALUE_BINDING.get((profile_name, transport), {}).get(p.op)
    if custom is not None:
        return {**values, **custom(p, item)}
    if p.op == "comment":
        return {**values, "body": p.after}
    if p.op in ("add_label", "remove_label"):
        return {**values, "label": p.after}
    if p.op == "add_link":
        return {**values, **_link(p.after)}
    return {**values, "parent": p.after}


# ---- apply ----------------------------------------------------------------------------------------


def _outcome(p: Proposal, status: str, rule: str | None = None, detail: str = "") -> dict[str, Any]:
    return {"id": p.id, "item": p.item, "op": p.op, "tier": p.tier, "status": status, "rule": rule, "detail": detail}


def _secret_in(p: Proposal, decision_id: str = "") -> bool:
    """The INV-9 pre-check on every raw string of the proposal, before anything is read or logged."""
    return changelog.has_secret(p.field, p.before, p.after, p.item, p.run_id, p.reason, list(p.evidence),
                                p.cluster, decision_id)


def _scrub(record: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    """A record for a log line about a change that was not made: values dropped, secret leaves withheld."""
    out = dict(record, before=None, after=None, **extra)
    return {k: (WITHHELD if changelog.has_secret(v) else v) for k, v in out.items()}


class _Engine:
    def __init__(self, profile, transport, execute, state_dir, bind, conflict_errors, at, live=False):
        self.profile, self.transport, self.execute = profile, transport, execute
        self.state_dir, self.bind, self.at, self.live = state_dir, dict(bind or {}), at, live
        self.conflicts = (StaleWrite, *conflict_errors)
        self.max_chars = int(profile.get("max_comment_chars") or DEFAULT_MAX_COMMENT_CHARS)

    def run(self) -> dict[str, Any] | None:
        return guard.load_active_run(self.state_dir)

    def render(self, op: str, **values: Any) -> dict[str, Any]:
        return tracker_profile.render_call(self.profile, self.transport, op, **{**self.bind, **values})

    def available(self, op: str) -> bool:
        return tracker_profile.op_available(self.profile, self.transport, op)

    def read(self, key: str) -> dict[str, Any]:
        call = self.render("get_item", item=key)
        verdict = guard.decide(call, self.profile, self.run())
        if verdict["decision"] != "allow":
            raise _Denied(verdict)
        item = self.execute(call)
        if not isinstance(item, Mapping):
            raise _Denied({"rule": "read-failed", "detail": f"get_item on item {key} returned no item"})
        return dict(item)

    def write_call(self, p: Proposal, item: Mapping[str, Any]) -> dict[str, Any]:
        """The planned call. Raises Unsupported, or ProfileError from the render."""
        call = self.render(p.op, **write_values(self.profile.get("name", ""), self.transport, p, item))
        call["target"] = {"id": p.item, "kind": item.get("kind"), "mirror_of": item.get("mirror_of")}
        return call

    def decide(self, call: Mapping[str, Any]) -> dict[str, Any]:
        return guard.decide(call, self.profile, self.run())

    def log(self, run_id: str, event: str, record: Mapping[str, Any]) -> None:
        # the record keeps the batch's stamp; the log line is stamped as it is written (a fixed `now` stays fixed), so a
        # revert can tell when a long batch wrote each change (`revert._window`)
        at = datetime.now(timezone.utc).isoformat(timespec="seconds") if self.live else self.at
        changelog.append(run_id, event, record, at=at, state_dir=self.state_dir)


class _Denied(Exception):
    def __init__(self, verdict: Mapping[str, Any]):
        super().__init__(verdict.get("detail", ""))
        self.verdict = verdict


def _engine(profile, transport, execute, state_dir, bind, conflict_errors, now) -> _Engine:
    at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return _Engine(profile, transport, execute, state_dir, bind, conflict_errors, at, live=now is None)


def apply(proposals: Iterable[Proposal], approvals: Iterable[Mapping[str, Any]], *, profile: Mapping[str, Any],
          transport: str, execute: Callable[[dict[str, Any]], Any], state_dir: str | os.PathLike[str] | None = None,
          bind: Mapping[str, Any] | None = None, conflict_errors: tuple[type[BaseException], ...] = (),
          move_granularity: str = MOVE_APPROVAL, now: datetime | None = None) -> Result:
    """Apply approved proposals through the guard; see the module docstring and `references/change-log.md`.

    `bind` adds render values the profile needs (`owner`, `repo`, `fields` for `gh`). `conflict_errors`
    are the transport's version-conflict exceptions, besides `StaleWrite`. An op the transport lacks, a
    profile render failure and a guard run that ends mid-batch become outcomes. Other exceptions from
    `execute` propagate after the item's change block is posted for what was already applied.
    """
    proposals, approvals = list(proposals), list(approvals)
    eng = _engine(profile, transport, execute, state_dir, bind, conflict_errors, now)
    result = Result()
    by_id: dict[str, dict[str, Any]] = {}
    groups: dict[str, list[Proposal]] = {}
    for p in proposals:
        groups.setdefault(p.item, []).append(p)
    for key, props in groups.items():
        to_record: list[tuple[Proposal, dict[str, Any]]] = []
        try:
            for p in props:
                by_id[p.id] = _apply_one(p, approvals, move_granularity, eng, to_record)
        finally:  # a failure on proposal N never leaves proposals 1..N-1 of this item without a record
            if to_record:
                _finish_item(key, to_record, eng, by_id, result)
    result.outcomes = [by_id[p.id] for p in proposals]
    result.queue = [p for p in proposals if by_id[p.id]["status"] in QUEUED]
    return result


def _apply_one(p: Proposal, approvals: list, move_granularity: str, eng: _Engine,
               to_record: list) -> dict[str, Any]:
    approval = approval_for(p, approvals, move_granularity=move_granularity)
    if approval is None:
        return _outcome(p, "unapproved", "no-approval", f"{p.tier} proposal on item {p.item} has no matching approval")
    record = changelog.make_record(p, approval["decision_id"], at=eng.at)
    try:
        return _guarded(p, approval, record, eng, to_record)
    except guard.GuardError as err:  # the run expired or its state broke mid-batch: nothing more is written
        return _outcome(p, "denied", "no-guard-marker", f"item {p.item}: the groom run is not usable: {err}")
    except tracker_profile.ProfileError as err:
        _log_quietly(eng, p.run_id, "denied", _scrub(record, rule="unsupported"))
        return _outcome(p, "denied", "unsupported", f"{p.op} on item {p.item}: {err}")


def _log_quietly(eng: _Engine, run_id: str, event: str, record: Mapping[str, Any]) -> None:
    try:
        eng.log(run_id, event, record)
    except changelog.ChangeLogError:
        pass  # a line that cannot be written safely is dropped; the outcome still reports the refusal


def _log_events(run_id: str, state_dir: Any) -> list[dict[str, Any]] | None:
    """The run's log events, or None when the log cannot be read (a damaged file proves nothing, and must not crash
    an apply)."""
    try:
        return changelog.read_log(run_id, state_dir=state_dir)
    except (changelog.ChangeLogError, OSError, ValueError):
        return None


def _scopes_meet(source_run: str, eng: _Engine) -> bool:
    """The run that added the label was made in a scope the active run also holds. Item numbers repeat across
    repos, so a log of one repo says nothing of another's item with the same number."""
    live = eng.run()
    theirs = guard.run_scope(source_run, state_dir=eng.state_dir)
    mine = [s for s in (live or {}).get("scope") or [] if isinstance(s, str)]
    return bool(theirs) and bool({s.casefold() for s in theirs} & {s.casefold() for s in mine})


def _added_by_groom(p: Proposal, eng: _Engine) -> bool:
    """True when the local log of the run named in `p.before` shows its `add_label` of exactly this label on
    this item as applied, in a scope the active run holds. A log that is gone or unreadable proves nothing."""
    source = _SOURCE.fullmatch(p.before) if isinstance(p.before, str) else None
    if source is None or not _scopes_meet(source.group(1), eng):
        return False
    events = _log_events(source.group(1), eng.state_dir)
    return any(e.get("event") == "applied" and e["record"].get("proposal") == source.group(2)
               and e["record"].get("op") == "add_label" and str(e["record"].get("item")) == p.item
               and e["record"].get("after") == p.after for e in events or [])


def reverted_already(before: Any, item: Any, state_dir: Any) -> bool:
    """An earlier revert already applied the removal of this exact `add_label` (`before` names it) on this item:
    whoever put the label back since is not groom, so it is not undone a second time."""
    for run_id in changelog.run_ids(state_dir=state_dir):
        for e in _log_events(run_id, state_dir) or []:
            rec = e.get("record") or {}
            if e.get("event") == "applied" and rec.get("op") == "remove_label" and rec.get("before") == before \
                    and str(rec.get("item")) == str(item):
                return True
    return False


def _removal_refusal(p: Proposal, item: Mapping[str, Any], eng: _Engine) -> tuple[str, str] | None:
    """(rule, detail) when a `remove_label` must not run now, else None."""
    if not isinstance(item.get("labels"), list):
        return "no-labels", "the read holds no label list, so the label cannot be seen to be there"
    if not _added_by_groom(p, eng):
        return ("not-added-by-groom", "the local log of the run does not show that groom added this label in this "
                "scope; a revert removes only a label groom added (INV-15)")
    if reverted_already(p.before, p.item, eng.state_dir):
        return "already-reverted", "an earlier revert already removed the label groom added; it is not removed twice"
    return None


def _guarded(p: Proposal, approval: Mapping[str, Any], record: dict[str, Any], eng: _Engine,
             to_record: list) -> dict[str, Any]:
    run = eng.run()
    if run is None:
        return _outcome(p, "denied", "no-guard-marker", "no active groom run")
    if run.get("run_id") != p.run_id:
        return _outcome(p, "denied", "run-mismatch", f"proposal belongs to run {p.run_id}, not the active run")
    if _secret_in(p, approval["decision_id"]):
        _log_quietly(eng, p.run_id, "refused", _scrub(record))
        return _outcome(p, "refused", "secret-shaped", f"item {p.item}: the change holds a secret-shaped string")
    if not eng.available(p.op):  # degrade to a suggestion before any read (proposal section 4, step 2)
        _log_quietly(eng, p.run_id, "denied", _scrub(record, rule="unsupported"))
        return _outcome(p, "denied", "unsupported", f"{p.op} is not available through {eng.transport}; suggest it instead")
    try:
        item = eng.read(p.item)
    except _Denied as d:
        return _outcome(p, "denied", d.verdict.get("rule"), d.verdict.get("detail", ""))
    if not isinstance(item.get("comments"), list):
        _log_quietly(eng, p.run_id, "refused", _scrub(record, rule="no-comments"))
        return _outcome(p, "refused", "no-comments", f"item {p.item}: the read has no `comments` key, so the change "
                        "record marker cannot be checked; idempotency and revert from the comment would degrade "
                        "to the local log only")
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
    if p.op == "remove_label":
        refusal = _removal_refusal(p, item, eng)
        if refusal:
            rule, detail = refusal
            _log_quietly(eng, p.run_id, "refused", _scrub(record, rule=rule))
            return _outcome(p, "refused", rule, f"item {p.item}: {detail}")
    if not _before_holds(p, item):
        eng.log(p.run_id, "stale", _scrub(record))
        return _outcome(p, "stale", "stale-version", f"item {p.item} no longer holds the before-value; re-read it")
    try:
        call = eng.write_call(p, item)
    except Unsupported as why:
        eng.log(p.run_id, "denied", _scrub(record, rule="unsupported"))
        return _outcome(p, "denied", "unsupported", f"{p.op} on item {p.item} cannot be expressed: {why}")
    verdict = eng.decide(call)
    if verdict["decision"] != "allow":
        eng.log(p.run_id, "denied", _scrub(record, rule=verdict["rule"]))
        return _outcome(p, "denied", verdict["rule"], verdict["detail"])
    try:  # INV-6: a change whose record cannot be written is never applied
        body = changelog.render_block(p.run_id, p.item, [record])
    except changelog.ChangeLogError as err:
        _log_quietly(eng, p.run_id, "refused", _scrub(record))
        return _outcome(p, "refused", "secret-shaped", str(err))
    if len(body) > eng.max_chars or (p.op == "comment" and len(p.after) > eng.max_chars):
        eng.log(p.run_id, "refused", _scrub(record, rule="too-large"))
        return _outcome(p, "refused", "too-large", f"item {p.item}: the change or its record exceeds the profile's "
                        f"{eng.max_chars}-character comment limit")
    eng.log(p.run_id, "pending", record)
    try:
        eng.execute(call)
    except eng.conflicts:
        eng.log(p.run_id, "conflict", _scrub(record))
        return _outcome(p, "conflict", "stale-version", f"item {p.item} changed after the read; write aborted")
    except PartialWrite:
        eng.log(p.run_id, "failed-partial", record)
        return _outcome(p, "failed-partial", "failed-partial", f"{p.op} on item {p.item} stopped part way")
    eng.log(p.run_id, "applied", record)
    to_record.append((p, record))
    return _outcome(p, "applied", None, f"{p.op} on item {p.item}")


def _finish_item(key: str, to_record: list[tuple[Proposal, dict[str, Any]]], eng: _Engine,
                 by_id: dict[str, dict[str, Any]], result: Result) -> None:
    """Post the change blocks of one item. A failure leaves its proposals `unrecorded`; the log still
    holds them as applied, so a rerun of the run, or `reconcile` from a later run, posts the block."""
    records = [r for _, r in to_record]
    problem = _record(eng, to_record[0][0].run_id, key, records)
    if problem:
        for p, _ in to_record:
            by_id[p.id] = _outcome(p, "unrecorded", problem[0], f"applied, but the change record was not posted: {problem[1]}")
        return
    result.records.extend(records)


def _chunks(run_id: str, key: str, records: list[dict[str, Any]], limit: int) -> list[str]:
    """Block bodies for `records`, as few as fit under `limit` characters each (one record always fits:
    the apply loop refused any that does not)."""
    bodies, current = [], []
    for rec in records:
        if current and len(changelog.render_block(run_id, key, current + [rec])) > limit:
            bodies.append(changelog.render_block(run_id, key, current))
            current = []
        current.append(rec)
    if current:
        bodies.append(changelog.render_block(run_id, key, current))
    return bodies


def _record(eng: _Engine, run_id: str, key: str, records: list[dict[str, Any]]) -> tuple[str, str] | None:
    """Post `records` of `run_id` on item `key` (records the item already shows are only logged). Logs
    `recorded` or `unrecorded` to the run's log. Returns (rule, detail) on failure, else None."""
    problem = None
    try:
        item = eng.read(key)
        shown = changelog.recorded_ids(item, run_id) if isinstance(item.get("comments"), list) else set()
        for n, body in enumerate(_chunks(run_id, key, [r for r in records if r.get("proposal") not in shown],
                                         eng.max_chars)):
            if n:
                item = eng.read(key)  # the next block needs the fresh version
            call = eng.render("comment", item=key, body=body, version=item.get("version"))
            call["target"] = {"id": key, "kind": item.get("kind"), "mirror_of": item.get("mirror_of")}
            verdict = eng.decide(call)
            if verdict["decision"] != "allow":
                problem = (verdict["rule"], verdict["detail"])
                break
            eng.execute(call)
    except changelog.ChangeLogError as err:
        problem = ("secret-shaped", str(err))
    except _Denied as d:
        problem = (d.verdict.get("rule"), d.verdict.get("detail", ""))
    except eng.conflicts:
        problem = ("stale-version", f"item {key} changed before its change record was posted")
    except guard.GuardError as err:
        problem = ("no-guard-marker", f"the groom run is not usable: {err}")
    except tracker_profile.ProfileError as err:
        problem = ("unsupported", str(err))
    event = "unrecorded" if problem else "recorded"
    for rec in records:
        _log_quietly(eng, run_id, event, _scrub(rec))
    return problem


# ---- reconcile and repair -------------------------------------------------------------------------


def _probe(rec: Mapping[str, Any], run_id: str, **kw: Any) -> Proposal | None:
    try:
        return Proposal.new(run_id=run_id, item=str(rec.get("item")), op=rec.get("op"), field=rec.get("field"),
                            before=kw.pop("before", rec.get("before")), after=rec.get("after"), **kw)
    except ProposalError:
        return None


def _rec_outcome(rec: Mapping[str, Any], status: str, rule: str | None, detail: str) -> dict[str, Any]:
    return {"id": rec.get("proposal"), "item": str(rec.get("item")), "op": rec.get("op"), "tier": rec.get("tier"),
            "status": status, "rule": rule, "detail": detail}


def reconcile(prev_run_ids: Iterable[str], items: Mapping[str, Mapping[str, Any]], *, run_id: str,
              profile: Mapping[str, Any], transport: str, execute: Callable[[dict[str, Any]], Any],
              state_dir: str | os.PathLike[str] | None = None, bind: Mapping[str, Any] | None = None,
              conflict_errors: tuple[type[BaseException], ...] = (), now: datetime | None = None) -> Result:
    """Heal writes of earlier runs whose change record never reached the item (INV-6).

    For each run in `prev_run_ids` (not `run_id`), the log entries `pending` or `applied` with no later
    `recorded` are looked at against `items` (key to item as read now; other keys are skipped). One
    that was applied, or was pending and is now in place, gets its block posted under its own run id
    (so a revert of that run finds it) during the current guard run, and `applied` and `recorded` are
    appended to that run's log. One that was pending but is not in place comes back in `queue` as a
    proposal under `run_id` that needs a fresh approval. A `conflict` or `failed-partial` entry is left
    to the queue and to `repairs`. Outcomes: `recorded`, `unrecorded` or `proposed`, keyed by the
    original proposal id.
    """
    eng = _engine(profile, transport, execute, state_dir, bind, conflict_errors, now)
    result = Result()
    for prev in prev_run_ids:
        if prev == run_id:
            continue
        found: dict[str, dict[str, Any]] = {}
        for event in changelog.read_log(prev, state_dir=state_dir):
            rec, pid = event["record"], event["record"].get("proposal")
            if not isinstance(pid, str):
                continue
            entry = found.setdefault(pid, {"record": None, "events": set()})
            entry["events"].add(event["event"])
            if event["event"] in ("pending", "applied") and entry["record"] is None:
                entry["record"] = rec
        due: dict[str, list[dict[str, Any]]] = {}
        for pid, entry in found.items():
            rec, events = entry["record"], entry["events"]
            if rec is None or events & {"recorded", "conflict", "failed-partial"}:
                continue
            item = items.get(str(rec.get("item")))
            probe = _probe(rec, prev)
            if item is None or probe is None:
                continue
            if "applied" in events or satisfied(probe, item):
                if "applied" not in events:
                    eng.log(prev, "applied", rec)
                due.setdefault(str(rec["item"]), []).append(rec)
                continue
            kept = rec.get("op") in REVERT_ONLY  # a revert's op keeps its before and takes no cluster
            before = rec.get("before") if kept else None if probe.tier == "additive" else item.get(probe.field)
            cluster = None if kept else f"reconcile:{prev}" if probe.tier == "move" else None
            again = _probe(rec, run_id, before=before, cluster=cluster,
                           reason=f"reconcile: run {prev} logged {rec.get('op')} on item {rec.get('item')} as "
                                  "pending, and it is not in place")
            if again is not None:
                result.queue.append(again)
                result.outcomes.append(_rec_outcome(rec, "proposed", None, "not in place: re-proposed for approval"))
        for key, recs in due.items():
            problem = _record(eng, prev, key, recs)
            for rec in recs:
                _log_quietly(eng, run_id, "reconciled", _scrub(rec, rule=problem[0] if problem else None))
                if problem:
                    result.outcomes.append(_rec_outcome(rec, "unrecorded", problem[0], problem[1]))
                else:
                    result.outcomes.append(_rec_outcome(rec, "recorded", None, f"record of run {prev} posted"))
            if not problem:
                result.records.extend(recs)
    return result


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
        kept = rec.get("op") in REVERT_ONLY  # a revert's op keeps its before and takes no cluster
        probe = _probe(rec, run_id, **({} if kept else {"before": None}))
        if item is None or probe is None or satisfied(probe, item):
            continue
        before = rec.get("before") if kept else None if probe.tier == "additive" else item.get(rec["field"])
        out.append(Proposal.new(run_id=run_id, item=rec["item"], op=rec["op"], field=rec["field"], before=before,
                                after=rec["after"], cluster=None if kept else f"repair:{prev_run_id}",
                                reason=f"repair: run {prev_run_id} left {rec['op']} on item {rec['item']} failed-partial"))
    return out
