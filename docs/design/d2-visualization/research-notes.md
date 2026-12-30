# D2 Visualization Skill and Docs/Atlas Integration: research notes (ground truth)

Written first. The factual floor everything else stands on. Grounded against the live repository and tool binaries on 2026-12-31.

## Sources consulted

- Local repository (primary): `/Users/teebor/Fun/my.fun/skills` (`Teebor-Choka/skills`, branch `main`), indexed in `codebase-memory-mcp` as `Users-teebor-Fun-my.fun-skills` (5039 nodes, 16383 edges).
- Companion repository (checked to confirm plugin migration): `/Users/teebor/Fun/my.fun/skills-private` (`Teebor-Choka/skills-private`, branch `main`), indexed as `skills-private-step-policy`.
- Files inspected directly in `Teebor-Choka/skills`:
  - `AGENTS.md`, `README.md`, `.claude-plugin/marketplace.json`, `flake.nix`
  - `scripts/check-marketplace.py`, `scripts/validate-skills.py`
  - `engineering/design/skills/project-docs/SKILL.md`, `references/{contract.md,diagrams.md,enforcement.md}`, `scripts/{validate_docs.py,render_docs.py,install_hook.sh}`
  - `organization/skills/atlas/SKILL.md`, `references/{visual-rules.md,ir-contract.md,config.md}`, `scripts/{atlas_build.py,atlas_ir.py,render_view.py,pr_summary.py}`
  - `engineering/design/skills/graph-engine/graph.py`
- Live binary verified on host (`aarch64-darwin`): `nix run nixpkgs#d2 -- --version` and `--help` -> `/nix/store/k0as9bpi52za7xgw13971jkznlnvmaic-d2-0.7.1/bin/d2` (`d2 v0.7.1`), plus live compilation of 3 diagrams (`context.d2`, `fleet.d2`, `sequence.d2`) in both `--layout elk` and `--layout elk --sketch` modes.
- Official documentation web-verified on 2026-12-31: D2 CLI docs (`d2lang.com`), Terrastruct D2 repository (`github.com/terrastruct/d2`), and nixpkgs package checks.

## Current architecture (grounded in the repo)

Whole-system map pulled from `codebase-memory-mcp` (`Users-teebor-Fun-my.fun-skills`, `get_architecture` + `search_graph`) and verified against files on disk:

1. **Single public marketplace (`Teebor-Choka/skills`, marketplace `kauki-skills` v9.1.0).**
   - `organization` (v8.6.2) already moved from `skills-private` into `./organization` in `Teebor-Choka/skills` (verified in `README.md` lines 50-56, `.claude-plugin/marketplace.json` lines 157-164, and `skills-private/README.md` lines 21-24).
   - Plugin layout follows `<domain>/[<group>/]<plugin>/skills/<skill>/SKILL.md` with `<plugin>/.claude-plugin/plugin.json` (`AGENTS.md` lines 9-15). Existing `engineering/tools/` holds `code-graph`, `git`, `ows`, `nix`, and `security/yubikey`.
   - `AGENTS.md` line 17 enforces: no skill names a skill from another repo; because `visualization`, `design`, and `organization` all live in `Teebor-Choka/skills`, cross-plugin wiring stays inside one repo.
   - Repo gates (`flake.nix` lines 137-421): `formatting` (treefmt), `skills-validate` (SKILL.md frontmatter + 8 KB warn / 16 KB hard fail), `marketplace-json` (`check-marketplace.py`), `hooks-manifest`, `plugins-normalize`, `shellcheck`, `organization-tests` (pytest for `workflow`, `status`, `atlas`), and `tests` (auto-discovers every `tests/` directory outside `./organization/*` on `aarch64-darwin` and `x86_64-linux`). Python baseline is pinned to `pkgs.python313` (`flake.nix` line 37).

