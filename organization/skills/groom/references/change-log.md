# Change engine, change log, revert and run lock

Block 8: approved decisions become guarded writes that are recorded and can be reverted (INV-5,
INV-6, INV-7, INV-8, INV-14; decisions D4, D11). Code: `scripts/changes.py`, `scripts/changelog.py`,
`scripts/revert.py`, `scripts/runlock.py`. Tests: `tests/test_changes.py`, `tests/test_revert.py`.

## Proposal and tiers (`changes.py`)

```python
TIERS = ("additive", "rewrite", "move")
OP_TIER = {"comment": "additive", "add_label": "additive", "add_link": "additive",
           "edit_text": "rewrite", "set_parent": "move"}
FIELDS = {"comment": ("comments",), "add_label": ("labels",), "add_link": ("links",),
          "edit_text": ("title", "description"), "set_parent": ("parent",)}
MOVE_APPROVAL = "cluster"                  # or "item"; also the apply() parameter move_granularity
DEFAULT_MAX_COMMENT_CHARS = 60000          # when the profile sets no max_comment_chars (UNVERIFIED)
Proposal(id, run_id, item, op, field, before, after, tier, reason="", evidence=(), cluster=None)
Proposal.new(*, run_id, item, op, field, before, after, reason="", evidence=(), cluster=None, tier=None)
cluster_proposal(p, *, cluster_id, run_id, item_key_of, before_of, decision_id="") -> Proposal
from_cluster(cluster, run_id, item_key_of, before_of) -> list[Proposal]   # block 7 output to proposals
approve_batch(proposals, decision_id) -> approval          # additive only, else BatchError naming ids
approve_item(proposal, decision_id, *, approve=True) -> approval   # rewrite or move, exactly one id
approve_cluster(cluster, proposals, decision_id, *, exclude=()) -> approval   # moves of one named cluster
approval_for(proposal, approvals, *, move_granularity=MOVE_APPROVAL) -> approval | None
satisfied(proposal, item) -> bool
drop_satisfied(proposals, items) -> list[Proposal]
write_values(profile_name, transport, proposal, item) -> dict      # VALUE_BINDING; Unsupported
apply(proposals, approvals, *, profile, transport, execute, state_dir=None, bind=None,
      conflict_errors=(), move_granularity=MOVE_APPROVAL, now=None) -> Result(outcomes, queue, records)
reconcile(prev_run_ids, items, *, run_id, profile, transport, execute, state_dir=None, bind=None,
          conflict_errors=(), now=None) -> Result
repairs(prev_run_id, items, *, run_id, state_dir=None) -> list[Proposal]
class ProposalError, BatchError, StaleWrite, PartialWrite, Unsupported
```

- The op pins the field (`FIELDS`) and the tier; any other field or tier is a `ProposalError`, so a
  rewrite cannot reach labels (`edit_text field=labels after=[]`) or move an item (`field=parent`),
  and a move cannot record a text field as its before-value. A proposal built past `new` with a
  foreign field is not `intact`, so no approval covers it. `cluster` is an addition to the spec's
  field list: the cluster a move is approved with.
- The id is a hash of `run_id, item, op, field, before, after, tier, cluster`. An approval lists ids,
  so a proposal edited after approval is no longer covered. `reason` and `evidence` are context.
- Per op: `field` is `comments`, `labels`, `links` (after `{target, kind}`), `title` or
  `description`, `parent`. Block 7 clusters use the same names, and `from_cluster` converts their
  proposals (node ids to tracker keys, `before` from the read item, the cluster id); the session's
  `decide` uses it. Items are read in the normalized shape: `title`, `description`, `labels`,
  `parent`, `links`, `comments[].body` (and `author`, `at`), `version`, `kind`, `mirror_of`. A key the
  reply did not carry is None, never an empty list.
- Approvals: a per-item record names exactly one proposal id; a record listing several covers none.
  A per-item record (approve or reject) overrides a cluster approval; with
  `move_granularity="item"` cluster approvals do not count. A move with `cluster=None` (every revert
  move) is never covered by a cluster approval, and `approve_cluster` refuses a nameless cluster.
