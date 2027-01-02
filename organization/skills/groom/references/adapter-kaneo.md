# Kaneo profile

`adapters/kaneo.yaml`, a `groom-profile/v1` profile with one `mcp` transport (INV-2: no `gh`, no
built-in tracker). Tests: `tests/test_profile_kaneo.py` (profile, guard verdicts, a test-local
`FakeKaneo`), `tests/test_mcp_step.py` and `tests/test_cli_mcp.py` (the step protocol against
`tests/kaneo_live.py`, a double with the live reply shapes), `tests/test_scoped_delete.py`. The format is
in [adapter-contract.md](adapter-contract.md).

Tool and parameter names are the live ones of `@kaneo/mcp` 0.1.14, kept as names only in
`tests/fixtures/kaneo_tool_params.json`; a test checks every parameter of every template against it.

## Server

The official `@kaneo/mcp` runs over stdio. The infra MCP bridge fronts a community server with no
relation tools, so parents work only through stdio `@kaneo/mcp` or another server that exposes
relations. Behind that bridge the profile still lists and edits tasks, but `set_parent` and the relation
reads have nothing to call.

## Hierarchy

Workspace, project, task. The run's scope is one project id (`list_tasks` takes `projectId`). Kaneo has
no epic: an epic is a task carrying the epic label, and its name comes from the manifest (default
`epic`, D14). A parent is a `subtask` relation with `sourceTaskId` the parent and `targetTaskId` the
child. Reading the relations of task T: the parents are the `subtask` relations where T is the target;
where T is the source they are its children. A task carries no parent field: parents are visible only
through `get_task_relations`.

## Ops

| Op           | Tool                   | Notes                                                                                                                                                                                                                                                                                                                                |
| ------------ | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `list_items` | `list_tasks`           | `page` from 1 (`style: page`), 50 per page (the live default; a 100-task page is about 100 KB and the host spills it to a file; the planner then reads the scope at half the limit, see Oversize list pages), `pagination.totalPages` in the reply; `relatedPage` up to `pagination.relatedTotalPages` for labels, links and columns |
| `get_item`   | `get_task`             | no `version` and no `updatedAt` in the reply; `createdAt` only                                                                                                                                                                                                                                                                       |
| `set_parent` | `create_task_relation` | `relationType` is the literal `subtask`; another type is denied. A `sequence` precedes it, see below                                                                                                                                                                                                                                 |
| `comment`    | `create_task_comment`  | the text goes in `content`                                                                                                                                                                                                                                                                                                           |
| `add_label`  | `attach_label_to_task` | takes a label id, not a name; adds one and keeps the rest                                                                                                                                                                                                                                                                            |
| `add_link`   | none                   | unavailable, degrades to a comment                                                                                                                                                                                                                                                                                                   |
| `edit_text`  | `update_task`          | `title` and `description` only; `status` is a forbidden field                                                                                                                                                                                                                                                                        |

Extra reads, under the transport's `reads` (they serve no op): `get_task_relations(taskId)` and
`list_task_comments(taskId)`. They are in `allow`, the guard treats them as reads, and a reply never
unlocks a write.

Outside `allow`, in `deny`: `delete_task`, `delete_task_comment`, `delete_label`,
`delete_task_relation`, `move_task`, `update_task_status`. `forbidden_fields` holds `state`, `status`,
`closed`, `cancelled`, `stateId`, `statusId`.

## Reading a project over MCP (the step protocol)

`start` saves the run and prints a batch of planned calls; the agent runs each with its own MCP tool;
the hook stores each reply; `step` reads the store and prints the next batch, or `done`. The planner
(`session.KaneoConnector.plan`, behind `groom-connector/v1`; `session.step_collect` applies its result) is a function of the stored replies only:

1. `list_tasks` page 1, then the other pages (`pagination.totalPages`), then for each page its related
   pages (`relatedPage` 2 up to `relatedTotalPages`). The labels of a task are the union over its related
   pages. When the manifest's `max_pages` stops the related pages, `labels` is None: a partial list would
   feed a wrong replace.
2. For each open task: `get_task_relations` (its parents), `list_task_comments`, and `get_task` when the
   list row says `descriptionDeferred`. Each call is made once per run. Closed tasks are not read further.
3. Closed is the column's `isFinal`, never a status string (slugs are per project). `archivedTasks` and
   `plannedTasks` are kept as closed with a warning: groom proposes nothing on them; what they mean is
   UNVERIFIED.

A task has `createdAt` but no update time anywhere (its newest comment time is the activity when it has one, see
Activity). Activity is never older than creation, so `createdAt` stands as `activity` only when it is inside the stale window (the task cannot be stale); an older task with no comment time has
`activity` None and shows the stale check's "cannot be verified" note (INV-13: never guessed), so on an
old project most uncommented tasks carry that note. The parent is the one `subtask`
relation source. Kaneo does not enforce a single parent (two `subtask` relations to one child both
succeed), so `parents` keeps them all; with more than one, `parent` is None, a warning names the count, and the
`no-parent` flag is dropped for that task (it has parents: it is no orphan and gets no move proposal).
There is no `multi-parent` flag in `checks.py`: the test-local `multi_parent_flag` only shows the data
supports one, and `nodes.Node` rejects a list for `parent`. A parent outside the listed set (another
project, past the budget) is not read.

