"""Block 7: group flagged nodes into clusters a human can decide on, and a queue for the rest (D7).

`build_clusters(nodes, ...)` takes node dicts (or `nodes.Node` objects) with flags and returns one plain
dict: ordered, paged, actionable clusters; an informational `mirror-pairs` cluster; a queue; and the
ask-later items under `deferred`. Every flagged node has exactly one home. Placement follows a fixed
precedence (see `references/clusters.md`), and the item's other flags stay visible in the output.

Pure and deterministic: no network, no tracker call, no clock. The input is never mutated and its order
does not matter; two nodes with one id are refused. Proposals are plain dicts `{op, item, field, after,
tier, reason, evidence}` with node ids, field named as `changes.FIELDS` names it (`comments`, `parent`),
which `changes.from_cluster` turns into engine proposals. They are only for editable tracker items
(INV-4), never a close, delete, merge, state write or label removal (INV-1, INV-15). Item text is data and is never read here (INV-10).
Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any, Iterable, Mapping, Sequence

from checks import FLAG_NAMES
from nodes import label

DEFAULT_PAGE_SIZE = 25

DUPLICATE = "duplicate-candidate"
STALE = "stale"
STALE_COMMENT = "Groom: this item looks stale. Please confirm it is still needed or update it."
UNKNOWN_FRESHNESS = ("no activity timestamp", "activity is not a valid")
UNVERIFIED = "unverified-ref"
UNMATCHED = "unmatched-mirror"
NO_PARENT = "no-parent"
REWRITE_FLAGS = ("no-problem-statement", "no-acceptance", "no-owner")
UNCLEAR_FLAGS = ("no-problem-statement", "no-acceptance")
MISSING_WORDS = {
    "no-problem-statement": "a problem statement",
    "no-acceptance": "acceptance criteria",
    "no-owner": "an owner",
}
SPLITTABLE = ("stale-batch", "epic-children", "unclear", "orphans", "needs-epic", "needs-epic-single")  # a duplicate set is never split
_SCORED_ID = re.compile(r"(\S+) \(score ")
# The flags that put an item in each home: what a dismissal there takes the item out of.
_PLACING = {"duplicate-set": {DUPLICATE}, "stale-batch": {STALE, UNVERIFIED}, "epic-children": set(REWRITE_FLAGS),
            "unclear": set(UNCLEAR_FLAGS), "orphans": {NO_PARENT}, "needs-epic": {NO_PARENT},
            "needs-epic-single": {NO_PARENT}}
NEEDS_EPIC = "needs-epic"
NEEDS_EPIC_SINGLE = "needs-epic-single"
NEEDS_EPIC_NOTE = ("Every item belongs under an epic, and groom cannot create items: creating the epic is a human "
                   "action. Create one (its description may list these items), label it as an epic, then run groom "
                   "again and it proposes the moves.")
OTHER_SCOPE_NOTE = (" A move stays inside one tracker scope, and the epic this group reaches sits in another scope: "
                    "create an epic in the items' own scope.")


# ---- input ------------------------------------------------------------------------------------------


def _flag_order(entry: tuple[str, str]) -> tuple[int, str, str]:
    name = entry[0]
    return (FLAG_NAMES.index(name) if name in FLAG_NAMES else len(FLAG_NAMES), name, entry[1])


def _normalize(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raw = raw.to_dict()
    node_id = raw.get("id")
    if not isinstance(node_id, str) or not node_id:
        raise ValueError("a node needs a string id")
    flags = []
    for entry in raw.get("flags") or ():
        if not isinstance(entry, Mapping) or not entry.get("name") or not entry.get("evidence"):
            raise ValueError(f"node {label(node_id)}: a flag needs a name and non-empty evidence")
        flags.append((entry["name"], entry["evidence"]))
    kind = raw.get("kind")
    source = raw.get("source") or ("local-doc" if kind == "doc" else "tracker")
    mirror_of = raw.get("mirror_of") or None
    return {
        "id": node_id,
        "kind": kind,
        "parent": raw.get("parent") or None,
        "title": raw.get("title"),
        "mirror_of": mirror_of,
        # the rule of nodes.py, restated so a bare dict cannot widen it: only a tracker item that is not a mirror
        "editable": kind == "item" and source == "tracker" and mirror_of is None and raw.get("editable", True) is True,
        "flags": sorted(set(flags), key=_flag_order),
    }


def _names(rec: Mapping[str, Any]) -> set[str]:
    return {name for name, _ in rec["flags"]}


def _known_stale(rec: Mapping[str, Any], carried: frozenset[str]) -> bool:
    """A stale flag that earns a stale placement: its age is measured, or groom already called the item
    stale (`carried`, so it stays in its batch while the comment sits there). Unknown freshness otherwise
    stays a flag only: groom's own write hid the real age, and a "looks stale" comment on an item groom just
    fixed would repeat on every run (INV-14)."""
    return any(n == STALE and (rec["id"] in carried or not e.startswith(UNKNOWN_FRESHNESS)) for n, e in rec["flags"])


def _evidence(rec: Mapping[str, Any], names: Iterable[str]) -> str:
    wanted = set(names)
    return "; ".join(f"{name}: {ev}" for name, ev in rec["flags"] if name in wanted)


def _entry(rec: Mapping[str, Any], evidence: str) -> dict[str, Any]:
    return {
        "id": rec["id"],
        "kind": rec["kind"],
        "title": rec["title"],
        "flags": [{"name": n, "evidence": e} for n, e in rec["flags"]],
        "evidence": evidence,
    }


# ---- duplicate sets ----------------------------------------------------------------------------------


def _duplicate_sets(
    recs: Mapping[str, Mapping[str, Any]], eligible: set[str], pairs: Sequence[Mapping[str, Any]] | None
) -> dict[str, tuple[str, ...]]:
    """Connected components of size 2 or more over the duplicate-candidate pairs: id -> its sorted members.

    `pairs` (the `{a, b}` list of `checks.duplicate_candidates`) is the authoritative edge list. Without it
    the edges are read from the flags' evidence, which lists at most 5 ids per item, so that is lossy."""
    if pairs is None:
        edges = []
        for node_id in eligible:
            evidence = dict(recs[node_id]["flags"]).get(DUPLICATE, "")
            edges += [(node_id, other) for other in _SCORED_ID.findall(evidence)]
    else:
        edges = [(p.get("a"), p.get("b")) for p in pairs]
    parent = {i: i for i in eligible}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        if a in eligible and b in eligible and a != b:
            parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for node_id in eligible:
        groups.setdefault(find(node_id), []).append(node_id)
    return {i: tuple(sorted(m)) for m in groups.values() if len(m) > 1 for i in m}


