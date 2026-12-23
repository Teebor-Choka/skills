---
name: tiers
description: Choose the model tier for a subagent or task (light, execution, reasoning) and resolve it to a model through the tier map. Use when spawning a subagent, dispatching a task to a cheaper model, or editing the tier-to-model map.
license: MIT
compatibility: any
---

# Model tiers

Pick the lowest tier that does the task correctly. Move up only when the work needs more reasoning,
and re-dispatch that one task, not the whole run.

| Tier        | Use for                                                                                                         | Agent      |
| ----------- | --------------------------------------------------------------------------------------------------------------- | ---------- |
| `light`     | Retrieval, extraction, classification, log and diff scans, status and poll loops. Reads and reports, no decide. | `reader`   |
| `execution` | The default for building: implement a specified change, write code, tests, docs, routine debugging.             | `builder`  |
| `reasoning` | Architecture, design, specs, novel debugging, adversarial review, synthesis. Rare and deliberate.               | `reasoner` |

A watch or poll loop is `light`, never `reasoning`.

## The map

`tiers.json` in the plugin root is the only place a tier meets a model name, per harness:

```json
{ "tiers": { "light": { "claude": "haiku", "codex": "TODO" } } }
```

`TODO` marks a model id not chosen yet. A tier with no key for the harness counts as absent, the same as
`TODO`. Tier keys are `light`, `execution`, `reasoning` and `speed`; other keys are ignored. The
`model-tier-guard` hook reads the map for the harness in `AGENT_HARNESS` (default `claude`) and accepts
either a tier name or a model from the map as the subagent's `model`. An explicit model name is never
remapped, and a model the subagent tool takes but the map does not list (`fable`, a full `claude-...` id) passes through unchanged on `claude`. A rewrite (a tier name, or a default for an agent) carries no permission decision, so your own permission rules still apply. A spawn of `reader`, `builder` or `reasoner` (with or without the `model:` prefix) with no
model gets its tier's model. For `claude`, a tier the map leaves absent falls back to haiku, sonnet or
opus. When the map is unreadable or holds no model for the harness, the hook fails open and says so in one
line. Point `AGENT_TIERS_FILE` at another file to test a map.

`families` is a second, harness-independent list per tier, for harnesses that run a model of any lab
(opencode, codex, omp). It ships with Anthropic, Google, OpenAI, xAI, Mistral, DeepSeek, z.ai (GLM), Moonshot (Kimi),
Qwen and MiniMax names. The `freehand` gate reads it; `model-tier-guard` ignores it. A name matches a
model id when its parts (split on any non-alphanumeric character) occur in the id as one run and only version noise
follows (digits, `v1`, `preview`, `exp`, `beta`, `thinking`, `1m`; not `latest`, which a local route may point at
a small build), so `gpt-5` does not match
`gpt-5-nano`. Where two names fit, the longer one decides. List a new model under the tier you judge it
to be; an unlisted model has no tier. Reasoning means a flagship model that thinks (a hybrid such as opus counts); a model you cannot rate
stays out until you add it.

Each agent file declares its tier in a `tier:` frontmatter key. Its `tools:` list uses Claude Code tool
names (`Read`, `Grep`, `Glob`, `Bash`, `Edit`, `Write`). The per-harness agent adapter, which would map
the tier and the tools to another harness's names, is not built yet.

## Changing a model in the map

Before you edit a model in `tiers.json`, run the approved replay jobs on the new model. A job is a
past task with a known-good merged answer, proposed by `reflect`'s `harvest-jobs.py`. Compare, per
job: the check passes, the change matches the merged one, and the cost. Swap only when the pass
rate holds and the cost per passing job drops. Keep the job store outside any public repo, since
prompts name private repos. No runner ships yet: replay each job by hand with the harness's
non-interactive mode (see `extension-author`'s `references/evaluation.md`) until one does.
