# Change engine, change log, revert and run lock

Block 8: approved decisions become guarded writes that are recorded and can be reverted (INV-5,
INV-6, INV-7, INV-8, INV-14; decisions D4, D11). Code: `scripts/changes.py`, `scripts/changelog.py`,
`scripts/revert.py`, `scripts/runlock.py`. Tests: `tests/test_changes.py`, `tests/test_revert.py`.

## Proposal and tiers (`changes.py`)

```python
TIERS = ("additive", "rewrite", "move")
OP_TIER = {"comment": "additive", "add_label": "additive", "add_link": "additive",
           "edit_text": "rewrite", "set_parent": "move"}
MOVE_APPROVAL = "cluster"                  # or "item"; also the apply() parameter move_granularity
Proposal(id, run_id, item, op, field, before, after, tier, reason="", evidence=(), cluster=None)
Proposal.new(*, run_id, item, op, field, before, after, reason="", evidence=(), cluster=None, tier=None)
approve_batch(proposals, decision_id) -> approval          # additive only, else BatchError naming ids
approve_item(proposal, decision_id, *, approve=True) -> approval   # rewrite or move
approve_cluster(cluster, proposals, decision_id, *, exclude=()) -> approval   # moves of one cluster
approval_for(proposal, approvals, *, move_granularity=MOVE_APPROVAL) -> approval | None
satisfied(proposal, item) -> bool
drop_satisfied(proposals, items) -> list[Proposal]
apply(proposals, approvals, *, profile, transport, execute, state_dir=None, bind=None,
      conflict_errors=(), move_granularity=MOVE_APPROVAL, now=None) -> Result(outcomes, queue, records)
repairs(prev_run_id, items, *, run_id, state_dir=None) -> list[Proposal]
class ProposalError, BatchError, StaleWrite, PartialWrite
```

- The tier follows the op; a proposal claiming another tier is a `ProposalError`. `cluster` is an
  addition to the spec's field list: the cluster a move is approved with.
- The id is a hash of `run_id, item, op, field, before, after, tier, cluster`. An approval lists ids,
  so a proposal edited after approval is no longer covered. `reason` and `evidence` are context.
- Per op: `field` is `comments`, `labels`, `links` (after `{target, kind}`), `title` or
  `description` (or any other field name, which the guard then judges), `parent`. Items are read in
  the normalized shape: `title`, `description`, `labels`, `parent`, `links`, `comments[].body`,
  `version`, `kind`, `mirror_of`.
- Move approval: a per-item record (`approve_item`, approve or reject) overrides a cluster approval;
  with `move_granularity="item"` cluster approvals do not count.

### `apply`

Per item, in input order, per proposal:

1. No matching approval: `unapproved` (`no-approval`), nothing read or written.
2. No active run, or another run's proposal: `denied` (`no-guard-marker`, `run-mismatch`).
3. Secret-shaped `field`, `before` or `after`: `refused` (`secret-shaped`), the detail names the item
   id only; the log line drops both values.
4. Read the item through `execute` (the hook records the read and its version); reload the run.
5. The run's change block on the item already lists the proposal: `already-recorded`.
6. The item already holds `after`: `noop` under a new run; under the same run, with a `pending` log
   line, the write happened before a crash, so only the record is posted (`applied`).
7. The field no longer holds `before`: `stale`, back to the queue.
8. Render with `render_call`; a field outside the template is added to the MCP arguments so
   `guard.decide` sees it. `denied` with rule `unsupported` when the contract cannot express the
   call: a `gh` form cannot carry an extra field, and no op clears a value (`after` is None, such as
   a parent; a placeholder binds a string or an integer only). Guard denial: `denied` with the
   guard's rule; the rest of the batch continues.
9. The record must be renderable (secret scan of the block): else `refused`, before any write.
10. Log `pending`, execute, log `applied`. A version conflict (`StaleWrite` or `conflict_errors`):
    `conflict`, back to the queue. `PartialWrite`: `failed-partial`, logged with the full record;
    `repairs()` on the next run proposes the original `after` again against the current value.