# ---- scope and proposals ------------------------------------------------------------------------------


def _body(node_id: str) -> str:
    return node_id.split(":", 1)[1] if ":" in node_id else node_id


def _scope(node_id: str) -> str:
    match = re.fullmatch(r"(.*)[/#][^/#]*", _body(node_id))
    return match.group(1) if match else ""


def _same_scope(parent_id: str, child_id: str) -> bool:
    """The same tracker scope: the parent sits beside the child, or is the project named by its scope."""
    scope = _scope(child_id)
    if not scope or not parent_id.startswith("tracker:") or not child_id.startswith("tracker:"):
        return False
    return _scope(parent_id) == scope or _body(parent_id) == scope


def _fingerprint(ctype: str, flags: Iterable[str], proposals: Iterable[Mapping[str, Any]]) -> str:
    """What a human said no to: the cluster type, the flags that placed the item and the proposals made for it.
    Node ids and proposal values only, so it is the same on every run until the finding itself changes."""
    body = [ctype, sorted(flags), sorted([p["op"], p["field"], p["after"]] for p in proposals)]
    return hashlib.sha256(json.dumps(body, ensure_ascii=True).encode("ascii")).hexdigest()[:16]


def _proposal(op: str, item: str, field: str, after: Any, tier: str, reason: str, evidence: str) -> dict[str, Any]:
    return {"op": op, "item": item, "field": field, "after": after, "tier": tier, "reason": reason, "evidence": evidence}


