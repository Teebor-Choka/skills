# Decision log: D2 Visualization Skill and Docs/Atlas Integration

The anti-re-litigation record. Every load-bearing decision uses MADR fields (Decision, Status, Why, Grounding, Consequences, Confirmation).

## Verified facts

| Fact                                                                                                                            | How verified                                                                  | Consequence                                                                         |
| ------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `organization` plugin (including `atlas`) already lives in public `Teebor-Choka/skills`                                         | `.claude-plugin/marketplace.json` L157-164; `skills-private/README.md` L21-24 | No cross-repo split; all 3 plugins share one repo and CI pipeline                   |
| `pkgs.d2` v0.7.1 is natively cached in `nixpkgs` (`nixos-unstable`, 19.5 MiB Go binary)                                         | Live `nix run nixpkgs#d2 -- --version` on `aarch64-darwin`                    | Single static binary, zero headless browser, hermetic `nix flake check`             |
| `d2 v0.7.1` has no CLI flag blocking remote `icon: https://...` URLs                                                            | Live inspection of `d2 --help`                                                | Pre-compile static scanner in `d2_cli.py` must inspect `.d2` + `@import` graph      |
| Existing `atlas/scripts/render_view.py` strips `@font-face` WOFF data URIs and omits `font-src data:;` in CSP                   | Direct read of `render_view.py` L36-42, L116, L370                            | `d2_viewer.py` must narrowly allow font/image `data:` URIs and update CSP           |
| `d2 --dark-theme` is overridden by explicit inline `style.fill` hex colors                                                      | `d2 v0.7.1 --help` citing `terrastruct/d2#831`                                | Generated D2 styles overlays via stroke/dash/badges instead of light-only hex fills |
| `d2 v0.7.1` supports `--salt`, `--omit-version`, `--no-xml-tag`, `--bundle`, `--timeout`, `--target`, `validate`, `fmt --check` | Live `d2 --help` and compilation of 3 diagrams                                | Deterministic multi-diagram HTML embedding and bounded CI compilation work natively |

## Decisions

### D1: Choose D2 over Excalidraw and LikeC4 as the primary diagram backend

- **Decision:** Use D2 (`pkgs.d2`) with `--layout elk --sketch` as the default diagram engine across standalone authoring, `design:project-docs`, and `organization:atlas` HTML views; keep `d2-clean`, `mermaid`, and Atlas `svg` configurable.
- **Status:** Accepted
- **Why:** D2 provides real hierarchical auto-layout (built-in ELK), multi-diagram-type coverage (containers, sequence, SQL/ER, UML class, grids, layers/scenarios/steps), hand-drawn sketch aesthetics via `--sketch`, clean text diffs, and a single Nix-cached Go binary with no headless browser.
- **Grounding:** Side-by-side HTML evaluation of 3 live diagrams from `~/.config/nix` rendered with `d2 v0.7.1` vs `mermaid@11`; user confirmed `d2` (`sketch` + `elk`) default after viewing.
- **Consequences:** Good: clean readable diffs, fast local offline compilation (~0.5 s/diagram), zero Chromium dependency. Bad: no freeform GUI drag-and-drop canvas; GitHub Markdown does not render raw `.d2` files inline.
- **Confirmation:** `test_d2_cli.py`, `test_render_docs.py`, and `test_render_view.py` verify default flags (`--layout elk --sketch`) and configurable overrides (`d2-clean`, `mermaid`, `svg`).

### D2: New public plugin `visualization` at `engineering/tools/visualization` owning the shared D2 engine

