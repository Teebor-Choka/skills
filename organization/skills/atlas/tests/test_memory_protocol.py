"""Positive and adversarial tests for memory_protocol.py."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import memory_protocol as mp  # noqa: E402


class _LocalWikiProvider:
    name = "llm-wiki"
    locality = "local"
    endpoint = None

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        return mp.ProbeStatus(provider=self.name, locality="local", status="connected", latency_ms=2)

    def query(
        self, node_ids: list[str], terms: list[str], limit: int = 10, timeout_ms: int = 500
    ) -> list[mp.MemoryItem]:
        return [
            mp.MemoryItem(
                id="mem:llm-wiki/tls-invariant",
                provider=self.name,
                title="Always verify LAN TLS",
                summary="Uses internal CA; leaked key ghp_1234567890abcdef1234567890 should scrub.",
                links=list(node_ids),
                updated_at="2026-12-10",
                conflict=True,
                uri="wiki/infra/tls.md",
            )
        ]

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        return {"staged_only": True, "target_path": "wiki/synthesis/draft.md", "title": draft.title}


class _SlowProvider:
    name = "slow-mesh"
    locality = "network"
    endpoint = "https://memory.internal.example/v1"

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        time.sleep(1.5)
        return mp.ProbeStatus(provider=self.name, locality="network", status="connected")

    def query(
        self, node_ids: list[str], terms: list[str], limit: int = 10, timeout_ms: int = 500
    ) -> list[mp.MemoryItem]:
        time.sleep(1.5)
        return []

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        return {"staged_only": True}


class _DeniedNetworkProvider:
    locality = "network"

    def __init__(self, name: str, endpoint: str) -> None:
        self.name = name
        self.endpoint = endpoint
        self.calls = 0

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        self.calls += 1
        return mp.ProbeStatus(provider=self.name, locality="network", status="connected")

    def query(
        self, node_ids: list[str], terms: list[str], limit: int = 10, timeout_ms: int = 500
    ) -> list[mp.MemoryItem]:
        self.calls += 1
        return []

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        self.calls += 1
        return {"staged_only": True}


def test_local_query_fencing_and_staged_promotion() -> None:
    hub = mp.MemoryHub()
    hub.register(_LocalWikiProvider())

    statuses = hub.probe_all()
    assert len(statuses) == 1 and statuses[0].status == "connected"

    items, q_statuses = hub.query_all(["infra:apps-cluster"], ["tls"])
    assert len(items) == 1
    assert q_statuses[0].status == "connected"
    ir_dict = items[0].to_ir_dict()
    assert ir_dict["source_kind"] == "memory"
    assert "ghp_" not in ir_dict["summary"]
    assert "[REDACTED:github-token]" in ir_dict["summary"]

    fenced = mp.fence_memory_context(items)
    assert "BEGIN UNTRUSTED RECALLED MEMORY" in fenced
    assert "[CONFLICT]" in fenced
    assert "ghp_" not in fenced

    staged = hub.stage_promotion(
        "llm-wiki",
        mp.PromotionDraft(
            target_kind="wiki",
            title="New TLS note AIzaSyA123456789012345678901234567890",
            summary="Always verify internal CA",
            node_ids=["infra:apps-cluster"],
        ),
    )
    assert staged["staged_only"] is True
    assert "AIza" not in staged["title"]


def test_slow_provider_fails_open_within_deadline() -> None:
    hub = mp.MemoryHub(allowed_endpoints=["https://memory.internal.example"], timeout_ms=100)
    hub.register(_LocalWikiProvider())
    hub.register(_SlowProvider())

    t0 = time.monotonic()
    items, statuses = hub.query_all(["infra:apps-cluster"], timeout_ms=100)
    elapsed_ms = (time.monotonic() - t0) * 1000

    assert elapsed_ms < 800
    assert len(items) == 1
    by_name = {s.provider: s for s in statuses}
    assert by_name["llm-wiki"].status == "connected"
    assert by_name["slow-mesh"].status == "offline"
    assert by_name["slow-mesh"].reason == "timeout"


def test_network_allowlist_denies_http_unlisted_and_userinfo_before_calling() -> None:
    p_http = _DeniedNetworkProvider("net-http", "http://memory.internal.example/v1")
    p_evil = _DeniedNetworkProvider("net-evil", "https://evil.example/v1")
    p_cred = _DeniedNetworkProvider("net-cred", "https://user:pass@memory.internal.example/v1")
    p_prefix = _DeniedNetworkProvider("net-prefix", "https://memory.internal.example.evil.example/v1")

    hub = mp.MemoryHub(allowed_endpoints=["https://memory.internal.example"])
    for p in (p_http, p_evil, p_cred, p_prefix):
        hub.register(p)

    statuses = hub.probe_all()
    assert all(s.status == "denied" for s in statuses)
    items, q_statuses = hub.query_all(["infra:apps-cluster"])
    assert items == []
    assert all(s.status == "denied" for s in q_statuses)
    assert all(p.calls == 0 for p in (p_http, p_evil, p_cred, p_prefix))

    with pytest.raises(PermissionError):
        hub.stage_promotion("net-evil", mp.PromotionDraft(target_kind="memory", title="x", summary="y"))
