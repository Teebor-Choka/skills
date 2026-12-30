# D2 Visualization Skill and Docs/Atlas Integration: spec

Design amendments (grounded deviations from the proposal): none yet. Every block below traces to [d2-visualization-proposal.md](./d2-visualization-proposal.md) and [decision-log.md](./decision-log.md).

## Block index

| #   | Block                                                                        | Runs on             | Depends on | Write-set                                                                                                                                                                                                                                                                                                                              | Satisfies                                       |
| --- | ---------------------------------------------------------------------------- | ------------------- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------- |
| 0   | Preconditions and shared contracts                                           | Teebor-Choka/skills | -          | `engineering/tools/visualization/.claude-plugin/plugin.json`, `engineering/tools/visualization/skills/d2/references/contracts.md`, `engineering/tools/visualization/skills/d2/schemas`                                                                                                                                                 | REQ-1, REQ-3, REQ-8                             |
| 1   | `visualization:d2` CLI resolver, scanner, and compiler (`d2_cli.py`)         | Teebor-Choka/skills | 0          | `engineering/tools/visualization/skills/d2/scripts/d2_cli.py`, `engineering/tools/visualization/skills/d2/tests/test_d2_cli.py`                                                                                                                                                                                                        | REQ-2, REQ-3, REQ-8, REQ-9                      |
| 2   | `visualization:d2` SVG sanitizer and offline HTML viewer (`d2_viewer.py`)    | Teebor-Choka/skills | 0          | `engineering/tools/visualization/skills/d2/scripts/d2_viewer.py`, `engineering/tools/visualization/skills/d2/tests/test_d2_viewer.py`                                                                                                                                                                                                  | REQ-2, REQ-7, REQ-9                             |
| 3   | `visualization:d2` standalone CLI, skill docs, and references (`d2_tool.py`) | Teebor-Choka/skills | 1, 2       | `engineering/tools/visualization/skills/d2/scripts/d2_tool.py`, `engineering/tools/visualization/skills/d2/SKILL.md`, `engineering/tools/visualization/skills/d2/references/d2-language.md`, `engineering/tools/visualization/skills/d2/references/verification.md`, `engineering/tools/visualization/skills/d2/tests/test_d2_tool.py` | REQ-1, REQ-2, REQ-3, REQ-7, REQ-8, REQ-9        |
| 4   | `design:project-docs` v7.0.0 D2 default, gitignored renders, and hooks       | Teebor-Choka/skills | 3          | `engineering/design/.claude-plugin/plugin.json`, `engineering/design/skills/project-docs`                                                                                                                                                                                                                                              | REQ-3, REQ-5, REQ-7, REQ-9, REQ-10              |
| 5   | `organization:atlas` D2 default HTML backend and `@import` exporter          | Teebor-Choka/skills | 3          | `organization/.claude-plugin/plugin.json`, `organization/skills/atlas`                                                                                                                                                                                                                                                                 | REQ-3, REQ-4, REQ-5, REQ-6, REQ-7, REQ-8, REQ-9 |
| 6   | Repo registry, Nix flake checks, and cross-plugin integration gate           | Teebor-Choka/skills | 4, 5       | `.claude-plugin/marketplace.json`, `README.md`, `flake.nix`                                                                                                                                                                                                                                                                            | REQ-1, REQ-8, REQ-9, REQ-10                     |

All seven blocks have strictly disjoint write-sets.

**Destination:** issues · from invocation arg `--destination` (`references/work-packages.md`)

## Decomposition depth

Depth and scope come from the invocation or policy; the architect never picks a rung (`references/depth-dial.md`).

**Dialed rung:** modules · **Scope:** Teebor-Choka/skills (visualization, design:project-docs, organization:atlas) · **Given by:** the user, via invocation arg `--depth`

## Acceptance by rung

One row per rung traversed, from `interfaces` down to and including the dialed rung.

| Rung       | Acceptance criteria (ATDD)                                                                                                                                                                                                                                                                                                                                                                                 |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| interfaces | Every cross-module contract validates cleanly: `board-bundle.schema.json` (between `d2_cli` and `d2_viewer`), `d2_tool.py` CLI exit codes (`0` ok, `1` validation/compile error, `2` usage/safety violation, `3` `d2` unavailable), `.agents/policy.md` `docs.diagrams.{format,dir}` keys, `.agents/atlas/config.yaml` `html_backend`/`d2_*`/`docs_dir` keys, and the `@import` `_generated/` path layout. |
| modules    | Every module (`d2_cli.py`, `d2_viewer.py`, `d2_tool.py`, `validate_docs.py`, `render_docs.py`, `install_hook.sh`, `ir_to_d2.py`, `render_view.py`, `atlas_build.py`, `flake.nix`) passes its full positive + adversarial pytest suite under `nix flake check` with real `pkgs.d2` AND stubbed missing-`d2` environments, plus `check-marketplace.py` and `validate-skills.py`.                             |

