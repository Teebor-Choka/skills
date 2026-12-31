"""D2 CLI resolver, static safety scanner, and multi-board compiler.

Standard library Python 3.13+ only. Zero third-party dependencies.
Normative contract: engineering/tools/visualization/skills/d2/references/contracts.md
Schema: engineering/tools/visualization/skills/d2/schemas/board-bundle.schema.json
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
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


_SEMVER_RE = re.compile(r"v?\d+\.\d+\.\d+")
_ICON_RE = re.compile(
    r"""(?is)(?:^|[\s;.{])icon\s*:\s*("""
    r"""\|{1,}[a-zA-Z0-9_-]*[ \t]*\n?[\s\S]*?\n?[ \t]*\|{1,}"""
    r"""|"{3}[\s\S]*?"{3}"""
    r"""|'{3}[\s\S]*?'{3}"""
    r'''|"(?:[^"\\]|\\.)*"'''
    r"""|'(?:[^'\\]|\\.)*'"""
    r"""|[^\s;{}]+"""
    r""")"""
)
_REMOTE_ICON_RE = _ICON_RE
_IMPORT_RE = re.compile(r"""(?:^|[\s:])(?:\.\.\.)?@["']?([^\s"';{}]+)["']?""")


def _unwrap_icon_value(raw: str) -> str:
    s = raw.strip()
    if s.startswith("|"):
        m = re.match(r"^(\|{1,})([a-zA-Z0-9_-]*)\s*\n?([\s\S]*?)\n?\s*\1$", s)
        if m:
            return m.group(3).strip()
        s = re.sub(r"^\|+[a-zA-Z0-9_-]*", "", s)
        s = re.sub(r"\|+$", "", s)
        return s.strip()
    if (s.startswith('"""') and s.endswith('"""')) or (s.startswith("'''") and s.endswith("'''")):
        return s[3:-3].strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1].strip()
    return s


