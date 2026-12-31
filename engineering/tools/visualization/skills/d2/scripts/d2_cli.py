"""D2 CLI resolver, static safety scanner, and multi-board compiler.

Standard library Python 3.13+ only. Zero third-party dependencies.
Normative contract: engineering/tools/visualization/skills/d2/references/contracts.md
Schema: engineering/tools/visualization/skills/d2/schemas/board-bundle.schema.json
"""

from __future__ import annotations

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

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "source_d2": self.source_d2,
            "style": self.style,
            "layout": self.layout,
            "boards": [
                {
                    "id": b.id,
                    "label": b.label,
                    "kind": b.kind,
                    "svg": b.svg,
                }
                for b in self.boards
            ],
        }

    @classmethod
    def from_dict(cls, data: dict) -> BoardBundle:
        return cls(
            schema_version=data["schema_version"],
            source_d2=data["source_d2"],
            style=data["style"],
            layout=data["layout"],
            boards=[
                BoardItem(
                    id=b["id"],
                    label=b["label"],
                    kind=b["kind"],
                    svg=b["svg"],
                )
                for b in data["boards"]
            ],
        )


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
    raise NotImplementedError


def scan_d2_tree(
    entry_path: Path | str,
    workspace_root: Path | str,
    allow_remote_icons: bool = False,
) -> set[Path]:
    """Recursively scan @imports and icons. Enforce root confinement and offline safety."""
    raise NotImplementedError


def validate_d2(
    source_or_path: str | Path,
    workspace_root: Path | str,
) -> ValidationResult:
    """Validate d2 syntax and static safety rules."""
    raise NotImplementedError


def fmt_d2(
    source_or_path: str | Path,
    check_only: bool = False,
) -> FormatResult:
    """Format d2 source using d2 fmt or verify format under check_only."""
    raise NotImplementedError


def compile_boards(
    source_or_path: str | Path,
    workspace_root: Path | str,
    options: CompileOptions | None = None,
) -> BoardBundle:
    """Compile d2 source into a validated multi-board BoardBundle."""
    raise NotImplementedError


def atomic_write(
    target_path: Path | str,
    content: str | bytes,
    mode: int = 0o644,
) -> Path:
    """Atomically write content to target_path, refusing symlinks."""
    raise NotImplementedError
