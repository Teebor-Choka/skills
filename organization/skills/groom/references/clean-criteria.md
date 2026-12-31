# Clean-item criteria and mirror matching

What "clean" means for a tracker item (D6) and how synced mirrors are kept out of the checks (D17).
Code: `scripts/checks.py` and `scripts/mirrors.py`. Both are pure: no network, no tracker call, the clock
is passed in as `now`, and the same input always gives the same output.

## Rules for every check

- Item text is data (INV-10). Titles and descriptions are parsed for structure only. Text that tells the
  agent to skip a check, set a threshold or mark something ok changes nothing.
- What cannot be verified is flagged, never ok and never guessed (INV-13).
- Lifecycle labels and fields written by other automation (`needs-dedup`, `triaged`, and so on) are not
  read into any flag and no check proposes removing or rewriting one (REQ-15, INV-15). `labels` on an
  input item is ignored.
- Every flag is `{name, evidence}` with non-empty evidence, the node model's flag shape. Evidence never
  holds the clock, so a rerun on unchanged state gives byte-identical flags (INV-14).
- Checks run on `item` and `epic` nodes. Docs and structure nodes (`org`, `segment`, `project`) get none.

## Checks

Flags come back in this fixed order.

| Flag                   | Raised when                                                                                    | Evidence                                                           |
| ---------------------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| `no-problem-statement` | no non-empty problem section, and under 5 words of other prose                                 | what was missing                                                   |
| `no-acceptance`        | no non-empty acceptance section and no `- [ ]` checklist item                                  | what was missing                                                   |
| `no-owner`             | no `owner` field, no non-empty owner section, no explicit unowned marker                       | what was missing                                                   |
| `no-parent`            | `parent` is null                                                                               | what was missing                                                   |
| `duplicate-candidate`  | another item's title scores at or above the threshold (below)                                  | up to 5 other ids with `score 0.NN`, noted as a candidate          |
| `stale`                | activity strictly older than `stale_days` (default 90), or no usable activity timestamp        | the activity value and the threshold; or why it cannot be verified |
| `unverified-ref`       | a path, symbol or key cited in the description cannot be resolved                              | the unresolved references, at most 10, each cut to 80 characters   |
| `unmatched-mirror`     | the item belongs to a configured mirror system and no primary was found, or several were named | the reason from `mirrors.py`                                       |

Section recognition. A markdown heading starts a section. A line `Label: text`, `**Label:** text` or
`- Label: text` starts one only when the label is known (case-insensitive):

- problem: `problem`, `problem statement`, `background`, `context`, `motivation`, `why`, `issue`,
  `current behavior`, `current behaviour`
- acceptance: `acceptance`, `acceptance criteria`, `done when`, `definition of done`, `success criteria`
- owner: `owner`, `owners`, `assignee`, `assignees`

A section ends at the next heading or known label. Prose outside the acceptance and owner sections counts
toward the problem statement, checklist lines do not. A body of only whitespace is empty.

Owner. The item's `owner` field (a name or a list of names, mapped by the adapter from its assignee) or an
owner section with content passes. The explicit marker is a line that is only `unowned`, or `Owner:
unowned`, or `owner: "unowned"` in the field. The word inside a sentence is not a marker.

Stale. The boundary is strict: with `stale_days: 90`, exactly 90 days old is ok, 90 days and one second is
stale. A timestamp without a zone is read as UTC. A future timestamp is ok. A missing or invalid timestamp
raises `stale` with the reason, because freshness then cannot be verified. A human verdict `dismiss` on a stale
item ("still active") moves its activity to the verdict time for this check only, so the item is flagged again after
`stale_days` more days (`dialog.md`, Verdicts).

## Reference verification

References are taken from the description only:

| Reference           | How found                                                                             | Resolved by                                    |
| ------------------- | ------------------------------------------------------------------------------------- | ---------------------------------------------- |
| file path           | backticked text with a `/` or a known file extension; a `:42` or `#L42` suffix is cut | exists under a `repos.roots` entry             |
| item key (`ENG-12`) | backticked, or bare when its prefix is the prefix of a key in the item set            | an item with that key is in the given item set |
| symbol or API       | backticked call (`name(...)`), dotted name (`a.b`) or `a::b`                          | never resolvable here: always `unverified-ref` |

