# Test methodology: D2 Visualization Skill and Docs/Atlas Integration

- **Two classes per block:** verification (positive: did we build the requirement) and adversarial (negative: does it survive hostile or missing inputs). Every requirement carrying MUST gets a verification row; every MUST NOT gets an adversarial row.
- **Assert the bad behaviour explicitly.** A missing binary, remote icon fetch, path traversal, `<foreignObject>` injection, tracked `docs/generated/` file, or unformatted `.d2` file MUST produce an observable non-zero exit code or explicit stderr warning. A silent pass is a test failure.
- **Capability checks:**
  - `Cimg` (present-in-image / static): `pkgs.d2` present in `flake.nix` check `nativeBuildInputs`; all 5 scripts present beside `install_hook.sh`; `visualization` registered in `marketplace.json`.
  - `Crun` (active-at-runtime / live): `resolve_d2()` runs `d2 --version` and checks exit 0 + version output; compiled SVG contains embedded WOFF font data URI and passes `sanitize_d2_svg()` without losing `@font-face` or local `<image>`.
- **Fault-injection catalogue:**

| Block | Inject                                                                                                                                                                                 | Must observe                                                                                                                                                                  |
| ----- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0     | `board-bundle` JSON with `board.id = "../escape"` or missing `svg`                                                                                                                     | Schema validation fails naming the violating field.                                                                                                                           |
| 1     | Direct and transitive `@import` remote `icon: https://...`, `../` traversal, symlink outside root, `@import` cycle, sleeping stub `d2` (>timeout), empty `PATH` + `D2_NO_NIX=1`        | `SafetyError` before spawning `d2` for icon/path/cycle; subprocess killed + `CompileTimeoutError` on hang; `D2Unavailable` on missing binary.                                 |
| 2     | `<script>`, `onclick`, `<foreignObject>`, `javascript:`/`file:`/`data:text/html` links, external `<image href="https://...">`, CSS `@import` / external `url()`, symlink output target | All unsafe tags/attrs/URLs stripped while WOFF `@font-face` and local `data:image/` survive; symlink write raises `ViewerError`.                                              |
| 3     | Unformatted `.d2`, remote icon `.d2`, empty `PATH` + `D2_NO_NIX=1`                                                                                                                     | `d2_tool.py check` exits 1 on bad fmt; `render-html` exits 2 on remote icon and exits 3 with `skipped-no-d2` when `d2` is absent.                                             |
| 4     | Tracked `docs/generated/index.html`, missing `.gitignore` entry, syntax-broken `.d2`, `../../outside.d2` link, missing `d2` in `pre-commit` vs `pre-push`/`--check`                    | `validate_docs.py` exits 1 with `generated-tracked` / `generated-not-gitignored` / safety rule; `pre-commit` warns and skips render; `render_docs.py --check` exits non-zero. |
| 5     | Missing `d2` during `render_view.py --ir`, GitHub token in IR node summary, re-running `--export-docs` over human-edited `docs/diagrams/atlas.d2`, `../../../etc/shadow` provenance    | Explicit stderr fallback warning + valid legacy SVG HTML; secret rejected/redacted; curated `.d2` untouched without `--overwrite`; bad provenance rejected.                   |
| 6     | 1-byte mutation in a vendored `d2_cli.py` copy; version mismatch between `plugin.json` and `marketplace.json`                                                                          | `nix flake check` fails on `visualization-sync` and `marketplace-json`.                                                                                                       |

## Acceptance gate

The package is accepted for rollout when ALL of the following pass on `Teebor-Choka/skills`:

1. **All 7 blocks GREEN:** Every verification and adversarial test in Blocks 0-6 passes under `nix flake check` on `aarch64-darwin` and `x86_64-linux` (zero network inside Nix sandbox).
2. **Hinge gate (`OI-1` + `OI-2`):**
   - Multi-board fixture (`layers` + `scenarios` + `steps`) compiles cleanly with `d2 v0.7.1`, embeds all boards into offline HTML with interactive tab switching, and shows zero browser CSP violations (`font-src data:;` + `img-src data:;`).
   - Pilot ELK latency benchmark: 50-node Atlas IR graph compiles in <3 s (`--layout elk --sketch --bundle`); 100-node graph compiles within the 30 s timeout. _(Status: OPEN until Block 1/5 pilot run records actual measurements.)_
3. **Repo conformance:** `python3 scripts/check-marketplace.py .`, `python3 scripts/validate-skills.py .` (0 warnings, `SKILL.md` < 8 KB), and `nix flake check` all exit 0.

**Eval baseline (before dispatch).** Block 3 establishes a deterministic 8-fixture eval suite (context, nested fleet, sequence, `sql_table`, `class`, grid, multi-board `layers`/`scenarios`/`steps`, and 50-node synthetic IR) recording pass/fail, output SVG validity, zero CSP/sanitizer regressions, and compile latency. Blocks 4, 5, and 6 re-run this baseline; any regression blocks merge.
