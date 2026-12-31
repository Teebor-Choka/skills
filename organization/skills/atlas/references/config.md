# Local repository configuration (`.agents/atlas/`)

Every repository that uses Atlas keeps its local configuration, topology source, and review pins
under `.agents/atlas/`. All files are optional; absent files fall back to defaults.

## `.agents/atlas/config.yaml` (or `config.json`)

Human-edited configuration uses YAML (`config.yaml`), with `config.json` supported as a
zero-dependency fallback when PyYAML is absent. When both exist, `config.yaml` wins.

```yaml
# Visual-first modifier settings
visual_mode: auto # auto | strict | off
max_inline_cols: 68 # terminal wrap guard for inline box diagrams
max_inline_nodes: 8 # escalate to /tmp HTML above this count
tmp_dir: auto # auto = randomized per-repo/branch dir in $TMPDIR or /tmp; or explicit path

# Offline HTML view backend and D2 compiler options
html_backend: d2 # d2 (sketch elk default) | d2-clean | svg | mermaid
d2_layout: elk # elk | dagre
d2_sketch: true
docs_dir: docs/diagrams # target directory for atlas_build.py --export-docs

# Reserved for Atlas Graph IR and loopback lenses (Phases 2-6)
adapters:
  ows: auto
  infra: auto
  swe: auto
  design: auto

memory:
  timeout_ms: 500
  allowed_endpoints: [] # explicit https:// allowlist for network MemoryProviders
  providers: []

llm:
  driver: local-cli # local-cli | llm-gateway
  fast_tier: light
  deep_tier: reasoning
```

Environment overrides:

- `ATLAS_VISUAL_MODE=off|auto|strict`: overrides `visual_mode` for one shell or session.
- `ATLAS_HTML_BACKEND=d2|d2-clean|svg|mermaid`: overrides `html_backend` without editing config files.

## `.agents/atlas/topology.json`

Curated Fireworks Tech Graph JSON (`schema_version: 1`) for infrastructure and DevOps repositories.
Keep it in JSON because `fireworks.py` natively validates, renders, and updates it with
commit-pinned `source_refs` (`fireworks.py update --require-evidence`).

## `.agents/atlas/feedback.jsonl`

Append-only JSONL log of human review pins anchored to graph node IDs (`approve`, `flag`,
`question`, `promote-adr`, `promote-memory`). Treat this file as local session state (gitignore it
by default unless a team explicitly chooses to track review logs).
