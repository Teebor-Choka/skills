"""The OWS validators are vendored from the public `ows` plugin: the copies may not drift from it.

`scripts/vendored.lock.json` lists each vendored file. The copies are compared byte for byte with the same files
of the flake's `skills-public` input, which the organization-tests check exposes as $SKILLS_PUBLIC (the root of a
public marketplace tree). Without $SKILLS_PUBLIC only the lock is checked against the copies.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3]
SCRIPTS = PLUGIN / "skills" / "workflow" / "scripts"
LOCK = SCRIPTS / "vendored.lock.json"
NAMES = {"expr.py", "validate_catalog.py", "validate_manifest.py", "validate_org.py"}
HOW = ("re-vendor with `python3 skills/workflow/scripts/vendor-ows.py --public <checkout of Teebor-Choka/skills> "
       "--rev <its commit>` from the plugin directory, and bump the flake's skills-public input to the same commit")


def lock_entries():
    assert LOCK.is_file(), f"{LOCK} is missing: {HOW}"
    entries = json.loads(LOCK.read_text())["files"]
    assert {Path(e["dest"]).name for e in entries} == NAMES and len(entries) == len(NAMES), \
        f"the lock must list exactly {sorted(NAMES)}"
    return entries


def test_the_lock_matches_the_vendored_copies():
    for e in lock_entries():
        got = hashlib.sha256((PLUGIN / e["dest"]).read_bytes()).hexdigest()
        assert got == e["sha256"], f"{e['dest']}: sha256 {got} is not the locked {e['sha256']}: {HOW}"


def test_the_copies_equal_the_skills_public_input():
    public = os.environ.get("SKILLS_PUBLIC")
    if not public:
        pytest.skip("SKILLS_PUBLIC is not set (the organization-tests flake check sets it)")
    assert Path(public).is_dir(), f"SKILLS_PUBLIC={public} is not a directory"
    for e in lock_entries():
        src = Path(public) / e["source"]
        assert src.is_file(), f"{e['source']} is not in skills-public: {HOW}"
        assert (PLUGIN / e["dest"]).read_bytes() == src.read_bytes(), \
            f"{e['dest']} drifted from skills-public {e['source']}: {HOW}"


def test_the_vendored_modules_import_as_top_level_scripts():
    # The plugin puts scripts/ on sys.path and imports `validate_manifest` with no package, so the public file's
    # `if __package__:` takes its script branch and shares validate_catalog's error classes.
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import validate_catalog, validate_manifest, validate_org, expr; "
            "assert validate_manifest.LoadError is validate_catalog.LoadError; "
            "assert validate_manifest.UsageError is validate_catalog.UsageError")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPTS)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    for name in ("validate_manifest.py", "validate_catalog.py", "validate_org.py"):
        r = subprocess.run([sys.executable, "-I", str(SCRIPTS / name), "--help"], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: {r.stderr}"


def test_single_byte_drift_is_detected(monkeypatch):
    """AT-0c-02: flipping 1 byte in vendored validate_manifest.py fails lock check naming the file."""
    real_read_bytes = Path.read_bytes

    def tampered_read_bytes(path):
        data = real_read_bytes(path)
        if path.name == "validate_manifest.py":
            return data + b"#"
        return data

    monkeypatch.setattr(Path, "read_bytes", tampered_read_bytes)
    with pytest.raises(AssertionError, match=r"validate_manifest\.py.*sha256"):
        test_the_lock_matches_the_vendored_copies()

