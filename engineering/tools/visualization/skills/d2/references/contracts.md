# D2 Visualization Contracts

Normative interface specification locking CLI, Python API, schema, theme, and security contracts for `visualization:d2` modules (`d2_cli.py`, `d2_viewer.py`, `d2_tool.py`) and downstream consumers (`design:project-docs`, `organization:atlas`, CI).

## Grounded Theme IDs

Theme IDs and names grounded in `d2 v0.7.1` output from `d2 themes` (closing OI-3):

- Default light theme: `0` (`Neutral Default`)
- Default dark theme: `200` (`Dark Mauve`)

Both light and dark theme flags are passed to `d2` during compilation (`--theme 0 --dark-theme 200`). To prevent dark mode contrast clipping (`terrastruct/d2#831`), generated overlays apply semantic stroke colors, border dashes, and badges rather than hardcoded light-only `style.fill` hex values.

## CLI Resolution and Verification

The CLI discovery chain in `resolve_d2()` follows a fixed precedence:

1. `D2_BIN` environment variable (if set and executable).
2. System `PATH` lookup via `shutil.which("d2")`.
3. Nix fallback via `shutil.which("nix")` executing `nix run nixpkgs#d2 --` (skipped if `D2_NO_NIX=1`).
4. If none are found, raise `D2Unavailable`.

Capability check (`Crun`): `resolve_d2()` executes `<binary> --version` and verifies exit code 0 and presence of a valid semver version string before returning the command prefix. Availability is never inferred from path presence alone.

## Exit Codes

All CLI entrypoints (`d2_tool.py`, `validate_docs.py`, `render_docs.py`, `render_view.py`) adhere to uniform exit codes:

- `0`: Success (validation passed, formatting clean, or compilation successful).
- `1`: Validation error, unformatted `.d2` under `--check`, or compilation failure.
- `2`: Safety violation (path traversal, symlink escape, cyclic import, disallowed remote icon URL) or invalid command line usage.
- `3`: `d2` binary unavailable (`skipped-no-d2`).

Behavior on exit 3:

- Standalone `d2_tool.py`: writes `.d2` source and reports structured `skipped-no-d2` warning.
- `organization:atlas`: falls back to legacy SVG rendering with explicit stderr warning (`warning: d2 unavailable; fell back to legacy SVG`).
- `design:project-docs` in `pre-commit`: runs non-D2 checks, emits warning, and skips local render.
- `design:project-docs` in `pre-push`/CI/`--check`: fails hard (exit non-zero, never silent green).

## Static Scan and Safety Rules

Before invoking `d2`, `scan_d2_tree()` inspects the entry `.d2` file and its recursive `@import` graph:

1. **Workspace confinement:** All `@import` directives (`@path` and spread `...@path`) resolve against `workspace_root` using canonical `Path.resolve()`. Any path traversing outside `workspace_root` or using absolute paths raises `SafetyError`.
2. **Symlink escape:** Symlinks pointing outside `workspace_root` or targeting non-regular files raise `SafetyError`.
3. **Cycle detection:** A visited set tracks resolved file paths across recursive imports. Any cyclic import raises `SafetyError` with the cycle chain before compilation.
4. **Remote icon rejection:** Any `icon:` property specifying `http://`, `https://`, or `ftp://` raises `SafetyError` unless `allow_remote_icons=True` is explicitly passed.

Path traversal and symlink escapes are never overridable.

## Default Compile Flags

Single-board and multi-board compilations use the following flags:

- `--layout elk`: hierarchical layout engine (built-in ELK).
- `--sketch`: hand-drawn aesthetic (omitted when style is `clean`).
- `--theme 0`: Neutral Default light theme.
- `--dark-theme 200`: Dark Mauve dark theme.
- `--bundle`: bundles fonts and local image assets directly into SVG output.
- `--no-xml-tag`: omits XML declaration preamble for clean HTML embedding.
- `--omit-version`: omits D2 version header comment for byte-deterministic output.
- `--salt <hex>`: deterministic SHA-256 derived hex string per diagram to isolate element IDs.
- `--timeout 30`: hard wall-clock cap of 30 seconds per diagram subprocess.

## SVG Sanitization and Content Security Policy

Compiled SVGs pass through `sanitize_d2_svg()` before embedding into HTML:

- **Tag allowlist (`SAFE_SVG_TAGS`):** `svg`, `g`, `path`, `rect`, `circle`, `ellipse`, `line`, `polyline`, `polygon`, `text`, `tspan`, `defs`, `style`, `marker`, `clippath`, `lineargradient`, `radialgradient`, `stop`, `use`, `title`, `desc`, `a`, `image`.
- **Prohibited elements:** `<script>`, `<foreignObject>`, `<iframe>`, `<object>`, `<embed>` are completely removed.
- **Prohibited attributes:** All inline event handlers (`onclick`, `onload`, `onerror`, etc.) are stripped.
- **Link safety (`<a href>`):** Allowed schemes are `https:`, `http:`, `#fragment`, and safe relative paths without `..`. Links automatically receive `rel="noopener noreferrer"`. Dangerous schemes (`javascript:`, `file:`, `data:text/html`) are stripped.
- **Image safety (`<image href>`):** Allowed strictly with `data:image/(png|jpeg|webp|svg+xml);base64,...`. Remote URLs (`http://`, `https://`) and non-image data URIs are removed.
- **Style safety (`<style>`):** Allowed CSS contains embedded `@font-face` with `data:application/font-woff*` or `data:font/*`, and `#fragment` URLs. External `url(...)` and CSS `@import` rules are stripped.

