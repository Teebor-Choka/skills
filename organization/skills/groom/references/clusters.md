# Clusters and queue

How flagged nodes become units a human can decide on (D7). Code: `scripts/clusters.py`. Pure: no network,
no tracker call, no clock; the input is never mutated and its order never matters, so the same nodes give
byte-identical output. Flag names and evidence come from `references/clean-criteria.md`.

## API

`build_clusters(nodes, *, page_size=25, deferred_ids=(), pairs=None, parent_hints=None, stale_carried=(), dismissed=None, refs=None) -> dict`

| Argument       | Meaning                                                                                                                                                          |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `nodes`        | node dicts or `Node` objects: `id`, `kind`, `parent`, `flags [{name, evidence}]`, `mirror_of`, optional `title`, `source`; an id given twice raises `ValueError` |
| `page_size`    | integer of 1 or more: the most items on a page; anything else raises `ValueError`                                                                                |
| `deferred_ids` | ask-later ids for this run (below)                                                                                                                               |
| `pairs`        | the `{a, b, score}` list from `checks.duplicate_candidates`: the authoritative duplicate edges. Without it the edges are read from flag evidence                 |
| `parent_hints` | `{orphan id: parent id}`; turns a valid hint into a move proposal                                                                                                |
| `dismissed`    | `{node id: fingerprints}` of proposals a human dismissed (`verdicts.py`): such an item leaves its cluster and is listed under `dismissed`                        |
| `refs`         | `{node id: node ids its description cites}` from `issue_refs.py`: the edges orphans are grouped by (see Orphans and epics). Citing is never parenting            |

Result keys, always all present:

| Key             | Content                                                                                                                                          |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `status`        | `ok` or `nothing_to_groom` (no cluster and no queue entry: not an error)                                                                         |
| `message`       | one plain sentence for the conversation                                                                                                          |
| `page_size`     | as given                                                                                                                                         |
| `clusters`      | actionable clusters, ordered by item count descending, ties by id                                                                                |
| `pages`         | list of pages, each a list of cluster ids, filled in cluster order up to `page_size` items                                                       |
| `queue`         | flagged nodes that fit no cluster, sorted by id, each with `reason` and `proposals: []`                                                          |
| `deferred`      | flagged nodes named in `deferred_ids`, sorted by id                                                                                              |
| `dismissed`     | items a human dismissed for exactly the proposal they would get, sorted by id, each with `cluster` and `fingerprint`; nothing is hidden silently |
| `informational` | `[]` or one `mirror-pairs` cluster (`actionable: false`, no proposals), outside paging and outside `nothing_to_groom`                            |

Cluster: `id`, `type`, `title`, `actionable`, `items`, `proposals`, plus `epic` (epic-children),
`candidates` (the three orphan types), `fingerprints` (`{item id: 16-hex}`, what a dismissal is matched on), `part: {index, of}` (a split cluster), and for `needs-epic` groups `suggested_epic`, `related` and `note`. Item entry: `id`, `kind`, `title`, `flags`
(all of the node's flags, in the order `checks.FLAG_NAMES` gives, so a flag that did not place the item stays
visible), and `evidence`, the evidence line of the flags that placed it. Ids are stable: the type, plus the
epic id (epic-children) or the smallest member id (duplicate-set), plus `:part-N` when split.

## Placement precedence

The first matching row decides. Every flagged node has exactly one home.

| #   | Condition                                                                                                           | Home                                                   |
| --- | ------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| 1   | flagged and in `deferred_ids`                                                                                       | `deferred`                                             |
| 2   | `mirror_of` set (a paired mirror, flags or not)                                                                     | `mirror-pairs` (informational)                         |
| 3   | kind is not `item` or `epic` (doc, org, segment, project)                                                           | queue                                                  |
| 4   | `unmatched-mirror`                                                                                                  | queue ("link the mirror")                              |
| 5   | `duplicate-candidate` and in a component of 2 or more                                                               | `duplicate-set`                                        |
| 6   | `stale` (with or without `unverified-ref`)                                                                          | `stale-batch`                                          |
| 7   | `no-problem-statement`, `no-acceptance` or `no-owner`, and the parent is an epic in the input                       | `epic-children`, one per epic                          |
| 8   | `no-problem-statement` or `no-acceptance`                                                                           | `unclear`                                              |
| 9   | `no-parent`                                                                                                         | `orphans`, `needs-epic` or `needs-epic-single` (below) |
| 10  | anything else (`no-owner` alone, `unverified-ref` alone, a duplicate flag with no partner left, unknown flag names) | queue                                                  |