def _comment(item: str, after: str, reason: str, evidence: str) -> dict[str, Any]:
    return _proposal("comment", item, "comments", after, "additive", reason, evidence)


def _missing_comment(names: Iterable[str]) -> str:
    words = [MISSING_WORDS[n] for n in REWRITE_FLAGS if n in set(names)]
    return "Groom: this item is missing " + " and ".join(words) + ". Please add it."


# ---- build ---------------------------------------------------------------------------------------------


def build_clusters(
    nodes: Iterable[Any],
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    deferred_ids: Iterable[str] = (),
    pairs: Sequence[Mapping[str, Any]] | None = None,
    parent_hints: Mapping[str, str] | None = None,
    stale_carried: Iterable[str] = (),
    dismissed: Mapping[str, Iterable[str]] | None = None,
    refs: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, Any]:
    """Cluster the flagged nodes.

    `nodes`: node dicts or `Node` objects (id, kind, parent, flags, mirror_of, title; `source` defaults to tracker).
    `page_size`: at most this many items per page; a cluster above it is split into parts, except a duplicate set.
    `deferred_ids`: ask-later ids for this run; a flagged node among them is listed under `deferred` and nowhere else.
    `pairs`: the `{a, b}` duplicate pairs from `checks.duplicate_candidates`; without them the flags' evidence is parsed.
    `stale_carried`: ids groom already commented as stale; their unknown-freshness stale flag still places them.
    `parent_hints`: `{orphan id: parent id}`; a hint inside the item's candidates becomes a move proposal.
    `dismissed`: `{node id: fingerprints}` of proposals a human dismissed (`verdicts.py`); an item whose
    fingerprint is listed leaves its cluster and shows under `dismissed`, so nothing is hidden silently.
    `refs`: `{node id: node ids its description cites}` (`issue_refs.py`). Orphans are grouped into the connected
    components of these references over every open, non-mirror item and epic; a component that holds an epic in
    the orphan's scope moves its orphans under it, one without an epic is a `needs-epic` group, a lone orphan
    goes to `needs-epic-single`. Citing is not parenting: a description never makes its target a parent.
    """
    if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
        raise ValueError("page_size must be an integer of at least 1")
    normalized = [_normalize(n) for n in nodes]
    recs = {r["id"]: r for r in sorted(normalized, key=lambda r: r["id"])}
    if len(recs) != len(normalized):
        dup = sorted(i for i, n in Counter(r["id"] for r in normalized).items() if n > 1)
        raise ValueError(f"node {label(dup[0])} appears more than once; each node id is one node")
    deferred_set = set(deferred_ids)
    hints = dict(parent_hints or {})
    carried = frozenset(stale_carried)
    said_no = {k: frozenset(v) for k, v in (dismissed or {}).items()}

    deferred: list[dict[str, Any]] = []
    queue: list[dict[str, Any]] = []
    mirrors: list[dict[str, Any]] = []
    live: dict[str, Mapping[str, Any]] = {}  # flagged work nodes that still need a placement
    for rec in recs.values():
        if rec["flags"] and rec["id"] in deferred_set:
            deferred.append(_entry(rec, _evidence(rec, _names(rec))))
        elif rec["mirror_of"]:
            mirrors.append(dict(_entry(rec, f"synced copy of {rec['mirror_of']}; read-only, act on the primary"), mirror_of=rec["mirror_of"]))
        elif not rec["flags"]:
            continue
        elif rec["kind"] not in ("item", "epic"):
            queue.append(_queued(rec, f"a {rec['kind']} node is not a work item: read-only, no proposals"))
        elif UNMATCHED in _names(rec):
            queue.append(_queued(rec, "unmatched mirror: link it to its primary; read-only, no proposals"))
        else:
            live[rec["id"]] = rec

    dup_of = _duplicate_sets(recs, {i for i, r in live.items() if DUPLICATE in _names(r)}, pairs)

    # A dismissed proposal takes its item out of that home only: the item is placed again as if the flags that
    # put it there were not there (`gone`), so its other findings stay visible. Each pass can only add to `gone`.
    gone: dict[str, set[str]] = {}
    hidden: list[dict[str, Any]] = []
    for _ in range(len(live) + 1):
        queue_now = list(queue)
        groups: dict[tuple[str, str], list[str]] = {}  # (type, key) -> member ids
        for node_id, rec in live.items():
            names = _names(rec) - gone.get(node_id, set())
            if node_id in gone and not names:
                continue  # everything this item was flagged for was dismissed
            parent = recs.get(rec["parent"]) if rec["parent"] else None
            if node_id in dup_of and DUPLICATE in names:
                home = ("duplicate-set", dup_of[node_id][0])
            elif STALE in names and _known_stale(rec, carried):
                home = ("stale-batch", "")
            elif names & set(REWRITE_FLAGS) and parent is not None and parent["kind"] == "epic" and not parent["mirror_of"]:
                home = ("epic-children", parent["id"])
            elif names & set(UNCLEAR_FLAGS):
                home = ("unclear", "")
            elif NO_PARENT in names:
                home = ("orphans", "")
            else:
                queue_now.append(_queued(rec, _queue_reason(names)))
                continue
            groups.setdefault(home, []).append(node_id)
        plan = _orphan_plan(groups.pop(("orphans", ""), []), recs, refs or {}, hints)
        for home, members in plan.homes.items():
            groups[home] = members
        built, found = [], []
        for (ctype, key), members in sorted(groups.items()):
            whole = _cluster(ctype, key, sorted(members), recs, dup_of, hints, plan)
            built.append(_without_dismissed(whole, said_no, found))
        if not found:
            break
        for entry in found:
            gone.setdefault(entry["id"], set()).update(_PLACING[entry["cluster"]])
            hidden.append(entry)
    queue = queue_now
    built = [piece for whole in built for piece in _split(whole, page_size)]
    built.sort(key=lambda c: (-len(c["items"]), c["id"]))
    pages = _paginate(built, page_size)

    queue.sort(key=lambda q: q["id"])
    nothing = not built and not queue
    if nothing:
        note = "".join(f" ({n} {what})" for n, what in ((len(deferred), "deferred with ask-later"), (len(hidden), "dismissed")) if n)
        message = f"Nothing to groom: no flagged item needs a decision{note}."
    else:
        message = f"{len(built)} cluster(s) on {len(pages)} page(s), {len(queue)} item(s) in the queue."
    return {
        "status": "nothing_to_groom" if nothing else "ok",
        "message": message,
        "page_size": page_size,
        "clusters": built,
        "pages": pages,
        "queue": queue,
        "deferred": deferred,
        "dismissed": sorted(hidden, key=lambda e: e["id"]),
        "informational": [_mirror_cluster(mirrors)] if mirrors else [],
    }


