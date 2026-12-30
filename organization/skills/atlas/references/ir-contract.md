# Atlas Graph IR, Adapter, and MemoryProvider Contracts

Canonical data model and extension boundaries shared across all Atlas domains (OWS workflows,
infrastructure, software engineering, structural design, and future workflows).

## Canonical Graph IR v1 (`schemas/atlas-ir.schema.json`)

Every adapter projects its domain truth into the same schema (`schema_version: 1`) validated by
`scripts/atlas_ir.py`:

- **Canonical URIs**: every node, decision, and memory entry uses a typed URI so multiple adapters
  stitch edges across domains automatically (`ows:<wf>/<task>`, `infra:<node>`, `swe:<comp>`,
  `design:<pkg>/<item>`, `adr:<slug>`, `mem:<provider>/<id>`). Unsafe schemes (`javascript:`,
  `data:`, `file:`) are rejected.
- **Hierarchy (L0-L3)**: nodes carry `layer` (`0..3`) and optional `parent` container URI. Parent
  containment must be acyclic.
- **Four swappable overlays**:
  - `diff`: `added | modified | removed | replaced | api-changed | stale | unchanged`
  - `live`: `idle | queued | running | waiting-gate | done | blocked | failed | escalated`, optional cost/metric
  - `risk`: `T0..T3`, `floor`, `hard_stop`, `findings`
  - `memory`: linked memory count, `conflict`, `stale`, `refs`
- **Provenance and safety**: every provenance path must be repo-relative (no leading `/` or `..`).
  Credential-shaped strings fail validation; `scrub_secrets()` redacts outbound LLM context.

## Adapter protocol (`scripts/adapter_protocol.py`)

An adapter is either a Python `AtlasAdapter` class or an external executable speaking JSON over
stdin/stdout (`discover`, `project`, `slice`):

1. `discover(workspace, config)` -> `{available, reason, sources}`
2. `project(workspace, baseline, config)` -> Atlas IR fragment (`nodes`, `edges`, `decisions`, `warnings`)
3. `slice(workspace, node_id, config)` -> bounded, secret-scrubbed context slice for one clicked node

`AdapterRegistry` isolates failures: one crashed or timed-out adapter emits a structured warning
and never blocks other adapters from rendering.

## MemoryProvider protocol (`scripts/memory_protocol.py`)

Optional local or networked memory stores implement `probe`, `query`, and `draft_promote`:

- **Fail-open**: `MemoryHub` enforces a short timeout (default `500 ms`). Unreachable or failing
  providers degrade cleanly to `status: "offline"` without blocking graph rendering.
- **Explicit network allowlist**: providers with `locality == "network"` must use `https://` and
  match `memory.allowed_endpoints` in `.agents/atlas/config.yaml`; all others are denied before any
  network call.
- **Truth vs. Memory separation**: every memory item carries `source_kind: "memory"` and
  `fence_memory_context()` wraps recalled items as untrusted non-authoritative context so stale
  memory never overrides live repository truth.
- **Staged write-back only**: `draft_promote()` produces a reviewable draft (ADR or wiki note); it
  never mutates repository or remote memory stores silently.