The offline HTML viewer enforces this Content Security Policy via `<meta>` tag:

```text
default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:;
```

## Configuration Keys

Downstream tools read configuration keys without interface drift:

### `.agents/policy.md`

- `docs.diagrams.format`: `d2-sketch` (default) | `d2-clean` | `mermaid`
- `docs.diagrams.dir`: `docs/diagrams` (default)

### `.agents/atlas/config.yaml`

- `html_backend`: `d2` (default) | `d2-clean` | `svg` | `mermaid`
- `d2_layout`: `elk` (default) | `dagre`
- `d2_sketch`: `true` (default) | `false`
- `docs_dir`: `docs/diagrams` (default)

## Atlas `@import` Layout

Atlas exports maintain separation between machine projections and human annotations:

- Machine projection: `docs/diagrams/_generated/<slug>.d2` (projected from Atlas Canonical Graph IR v1, overwritten on export).
- Human curated file: `docs/diagrams/<slug>.d2` (imports `...@_generated/<slug>.d2` using D2 spread syntax, created only if absent, never overwritten unless `--overwrite` is explicitly specified).

## Python API Signatures

Standard library Python 3.13 signatures for `d2_cli.py` and `d2_viewer.py`:

```python
# === d2_cli.py ===
from dataclasses import dataclass, field
from pathlib import Path


class D2Error(Exception):
    """Base error for D2 operations."""


class D2Unavailable(D2Error):
    """Raised when neither PATH d2 nor nix d2 is available."""


class SafetyError(D2Error):
    """Raised on path traversal, symlink escape, import cycle, or remote icon violation."""


class CompileTimeoutError(D2Error):
    """Raised when d2 compilation exceeds timeout."""


class CompileError(D2Error):
    """Raised when d2 returns non-zero during compilation."""


@dataclass(frozen=True)
class CompileOptions:
    layout: str = "elk"  # "elk" | "dagre"
    sketch: bool = True
    theme: int = 0  # Neutral Default
    dark_theme: int = 200  # Dark Mauve
    allow_remote_icons: bool = False
    timeout_s: float = 30.0
    salt: str | None = None


@dataclass(frozen=True)
class BoardItem:
    id: str  # pattern ^(?!.*\.\.)[a-z0-9][a-z0-9._/-]{0,127}$
    label: str
    kind: str  # "root" | "layer" | "scenario" | "step"
    svg: str


@dataclass(frozen=True)
class BoardBundle:
    schema_version: int  # 1
    source_d2: str
    style: str  # "sketch" | "clean"
    layout: str  # "elk" | "dagre"
    boards: list[BoardItem]

    def to_dict(self) -> dict: ...
    @classmethod
    def from_dict(cls, data: dict) -> "BoardBundle": ...


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FormatResult:
    ok: bool
    formatted_text: str = ""
    changed: bool = False


def resolve_d2() -> list[str]:
    """Resolve d2 executable prefix (PATH -> nix run nixpkgs#d2 --) with Crun check."""
    ...


def scan_d2_tree(
    entry_path: Path | str,
    workspace_root: Path | str,
    allow_remote_icons: bool = False,
) -> set[Path]:
    """Recursively scan @imports and icons. Enforce root confinement and offline safety."""
    ...


def validate_d2(
    source_or_path: str | Path,
    workspace_root: Path | str,
) -> ValidationResult:
    """Validate d2 syntax and static safety rules."""
    ...


def fmt_d2(
    source_or_path: str | Path,
    check_only: bool = False,
) -> FormatResult:
    """Format d2 source using d2 fmt or verify format under check_only."""
    ...


def compile_boards(
    source_or_path: str | Path,
    workspace_root: Path | str,
    options: CompileOptions | None = None,
) -> BoardBundle:
    """Compile d2 source into a validated multi-board BoardBundle."""
    ...


# === d2_viewer.py ===
class ViewerError(Exception):
    """Raised on SVG sanitization or viewer HTML rendering error."""


SAFE_SVG_TAGS: frozenset[str] = frozenset(
    {
        "svg",
        "g",
        "path",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "text",
        "tspan",
        "defs",
        "style",
        "marker",
        "clippath",
        "lineargradient",
        "radialgradient",
        "stop",
        "use",
        "title",
        "desc",
        "a",
        "image",
    }
)

CSP_HEADER: str = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src data:; font-src data:;"
)


def sanitize_d2_svg(svg_text: str) -> str:
    """Sanitize D2 SVG: enforce tag allowlist, strip scripts/foreignObject, preserve fonts/icons."""
    ...


def render_viewer_html(
    bundle: BoardBundle | dict,
    title: str = "D2 Diagram",
) -> str:
    """Render self-contained offline HTML viewer with pan/zoom, theme toggle, and CSP."""
    ...


def write_html_atomic(
    target_path: Path | str,
    html_content: str,
    mode: int = 0o600,
) -> Path:
    """Atomically write HTML file with mode permissions, refusing symlinks."""
    ...
```
