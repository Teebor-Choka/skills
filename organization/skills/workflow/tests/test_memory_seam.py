"""Acceptance tests for the agent memory seam (#218): contract, conformance, local SQLite-FTS5 adapter, and CLI binding."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL))

import op_conformance as cf  # noqa: E402
import validate_catalog as vc  # noqa: E402

CONTRACT_PATH = SKILL / "contracts" / "memory.json"
METRICS_PATH = SKILL / "metrics.memory.json"
CLI_BIN = SKILL / "bin" / "org-memory"


def load_memory_contract():
    return json.loads(CONTRACT_PATH.read_text())


def load_catalog():
    metrics = set()
    for name in ("metrics.runtime.json", "metrics.memory.json"):
        p = SKILL / name
        if p.is_file():
            metrics.update(json.loads(p.read_text()))
    if (SKILL / "metrics.json").is_file():
        metrics.update(json.loads((SKILL / "metrics.json").read_text()))
    return sorted(metrics)


def test_memory_contract_declares_provenance_grants_metrics_and_validates():
    assert METRICS_PATH.is_file(), "metrics.memory.json is missing"
    mem_metrics = json.loads(METRICS_PATH.read_text())
    assert vc.validate_catalog([(METRICS_PATH.name, mem_metrics)], str(SKILL)) == []

    doc = load_memory_contract()
    assert doc["port"] == "Memory"
    assert sorted(doc["operations"]) == ["forget", "recall", "remember"]
    assert cf.validate_contract(doc, load_catalog()) == []

    for name, op in doc["operations"].items():
        assert op["metrics"], f"Memory.{name} must emit at least one catalog metric"
        assert "access-denied" in op["errors"], f"Memory.{name} must declare access-denied"
        assert "role" in op["input"]["required"], f"Memory.{name} must require caller role"
        assert "grants-enforced" in op["guarantees"]
        assert "metrics-emitted" in op["guarantees"]
        assert "inspectable" in op["guarantees"]

    rem_req = set(doc["operations"]["remember"]["input"]["required"])
    assert {"role", "key", "value", "source", "revision"} <= rem_req
    entry_req = set(doc["operations"]["recall"]["output"]["properties"]["entries"]["items"]["required"])
    assert {"key", "value", "source", "revision", "scope", "score"} <= entry_req


def test_local_memory_adapter_passes_conformance(tmp_path):
    from bindings.memory import LocalMemory

    adapter = LocalMemory(tmp_path / "mem")
    assert cf.run_port(load_memory_contract(), adapter, load_catalog()) == []


def test_cli_memory_binding_passes_same_conformance_suite(tmp_path):
    from bindings.memory import SubprocessMemoryAdapter

    assert CLI_BIN.is_file(), "bin/org-memory CLI binding is missing"
    adapter = SubprocessMemoryAdapter([sys.executable, str(CLI_BIN), "--db", str(tmp_path / "cli-mem")])
    assert cf.run_port(load_memory_contract(), adapter, load_catalog()) == []


def test_recalled_items_carry_source_and_revision_across_scopes(tmp_path):
    from bindings.memory import LocalMemory

    mem = LocalMemory(tmp_path / "mem")
    mem.call("remember", {
        "role": "writer",
        "run_id": "run-prov",
        "key": "docs/secrets#vault",
        "value": "Hub OpenBao seals via Cloudflare Worker transit key.",
        "source": "docs/design/secrets-map.md#L10-L25",
        "revision": "abc123def",
        "scope": "repo-docs",
    })
    mem.call("remember", {
        "role": "writer",
        "run_id": "run-prov",
        "key": "ctx/current-task",
        "value": "Testing vault unseal recovery path.",
        "source": "working-context/session-1",
        "revision": "turn-4",
        "scope": "working-context",
    })
    mem.reopen()

    by_key = mem.call("recall", {"role": "reader", "run_id": "run-prov", "key": "docs/secrets#vault"})
    assert by_key["found"] is True
    assert by_key["entries"][0]["source"] == "docs/design/secrets-map.md#L10-L25"
    assert by_key["entries"][0]["revision"] == "abc123def"

    by_query = mem.call("recall", {"role": "reader", "run_id": "run-prov", "query": "Cloudflare Worker transit", "scope": "repo-docs"})
    assert by_query["found"] is True
    assert by_query["entries"][0]["key"] == "docs/secrets#vault"
    assert by_query["entries"][0]["source"] == "docs/design/secrets-map.md#L10-L25"
    assert by_query["entries"][0]["revision"] == "abc123def"


def test_ungranted_role_is_refused_and_recorded_in_audit_and_metrics(tmp_path):
    from bindings.memory import LocalMemory

    mem = LocalMemory(tmp_path / "mem")
    with pytest.raises(cf.PortError) as exc:
        mem.call("remember", {
            "role": "reader",
            "run_id": "run-deny",
            "key": "k1",
            "value": "v1",
            "source": "s1",
            "revision": "r1",
        })
    assert exc.value.code == "access-denied"

    audit = mem.inspect("run-deny")
    assert any(e["op"] == "remember" and e["role"] == "reader" and e["outcome"] == "refused" and e["error"] == "access-denied"
               for e in audit)
    mets = [m for m in mem.metrics() if m.get("run_id") == "run-deny"]
    assert any(m["metric"] == "memory-refusals" and m["value"] == 1 for m in mets)


def test_cli_inspect_and_metrics_commands_expose_run_history(tmp_path):
    db = tmp_path / "cli-run"
    req = json.dumps({
        "role": "writer",
        "run_id": "r-cli-1",
        "key": "k-cli",
        "value": "hello memory",
        "source": "docs/a.md",
        "revision": "rev1",
    })
    cp = subprocess.run([sys.executable, str(CLI_BIN), "--db", str(db), "call", "remember"],
                        input=req, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr
    insp = subprocess.run([sys.executable, str(CLI_BIN), "--db", str(db), "inspect", "--run", "r-cli-1"],
                          capture_output=True, text=True)
    assert insp.returncode == 0, insp.stderr
    records = json.loads(insp.stdout)
    assert len(records) == 1 and records[0]["op"] == "remember" and records[0]["outcome"] == "ok"

    mets = subprocess.run([sys.executable, str(CLI_BIN), "--db", str(db), "metrics", "--run", "r-cli-1"],
                          capture_output=True, text=True)
    assert mets.returncode == 0, mets.stderr
    rows = json.loads(mets.stdout)
    assert any(r["metric"] == "memory-ops" for r in rows)
