# Visual Verification Protocol

Protocol for verifying D2 diagrams before committing or embedding in documentation. Ensures structural soundness, theme readability, and graceful degradation.

## Automated Verification Loop

Run the automated checks before visual inspection:

```bash
# Full static gate (scan, validate, format check, compile)
python3 scripts/d2_tool.py check path/to/diagram.d2

# Render interactive HTML viewer
python3 scripts/d2_tool.py render-html path/to/diagram.d2 --out /tmp/diagram.html
```

## Structural and Visual Inspection Checklist

Open the compiled HTML in a browser or inspect the generated SVG output against this checklist:

1. **Hierarchy and containment**:
   - Verify that all child elements reside fully within their enclosing container boundaries.
   - Confirm container labels do not collide with child node borders.

2. **Edge readability and routing**:
   - Verify that arrows clearly indicate flow direction.
   - Check that connection labels do not overlap lines or adjacent shapes.
   - Confirm bidirectional arrows display correctly if specified.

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
   - When an interactive browser or image viewer is not available, verify the compiled SVG structure programmatically:
     - Check exit code 0 from `d2_tool.py check`.
     - Confirm generated SVG contains valid `<svg>` root and non-empty element tree.
     - Log the generated artifact path (`file:///tmp/.../diagram.html`) so it can be reviewed when a browser session is available.
