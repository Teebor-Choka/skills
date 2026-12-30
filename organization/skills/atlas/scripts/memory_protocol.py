#!/usr/bin/env python3
"""Fail-open MemoryProvider protocol, allowlist enforcement, and untrusted memory fencing.

Standard library only (Python 3.11+). Supports both local stores (llm-wiki, codebase-memory-mcp,
OWS reflections) and future mesh/LAN services with three strict invariants:

1. Fail-open: probes and queries enforce a short wall-clock deadline (default 500 ms) so an
   unreachable or slow provider degrades to `offline` and never blocks rendering.
2. Explicit TLS allowlist: any provider with `locality == "network"` must use https:// and match
   `memory.allowed_endpoints` before probe() or query() is ever called.
3. Truth vs. Memory separation: recalled items always carry `source_kind="memory"` and are wrapped
   in an explicit untrusted-data fence with secret redaction before reaching any LLM prompt.
"""

from __future__ import annotations

import concurrent.futures
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlparse

import atlas_ir

DEFAULT_TIMEOUT_MS = 500


@dataclass(frozen=True)
class ProbeStatus:
    provider: str
    locality: Literal["local", "network"]
    status: Literal["connected", "offline", "denied"]
    latency_ms: int = 0
    reason: str = ""


@dataclass(frozen=True)
class MemoryItem:
    id: str
    provider: str
    title: str
    summary: str
    links: list[str] = field(default_factory=list)
    updated_at: str | None = None
    source_commit: str | None = None
    conflict: bool = False
    stale: bool = False
    uri: str = ""
    source_kind: Literal["memory"] = "memory"

    def to_ir_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "provider": self.provider,
            "title": atlas_ir.scrub_secrets(self.title)[:160],
            "summary": atlas_ir.scrub_secrets(self.summary)[:500],
            "source_kind": "memory",
            "links": sorted({u for u in self.links if atlas_ir.is_valid_uri(u)}),
        }
        if self.updated_at:
            out["updated_at"] = self.updated_at[:64]
        if self.source_commit and atlas_ir.COMMIT_RE.match(self.source_commit):
            out["source_commit"] = self.source_commit
        if self.conflict:
            out["conflict"] = True
        if self.stale:
            out["stale"] = True
        if self.uri:
            out["uri"] = atlas_ir.scrub_secrets(self.uri)[:300]
        return out


@dataclass(frozen=True)
class PromotionDraft:
    target_kind: Literal["adr", "wiki", "memory"]
    title: str
    summary: str
    node_ids: list[str] = field(default_factory=list)
    provenance: list[dict[str, Any]] = field(default_factory=list)