- **Decision:** Create a new public plugin `visualization` at `engineering/tools/visualization` in `Teebor-Choka/skills` containing the `d2` skill and canonical Python modules (`d2_cli.py`, `d2_viewer.py`, `d2_tool.py`), consumed by `design:project-docs` and `organization:atlas`.
- **Status:** Accepted
- **Why:** Matches repo taxonomy (`engineering/tools/security/yubikey`), leaves room for a sibling `mermaid` skill later, and centralizes security-critical icon scanning and SVG sanitization in one place instead of three drifting copies.
- **Grounding:** `AGENTS.md` layout rules; user explicitly requested `tools/visualization/d2` with room for `mermaid`; Candidate A vs B screening in proposal section 4.
- **Consequences:** Good: single security boundary and single test surface for D2 compilation/sanitization. Bad: downstream repos that copy `project-docs/scripts/` into `ci/` must bundle `d2_cli.py` and `d2_viewer.py` (mitigated by `install_hook.sh` and a `flake.nix` byte-sync check).
- **Confirmation:** `check-marketplace.py`, `validate-skills.py`, `nix flake check` (`plugins-normalize`, `tests`, `organization-tests`, and byte-sync check).

### D3: Source-only `.d2` in Git under `docs/diagrams/<name>.d2` and gitignored `docs/generated/`

- **Decision:** Commit only `.d2` source files under `docs/diagrams/<name>.d2` (configurable) referenced from `docs/overview.md`, `docs/spec.md`, `docs/process.md`, and component pages. Gitignore `docs/generated/` (HTML and compiled SVGs). Release `design` plugin as breaking v7.0.0 with no backward-compatibility shim for committed `docs/generated/*`.
- **Status:** Accepted
- **Why:** Eliminates noisy SVG/HTML merge conflicts in Git, unifies `project-docs` and `atlas` on one `docs/diagrams/` layout, and removes `render_docs.py`'s CDN Mermaid dependency so local `docs/generated/index.html` works 100% offline.
- **Grounding:** User confirmed source-only `.d2`, gitignored `docs/generated/`, `pre-commit` local refresh, and clean breaking v7.0.0 switch (no backward compatibility required).
- **Consequences:** Good: clean source-only diffs, offline HTML docs, zero CDN dependency. Bad: existing v6.x `project-docs` repos must migrate on upgrade (`git rm -r --cached docs/generated`, add `docs/generated/` to `.gitignore`, convert or opt into `docs.diagrams.format: mermaid`); GitHub PR web view shows `.d2` text rather than rendered images.
- **Confirmation:** `validate_docs.py` rules `generated-not-gitignored`, `generated-tracked`, `missing-diagram-ref`; `test_validate_docs.py` and `test_render_docs.py`.

### D4: Pre-compile recursive `@import` and remote-icon static scanner (`AV-1`)

- **Decision:** Before invoking `d2`, `d2_cli.py` recursively parses local `@import` directives, rejects absolute paths, `..` traversal, symlink escapes outside the workspace root, and import cycles, and rejects any `icon:` URL with `http://`, `https://`, or `ftp://` unless `--allow-remote-icons` is explicitly set.
- **Status:** Accepted
- **Why:** `d2 v0.7.1` has no CLI flag disabling remote icon fetches; without pre-compile scanning, a diagram or imported fragment can make hidden network requests or leak local files outside the repo.
- **Grounding:** Live inspection of `d2 v0.7.1 --help`; adversarial finding `AV-1`.
- **Consequences:** Good: enforceable zero-network compile guarantee and workspace path confinement. Bad: static parser must stay conservative on D2 string/comment syntax (false positives can be overridden only with explicit `--allow-remote-icons` for icons; path traversal is never overridable).
- **Confirmation:** Adversarial tests in `test_d2_cli.py` injecting direct and transitive remote icons, `../` traversal, symlink escapes, and cyclic `@import`.

### D5: D2-aware SVG sanitizer and strict offline CSP (`AV-3`)