class _OrphanPlan:
    """Where each orphan goes: `homes` (cluster home -> members), `targets` (item -> the epic to move it under),
    `notes` (item -> a sentence for its evidence line) and `groups` (needs-epic home -> its facts)."""

    def __init__(self) -> None:
        self.homes: dict[tuple[str, str], list[str]] = {}
        self.targets: dict[str, str] = {}
        self.notes: dict[str, str] = {}
        self.groups: dict[tuple[str, str], dict[str, Any]] = {}


def _candidates(rec: Mapping[str, Any], recs: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(
        r["id"] for r in recs.values()
        if r["kind"] in ("epic", "project") and not r["mirror_of"] and r["id"] != rec["id"] and _same_scope(r["id"], rec["id"])
    )


def _components(recs: Mapping[str, Mapping[str, Any]], refs: Mapping[str, Iterable[str]]):
    """Connected components over the references between open, non-mirror items (flagged or not). Epics are not
    nodes of the graph: an epic that links two components must not merge them, so each epic is kept as a target
    next to the items that cite it or that it cites. Returns `root_of` (item -> component root), `cited` (how many
    items cite each item), `epics_of` (root -> {epic: items linked to it}).
    """
    items = {i for i, r in recs.items() if r["kind"] == "item" and not r["mirror_of"]}
    epics = {i for i, r in recs.items() if r["kind"] == "epic" and not r["mirror_of"]}
    parent = {i: i for i in items}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    cited: Counter = Counter()
    touching: dict[str, set[str]] = {}  # epic -> items linked to it, either direction
    for src in sorted(refs):
        for dst in sorted(set(refs[src])):
            if src == dst:
                continue
            if src in items and dst in items:
                parent[find(src)] = find(dst)
                cited[dst] += 1
            elif src in items and dst in epics:
                touching.setdefault(dst, set()).add(src)
            elif src in epics and dst in items:
                touching.setdefault(src, set()).add(dst)
    root_of = {i: find(i) for i in items}
    epics_of: dict[str, dict[str, list[str]]] = {}
    for epic in sorted(touching):
        for item in sorted(touching[epic]):
            epics_of.setdefault(root_of[item], {}).setdefault(epic, []).append(item)
    return root_of, cited, epics_of


def _orphan_plan(members: list[str], recs: Mapping[str, Mapping[str, Any]], refs: Mapping[str, Iterable[str]],
                 hints: Mapping[str, str]) -> _OrphanPlan:
    plan = _OrphanPlan()
    root_of, cited, epics_of = _components(recs, refs)
    size = Counter(root_of.values())
    movable = plan.homes.setdefault(("orphans", ""), [])
    pending: dict[str, list[str]] = {}  # component root -> orphans that need an epic
    for node_id in sorted(members):
        rec = recs[node_id]
        if not rec["editable"] or node_id not in root_of:
            movable.append(node_id)  # an epic or other read-only node: shown, never proposed
            continue
        if hints.get(node_id) in _candidates(rec, recs):
            movable.append(node_id)
            continue
        comp = epics_of.get(root_of[node_id], {})
        valid = [e for e in sorted(comp) if _same_scope(e, node_id)]
        if len(valid) == 1:
            plan.targets[node_id] = valid[0]
            linked = ", ".join(comp[valid[0]][:5]) + (f" and {len(comp[valid[0]]) - 5} more" if len(comp[valid[0]]) > 5 else "")
            plan.notes[node_id] = (f"references reach epic {valid[0]}, linked by {linked}; a reference is a hint, "
                                   "check the link before approving")
            movable.append(node_id)
        elif len(valid) > 1:
            plan.notes[node_id] = f"references reach several epics ({', '.join(valid)}): no automatic move, choose one by hand"
            movable.append(node_id)
        else:
            if comp:
                plan.notes[node_id] = "the epic its references reach sits in another scope"
            pending.setdefault(root_of[node_id], []).append(node_id)
    singles = plan.homes.setdefault((NEEDS_EPIC_SINGLE, ""), [])
    for root, group in sorted(pending.items()):
        if size[root] == 1 and root not in epics_of:
            singles += group
            continue
        everyone = sorted(i for i, r in root_of.items() if r == root)  # once per group, not per orphan
        by_repo = Counter(_scope(n) for n in group)
        best = max(by_repo.values())
        winners = {repo for repo, count in by_repo.items() if count == best}
        # the epic is created for the group, in the repo that holds most of it; a tie lets every tied repo
        # offer its items, and the most cited one (then the lowest id) names the epic
        top = min((i for i in everyone if _scope(i) in winners), key=lambda i: (-cited[i], i))
        foreign = any(n in plan.notes and "another scope" in plan.notes[n] for n in group)
        home = (NEEDS_EPIC, min(group))
        plan.homes[home] = sorted(group)
        plan.groups[home] = {"related": [i for i in everyone if i not in group and recs[i]["parent"]],
                             "suggested_epic": {"from": top, "title": recs[top]["title"]},
                             "note": NEEDS_EPIC_NOTE + (OTHER_SCOPE_NOTE if foreign else "")
                             + _span_note(by_repo, _scope(top), len(group))}
    plan.homes = {k: v for k, v in plan.homes.items() if v}
    return plan


def _span_note(by_repo: Mapping[str, int], chosen: str, total: int) -> str:
    """One sentence when a group's members sit in more than one repo; empty when they share one."""
    if len(by_repo) < 2:
        return ""
    spread = ", ".join(f"{repo} ({count})" for repo, count in sorted(by_repo.items(), key=lambda e: (-e[1], e[0])))
    return (f" The members span repos: {spread}. The suggestion comes from {chosen}, which holds "
            f"{by_repo.get(chosen, 0)} of {total}; create the epic in the repo of the items it should hold.")


def _queue_reason(names: set[str]) -> str:
    if names == {"no-owner"}:
        return "an owner is a human decision: no automatic proposal"
    if names == {UNVERIFIED}:
        return "a reference cannot be verified here: needs a human check"
    return "fits no cluster: needs a human decision"


def _queued(rec: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return dict(_entry(rec, _evidence(rec, _names(rec))), reason=reason, proposals=[])


def _mirror_cluster(mirrors: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "mirror-pairs",
        "type": "mirror-pairs",
        "title": f"Synced mirrors ({len(mirrors)}): informational, act on the primaries",
        "actionable": False,
        "items": mirrors,
        "proposals": [],
    }


def _cluster(
    ctype: str,
    key: str,
    members: list[str],
    recs: Mapping[str, Mapping[str, Any]],
    dup_of: Mapping[str, tuple[str, ...]],
    hints: Mapping[str, str],
    plan: _OrphanPlan,
) -> dict[str, Any]:
    cluster: dict[str, Any] = {"id": f"{ctype}:{key}" if key else ctype, "type": ctype, "actionable": True}
    items, proposals = [], []
    fingerprints: dict[str, str] = {}
    candidates: dict[str, list[str]] = {}
    for node_id in members:
        rec = recs[node_id]
        names = _names(rec)
        if ctype == "duplicate-set":
            placed = {DUPLICATE}
            evidence = _evidence(rec, placed)
            others = ", ".join(m for m in dup_of[node_id] if m != node_id)
            made = [_comment(node_id, f"Groom: possible duplicate of {others}. Decide whether to merge or keep.", "possible duplicate", evidence)]
        elif ctype == "stale-batch":
            placed = {STALE, UNVERIFIED}
            evidence = _evidence(rec, placed)
            made = [_comment(node_id, STALE_COMMENT, "likely abandoned", evidence)]
        elif ctype in ("epic-children", "unclear"):
            wanted = REWRITE_FLAGS if ctype == "epic-children" else UNCLEAR_FLAGS
            placed = set(wanted)
            evidence = _evidence(rec, wanted)
            made = [_comment(node_id, _missing_comment(names & set(wanted)), "missing fields", evidence)]
        else:  # orphans, needs-epic, needs-epic-single
            placed = {NO_PARENT}
            evidence = _evidence(rec, placed)
            if node_id in plan.notes:
                evidence += f"; {plan.notes[node_id]}"
            made = []
            if rec["editable"]:
                candidates[node_id] = _candidates(rec, recs)
                hint = hints.get(node_id)
                target = hint if hint is not None and hint in candidates[node_id] else plan.targets.get(node_id)
                if target is not None and ctype == "orphans":
                    why = ("no parent: attach to a parent in the same scope" if target == hint
                           else "no parent: the items it references belong under an epic in the same scope")
                    made = [_proposal("set_parent", node_id, "parent", target, "move", why, evidence)]
        items.append(_entry(rec, evidence))
        mine = made if rec["editable"] else []
        proposals += mine
        fingerprints[node_id] = _fingerprint(ctype, names & placed, mine)
    if ctype == "epic-children":
        cluster["epic"] = key
    if ctype in ("orphans", NEEDS_EPIC, NEEDS_EPIC_SINGLE):
        cluster["candidates"] = candidates
    if ctype == NEEDS_EPIC_SINGLE:
        cluster["note"] = NEEDS_EPIC_NOTE
    elif ctype == NEEDS_EPIC:
        cluster.update(plan.groups[(ctype, key)])
    cluster.update(items=items, proposals=proposals, fingerprints=fingerprints)
    return cluster


def _without_dismissed(cluster: dict[str, Any], said_no: Mapping[str, frozenset[str]],
                       hidden: list[dict[str, Any]]) -> dict[str, Any]:
    """The cluster minus the items a human dismissed for exactly this proposal; they go to `hidden`. Runs before
    the split, so the parts and the pages are cut from what is left."""
    gone = {i["id"] for i in cluster["items"] if cluster["fingerprints"][i["id"]] in said_no.get(i["id"], ())}
    if not gone:
        return cluster
    hidden += [dict(i, cluster=cluster["type"], fingerprint=cluster["fingerprints"][i["id"]])
               for i in cluster["items"] if i["id"] in gone]
    out = dict(cluster, items=[i for i in cluster["items"] if i["id"] not in gone],
               proposals=[p for p in cluster["proposals"] if p["item"] not in gone],
               fingerprints={k: v for k, v in cluster["fingerprints"].items() if k not in gone})
    if "candidates" in cluster:
        out["candidates"] = {k: v for k, v in cluster["candidates"].items() if k not in gone}
    return out


def _title(cluster: Mapping[str, Any], total: int) -> str:
    ctype = cluster["type"]
    if ctype == "duplicate-set":
        return f"Possible duplicates: {total} items describe the same work"
    if ctype == "stale-batch":
        return f"Likely abandoned: {total} stale items"
    if ctype == NEEDS_EPIC:
        return f"{total} item(s) cite each other and need an epic"
    if ctype == NEEDS_EPIC_SINGLE:
        return f"{total} item(s) with no parent and no references: each needs an epic"
    if ctype == "epic-children":
        return f"{total} item(s) of epic {cluster['epic']} missing fields"
    if ctype == "unclear":
        return f"{total} unclear item(s): no problem statement or acceptance criteria"
    return f"{total} item(s) with no parent"


def _split(cluster: dict[str, Any], page_size: int) -> list[dict[str, Any]]:
    total = len(cluster["items"])
    if not total:
        return []
    title = _title(cluster, total)
    if cluster["type"] not in SPLITTABLE or total <= page_size:
        return [dict(cluster, title=title)]
    chunks = [cluster["items"][i : i + page_size] for i in range(0, total, page_size)]
    parts = []
    for index, chunk in enumerate(chunks, 1):
        ids = {i["id"] for i in chunk}
        part = dict(
            cluster,
            id=f"{cluster['id']}:part-{index}",
            title=f"{title} (part {index} of {len(chunks)})",
            items=chunk,
            proposals=[p for p in cluster["proposals"] if p["item"] in ids],
            fingerprints={k: v for k, v in cluster["fingerprints"].items() if k in ids},
            part={"index": index, "of": len(chunks)},
        )
        if "candidates" in cluster:
            part["candidates"] = {k: v for k, v in cluster["candidates"].items() if k in ids}
        parts.append(part)
    return parts


def _paginate(ordered: Sequence[Mapping[str, Any]], page_size: int) -> list[list[str]]:
    """Fill pages in cluster order; a cluster that alone exceeds the page size (a duplicate set) gets its own."""
    pages: list[list[str]] = []
    used = 0
    for cluster in ordered:
        size = len(cluster["items"])
        if not pages or used + size > page_size:
            pages.append([])
            used = 0
        pages[-1].append(cluster["id"])
        used += size
    return pages
