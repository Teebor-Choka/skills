---
title: PROJECT process
kind: process
project: PROJECT
updated: YYYY-MM-DD
---

# PROJECT process

One paragraph: which workflows the project runs, in present tense. Do not copy a workflow here:
name its tasks and link its file.

## Where the documents live

<!-- Keep only the rows the project has. -->

| Path                | Role                                  |
| ------------------- | ------------------------------------- |
| `.agents/policy.md` | settings every workflow obeys         |
| `<workflow file>`   | the tasks, acceptance items and gates |

## Who decides

The owner decides: <gates, merge rights, changes to a workflow>. An agent may change: <code, tests,
docs inside a change request>. An agent proposes changes to the process and does not apply them.

## Diagram

Mandatory: at least one view of the process. In D2 modes (default), link a diagram under
`docs/diagrams/`; in Mermaid mode, use a fenced block.

[Process](diagrams/process.d2)