- **Decision:** `d2_viewer.py` allows embedded `@font-face` `url("data:application/font-woff...")` and `url("data:font/...")`, `image` with `data:image/(png|jpeg|webp|svg+xml);base64,...`, and `a` with allowlisted schemes (`https://`, `http://`, `#`, safe repo-relative paths, forced `rel="noopener noreferrer"`), while stripping `<script>`, `on*`, `<foreignObject>`, external CSS `url()`, and `javascript:`/`file:`/`data:text/html`. HTML CSP is `default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;`.
- **Status:** Accepted
- **Why:** Current Atlas `render_view.py` strips D2's embedded WOFF fonts and blocks them via CSP, breaking `--sketch` typography, clickable links, and bundled icons. Stripping `<foreignObject>` prevents raw HTML/XSS injection via D2 Markdown blocks.
- **Grounding:** Direct read of `render_view.py` L36-42, L116, L370; live inspection of `d2 v0.7.1` SVG output; adversarial finding `AV-3`.
- **Consequences:** Good: full sketch fonts, local icons, and clickable links work offline with strict XSS protection. Bad: D2 `|md ... |` blocks relying on `<foreignObject>` are stripped in v1 (documented as known debt in proposal section 7).
- **Confirmation:** Positive and adversarial tests in `test_d2_viewer.py` covering sketch font retention, icon retention, safe links, `<foreignObject>` stripping, `javascript:` URI stripping, and external CSS URL stripping.

### D6: Atlas `@import` generated-vs-curated split for repo `.d2` exports

- **Decision:** `organization:atlas` writes refreshed IR projections to `docs/diagrams/_generated/<name>.d2` and creates `docs/diagrams/<name>.d2` importing `...@_generated/<name>.d2` only when absent (or with explicit `--overwrite`).
- **Status:** Accepted
- **Why:** Lets live code/infra truth regenerate cleanly on every Atlas run without clobbering human layout hints (`grid-rows`, `near`), custom styles, icons, or explanatory notes.
- **Grounding:** User selected Q5=A; D2 native `@import` spread syntax avoids fragile AST merging.
- **Consequences:** Good: zero lost human layout work and clean separation of generated vs curated lines. Bad: if an IR node URI is renamed, an overlay referencing the old ID in the curated file produces a clear `d2 validate` or extra-node signal rather than auto-renaming.
- **Confirmation:** `test_ir_to_d2.py` verifying regeneration updates `_generated/<name>.d2` while leaving curated `<name>.d2` byte-identical unless `--overwrite` is passed.

### D7: CLI discovery chain (`PATH` -> `nix run nixpkgs#d2` -> explicit degradation) (`AV-4`)

- **Decision:** Resolve `d2` via (1) `d2` on `PATH`, (2) `nix run nixpkgs#d2 --` (disabled when `D2_NO_NIX=1`), (3) structured `D2Unavailable` result. Behavior on `D2Unavailable`: standalone `d2_tool.py` writes `.d2` and reports explicit skip warning; `project-docs` `pre-commit` validates non-D2 rules, warns, and skips local render; `project-docs` `pre-push`/CI/`--check` exits non-zero; `atlas` `/tmp` HTML falls back to legacy SVG with explicit stderr warning.
- **Status:** Accepted
- **Why:** Keeps the public skill portable across Nix and non-Nix hosts while forbidding silent passes in CI or unannounced degraded renders.
- **Grounding:** User selected Q2=A; adversarial finding `AV-4`.
- **Consequences:** Good: never crashes interactive sessions and never silently passes CI without running `d2`. Bad: cold Nix fallback incurs one-time ~19.5 MiB fetch unless `d2` is pre-installed or `D2_NO_NIX=1` is set.
- **Confirmation:** Stubbed `PATH` / no-`nix` tests across `test_d2_cli.py`, `test_render_docs.py`, and `test_render_view.py`.

### D8: Incremental hash-cached local rendering in `pre-commit` (`AV-5`)