The hook binds each call to one planned entry by exact tool and arguments (canonical JSON), denies every
other call on the Kaneo server while a batch is open (`unplanned-call`), and denies a second run of a
planned call (`replayed-call`). It stores the reply under the entry id in the guard state directory:
arrays and `[]` are kept (`[]` is an answer, a missing record is not), an `isError` reply is stored as an
error, an oversize reply or one that is not JSON is stored as refused or malformed without its content, and
a string that holds secret-shaped text is stored as a withheld marker (INV-9: the secret never reaches
disk); `step` then leaves out the task the marker sits in and names its id in a warning, the page is
kept. A plain identifier under an `id` or `*Id` key is exempt from the opaque-run check only, never from
the token-prefix, key, JWT and URL checks. `step` refuses when a planned reply is missing, an error,
refused or malformed, or has a shape the planner does not know. Two exceptions: a rate-limit error of a call not yet
run twice, and an oversize list page, are planned again (see Rate limits and Oversize list pages).

What is guaranteed, and what is not. Guaranteed: a reply is stored only by the hook, only for a call
that is a planned entry of the open batch, only from the exact recorded server prefix (a lookalike such as
`evil_kaneo` is denied while a batch is open and never stored); the planner takes each record's tool and
arguments from the run's ledger of planned calls, never from the record file, and ignores a record
whose id was never planned; `step` refuses a state directory other than the one the run started in. The
hook also denies the known routes to the state directory: the file tools (relative paths against the
payload's cwd, and a Grep or Glob whose root reaches the directory), Bash (`$HOME`, `cd` plus a relative
path, `GROOM_STATE_DIR` or `XDG_STATE_HOME` assignments, wildcards), and MCP tools that run code or touch
files (for example `ctx_execute`) when their input names it. Not guaranteed: this is string matching on
what the agent wrote, so Bash or code that builds a path some other way (variables, encodings,
`python -c`) can still read or write the store; an agent that does can forge a reply. The permission
layer and a scoped credential are the strong layers, as for every guard rule (`adapter-contract.md`,
Limits).

Budgets. An MCP step run has a default budget (`max_items` 500, `max_pages` 20) unless the manifest sets
one. Pages, related pages and the per-task reads count against it: the page counts the server claims are
capped by `max_pages`, and the item count is capped to what fits the run's call ledger (5000 planned
calls), so a large project ends as a truncated run (`counts.truncated`, a warning), never a refusal. A
task id repeated across pages keeps the first and gets a warning, with the note that it moved when the
repeat sits in another column. A read-only MCP run lasts 2 hours, and while it is live the hook denies every
`gh` command and any other call on the Kaneo server (`start` says so); `finish` is never blocked and ends
the run by the marker's run id even when the saved session file is gone or corrupt, or the run expired.

## Move: the `set_parent` sequence

Re-parenting is two calls. The op declares them as an ordered `sequence` (a shared-schema addition,
below) and a `partial_failure` state:

1. `delete_task_relation` (`{id}`, the relation id from `get_task_relations`) with `when: has_parent`:
   once per parent relation the run read, so a task with two parents ends with one.
2. `create_task_relation`, the op's own tool and params.

The change engine treats the pair as one proposal. If a step fails and an earlier one succeeded, the
task has lost its parent and the proposal ends `failed-partial`. The log entry names the item, the
missing parent, the failed tool and the parents removed. The next run reads the item's relations
again; while the missing parent is absent it proposes `set_parent` to it as a move, and once present
it proposes nothing (INV-14). If the first step fails nothing changed and the proposal ends `failed`.
`run_move` and `repair_proposals` in the test file are the reference for block 8.

## The scoped delete

`delete_task_relation` has a destructive name, so it is in `deny` and never in `allow`. The delete step
declares `scoped_delete` (`read`, `id_field`, `item_field`, `match`), and `guard.decide` lets the call
through only when all of these hold: a write run; exactly the one argument `id`; a `get_task_relations`
reply of this run, recorded by the hook, named that id as a relation whose `relationType` is `subtask`
and whose `targetTaskId` is the task the read was for (the child's own parent relation, never a
`related` or `blocks` relation, never a relation the task is the source of); the hook saw the agent read
that child with `get_task`; the relation read is inside the read TTL; and no relation write since
(`create_task_relation` or a delete naming the task or the id) has dropped the read, which then needs a
fresh one. An id is spent by its delete. Any other shape is denied with `scoped-delete`, or
`unlisted-tool` for a profile without the declaration. `delete_task`, `delete_task_comment` and
`delete_label` have no such declaration and stay `unlisted-tool`.

