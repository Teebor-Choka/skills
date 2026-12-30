# D2 Visualization Skill and Docs/Atlas Integration: proposal

## 1. Purpose and non-goals

Replace brittle Mermaid-only project diagrams and flat Atlas SVG layouts with a shared, Nix-native **D2** visualization engine inside public `Teebor-Choka/skills`. The system ships a standalone `visualization:d2` skill (`engineering/tools/visualization`) and wires **D2 (`--layout elk --sketch`)** as the default visual backend for both `design:project-docs` (v7.0.0) and `organization:atlas` HTML views, while keeping D2 clean (`--layout elk`), Mermaid, and Atlas legacy SVG configurable.

Three things this is explicitly **NOT**:

1. **Not a terminal diagram replacement:** terminal harnesses keep 68-column Unicode box art and compact inline Mermaid; D2 is strictly for committed repo `.d2` sources and HTML views.
2. **Not a Tier 3 (`organization:status`) UI rewrite:** the loopback live status site is untouched.
3. **Not a personal Nix fleet change or sibling Mermaid skill:** adding `pkgs.d2` to `~/.config/nix` and authoring a standalone `visualization:mermaid` skill are explicitly out of scope.

## 2. Where this plugs in today

All three affected plugins live in one repository, `Teebor-Choka/skills` (`origin/main`, marketplace `kauki-skills` v9.1.0):

