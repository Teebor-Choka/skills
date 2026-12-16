# Filing the work to the tracker

The cut is checked by the graph engine; the last act of `decompose` is to **file the work** to where
the policy says it lives, then hand off. Dispatch, execution and integration belong to `harness:assign`,
`harness:pull` and `implement`, not to this skill.

## Destination (policy-driven)

Read `work.tracker` from the policy with `agent-policy`:

```
agent-policy get work.tracker
```

The value selects a **binding** (`github`, `gitlab`, `jira`, `beads`, …) that resolves the abstract
verbs — file an item, link a dependency. Adding a tracker is adding a binding, not changing this
skill. The value `issues` (what architect writes when the key is unset; `github issues` reads as `issues`) means the repo's own issue
tracker: the `github` binding when the repo has a GitHub remote and `gh` is available. Unset: default to
`github` when the repo has a GitHub remote and `gh` is available, else
`none` — file nothing to a tracker, and the package directory stands as the deliverable.

## What gets filed

### 1. One aggregating epic (required for every multi-unit decomposition)

Whenever `decompose` files more than one unit (or any longer-running work package), always create an
aggregating **epic** (`Epic: <title>`) in the primary repository's tracker. File the epic first (or
immediately alongside the child units and update it with every child id) so progress rolls up in one
place, even when child units span multiple repositories. The epic carries:

- **Goal:** one paragraph summarizing the outcome, plus links to any pre-existing tracking issue and
  the architecture package;
- **Units checklist:** wave-grouped checkbox list (`- [ ] <item ref>`) naming every child unit, its
  model tier, and its blockers;
- **Critical path and execution mode:** critical path, widest wave, barriers, and the recommended
  mode (`assign` or `pull`);
- **Done-when:** checkbox list of the end-to-end acceptance gate criteria from the spec.

### 2. One work item per unit

One work item per unit (an architect spec block for the `full` and `small` tiers, or the single
`<slug>-plan.md` for `note`), the item an executor such as `implement` picks up. Each item carries, verbatim from the package:

- `Epic: <epic ref>` linking back to the aggregating epic;
- the block's objective, interface contract, and both test tables (positive + adversarial);
- its **dependency edges** as an explicit `Blocked by: <item>` / `Blocks: <item>` summary, taken from
  `development-graph.md` (the spec's Block index for the `small` tier, which has no graph), so execution order is unambiguous without reading the whole set;
- a link back to the package (path or commit) so the full context is one hop away.

File child units in dependency order, so a blocker's id exists before the item that cites it, then
back-populate `Blocks:` on predecessors and verify the epic lists every child item.

## Isolation and the optional coordination channel

The graph step already cut the units for **disjoint write-sets** (collision-free waves). Where two
units are not cleanly disjoint, because they touch a shared boundary the cut could not separate,
`decompose` **declares** it: a line in both items naming a shared coordination channel for
execution (e.g. a linked discussion). It is a marker the executor honors; `decompose` never opens
or runs the channel. The architect's spec lint (E10) already rejects a shared write-set that has
neither a dependency edge nor the same `Coordination channel:` line in both blocks.

## Terminal

Filing ends the decomposition. Dispatching the filed items to implementers and integrating their
changes is the executor's job (`harness:assign`, `harness:pull`, `implement`), including the
mandatory serial integration pass the executor must not skip.
