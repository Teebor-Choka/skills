#!/usr/bin/env python3
"""Optional fail-open Mesh MemoryProvider stub for internal HTTPS memory services (Phase 6).

Standard library only (Python 3.11+). Connects over verified HTTPS to an explicitly allowlisted
mesh memory service (e.g. `https://memory.internal.example`):

Security and availability invariants:
- Defense-in-depth allowlist check: refuses any non-`https://`, credential-bearing, or
  unallowlisted endpoint inside the provider itself (in addition to `MemoryHub`).
- Verified TLS always on (`ssl.create_default_context()`); optional custom CA bundle verified via
  `O_NOFOLLOW` + regular-file check. Never disables certificate verification.
- Fail-open deadline (default 500 ms): DNS/TLS/timeout/HTTP errors return `offline` / `[]` so
  Atlas rendering never blocks when off-mesh or when the service is unreachable.
- Bounded reads (max 1 MiB) and bidirectional secret scrubbing via `atlas_ir.scrub_secrets()`.
- Staged-only promotion: `draft_promote()` returns a reviewable payload without mutating remote stores.
"""

from __future__ import annotations

import json
import os
import ssl
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Literal

import atlas_ir
import memory_protocol as mp

MAX_RESPONSE_BYTES = 1024 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP 3xx redirects so allowlisted HTTPS endpoints cannot redirect to unallowlisted hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirects are disallowed for mesh memory", headers, fp)


