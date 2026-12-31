---
name: project-docs
description: >
  Write or update a project's docs/: overview, ADRs, spec, AGENTS.md pointer. Use for
  "document this project", "update/improve project documentation", backfill an ADR, and as the
  docs step after a build. Not for API docs or prose polish.
license: MIT
compatibility: any
metadata:
  version: "7.0.0"
---

# project-docs

Give a project the same documentation skeleton every time, author its content, and ship the tooling
that keeps it conformant. Two halves, opposite in nature, kept apart on purpose:

- **Authoring** (judgment): explore the project and write the docs. Generative, needs a model.
- **Enforcement** (mechanical): guarantee the structure exists and conforms. Deterministic, a
  script wired to pre-commit and CI.

The shape both halves obey is in [`references/contract.md`](references/contract.md). Read it
first. It is the single source of truth: the tree, the frontmatter schema, the ADR structure, the
decisions index, the AGENTS.md pointer, and the mandatory diagram levels.

## What counts as a project

A project is a directory that is a coherent **unit of work** an agent executes against: most often a
code repository, but equally a subproject inside one, or a non-code effort (an infra deployment, a
research track, a strategy or offer workspace). If it is something an agent picks up, works in, and
hands back as a unit, it is a project and these docs apply. A directory too small to be a unit of
work on its own does not need its own docs; fold it into its parent.

## The split authoring model

One rule shapes the authoring: **generate from truth, keep the engine's discipline, write in a
plain voice.**

- **Describe what exists, don't propose.** `overview.md` and `spec.md` document a system that is
  already there. Explore the project first (delegate a broad read to subagents when it is large),
  then write from what you found, grounded in a code graph when the project is code (see
  [`references/diagrams.md`](references/diagrams.md)). This is the explore-then-describe path.
- **Borrow decision and spec-test discipline for the rigorous parts.** The decision records follow
  a clean decision-log shape (context, the decision, consequences), with any denied or discarded
  alternative kept as a footnote rather than its own record, and a `spec.md` carries
  positive **and** adversarial tests. Use that craft; do not
  run a forward-design pipeline, which is for building something new, not recording what
  is built.
- **Write every doc's prose at the strictest de-slop depth and the tersest length budget.** Lead
  with the fact, cut filler and template shape, no em dashes. Terse is the default; expand only where a subsystem genuinely needs it.

## Workflow: document a project

1. **Explore.** Map it: purpose, layout, stack or structure, how it builds/runs/deploys (if it
   does), the real decisions with their rationale. Prefer a code-graph tool over a blind file sweep
   for a code project. Fan the read out to subagents for a large or multi-part project.
2. **Decide the spec.** Apply the opt-in test in the contract. If you skip `spec.md`, record the
   one-line reason in `overview.md`.
3. **Write `overview.md`.** Purpose, a layout table, the stack or structure, how to build/run/deploy
   if applicable, and pointers to decisions and any deeper docs. Add the mandatory context or
   component diagram, seeded from the code graph for a code project (see `diagrams.md`).
4. **Write `spec.md`** when the opt-in test says so: the subsystems, each with its decisions and the
   tests that verify it (positive and adversarial), with a diagram per subsystem.
5. **Write the ADRs.** One `decisions/<slug>.md` per **active** decision, and the
   `decisions/README.md` index listing them. Keep a denied or discarded alternative as a footnote on
   the active decision, not as its own file.
6. **Write `process.md`** if the project defines a process (workflows, a policy): the workflows it
   runs, where their documents live, who decides what. Optional; skip it when there is no process.
7. **Render a view** (optional) of a doc a reader wants to scan, usually `process.md`: copy
   `assets/view.template.html` to `docs/views/<name>.html`. One self-contained file, no cloud tooling.
8. **Wire `AGENTS.md`.** Create or update the root `AGENTS.md` to point at `docs/overview.md` and
   `docs/decisions/`, plus the few build/run essentials. It points; it does not restate.
9. **Validate.** Run `python3 scripts/validate_docs.py <project>` and fix every finding before
   reporting done. For the exact flow and templates see [`references/flow.md`](references/flow.md).

## Diagrams

Default diagram format is D2 (`--layout elk --sketch`), stored as dedicated source files in
`docs/diagrams/<name>.d2` and linked via relative Markdown links from docs. Configuration in
`.agents/policy.md` sets `docs.diagrams.format` (`d2-sketch` default, `d2-clean`, or `mermaid`) and
`docs.diagrams.dir` (`docs/diagrams` default).

In D2 modes, `render_docs.py` compiles all referenced `.d2` files into gitignored offline
`docs/generated/index.html` (zero CDN dependencies) and `docs/generated/architecture.md` with
fenced ` ```d2 ` blocks, cached via `docs/generated/.render-cache.json`. In `mermaid` mode, diagrams
remain in-file fenced ` ```mermaid ` blocks.

Mandatory levels are in the contract (context or component view in `overview.md`; subsystem view per
`spec.md`). Which form fits which shape and how to seed diagrams from a code graph are in
[`references/diagrams.md`](references/diagrams.md).

## Enforcement

The validator checks structure, never content. Run it standalone
(`scripts/validate_docs.py <project>`), across many projects (`--all <root>`), and wire it into a
project so it runs on every commit via `scripts/install_hook.sh`. Pre-commit validates staged docs
(with `--allow-missing-d2` warning if `d2` is absent) and refreshes local gitignored `docs/generated/`
when `d2` is available. Pre-push and CI enforce validation and compilation via `render_docs.py --check`.

All five scripts (`validate_docs.py`, `components.py`, `render_docs.py`, `d2_cli.py`, `d2_viewer.py`)
must sit together in one directory. Where a repo has `docs/components/`, the validator also checks each
component page against project manifests. Procedure and hook wiring are in
[`references/enforcement.md`](references/enforcement.md).

## Scope

- Does: the project-level docs tree, its content, its diagrams, the AGENTS.md pointer, the validator.
- Does not: generate API or reference docs from code (that is a generated, linked track); polish
  prose as an end in itself (unslop, prose-craft); design a system that does not exist yet
  (architect). A project can need this skill and one of those; they compose.