The guard cannot force the create that follows: a failing create after a delete still ends
`failed-partial` through the engine, as above.

The permission layer is separate: `tracker_profile.deny_rules` still emits
`mcp__kaneo__delete_task_relation` (from the profile's `deny`), and a permission deny overrides a hook
that allows. The scoped delete therefore takes effect only when the human leaves that one rule out of
the installed deny rules; every other destructive Kaneo tool keeps its rule.

## Concurrent edits (INV-8)

A Kaneo task has no `version` and no update time. A list row has no `columnId` either, so `version` is
None for a listed item and, for a single `get_task` reply, a digest of the fields a write could clobber
(`title`, `description`, `status`, `columnId`): the re-read compares the whole normalized task, never a
list row against a `get_task`. The hook records only a top-level `version`, and a `{version}` placeholder
would deny every live write with `stale-version`, so no Kaneo template has one and the guard does no
version check. `update_task` is GET, merge, full PUT inside one tool call, so a change made in that window
is overwritten and no recheck can see it. The test
`test_a_change_inside_update_task_between_its_get_and_put_is_lost` shows it.

## Relation reads and cache

Relations come from `get_task_relations(taskId)`, one call per task per run: `KaneoConnector.plan` plans it once
and the stored reply is the cache. `RelationCache` in the test file is the reference for dropping a
task's entry when a write changes it.

## What is not built

Applying over MCP: `start --write` and `apply` refuse on an MCP transport, and so does `revert`. The
write side needs its own batch protocol (a planned write, the hook's allow, the re-read and compare
before it, the delete-then-create sequence); until then the scoped delete, the comment merge in
`_engine_execute` and the version token are guard- and function-level only.

## Shared schema change

`schemas/profile.schema.json` gains: on an op, `sequence` (two or more steps `{tool, params, when?,
scoped_delete?}`, `when` only `has_parent`) and `partial_failure` (`failed-partial`); on a transport,
`reads` (tool name to `{params}`); on `paging`, `style: page` with `total_pages_field`, `related_param` and
`related_total_field`. All optional; every existing profile validates unchanged.

## UNVERIFIED

- Single-parent enforcement. The source rejects a duplicate pair and cycles; a second parent is not
  visibly refused. The double allows it and the profile does not assume one.
- The related pages: that a reply for `relatedPage` 2 and up carries the same tasks with the next labels,
  and that the plain page call equals `relatedPage` 1.
- The `list_task_comments` reply (a bare array, or the same under `data`; the text under `content` or
  `body`), the `get_task` reply (the task object, or under `data`), and the meaning of `archivedTasks` and
  `plannedTasks`. An unknown shape is refused.
- `list_task_activity(taskId)` could give an update time; its reply shape is unknown and nothing calls it.
- The task id format (the `item_pattern` is permissive), and the shape of `userId` and `assigneeId`. The
  reply is secret-scanned whole before it is stored and a hit refuses the run; a plain identifier under an
  `id` or `*Id` key is skipped, so a 32-character mixed-case random id does not trip it, but task text is
  always scanned, so a description that holds a secret-shaped string stops the run until it is removed.
- The full tool list of the server: the fixture holds the parameter names the live server gave for the
  tools above, and the self-check names every other live tool until a full list is captured. Pass the
  server's tool names to `start --live-tool` to run it.
- Live behaviour of the deny rules and the hook against a real Kaneo server, including the payload of an
  error reply (the hook reads `isError`).

## Rate limits

Kaneo answered `RATE_LIMITED` after about 12 calls in one burst, so a batch holds at most 10 calls. The hook stores a
rate-limit error as kind `error` with a fixed reason (the tracker's text is dropped). The planner runs such a call
again once, in a batch half as long; a second rate limit, or any other error, ends the run.

## Ticket keys

A list reply names the project `slug` and each task its `number`; an item's `key` is `<slug>-<number>` (`COM-18`).
UNVERIFIED against a live board: that the key Kaneo shows is the slug in the reply upper-cased, which is why the
match ignores case. A description that cites the key of an item in the same project groups an orphan like `#N` does.
An epic with no parent is not an orphan.

## Oversize list pages

A page of long descriptions can pass the host's reply cap; the hook then stores a `refused` reply. The planner reads
the whole scope again at half the limit (50, 25, 12, 6), because page numbers are per limit; the warning names the size
used. The run ends when half the size would drop below 5. Each halving also halves how many tasks `max_pages` covers. A list page that is oversize at 50 is a board with very long descriptions: shorten them
or lower `page_size` in the profile.

## Activity

No task has an update time. `activity` is the newest comment time (groom's own comments left out), else `createdAt`
when it is inside the stale window, else unknown; the later of the comment time and that floor wins (a back-dated
comment never lowers it). The activity feed (`list_task_activity`) would add edits and moves;
it is not read because its reply shape is UNVERIFIED and it costs one more call per task.
