"""Connector discovery: which `groom-connector/v1` connector a run loads, and the proof of what it loaded.

Order, first match wins: env `GROOM_CONNECTORS` roots (each holds `<name>/connector.py`), the manifest
`tracker.connector` directory, the plugin `connectors/` directory, the built-in connector. A manifest path must
resolve (symlinks followed) inside an env root or the plugin directory. A connector directory holds `connector.py`
(`API` and `create(profile)`) and `profile.yaml`. Design: `skill-groom-impls/docs/connector-interface.md`.
"""

from __future__ import annotations

import hashlib
import os
import re
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

import connector

ENV = "GROOM_CONNECTORS"
PLAIN_NAME = re.compile(r"[a-z][a-z0-9_-]*")  # a tracker name is a directory name, never a path

_LOADED: dict[tuple[Path, str], Any] = {}  # (resolved directory, sha256 of connector.py) -> module: one load per file content


class DiscoveryError(Exception):
    """No connector can be loaded for the tracker; the message says why."""


class Changed(DiscoveryError):
    """The connector differs from the one a run pinned at `start`; refused before any of its code runs."""


class NotFound(DiscoveryError):
    """No source offers a connector of that name (a profile with no MCP step flow lands here)."""


@dataclass(frozen=True)
class Found:
    name: str
    api: str
    source: str  # env | manifest | plugin | built-in
    path: Path | None  # the resolved directory; None for the built-in connector
    connector_sha: str | None
    profile_sha: str | None
    create: Callable[[Any], Any]

    def report(self) -> str:
        """The line the start report and the approval dialog show before the first tracker read."""
        where = (f" path={self.path} connector.py=sha256:{self.connector_sha} profile.yaml=sha256:{self.profile_sha}"
                 if self.path else "")
        return f"connector {self.name} api={self.api} source={self.source}{where}"


def forget() -> None:
    _LOADED.clear()


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(path: Path, roots: list[Path]) -> bool:
    return any(root in path.parents for root in roots)  # strictly below a root, never the root itself


def _load(name: str, directory: Path, source: str, expect_sha: str | None) -> Found:
    code, profile = directory / "connector.py", directory / "profile.yaml"
    if not code.is_file():
        raise DiscoveryError(f"connector {name}: {directory} has no connector.py")
    if not profile.is_file():
        raise DiscoveryError(f"connector {name}: {directory} has no profile.yaml")
    source_bytes = code.read_bytes()  # hash and run the same bytes: no bytecode cache, no swap between hash and load
    csha = hashlib.sha256(source_bytes).hexdigest()
    if expect_sha is not None and csha != expect_sha:
        raise Changed(f"connector {name}: {code} changed since it was pinned")
    module = _LOADED.get((directory, csha))
    if module is None:
        module = types.ModuleType(f"groom_connector_{name}_{csha[:12]}")
        module.__file__ = str(code)
        try:
            exec(compile(source_bytes, str(code), "exec"), module.__dict__)
        except (Exception, SystemExit) as err:  # foreign code: any failure or exit is a refusal that carries its reason
            raise DiscoveryError(f"connector {name}: {code} cannot be loaded: {type(err).__name__}: {err}") from err
        _LOADED[(directory, csha)] = module
    api = getattr(module, "API", None)
    if api != connector.API:
        raise DiscoveryError(f"connector {name}: {code} speaks {api}, groom speaks {connector.API}")
    if not callable(getattr(module, "create", None)):
        raise DiscoveryError(f"connector {name}: {code} has no create(profile)")
    return Found(name, api, source, directory, csha, sha256_of(profile), module.create)


def find(name: str, *, env: Mapping[str, str] | None = None, manifest_path: str | None = None,
         plugin_dir: Path | str | None = None, builtin: Mapping[str, Callable[[Any], Any]] | None = None,
         base: Path | str | None = None, expect_sha: str | None = None) -> Found:
    """`expect_sha`: the sha256 of `connector.py` a run pinned; a different file is `Changed` before it runs."""
    if not PLAIN_NAME.fullmatch(name):
        raise DiscoveryError(f"connector name {name!r} is not a plain name (lowercase letters, digits, - and _)")
    env = os.environ if env is None else env
    entries = [p for p in (env.get(ENV) or "").split(os.pathsep) if p]
    if not all(os.path.isabs(p) for p in entries):
        raise DiscoveryError(f"{ENV} entries must be absolute paths")
    env_roots = [Path(p).resolve() for p in entries]
    plugin_root = Path(plugin_dir).resolve() if plugin_dir else None
    for root in env_roots:
        if (root / name / "connector.py").is_file():
            return _load(name, (root / name).resolve(), "env", expect_sha)
    if manifest_path:
        target = Path(manifest_path)
        if not target.is_absolute():
            target = (Path(base) if base else Path.cwd()) / target
        target = target.resolve()
        if not _inside(target, [*env_roots, *([plugin_root] if plugin_root else [])]):
            raise DiscoveryError(f"connector {name}: manifest path {target} is outside the connector roots "
                                 f"({ENV} entries and the plugin connectors directory)")
        return _load(name, target, "manifest", expect_sha)
    if plugin_root and (plugin_root / name / "connector.py").is_file():
        return _load(name, (plugin_root / name).resolve(), "plugin", expect_sha)
    if builtin and name in builtin:
        return Found(name, connector.API, "built-in", None, None, None, builtin[name])
    raise NotFound(f"no connector named {name}: none under {ENV}, the manifest, the plugin directory or built in")