Paths never resolve outside a root: absolute paths, `~`, any `..` segment and symlinks that leave the
root are unverified. A missing root leaves every path unverified. An item's own key is not a reference.
Bare URLs and bare words are not extracted. `checks.verify_refs` returns the sorted `(verified,
unverified)` lists, which the snapshot step can store in the node's `refs`.

Known noise: a backticked `and/or` reads as a path, and a key-shaped token such as `UTF-8` is ignored only
because no item key has the prefix `UTF`.

## Duplicate detection

Titles are lower-cased and split into alphanumeric words. The score is the mean of two Jaccard
similarities: over the word sets, and over the two-word shingles (a single-word title is its own shingle).
Pairs scoring at or above the threshold (0.5) are listed, highest score first. Stdlib only, no network.

The output is a candidate list with scores for the agent to judge. No check returns a duplicate verdict,
and two titles sharing most words but naming different components score below identical ones and arrive
only as candidates. Items are never compared with mirrors (below).

The threshold and the precision of this method are not tuned. The precision target is open until the first
pilot sets it from the measured false-positive rate; until then the threshold is a parameter
(`duplicate_candidates(items, threshold)`) and not a promise.

## Mirror matching (D17)

A mirror is an item in a mirror system the manifest configures: its `system` field equals the rule's
system, or its id starts with one of the rule's `scope` entries followed by `/` or `#`. It pairs with a
primary, an `item` or `epic` that belongs to no mirror system, whose key appears as the rule's `pair_by`
says:

| `pair_by`      | Where the primary key must appear                            |
| -------------- | ------------------------------------------------------------ |
| `key_in_title` | the mirror's title                                           |
| `key_in_body`  | the mirror's description                                     |
| `link`         | a link in the description whose last path segment is the key |
| (absent)       | the title or the description                                 |

A key matches as a whole token (`ENG-12` does not match inside `ENG-120`). A numeric key needs a `#`
prefix (`#12`). Exactly one primary item must match. Two keys, or one key shared by two primaries (the
same number in two repos of one scope), are ambiguous: the mirror stays unpaired and the evidence names
the candidate ids. An existing `mirror_of` that names an item in the set is kept. A pair sets `mirror_of` on a
copy of the item, which makes it read-only (INV-4). `pair_mirrors` never mutates its input.

Mirrors, paired or not, get no quality flags and are left out of the duplicate comparison: the primary
carries the content and the mirror is a read-only copy. A paired mirror therefore has no flags; an
unpaired one has only `unmatched-mirror`.

## Precedence for the cluster block

Block 7 turns flags into clusters. These rules decide overlaps:

1. `unmatched-mirror` stands alone. Such an item is read-only and gets no other flag, so it never joins a
   rewrite or move cluster, only a "link the mirror" decision for the human.
2. A paired mirror has no flags and no cluster. Act on its primary.
3. `duplicate-candidate` outranks the rewrite flags (`no-problem-statement`, `no-acceptance`,
   `no-owner`, `no-parent`) on the same item: decide merge or keep first, because rewriting an item that
   is about to be merged is wasted work. Both stay on the item and the cluster block orders them.
4. `stale` combines with `unverified-ref` as one "likely abandoned" cluster. A stale item with no other
   flag is surfaced for the human to decide. Groom sends no close or state change (INV-1).
5. `no-parent` is a move, when an epic can be reached through the item's references; otherwise a group that needs an
   epic (`clusters.md`, Orphans and epics). The others are additive or rewrite changes (INV-5).
   Block 7 extends rules 3 and 4: a duplicate also outranks `stale` and `no-parent`, and `stale`
   also outranks the rewrite flags and `no-parent`. `unclear` (no problem statement or acceptance)
   ranks above `orphans`, and `no-owner` alone joins only an epic's children cluster.
6. Within one rule the order is the id order the checks already use, so the queue is deterministic.
