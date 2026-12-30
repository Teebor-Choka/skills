"""Acceptance tests for Unit 0a: core version contract and pack/org/lock JSON Schemas (AT-0a-01..AT-0a-06)."""
import ast
import json
import os
import re
import shutil
import sys
from pathlib import Path

import jsonschema
import pytest

HERE = Path(__file__).resolve().parent
WORKFLOW_DIR = HERE.parent
PLUGIN_DIR = WORKFLOW_DIR.parents[1]
SCRIPTS = WORKFLOW_DIR / "scripts"
SCHEMAS_DIR = WORKFLOW_DIR / "schemas" / "org-core"
sys.path.insert(0, str(SCRIPTS))

import core_version as cv  # noqa: E402
import org_runtime as ort  # noqa: E402

SHA64 = re.compile(r"^[0-9a-f]{64}$")


def _minimal_pack(**over):
    doc = {
        "schema": "org-pack/v1",
        "name": "sample-pack",
        "version": "1.0.0",
        "requires_core": ">=8.0.0-rc.1,<9.0.0",
        "requires_core_api": 1,
        "roles": {},
        "workflows": {},
        "checks": {},
        "targets": {},
        "vetoes": [],
        "catalogs": [],
    }
    doc.update(over)
    return doc


def _full_pack():
    return _minimal_pack(
        name="devops",
        version="1.2.3",
        roles={
            "lead": {"escalates-to": "owner", "may-spawn": ["worker"]},
            "worker": {"escalates-to": "lead", "extra": {"isolated-context": True, "sees": ["lead"]}},
        },
        workflows={
            "release-pipeline": {
                "path": "workflows/release-pipeline.yaml",
                "floors": ["review", "approve", "verify"],
            }
        },
        checks={"manifests-complete": "shape"},
        targets={"lead-time": {"at-most": 24, "per": "item"}},
        vetoes=["no apply without approval"],
        catalogs=["metrics.devops.json"],
    )


def _minimal_org_config(**over):
    doc = {
        "schema": "org-config/v1",
        "owner": "example-owner",
        "namespace": "org",
        "packs": [{"name": "devops", "path": "packs/devops"}],
    }
    doc.update(over)
    return doc


def _full_org_config():
    return _minimal_org_config(
        packs=[
            {"name": "common", "path": "packs/common"},
            {"name": "devops", "path": "packs/devops", "rev": "git:abc123"},
        ],
        shared_roles=["lead", "reviewer", "approver"],
        proposer_roles={"improver": ["free", "ordinary"]},
        vetoes=["no merge without approver"],
        targets={"spec-rework": {"at-most": 1, "per": "item"}},
        policies={"release-pipeline": {"mode": "single"}},
    )


def _valid_org_lock(**over):
    doc = {
        "schema": "org-lock/v1",
        "core": {
            "version": cv.CORE_VERSION,
            "api": 1,
            "engine_digest": "a" * 64,
        },
        "org": {"owner": "example-owner", "namespace": "org"},
        "packs": {
            "devops": {
                "version": "1.0.0",
                "requires_core": ">=8.0.0-rc.1,<9.0.0",
                "requires_core_api": 1,
                "source": "packs/devops",
                "rev": "git:0123456789abcdef",
                "sha256": "b" * 64,
                "workflows": {"release-pipeline": "0.1.0"},
            }
        },
    }
    doc.update(over)
    return doc


def _copy_plugin(tmp_path, name):
    dst = tmp_path / name
    shutil.copytree(
        PLUGIN_DIR,
        dst,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
    )
    return dst / "skills" / "workflow"


# ---------------------------------------------------------------- AT-0a-01


