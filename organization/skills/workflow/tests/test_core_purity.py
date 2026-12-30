"""Tests for Unit 8: Clean cutover to core-only organization 8.0.0 (#152).

Maps to AT-8-03 and AT-8-04 in acceptance-tests.md.
"""
import ast
import json
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
PLUGIN_DIR = SKILL.parents[1]
SCRIPTS = SKILL / "scripts"
REPO_ROOT = next(
    (p for p in PLUGIN_DIR.parents if (p / ".claude-plugin" / "marketplace.json").is_file()),
    PLUGIN_DIR.parent,
)
sys.path.insert(0, str(SCRIPTS))

import assemble  # noqa: E402
import core_version as cv  # noqa: E402
import interpreter as it  # noqa: E402
import org_runtime as ort  # noqa: E402

ALLOWED_WORKFLOW_ENTRIES = {
    "SKILL.md",
    "bin",
    "bindings",
    "collectors",
    "contracts",
    "harness",
    "metrics.memory.json",
    "metrics.runtime.json",
    "references",
    "schemas",
    "scripts",
    "tests",
}
ALLOWED_SCHEMA_DIRS = {"org-core", "ows", "session"}
ALLOWED_URL_HOSTS = {
    "127.0.0.1",
    "localhost",
    "169.254.169.254",
    "example.com",
    "example.org",
    "org.example",
    "hooks.example.com",
    "json-schema.org",
    "semver.org",
    "github.com",
    "ntfy.sh",
    "api.telegram.org",
    "api.openai.com",
    "open-workflow-specification.org",
    "www.w3.org",
    "www.apache.org",
    "www.brailleinstitute.org",
    "openfontlicense.org",
    "scripts.sil.org",
    "fonts.google.com",
}
URL_RE = re.compile(r"https?://[^\s\"'<>`)\],}]+")
MIGRATION_HEADING_RE = re.compile(r"^#\s+Migration to organization\s+(\d+)\.", re.MULTILINE)
TEXT_SUFFIXES = {".md", ".py", ".json", ".yaml", ".yml", ".js", ".css", ".html", ".sh", ".txt"}


def _is_allowed_host(host: str, *, in_tests: bool = False) -> bool:
    h = host.lower().rstrip(".")
    if h in ALLOWED_URL_HOSTS:
        return True
    if in_tests and "." not in h:
        return True
    return h.endswith(".example") or h.endswith(".example.com") or h.endswith(".example.org")


class FakeVerifier:
    def verify(self, principal, keys, payload, sig, namespace):
        return sig == f"by:{principal}" and bool(keys)


