---
name: decompose
description: >-
  Split a goal into parallel work units and file them as board items, each with one write-set,
  dependencies, tests and model tier. Use for "split/divide/parallelise this" or before a
  harness:assign or harness:pull run. Not for a single unit.
license: MIT
compatibility: any
metadata:
  version: "1.2.0"
---

# decompose: cut the work, check the cut, file the units

A cut is good when each unit has one write-set, one deliverable and a check that can fail. Splitting
is not free: isolated contexts need a serial integration pass, and for a solo operator the token
and integration cost often beats the wall-clock gain. Cut only where the seam is real.

## Scope

- **Takes in:** the architect's spec blocks and dependency graph (or any goal with real seams).
- **Files:** one aggregating **epic** (`Epic: <title>`) plus non-overlapping child units as board
  items. Each child item is the per-unit brief for a worker (not a separate artifact) and carries
  the epic link, objective, interface, positive AND adversarial acceptance tests, write-set,
  dependencies and tier, taken from the spec blocks.
- **Never does:** design the system (use `architect`), write a second brief beside the item, or run
  the units (use `harness:assign` or `harness:pull`).

## Steps

1. **Decide whether to cut.** One unit, or work with no disjoint write-sets, has nothing to divide.
   Stop and do it sequentially. Say so. If you must ask the user, first write 3-5 sentences in
   chat naming the artifact, the fork and the cost of each branch, then ask with plain-language
   options.
2. **Find the seams.** Cut at interfaces: a schema, an API, a file boundary, a document section.
   Land shared contract seams first as their own units, so consumers proceed independently.
3. **Write each unit.**

   | Field       | Content                                                                                           |
   | ----------- | ------------------------------------------------------------------------------------------------- |
   | id          | Stable, unique.                                                                                   |
   | objective   | What the unit achieves, in a short paragraph. Taken from the spec block.                          |
   | interface   | The contract the unit exposes or consumes: inputs, outputs, config surface.                       |
   | deliverable | One thing, nameable in a sentence.                                                                |
   | deps        | Ids it consumes. Only true dependencies.                                                          |
   | write_set   | Every file or resource it mutates. Parallel safety is decided on this.                            |
   | acceptance  | Positive and adversarial tests that can fail. Derived from the spec, not from the implementation. |
   | tier        | `reasoning`, `execution` (default), `light`, or `speed`. Readers and validators are `light`.      |
   | area        | Optional label for pull-mode affinity.                                                            |

4. **Check the cut.** Write the nodes (`id`, `deliverable`, `deps`, `write_set`, optional `cost`
   and `loops`) to a JSON spec and run the engine that ships with the `graph-engine` skill:

       python3 <graph-engine dir>/graph.py spec.json

   It returns waves, the critical path, barriers and the concurrency cap. It exits non-zero on a
   cycle, a dangling dependency or a write-set collision inside a wave. Fix the cut, not the check.
   `graph.py` does not read `tier` or `acceptance`: they stay on the item.

5. **File the epic and units** (destination, epic structure, contents and coordination channel: `references/filing.md`). Use the board verbs (`references/board.md` of the `harness` plugin; the tracker is the
   charter's `board`, else the policy key `work.tracker`). Always create an aggregating **epic**
   (`Epic: <title>`) for any multi-unit decomposition so longer-running work rolls up to one parent
   item (even when child units span multiple repositories). File child units in dependency order so
   a blocker's id exists before the item that cites it. Each child item is the unit's brief: it
   carries the `Epic:` link, objective, interface, acceptance tests, write-set, tier, a
   `blocks`/`blocked-by` summary taken from the graph, and a link back to the spec.
   Mark an item that consumes another unit's output `blocked_by` that item. Never branch one
   unit's work from another unit's branch: the stack re-conflicts on every merge below it.
6. **Pick the mode.** Units known and disjoint, each finishing alone: `assign`. Units that spawn
   follow-on work or review loops: `pull`. Hand the filed epic, board and choice to `harness:assign` or `harness:pull`.

## Do not

- File multi-unit work without an aggregating epic linking every child unit.

- Start more work on a branch cut before a restructure that is in flight. Rebase onto the
  restructure first.
- Create worktrees outside the one `<repo>-worktrees/` directory the run names (for example
  `widget-worktrees/`).
- Split units that share a write-set to gain parallelism. Merge them or order them.
- File a unit with no acceptance tests, or tests written only by the unit's implementer.
- Hide a shared boundary. Where two units cannot be cleanly disjoint, say so in both items.
- Run the units. Dispatch and integration belong to `harness:assign` and `harness:pull`.