- Value binding: `write_values` maps a proposal to the profile's placeholders, keyed by (profile
  name, transport) in `VALUE_BINDING`, the same keying as the session's response normalization.
  Defaults: `{body}`, `{label}`, `{target}` and `{kind}`, `{parent}`, `{title}` with `{description}`
  (the one not edited as read). GitHub MCP `add_label` sends `{labels}` as every label the read saw
  plus the new one (`issue_write` replaces the set; other automation's lifecycle labels stay, INV-15),
  and refuses when the read has no label list. Linear `add_label` sends the delta `[label]`, and
  `add_link` sends `[{type, issue}]`.

### `apply`

Per item, in input order, per proposal:

1. No matching approval: `unapproved` (`no-approval`), nothing read or written.
2. No active run, or another run's proposal: `denied` (`no-guard-marker`, `run-mismatch`). A run
   that expires or breaks mid-batch is the same `denied` (`no-guard-marker`), never an exception.
3. A secret-shaped raw string anywhere in the proposal (`field`, `before`, `after`, `item`, `reason`,
   `evidence`, `cluster`, the decision id), scanned before any JSON escaping: `refused`
   (`secret-shaped`) before the item is read; the detail names the item id only, the log line drops
   the values and withholds any other secret-shaped one.
4. The op is not available through the transport (missing, `unverified`, tool not allowed):
   `denied` (`unsupported`), a suggestion only, before any read.
5. Read the item through `execute` (the hook records the read and its version); reload the run.
6. The read carries no `comments` key: `refused` (`no-comments`). Without the comments the change
   record marker cannot be checked, so idempotency and revert from the comment would degrade to the
   local log only.
7. The run's change block on the item already lists the proposal: `already-recorded`.
8. The item already holds `after`: `noop` under a new run; under the same run, with a `pending` log
   line, the write happened before a crash, so only the record is posted (`applied`).
9. The field no longer holds `before`: `stale`, back to the queue.
10. Bind the values (`write_values`) and render with `render_call`. `denied` (`unsupported`) when the
    contract cannot express the call (no op clears a value except `clear_parent`, which a revert makes, and `remove_label`, likewise; edit_text needs both text fields from the
    read; a replace-style label write needs the label list) or the render fails. Guard denial:
    `denied` with the guard's rule; the rest of the batch continues.
11. The record must be renderable (raw and serialized secret scan): else `refused`, before any write.
    A record block, or a comment body, over the profile's `max_comment_chars` (default 60000,
    UNVERIFIED for the real trackers): `refused` (`too-large`), before any write; the batch goes on.
12. Log `pending`, execute, log `applied`. A version conflict (`StaleWrite` or `conflict_errors`):
    `conflict`, back to the queue. `PartialWrite`: `failed-partial`, logged with the full record;
    `repairs()` on the next run proposes the original `after` again against the current value.

When the item's proposals are done, its applied records are posted, in a `finally`: a failure on
proposal N (any exception from the transport) never leaves proposals 1..N-1 without their block.
Records the item already shows are only logged `recorded`; the rest go out in as few block comments
as fit under the size limit, each after a fresh read and a guard decision. If a block cannot be
posted its proposals become `unrecorded`; a rerun of the run, or `reconcile` from a later run, posts
it. `execute` is the transport: for `get_item` it returns the normalized item object, never a raw
string. Exceptions it raises other than the above propagate after the item's blocks are posted, and
the log keeps every step done so far. INV-7 preflight (`guard.write_mode_preflight`) is the caller's
job before `apply`.

### `reconcile`

A run can end between a write and its record: killed after the write, or its guard run expired
mid-batch. `reconcile(prev_run_ids, items, run_id=...)` reads the earlier runs' logs for proposals
logged `pending` or `applied` with no `recorded`. One that was applied, or was pending and is now in
place, gets its block posted under its own run id (so a revert of that run finds it) during the
current guard run; `applied` and `recorded` are appended to that run's log and `reconciled` to the
current one. One that was pending but is not in place returns in `queue` as a proposal of the
current run that needs a fresh approval. `session.apply_decisions` calls it first for every scope,
with the earlier runs whose guard run file names that scope (item keys mean nothing in another
scope), and keeps the result in `run.state["reconcile"]`.

## Change record and comment block (`changelog.py`)

