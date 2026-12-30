"""Positive and adversarial tests for adapter_protocol.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ATLAS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ATLAS_DIR / "scripts"))
import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402


class _GoodAdapter:
    name = "swe"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        return ap.DiscoverResult(available=True, sources=["src/lib.rs"])

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "lenses": ["swe"],
            "nodes": [
                {
                    "id": "swe:core",
                    "lens": "swe",
                    "kind": "component",
                    "label": "core",
                    "summary": "Core library module.",
                    "layer": 1,
                }
            ],
            "edges": [],
        }

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        if node_id != "swe:core":
            return None
        fake_key = "sk-ant-" + "abcdefghijklmnop123456"
        return ap.ContextSlice(
            node_id=node_id,
            adapter=self.name,
            summary=f"Core summary leaking {fake_key}",
            provenance=[{"path": "src/lib.rs", "start_line": 1}, {"path": "/etc/passwd"}],
            snippets=[{"path": "src/lib.rs", "content": "x" * 2000}, {"path": "../escape.txt", "content": "no"}],
            neighbors=["swe:cli", "javascript:bad"],
            diff_hunk="+pub fn run() {}",
        )


class _CrashingAdapter:
    name = "broken"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        return ap.DiscoverResult(available=True)

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("boom on parse")

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        raise RuntimeError("slice boom")


class _SecretLeakingAdapter:
    name = "leaky"

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        return ap.DiscoverResult(available=True)

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "lenses": ["leaky"],
            "nodes": [
                {
                    "id": "leaky:node",
                    "lens": "leaky",
                    "kind": "service",
                    "label": "Bad",
                    "summary": "AKIAIOSFODNN7EXAMPLE",
                }
            ],
            "edges": [],
        }

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        return None


def test_registry_isolates_crashing_and_invalid_adapters(tmp_path: Path) -> None:
    reg = ap.AdapterRegistry()
    reg.register(_GoodAdapter())
    reg.register(_CrashingAdapter())
    reg.register(_SecretLeakingAdapter())

    merged = reg.project_all(tmp_path)
    assert atlas_ir.validate_ir(merged) == []
    assert [n["id"] for n in merged["nodes"]] == ["swe:core"]
    codes = {w["code"] for w in merged["warnings"]}
    assert "project-error" in codes
    assert "invalid-fragment" in codes


def test_context_slice_scrubs_secrets_filters_paths_and_enforces_budget(tmp_path: Path) -> None:
    reg = ap.AdapterRegistry()
    reg.register(_GoodAdapter())
    sl = reg.slice_node(tmp_path, "swe:core", max_bytes=300)
    assert sl is not None
    assert "[REDACTED:anthropic-key]" in sl.summary
    assert "sk-ant-" not in sl.summary
    assert sl.provenance == [{"path": "src/lib.rs", "start_line": 1}]
    assert sl.neighbors == ["swe:cli"]
    assert all(s["path"] != "../escape.txt" for s in sl.snippets)
    assert sl.truncated is True


def test_subprocess_cli_adapter_roundtrip_and_timeout(tmp_path: Path) -> None:
    cli = tmp_path / "ext_adapter.py"
    cli.write_text(
        """
import json, sys, time
action = sys.argv[1]
payload = json.load(sys.stdin)
if action == "discover":
    print(json.dumps({"available": True, "sources": ["x.yaml"]}))
elif action == "project":
    if payload.get("baseline") == "HANG":
        time.sleep(2.0)
    print(json.dumps({
        "lenses": ["design"],
        "nodes": [{"id": "design:pkg/b1", "lens": "design", "kind": "block", "label": "Block 1", "summary": "Spec block."}],
        "edges": []
    }))
elif action == "slice":
    print(json.dumps({"node_id": payload["node_id"], "summary": "Spec details", "provenance": [{"path": "spec.md"}]}))
""".strip()
        + "\n",
        encoding="utf-8",
    )

    sub = ap.SubprocessAdapter("design", [sys.executable, str(cli)], timeout_s=0.3)
    reg = ap.AdapterRegistry()
    reg.register(sub)

    merged = reg.project_all(tmp_path)
    assert [n["id"] for n in merged["nodes"]] == ["design:pkg/b1"]
    sl = reg.slice_node(tmp_path, "design:pkg/b1")
    assert sl is not None and sl.summary == "Spec details"

    # Timed-out subprocess is isolated as a warning
    timed_out = reg.project_all(tmp_path, baseline="HANG")
    assert timed_out["nodes"] == []
    assert any(w["code"] == "project-error" for w in timed_out["warnings"])