Review of the rules written in `clean-criteria.md`:

- Rule 3 (duplicate outranks the rewrite flags) is confirmed, and extended: a duplicate also outranks
  `stale` and `no-parent`, because a merge-or-keep decision settles those first.
- Rule 4 (stale and `unverified-ref` are one "likely abandoned" cluster) is confirmed, and made explicit
  where it was silent: `stale` also outranks the rewrite flags and `no-parent`, since rewriting or moving an
  item that may be abandoned is wasted work. A duplicate flag whose partners are all deferred or absent
  forms no set, and the item falls through to the next row. `unverified-ref` alone goes to the queue.
- Rules 1, 2, 5 and 6 are implemented as written. Rule 5 (a `no-parent` item is a move) holds for the
  orphans cluster, which is the only home that proposes a move.
- Added by this block: `unclear` ranks above `orphans`, because what an item is has to be clear before its
  parent can be chosen. `no-owner` joins `epic-children` only; elsewhere an owner is a human decision and
  the item is queued.

Duplicate sets are the connected components of the candidate pairs, so a ring A-B, B-C, C-A is one set of
three. Only non-mirror, non-deferred nodes that carry the flag can be members. Evidence parsing lists at
most five ids per item, so it can miss edges: pass `pairs` whenever they are at hand.

## Proposals

Plain dicts with node ids. `changes.from_cluster(cluster, run_id, item_key_of, before_of)` (block 8) turns
them into engine proposals: item and a move's target as tracker keys, `before` from the read item, the
cluster id, then `id` and `run_id`. `field` is the name `changes.FIELDS` pins for the op:

```
{op, item, field, after, tier, reason, evidence}
```

| Cluster                                        | Proposal                                        | `op`         | `field`    | `tier`     |
| ---------------------------------------------- | ----------------------------------------------- | ------------ | ---------- | ---------- |
| duplicate-set                                  | comment on each member naming the other members | `comment`    | `comments` | `additive` |
| stale-batch                                    | comment asking whether the item is still needed | `comment`    | `comments` | `additive` |
| epic-children, unclear                         | comment naming the missing fields               | `comment`    | `comments` | `additive` |
| orphans, with a valid hint or one epic reached | set the parent to that candidate or epic        | `set_parent` | `parent`   | `move`     |

`op` uses the profile contract's op names. This block emits no `rewrite` proposal: the text of a rewrite
is drafted in the dialog (block 9), and a proposal without its `after` value would not be complete. It
never proposes a close, delete, merge, state or status write, or a label removal, and never touches a
lifecycle label (INV-1, INV-15). Item text is never copied into a comment body.

Proposals target editable nodes only: a tracker `item` with no `mirror_of` (INV-4). Epics are placed and
shown but get no proposal, and mirrors and docs get none and never join an actionable cluster.

Moves stay inside one tracker scope. The scope of `tracker:<scope>/<key>` is its id without the last
segment. The orphans cluster lists, per editable orphan, `candidates`: the epics and projects in the input
that sit in the same scope (or are the project named by that scope), never itself, never a mirror or a doc.
A hint outside that list produces no proposal.

## Paging

Pages fill in cluster order up to `page_size` items. A cluster larger than `page_size` is split into parts
of at most that many items (`stale-batch:part-1`, `:part-2`, ...; items sorted by id; the parts are then
ordered like any cluster), so 40 stale items at page size 10 give four pages and no item twice. A
duplicate set and a `needs-epic` group are never split, because splitting one would hide a member of the decision; it takes a page of
its own when it exceeds the page size. The queue is not paged.

