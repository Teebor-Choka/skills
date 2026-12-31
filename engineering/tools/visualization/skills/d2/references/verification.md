# Visual Verification Protocol

Protocol for verifying D2 diagrams before committing or embedding in documentation. Ensures structural soundness, theme readability, and graceful degradation.

## Automated Verification Loop

Run the automated checks before visual inspection:

```bash
# Full static gate (scan, validate, format check, compile)
python3 scripts/d2_tool.py check path/to/diagram.d2

# Render sanitized SVG, rasterize to PNG, and render interactive HTML viewer
python3 scripts/d2_tool.py render-svg path/to/diagram.d2 --out /tmp/diagram.svg
rsvg-convert /tmp/diagram.svg -o /tmp/diagram.png  # or: nix run nixpkgs#librsvg -- /tmp/diagram.svg -o /tmp/diagram.png
python3 scripts/d2_tool.py render-html path/to/diagram.d2 --out /tmp/diagram.html
```

## Structural and Visual Inspection Checklist

Inspect the rasterized PNG with the host's image reader (or open the compiled HTML in a browser) against this checklist before presenting or embedding the diagram:

1. **Hierarchy and containment**:
   - Verify that all child elements reside fully within their enclosing container boundaries.
   - Confirm container labels do not collide with child node borders or incoming arrows. For nested containers with multiple top-entry arrows, set `label.near: outside-top-left` to move the title clear of vertical edges.

2. **Edge readability and routing**:
   - Verify that arrows clearly indicate flow direction and avoid unnecessary crossings (reorder sibling nodes inside containers when two outgoing edges cross).
   - Check that connection labels do not sit over arrow strokes, container borders, arrowheads, or adjacent shapes.
   - Keep edge and `sequence_diagram` labels short and wrapped onto 2 lines (`\n`, <=30 chars per line) so D2's `<mask>` knockout stays centered and clear of lifelines and arrowheads.
   - Confirm bidirectional arrows (`<->`) display cleanly instead of creating long return loops around outer containers.

3. **Dark mode contrast (`terrastruct/d2#831`)**:
   - Click the theme toggle in the HTML viewer header to switch between light mode (theme `0`) and dark mode (theme `200`).
   - Confirm all text labels, node borders, and connection arrows remain legible in both modes.
   - Verify no nodes disappear against dark backgrounds due to hardcoded light fills.

4. **Multi-board tab navigation**:
   - For diagrams with `layers`, `scenarios`, or `steps`, check that the board navigation tabs render in the viewer.
   - Click each tab to verify that the active view updates and preserves pan and zoom state.

5. **Tooltips and links**:
   - Hover over nodes to verify that tooltips display accurate summaries.
   - Click links to confirm they navigate to valid destinations with `rel="noopener noreferrer"`.

## Explicit Skip and Degradation Handling

When automated or visual verification cannot run due to missing dependencies or headless environments:

1. **Missing `d2` binary (`D2Unavailable`)**:
   - If `d2` is not installed on `PATH` and Nix fallback is absent, `d2_tool.py` exits with code 3.
   - Report an explicit skip notice: `skipped-no-d2: d2 compiler unavailable; skipped diagram render`.
   - Never report success or produce empty files when compilation is skipped.

2. **Headless or terminal-only environments**:
   - When an interactive browser is not available, rasterize the compiled SVG with `rsvg-convert` (`nix run nixpkgs#librsvg`) and inspect the resulting PNG with the host's image reader.
   - If neither a rasterizer nor an image reader is available, report the visual check as not run, verify exit code 0 from `d2_tool.py check` plus a non-empty `<svg>` root, and log the generated `file:///tmp/.../diagram.html` path for human review.