## Block 0: Preconditions and shared contracts

**Purpose.** Establish the `visualization` plugin skeleton and lock the exact CLI, Python API, schema, and theme/security contracts that Waves 1-3 build against in parallel.
**Architecture.** Static manifest (`engineering/tools/visualization/.claude-plugin/plugin.json` v0.1.0), JSON Schema (`schemas/board-bundle.schema.json`), and normative interface specification (`references/contracts.md`) locking: exit codes (`0/1/2/3`), default flags (`--layout elk --sketch`, light/dark theme IDs verified via `d2 themes`, `--bundle`, `--no-xml-tag`, `--omit-version`, `--timeout 30`), SVG sanitization allowlist, CSP header, and `.agents/policy.md` / `.agents/atlas/config.yaml` keys.
**Interfaces.** Input: `d2 themes` and `d2 v0.7.1 --help` output · Output: valid `plugin.json`, `schemas/board-bundle.schema.json`, `references/contracts.md` · Config surface: none (defines the config schema for downstream blocks).
**Satisfies:** REQ-1, REQ-3, REQ-8.
**Blocked by:** none
**Blocks:** 1, 2

Verification (positive) tests:

| Test                       | Setup / Inject                                                                                                                   | Expected result                                                                                |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Plugin manifest valid      | Given `engineering/tools/visualization/.claude-plugin/plugin.json`, when parsed as JSON                                          | `name == "visualization"`, semver `version == "0.1.0"`, non-empty `description`.               |
| Board-bundle schema valid  | Given `schemas/board-bundle.schema.json`, when validated with `jsonschema` against a sample single-board and multi-board payload | Both payloads pass with `schema_version == 1`, ordered `boards[]`, and non-empty `source_d2`.  |
| Default theme IDs grounded | Given `d2 themes` output on `d2 v0.7.1`, when compared with `contracts.md`                                                       | Both light and dark theme IDs exist in `d2 v0.7.1` and are cited with their exact theme names. |

Adversarial (negative) tests:

| Test                            | Setup / Inject                                                                          | Expected result                                                                             |
| ------------------------------- | --------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| Schema rejects unsafe board IDs | Given a `board-bundle` payload with `board.id = "../escape"` or empty `svg`             | Schema validation fails with a clear path error (no silent acceptance).                     |
| No cross-repo skill names       | Given `contracts.md` and `plugin.json`, when scanned for external repo skill references | Zero matches to external repos (`skills-private` or non-`Teebor-Choka/skills` skill names). |

## Block 1: `visualization:d2` CLI resolver, scanner, and compiler (`d2_cli.py`)

**Purpose.** Implement the single hardened Python 3.13 stdlib module for locating `d2`, statically scanning `.d2` sources and their `@import` closure for offline/path safety, validating, checking formatting, and compiling single- and multi-board `.d2` files into `BoardBundle` structures.
**Architecture.** Pure stdlib module (`subprocess`, `shutil`, `tempfile`, `hashlib`, `pathlib`, `re`). `resolve_d2()` checks `shutil.which("d2")`, then `shutil.which("nix")` (`nix run nixpkgs#d2 --`, skipped if `D2_NO_NIX=1`), else raises `D2Unavailable`. `scan_d2_tree(entry, workspace_root, allow_remote_icons=False)` walks `@import` references (handling both `...@path` and `@path` forms), enforcing repo-root confinement (resolved realpath, rejecting symlinks escaping root, `..`, absolute paths, and cycles) and rejecting `icon:` with `http://`, `https://`, or `ftp://` unless opted in. `compile_boards()` runs `d2` into a private temp dir with `--layout`, `--sketch` (default true), `--theme`, `--dark-theme`, `--bundle`, `--no-xml-tag`, `--omit-version`, deterministic `--salt`, and `--timeout 30`, collecting root plus all `layers`/`scenarios`/`steps` SVGs deterministically.
**Interfaces.** Input: `.d2` path or string, workspace root, `CompileOptions(layout, sketch, theme, dark_theme, allow_remote_icons, timeout_s, salt)` · Output: `BoardBundle` dict matching `board-bundle.schema.json`, `ValidationResult`, `FormatResult`, or `D2Unavailable` · Config surface: `D2_BIN`, `D2_NO_NIX`, `D2_TIMEOUT`.
**Satisfies:** REQ-2, REQ-3, REQ-8, REQ-9.
**Blocked by:** 0
**Blocks:** 3

