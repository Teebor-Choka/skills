---
description: Set the visual-first diagram mode for this session (off, auto, or strict)
argument-hint: "[off|auto|strict]"
---

Set the visual-first output mode from `$ARGUMENTS` for the rest of this session:

- `auto` (default, also used when no argument is given): lead with a terminal-safe schematic
  (<=68-col vertical box inline, or a randomized per-repo/branch `/tmp` offline HTML link when
  larger) on architecture, DevOps, infra, design, decision, multi-file diff, and OWS workflow
  topics; skip trivial Q&A, typos, and 1-line commands.
- `strict`: lead every technical explanation, plan, or change summary with a schematic (inline or
  per-repo/branch `/tmp` HTML).
- `off`: stop automatic diagrams for this session; draw only when explicitly asked.

Follow the rules in the `visual-first` output style and the `organization:atlas` skill. State the
active mode in one short line.
