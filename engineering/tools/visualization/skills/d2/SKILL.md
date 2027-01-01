---
name: d2
description: >-
  Author, validate, format, and render D2 architecture and software diagrams into zero-network
  offline HTML views and sanitized SVGs with hierarchical layout and sketch styling.
license: MIT
compatibility: any
metadata:
  version: "0.1.0"
---

# visualization:d2

Author, validate, format, and render D2 diagrams into zero-network offline HTML viewers and sanitized SVGs.

## When to trigger

- Creating or updating system architecture diagrams, container models, and component boundaries.
- Generating sequence flows, SQL table relational schemas, or UML class diagrams.
- Structuring grid service maps or multi-board architecture views with layers, scenarios, or steps.
- Compiling D2 source files into interactive offline HTML viewers with pan, zoom, and theme toggling.
- Validating or formatting `.d2` files in pre-commit hooks, CI workflows, or project documentation trees.

## When NOT to trigger

- Terminal inline box diagrams (at most 68 columns Unicode box art stays formatted for the terminal).
- Publication SVGs, animations, or marketing graphics.
- Inline Mermaid code fences where D2 is not configured or requested.

## CLI commands

The `d2_tool.py` script (`engineering/tools/visualization/skills/d2/scripts/d2_tool.py`) provides the primary CLI interface:

```bash
# Full validation and formatting gate
python3 scripts/d2_tool.py check path/to/diagram.d2

# Validate syntax and static safety rules
python3 scripts/d2_tool.py validate path/to/diagram.d2

# Format source in-place (or verify with --check)
python3 scripts/d2_tool.py fmt path/to/diagram.d2
python3 scripts/d2_tool.py fmt path/to/diagram.d2 --check

# Render self-contained offline HTML viewer
python3 scripts/d2_tool.py render-html path/to/diagram.d2 --out /tmp/diagram.html

# Render sanitized standalone SVG
python3 scripts/d2_tool.py render-svg path/to/diagram.d2 --out path/to/diagram.svg
```

### Exit codes

- `0`: Success (validation passed, formatting clean, or compilation successful).
- `1`: Validation error, unformatted `.d2` under `--check`, or compilation failure.
- `2`: Safety violation (path traversal, symlink escape, cyclic import, disallowed remote icon URL) or invalid CLI usage.
- `3`: `d2` binary unavailable (`skipped-no-d2`).

## Styling and layout defaults

- **Layout engine**: ELK (`--layout elk`) is the default hierarchical layout engine. Use `--layout dagre` when a directed acyclic graph layout is preferred.
- **Visual style**: Hand-drawn sketch aesthetic (`--style sketch`) is enabled by default. Pass `--style clean` for formal un-sketched lines.
- **Themes**: Compiles with Neutral Default (theme `0`) for light mode and Dark Mauve (theme `200`) for dark mode.
- **Contrast rule**: Do not hardcode light-only fill hexes (such as `style.fill: "#ffffff"`). Use semantic stroke colors, border dashes, and badges to preserve readability across themes (`terrastruct/d2#831`). See `references/d2-language.md`.

## Binary resolution

The CLI discovery chain resolves the executable prefix in order:

1. `D2_BIN` environment variable (if set and executable).
2. System `PATH` lookup (`shutil.which("d2")`).
3. Nix fallback via `shutil.which("nix")` running `nix run nixpkgs#d2 --` (skipped if `D2_NO_NIX=1`).
4. If none are available, raises `D2Unavailable` and exits with code 3 (`skipped-no-d2`), leaving input `.d2` untouched and writing no broken output files.

## Zero-network offline safety

- **Icon confinement**: Pre-compile scanning rejects `http://`, `https://`, and `ftp://` icon URLs across the transitive `@import` graph. Pass `--allow-remote-icons` only when explicitly requested.
- **Local assets**: Local icons (`icon: ./assets/app.svg`) are resolved against the workspace root, checked against symlink escapes, and bundled directly into the SVG output (`--bundle`).
- **Content Security Policy**: Offline HTML viewers enforce strict CSP (`default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;`).
- **Sanitization**: Prohibits `<script>`, `<foreignObject>`, inline event handlers, and external CSS `url()` calls.

## Visual verification workflow

Always inspect rendered output after authoring or modifying D2 diagrams:

1. Run `d2_tool.py check <file.d2>` to catch syntax and formatting issues.
2. Compile with `d2_tool.py render-svg <file.d2> --out /tmp/.../<slug>.svg` and `d2_tool.py render-html <file.d2> --out /tmp/.../<slug>.html`.
3. Rasterize the compiled SVG to PNG (`rsvg-convert <file.svg> -o <file.png>` or `nix run nixpkgs#librsvg -- <file.svg> -o <file.png>`) and open the PNG with the host's image reader before sharing or embedding.
4. Follow the inspection checklist in `references/verification.md` to verify zero arrow-through-text overlaps, clean container headers, zero avoidable edge crossings, theme contrast, and multi-board tabs. Iterate on labels (`\n` 2-line wrap, <=30 chars/line) or node ordering until the rendered PNG is clean.
5. If `d2` is not available on the host, report an explicit `skipped-no-d2` notice rather than a silent pass.

## Reference guides

- `references/d2-language.md`: Concise syntax idioms for containers, sequences, SQL tables, class diagrams, grids, multi-board views, and dark mode contrast.
- `references/verification.md`: Mandatory visual inspection protocol and degradation handling.
- `references/contracts.md`: Normative interface, theme, CLI, and security contracts.