Record: `proposal, run_id, item, op, field, before, after, tier, decision_id, at`. Never `reason`
or `evidence`, so no item text beyond the changed field reaches a comment.

````text
groom change record
```groom-change
{"hash":"sha256:...","item":"6","records":[...],"run_id":"...","schema":"groom-change/v1"}
```
````

The JSON is canonical: sorted keys, non-ASCII text kept literal (a CJK description is not inflated
six times by escapes), every backtick and lone surrogate written as its JSON escape, so the text never
closes the fence and always encodes as UTF-8. The hash (over the UTF-8 bytes) covers schema, run id,
item and records. Only a comment whose body starts with the header line is a block.
Comments are immutable in the contract, so a later change appends a new block comment; the
description is only ever set to the latest value.

```python
make_record(proposal, decision_id, *, at) -> dict
render_block(run_id, item, records) -> str        # ChangeLogError on a secret-shaped finding
parse_blocks(comments) -> [{run_id, item, records, hash, valid}]
recorded_ids(item, run_id) -> set[str]            # the per run and item marker
has_secret(*values) -> bool                       # any raw string leaf (key or value) secret-shaped
run_ids(*, state_dir=None) -> list[str]           # runs with a local log
log_path(run_id, *, state_dir=None) -> Path       # <state dir>/logs/<run_id>.jsonl
append(run_id, event, record, *, at=None, state_dir=None)
read_log(run_id, *, state_dir=None) -> list[{event, at, record}]
```

The local log has one JSON line per event (`pending`, `applied`, `recorded`, `denied`, `refused`,
`stale`, `conflict`, `failed-partial`, `unrecorded`, `reconciled`). It is opened append-only and
synced per line; a torn last line is skipped on read. It lives beside the guard's `runs/` in a 0700
directory and survives `finish_run`. Every raw string of a line, and the line itself, is
secret-scanned before it is written (INV-9): JSON escaping hides `api_key="..."` and a credential
word followed by a newline, so a scan of the serialized text alone is not enough.

## Revert (`revert.py`)

```python
plan_revert(run_id, items, *, revert_run_id, state_dir=None, author_ids=None)
    -> RevertPlan(proposals, manual, sources, notes)
changed_items(run_id, *, state_dir=None) -> list[str]
NO_LOG_RECORD = "block without a log record"
class RevertError
```