- `engineering/tools/` holds standalone tool plugins (`code-graph`, `git`, `ows`, `nix`, `security/yubikey`). The new `visualization` plugin plugs in at `engineering/tools/visualization`.
- `engineering/design` (v6.1.0) ships `project-docs`, whose `validate_docs.py`, `render_docs.py`, and `install_hook.sh` currently enforce inline ` ```mermaid ` blocks and committed `docs/generated/{architecture.md,index.html}` (rendering Mermaid from `cdn.jsdelivr.net`).
- `organization` (v8.6.2) ships `atlas`, whose `atlas_build.py` and `render_view.py` project Canonical Atlas Graph IR v1 into flat layered SVG wrapped in a zero-network `/tmp` pan/zoom HTML file.
- `flake.nix` pins `pkgs.python313` and runs `skills-validate`, `marketplace-json`, `organization-tests`, and auto-discovered `tests/` under `nix flake check`.

## 3. Requirements (fixed constraints)

Written in EARS + RFC 2119 form (every MUST maps to a positive verification test; every MUST NOT maps to an adversarial test):

- **REQ-1 (Plugin taxonomy):** The system MUST ship a public `visualization` plugin at `engineering/tools/visualization` in `Teebor-Choka/skills` containing the standalone `d2` skill, registered in `.claude-plugin/marketplace.json` and `README.md`, structured so a future `mermaid` skill can be added beside `d2` without restructuring the plugin. It MUST NOT name skills from any external repository.
- **REQ-2 (Full local D2 language):** When invoked standalone or as a backend, `visualization:d2` MUST support D2's local feature set across diagram types (nested containers, sequence, SQL/ER tables, UML classes, grids, `layers`/`scenarios`/`steps`, tooltips, clickable links, themes, local icons, `@import`/vars/classes).
- **REQ-3 (Default style and configurables):** The system MUST default to **D2 (`--layout elk --sketch`)** with automatic dark-theme pairing across standalone `visualization:d2`, `design:project-docs`, and `organization:atlas` HTML views, and MUST allow configuring `d2-clean` (`--layout elk`, no `--sketch`), `mermaid`, and (in `atlas`) legacy `svg`.
- **REQ-4 (Terminal and Tier 3 invariance):** While rendering in terminal chat or serving `organization:status`, `organization:atlas` MUST NOT replace <=68-column inline Unicode box diagrams or modify `organization:status`.
- **REQ-5 (Source-only repository artifacts):** When writing repository documentation diagrams, `design:project-docs` and `organization:atlas` MUST commit only `.d2` source files under `docs/diagrams/<name>.d2` (path configurable) and MUST NOT require or commit generated `.svg`, `.png`, or `docs/generated/*` HTML files in Git.
- **REQ-6 (Atlas `@import` human-edit preservation):** When `organization:atlas` refreshes a repository diagram from live Atlas Graph IR, it MUST write generated truth to `docs/diagrams/_generated/<name>.d2` and MUST NOT overwrite an existing human-curated `docs/diagrams/<name>.d2` that imports it (unless an explicit `--overwrite` flag is passed).
- **REQ-7 (Sanitized zero-network offline HTML):** When rendering `.d2` to HTML (for standalone views, Atlas `/tmp` views, or `project-docs` `docs/generated/index.html`), the viewer MUST embed bundled, sanitized SVGs inside a zero-network pan/zoom HTML page with CSP allowing only inline style/script and `data:` images/fonts, supporting multi-board (`layers`/`scenarios`/`steps`) navigation, light/dark toggle, safe clickable links, and copy/download of `.d2` source. It MUST NOT emit `<script>` inside SVG, `on*` event handlers, `<foreignObject>`, external CSS/image fetches, or `javascript:`/`file:`/`data:text/html` URIs.
- **REQ-8 (CLI resolution and explicit degradation):** When invoking `d2`, the resolver MUST probe (1) `d2` on `PATH`, then (2) `nix run nixpkgs#d2 --` when `nix` is installed; if neither is available, it MUST still emit the `.d2` source and report an explicit structured `skipped-no-d2` warning/status (or exit non-zero in strict CI validation mode), and MUST NOT silently fake a render or pass a compile gate without running `d2`.
- **REQ-9 (Offline icons and verification gate):** By default, the pre-compile scanner MUST reject remote `icon:` URLs (`http://`, `https://`, `ftp://`) across the target `.d2` file and its local `@import` graph unless `--allow-remote-icons` is explicitly passed, and the authoring/validation pipeline MUST run `d2 validate`, `d2 fmt --check`, SVG compilation, and (in authoring workflows) visual inspection with explicit skip reporting when no image viewer is present.
- **REQ-10 (`project-docs` v7.0.0 hooks and gitignored renders):** In `design:project-docs` (breaking v7.0.0), `docs/generated/` MUST be gitignored; `pre-commit` MUST run `validate_docs.py` (including `.d2` validation and format checks) and refresh local gitignored `docs/generated/` renders when `d2` is available (warning and skipping render if absent); `pre-push`, CI, and `nix flake check` MUST validate and test-compile `.d2` sources without checking committed byte-drift on `docs/generated/`.

## 4. Design

### Two structurally distinct candidates

**Candidate A (Shared Engine Plugin + Deterministic Vendor Sync):**
`engineering/tools/visualization/skills/d2/scripts/` owns two stdlib Python modules (`d2_cli.py` for binary resolution, static icon/import scanning, validation, formatting, compilation, and multi-board discovery; `d2_viewer.py` for D2-safe SVG sanitization and zero-network pan/zoom HTML assembly) plus a thin CLI (`d2_tool.py`). Both `design:project-docs` and `organization:atlas` call this shared engine. For downstream repos that copy `project-docs/scripts/` into `ci/` for standalone `nix flake check`, `install_hook.sh` and a `flake.nix` byte-sync test ensure the minimal `d2_cli.py`/`d2_viewer.py` copy (or sibling import) stays byte-identical to `visualization:d2`.

**Candidate B (Per-Plugin Embedded D2 Pipelines):**
`visualization:d2`, `design:project-docs`, and `organization:atlas` each embed their own `d2` subprocess runner, remote-icon regex check, SVG sanitizer, and HTML pan/zoom template so no plugin ever references another plugin's scripts.

**Structural red-flag screening:**

- Candidate B fails the security-boundary and duplication test: SVG sanitization (`@font-face` WOFF allowlist, `<foreignObject>` stripping, `<a href>` scheme filtering, CSP `font-src data:;`) and recursive `@import` remote-icon scanning are security-critical. Maintaining three independent copies guarantees drift and vulnerabilities.
- Candidate A hides all D2 complexity behind two small modules (`d2_cli.py`, `d2_viewer.py`) with a narrow CLI/Python interface, matching the repo's existing pattern where `organization` shares `ows` and `policy` validators checked byte-for-byte by `flake.nix` (`organization-tests` lines 358-361).

### Synthesized design (read in order; each step follows from the one before)

1. **Plugin boundary first (consequence of REQ-1 and Candidate A):** Create `engineering/tools/visualization` (`plugin.json` v0.1.0) with `skills/d2/`. Keep `visualization:d2` purely about D2 authoring, safety scanning, compilation, and offline HTML viewing; it knows nothing about `project-docs` frontmatter or Atlas Graph IR.
2. **Binary resolution and static safety gate (`d2_cli.py`, consequence of REQ-8 and REQ-9):** Because `d2 v0.7.1` has no `--no-remote-icons` flag (`research-notes.md`), `d2_cli.py` parses local `@import` paths (rejecting absolute paths, `..` traversal, and import cycles) and rejects any `icon:` referencing `http://`, `https://`, or `ftp://` before invoking `d2`. Binary lookup runs `shutil.which("d2")` -> `nix run nixpkgs#d2 --` (when `nix` is present and not disabled by `D2_NO_NIX=1`) -> structured `D2Unavailable` result. Every compile passes `--layout elk`, `--sketch` (unless `style="clean"`), `--bundle`, `--no-xml-tag`, `--omit-version`, `--salt <deterministic-hash>`, `--dark-theme <id>`, and `--timeout 30`.
3. **Multi-board compilation (`d2_cli.py`, consequence of REQ-2 and REQ-7):** Because `d2 v0.7.1` writes a directory of SVGs when a multi-board file is compiled with `--target='*'`, `d2_cli.py` compiles into a temp directory, discovers root plus every `layers`/`scenarios`/`steps` SVG in deterministic order, and returns a typed `BoardBundle` (`[{id, label, kind, svg_raw}]` + original `.d2` text). Single-board files produce a 1-entry bundle cleanly.
4. **D2-aware SVG sanitizer and offline pan/zoom viewer (`d2_viewer.py`, consequence of REQ-7 and the `render_view.py` seam finding):** `d2_viewer.py` extends Atlas's XML allowlist sanitization to:
   - permit `a` (only `https://`, `http://`, `#fragment`, or safe repo-relative paths; `rel="noopener noreferrer"` forced) and `image` (only `data:image/(png|jpeg|webp|svg+xml);base64,...`);
   - permit `@font-face` `url("data:application/font-woff...")` and `url("data:font/...")` in `<style>` while still rejecting `@import`, `expression()`, `javascript:`, and any non-`#` / non-allowlisted `url(...)`;
   - strip `<script>`, `on*` attributes, and `<foreignObject>`;
   - emit offline HTML with CSP `default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;`, pan/zoom stage, board switcher tabs (when >1 board), light/dark toggle (toggling both host CSS and D2 theme), and copy/download `.d2` source button.
5. **`design:project-docs` v7.0.0 integration (consequence of REQ-3, REQ-5, REQ-10):**
   - Policy key `docs.diagrams.format` in `.agents/policy.md` selects `d2-sketch` (default), `d2-clean`, or `mermaid`; `docs.diagrams.dir` defaults to `docs/diagrams`.
   - Mandatory docs (`overview.md`, `spec.md`, `process.md`, component pages) satisfy their diagram rule by linking at least one existing non-empty `.d2` file under `docs/diagrams/` (e.g., a Markdown link to `diagrams/context.d2`) when in D2 mode, or a non-empty ` ```mermaid ` fence when `docs.diagrams.format: mermaid`.
   - `validate_docs.py` verifies: (a) `.gitignore` ignores `docs/generated/` (new rule `generated-not-gitignored`), (b) every linked `.d2` file exists inside `docs/diagrams/` with no path traversal, passes remote-icon static scan, `d2 validate`, and `d2 fmt --check` (exiting 1 on failure; if `d2` is unavailable, emits an explicit `d2-unavailable` finding in strict/CI mode or warning in local non-strict mode, never a silent pass).
   - `render_docs.py` compiles all referenced `.d2` diagrams (plus the auto-generated component dependency graph emitted as `.d2`) using `d2_cli` + `d2_viewer` into gitignored offline `docs/generated/index.html` (zero CDN!) and `docs/generated/architecture.md` (with fenced ` ```d2 ` blocks). `--check` becomes a **validate + compile + staleness trigger** gate (no committed byte-diff on gitignored `docs/generated/`). `--pr-summary` outputs the list of changed `docs/diagrams/*.d2` files with repo-relative GitHub blob links and fenced ` ```d2 ` (or `mermaid` if configured) diff blocks, removing the broken link to gitignored `docs/generated/architecture.md`.
   - `install_hook.sh` wires `pre-commit` to validate staged docs AND refresh local gitignored `docs/generated/` when `d2` is available (warning and skipping render if absent); `pre-push` and the Nix flake snippet run `validate_docs.py` + `render_docs.py --check`.
6. **`organization:atlas` D2 backend and `@import` exporter (consequence of REQ-3, REQ-4, REQ-6, REQ-7):**
   - `scripts/ir_to_d2.py` projects validated Canonical Atlas Graph IR v1 into deterministic D2: `parent` containment maps to nested D2 containers, multi-layer drill-downs map to D2 `layers`, overlays (`diff`, `risk`, `live`, `memory`) map to semantic D2 `classes` using stroke/border/dash/badge tokens (never hardcoded light-only background hex fills that break `--dark-theme`), and provenance paths map to `tooltip` / repo-relative `link`.
   - Repo export (`atlas_build.py --export-docs [DIR]`) writes `docs/diagrams/_generated/<name>.d2` (always refreshed from IR) and creates `docs/diagrams/<name>.d2` containing `...@_generated/<name>.d2` plus an empty human-curation section **only if absent** (or when `--overwrite` is explicitly passed).
   - `render_view.py` and `atlas_build.py --render` default to `html_backend: d2` (`style: sketch`, `layout: elk`) via `visualization:d2`, configurable via `--backend d2|d2-clean|svg|mermaid` or `.agents/atlas/config.yaml`. If `d2` is unavailable at `/tmp` render time, `render_view.py` falls back cleanly to legacy `render_graph_svg` with an explicit stderr warning (`warning: d2 unavailable; fell back to legacy SVG`), never crashing a session. Terminal 68-col inline box checks (`--check-width`) and `organization:status` remain unchanged.

**Considered and set aside:**

- **Excalidraw (`@excalidraw/cli` + Chromium):** Rejected during ramble; lacks native hierarchical auto-layout, requires Node 22 + headless Chromium, and is not packaged in `nixpkgs`.
- **LikeC4:** Strong C4 drill-down and GUI snapshots, but narrower diagram-type coverage (no SQL/ER, UML class, general state/sequence) and Node runtime.
- **Inline fenced ` ```d2 ` blocks inside `overview.md`:** Clean single-file prose, but incompatible with D2's `@import` generated-vs-curated split for Atlas.
- **Committed `.svg` or `.excalidraw.svg` artifacts in Git:** Noisy diffs and merge conflicts across parallel PRs; user explicitly chose source-only `.d2` in Git with gitignored local renders.

## 5. Data model / history

- **Repository files (committed, source of truth):**
  - `docs/diagrams/<name>.d2`: human-authored or human-curated D2 source.
  - `docs/diagrams/_generated/<name>.d2`: Atlas-generated IR projection, imported via `...@_generated/<name>.d2`.
  - `.agents/policy.md` (`docs.diagrams.format: d2-sketch | d2-clean | mermaid`, `docs.diagrams.dir: docs/diagrams`).
  - `.agents/atlas/config.yaml` (`html_backend: d2 | d2-clean | svg | mermaid`, `d2_layout: elk | dagre`, `d2_sketch: true | false`, `docs_dir: docs/diagrams`).
- **Ephemeral / gitignored artifacts (never committed):**
  - `docs/generated/index.html`, `docs/generated/architecture.md`, `docs/generated/diagrams/*.svg` (gitignored).
  - `$TMPDIR/atlas-<repo>-<branch>-<rand>/<slug>-<sha8>.html` (mode `0600` in `0700` dir, unchanged Atlas security contract).
- **Schema contract (`engineering/tools/visualization/skills/d2/schemas/board-bundle.schema.json`):** JSON interchange between `d2_cli.py` and `d2_viewer.py` (`schema_version: 1`, `source_d2`, `style`, `layout`, `boards: [{id, label, kind, svg}]`).

## 6. Technology & licensing

| Technology                         | Role                                                                         | License  | Status                                                  |
| ---------------------------------- | ---------------------------------------------------------------------------- | -------- | ------------------------------------------------------- |
| D2 (`pkgs.d2` v0.7.1)              | Declarative diagram compiler (`elk`, `dagre`, `--sketch`, `validate`, `fmt`) | MPL-2.0  | Verified in `nixpkgs` (`nixos-unstable`, cached binary) |
| Python 3.13 stdlib                 | Skill scripts, static scanner, XML SVG sanitizer, HTML viewer, pytest suites | PSF-2.0  | Already pinned in `Teebor-Choka/skills/flake.nix`       |
| Nix (`nix run nixpkgs#d2`)         | Fallback runtime resolver & hermetic `nix flake check` sandbox               | LGPL-2.1 | Already required by repo `flake.nix`                    |
| Mermaid.js (configurable fallback) | Optional `docs.diagrams.format: mermaid` & compact terminal/PR diagrams      | MIT      | Already integrated in `project-docs` and `atlas`        |

## 7. Risks & technical debt

1. **Dark-theme contrast bug in D2 (`terrastruct/d2#831`):** Hardcoded `style.fill` hex values in `.d2` sources persist under `--dark-theme`. _Mitigation:_ `ir_to_d2.py` styles overlays with stroke color, border dash, and text badges rather than hardcoded light fills; `d2-language.md` documents the rule; adversarial test verifies no light-only hex fills in generated `.d2`.
2. **D2 `foreignObject` for Markdown/code nodes:** D2 renders `|md ... |` blocks via `<foreignObject>` inside SVG. Stripping `<foreignObject>` unconditionally protects against embedded HTML injection, at the cost of disabling raw HTML inside D2 Markdown blocks. _Debt taken knowingly:_ v1 strips `<foreignObject>` in `d2_viewer.py` (preferring strict offline XSS safety over Markdown-in-node HTML) and documents using plain multiline strings or `shape: code` / `sql_table` / `class`; revisit only with a dedicated safe HTML sanitizer if needed.
3. **Downstream `ci/` script vendoring:** Repos using `project-docs`'s Nix flake snippet copy `scripts/` into `ci/`. Adding `d2_cli.py` and `d2_viewer.py` increases the copied set from 3 files to 5. _Mitigation:_ `install_hook.sh` checks all 5 files are present together, and `flake.nix` runs a byte-identity check between `visualization/skills/d2/scripts/` and `project-docs/scripts/` (if vendored) so they cannot drift.
4. **First-time `nix run nixpkgs#d2` latency:** On a cold Nix store without `d2` on `PATH`, `nix run nixpkgs#d2` fetches ~19.5 MiB (~5-15 s) once. _Mitigation:_ `d2_cli.py` logs a one-line notice before falling back to `nix run`, enforces a wall-clock timeout, and lets CI/hooks disable Nix fallback with `D2_NO_NIX=1`.
5. **Large-graph ELK latency (unverified >50 nodes):** 16-node fleet compiled in 604 ms; 100+ node workspaces could approach multi-second pre-commit times. _Mitigation:_ `--timeout 30` cap, `pre-commit` only renders changed `.d2` files (or incremental hash cache inside `docs/generated/.cache.json`), and pilot eval benchmarks 50- and 100-node graphs.
6. **GitHub web rendering of `.d2`:** GitHub Markdown does not natively render `.d2` files inline. _Accepted trade-off:_ user chose source-only `.d2` in Git + gitignored offline HTML views (and `project-docs` / `atlas` keep Mermaid configurable where GitHub inline rendering is required).

## 8. Open items and follow-up

- **Sizing/validation the pilot must produce:**
  - Benchmark `d2 --layout elk --sketch --bundle` compile time on 50-node and 100-node Atlas IR graphs to validate the 30 s timeout and `pre-commit` latency budget (<3 s for typical repos).
  - Verify exact multi-board SVG directory layout emitted by `d2 v0.7.1` across nested `layers` + `scenarios` + `steps` combinations.
- **Out of scope but committed later (gated separately):**
  - Adding `pkgs.d2` to personal `~/.config/nix` fleet (`users/teebor/home.nix`).
  - Authoring a sibling `mermaid` skill under `engineering/tools/visualization/skills/mermaid`.
  - Optional safe-HTML allowlist for D2 `|md ... |` `<foreignObject>` blocks if real diagrams require rich Markdown inside nodes.

## 9. Rollout

- **Phase 0 (Contracts & Foundation):** Land Block 0 (`visualization` plugin manifest, CLI/JSON contracts, schemas). _Gate:_ schema validates and `check-marketplace.py` rules confirmed.
- **Phase 1 (Core D2 Engine):** Land Blocks 1 & 2 in parallel (`d2_cli.py`, `d2_viewer.py`), then Block 3 (`d2_tool.py`, `SKILL.md`, references). _Gate:_ all positive + adversarial pytest suites pass against real `pkgs.d2` AND stubbed missing-`d2` environments; `validate-skills.py` passes (<8 KB `SKILL.md`).
- **Phase 2 (Consumers in Parallel):** Land Block 4 (`design:project-docs` v7.0.0) and Block 5 (`organization:atlas` v8.7.0) in parallel. _Gate:_ both consumer pytest suites pass (including `@import` preservation, gitignored `docs/generated/`, `pre-commit` hook rehearsal, and Atlas SVG fallback).
- **Phase 3 (Registry & Repo CI Gate):** Land Block 6 (`.claude-plugin/marketplace.json` v9.2.0, `README.md`, `flake.nix` with `pkgs.d2`). _Gate:_ `nix flake check` passes green across all checks (`formatting`, `skills-validate`, `marketplace-json`, `plugins-normalize`, `shellcheck`, `organization-tests`, `tests`).

## 10. Validation pass (self-adversarial)

Attacked across all 8 dimensions from `references/adversarial-review.md` (domain: software + tooling/CI):

| ID   | Dimension              | Scenario                                                                                                                     | What breaks                                                                                                            | Severity | Disposition                                                                                                                                                                                                                                                     |
| ---- | ---------------------- | ---------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AV-1 | **Security & trust**   | A `.d2` file uses `...@../../../../etc/passwd` or an imported `.d2` hides `icon: https://attacker.example/track.svg`         | Local file disclosure or silent network exfiltration during compile                                                    | Blocker  | **Changed:** `d2_cli.py` recursively resolves `@import` paths before running `d2`, rejects absolute/`..`/symlink-escape paths and cycles, and scans every transitive file for remote `icon:` URLs (Block 1 adversarial test).                                   |
| AV-2 | **Correctness**        | Multiple `.d2` diagrams compiled into `docs/generated/index.html` without `--salt`                                           | Duplicate SVG `id` / CSS class collisions corrupt markers and fonts across diagrams                                    | Major    | **Changed:** `d2_cli.py` always passes deterministic `--salt <sha256_8(relpath+board)>` (Block 1 & 4 verification + adversarial tests).                                                                                                                         |
| AV-3 | **Correctness**        | D2 SVG passed through existing Atlas `sanitize_svg()` + CSP                                                                  | Sketch WOFF fonts stripped by `DANGEROUS_CSS_RE` and blocked by CSP; links and local icons stripped by `SAFE_SVG_TAGS` | Blocker  | **Changed:** `d2_viewer.py` narrowly allowlists `data:application/font-woff` / `data:font/`, `data:image/`, safe `<a href>`, and adds `font-src data:;` to CSP (Block 2 tests).                                                                                 |
| AV-4 | **Feasibility**        | Machine in offline CI / sandbox has no `d2` on `PATH` and `nix run nixpkgs#d2` fails (no network)                            | Hook or `atlas` crashes or silently reports green                                                                      | Major    | **Changed:** `d2_cli.py` returns typed `D2Unavailable`; `pre-commit` warns and skips local render while `pre-push`/CI fails explicitly on unverified compile; `atlas` `/tmp` view falls back to legacy SVG with explicit stderr warning (Blocks 1, 4, 5 tests). |
| AV-5 | **Operations**         | `pre-commit` hook runs `d2` on a repo with 25 diagrams on every single commit                                                | 15+ s commit latency causes developers to bypass hooks with `--no-verify`                                              | Major    | **Changed:** `render_docs.py` caches per-file content hashes in gitignored `docs/generated/.render-cache.json` and only recompiles changed `.d2` sources during local `pre-commit` (Block 4 verification test).                                                 |
| AV-6 | **Coexistence**        | `design:project-docs` v7.0.0 lands in a repo that still has committed `docs/generated/*` tracked in Git                      | `git status` / `pre-commit` sees tracked generated files colliding with `.gitignore`                                   | Major    | **Changed:** `validate_docs.py` adds rule `generated-tracked` (checks `git ls-files docs/generated` when `.git` is present) telling the user to run `git rm -r --cached docs/generated` during v7.0.0 upgrade (Block 4 adversarial test).                       |
| AV-7 | **Failure & recovery** | `d2` crashes or times out mid-render while refreshing `docs/generated/index.html` or `docs/diagrams/_generated/<name>.d2`    | Partial/truncated file left on disk                                                                                    | Major    | **Changed:** All file writes (`d2_cli`, `d2_viewer`, `render_docs`, `ir_to_d2`) write atomically via temp file + rename in target dir and unlink temp on error (Blocks 1, 2, 4, 5 tests).                                                                       |
| AV-8 | **Scale & cost**       | Adversarial or cyclic Atlas IR / huge 500-node `.d2` stalls ELK layout                                                       | Hung hook or agent turn                                                                                                | Minor    | **Changed:** Enforce `--timeout 30` (configurable) on every `d2` subprocess + `atlas` IR size/depth guard; non-zero exit with diagnostic on timeout (Block 1 adversarial test).                                                                                 |
| AV-9 | **Evidence**           | Assumption that `d2 v0.7.1` multi-board `--target` output structure works identically for `layers`, `scenarios`, and `steps` | Multi-board viewer fails to discover scenario/step SVGs                                                                | Minor    | **Tracked as pilot open item:** Block 1 includes a live `d2 v0.7.1` multi-board fixture covering all three (`layers`, `scenarios`, `steps`) before Block 2/3 integration.                                                                                       |

## 11. Unresolved questions

- **Multi-board `d2 v0.7.1` output path layout for mixed `layers` + `scenarios` + `steps`:** Settled by Block 0/1 live fixture test against `pkgs.d2` v0.7.1 (owner: Block 1 builder).
- **Exact `pre-commit` incremental cache invalidation when `@import`ed files change:** Cache key must hash the transitive `@import` closure, not just the root `.d2` file; verified in Block 4 (owner: Block 4 builder).
- **Dark-theme ID pairing:** Whether default light/dark theme pair is `theme=0` (Neutral Default) + `dark-theme=200` (Dark Mauve) or `dark-theme=201`; settle in Block 0 visual check against `d2 themes` (owner: Block 0 / user approval if desired).

## Sources

1. D2 official manual and CLI reference: https://d2lang.com/tour/man/ (accessed 2026-12-31)
2. D2 GitHub repository & dark-theme issue #831: https://github.com/terrastruct/d2 and https://github.com/terrastruct/d2/issues/831 (accessed 2026-12-31)
3. NixOS nixpkgs `d2` package: https://github.com/NixOS/nixpkgs/tree/nixos-unstable/pkgs/by-name/d2/d2 (accessed 2026-12-31)
4. EARS requirements syntax: https://alistairmavin.com/ears/ (accessed 2026-12-31)
5. RFC 2119 / RFC 8174 normative keywords: https://www.rfc-editor.org/rfc/rfc2119 (accessed 2026-12-31)
6. MADR 4.0 decision records: https://adr.github.io/madr/ (accessed 2026-12-31)
7. Local codebase grounding: [research-notes.md](./research-notes.md)
