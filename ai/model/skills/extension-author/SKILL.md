---
name: extension-author
description: >
  Create, fix or audit agent skills. Load before editing any SKILL.md, or for "make a skill",
  "why isn't my skill firing", "fix the trigger", plugin or hook packaging, portability across
  Claude Code, Codex, OpenCode.
---

# Agent extension author (cross-agent)

Create skills that run unchanged on **Claude Code**, **Codex**, **OpenCode**, and **oh-my-pi**,
then add per-agent adapters for programmatic triggering, multi-agent workflows, and native
plugin packaging.

What matters: all four implement the same open **Agent Skills** standard — a
`SKILL.md` directory (YAML `name` + `description` front matter, Markdown body, optional
`references/`, `scripts/`, `assets/`). Write the capability once as a portable core; add
thin per-agent adapters only where you need deterministic triggering or orchestration. When a
skill travels with its adapters to a team, package the set as a plugin — plugins have their own
open standard (**Agent Plugins**) with the same portable-core-plus-vendor-overlay shape
(`references/plugins.md`).

```
skill-name/
├── SKILL.md          # portable: name + description + instructions (all four read this)
├── references/       # loaded on demand (progressive disclosure)
├── scripts/          # deterministic helpers, runnable without loading into context
└── assets/           # templates/resources used in output
```

## Where a skill is installed per agent

| Agent       | Skill search paths (project / user)                              | Also reads                                              |
| ----------- | ---------------------------------------------------------------- | ------------------------------------------------------- |
| Claude Code | `.claude/skills/<name>/` · `~/.claude/skills/<name>/`            | plugin `skills/`                                        |
| Codex       | `.agents/skills/<name>/` · `~/.agents/skills/<name>/`            | `/etc/codex/skills`, bundled                            |
| OpenCode    | `.opencode/skills/<name>/` · `~/.config/opencode/skills/<name>/` | `.claude/skills/`, `.agents/skills/`                    |
| oh-my-pi    | `.omp/skills/<name>/` · `~/.omp/agent/skills/<name>/`            | `.claude/skills/`, `.agents/skills/`, `.github/skills/` |

OpenCode and oh-my-pi both read `.claude/skills` and `.agents/skills`, so a single checked-in
skill dir can serve all four. Details and exact precedence: `references/platforms/*.md`.

## Workflow

Follow this loop. It is the same discipline whichever agent you target.

1. **Capture intent.** What should the skill let the agent do, and _when should it
   trigger_? Pull answers from the conversation if the user said "turn this into a skill".
   Nail the trigger contexts — the `description` is the whole triggering mechanism.
2. **Decide portability.** Default to a **portable core** (see `references/authoring.md`):
   plain instructions, no agent-specific tool calls in the body. Add per-agent adapters
   only for triggering/orchestration you actually need. If the skill must dispatch
   subagents or call vendor tools, keep that in an adapter, not the core.
3. **Write `SKILL.md`.** Frontmatter (`name`, `description`) + a lean body. Push detail
   into `references/`; put deterministic, repeated work into `scripts/`. Keep the core
   light enough to load every run — length is a symptom, not the target. Craft rules and
   the description in `references/authoring.md`; `assets/SKILL.template.md` is a starter
   scaffold to fill, not a shape to match. If the host offers a first-party skill scaffolder
   (Anthropic, for one, ships example skills for this, with skill-authoring and MCP-builder as separate suites — use the skill-authoring one), scaffold the directory with it first, then
   apply this skill's portability and audit layer on top — let the scaffolder lay the bones so
   your effort goes into the description, the portable core, and the adapters.
4. **Add adapters** for the target agents (only what's needed):
   - Programmatic triggering — auto-trigger by description, slash/custom commands, hooks,
     CI/headless entry points. Matrix + snippets: `references/triggering.md`.
   - Advanced workflows — subagents, parallel fan-out, pipelines, MCP. Patterns per agent:
     `references/workflows.md`.
   - Native plugins — when a skill ships with its command/hook/subagent/MCP to a team, package
     it as a plugin (Agent Plugins portable core + per-agent overlay and marketplace):
     `references/plugins.md`. Skip this for a lone skill.
   - Always-on instruction files (`AGENTS.md`, `CLAUDE.md`, Copilot): how each agent discovers
     them and how to serve all from one repo: `references/instruction-files.md`.
   - Exact per-agent file formats:
     `references/platforms/{claude-code,codex,opencode,oh-my-pi}.md`.
5. **Evaluate.** Build test cases and run the skill with vs without it on each target
   agent, grade against assertions, and compare. Full harness: `references/evaluation.md`.
   Scaffolding: `assets/evals.example.json`, `scripts/validate_skill.py` for a fast frontmatter +
   portability lint, and `scripts/validate_plugin.py` when the skill ships inside a plugin.
6. **Iterate.** Improve from the eval results and re-run. Generalize from feedback rather
   than overfitting to one test. Stop when the user is satisfied or gains stall.
7. **Rename or retire.** Before merging, grep the whole instructions/skills tree — and
   `~/.claude/projects/*/memory/*.md` (`scripts/check-memory-refs.py` in the `agent-env` repo
   does this) — for the old name; a stale reference resolves in no session and surfaces as
   "Unknown skill" or a silent "not found" warning. Update `always-on.list` if the renamed
   skill is listed there, and name the rename in the commit body so a later session can tell
   a dead reference from a dead skill.

To raise an _existing_ skill set (and its `CLAUDE.md`/`AGENTS.md` and hooks) to standard,
run the approval-gated audit in `references/auditing.md`: rewrite rules as the standard behind
them, turn example-copying creative skills into interfaces, and route always-on context into
reference files. Two craft principles behind it — standards over rules, and interface over
example — are in `references/authoring.md`.

## Portability rules (the core must stay agent-neutral)

These keep one `SKILL.md` working everywhere. Full rationale in `references/authoring.md`.

- **Required frontmatter is only `name` + `description`.** `name`: 1–64 chars,
  `^[a-z0-9][a-z0-9-]*$`, matching the directory. `description`: 1–1024 chars, no angle
  brackets. Optional portable keys: `license`, `compatibility`, `metadata`.
- **Any other frontmatter key is agent-specific** (e.g. Claude's `allowed-tools`,
  `context: fork`, `paths`; Codex's `agents/openai.yaml`). Keep those in adapters, not the
  portable core — unknown keys are ignored by some agents and rejected by strict linters.
- **The body is plain instructions.** Do not hard-code a specific agent's tool calls (the
  Task tool, an @-agent mention, the skill() tool) in the portable body; describe the intent
  ("delegate research to a subagent") and let each adapter wire the mechanism. The exact
  patterns to avoid are in `references/authoring.md`. Where a harness has no equivalent, or the agent
  needs the concrete route, state the intent first and add a labelled hint per harness, for example
  "ask a multiple-choice question (Claude Code: AskUserQuestion; Antigravity: ask_question)".
  `scripts/validate_skill.py` warns on a Claude Code tool name that carries no such label.
- **Reference files by relative path**; assume only a POSIX shell and the languages you
  bundle in `scripts/`. Don't assume a particular model or provider.

## Success criteria

A skill is done when: it triggers on the intended prompts and stays quiet on near-misses
(test both — see the trigger evals in `references/evaluation.md`); the portable core runs on
every target agent; each adapter is the minimum needed; and the eval harness shows it beats
the no-skill baseline on the cases the user cares about.
