---
name: atlas
description: >
  Present architecture, infra, DevOps, design, decision, diff, and OWS workflow topics visually:
  narrow (max 68-col) terminal boxes or clickable per-repo/branch /tmp offline HTML. Not for
  trivial Q&A, typos, or publication SVGs (fireworks-tech-graph).
license: MIT
compatibility: Python 3.11 or newer (stdlib only); PyYAML optional for reading .agents/atlas/config.yaml
metadata:
  version: "0.6.0"
---

# atlas: visual-first schematics for high-volume agent changes

Replace long prose explanations of complex structure or changes with a grounded schematic first,
followed only by terse delta bullets, caveats, or open decisions.

## 3-tier terminal render rule

Terminal harnesses (`agy`, Claude Code, OpenCode, Codex) do not render raw Mermaid as graphics, and
wide horizontal blocks wrap into unreadable text. Pick the smallest tier that stays readable:

1. **Inline terminal box (<=8 boxes, <=68 columns wide)**: draw a vertical Unicode box diagram
   directly in the reply. Keep every line at 68 columns or fewer.
2. **Offline `/tmp` HTML (>8 boxes or >68 columns)**: render a self-contained pan/zoom HTML view
   with `scripts/render_view.py` into a randomized per-repo/branch directory under `$TMPDIR` or
   `/tmp` (`atlas-<repo>-<branch>-<rand>/`) and print a compact summary plus the clickable
   `file://` link. Offline views default to D2 (`--backend d2`, `--layout elk --sketch`) via
   `visualization:d2`, falling back to sanitized legacy SVG if `d2` is not installed.
3. **Interactive loopback UI (multi-layer zoom, live OWS ledgers, diffs)**: serve the workspace
   through the `organization:status` loopback runtime.

Markdown architecture references and multi-cluster topologies should prefer **D2** (`d2` or
`nix run nixpkgs#d2 --` when absent from `PATH`) rendered to sanitized SVG/PNG over dense Mermaid
blocks where arrows and labels collide; keep Mermaid only for simple GitHub-native inline diagrams.

## When to trigger (and when to skip)

Read [references/visual-rules.md](references/visual-rules.md) for the full topic-to-visual dispatch
matrix and skip rules.

- **Draw first for**: software architecture and module wiring, infra/DevOps topology and trust
  planes, `tofu`/K8s/Nix diffs, OWS workflow schemas (`metadata.org`, floors, gates, escalations),
  design proposals and decision trees, and multi-file PR or wave diffs.
- **Skip for**: simple factual answers, single-file typo fixes, short commands, or turns where
  `/organization:visual-mode off` (or `visual_mode: off` in `.agents/atlas/config.yaml`) is set.

## Render a clickable `/tmp` view

```bash
python3 scripts/render_view.py --graph input.json --slug infra-diff
python3 scripts/render_view.py --ir merged-ir.json [--parent infra:host-01] [--backend d2|d2-clean|svg|mermaid] --slug infra-l1
python3 scripts/render_view.py --svg existing.svg --slug topology
python3 scripts/render_view.py --check-width --max-cols 68 < inline.txt
python3 scripts/atlas_ir.py --validate merged-ir.json --json
python3 scripts/atlas_build.py --workspace . [--baseline origin/main] [--render] [--backend d2]
python3 scripts/atlas_build.py --workspace . --export-docs docs/diagrams [--name atlas] [--overwrite]
python3 scripts/atlas_build.py --workspace . [--baseline origin/main] --pr-summary
python3 scripts/pr_summary.py --ir merged-ir.json --max-nodes 12
```

Built-in adapters project **OWS** (`ows`), **Infra** (`infra`), **Software Engineering** (`swe`
via `docs/components/*.md`, language manifests, `codebase-memory-mcp` exports, and git diff
API/test checks), and **Design** (`design` via `architect` work packages, spec blocks, ADRs, and
hinge-decision blast radius). Optional local (`llm-wiki`, `repo-adrs`, `ows-reflections`) and
allowlisted HTTPS mesh (`scripts/mesh_memory.py`) `MemoryProvider` plugins degrade fail-open.

`render_view.py` uses Python stdlib only, strips unsafe SVG elements and handlers, makes zero
network requests, writes mode `0600` files inside a randomized per-repo/branch `0700` directory,
and prints the `file://` URI on stdout.

## Export diagrams to docs (`--export-docs`)

`atlas_build.py --export-docs [DIR] [--name SLUG] [--overwrite]` exports Canonical Atlas Graph IR v1
into `docs/diagrams/`:

- `docs/diagrams/_generated/<slug>.d2`: generated source refreshed automatically on export.
- `docs/diagrams/<slug>.d2`: human-curated entry file importing `...@_generated/<slug>.d2`. Created
  only when absent (or with `--overwrite`), preserving human notes and manual edits.

## Canonical Graph IR, Adapters, and MemoryProvider

Read [references/ir-contract.md](references/ir-contract.md) for the full schema
(`schemas/atlas-ir.schema.json`), canonical URI rules, 4 swappable overlays (`diff`, `live`,
`risk`, `memory`), `scripts/adapter_protocol.py`, and fail-open `scripts/memory_protocol.py`.

## Local repo layout (`.agents/atlas/`)

Per-repository Atlas state lives under `.agents/atlas/`. Read
[references/config.md](references/config.md) for schemas and defaults:

- `.agents/atlas/config.yaml` (`.json` fallback): optional mode, column cap, and adapter settings.
- `.agents/atlas/topology.json`: curated Fireworks JSON topology for infra repositories.
- `.agents/atlas/feedback.jsonl`: append-only node review pins (gitignored by default).

## Guardrails

- **Picture replaces prose**: never write a paragraph that restates boxes and arrows already shown.
- **Grounded only**: every node and edge must trace to a real file, manifest, workflow task, ADR,
  or diff. Label unapproved items `proposed`.
- **No wide terminal code**: never paste a wide `flowchart LR` or raw multi-screen Mermaid block
  into terminal chat.
- **Always inspect rendered figures**: before presenting or embedding any rendered SVG/HTML
  diagram, rasterize the SVG to PNG (`rsvg-convert` or `nix run nixpkgs#librsvg`) and inspect the
  PNG with the host's image reader. Check for arrow-through-text overlaps, container-header
  collisions, avoidable edge crossings, and missing key hosts; wrap edge labels to 2 short lines
  (<=30 chars/line) and iterate until clean.
- **Read-only**: rendering a view never mutates repository files, signs a gate, or approves a PR.