@runtime_checkable
class MemoryProvider(Protocol):
    name: str
    locality: Literal["local", "network"]
    endpoint: str | None

    def probe(self, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> ProbeStatus: ...

    def query(
        self,
        node_ids: list[str],
        terms: list[str],
        limit: int = 10,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> list[MemoryItem]: ...

    def draft_promote(self, draft: PromotionDraft) -> dict[str, Any]: ...


def is_endpoint_allowed(endpoint: str | None, allowed_endpoints: list[str]) -> bool:
    """Require https://, no embedded credentials, and exact origin + path-prefix match."""
    if not isinstance(endpoint, str) or not endpoint.strip():
        return False
    parsed = urlparse(endpoint.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    ep_norm = endpoint.strip().rstrip("/")
    for raw in allowed_endpoints:
        if not isinstance(raw, str) or not raw.strip():
            continue
        ap = urlparse(raw.strip())
        if ap.scheme != "https" or not ap.hostname or ap.username or ap.password:
            continue
        ap_norm = raw.strip().rstrip("/")
        if parsed.netloc.lower() != ap.netloc.lower():
            continue
        if ep_norm == ap_norm or ep_norm.startswith(ap_norm + "/"):
            return True
    return False


def fence_memory_context(items: list[MemoryItem]) -> str:
    """Format recalled memory as explicitly fenced untrusted data for an LLM prompt."""
    if not items:
        return ""
    lines = [
        "=== BEGIN UNTRUSTED RECALLED MEMORY (non-authoritative; live repo truth takes precedence) ===",
    ]
    for item in items:
        flags: list[str] = []
        if item.conflict:
            flags.append("CONFLICT")
        if item.stale:
            flags.append("POSSIBLY_STALE")
        flag_str = f" [{' '.join(flags)}]" if flags else ""
        date_str = f" updated={item.updated_at}" if item.updated_at else ""
        title = atlas_ir.scrub_secrets(item.title).replace("\n", " ")
        summary = atlas_ir.scrub_secrets(item.summary).replace("\n", " ")
        lines.append(f"- [{item.id}] ({item.provider}{date_str}){flag_str}: {title} -- {summary}")
    lines.append("=== END UNTRUSTED RECALLED MEMORY ===")
    return "\n".join(lines)


class MemoryHub:
    """Coordinate fail-open memory probing, querying, allowlist checks, and staged promotion."""

    def __init__(
        self,
        *,
        allowed_endpoints: list[str] | None = None,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> None:
        self.allowed_endpoints = list(allowed_endpoints or [])
        self.timeout_ms = max(50, int(timeout_ms))
        self._providers: dict[str, MemoryProvider] = {}

    def register(self, provider: MemoryProvider) -> None:
        if not isinstance(provider.name, str) or not atlas_ir.LENS_RE.match(provider.name):
            raise ValueError(f"invalid memory provider name: {provider.name!r}")
        if provider.name in self._providers:
            raise ValueError(f"duplicate memory provider: {provider.name!r}")
        self._providers[provider.name] = provider

    def _allowed(self, provider: MemoryProvider) -> bool:
        if provider.locality == "local":
            return True
        return is_endpoint_allowed(getattr(provider, "endpoint", None), self.allowed_endpoints)

    def _run_with_timeout(self, fn: Any, timeout_ms: int) -> tuple[bool, Any]:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(fn)
        try:
            res = fut.result(timeout=timeout_ms / 1000.0)
            pool.shutdown(wait=False)
            return True, res
        except concurrent.futures.TimeoutError:
            fut.cancel()
            pool.shutdown(wait=False)
            return False, "timeout"
        except Exception as exc:
            pool.shutdown(wait=False)
            return False, str(exc)

    def probe_all(self, timeout_ms: int | None = None) -> list[ProbeStatus]:
        budget = timeout_ms if timeout_ms is not None else self.timeout_ms
        statuses: list[ProbeStatus] = []
        for name in sorted(self._providers):
            provider = self._providers[name]
            if not self._allowed(provider):
                statuses.append(
                    ProbeStatus(
                        provider=name,
                        locality=provider.locality,
                        status="denied",
                        latency_ms=0,
                        reason="network endpoint not HTTPS or not in memory.allowed_endpoints",
                    )
                )
                continue
            t0 = time.monotonic()
            ok, res = self._run_with_timeout(lambda p=provider, b=budget: p.probe(timeout_ms=b), budget)
            elapsed = int((time.monotonic() - t0) * 1000)
            if ok and isinstance(res, ProbeStatus):
                statuses.append(res)
            else:
                statuses.append(
                    ProbeStatus(
                        provider=name,
                        locality=provider.locality,
                        status="offline",
                        latency_ms=elapsed,
                        reason=atlas_ir.scrub_secrets(str(res))[:160],
                    )
                )
        return statuses

    def query_all(
        self,
        node_ids: list[str],
        terms: list[str] | None = None,
        *,
        limit: int = 10,
        timeout_ms: int | None = None,
    ) -> tuple[list[MemoryItem], list[ProbeStatus]]:
        budget = timeout_ms if timeout_ms is not None else self.timeout_ms
        clean_terms = [atlas_ir.scrub_secrets(t) for t in (terms or []) if isinstance(t, str) and t.strip()]
        items: list[MemoryItem] = []
        statuses: list[ProbeStatus] = []

        for name in sorted(self._providers):
            provider = self._providers[name]
            if not self._allowed(provider):
                statuses.append(
                    ProbeStatus(
                        provider=name,
                        locality=provider.locality,
                        status="denied",
                        latency_ms=0,
                        reason="network endpoint not HTTPS or not in memory.allowed_endpoints",
                    )
                )
                continue
            t0 = time.monotonic()
            ok, res = self._run_with_timeout(
                lambda p=provider, b=budget: p.query(node_ids, clean_terms, limit=limit, timeout_ms=b),
                budget,
            )
            elapsed = int((time.monotonic() - t0) * 1000)
            if not ok or not isinstance(res, list):
                statuses.append(
                    ProbeStatus(
                        provider=name,
                        locality=provider.locality,
                        status="offline",
                        latency_ms=elapsed,
                        reason=atlas_ir.scrub_secrets(str(res))[:160],
                    )
                )
                continue
            statuses.append(ProbeStatus(provider=name, locality=provider.locality, status="connected", latency_ms=elapsed))
            for item in res[:limit]:
                if isinstance(item, MemoryItem) and atlas_ir.is_valid_uri(item.id):
                    items.append(item)

        items.sort(key=lambda x: x.id)
        return items, statuses

    def stage_promotion(self, provider_name: str, draft: PromotionDraft) -> dict[str, Any]:
        """Request a reviewable promotion draft without mutating repo or remote stores."""
        provider = self._providers.get(provider_name)
        if provider is None:
            raise KeyError(f"unknown memory provider: {provider_name!r}")
        if not self._allowed(provider):
            raise PermissionError(f"provider {provider_name!r} denied by network allowlist")
        clean_draft = PromotionDraft(
            target_kind=draft.target_kind,
            title=atlas_ir.scrub_secrets(draft.title),
            summary=atlas_ir.scrub_secrets(draft.summary),
            node_ids=[u for u in draft.node_ids if atlas_ir.is_valid_uri(u)],
            provenance=[r for r in draft.provenance if isinstance(r, dict) and atlas_ir.is_safe_relpath(r.get("path"))],
        )
        staged = provider.draft_promote(clean_draft)
        if not isinstance(staged, dict):
            raise ValueError("draft_promote must return a dict")
        staged.setdefault("staged_only", True)
        return staged