def test_at_0a_01_identity_and_shebang_parity(tmp_path):
    """AT-0a-01: identity parity with plugin.json and identical engine_digest across host vs Nix shebangs."""
    plugin_meta = json.loads((PLUGIN_DIR / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    ident = cv.identity(WORKFLOW_DIR)
    assert ident.version == plugin_meta["version"]
    assert ident.version == cv.CORE_VERSION
    assert ident.api == 1
    assert cv.CORE_API == 1
    assert cv.CORE_BINS == ("org-memory",)
    assert SHA64.fullmatch(ident.digest)
    assert "scripts/core_version.py" in ident.files
    assert "bin/org-memory" in ident.files

    copy_a = _copy_plugin(tmp_path, "host")
    copy_b = _copy_plugin(tmp_path, "nix")

    # Normalize Copy A to portable shebangs and Copy B to Nix store shebangs on every #! file
    nix_py = b"#!/nix/store/00000000000000000000000000000000-python3-3.13.0/bin/python3\n"
    portable_py = b"#!/usr/bin/env python3\n"
    rewritten = 0
    for rel in sorted(cv.engine_file_map(copy_a)):
        pa, pb = copy_a / rel, copy_b / rel
        raw = pa.read_bytes()
        if raw.startswith(b"#!"):
            rest = raw.split(b"\n", 1)[1] if b"\n" in raw else b""
            pa.write_bytes(portable_py + rest)
            pb.write_bytes(nix_py + rest)
            rewritten += 1
    assert rewritten >= 1

    id_a = cv.identity(copy_a)
    id_b = cv.identity(copy_b)
    assert id_a.digest == id_b.digest
    assert SHA64.fullmatch(id_a.digest)
    # Raw bytes stay preserved in files map
    sample = next(rel for rel, data in id_b.files.items() if data.startswith(b"#!/nix/store/"))
    assert id_a.files[sample].startswith(portable_py)
    assert id_b.files[sample].startswith(nix_py)


# ---------------------------------------------------------------- AT-0a-02


def test_at_0a_02_semver_prerelease_ranges():
    """AT-0a-02: SemVer 2.0.0 ordering, prerelease precedence, and multi-clause ranges."""
    assert cv.parse_semver("8.0.0-rc.1") < cv.parse_semver("8.0.0-rc.2")
    assert cv.parse_semver("8.0.0-rc.2") < cv.parse_semver("8.0.0")
    assert cv.parse_semver("1.0.0-alpha.2") < cv.parse_semver("1.0.0-alpha.10")
    assert cv.parse_semver("1.0.0-alpha.1") < cv.parse_semver("1.0.0-alpha.beta")
    assert cv.parse_semver("8.2.0") < cv.parse_semver("8.10.0")
    assert cv.parse_semver("8.0.0+build.1") == cv.parse_semver("8.0.0+build.2")

    assert cv.satisfies("8.0.0-rc.1", ">=8.0.0-rc.1,<9.0.0") is True
    assert cv.satisfies("8.0.0-rc.2", ">=8.0.0-rc.1,<9.0.0") is True
    assert cv.satisfies("8.0.0", ">=8.0.0-rc.1,<9.0.0") is True
    assert cv.satisfies("8.1.2", ">=8.0.0-rc.1,<9.0.0") is True
    assert cv.satisfies("8.0.0-rc.1", ">=8.0.0,<9.0.0") is False
    assert cv.satisfies("8.0.0", ">=8.0.0,<9.0.0") is True
    assert cv.satisfies("8.10.0", ">8.2.0") is True
    assert cv.satisfies("9.0.0", ">=8.0.0-rc.1,<9.0.0") is False
    assert cv.satisfies("7.9.9", ">=8.0.0") is False
    assert cv.satisfies("8.0.0", "==8.0.0") is True
    assert cv.satisfies("8.0.1", "!=8.0.0,<=8.0.1") is True
    assert cv.satisfies("8.0.0", "!=8.0.0") is False


# ---------------------------------------------------------------- AT-0a-03


def test_at_0a_03_valid_schemas():
    """AT-0a-03: JSON Schemas are valid Draft 2020-12 and accept minimal + full pack/org/lock docs."""
    for name in ("pack.schema.json", "org-config.schema.json", "org-lock.schema.json"):
        schema = json.loads((SCHEMAS_DIR / name).read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)

    pack_schema = json.loads((SCHEMAS_DIR / "pack.schema.json").read_text(encoding="utf-8"))
    org_schema = json.loads((SCHEMAS_DIR / "org-config.schema.json").read_text(encoding="utf-8"))
    lock_schema = json.loads((SCHEMAS_DIR / "org-lock.schema.json").read_text(encoding="utf-8"))

    for doc in (_minimal_pack(), _full_pack()):
        jsonschema.Draft202012Validator(pack_schema).validate(doc)
        assert cv.validate_pack_schema(doc) == []

    for doc in (_minimal_org_config(), _full_org_config()):
        jsonschema.Draft202012Validator(org_schema).validate(doc)
        assert cv.validate_org_config_schema(doc) == []

    lock_doc = _valid_org_lock()
    jsonschema.Draft202012Validator(lock_schema).validate(lock_doc)
    assert cv.validate_org_lock_schema(lock_doc) == []


# ---------------------------------------------------------------- AT-0a-04


@pytest.mark.parametrize(
    "bad_version",
    ["", None, 123, "8.0", "v8.0.0", "08.0.0", "8.01.0", "8.0.0-", "8.0.0-01", "8.0.0-rc..1", "8.0.0+"],
)
def test_at_0a_04_malformed_semver_raises(bad_version):
    with pytest.raises(ValueError):
        cv.parse_semver(bad_version)


@pytest.mark.parametrize(
    "bad_constraint",
    ["", None, 42, ">=8.0.0 || >=9.0.0", "~8.0.0", "^8.0.0", ">=", ">=8.0", ">=8.0.0, ", ",>=8.0.0", "==v8.0.0"],
)
def test_at_0a_04_malformed_constraint_raises(bad_constraint):
    with pytest.raises(ValueError):
        cv.satisfies("8.0.0", bad_constraint)


# ---------------------------------------------------------------- AT-0a-05


def test_at_0a_05_invalid_pack_org_lock_schemas():
    """AT-0a-05: Missing/invalid required fields and unknown top-level keys fail closed with located errors."""
    missing_req = _minimal_pack()
    del missing_req["requires_core"]
    errs = cv.validate_pack_schema(missing_req)
    assert any("requires_core" in e for e in errs)

    missing_api = _minimal_pack()
    del missing_api["requires_core_api"]
    errs = cv.validate_pack_schema(missing_api)
    assert any("requires_core_api" in e for e in errs)

    for bad_api in ("1", 0, -1, True):
        errs = cv.validate_pack_schema(_minimal_pack(requires_core_api=bad_api))
        assert any("requires_core_api" in e for e in errs)

    errs = cv.validate_pack_schema(_minimal_pack(requires_core="~8.0.0"))
    assert any("requires_core" in e for e in errs)

    errs = cv.validate_pack_schema(_minimal_pack(rogue=1))
    assert any("rogue" in e for e in errs)

    errs = cv.validate_org_config_schema(_minimal_org_config(packs=[]))
    assert any("packs" in e for e in errs)

    errs = cv.validate_org_lock_schema(_valid_org_lock(schema="org-lock/v99"))
    assert any("schema" in e for e in errs)

    # JSON Schema <-> Python validator parity on SemVer patterns and kebab-case propertyNames
    pack_v = jsonschema.Draft202012Validator(json.loads((SCHEMAS_DIR / "pack.schema.json").read_text(encoding="utf-8")))
    org_v = jsonschema.Draft202012Validator(json.loads((SCHEMAS_DIR / "org-config.schema.json").read_text(encoding="utf-8")))
    lock_v = jsonschema.Draft202012Validator(json.loads((SCHEMAS_DIR / "org-lock.schema.json").read_text(encoding="utf-8")))

    bad_pack = _minimal_pack(version="hello", requires_core="world!")
    assert cv.validate_pack_schema(bad_pack)
    assert list(pack_v.iter_errors(bad_pack))

    bad_org = _minimal_org_config(proposer_roles={"Not_Kebab": ["free"]})
    assert cv.validate_org_config_schema(bad_org)
    assert list(org_v.iter_errors(bad_org))

    bad_lock = _valid_org_lock(packs={"Bad_Pack": _valid_org_lock()["packs"]["devops"]})
    assert cv.validate_org_lock_schema(bad_lock)
    assert list(lock_v.iter_errors(bad_lock))

    bad_wf_lock = _valid_org_lock()
    bad_wf_lock["packs"]["devops"]["workflows"] = {"Bad_Workflow": "0.1.0"}
    assert cv.validate_org_lock_schema(bad_wf_lock)
    assert list(lock_v.iter_errors(bad_wf_lock))


# ---------------------------------------------------------------- AT-0a-06


def test_at_0a_06_symlink_escape_and_no_stale_cache(tmp_path):
    """AT-0a-06: Symlink outside engine dir raises FileMapError; engine_digest never returns stale cached hash."""
    copy_a = _copy_plugin(tmp_path, "escape")
    outside = tmp_path / "secret.txt"
    outside.write_text("do not read", encoding="utf-8")
    os.symlink(outside, copy_a / "scripts" / "evil.py")
    with pytest.raises((cv.FileMapError, ort.FileMapError), match="evil.py"):
        cv.engine_file_map(copy_a)

    copy_b = _copy_plugin(tmp_path, "live")
    d1 = cv.engine_digest(copy_b)
    target = copy_b / "scripts" / "org_runtime.py"
    target.write_bytes(target.read_bytes() + b"\n# tamper\n")
    d2 = cv.engine_digest(copy_b)
    assert d1 != d2


def test_inv2_core_version_stdlib_only():
    """INV-2: core_version.py imports Python 3.13 stdlib (plus sibling core modules) only."""
    tree = ast.parse((SCRIPTS / "core_version.py").read_text(encoding="utf-8"))
    stdlib = set(sys.stdlib_module_names)
    local_mods = {p.stem for p in SCRIPTS.glob("*.py")}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib or top in local_mods, f"non-stdlib import: {top}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib or top in local_mods, f"non-stdlib import: {top}"