def _read_bounded_deadline(resp: Any, max_bytes: int, deadline: float) -> bytes | None:
    """Read HTTP response in 4 KiB chunks while enforcing an absolute wall-clock deadline."""
    buf = bytearray()
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError("response read exceeded wall-clock deadline")
        chunk = resp.read(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            return None
    return bytes(buf)


def _https_only_opener(ctx: ssl.SSLContext) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler(context=ctx))
    opener.add_handler(_NoRedirectHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    return opener


def _build_ssl_context(ca_bundle: Path | None = None) -> ssl.SSLContext:
    """Create a strict verified-TLS SSLContext (never disables cert or hostname verification)."""
    if ca_bundle is None:
        return ssl.create_default_context()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(ca_bundle, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_RESPONSE_BYTES:
            raise ValueError("CA bundle must be a regular file under 1 MiB")
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            fd = -1
            cadata = fh.read(MAX_RESPONSE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    return ssl.create_default_context(cadata=cadata)


class MeshMemoryProvider:
    """Allowlisted HTTPS MemoryProvider for internal mesh memory services."""

    locality: Literal["local", "network"] = "network"

    def __init__(
        self,
        *,
        name: str = "mesh-memory",
        endpoint: str,
        allowed_endpoints: list[str],
        token_env: str = "ATLAS_MESH_MEMORY_TOKEN",
        ca_bundle: Path | None = None,
    ) -> None:
        if not atlas_ir.LENS_RE.match(name):
            raise ValueError(f"invalid provider name: {name!r}")
        self.name = name
        self.endpoint = endpoint.strip().rstrip("/")
        self.allowed_endpoints = list(allowed_endpoints)
        self.token_env = token_env
        self.ca_bundle = ca_bundle

    def _headers(self) -> dict[str, str]:
        hdrs = {"Accept": "application/json", "Content-Type": "application/json"}
        token = os.environ.get(self.token_env, "").strip()
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        return hdrs

    def _check_allowed(self) -> bool:
        return mp.is_endpoint_allowed(self.endpoint, self.allowed_endpoints)

    def probe(self, timeout_ms: int = mp.DEFAULT_TIMEOUT_MS) -> mp.ProbeStatus:
        t0 = time.monotonic()
        if not self._check_allowed():
            return mp.ProbeStatus(
                provider=self.name,
                locality="network",
                status="denied",
                latency_ms=0,
                reason="endpoint must use https:// and match memory.allowed_endpoints",
            )
        try:
            ctx = _build_ssl_context(self.ca_bundle)
            opener = _https_only_opener(ctx)
            budget_s = max(0.05, timeout_ms / 1000.0)
            deadline = t0 + budget_s
            req = urllib.request.Request(f"{self.endpoint}/health", method="GET", headers=self._headers())
            with opener.open(req, timeout=budget_s) as resp:
                _read_bounded_deadline(resp, 4096, deadline)
                status_code = getattr(resp, "status", 200)
            elapsed = int((time.monotonic() - t0) * 1000)
            if 200 <= status_code < 300:
                return mp.ProbeStatus(provider=self.name, locality="network", status="connected", latency_ms=elapsed)
            return mp.ProbeStatus(
                provider=self.name,
                locality="network",
                status="offline",
                latency_ms=elapsed,
                reason=f"HTTP {status_code}",
            )
        except (OSError, ValueError, urllib.error.URLError, ssl.SSLError) as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            return mp.ProbeStatus(
                provider=self.name,
                locality="network",
                status="offline",
                latency_ms=elapsed,
                reason=atlas_ir.scrub_secrets(str(exc))[:160],
            )

    def query(
        self,
        node_ids: list[str],
        terms: list[str],
        limit: int = 10,
        timeout_ms: int = mp.DEFAULT_TIMEOUT_MS,
    ) -> list[mp.MemoryItem]:
        if not self._check_allowed():
            raise PermissionError("mesh memory endpoint denied by allowlist")
        clean_nodes = [u for u in node_ids if atlas_ir.is_valid_uri(u)][:20]
        clean_terms = [atlas_ir.scrub_secrets(t)[:120] for t in terms if isinstance(t, str) and t.strip()][:20]
        payload = json.dumps({"node_ids": clean_nodes, "terms": clean_terms, "limit": max(1, min(limit, 50))}).encode("utf-8")
        try:
            t0 = time.monotonic()
            budget_s = max(0.05, timeout_ms / 1000.0)
            deadline = t0 + budget_s
            ctx = _build_ssl_context(self.ca_bundle)
            opener = _https_only_opener(ctx)
            req = urllib.request.Request(f"{self.endpoint}/v1/query", data=payload, method="POST", headers=self._headers())
            with opener.open(req, timeout=budget_s) as resp:
                raw = _read_bounded_deadline(resp, MAX_RESPONSE_BYTES, deadline)
                if raw is None:
                    return []
                doc = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, TimeoutError, urllib.error.URLError, ssl.SSLError):
            return []

        raw_items = doc.get("items") if isinstance(doc, dict) else None
        if not isinstance(raw_items, list):
            return []
        items: list[mp.MemoryItem] = []
        for entry in raw_items[:limit]:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("id") or "")
            if not atlas_ir.is_valid_uri(mid):
                continue
            links = [u for u in (entry.get("links") or clean_nodes) if atlas_ir.is_valid_uri(u)]
            items.append(
                mp.MemoryItem(
                    id=mid,
                    provider=self.name,
                    title=atlas_ir.scrub_secrets(str(entry.get("title") or mid))[:160],
                    summary=atlas_ir.scrub_secrets(str(entry.get("summary") or ""))[:500],
                    links=links,
                    updated_at=str(entry.get("updated_at"))[:64] if entry.get("updated_at") else None,
                    conflict=bool(entry.get("conflict")),
                    stale=bool(entry.get("stale")),
                    uri=atlas_ir.scrub_secrets(str(entry.get("uri") or ""))[:300],
                )
            )
        return items

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        """Return a staged-only promotion payload; never mutates remote mesh services automatically."""
        if not self._check_allowed():
            raise PermissionError("mesh memory endpoint denied by allowlist")
        return {
            "staged_only": True,
            "provider": self.name,
            "endpoint": f"{self.endpoint}/v1/promotions",
            "payload": {
                "target_kind": draft.target_kind,
                "title": atlas_ir.scrub_secrets(draft.title)[:160],
                "summary": atlas_ir.scrub_secrets(draft.summary)[:500],
                "node_ids": [u for u in draft.node_ids if atlas_ir.is_valid_uri(u)],
            },
        }