Trust order: a block's hash shows integrity, not authorship, and anyone who can comment can post a
correctly hashed block. So when the run's local log exists it is authoritative: only items it records
are reverted, from its records. `sources[item]` is `comment` when a valid block agrees with the log,
else `log` (an edited or disagreeing block is ignored, with a note). A valid-looking block on an item
the log does not record goes to `manual` with reason `block without a log record`, never to a
proposal. Only when the log is gone do the comments count, and then only blocks whose comment author
is in `author_ids` (groom's own identity: `Run.groom_author`, which the caller supplies to
`prepare_run`); without `author_ids` a comment-only revert refuses. Items with no record in the
source are skipped silently, so the caller may pass every item. Records must match the current state
(each changed field holds the run's last `after`); an item whose records do not, or whose block is
edited or by another author, refuses the whole plan with `RevertError` naming each item, and nothing
changes. So does a missing log with no block anywhere, and an item with a write the log shows only as
`pending` (the run died mid-write): `reconcile` settles it first. Inverse proposals take the revert run's id and
the original tier; revert moves have `cluster=None`, so each needs its own per-item approval (a
cluster approval never covers one). A move that replaces an existing parent is approved per item too, in a
revert as anywhere: gh replaces a parent without an error, so the summary says `REPLACES parent X`. Links and
comments have no inverse op in the contract; they are listed in `manual` for a human to undo, never reported as
reverted. A label has one when the run's local log exists: for each `add_label` the log shows applied, and only
while the item still carries the label, the plan holds `remove_label` (tier `rewrite`, `before` is
`<run id>:<proposal id>` of the `add_label`, `after` the label), a per-item approval record (the human approves the
one summary hash, as for any revert move), through GitHub `gh issue edit --remove-label`. A label the item no longer
carries is noted as already gone and sent nothing. Before it plans a removal the revert reads the item's event
history (`label_events`, the gh `api` GET of `repos/{owner}/{repo}/issues/{item}/events`, every page) and removes the
label only when the LAST event for it (names matched trimmed and casefolded, as GitHub does) is a `labeled` event
inside the run's apply window for that change: from the record's stamp (the start of its apply batch) to the
change's first `pending` line (when its write started), widened by `revert.LABEL_WINDOW_TOLERANCE` (120 seconds) each
side. No `applied` line bounds it: a resumed apply or a reconcile of a later run stamps one days later. Without a
`pending` line the record stamp stands alone. GitHub's events carry no way to tell groom from a person (both use the
same login), so the test is time, not actor. Nothing is planned, and the label goes to `manual` with a reason that
names what was found, when: a removal since, or a `labeled` at another time in a log that stamps the write (`label was
changed after groom added it; left as is`); no event for the label at all (`no label event found for it; left as
is`); a `labeled` after the window, no removal, in a log stamped at the batch start (`label time cannot be checked
against a log stamped at batch start; left as is`: a log of 8.9.1 or earlier, where a write three minutes into a batch
looks late and nothing says anyone changed it); a history that cannot be read or parsed (a failed read, a reply that is
not JSON arrays, a label event without a name or a readable time, a secret-shaped name, or no `label_events` op on the
run's transport: `label history could not be read; left as is`). An older run's `labeled` event before the window does
not count as this run's. A person who re-labels within the tolerance of groom's write cannot be told apart and is
treated as groom. The log lines are stamped as each write happens, so a long batch keeps its window per change. The
engine's own apply-time checks (below) do not read the history again: a change between the plan and the approval is
not seen.
A label an earlier revert already removed is noted as already
reverted and left alone, so whoever put it back is not undone twice. A label that is not a plain name, every label
when the log is gone (a comment is not proof of what groom added), and every label when the source run's guard
file no longer names its scope, is listed in `manual`. `plan_revert(scope=...)` refuses a source run made in another
scope: item numbers repeat across repos. The engine repeats the checks at apply and refuses `not-added-by-groom`
(the run's log does not show the `add_label` on that item as applied, in a scope the active run holds),
`no-labels` (the read holds no label list) or `already-reverted`; the session denies a `remove_label` that is not in the
revert decision of the run it cites (`wrong-source`). A move whose inverse removes the
parent (an adopted orphan) is planned as `clear_parent` (`before` the parent, `after` None),
per-item approval like any revert move; through GitHub it is `gh issue edit --remove-parent`. A transport with no such
form (the fake profile, MCP) reports it `denied` (`unsupported`): a suggestion. Reverting a `clear_parent` plans a
`set_parent` back to the recorded parent.

"Restores byte for byte" holds for the item content: a write always bumps `version` and
`updated_at`, and the revert records itself in a new block (INV-6). The tests compare
`FakeTracker.dumps()` without those three. The fake's `gh` path does no version check, so the
stale-write tests run on MCP only; for `gh` the engine's before-value check after a fresh read and
the guard's read freshness limit are the INV-8 protection.

## Run lock (`runlock.py`)

```python
DEFAULT_LOCK_TIMEOUT = 1800                       # seconds
MAX_LOCK_TIMEOUT = 86400                          # a longer timeout is refused
acquire(project, run_id, *, timeout=DEFAULT_LOCK_TIMEOUT, state_dir=None, now=None) -> lock
refresh(project, run_id, *, timeout=..., state_dir=None, now=None) -> lock
release(project, run_id, *, state_dir=None)
holder(project, *, state_dir=None, now=None) -> lock | None
is_fresh(project, run_id, *, state_dir=None, now=None) -> bool   # lock_fresh for write_mode_preflight
class RunLockError
```

A lock file `locks/<slug>-<hash>.json` (`project, run_id, acquired_at, expires_at`) beside `runs/`
in a 0700 directory, set under an `flock` on `locks/.mutex`. The project is casefolded before the
slug and the hash, so `Example/Backlog` and `example/backlog` share one lock. It is fresh while unexpired and its run is not finished, so
`guard.finish_run` releases it and a crashed run's lock expires. The run file's reserved `lock`
field is not used: writing it atomically needs the guard's private `_locked`/`_update_run`. The
guard already refuses a second live run per state directory; the lock adds the per-project
timeout that write mode checks, and holds across state directories only if they are shared.