2. **`design:project-docs` (`engineering/design`, v6.1.0).**
   - `scripts/validate_docs.py` (942 lines, Python stdlib only, graph hotspot `validate_project` with fan-in 47): checks `docs/` tree, YAML frontmatter, ADRs, decisions index, `AGENTS.md` pointer, optional `docs/views/*.html` (no-script, zero-network, dark theme), component pages (`components.py`), and mandatory non-empty ` ```mermaid ` fences via `_has_mermaid_block()` (lines 152-172).
   - `scripts/render_docs.py` (717 lines, Python 3.13+ stdlib): parses Mermaid fences from `docs/**/*.md`, builds deterministic `docs/generated/architecture.md` and `docs/generated/index.html`, runs `--check` byte-drift comparison against committed files, runs surface-change staleness triggers (`stale_components`), and prints `--pr-summary` linking committed `docs/generated/architecture.md` on GitHub. `to_html()` loads Mermaid 11.4.1 from `cdn.jsdelivr.net` with SRI (lines 41-43, 403), so offline viewing shows raw unrendered source (`references/contract.md` line 311).
   - `scripts/install_hook.sh` (326 lines): installs `pre-commit` (validates staged index export) and `pre-push` (validates working tree + `render_docs.py --check`), plus prints Nix `flake.nix` check snippets and formatter excludes for `docs/generated/**`. Requires `validate_docs.py`, `components.py`, and `render_docs.py` to sit in one directory (lines 76-81).

3. **`organization:atlas` (`organization`, v8.6.2).**
   - `scripts/atlas_ir.py` (530 lines): Canonical Atlas Graph IR v1 (`schema_version: 1`) with typed URIs, acyclic `parent` containment (`layer` 0..3), 4 swappable overlays (`diff`, `live`, `risk`, `memory`), repo-relative provenance, and credential scrubbing.
   - `scripts/atlas_build.py` (106 lines): runs `OWSAdapter`, `InfraAdapter`, `SWEAdapter`, `DesignAdapter`, validates merged IR, and calls `render_view.py --ir` (for `--render`) or `pr_summary.py` (for `--pr-summary`, capped at 12 nodes in compact Mermaid).
   - `scripts/render_view.py` (707 lines, Python stdlib): renders simple layered SVG (`render_graph_svg`) or wraps `--svg`, runs `sanitize_svg()` (lines 81-120), builds zero-network pan/zoom HTML (`build_html`, lines 362-466) with strict CSP (`default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;`), and writes mode `0600` files atomically into a randomized `0700` per-repo/branch `/tmp` dir.
   - **Critical seam finding in `render_view.py`:** `sanitize_svg()` uses `DANGEROUS_CSS_RE = r"@import|expression\s*\(|javascript:|url\s*\(\s*['\"]?(?!#)"` (line 42), which strips D2's embedded `@font-face { src: url("data:application/font-woff;base64,...") }`, and `build_html()`'s CSP lacks `font-src data:;`. `SAFE_SVG_TAGS` (lines 36-40) also omits `a` (clickable links) and `image` (bundled local icons). Passing a D2 SVG through the current `render_view.py` silently breaks sketch typography, links, and icons.

4. **D2 CLI (`d2 v0.7.1`, verified live via `nix run nixpkgs#d2`).**
   - Single static Go binary, MPL-2.0 license, available natively in `nixpkgs` (`pkgs.d2`, 19.5 MiB cached binary on `cache.nixos.org`). Zero headless browser required.
   - Verified flags on `d2 v0.7.1`: `--layout elk|dagre`, `--sketch`, `--theme <int>`, `--dark-theme <int>`, `--bundle` (default `true`, embeds fonts and assets as Base64 data URIs), `--no-xml-tag`, `--salt <str>` (unique CSS/SVG IDs for multi-diagram HTML pages), `--omit-version` (deterministic output), `--target <board>` (multi-board `layers`/`scenarios`/`steps`), `--timeout <sec>`, `d2 validate`, `d2 fmt --check`.
   - Measured compile latency on `aarch64-darwin` (`d2 v0.7.1 --layout elk --sketch --bundle`): 538 ms (8-node context), 604 ms (16-node nested fleet), 30 ms (5-actor sequence).
   - **Verified caveats in `d2 v0.7.1`:**
     1. No CLI flag blocks remote icon URLs (`icon: https://...`) at compile time; offline-only enforcement requires static pre-compile scanning of `.d2` sources.
     2. Explicit inline `style.fill` hex colors override `--dark-theme` (`d2 --help` cites `github.com/terrastruct/d2/issues/831`); generated D2 must rely on theme palette tokens or dark-safe classes to avoid unreadable dark-mode contrast.
     3. Multi-board files (`layers`/`scenarios`/`steps`) write a directory of SVGs when compiled to a `.svg` output path with default `--target='*'`, whereas `--target=''` compiles only the root board and `--target='layers.<name>'` compiles one named board.

## Verified fact vs domain knowledge

| Claim                                                                                                                                                          | Verified fact / domain knowledge                                 | How checked (URL / repo path)                                                                                 |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `organization` plugin (including `atlas`) lives in public `Teebor-Choka/skills`                                                                                | Verified fact                                                    | `/Users/teebor/Fun/my.fun/skills/.claude-plugin/marketplace.json` L157-164; `skills-private/README.md` L21-24 |
| `pkgs.d2` (v0.7.1) is natively cached in `nixpkgs` (`nixos-unstable`)                                                                                          | Verified fact                                                    | `nix run nixpkgs#d2 -- --version` -> `/nix/store/...-d2-0.7.1` (19.5 MiB)                                     |
| `d2 v0.7.1` supports `--layout elk`, `--sketch`, `--dark-theme`, `--bundle`, `--no-xml-tag`, `--salt`, `--omit-version`, `--target`, `validate`, `fmt --check` | Verified fact                                                    | Direct execution of `d2 --help` on v0.7.1 binary                                                              |
| `d2 v0.7.1` has no CLI flag to forbid remote `icon: https://...` fetches                                                                                       | Verified fact                                                    | Direct inspection of full `d2 --help` flag table (v0.7.1)                                                     |
| `render_view.py` currently strips `@font-face` data URIs and lacks `font-src data:;` in CSP                                                                    | Verified fact                                                    | `/Users/teebor/Fun/my.fun/skills/organization/skills/atlas/scripts/render_view.py` L36-42, L116, L370         |
| `render_docs.py` currently loads Mermaid 11.4.1 from jsDelivr CDN (offline fallback shows raw source)                                                          | Verified fact                                                    | `/Users/teebor/Fun/my.fun/skills/engineering/design/skills/project-docs/scripts/render_docs.py` L41-43, L403  |
| `flake.nix` pins Python 3.13 and auto-discovers `tests/` outside `./organization/*`                                                                            | Verified fact                                                    | `/Users/teebor/Fun/my.fun/skills/flake.nix` L37, L413-418                                                     |
| Existing downstream repos use `project-docs` v6.x Mermaid + committed `docs/generated/*`                                                                       | Domain knowledge                                                 | User confirmed breaking v7.0.0 switch is acceptable (no backward compatibility required)                      |
| D2 `--layout elk` compilation latency stays ~0.5-0.6 s for typical 10-20 node architecture graphs                                                              | Verified fact (3 samples); larger graphs (>100 nodes) UNVERIFIED | Timed on 3 diagrams on `aarch64-darwin`; pilot eval will benchmark 50-100 node graphs                         |

## Greenfield vs existing

- **Greenfield:**
  - Public plugin `visualization` (`engineering/tools/visualization/.claude-plugin/plugin.json`) and skill `visualization:d2` (`SKILL.md`, `references/`, `schemas/`, `scripts/{d2_cli.py,d2_viewer.py,d2_tool.py}`, `tests/`).
  - Canonical Atlas IR-to-D2 projector and `@import` repo exporter (`organization/skills/atlas/scripts/ir_to_d2.py`).
  - D2 multi-board offline pan/zoom HTML viewer with board tabs, light/dark toggle, clickable links, and `.d2` copy/download.
- **Extension / breaking update:**
  - `design:project-docs` (v6.1.0 -> v7.0.0 breaking): default diagrams switch to external `docs/diagrams/<name>.d2` (`--layout elk --sketch`), `d2-clean` and `mermaid` configurable via `.agents/policy.md`, `docs/generated/` gitignored, offline compiled SVG HTML replacing CDN Mermaid, `pre-commit` validates + refreshes local gitignored renders, `pre-push` / CI / flake checks validate + compile-check without committed drift checks.
  - `organization:atlas` (v8.6.2 -> v8.7.0): `/tmp` HTML defaults to D2 (`--layout elk --sketch`) via `visualization:d2` with configurable `d2-clean`, `svg`, and `mermaid`; `render_view.py` updated for D2 font/icon/link sanitization and CSP; terminal 68-col inline boxes and `organization:status` untouched.
  - `flake.nix`, `.claude-plugin/marketplace.json`, `README.md`: register `visualization`, add `pkgs.d2` to Nix check sandboxes and devShell.

## Implications for the proposal

1. **Single-repo simplification:** Because `organization`, `design`, and `visualization` all reside in `Teebor-Choka/skills`, one shared Python library (`visualization:d2`'s `d2_cli.py` and `d2_viewer.py`) can serve standalone use, `project-docs`, and `atlas` without cross-repo dependencies or duplicated SVG sanitizers.
2. **Stand-alone Nix vendoring seam:** `project-docs/scripts/install_hook.sh` prints a Nix flake snippet that copies `project-docs/scripts/` into a downstream repo's `ci/` directory. The proposal must explicitly specify how `d2_cli.py` and `d2_viewer.py` are resolved inside `Teebor-Choka/skills` and bundled into downstream `ci/` directories with a byte-sync check in `flake.nix`.
3. **Security boundary lives in `d2_cli.py` + `d2_viewer.py`:** Remote icon URL blocking must happen before `d2` runs (static AST/regex scan of `.d2` and `@import`ed files), and SVG sanitization must narrowly allow `data:application/font-woff` / `data:font/` and `data:image/` while rejecting `<script>`, `on*`, `<foreignObject>`, external `url()`, and unsafe link schemes (`javascript:`, `file:`, `data:text/html`).
4. **Dark-theme contrast invariant:** Generated D2 (`ir_to_d2.py` and component dependency graphs) must avoid hardcoded light-only hex fills that clash with `--dark-theme`, or scope dark styles safely so dark mode stays legible.

## Sources

1. Terrastruct D2 CLI documentation (layout engines, sketch, themes, bundling, validate, fmt): https://d2lang.com/tour/man/ (accessed 2026-12-31)
2. Terrastruct D2 GitHub repository (MPL-2.0 license, v0.7.1, dark-theme issue #831): https://github.com/terrastruct/d2 and https://github.com/terrastruct/d2/issues/831 (accessed 2026-12-31)
3. NixOS nixpkgs `d2` package: https://github.com/NixOS/nixpkgs/tree/nixos-unstable/pkgs/by-name/d2/d2 (verified live via `nix run nixpkgs#d2`, 2026-12-31)
4. Target repository (`Teebor-Choka/skills`): [AGENTS.md](../../../AGENTS.md), [flake.nix](../../../flake.nix), [marketplace.json](../../../.claude-plugin/marketplace.json)
5. Existing `project-docs` contract and scripts: [contract.md](../../../engineering/design/skills/project-docs/references/contract.md), [render_docs.py](../../../engineering/design/skills/project-docs/scripts/render_docs.py), [validate_docs.py](../../../engineering/design/skills/project-docs/scripts/validate_docs.py)
6. Existing `atlas` contract and scripts: [SKILL.md](../../../organization/skills/atlas/SKILL.md), [render_view.py](../../../organization/skills/atlas/scripts/render_view.py), [atlas_ir.py](../../../organization/skills/atlas/scripts/atlas_ir.py)