def _check_crun(cmd_prefix: list[str]) -> bool:
    """Capability check Crun: executes <binary> --version, verifies exit 0 and semver."""
    try:
        proc = subprocess.run(
            cmd_prefix + ["--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return False
        output = f"{proc.stdout}\n{proc.stderr}"
        return bool(_SEMVER_RE.search(output))
    except (subprocess.SubprocessError, OSError):
        return False


def resolve_d2() -> list[str]:
    """Resolve d2 executable prefix (PATH -> nix run nixpkgs#d2 --) with Crun check."""
    d2_bin = os.environ.get("D2_BIN")
    if d2_bin and _check_crun([d2_bin]):
        return [d2_bin]

    which_d2 = shutil.which("d2")
    if which_d2 and _check_crun([which_d2]):
        return [which_d2]

    if os.environ.get("D2_NO_NIX") != "1" and shutil.which("nix"):
        nix_prefix = ["nix", "run", "nixpkgs#d2", "--"]
        if _check_crun(nix_prefix):
            return nix_prefix

    raise D2Unavailable("d2 binary is unavailable on PATH or via nix run nixpkgs#d2")


def atomic_write(
    target_path: Path | str,
    content: str | bytes,
    mode: int = 0o644,
) -> Path:
    """Atomically write content to target_path, refusing symlinks."""
    target = Path(target_path)
    abs_target = Path(os.path.abspath(target))

    allowlisted_roots = {Path("/tmp"), Path("/var")}
    current = Path(abs_target.root)
    for part in abs_target.parts[1:]:
        current = current / part
        if current in allowlisted_roots and current != abs_target:
            continue
        if current.is_symlink():
            raise SafetyError(f"Refusing to write through symlink path component: {current}")

    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.parent / f".tmp_{target.name}_{os.getpid()}_{time.time_ns()}"
    try:
        if isinstance(content, bytes):
            temp_path.write_bytes(content)
        else:
            temp_path.write_text(content, encoding="utf-8")
        temp_path.chmod(mode)
        os.replace(temp_path, target)
        return target
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def scan_d2_tree(
    entry_path: Path | str,
    workspace_root: Path | str,
    allow_remote_icons: bool = False,
) -> set[Path]:
    """Recursively scan @imports and icons. Enforce root confinement and offline safety."""
    root = Path(workspace_root).resolve()
    entry = Path(entry_path)
    if not entry.is_absolute():
        entry = root / entry

    if entry.is_symlink():
        target = entry.resolve()
        if not target.is_relative_to(root):
            raise SafetyError(f"Symlink escape: '{entry}' points outside workspace root '{root}'")
        if not target.is_file():
            raise SafetyError(f"Symlink target is not a regular file: '{entry}' -> '{target}'")

    resolved_entry = entry.resolve()
    if not resolved_entry.is_relative_to(root):
        raise SafetyError(f"Path traversal: '{entry}' resolves outside workspace root '{root}'")
    if not resolved_entry.is_file():
        raise SafetyError(f"Entry file does not exist or is not a regular file: '{entry}'")

    visited: set[Path] = set()
    call_stack: list[Path] = []

    def _scan(current: Path) -> None:
        if current in call_stack:
            cycle_chain = " -> ".join(p.name for p in call_stack + [current])
            raise SafetyError(f"Cyclic @import detected: {cycle_chain}")
        if current in visited:
            return

        call_stack.append(current)
        try:
            text = current.read_text("utf-8", errors="replace")

            # Strip single-line comments before regex analysis
            lines_clean: list[str] = []
            for line in text.splitlines():
                if "#" in line:
                    lines_clean.append(line.split("#", 1)[0])
                else:
                    lines_clean.append(line)
            stripped = "\n".join(lines_clean)

            for match in _ICON_RE.finditer(stripped):
                raw_val = match.group(1)
                unwrapped = _unwrap_icon_value(raw_val)
                tokens = re.findall(r'[^\s"\'`;{}]+', unwrapped)
                if not tokens and unwrapped:
                    tokens = [unwrapped]

                for tok in tokens:
                    lower_tok = tok.lower()
                    if lower_tok.startswith(("http://", "https://", "ftp://")):
                        if not allow_remote_icons:
                            raise SafetyError(
                                f"Remote icon URL '{tok}' in '{current.name}' rejected (offline safety). "
                                f"Use allow_remote_icons=True to permit."
                            )
                        continue

                    if tok.startswith(("//", "\\\\")):
                        raise SafetyError(
                            f"Protocol-relative icon path '{tok}' in '{current.name}' rejected (offline safety)."
                        )

                    icon_p = Path(tok)
                    if icon_p.is_absolute():
                        target_p = icon_p
                    else:
                        target_p = current.parent / icon_p

                    if target_p.is_symlink():
                        resolved_sym = target_p.resolve()
                        if not resolved_sym.is_relative_to(root):
                            raise SafetyError(
                                f"Symlink escape: icon '{tok}' in '{current.name}' points outside workspace root '{root}'"
                            )
                        if not resolved_sym.is_file():
                            raise SafetyError(
                                f"Symlink target is not a regular file: '{target_p}' -> '{resolved_sym}'"
                            )

                    resolved_p = target_p.resolve()
                    if not resolved_p.is_relative_to(root):
                        raise SafetyError(
                            f"Path traversal: icon '{tok}' in '{current.name}' traverses outside workspace root '{root}'"
                        )
                    if target_p.exists() and target_p.is_dir():
                        raise SafetyError(
                            f"Icon path '{tok}' in '{current.name}' is a directory, not a regular file"
                        )

            for match in _IMPORT_RE.finditer(stripped):
                raw_path = match.group(1).rstrip("\"'")
                import_p = Path(raw_path)
                if import_p.is_absolute() or raw_path.startswith(("/", "\\")):
                    raise SafetyError(f"Absolute import path '{raw_path}' in '{current.name}' is not allowed")

                target_p = current.parent / import_p
                if not (target_p.exists() or target_p.is_symlink()) and not str(import_p).endswith(".d2"):
                    candidate_d2 = current.parent / f"{import_p}.d2"
                    if candidate_d2.exists() or candidate_d2.is_symlink():
                        target_p = candidate_d2

                if target_p.is_symlink():
                    resolved_sym = target_p.resolve()
                    if not resolved_sym.is_relative_to(root):
                        raise SafetyError(f"Symlink escape: '{target_p}' points outside workspace root '{root}'")
                    if not resolved_sym.is_file():
                        raise SafetyError(f"Symlink target is not a regular file: '{target_p}' -> '{resolved_sym}'")

                resolved_p = target_p.resolve()
                if not resolved_p.is_relative_to(root):
                    raise SafetyError(
                        f"Import path '{raw_path}' in '{current.name}' traverses outside workspace root '{root}'"
                    )
                if not resolved_p.is_file():
                    raise SafetyError(
                        f"Imported file '{raw_path}' in '{current.name}' does not exist or is not a regular file"
                    )

                _scan(resolved_p)

            visited.add(current)
        finally:
            call_stack.pop()

    _scan(resolved_entry)
    return visited


def validate_d2(
    source_or_path: str | Path,
    workspace_root: Path | str,
) -> ValidationResult:
    """Validate d2 syntax and static safety rules."""
    root = Path(workspace_root).resolve()
    is_file = (
        isinstance(source_or_path, Path)
        or (isinstance(source_or_path, str) and "\n" not in source_or_path and (root / source_or_path).is_file())
    )

    temp_file: Path | None = None
    if is_file:
        target_p = Path(source_or_path)
        if not target_p.is_absolute():
            target_p = root / target_p
    else:
        fd, tmp_name = tempfile.mkstemp(dir=root, prefix="val_", suffix=".d2")
        os.write(fd, str(source_or_path).encode("utf-8"))
        os.close(fd)
        target_p = Path(tmp_name)
        temp_file = target_p

    try:
        try:
            scan_d2_tree(target_p, root, allow_remote_icons=False)
        except SafetyError as exc:
            return ValidationResult(ok=False, errors=[str(exc)])

        d2_bin = resolve_d2()
        proc = subprocess.run(
            d2_bin + ["validate", str(target_p)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            return ValidationResult(ok=True, errors=[])
        err = proc.stderr.strip() or proc.stdout.strip() or "D2 validation failed"
        return ValidationResult(ok=False, errors=[err])
    finally:
        if temp_file and temp_file.exists():
            temp_file.unlink(missing_ok=True)


def fmt_d2(
    source_or_path: str | Path,
    check_only: bool = False,
) -> FormatResult:
    """Format d2 source using d2 fmt or verify format under check_only."""
    is_path = (
        isinstance(source_or_path, Path)
        or (isinstance(source_or_path, str) and "\n" not in source_or_path and Path(source_or_path).is_file())
    )

    if is_path:
        file_p = Path(source_or_path)
        content = file_p.read_text("utf-8")
    else:
        file_p = None
        content = str(source_or_path)

    d2_bin = resolve_d2()
    proc = subprocess.run(
        d2_bin + ["fmt", "-"],
        input=content,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return FormatResult(ok=False, formatted_text="", changed=False)

    if proc.stdout:
        formatted = proc.stdout
        changed = formatted != content
    else:
        formatted = content
        changed = False
    if not check_only and file_p and changed:
        atomic_write(file_p, formatted)

    return FormatResult(
        ok=(not changed) if check_only else True,
        formatted_text=formatted,
        changed=changed,
    )


def compile_boards(
    source_or_path: str | Path,
    workspace_root: Path | str,
    options: CompileOptions | None = None,
) -> BoardBundle:
    """Compile d2 source into a validated multi-board BoardBundle."""
    if options is None:
        options = CompileOptions()

    root = Path(workspace_root).resolve()
    is_file = (
        isinstance(source_or_path, Path)
        or (isinstance(source_or_path, str) and "\n" not in source_or_path and (root / source_or_path).is_file())
    )

    temp_src: Path | None = None
    if is_file:
        entry_path = Path(source_or_path)
        if not entry_path.is_absolute():
            entry_path = root / entry_path
        source_d2 = entry_path.read_text("utf-8")
    else:
        source_d2 = str(source_or_path)
        fd, tmp_name = tempfile.mkstemp(dir=root, prefix="d2src_", suffix=".d2")
        os.write(fd, source_d2.encode("utf-8"))
        os.close(fd)
        entry_path = Path(tmp_name)
        temp_src = entry_path

    try:
        scan_d2_tree(entry_path, root, allow_remote_icons=options.allow_remote_icons)

        d2_bin = resolve_d2()
        salt = options.salt or hashlib.sha256(source_d2.encode("utf-8")).hexdigest()[:16]
        timeout_s = float(os.environ.get("D2_TIMEOUT", options.timeout_s))

        with tempfile.TemporaryDirectory(dir=root) as temp_dir:
            out_svg = Path(temp_dir) / "board.svg"
            cmd = list(d2_bin) + [
                f"--layout={options.layout}",
                f"--theme={options.theme}",
                f"--dark-theme={options.dark_theme}",
                "--bundle",
                "--no-xml-tag",
                "--omit-version",
                f"--salt={salt}",
            ]
            if options.sketch:
                cmd.append("--sketch")
            cmd.extend([str(entry_path), str(out_svg)])

            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired as exc:
                raise CompileTimeoutError(f"d2 compilation timed out after {timeout_s}s") from exc
            except OSError as exc:
                raise CompileError(f"Failed to execute d2: {exc}") from exc

            if proc.returncode != 0:
                raise CompileError(f"d2 compilation failed (exit {proc.returncode}): {proc.stderr.strip()}")

            boards: list[BoardItem] = []
            if out_svg.is_file():
                boards.append(BoardItem(id="root", label="root", kind="root", svg=out_svg.read_text("utf-8")))
            else:
                board_dir = Path(temp_dir) / "board"
                if not board_dir.is_dir():
                    board_dir = Path(temp_dir)

                svg_files = sorted(board_dir.rglob("*.svg"))
                root_board: BoardItem | None = None
                other_boards: list[BoardItem] = []

                for sf in svg_files:
                    svg_text = sf.read_text("utf-8")
                    rel_p = sf.relative_to(board_dir)
                    if rel_p.name == "index.svg" and len(rel_p.parts) == 1:
                        root_board = BoardItem(id="root", label="root", kind="root", svg=svg_text)
                    else:
                        if len(rel_p.parts) > 1:
                            top_dir = rel_p.parts[0].lower()
                            if "layer" in top_dir:
                                kind = "layer"
                            elif "scenario" in top_dir:
                                kind = "scenario"
                            elif "step" in top_dir:
                                kind = "step"
                            else:
                                kind = "layer"
                            board_id = str(rel_p.with_suffix("")).replace("\\", "/").lower()
                            label = rel_p.stem
                        else:
                            stem = rel_p.stem
                            if re.search(rf"\blayers\s*:\s*\{{[^}}]*\b{re.escape(stem)}\b", source_d2):
                                kind = "layer"
                                board_id = f"layers/{stem.lower()}"
                            elif re.search(rf"\bscenarios\s*:\s*\{{[^}}]*\b{re.escape(stem)}\b", source_d2):
                                kind = "scenario"
                                board_id = f"scenarios/{stem.lower()}"
                            elif re.search(rf"\bsteps\s*:\s*\{{[^}}]*\b{re.escape(stem)}\b", source_d2):
                                kind = "step"
                                board_id = f"steps/{stem.lower()}"
                            else:
                                kind = "layer"
                                board_id = f"layers/{stem.lower()}"
                            label = stem
                        other_boards.append(BoardItem(id=board_id, label=label, kind=kind, svg=svg_text))

                kind_prio = {"root": 0, "layer": 1, "scenario": 2, "step": 3}
                other_boards.sort(key=lambda b: (kind_prio.get(b.kind, 99), b.id))
                boards = ([root_board] if root_board else []) + other_boards

            return BoardBundle(
                schema_version=1,
                source_d2=source_d2,
                style="sketch" if options.sketch else "clean",
                layout=options.layout,
                boards=boards,
            )
    finally:
        if temp_src and temp_src.exists():
            temp_src.unlink(missing_ok=True)