@pytest.mark.adversarial
def test_at_8_03_core_asset_purity():
    """AT-8-03: Static purity test enforcing core-only assets under skills/workflow/."""
    # 1. Strict allowlist of top-level entries under skills/workflow/ (no domain packs or flat org assets)
    top_entries = {
        p.name for p in SKILL.iterdir() if not p.name.startswith(".") and p.name != "__pycache__"
    }
    unexpected = sorted(top_entries - ALLOWED_WORKFLOW_ENTRIES)
    assert not unexpected, f"Unexpected non-core entries under skills/workflow/: {unexpected}"

    # 2. Strict allowlist of schema subdirectories
    schema_dirs = {
        p.name for p in (SKILL / "schemas").iterdir() if not p.name.startswith(".") and p.is_dir()
    }
    assert schema_dirs == ALLOWED_SCHEMA_DIRS, (
        f"schemas/ must contain only {sorted(ALLOWED_SCHEMA_DIRS)}, found: {sorted(schema_dirs)}"
    )

    # 3. Assert bin/ contains ONLY org-memory
    bin_files = sorted(p.name for p in (SKILL / "bin").iterdir() if not p.name.startswith("."))
    assert bin_files == ["org-memory"], f"bin/ must contain only org-memory, found: {bin_files}"

    # 4. Assert core assets are present
    assert (SKILL / "metrics.runtime.json").is_file()
    assert (SKILL / "metrics.memory.json").is_file()
    assert (SKILL / "collectors" / "runtime").is_dir()
    assert (SKILL / "collectors" / "memory").is_dir()
    assert (SKILL / "scripts" / "resolve_workflow.py").is_file()

    # 5. Assert 0 hits for removed domain helpers or role constants across all scripts/**/*.py
    vendored_lock = SCRIPTS / "vendored.lock.json"
    vendored_rels = set()
    if vendored_lock.is_file():
        for entry in json.loads(vendored_lock.read_text(encoding="utf-8")).get("files", []):
            if isinstance(entry.get("dest"), str):
                vendored_rels.add(entry["dest"])

    prohibited_script_literals = ("DELEGATE_SEES", "green-evidence", "briefs/sw/", "criteria/sw/", "workflows/engineering/")
    prohibited_role_constants = {"delegate", "pm", "architect"}
    for py_file in (SKILL / "scripts").rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        rel_plugin = py_file.relative_to(PLUGIN_DIR).as_posix()
        if rel_plugin not in vendored_rels:
            for lit in prohibited_script_literals:
                assert lit not in content, f"Found prohibited literal '{lit}' in {py_file.relative_to(SKILL)}"
        tree = ast.parse(content, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in prohibited_role_constants, (
                    f"Found prohibited domain role constant '{node.value}' in {py_file.relative_to(SKILL)}:{node.lineno}"
                )

    # 6. Assert plugin.json and marketplace.json both match CORE_VERSION
    plugin_json_path = PLUGIN_DIR / ".claude-plugin" / "plugin.json"
    plugin_meta = json.loads(plugin_json_path.read_text(encoding="utf-8"))
    assert plugin_meta.get("version") == cv.CORE_VERSION, (
        f"plugin.json version must match CORE_VERSION ({cv.CORE_VERSION}), got {plugin_meta.get('version')}"
    )

    marketplace_json_path = REPO_ROOT / ".claude-plugin" / "marketplace.json"
    if marketplace_json_path.is_file():
        marketplace = json.loads(marketplace_json_path.read_text(encoding="utf-8"))
        org_plugins = [p for p in marketplace.get("plugins", []) if p.get("name") == "organization"]
        assert len(org_plugins) == 1, f"Expected 1 organization plugin in marketplace.json, found {len(org_plugins)}"
        org_ver = org_plugins[0].get("version") or org_plugins[0].get("metadata", {}).get("version")
        assert org_ver == cv.CORE_VERSION, (
            f"marketplace.json org plugin version must match CORE_VERSION ({cv.CORE_VERSION}), got {org_ver}"
        )


@pytest.mark.adversarial
def test_public_export_purity():
    """Verify management/organization contains no private URLs, pre-8.0.0 migration history, or pack-specific paths."""
    # 1. MIGRATION.md covers only core >= 8.0.0 releases
    migration = (PLUGIN_DIR / "MIGRATION.md").read_text(encoding="utf-8")
    majors = [int(m.group(1)) for m in MIGRATION_HEADING_RE.finditer(migration)]
    assert majors and all(m >= 8 for m in majors), (
        f"MIGRATION.md must contain only >=8.0.0 core migrations, found majors: {majors}"
    )

    def _iter_text_files():
        for path in sorted(PLUGIN_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or ".pytest_cache" in path.parts:
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES and path.suffix != "":
                continue
            raw = path.read_bytes()
            if b"\x00" in raw[:8192]:
                continue
            yield path, raw.decode("utf-8", errors="ignore")

    # 2. Every http(s) URL anywhere in the plugin must point to an allowlisted public/example host
    bad_urls = []
    for path, text in _iter_text_files():
        rel = path.relative_to(PLUGIN_DIR).as_posix()
        in_tests = "tests" in path.parts
        for match in URL_RE.finditer(text):
            raw_url = match.group(0)
            if "${" in raw_url or "<" in raw_url or "[" in raw_url or "%s" in raw_url:
                continue
            try:
                parsed = urlparse(raw_url)
                host = parsed.hostname or ""
            except ValueError:
                continue
            if host and not _is_allowed_host(host, in_tests=in_tests):
                bad_urls.append(f"{rel}: {raw_url}")
    assert not bad_urls, "Disallowed non-example URLs found:\n" + "\n".join(bad_urls)

    # 3. No pack-specific brief/criteria paths or private repo paths anywhere in the plugin
    #    (exempting only vendored public OWS validators, legacy tdd-unit test fixtures, and this test file)
    vendored_lock = SCRIPTS / "vendored.lock.json"
    exempt_rels = {
        "skills/status/tests/fixture/org-root/workflows/tdd-unit.yaml",
        "skills/workflow/tests/test_core_purity.py",
    }
    if vendored_lock.is_file():
        for entry in json.loads(vendored_lock.read_text(encoding="utf-8")).get("files", []):
            if isinstance(entry.get("dest"), str):
                exempt_rels.add(entry["dest"])

    forbidden_tokens = (
        "briefs/sw/",
        "criteria/sw/",
        "briefs/research/",
        "criteria/research/",
        "workflows/engineering/",
        "skills-private",
        "tf/cloud/",
        "infra-updates",
        "sw-development",
        "improvement-scan",
        "kauki",
        "teebor",
    )
    bad_refs = []
    for path, text in _iter_text_files():
        rel = path.relative_to(PLUGIN_DIR).as_posix()
        if rel in exempt_rels:
            continue
        # Public upstream repo pointer ("Teebor-Choka/skills") is allowed in vendoring docs/scripts.
        scrubbed = text.lower().replace("teebor-choka/skills", "")
        for token in forbidden_tokens:
            if token in scrubbed:
                bad_refs.append(f"{rel}: contains {token!r}")
    assert not bad_refs, "Forbidden private/pack-specific references found:\n" + "\n".join(bad_refs)

    # 4. Every workflow fixture under tests/ must remain a compact synthetic sample
    #    (<= 150 lines for YAML, <= 300 lines for prettier-formatted JSON)
    oversized = []
    for path in sorted(PLUGIN_DIR.rglob("*")):
        if not path.is_file() or "tests" not in path.parts:
            continue
        suffix = path.suffix.lower()
        if suffix not in (".yaml", ".yml", ".json"):
            continue
        is_wf_fixture = "workflows" in path.parts or (
            path.parent.name == "validate_org" and path.name not in ("manifest.json", "catalog.json")
        )
        if not is_wf_fixture:
            continue
        limit = 150 if suffix in (".yaml", ".yml") else 300
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > limit:
            oversized.append(f"{path.relative_to(PLUGIN_DIR).as_posix()}: {lines} lines (> {limit})")
    assert not oversized, "Oversized non-synthetic workflow fixtures found:\n" + "\n".join(oversized)


@pytest.mark.adversarial
def test_at_8_04_default_allow_legacy_flat_false(tmp_path):
    """AT-8-04: Assembled org root with org.lock.json deleted refuses by default and loads with --legacy-flat."""
    # 1. Build a synthetic pack
    pack_dir = tmp_path / "pack-a"
    pack_dir.mkdir(parents=True)
    (pack_dir / "workflows").mkdir()
    (pack_dir / "checks").mkdir()
    (pack_dir / "collectors").mkdir()
    (pack_dir / "bin").mkdir()

    tool_bin = pack_dir / "bin" / "tool"
    tool_bin.write_text("#!/bin/sh\necho '{\"ok\": true}'\n")
    tool_bin.chmod(0o755)

    (pack_dir / "checks" / "chk-a.py").write_text("import sys\nsys.exit(0)\n")
    (pack_dir / "collectors" / "m_a.py").write_text("print(0)\n")
    (pack_dir / "metrics.json").write_text(json.dumps({
        "m-a": {
            "scope": "node",
            "unit": "count",
            "better": "lower",
            "formula": "test metric",
            "collector": "collectors/m_a.py",
            "reads": ["run-ledger"],
        }
    }, sort_keys=True, indent=2))

    wf_doc = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "wf-a", "version": "0.1.0"},
        "do": [
            {
                "work": {
                    "run": {"shell": {"command": "tool", "arguments": []}},
                    "metadata": {
                        "org": {
                            "by": "code",
                            "bucket": "rule",
                            "role": "worker",
                            "metrics": ["m-a"],
                            "acceptance": [{"check": "chk-a"}],
                        }
                    },
                }
            }
        ],
    }
    (pack_dir / "workflows" / "wf-a.json").write_text(json.dumps(wf_doc, sort_keys=True, indent=2))

    pack_json = {
        "schema": "org-pack/v1",
        "name": "pack-a",
        "version": "1.0.0",
        "requires_core": ">=8.0.0-rc.1,<9.0.0",
        "requires_core_api": 1,
        "roles": {"worker": {"escalates-to": "owner"}},
        "workflows": {"wf-a": {"path": "workflows/wf-a.json", "floors": []}},
        "checks": {"chk-a": "shape"},
        "catalogs": ["metrics.json"],
    }
    (pack_dir / "pack.json").write_text(json.dumps(pack_json, sort_keys=True, indent=2))

    # 2. Build org.json config
    cfg_path = tmp_path / "org.json"
    cfg = {
        "schema": "org-config/v1",
        "owner": "example-owner",
        "namespace": "org",
        "packs": [{"name": "pack-a", "path": "packs/pack-a", "rev": "rev-a"}],
        "shared_roles": ["worker"],
        "vetoes": ["no unapproved merge"],
    }
    cfg_path.write_text(json.dumps(cfg, sort_keys=True, indent=2))

    out_dir = tmp_path / "assembled"
    assemble.assemble(cfg_path, out_dir, pack_overrides={"pack-a": pack_dir})
    lock_path = out_dir / "org.lock.json"
    assert lock_path.is_file(), "org.lock.json must be generated by assemble"

    # 3. Delete org.lock.json to simulate flat-legacy / missing lock root
    lock_path.unlink()
    assert not lock_path.exists()

    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier())
    key = b"k" * 32

    # 4. Default allow_legacy_flat=False must refuse the run and name missing org.lock.json
    ledger_refused = tmp_path / "refused.ledger"
    rt_default = ort.OrgRuntime(
        out_dir,
        ledger_path=ledger_refused,
        ledger_key=key,
        ring=ring,
        host=it.ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        collector=lambda *a, **k: 0,
    )
    res_default = rt_default.run("wf-a")
    assert res_default.status == "refused", f"Expected refused status, got: {res_default.status}"
    assert any("org.lock.json" in e for e in res_default.errors), (
        f"Errors must mention org.lock.json, got: {res_default.errors}"
    )

    # 5. Explicit allow_legacy_flat=True must succeed and stamp pack.name == 'flat-legacy'
    ledger_allowed = tmp_path / "allowed.ledger"
    rt_legacy = ort.OrgRuntime(
        out_dir,
        ledger_path=ledger_allowed,
        ledger_key=key,
        ring=ring,
        host=it.ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        allow_legacy_flat=True,
        collector=lambda *a, **k: 0,
    )
    res_legacy = rt_legacy.run("wf-a")
    assert res_legacy.status == "success", f"Expected success with allow_legacy_flat=True, got: {res_legacy.errors}"

    events = ort.RunLedger(ledger_allowed, key, readonly=True).read()
    hdr = events[0]["body"]
    assert hdr.get("pack", {}).get("name") == "flat-legacy", (
        f"Expected pack.name == 'flat-legacy', got: {hdr.get('pack')}"
    )