Then one change block comment per item and apply call, after a fresh read and a guard decision. If
it cannot be posted the proposals become `unrecorded` and a rerun of the run posts it. `execute` is
the transport: for `get_item` it returns the parsed item object (MCP JSON or `gh` stdout parsed),
never a raw string. An exception it raises other than the above propagates, and the log keeps every
step done so far. INV-7 preflight (`guard.write_mode_preflight`) is the caller's job before `apply`.

## Change record and comment block (`changelog.py`)

Record: `proposal, run_id, item, op, field, before, after, tier, decision_id, at`. Never `reason`
or `evidence`, so no item text beyond the changed field reaches a comment.

````text
groom change record
```groom-change
{"hash":"sha256:...","item":"6","records":[...],"run_id":"...","schema":"groom-change/v1"}
```
````

The JSON is canonical (sorted keys, ASCII, every backtick written as the JSON escape for U+0060). The hash covers
schema, run id, item and records. Only a comment whose body starts with the header line is a block.
Comments are immutable in the contract, so a later change appends a new block comment; the
description is only ever set to the latest value.

```python
make_record(proposal, decision_id, *, at) -> dict
render_block(run_id, item, records) -> str        # ChangeLogError on a secret-shaped finding
parse_blocks(comments) -> [{run_id, item, records, hash, valid}]
recorded_ids(item, run_id) -> set[str]            # the per run and item marker
log_path(run_id, *, state_dir=None) -> Path       # <state dir>/logs/<run_id>.jsonl
append(run_id, event, record, *, at=None, state_dir=None)
read_log(run_id, *, state_dir=None) -> list[{event, at, record}]
```

The local log has one JSON line per event (`pending`, `applied`, `recorded`, `denied`, `refused`,
`stale`, `conflict`, `failed-partial`, `unrecorded`). It is opened append-only and synced per line;
a torn last line is skipped on read. It lives beside the guard's `runs/` and survives
`finish_run`. Every line is secret-scanned before it is written.

## Revert (`revert.py`)

```python
plan_revert(run_id, items, *, revert_run_id, state_dir=None) -> RevertPlan(proposals, manual, sources, notes)
changed_items(run_id, *, state_dir=None) -> list[str]
class RevertError
```

Per item: the comment blocks of the run (hash verified), else the log, used only when its records
match the current state (each changed field holds the run's last `after`). If both match but
differ, the log wins: a hash shows integrity, not authorship. No source matches: `RevertError` for
the whole plan, naming each item and why, and nothing changes. Inverse proposals take the revert
run's id and the original tier (moves in cluster `revert:<run_id>`), so they need approval and pass
the guard like any batch. Labels, links and comments have no inverse op in the contract. They are
listed in `manual` for a human to undo, never reported as reverted. So is a move whose inverse
clears the parent (an adopted orphan): no op clears a value.

"Restores byte for byte" holds for the item content: a write always bumps `version` and
`updated_at`, and the revert records itself in a new block (INV-6). The tests compare
`FakeTracker.dumps()` without those three. The fake's `gh` path does no version check, so the
stale-write tests run on MCP only; for `gh` the engine's before-value check after a fresh read and
the guard's read freshness limit are the INV-8 protection.

## Run lock (`runlock.py`)

```python
DEFAULT_LOCK_TIMEOUT = 1800                       # seconds
acquire(project, run_id, *, timeout=DEFAULT_LOCK_TIMEOUT, state_dir=None, now=None) -> lock
refresh(project, run_id, *, timeout=..., state_dir=None, now=None) -> lock
release(project, run_id, *, state_dir=None)
holder(project, *, state_dir=None, now=None) -> lock | None
is_fresh(project, run_id, *, state_dir=None, now=None) -> bool   # lock_fresh for write_mode_preflight
class RunLockError
```

A lock file `locks/<slug>-<hash>.json` (`project, run_id, acquired_at, expires_at`) beside `runs/`,
set under an `flock` on `locks/.mutex`. It is fresh while unexpired and its run is not finished, so
`guard.finish_run` releases it and a crashed run's lock expires. The run file's reserved `lock`
field is not used: writing it atomically needs the guard's private `_locked`/`_update_run`. The
guard already refuses a second live run per state directory; the lock adds the per-project
timeout that write mode checks, and holds across state directories only if they are shared.
