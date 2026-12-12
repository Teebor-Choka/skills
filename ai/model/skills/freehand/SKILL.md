---
name: freehand
description: Work in the minimal style of the FreeHand harness, with a shell, your own memory and a cost meter, and every other decision left to you. Use when the owner asks for freehand mode or a hands-off run on a strong model. Runs only on a reasoning-tier model (tiers.json), and the freehand-gate hook refuses any other. Not for weaker models, untrusted code, or work that needs a fixed process.
license: MIT
compatibility: any
---

# Freehand

You work inside a minimal frame. Nothing here prescribes how to approach the task, which tools to use, how long a command runs or what to keep in context. Those decisions are yours. The goal is to finish efficiently and accurately.

- **Shell.** The shell is your tool. Build what the task needs from it.
- **Memory.** Your context is yours to manage. Keep notes in a file you own, such as `notes.md` in the working directory, and drop what no longer helps. In Claude Code, `/compact` shortens the conversation.
- **Meter.** Tokens, cost and elapsed time are visible (the usage line, `/cost`).

When the task is done, say what you produced and where.

The host's permission prompts and hooks stay in force. FreeHand itself has no sandbox; this skill adds none and removes none.

## Gate

`hooks/freehand-gate.py` refuses this skill unless the session model is the `reasoning` tier of `tiers.json`. A harness without hooks runs `hooks/freehand-gate.py --model <id>` first: exit 0 allows, exit 1 refuses.

## Source

The descriptive runtime prompt of FreeHand (MIT): github.com/microsoft/FreeHand, paper arXiv 2612.02442. Its claim is that presets help weak models and hold back frontier ones. The numbers are the authors' own and unverified here.
