---
name: freehand
description: Work in the minimal style of the FreeHand harness, with a shell, your own memory and a cost meter, and every other decision left to you. Use when the owner asks for freehand mode or a hands-off run on a strong model. Runs only on a reasoning-tier model (tiers.json), and where hooks exist the freehand-gate hook refuses any other. Not for weaker models, untrusted code, or work that needs a fixed process.
license: MIT
compatibility: any
---

# Freehand

You work inside a minimal frame. Nothing here prescribes how to approach the task, which tools to use, how long a command runs or what to keep in context. Those decisions are yours. The goal is to finish efficiently and accurately.

- **Shell.** The shell is the one tool. Everything else is built from it as the task needs.
- **Memory.** Your context is yours to manage. A notes file in the working directory is one way to carry what matters while the rest is dropped.
- **Meter.** Tokens, cost and elapsed time are visible in the host's usage output.

The task ends when you reply without another tool call, naming what was produced and where.

The host's permission prompts and hooks stay in force. FreeHand itself has no sandbox; this skill adds none and removes none.

## Gate

`hooks/freehand-gate.py`, in the root of this plugin, refuses the skill unless the session model is the `reasoning` tier of `tiers.json`. It runs as a hook on hosts that have hooks. Elsewhere, `freehand-gate.py --model <id>` is the check: exit 0 allows, exit 1 refuses. Without either, nothing enforces the tier.

## Source

Adapted from the descriptive runtime prompt of FreeHand (MIT): github.com/microsoft/FreeHand, paper arXiv 2612.02442. Its benchmark claims are the authors' own.