## Ask-later (`deferred_ids`)

D7's ask-later writes a marker comment on the item (block 9); no flag or node field carries it. Until
block 9 reads those markers, the caller passes the marked ids as `deferred_ids`. A flagged node in the set
is listed under `deferred` and kept out of every cluster, the queue and every duplicate set. An id that is
unknown or not flagged is ignored. Deferral is for this call only; the item reappears when the id is no
longer passed.

## Mirrors

Paired mirrors (`mirror_of` set) have no flags in practice and appear once, in the informational
`mirror-pairs` cluster, so the human sees the pairing and acts on the primary. An unpaired mirror
(`unmatched-mirror`) is queued with no proposal.

## Orphans and epics

Every item belongs under an epic, even a lone issue, and an epic aggregates items that solve the same feature.
Groom cannot create items, so it can move an orphan under an epic that exists and cannot make one.

Orphans (row 9) are grouped by the issue references their descriptions cite: `#N` (same repo),
`owner/repo#N` and, where the tracker has ticket keys (Kaneo), `SLUG-N` of the same project, read by `issue_refs.py` and passed in as `refs`. A description that cites an issue is not a
parent link: "Deferred #361" and "Found in #896 review" only connect the two items. The graph holds every open,
non-mirror item of the run, flagged or not, so a parented item can bridge two orphans (shown under
`related`); closed items and numbers nothing in the run has connect nothing. Epics are the nodes of kind `epic`
(the manifest's `vocabulary.epic` labels); an epic is a target, never a node of the graph, so an epic that cites another epic joins nothing. The move's evidence
names the items that link the orphan to the epic (`linked by ...`), since any item may cite any other: a reference is
a hint for the human to check, not a fact. A reference inside a code span or fence, a number of more than 10 digits
and a non-ASCII digit cite nothing.

| Component of an orphan                          | Home and proposal                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ----------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| holds one epic in the orphan's scope            | `orphans`: `set_parent` under that epic, tier `move` (per cluster, per-item override as before)                                                                                                                                                                                                                                                                                                                                                                                                                      |
| holds several epics in the orphan's scope       | `orphans`, no proposal; the evidence names the epics: choose one with `edit`                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| holds no epic, or only an epic of another scope | `needs-epic:<smallest member id>`: no proposal; `suggested_epic` is the title of the most cited item of the repo that holds most of the group's members (a tie between repos offers every tied repo's items; ties: smallest id; an epic is never the pick), `related` lists the connected items that already have a parent, `note` says creating the epic is a human action; another scope is said in the note, and so is a group whose members span repos (the counts per repo and where the suggestion comes from) |
| is the orphan alone                             | `needs-epic-single`, one cluster for all of them, each item its own group of one, no proposal                                                                                                                                                                                                                                                                                                                                                                                                                        |

A `parent_hints` entry inside the item's candidates still wins and stays in `orphans`. After the human
creates the epic and labels it, and the epic's description cites the items (or they cite it), the next run
proposes the moves. `orphans`, `needs-epic` and `needs-epic-single` are split by page size; every part of a `needs-epic` group repeats
the note and the suggestion.
After the moves are applied the items have a parent, so a rerun proposes nothing (INV-14).

## Dismissed

`dismissed` (argument) comes from `verdicts.effects`: the human's `decide N dismiss` verdicts that still hold. The
fingerprint of an item is a hash of its cluster type, the flags that placed it and the proposals made for it (op,
field, after), so it is the same on every run until the finding itself changes, and a new duplicate partner or a
new epic is a new finding. The item is removed from that cluster only, before it is split and paged, and is placed again as if the flags that put it there
were absent, so a dismissed `unclear` comment leaves an item's move under an epic in place; an item whose every flag was
dismissed is listed under `dismissed` and nowhere else. A duplicate set is still computed whole: dismissing one member does not break up the set. Stale
dismissals work upstream (the activity clock, `dialog.md`), not here.
