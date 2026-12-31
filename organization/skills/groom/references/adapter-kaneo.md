# Kaneo profile

`adapters/kaneo.yaml`, a `groom-profile/v1` profile with one `mcp` transport (INV-2: no `gh`, no
built-in tracker). Tests: `tests/test_profile_kaneo.py`, against a test-local `FakeKaneo`. The
format is in [adapter-contract.md](adapter-contract.md).

## Server

The official `@kaneo/mcp` runs over stdio. The infra MCP bridge fronts a community server with no
relation tools, so parents work only through stdio `@kaneo/mcp` or another server that exposes
relations. Behind that bridge the profile still lists and edits tasks, but `set_parent` and the relation
reads have nothing to call.

## Hierarchy

Workspace (the run's scope), project, task. Kaneo has no epic: an epic is a task carrying the epic
label, and its name comes from the manifest (default `epic`, D14). A parent is a `subtask` relation
with `sourceTaskId` the parent and `targetTaskId` the child. Reading the relations of task T: the
parents are the `subtask` relations where T is the target; where T is the source they are its children.

## Ops

| Op           | Tool                   | Notes                                                                                                                                                                 |
| ------------ | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `list_items` | `list_tasks`           | `page` cursor, 100 per page, `nextPage` in the reply. `relatedPage` is not in the template: its meaning is unverified. If the live tool needs it, add it to `params`. |
| `get_item`   | `get_task`             | no `version` field in the reply (assumed)                                                                                                                             |
| `set_parent` | `create_task_relation` | `relationType` is the literal `subtask`; another type is denied. A `sequence` precedes it, see below                                                                  |
| `comment`    | `create_task_comment`  |                                                                                                                                                                       |
| `add_label`  | `attach_label_to_task` | takes a label id, not a name; adds one and keeps the rest                                                                                                             |
| `add_link`   | none                   | unavailable, degrades to a comment                                                                                                                                    |
| `edit_text`  | `update_task`          | `title` and `description` only; `status` is a forbidden field                                                                                                         |

Outside `allow`, in `deny`: `delete_task`, `delete_task_comment`, `delete_label`,
`delete_task_relation`, `move_task`, `update_task_status`. `forbidden_fields` holds `state`, `status`,
`closed`, `cancelled`, `stateId`, `statusId`.

## Move: the `set_parent` sequence

Re-parenting is two calls. The op declares them as an ordered `sequence` (a shared-schema addition,
below) and a `partial_failure` state:

1. `delete_task_relation` with `when: has_parent`: once per parent relation the run read, so a task
   with two parents ends with one.
2. `create_task_relation`, the op's own tool and params.

The change engine treats the pair as one proposal. If a step fails and an earlier one succeeded, the
task has lost its parent and the proposal ends `failed-partial`. The log entry names the item, the
missing parent, the failed tool and the parents removed. The next run reads the item's relations
again; while the missing parent is absent it proposes `set_parent` to it as a move, and once present
it proposes nothing (INV-14). If the first step fails nothing changed and the proposal ends `failed`.
`run_move` and `repair_proposals` in the test file are the reference for block 8.

## Relation reads and cache

Relations come from `get_task_relations(taskId)`, one call per task. The reference helper
`RelationCache` in the test file makes it one call per task per run (10 tasks read twice are 10
calls) and drops a task's entry when a move changes it. Block 8 owns the real cache.

## Several parents

`normalize()` in the test file keeps `parents` as a list and never collapses it to one. The quality
check (block 6) flags `multi-parent`; the snapshot builder rejects more than one parent, so a task
with several is placed under its project for the snapshot and carries the flag.

## Concurrent edits (INV-8)

A Kaneo task has no `version` field (assumed). The hook records only a top-level `version`, and a
`{version}` placeholder would deny every live write with `stale-version`, so no Kaneo template has
one and the guard does no version check. The engine re-reads the task right before each write and
compares `updatedAt`; a difference aborts the write and returns the proposal to the queue
(`guarded_write` in the test file). `update_task` is GET, merge, full PUT inside one tool call, so a
change made in that window is overwritten and no recheck can see it. The test
`test_a_change_inside_update_task_between_its_get_and_put_is_lost` shows it.

## Limits of the shared contract (blocks a live move)

Two Kaneo needs do not fit the contract in `adapter-contract.md`. The profile fails closed on both;
the tests pin the behaviour. Block 3 owns the fix.

1. `delete_task_relation` is the first half of a move, but the profile validator never allows a
   tool with a destructive name, and `deny_rules` blocks it at the permission layer. It sits in `deny`,
   so the guard denies it with `unlisted-tool`: today a move of a task that already has a parent
   cannot run under the guard. A task with no parent gets the single create call and works. Options:
   a scoped exception that allows a destructive-named tool only as a non-final `sequence` step whose
   last step is a non-destructive op tool, with the guard matching it by `relationId` against a relation
   the run read (the guard has no relation read-set today); or the delete is left to the human and
   `set_parent` on a parented task degrades to a suggestion.
2. `get_task_relations` is a read tool that serves no op. In `allow` the validator rejects it
   ("serves no op"); in `deny` it becomes a permission deny that blocks relation reads in read-only
   mode too. The profile leaves it unclassified, so the startup self-check names it and write mode
   refuses to start against a live server until block 3 adds a class for an extra read tool (or lets a
   `sequence` step tool count as classified).

`tracker_profile.py` and `guard.py` ignore `sequence` and `partial_failure`: the shared validator
checks only each op's own `tool` and `params`. The tests check the sequence themselves.

## Shared schema change

`schemas/profile.schema.json` gains, on an op: `sequence` (two or more steps `{tool, params, when?}`,
`when` only `has_parent`) and `partial_failure` (`failed-partial`). Both are optional; every
existing profile validates unchanged.

## UNVERIFIED

- Single-parent enforcement. The source rejects a duplicate pair and cycles; a second parent is not
  visibly refused. The fake allows it and the profile does not assume one.
- Tool parameter names other than `create_task_relation(sourceTaskId, targetTaskId, relationType)`
  and `get_task_relations(taskId)`: `projectId`, `page`, `limit`, `comment`, `labelId`, `relationId`.
- The task id format (the `item_pattern` is permissive) and the reply fields `nextPage`, `updatedAt`.
- The full tool list of the server: the profile classifies the tools above only, so the self-check
  names every other live tool until a live list is captured.
- Live behaviour of the deny rules and the hook against a real Kaneo server.