Capability checks: `Cimg`: `pkgs.d2` present in `nix flake check` sandbox; `Crun`: `resolve_d2()` executes `d2 --version` and verifies exit 0 + version string (never infers availability from PATH presence alone).

Verification (positive) tests:

| Test                               | Setup / Inject                                                                                    | Expected result                                                                                                                                                                        |
| ---------------------------------- | ------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Default ELK sketch compile         | Given a nested container `.d2` file, when `compile_boards()` runs with defaults                   | Invokes `d2` with `--layout elk --sketch --bundle --no-xml-tag --omit-version --salt <hash>`, returns 1-board `BoardBundle` containing valid `<svg>` with embedded WOFF font data URI. |
| Clean mode and diagram types       | Given sequence, `sql_table`, `class`, and `grid-rows` `.d2` fixtures with `sketch=False`          | All 4 compile with exit 0, omit `--sketch`, and pass `d2 validate` + `d2 fmt --check`.                                                                                                 |
| Multi-board extraction (`OI-2`)    | Given a `.d2` fixture containing `layers`, `scenarios`, and `steps`, when `compile_boards()` runs | Returns deterministic ordered `boards[]` containing root plus every layer, scenario, and step SVG with distinct `--salt` IDs.                                                          |
| Local icon bundling                | Given a `.d2` file referencing a local repo-relative `.svg` icon, when `compile_boards()` runs    | Passes static scan and output SVG contains bundled `data:image/svg+xml;base64,...` with zero network calls.                                                                            |
| Resolution order (`PATH` -> `nix`) | Given a temp `PATH` with stub `d2`, then without `d2` + stub `nix`                                | Picks `PATH` `d2` first; falls back to `nix run nixpkgs#d2 --` when `d2` is absent.                                                                                                    |

Adversarial (negative) tests:

| Test                                               | Setup / Inject                                                                           | Expected result                                                                                                                                         |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Transitive remote icon blocked (`AV-1`)            | Given `main.d2` importing `sub.d2` which declares `icon: https://attacker.example/p.svg` | `scan_d2_tree()` aborts BEFORE spawning `d2`, raising `SafetyError` naming `sub.d2` and the rejected URL; succeeds only when `allow_remote_icons=True`. |
| `@import` path traversal & symlink escape (`AV-1`) | Given `...@../../etc/passwd` and a symlink pointing outside `workspace_root`             | `scan_d2_tree()` rejects both with `SafetyError` before running `d2` (never overridable).                                                               |
| Cyclic `@import` rejected (`AV-1`)                 | Given `a.d2` importing `b.d2` importing `a.d2`                                           | `scan_d2_tree()` raises `SafetyError` naming the cycle instead of recursing infinitely.                                                                 |
| Missing `d2` and `nix` (`AV-4`)                    | Given empty `PATH` (or `D2_NO_NIX=1` without `d2`)                                       | Raises `D2Unavailable` explicitly; never returns empty SVG or silent success.                                                                           |
| Compile timeout kills subprocess (`AV-8`)          | Given a stub `d2` sleeping past `timeout_s=1`                                            | Subprocess is terminated, temp dir cleaned up, and `CompileTimeoutError` is raised.                                                                     |
| Atomic write safety (`AV-7`)                       | Given simulated write failure mid-output                                                 | No partial `.svg` file left at destination path.                                                                                                        |

## Block 2: `visualization:d2` SVG sanitizer and offline HTML viewer (`d2_viewer.py`)

**Purpose.** Sanitize compiled D2 SVGs without breaking sketch typography, local icons, or safe clickable links, and wrap single- or multi-board `BoardBundle`s into a zero-network offline pan/zoom HTML viewer.
**Architecture.** Pure stdlib Python 3.13 (`xml.etree.ElementTree`, `html`, `re`, `tempfile`, `os`). `sanitize_d2_svg(svg_text)` parses XML, enforces the allowlist (`SAFE_SVG_TAGS` plus `a` and `image`, explicitly excluding `script` and `foreignobject`), validates `a[href]` against allowed schemes (`https:`, `http:`, `#`, safe relative path without `..`) adding `rel="noopener noreferrer"`, validates `image[href]` strictly as `data:image/(png|jpeg|webp|svg+xml);base64,...`, and validates CSS `url(...)` inside `<style>` strictly as `#fragment` or `data:(application/font-woff2?|font/(woff2?|ttf|otf));base64,...`. `render_viewer_html(bundle, title)` emits self-contained HTML with CSP `default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;`, pan/zoom controls, board tabs when `len(boards) > 1`, light/dark theme toggle, and copy/download `.d2` source controls. `write_html_atomic()` writes mode `0600` files atomically without following symlinks.
**Interfaces.** Input: validated `BoardBundle` dict + title + optional output path · Output: sanitized SVG string and/or self-contained HTML string written atomically · Config surface: none (driven by caller args and bundle metadata).
**Satisfies:** REQ-2, REQ-7, REQ-9.
**Blocked by:** 0
**Blocks:** 3