- **Decision:** `render_docs.py` stores per-diagram transitive content hashes (root `.d2` + all local `@import` targets + render config) in gitignored `docs/generated/.render-cache.json` so `pre-commit` only recompiles changed diagrams.
- **Status:** Accepted
- **Why:** Keeps local `pre-commit` sub-second on typical commits even in repositories with dozens of `.d2` diagrams.
- **Grounding:** Adversarial finding `AV-5`; measured ~0.5-0.6 s per ELK diagram.
- **Consequences:** Good: fast commits, low hook-bypass friction. Bad: small cache-invalidation surface (mitigated by hashing transitive `@import` closure + D2 version + render flags, and `--no-cache` in `--check` / CI).
- **Confirmation:** `test_render_docs.py` verifying cache hit skips recompile and editing an `@import`ed file invalidates cache.

### D9: `project-docs --pr-summary` emits source-only `.d2` links and fenced blocks

- **Decision:** Update `render_docs.py --pr-summary` so it lists changed `docs/diagrams/*.d2` (and `docs/**/*.md` Mermaid blocks when `format: mermaid`) with commit-pinned GitHub blob links to the committed source files and bounded fenced ` ```d2 ` blocks, removing the broken link to gitignored `docs/generated/architecture.md`.
- **Status:** Accepted
- **Why:** Linking a gitignored file on GitHub produces a guaranteed 404 on every PR.
- **Grounding:** Grounded in `render_docs.py` L567-601; closes ramble open item #1.
- **Consequences:** Good: every PR summary link resolves on GitHub; diff reviewers see the exact `.d2` delta. Bad: GitHub renders `.d2` as code text rather than an SVG in PR comments.
- **Confirmation:** `test_render_docs.py` asserting `--pr-summary` contains no `docs/generated/` URL and links committed `docs/diagrams/*.d2` at HEAD SHA.

## Considered and set aside (do not re-propose without new information)

| Option                                                    | Why set aside                                                                                                  |
| --------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Excalidraw (`@excalidraw/cli` + Chromium)                 | No native hierarchical auto-layout; requires Node 22 + headless Chromium; absent from `nixpkgs`                |
| LikeC4                                                    | Narrower diagram types (no ER/UML/general state); Node runtime; not confirmed in `nixpkgs`                     |
| Draw.io (`pkgs.drawio`)                                   | Unfree Electron app; XML hostile to Git diffs and agent authoring                                              |
| Per-plugin duplicated D2 runners/sanitizers (Candidate B) | Triplicates security-critical SVG sanitization and remote-icon scanning across 3 plugins                       |
| Inline fenced ` ```d2 ` inside `overview.md` / `spec.md`  | Incompatible with Atlas's D2 `@import` generated-vs-curated split                                              |
| Committed `.svg` / `docs/generated/*` in Git              | Noisy diffs and parallel-PR merge conflicts; user chose source-only `.d2` + gitignored renders                 |
| Backward-compatibility shim for v6.x `project-docs` repos | User explicitly chose clean breaking v7.0.0 switch with major version bump                                     |
| Allowing `<foreignObject>` in v1 SVG sanitizer            | High XSS surface from embedded HTML in offline views; deferred until a dedicated safe HTML sanitizer is needed |

## Open items

The spec is structurally complete, NOT finalized until these close:

- **OI-1 (Pilot ELK latency benchmark):** Measure `d2 v0.7.1 --layout elk --sketch --bundle` on 50-node and 100-node Atlas IR graphs. _Close condition:_ recorded timings in Block 1/5 test report confirm <3 s for 50 nodes and <30 s timeout headroom for 100 nodes (or adjust timeout/default).
- **OI-2 (Multi-board `d2 v0.7.1` directory output fixture):** Verify exact file layout emitted by `d2 v0.7.1` for combined `layers` + `scenarios` + `steps`. _Close condition:_ Block 1 live fixture test passes against `pkgs.d2` v0.7.1 and locks `board-bundle.schema.json`.
- **OI-3 (Default dark-theme ID pairing):** Confirm default light/dark theme ID pair (`theme=0` + `dark-theme=200` vs `201`) against `d2 themes` visual output. _Close condition:_ locked in Block 0 `contracts.md` before Wave 1 starts.
