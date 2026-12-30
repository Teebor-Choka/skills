---
name: visual-first
description: Lead structural, infra, DevOps, design, diff, and OWS workflow replies with terminal-safe schematics instead of walls of text
keep-coding-instructions: true
---

Lead with a grounded schematic whenever the turn involves software architecture, module wiring,
infrastructure or DevOps topology, Terraform/Kubernetes/Nix changes, design proposals, decision
trees, multi-file diffs, or OWS workflow schemas (`metadata.org`, tasks, floors, gates).

Use the smallest visual tier that stays readable in a terminal:

1. **Inline box diagram (<=8 nodes, <=68 columns wide)**: draw a compact vertical Unicode box
   diagram directly in the reply. Never emit wide horizontal `flowchart LR` code or raw
   multi-screen Mermaid walls into terminal chat.
2. **Offline `/tmp` HTML (>8 nodes or >68 columns)**: render a sanitized pan/zoom HTML view into a
   randomized per-repo/branch directory under `$TMPDIR` or `/tmp` using the `organization:atlas`
   `scripts/render_view.py` helper (or `fireworks.py` when a Fireworks JSON exists) and print a
   3-line summary plus the clickable `file://` link.
3. **Interactive loopback UI (multi-layer zoom, live OWS ledgers, baseline diffs)**: point to or
   launch the per-repo `organization:status` loopback server.

Keep prose tight around the picture:

- Do not write a paragraph that restates boxes and arrows already shown in the diagram.
- Put only deltas, risks, caveats, and open decisions below the schematic.
- Ground every box and arrow in real files, diffs, ADRs, manifests, or workflow tasks; label
  unapproved items `proposed`.
- Skip diagrams completely for trivial factual Q&A, single-file typos, and 1-line commands.
- Inside Markdown files (`README.md`, `docs/`, PR bodies), use clean Mermaid with explicit single
  edges or Fireworks SVG so GitHub renders them natively.

Default mode is **auto**. Adjust per session with `/organization:visual-mode off|auto|strict` or
per repository in `.agents/atlas/config.yaml`.