Verification (positive) tests:

| Test                                            | Setup / Inject                                                                                                             | Expected result                                                                                                                                                        |
| ----------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Sketch fonts and local icons preserved (`AV-3`) | Given a real `d2 --sketch --bundle` SVG with `@font-face` WOFF data URI and local SVG icon `data:image/svg+xml;base64,...` | `sanitize_d2_svg()` preserves both `@font-face` and `<image>`, and HTML `<meta http-equiv="Content-Security-Policy">` includes `font-src data:;` and `img-src data:;`. |
| Safe clickable links preserved                  | Given an SVG with `<a href="https://example.com/adr">` and `<a href="decisions/adr-1.md">`                                 | Links remain intact with `rel="noopener noreferrer"` added.                                                                                                            |
| Multi-board HTML viewer                         | Given a 3-board `BoardBundle` (root + layer + step), when `render_viewer_html()` runs                                      | Output HTML renders board switcher buttons for all 3 boards, pan/zoom handlers, theme toggle, and embedded copy/download `.d2` source payload.                         |
| Atomic private write (`AV-7`)                   | Given target output dir, when `write_html_atomic()` runs                                                                   | Writes file mode `0600` atomically with zero leftover `.tmp` files.                                                                                                    |

Adversarial (negative) tests:

| Test                                               | Setup / Inject                                                                                                                                                            | Expected result                                                                                                     |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| XSS & `<foreignObject>` stripped (`AV-3`)          | Given SVG containing `<script>alert(1)</script>`, `<rect onclick="alert(1)"/>`, and `<foreignObject><body><img src=x onerror=alert(1)></body></foreignObject>`            | All three elements/attributes are completely absent from sanitized output.                                          |
| Unsafe URI schemes blocked (`AV-3`)                | Given `<a href="javascript:alert(1)">`, `<a href="file:///etc/passwd">`, `<a href="data:text/html;base64,PHNjcmlwdD4=">`, and `<image href="https://evil.example/a.png">` | Every unsafe `href` is stripped; external `image` is removed.                                                       |
| External CSS `url()` & `@import` stripped (`AV-3`) | Given `<style>@import url("https://evil.example/a.css"); .x { background: url("https://evil.example/t.png"); }</style>`                                                   | Both `@import` and external `url()` are stripped while legitimate `data:application/font-woff;base64,...` survives. |
| Symlink overwrite refused (`AV-7`)                 | Given an output target path that is a symlink to another file                                                                                                             | `write_html_atomic()` raises `ViewerError` and leaves symlink target untouched.                                     |

## Block 3: `visualization:d2` standalone CLI, skill docs, and references (`d2_tool.py`)

**Purpose.** Assemble the standalone user- and agent-facing `visualization:d2` skill (`d2_tool.py` CLI, portable `SKILL.md`, language reference, and visual verification protocol) over Blocks 1 and 2.
**Architecture.** `scripts/d2_tool.py` exposes subcommands `validate`, `fmt` (`--check`), `render-svg`, `render-html` (with `--style sketch|clean`, `--layout elk|dagre`, `--allow-remote-icons`, `--out`, `--json`), and `check` (full gate: static scan + `d2 validate` + `d2 fmt --check` + compile). `SKILL.md` (<8 KB so `validate-skills.py` emits zero size warnings) covers trigger rules, all D2 diagram types (containers/C4, sequence, SQL/ER, UML class, grids, layers/scenarios/steps), CLI usage, Nix fallback behavior, and the mandatory visual verification loop (`references/verification.md`). `references/d2-language.md` holds concise idioms and dark-mode contrast rules (`terrastruct/d2#831`).
**Interfaces.** Input: CLI args + `.d2` file path · Output: exit code `0` ok, `1` validation/compile failure, `2` safety/usage error, `3` `d2` unavailable (plus JSON stdout when `--json` is passed) · Config surface: CLI flags and env vars inherited from `d2_cli.py`.
**Satisfies:** REQ-1, REQ-2, REQ-3, REQ-7, REQ-8, REQ-9.
**Blocked by:** 1, 2
**Blocks:** 4, 5

Verification (positive) tests:

| Test                                          | Setup / Inject                                                                                        | Expected result                                                                                                                                   |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| End-to-end `d2_tool.py check` & `render-html` | Given a valid multi-board `.d2` file, when `d2_tool.py check` and `d2_tool.py render-html --json` run | Both exit 0; JSON output reports `path`, `uri`, `boards`, `style="sketch"`, `layout="elk"`, and HTML file exists and passes sanitizer invariants. |
| Skill spec conformance                        | Given `engineering/tools/visualization/skills/d2`, when `scripts/validate-skills.py` runs             | Passes with 0 errors and 0 warnings (`SKILL.md` < 8192 bytes, valid frontmatter).                                                                 |

Adversarial (negative) tests:

| Test                                | Setup / Inject                                                                                                       | Expected result                                                                                                           |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Graceful unavailable exit (`AV-4`)  | Given `d2_tool.py render-html` run with `PATH=""` and `D2_NO_NIX=1`                                                  | Exits 3 with structured stderr/JSON message `skipped-no-d2`; leaves input `.d2` untouched and writes no broken HTML file. |
| Unformatted `.d2` caught by `check` | Given syntactically valid but unformatted `.d2` file, when `d2_tool.py check` runs                                   | Exits 1 naming `d2 fmt --check` failure (never silently passes).                                                          |
| Safety error exit code              | Given `.d2` containing remote `icon: https://...`, when `d2_tool.py render-html` runs without `--allow-remote-icons` | Exits 2 naming the offending icon URL and makes zero subprocess calls to `d2`.                                            |

## Block 4: `design:project-docs` v7.0.0 D2 default, gitignored renders, and hooks

**Purpose.** Upgrade `design:project-docs` (breaking major bump `6.1.0` -> `7.0.0`) so D2 (`--layout elk --sketch`) under `docs/diagrams/<name>.d2` is the default, `d2-clean` and `mermaid` are configurable via `.agents/policy.md`, `docs/generated/` is gitignored and rendered offline without CDN, and git hooks / flake checks enforce source-only validation and local refresh.
**Architecture.**

