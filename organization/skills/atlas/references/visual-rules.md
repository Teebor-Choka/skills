# Visual-first output rules

Standards for turning high-volume architectural, infrastructure, engineering, and OWS workflow
changes into schematics a human can scan in seconds.

## Topic-to-visual dispatch

| Topic / trigger                            | Preferred visual                              | What must be explicit                                                   |
| :----------------------------------------- | :-------------------------------------------- | :---------------------------------------------------------------------- |
| SW architecture, crates/modules, wiring    | Layered boxes or call-flow graph              | Direction of dependency, public API boundary, I/O                       |
| Infra & DevOps (`tf/`, `k8s/`, `nix/`)     | Layered topology (L0 context -> L2 workloads) | Trust/network boundaries, ports, `+`/`~`/`-`/replace tags               |
| OWS workflows (`.agents/workflows/*.yaml`) | Task & gate flow                              | Non-skippable floors, task buckets (`pick`/`irreversible`), escalations |
| Design options, plans, reports, ADRs       | Decision DAG + small matrix (<=6 rows)        | Hinge decision first, downstream impact, rejected options as footnotes  |
| Multi-file PR or multi-agent wave diff     | Impacted-component diff map                   | Change kind per box (`api`, `edge`, `internal`, `risk`, `stale`)        |

## Terminal width and node caps

1. **Inline terminal box diagrams**:
   - Maximum line width: **68 columns** (fits split panes, tmux, and Ghostty windows without wrap).
   - Maximum boxes: **8 nodes** (1 abstraction level).
   - Prefer vertical top-to-bottom layout (`│`, `▼`, `┌─┐`) over wide left-to-right chains.
   - Verify width with `scripts/render_view.py --check-width --max-cols 68` when uncertain.
2. **Offline `/tmp` HTML (randomized per repo and branch)**:
   - Use whenever the picture needs more than 8 boxes, side-by-side containers, or >68 columns.
   - Defaults to D2 (`--backend d2`, `--layout elk --sketch`) for rich multi-board views and dark mode,
     falling back to sanitized legacy SVG if `d2` is unavailable.
   - `scripts/render_view.py` creates a fresh private `0700` directory scoped to the current repo
     and branch (`atlas-<repo>-<branch>-<rand>/` under `$TMPDIR` or `/tmp`) so concurrent repos
     and branches never collide.
   - Emit a 3-line summary in terminal chat plus the clickable `file://` link.
   - Reuse `fireworks-tech-graph` (`fireworks.py render` + `export-html`) when an editable
     Fireworks JSON (`topology.json`) already exists.
3. **Architecture references & Markdown docs**:
   - Prefer **D2** (`--layout elk`, resolved from `PATH` or `nix run nixpkgs#d2 --`) compiled to
     sanitized SVG/PNG for multi-cluster topologies, layered systems, and dense sequence flows
     where Mermaid routes labels across arrows. Keep Mermaid only for small GitHub-native diagrams.
   - Always rasterize rendered SVGs to PNG (`rsvg-convert` or `nix run nixpkgs#librsvg`) and
     inspect the PNG with the host's image reader before sharing or embedding: verify zero
     arrow-through-text overlaps, zero container-title collisions (use `label.near: outside-top-left`
     when multiple vertical edges enter a container), concise 2-line edge labels (<=30 chars/line),
     and every required host or trust boundary present.

## Modes (`/organization:visual-mode`)

| Mode             | Behavior                                                                                    |
| :--------------- | :------------------------------------------------------------------------------------------ |
| `auto` (default) | Visual-first on all qualifying topics; silent on trivial Q&A, typos, and 1-line commands.   |
| `strict`         | Every technical explanation or change summary leads with a diagram (inline or `/tmp` HTML). |
| `off`            | Disable automatic diagrams for the session; draw only when explicitly asked.                |

## Skip list (never draw decorative boxes)

Skip diagrams for:

- Single-line commands, git status checks, or version lookups.
- Typo fixes, formatting-only commits, or single-function local edits with no boundary change.
- Short factual answers under three sentences with no relationships or state transitions.

## Grounding and honesty

- Every box and arrow traces to a real file, diff hunk, manifest, ADR, or OWS task.
- Mark proposed changes as `proposed` and inferred edges as `inferred`.
- Do not repeat the diagram's contents in a follow-up paragraph; put only deltas, risks, and open
  questions below the picture.
