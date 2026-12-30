"""Tests for scripts/vendor-ows.py: re-vendor the public `ows` validators into a plugin tree and rewrite the lock."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vendor-ows.py"
REV = "1aad27ed2b0d556952b44d3de2808f4be9eb87f2"
SRC = "engineering/tools/ows/skills/reader/scripts/ows/"
NAMES = ("expr.py", "validate_catalog.py", "validate_manifest.py", "validate_org.py")
LOCK = "skills/workflow/scripts/vendored.lock.json"


def trees(tmp_path):
    public, plugin = tmp_path / "public", tmp_path / "plugin"
    (public / SRC).mkdir(parents=True)
    (plugin / "skills/workflow/scripts").mkdir(parents=True)
    for i, name in enumerate(NAMES):
        (public / SRC / name).write_bytes(f"# public {name}\r\nx = {i}\n".encode())
        (plugin / "skills/workflow/scripts" / name).write_bytes(b"# old private copy\n")
    return public, plugin


def vendor(public, plugin, rev=REV):
    return subprocess.run([sys.executable, str(SCRIPT), "--public", str(public), "--rev", rev, "--plugin", str(plugin)],
                          capture_output=True, text=True)


def test_it_copies_the_public_bytes_and_writes_the_lock(tmp_path):
    public, plugin = trees(tmp_path)
    r = vendor(public, plugin)
    assert r.returncode == 0, r.stderr
    lock = json.loads((plugin / LOCK).read_text())
    assert [e["dest"] for e in lock["files"]] == [f"skills/workflow/scripts/{n}" for n in NAMES]
    for e, name in zip(lock["files"], NAMES):
        src = (public / SRC / name).read_bytes()
        assert e["source"] == SRC + name and e["rev"] == REV
        assert e["sha256"] == hashlib.sha256(src).hexdigest()
        assert (plugin / e["dest"]).read_bytes() == src


def test_a_second_run_changes_nothing(tmp_path):
    public, plugin = trees(tmp_path)
    assert vendor(public, plugin).returncode == 0
    first = (plugin / LOCK).read_bytes()
    assert vendor(public, plugin).returncode == 0
    assert (plugin / LOCK).read_bytes() == first
    assert first.endswith(b"}\n") and b"\t" not in first


def test_a_missing_public_file_changes_nothing(tmp_path):
    public, plugin = trees(tmp_path)
    (public / SRC / "expr.py").unlink()
    r = vendor(public, plugin)
    assert r.returncode == 1 and SRC + "expr.py" in r.stderr
    assert not (plugin / LOCK).exists()
    for name in NAMES:
        assert (plugin / "skills/workflow/scripts" / name).read_bytes() == b"# old private copy\n"


def test_the_rev_must_be_a_full_commit_hash(tmp_path):
    public, plugin = trees(tmp_path)
    for rev in ("1aad27e", "main", REV.upper()):
        r = vendor(public, plugin, rev)
        assert r.returncode == 2 and "rev" in r.stderr, rev
    assert not (plugin / LOCK).exists()