- Policy config in `.agents/policy.md`: `docs.diagrams.format` (`d2-sketch` default | `d2-clean` | `mermaid`), `docs.diagrams.dir` (`docs/diagrams` default).
- `validate_docs.py`: replaces `_has_mermaid_block`-only rule with format-aware diagram check (in D2 modes, requires at least one relative Markdown link to an existing non-empty `.d2` file inside `docs.diagrams.dir`, runs static icon/import scan, `d2 validate`, and `d2 fmt --check`; in `mermaid` mode, requires non-empty ` ```mermaid ` fence). Adds rules `generated-not-gitignored` (verifies `.gitignore` ignores `docs/generated/`) and `generated-tracked` (`AV-6`: fails if `git ls-files docs/generated` is non-empty, printing the `git rm -r --cached docs/generated` migration command).
- `render_docs.py`: compiles referenced `.d2` files and the auto-generated component dependency graph (emitted as `.d2` in D2 modes, Mermaid in `mermaid` mode) via `visualization:d2` (`d2_cli.py` + `d2_viewer.py`) into gitignored offline `docs/generated/index.html` (zero jsDelivr CDN in D2 modes!) with per-diagram `--salt` (`AV-2`) and transitive hash cache `docs/generated/.render-cache.json` (`AV-5`). `--check` validates + test-compiles with `--no-cache` + runs staleness update triggers (no committed byte-diff on `docs/generated/`). `--pr-summary` emits commit-pinned GitHub links to changed `docs/diagrams/*.d2` files and bounded fenced ` ```d2 ` blocks (`D9`).
- `install_hook.sh`: updates `pre-commit` to run `validate_docs.py` on staged index AND refresh local gitignored `docs/generated/` (warning and skipping local render on exit 3 `D2Unavailable`); updates `pre-push` and printed Nix `flake.nix` snippet to run `validate_docs.py` + `render_docs.py --check` and include `d2_cli.py` + `d2_viewer.py` in the `ci/` bundle check.
- Updates `plugin.json` (`7.0.0`), `SKILL.md`, `references/{contract.md,diagrams.md,enforcement.md,flow.md}`, and pytest suites.
  **Interfaces.** Input: project directory + `.agents/policy.md` · Output: exit codes `0/1/2/3`, gitignored `docs/generated/{index.html,architecture.md,.render-cache.json}`, PR summary markdown · Config surface: `docs.diagrams.format`, `docs.diagrams.dir`, `docs.components.*`.
  **Satisfies:** REQ-3, REQ-5, REQ-7, REQ-9, REQ-10.
  **Blocked by:** 3
  **Blocks:** 6

Verification (positive) tests:

| Test                                               | Setup / Inject                                                                                                                                                              | Expected result                                                                                                                                                       |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| D2 default doc validation & offline HTML render    | Given a repo with `docs/overview.md` linking `diagrams/context.d2`, `.gitignore` containing `docs/generated/`, and an ADR, when `validate_docs.py` and `render_docs.py` run | Both exit 0; `docs/generated/index.html` embeds sanitized D2 sketch SVG with zero `cdn.jsdelivr.net` references and unique `--salt` per diagram (`AV-2`).             |
| Configurable `d2-clean` and `mermaid`              | Given `.agents/policy.md` with `docs.diagrams.format: d2-clean`, then `mermaid`                                                                                             | `d2-clean` compiles without `--sketch`; `mermaid` accepts inline Mermaid blocks as before.                                                                            |
| Incremental cache invalidation (`AV-5`)            | Given `render_docs.py` run twice unchanged, then editing an `@import`ed `.d2` fragment                                                                                      | Second run hits `.render-cache.json` (0 `d2` calls); editing the imported fragment invalidates and recompiles only affected diagrams.                                 |
| `pre-commit` local refresh & `--pr-summary` (`D9`) | Given a temp git repo with `install_hook.sh` installed and a commit changing `docs/diagrams/context.d2`                                                                     | Commit succeeds, refreshes gitignored `docs/generated/index.html`, and `--pr-summary` links `docs/diagrams/context.d2` at HEAD SHA with zero `docs/generated/` links. |

Adversarial (negative) tests:

| Test                                                          | Setup / Inject                                                              | Expected result                                                                                                                           |
| ------------------------------------------------------------- | --------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Tracked `docs/generated/` rejected (`AV-6`)                   | Given a repo with `docs/generated/index.html` tracked in Git index          | `validate_docs.py` exits 1 with rule `generated-tracked` and prints `git rm -r --cached docs/generated`.                                  |
| Missing `.gitignore` rule rejected                            | Given a repo whose `.gitignore` omits `docs/generated/`                     | `validate_docs.py` exits 1 with rule `generated-not-gitignored`.                                                                          |
| Broken `.d2` or remote icon rejected                          | Given `docs/diagrams/bad.d2` with syntax error or `icon: https://...`       | `validate_docs.py` and `render_docs.py --check` exit 1 naming the file and rule.                                                          |
| Missing `d2` in `pre-commit` vs `pre-push`/`--check` (`AV-4`) | Given `PATH` with no `d2` and `D2_NO_NIX=1`                                 | `pre-commit` emits explicit warning and skips local render; `render_docs.py --check` (`pre-push`/CI) exits non-zero (never silent green). |
| Path traversal diagram link in Markdown                       | Given `overview.md` containing a Markdown link targeting `../../outside.d2` | `validate_docs.py` rejects the link with a safety finding.                                                                                |

## Block 5: `organization:atlas` D2 default HTML backend and `@import` exporter

**Purpose.** Wire `organization:atlas` (`8.6.2` -> `8.7.0`) to default `/tmp` offline HTML views to D2 (`--layout elk --sketch`) via `visualization:d2` while keeping `d2-clean`, legacy `svg`, and `mermaid` configurable, add an Atlas IR-to-D2 projector and `@import` repo exporter preserving human edits, and leave terminal 68-col inline boxes and `organization:status` untouched.
**Architecture.**

- New `scripts/ir_to_d2.py`: projects validated Canonical Atlas Graph IR v1 (`atlas_ir.validate_ir`) into deterministic D2 source: `parent` containment -> nested containers, multi-layer views -> D2 `layers`, overlays (`diff`, `risk`, `live`, `memory`) -> semantic D2 `classes` using stroke colors, border dashes, and text badges (no hardcoded light-only background hex fills per `terrastruct/d2#831`), provenance -> `tooltip` and safe repo-relative `link`. Runs `atlas_ir.scrub_secrets()` on every emitted label/tooltip.
- Repo export in `atlas_build.py --export-docs [DIR] [--name SLUG] [--overwrite]`: atomically writes `docs/diagrams/_generated/<slug>.d2` from IR, and writes `docs/diagrams/<slug>.d2` containing `...@_generated/<slug>.d2` + curation stub **only when absent** (or when `--overwrite` is explicitly given).
- `render_view.py` + `atlas_build.py --render`: add `--backend d2|d2-clean|svg|mermaid` (precedence: CLI flag > `.agents/atlas/config.yaml` `html_backend` > default `d2` with `sketch=True, layout="elk"`). When backend is `d2`/`d2-clean`, delegates compilation + sanitization + HTML rendering to `visualization:d2` (`d2_cli` + `d2_viewer`) and writes mode `0600` output into the existing randomized `0700` per-repo/branch `/tmp` directory. If `D2Unavailable`, falls back to legacy `render_graph_svg` with an explicit stderr warning (`warning: d2 unavailable; fell back to legacy SVG`).
- Terminal `--check-width --max-cols 68`, `pr_summary.py` compact Mermaid, and `organization/skills/status/` remain untouched.
- Updates `organization/.claude-plugin/plugin.json` (`8.7.0`), `SKILL.md`, `references/{config.md,visual-rules.md}`, and pytest suites.
  **Interfaces.** Input: Canonical Atlas Graph IR v1 JSON, `--backend`, `--export-docs`, `.agents/atlas/config.yaml` · Output: `/tmp` `file://` HTML URI (mode `0600` in `0700` dir) and/or `docs/diagrams/{_generated/,}<slug>.d2` · Config surface: `.agents/atlas/config.yaml` (`html_backend`, `d2_layout`, `d2_sketch`, `docs_dir`), `ATLAS_HTML_BACKEND`.
  **Satisfies:** REQ-3, REQ-4, REQ-5, REQ-6, REQ-7, REQ-8, REQ-9.
  **Blocked by:** 3
  **Blocks:** 6

Verification (positive) tests:

| Test                              | Setup / Inject                                                                                                                                             | Expected result                                                                                                                                                                         |
| --------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| IR-to-D2 projection & compilation | Given a multi-lens Atlas IR JSON with nested `parent` containers, L0-L2 layers, and `diff`/`risk` overlays, when `ir_to_d2.py` + `render_view.py --ir` run | Emits valid `.d2` that passes `d2 validate`, compiles via ELK sketch into sanitized offline HTML in a `0700`/`0600` `/tmp` dir, with zero hardcoded light-only hex `style.fill` values. |
| `@import` human-edit preservation | Given `atlas_build.py --export-docs` run once, human edits added to `docs/diagrams/atlas.d2`, then `--export-docs` run again on updated IR                 | `docs/diagrams/_generated/atlas.d2` reflects new IR; curated `docs/diagrams/atlas.d2` is byte-identical and compiles cleanly with both generated nodes and human annotations.           |
| Backend override precedence       | Given `.agents/atlas/config.yaml` setting `html_backend: svg` and CLI flag `--backend d2-clean`                                                            | CLI flag wins (`d2-clean`, no `--sketch`); without flag, config `svg` wins; without either, defaults to `d2` sketch ELK.                                                                |
| Terminal & status invariance      | Given `--check-width --max-cols 68` on 70-col text and existing `organization/skills/status/tests`                                                         | `--check-width` still exits 1 on line >68 cols; all `status` tests pass untouched.                                                                                                      |

Adversarial (negative) tests:

| Test                                           | Setup / Inject                                                                         | Expected result                                                                                                                                                                |
| ---------------------------------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Missing `d2` degrades visibly (`AV-4`)         | Given `render_view.py --ir` run with no `d2` and `D2_NO_NIX=1`                         | Emits explicit stderr warning `warning: d2 unavailable; fell back to legacy SVG` and still writes a valid sanitized legacy SVG HTML view (exit 0, observable degraded notice). |
| Secret scrubbing in IR-to-D2                   | Given an IR node summary containing a GitHub token `ghp_...` or private key header     | `atlas_ir.validate_ir` rejects it before export; if passed to `scrub_secrets`, emitted `.d2` contains `[REDACTED:...]` and never the raw secret.                               |
| `--overwrite` required to replace curated file | Given existing `docs/diagrams/atlas.d2` without `--overwrite`, then with `--overwrite` | Without flag, curated file is never touched; only explicit `--overwrite` replaces it atomically (`AV-7`).                                                                      |
| Unsafe provenance path rejected                | Given IR node with provenance `../../../etc/shadow`                                    | Rejected by `atlas_ir.validate_ir` before any `.d2` link is emitted.                                                                                                           |

## Block 6: Repo registry, Nix flake checks, and cross-plugin integration gate

**Purpose.** Register `visualization` in the `Teebor-Choka/skills` marketplace and README, wire `pkgs.d2` into Nix check sandboxes and devShell, add a cross-plugin byte-sync / integration check, and verify the entire repository passes `nix flake check`.
**Architecture.**

- `.claude-plugin/marketplace.json`: add `visualization` (`source: "./engineering/tools/visualization"`, `version: "0.1.0"`), bump `design` -> `7.0.0`, `organization` -> `8.7.0`, top-level `metadata.version` -> `9.2.0`.
- `README.md`: add `visualization` / `d2` row in the Skills table.
- `flake.nix`: add `pkgs.d2` to `checks.tests`, `checks.organization-tests`, and `devShells.default`; copy `engineering/tools/visualization` into `$SKILLS_PUBLIC/engineering/tools/visualization` inside `checks.organization-tests` (mirroring existing `ows` and `policy` wiring on lines 358-361); add `visualization-sync` check verifying any vendored `d2_cli.py`/`d2_viewer.py` copies match `engineering/tools/visualization/skills/d2/scripts/` byte-for-byte.
  **Interfaces.** Input: Blocks 0-5 merged on `main` · Output: green `nix flake check`, `check-marketplace.py`, `validate-skills.py` · Config surface: `flake.nix` check attributes.
  **Satisfies:** REQ-1, REQ-8, REQ-9, REQ-10.
  **Blocked by:** 4, 5
  **Blocks:** none

Verification (positive) tests:

| Test                            | Setup / Inject                                                                                                 | Expected result                                                                                                                                                             |
| ------------------------------- | -------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Marketplace & skill validation  | Given updated `marketplace.json` and `README.md`, when `check-marketplace.py .` and `validate-skills.py .` run | Both exit 0; `visualization` (`d2`), `design` (7.0.0), and `organization` (8.7.0) register cleanly.                                                                         |
| Full hermetic `nix flake check` | Given `nix flake check` run in Nix sandbox (zero network)                                                      | `formatting`, `skills-validate`, `marketplace-json`, `plugins-normalize`, `shellcheck`, `organization-tests`, `tests`, and `visualization-sync` all exit 0 using `pkgs.d2`. |

Adversarial (negative) tests:

| Test                         | Setup / Inject                                                                         | Expected result                                                    |
| ---------------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Vendored script drift caught | Given a 1-byte edit to a vendored `d2_cli.py` copy without updating `visualization:d2` | `visualization-sync` check exits non-zero naming the drifted file. |
| Version mismatch caught      | Given mismatched `plugin.json` vs `marketplace.json` version                           | `check-marketplace.py` / `plugins-normalize` fails cleanly.        |

## Escalation appendix

Never hand-build a pipeline. Off-the-shelf options, each matched to a different shortfall:

| Tool                                     | License                        | Adds                                                                 | Cost                          | Reach for it when                                                                            |
| ---------------------------------------- | ------------------------------ | -------------------------------------------------------------------- | ----------------------------- | -------------------------------------------------------------------------------------------- |
| `pkgs.d2` (`--layout elk`)               | MPL-2.0                        | Hierarchical ELK auto-layout, sketch mode, sequence/SQL/class/layers | 19.5 MiB binary               | Default engine (already chosen)                                                              |
| `d2` TALA plugin                         | Proprietary / source-available | Organic architecture layout                                          | Commercial license / non-free | Only if ELK layout proves unreadable on >100-node topologies and user approves non-free tool |
| `nh3` / `bleach` (or stdlib safe subset) | MIT / Apache-2.0               | Safe HTML sanitization inside SVG `<foreignObject>`                  | Extra dependency              | Only if users demand rich `                                                                  | md ... | ` Markdown nodes inside D2 SVGs |
| `likec4`                                 | MIT                            | Interactive C4 web app + saved GUI drag-and-drop layout snapshots    | Node runtime                  | Only if human GUI drag-and-drop layout persistence becomes mandatory for C4 models           |

## Acceptance criteria

End-to-end verification and observability criteria (`references/execution.md` — criteria and signals only; deployment/execution belongs to the `deploy` / `implement` stages):

1. **Readiness vs correctness:** Every plugin manifest validates (`check-marketplace.py`, `validate-skills.py`, `plugins-normalize`) AND every positive + adversarial test in Blocks 0-6 passes with real `pkgs.d2` v0.7.1 AND stubbed unavailable-`d2` environments.
2. **Hinge gate (`OI-1` + `OI-2`):**
   - `d2 v0.7.1` multi-board fixture (`layers` + `scenarios` + `steps`) compiles deterministically into `BoardBundle` and renders navigable offline HTML with zero CSP console violations in a browser (`font-src data:;` + `img-src data:;`).
   - 50-node Atlas IR graph compiles in <3 s (`--layout elk --sketch --bundle`) on `aarch64-darwin` and `x86_64-linux`; 100-node graph completes well within the 30 s timeout. _(Exact 50/100-node numbers are OPEN until the Block 1/5 pilot benchmark records them.)_
3. **Observable failure signals (no silent no-ops):**
   - Missing `d2` produces structured `skipped-no-d2` (exit 3 in `d2_tool.py`, warning + fallback in Atlas `/tmp` view, warning + skip render in `pre-commit`, hard fail exit 1 in `pre-push`/CI).
   - Remote icon URL or `@import` escape exits 2 before spawning `d2`.
   - Tracked `docs/generated/` exits 1 with `generated-tracked` and exact migration command.
4. **Constraints for deploy/CI stage:** Idempotent hooks (`install_hook.sh`), 30 s per-diagram compile wall-clock cap, zero network access inside `nix flake check` sandbox, zero credentials in any `.d2`/HTML output.
