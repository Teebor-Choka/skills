---
name: session-hygiene
description: Handle harness session nudges and write a handoff file when context passes 500K/700K tokens, after two compactions, or before ending a long session.
license: MIT
compatibility: any
---

# Session hygiene

The `harness` session hooks add context when a session needs attention. Act on each once.

## Hand off a large session

Cost per turn rises with context size. At 500K / 700K tokens, or after a second compaction:

1. Write a handoff file of at most 15 lines to `~/.config/agents/handoffs/HANDOFF-<session-name>-<YYYY-MM-DD>.md`:
   goal, state, decisions, next steps, open PRs and branches, file paths.
2. Tell the user the path.
3. Avoid arming new persistent watchers in this context, and rotate to a fresh session at the next
   PR or unit boundary.

## Name the session

The `session-name-nudge` hook names an unnamed session itself, as `<directory>-<goal-words>`. Do not ask
the user to name it. A name the user sets with `/rename` stays; never rename over it.

## Before a slow command

State the expected duration and a hard deadline in one line, run the command in the background with a
timeout, and report at the deadline instead of waiting on.

## After compaction

Re-read a file before you edit it, re-read the plan you worked from, and reload deferred tools in one
batched call.
