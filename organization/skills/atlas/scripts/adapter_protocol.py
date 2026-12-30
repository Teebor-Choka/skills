#!/usr/bin/env python3
"""Atlas Adapter protocol, subprocess CLI wrapper, and fault-isolated AdapterRegistry.

Standard library only (Python 3.11+). Any domain (OWS, Infra, SWE, Design, or future workflows)
plugs in by implementing `AtlasAdapter` in Python or exposing a CLI speaking JSON over stdin/stdout:

    <cmd> discover  (stdin: {"workspace": "...", "config": {...}})
    <cmd> project   (stdin: {"workspace": "...", "baseline": "...", "config": {...}})
    <cmd> slice     (stdin: {"workspace": "...", "node_id": "...", "config": {...}})
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import atlas_ir

DEFAULT_TIMEOUT_S = 15.0
DEFAULT_MAX_SLICE_BYTES = 24_576


@dataclass(frozen=True)
class DiscoverResult:
    available: bool
    reason: str = ""
    sources: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ContextSlice:
    node_id: str
    adapter: str
    summary: str
    provenance: list[dict[str, Any]] = field(default_factory=list)
    snippets: list[dict[str, str]] = field(default_factory=list)
    neighbors: list[str] = field(default_factory=list)
    diff_hunk: str = ""
    truncated: bool = False

    def sanitized(self, max_bytes: int = DEFAULT_MAX_SLICE_BYTES) -> "ContextSlice":
        """Scrub credential-shaped strings and enforce a deterministic byte budget."""
        clean_summary = atlas_ir.scrub_secrets(self.summary)
        clean_diff = atlas_ir.scrub_secrets(self.diff_hunk)
        clean_snips: list[dict[str, str]] = []
        used = len(clean_summary.encode("utf-8"))
        truncated = self.truncated

        diff_budget = max_bytes // 2
        if len(clean_diff.encode("utf-8")) > diff_budget:
            clean_diff = clean_diff.encode("utf-8")[:diff_budget].decode("utf-8", errors="ignore") + "\n...[truncated]"
            truncated = True
        used += len(clean_diff.encode("utf-8"))

        for sn in self.snippets:
            path = str(sn.get("path") or "")
            if not atlas_ir.is_safe_relpath(path):
                continue
            body = atlas_ir.scrub_secrets(str(sn.get("content") or ""))
            body_bytes = len(body.encode("utf-8"))
            if used + body_bytes > max_bytes:
                rem = max(0, max_bytes - used)
                if rem > 64:
                    body = body.encode("utf-8")[:rem].decode("utf-8", errors="ignore") + "\n...[truncated]"
                    clean_snips.append({"path": path, "content": body})
                truncated = True
                break
            clean_snips.append({"path": path, "content": body})
            used += body_bytes

        clean_prov = [
            ref for ref in self.provenance
            if isinstance(ref, dict) and atlas_ir.is_safe_relpath(ref.get("path"))
        ]
        return ContextSlice(
            node_id=self.node_id,
            adapter=self.adapter,
            summary=clean_summary,
            provenance=clean_prov,
            snippets=clean_snips,
            neighbors=sorted({n for n in self.neighbors if atlas_ir.is_valid_uri(n)}),
            diff_hunk=clean_diff,
            truncated=truncated,
        )


@runtime_checkable
class AtlasAdapter(Protocol):
    name: str

    def discover(self, workspace: Path, config: dict[str, Any]) -> DiscoverResult: ...

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]: ...

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ContextSlice | None: ...


class SubprocessAdapter:
    """Wrap an external executable speaking the Atlas JSON stdin/stdout adapter protocol."""

    def __init__(self, name: str, command: list[str], timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        if not name or not atlas_ir.LENS_RE.match(name):
            raise ValueError(f"invalid adapter name: {name!r}")
        if not command:
            raise ValueError("command must be non-empty")
        self.name = name
        self.command = list(command)
        self.timeout_s = float(timeout_s)

    def _call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        proc = subprocess.run(
            [*self.command, action],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()[:240]
            raise RuntimeError(f"adapter {self.name} {action} exited {proc.returncode}: {err}")
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            raise ValueError(f"adapter {self.name} {action} returned non-object JSON")
        return data

    def discover(self, workspace: Path, config: dict[str, Any]) -> DiscoverResult:
        res = self._call("discover", {"workspace": str(workspace), "config": config})
        return DiscoverResult(
            available=bool(res.get("available")),
            reason=str(res.get("reason") or ""),
            sources=[str(s) for s in res.get("sources", []) if isinstance(s, str)],
        )

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        return self._call("project", {"workspace": str(workspace), "baseline": baseline, "config": config})

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ContextSlice | None:
        res = self._call("slice", {"workspace": str(workspace), "node_id": node_id, "config": config})
        if not res or res.get("found") is False:
            return None
        return ContextSlice(
            node_id=str(res.get("node_id") or node_id),
            adapter=self.name,
            summary=str(res.get("summary") or ""),
            provenance=list(res.get("provenance") or []),
            snippets=list(res.get("snippets") or []),
            neighbors=list(res.get("neighbors") or []),
            diff_hunk=str(res.get("diff_hunk") or ""),
        ).sanitized()


class AdapterRegistry:
    """Coordinate adapter discovery, fault-isolated projection, IR merge, and node slicing."""

    def __init__(self) -> None:
        self._adapters: dict[str, AtlasAdapter] = {}

    def register(self, adapter: AtlasAdapter) -> None:
        if not isinstance(adapter.name, str) or not atlas_ir.LENS_RE.match(adapter.name):
            raise ValueError(f"invalid adapter lens name: {adapter.name!r}")
        if adapter.name in self._adapters:
            raise ValueError(f"duplicate adapter registered: {adapter.name!r}")
        self._adapters[adapter.name] = adapter

    def names(self) -> list[str]:
        return sorted(self._adapters)

    def discover_all(self, workspace: Path, config: dict[str, Any] | None = None) -> dict[str, DiscoverResult]:
        cfg = config or {}
        results: dict[str, DiscoverResult] = {}
        for name in self.names():
            adapter = self._adapters[name]
            try:
                results[name] = adapter.discover(workspace, cfg)
            except Exception as exc:
                results[name] = DiscoverResult(available=False, reason=f"discover failed: {exc}")
        return results

    def project_all(
        self,
        workspace: Path,
        *,
        baseline: str | None = None,
        head: str | None = None,
        config: dict[str, Any] | None = None,
        only: list[str] | None = None,
    ) -> dict[str, Any]:
        """Discover and project all enabled adapters, isolating failures into IR warnings."""
        cfg = config or {}
        selected = sorted(set(only)) if only is not None else self.names()
        fragments: list[dict[str, Any]] = []
        extra_warnings: list[dict[str, str]] = []

        for name in selected:
            adapter = self._adapters.get(name)
            if adapter is None:
                extra_warnings.append({
                    "source": "registry",
                    "code": "unknown-adapter",
                    "message": f"adapter {name!r} is not registered",
                })
                continue
            try:
                disc = adapter.discover(workspace, cfg)
            except Exception as exc:
                extra_warnings.append({
                    "source": name,
                    "code": "discover-error",
                    "message": atlas_ir.scrub_secrets(str(exc))[:240],
                })
                continue
            if not disc.available:
                continue
            try:
                frag = adapter.project(workspace, baseline, cfg)
            except Exception as exc:
                extra_warnings.append({
                    "source": name,
                    "code": "project-error",
                    "message": atlas_ir.scrub_secrets(str(exc))[:240],
                })
                continue
            frag_errs = atlas_ir.validate_ir(
                {
                    "schema_version": atlas_ir.SCHEMA_VERSION,
                    "workspace": {"name": workspace.name},
                    "lenses": frag.get("lenses", [name]) if isinstance(frag, dict) else [],
                    "nodes": frag.get("nodes", []) if isinstance(frag, dict) else [],
                    "edges": frag.get("edges", []) if isinstance(frag, dict) else [],
                    "decisions": frag.get("decisions", []) if isinstance(frag, dict) else [],
                    "memory": frag.get("memory", []) if isinstance(frag, dict) else [],
                },
                allow_dangling_cross_refs=True,
            )
            if frag_errs:
                extra_warnings.append({
                    "source": name,
                    "code": "invalid-fragment",
                    "message": f"rejected invalid fragment from {name}: {frag_errs[0]}",
                })
                continue
            if "lenses" not in frag:
                frag = dict(frag)
                frag["lenses"] = [name]
            fragments.append(frag)

        if extra_warnings:
            fragments.append({"lenses": [], "nodes": [], "edges": [], "warnings": extra_warnings})

        return atlas_ir.merge_fragments(
            fragments,
            workspace_name=workspace.name or "workspace",
            baseline=baseline,
            head=head,
        )

    def slice_node(
        self,
        workspace: Path,
        node_id: str,
        *,
        lens: str | None = None,
        config: dict[str, Any] | None = None,
        max_bytes: int = DEFAULT_MAX_SLICE_BYTES,
    ) -> ContextSlice | None:
        """Fetch a secret-scrubbed, byte-bounded context slice for one node."""
        cfg = config or {}
        if not atlas_ir.is_valid_uri(node_id):
            return None
        candidates = [lens] if lens and lens in self._adapters else self.names()
        for name in candidates:
            adapter = self._adapters[name]
            try:
                sl = adapter.slice(workspace, node_id, cfg)
            except Exception:
                continue
            if sl is not None:
                return sl.sanitized(max_bytes=max_bytes)
        return None
