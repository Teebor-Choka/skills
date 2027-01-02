---
name: tracker
description: >
  Show the progress of a multi-unit build as a live dependency map: one circle per unit, one
  column per wave, a spinning ring for work in progress, a lock for a pending owner decision, and
  a target at the right edge. Use when a build, migration or plan has several dependent units and
  the owner wants to see status at a glance, and after each unit changes state. Not for a single
  task, a burndown chart, or a ticket board.
---

# Tracker

One page shows every unit of a build, what it needs, and what it must deliver. The page is a
fixed template. Only its data block changes.

## Template

[assets/tracker.html](assets/tracker.html) is the template. It lays out the map itself: it orders
the units in each wave to cut crossings, and a line that skips waves runs through a reserved lane
in each wave it crosses, clear of the units there. Change its markup, CSS or script only in this
skill, never for one build. Copy it, then replace the data block: the lines from `var ASOF = ` up
to, but not including, `var LABEL = `. The block holds `ASOF`, `LEAD`, `FOOT`, `U`, `TARGET` and `STAGES`. Keep the formatter's
layout (two-space indent, spaces around `=`).

The template ships with a worked example (a 21-unit job scheduler build). Replace all of it.

## Data block

| Name     | Meaning                                                                                                                            |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `ASOF`   | Date of the status, `YYYY-MM-DD`.                                                                                                  |
| `LEAD`   | Intro sentence under the title: what is built, how many units and waves.                                                           |
| `FOOT`   | Closing note under the list, for example how statuses are checked.                                                                 |
| `U`      | Array of units, in build order.                                                                                                    |
| `TARGET` | The one end goal. It has the same fields as a unit, `st:"target"` and `dep`: the ids of the units that finish the build.           |
| `STAGES` | Optional stage names every unit goes through, for example `["spec","red","build","review","merge","deploy"]`. `[]` draws no rings. |

The page derives the wave count and the target column from `U`. Nothing else needs editing.

Unit fields:

| Field   | Value                                                                                     |
| ------- | ----------------------------------------------------------------------------------------- |
| `id`    | Short unique id, such as `U13a`. Keep it under 5 characters.                              |
| `w`     | Wave number, 1 or more. A unit sits in a later wave than every unit it needs.             |
| `name`  | Two to four words.                                                                        |
| `st`    | `done`, `active`, `wait` or `gate`.                                                       |
| `note`  | Short state label, for example `in review`, `signed`, `waits for O4`.                     |
| `dep`   | Array of ids this unit needs.                                                             |
| `what`  | One sentence: what the unit is.                                                           |
| `tgt`   | One sentence: what it must deliver. A checkable result, not an activity.                  |
| `stage` | Optional. Current stage: a name from `STAGES`, or its 0-based index.                      |
| `pct`   | Optional, 0 to 100. Share of the current stage done; without `STAGES`, of the whole unit. |

Status values:

| `st`     | Draw          | Use when                                                                  |
| -------- | ------------- | ------------------------------------------------------------------------- |
| `done`   | Tick          | The unit is accepted, not just written.                                   |
| `active` | Spinning ring | An agent writes it, or a review or fix is in progress.                    |
| `gate`   | Amber, lock   | The unit waits for a decision only the owner can make. Name it in `note`. |
| `wait`   | Dashed grey   | The unit is queued behind its dependencies.                               |

## Stage progress

With `STAGES` set, or a unit's `pct` set, a thin ring around each circle shows how far the unit
is: overall = (stage index + `pct`/100) / number of stages, drawn clockwise from 12 o'clock in the
status colour. `done` draws a full ring, `wait` no ring, `gate` keeps its lock and adds the ring,
and `active` keeps spinning inside it. The detail panel shows, for example, `Stage 3 of 6: build
(about 45 % through it, 41 % overall)` and a bar of the stages with the current one marked. The
ring does not move circles, lines or labels.

`pct` is a rough estimate, and it must come from counted steps in the source of truth, never a
guess. Leave it out when nothing can be counted: the ring then stops at the start of the stage.

Example for a software-development build with `STAGES = ["spec","red","build","review","merge","deploy"]`:

| Source of truth                                           | `stage`  | `pct`                          |
| --------------------------------------------------------- | -------- | ------------------------------ |
| Workflow ledger: spec and failing-tests task keys done    | `build`  | implementation keys done / all |
| PR open, review requested, 2 of 5 review threads resolved | `review` | 40                             |
| PR approved, merge queue entered                          | `merge`  | none                           |
| Merged, deploy job ran 3 of 4 hosts                       | `deploy` | 75                             |

Take the stage index from the workflow's completed task keys (the last finished stage + 1), or
from the PR state. Recount at every update.

## Procedure

1. Read the build state from its source of truth: the run log, the graph spec or the issues.
   Do not write a status from memory.
2. Map each unit to one `st` value. A unit is `done` only after its acceptance check passed.
   With stages, set `stage` and `pct` from the same source (see Stage progress).
3. Copy the template to a scratch directory. Replace the data block.
4. Check that the script parses. With no Node, run `uv run --with esprima python` and call
   `esprima.parseScript` on the script text.
5. Publish the page as a hosted artifact. On the first publish, set the icon to `graph` and add a
   one-sentence description. Keep the title `Build Map`, or name it after the build, and keep it
   the same on later publishes.
6. To update, publish the same file again. Change the data block only. Show the page to the
   owner after each publish.
7. Update the page after every unit changes state and after every owner decision.

## Live mode

Use live mode when the owner keeps the page open on this machine. It replaces steps 3, 5 and 6.

1. Write the data to `build-map.json`: `asof`, `lead`, `foot`, `units` and `target`, with the
   fields above, and optionally `stages`.
2. Start `python3 scripts/serve.py --state build-map.json` in the background. Open the URL it
   prints.
3. Change a status with `python3 scripts/set.py ID STATUS [NOTE]`, and the stage with
   `--stage NAME --pct N` on the same call. Set the stage names once with
   `set.py --stages spec,red,build,review,merge,deploy`. Add a unit with
   `set.py --add '<unit JSON>'`. The page reloads within 3 seconds, keeps the selected unit and
   the scroll position, and the server never edits the template.
4. The server binds `127.0.0.1` only. The page is not shared.

## Rules

- The page shows state. It decides nothing. A unit moves to `done` through the build's own
  review and acceptance gates.
- Keep `what` and `tgt` to one sentence each. The detail panel and the component list show them.
- Show a pending owner decision as `gate`, never as `wait`. The owner must see what blocks the build.
- Do not add colors, fonts or animation. The template honors `prefers-reduced-motion` and both themes.
- Do not put secrets, local paths or private ticket text in the data. The page can be shared.
