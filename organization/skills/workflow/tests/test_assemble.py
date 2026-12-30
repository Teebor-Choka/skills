"""Acceptance tests for Unit 4 (#151): pack compiler (`org assemble`, `validate-pack`) and pure Nix `mkOrgRoot`.

Maps 1:1 to AT-4-01 through AT-4-08 in acceptance-tests.md.
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKFLOW_DIR = HERE.parent
PLUGIN_DIR = WORKFLOW_DIR.parents[1]
SCRIPTS = WORKFLOW_DIR / "scripts"
REPO_ROOT = next(
    (p for p in PLUGIN_DIR.parents if (p / ".claude-plugin" / "marketplace.json").is_file()),
    PLUGIN_DIR.parent,
)
sys.path.insert(0, str(SCRIPTS))

import core_version as cv  # noqa: E402
import org as org_cli  # noqa: E402
import org_runtime as ort  # noqa: E402
from interpreter import ScriptedHost  # noqa: E402

KEY = b"k" * 32


class FakeVerifier:
    def verify(self, principal, keys, payload, sig, namespace):
        return sig == f"by:{principal}" and bool(keys)


def _cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = org_cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _wf_doc(name, *, version="0.2.0", command="tool", check_name="ok", role="worker", metric="m-a", extra_tasks=()):
    tasks = [
        {
            "work": {
                "run": {"shell": {"command": command, "arguments": []}},
                "metadata": {
                    "org": {
                        "by": "code",
                        "bucket": "rule",
                        "role": role,
                        "metrics": [metric],
                        "acceptance": [{"check": check_name}],
                    }
                },
            }
        }
    ]
    tasks.extend(extra_tasks)
    return {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": name, "version": version},
        "do": tasks,
    }


def _make_pack(
    base: Path,
    name: str,
    *,
    version="1.0.0",
    requires_core=">=8.0.0-rc.1,<9.0.0",
    requires_core_api=1,
    wf_name=None,
    wf_version="0.2.0",
    wf_floors=(),
    wf_doc=None,
    roles=None,
    checks=None,
    check_files=None,
    metrics=None,
    bin_files=None,
    briefs=None,
    crafts=None,
    targets=None,
    vetoes=None,
    catalogs=None,
):
    pdir = base / name
    pdir.mkdir(parents=True, exist_ok=True)
    wf_name = wf_name or f"{name}-wf"
    check_name = next(iter(checks)) if checks else f"{name}-ok"
    metric_name = next(iter(metrics)) if metrics else f"m-{name}"
    cmd_name = next(iter(bin_files)) if bin_files else f"bin-{name}"

    if roles is None:
        roles = {"worker": {"escalates-to": "owner"}}
    if checks is None:
        checks = {check_name: "shape"}
    if metrics is None:
        metrics = {
            metric_name: {
                "scope": "node",
                "unit": "count",
                "better": "lower",
                "formula": "test metric",
                "collector": f"collectors/{name}_m.py",
                "reads": ["run-ledger"],
            }
        }
        (pdir / "collectors").mkdir(parents=True, exist_ok=True)
        (pdir / "collectors" / f"{name}_m.py").write_text("print(1)\n")
    if catalogs is None:
        catalogs = ["metrics.json"]
    if metrics:
        (pdir / catalogs[0]).write_text(json.dumps(metrics, sort_keys=True, indent=2) + "\n")

    if check_files is None:
        check_files = {f"{check_name}.py": "import sys\nsys.exit(0)\n"}
    if check_files:
        (pdir / "checks").mkdir(parents=True, exist_ok=True)
        for fn, body in check_files.items():
            (pdir / "checks" / fn).write_text(body)

    if bin_files is None:
        bin_files = {cmd_name: ("#!/bin/sh\necho '{\"ok\": true}'\n", 0o755)}
    if bin_files:
        (pdir / "bin").mkdir(parents=True, exist_ok=True)
        for fn, spec in bin_files.items():
            body, mode = spec if isinstance(spec, tuple) else (spec, 0o755)
            bp = pdir / "bin" / fn
            bp.write_text(body)
            os.chmod(bp, mode)

    if wf_doc is None:
        wf_doc = _wf_doc(wf_name, version=wf_version, command=cmd_name, check_name=check_name, metric=metric_name)
    (pdir / "workflows").mkdir(parents=True, exist_ok=True)
    (pdir / "workflows" / f"{wf_name}.json").write_text(json.dumps(wf_doc, sort_keys=True, indent=2) + "\n")

    if briefs:
        (pdir / "briefs").mkdir(parents=True, exist_ok=True)
        for fn, body in briefs.items():
            (pdir / "briefs" / fn).write_text(body)

    if crafts:
        (pdir / "crafts").mkdir(parents=True, exist_ok=True)
        lock_entries = []
        for cname, body in sorted(crafts.items()):
            cpath = pdir / "crafts" / f"{cname}.md"
            cpath.parent.mkdir(parents=True, exist_ok=True)
            data = body.encode("utf-8") if isinstance(body, str) else body
            cpath.write_bytes(data)
            lock_entries.append({
                "name": cname,
                "source": f"skills/{cname}.md",
                "dest": f"crafts/{cname}.md",
                "sha256": hashlib.sha256(data).hexdigest(),
            })
        (pdir / "crafts" / "crafts.lock.json").write_text(
            json.dumps({"crafts": lock_entries}, sort_keys=True, indent=2) + "\n"
        )

    pack_doc = {
        "schema": "org-pack/v1",
        "name": name,
        "version": version,
        "requires_core": requires_core,
        "requires_core_api": requires_core_api,
        "roles": roles,
        "workflows": {wf_name: {"path": f"workflows/{wf_name}.json", "floors": list(wf_floors)}},
        "checks": checks,
        "catalogs": list(catalogs),
    }
    if targets:
        pack_doc["targets"] = targets
    if vetoes:
        pack_doc["vetoes"] = list(vetoes)
    (pdir / "pack.json").write_text(json.dumps(pack_doc, sort_keys=True, indent=2) + "\n")
    return pdir


def _write_org_config(path: Path, packs: list[dict], **extra):
    cfg = {
        "schema": "org-config/v1",
        "owner": "example-owner",
        "namespace": "org",
        "packs": packs,
        "vetoes": ["no unapproved merge"],
    }
    cfg.update(extra)
    path.write_text(json.dumps(cfg, sort_keys=True, indent=2) + "\n")
    return path


# ---------------------------------------------------------------- AT-4-01


def test_at_4_01_multi_pack_assembly_and_execution(tmp_path):
    """AT-4-01: Assemble 2 synthetic packs (with mode 0755 bin/tool), verify lock/core metrics, and run both workflows."""
    packs_dir = tmp_path / "packs"
    pack_a = _make_pack(
        packs_dir,
        "pack-a",
        version="1.2.0",
        wf_name="wf-a",
        wf_version="0.4.0",
        bin_files={"tool": ("#!/bin/sh\necho '{\"from\": \"a\"}'\n", 0o755)},
    )
    pack_b = _make_pack(
        packs_dir,
        "pack-b",
        version="2.0.1",
        wf_name="wf-b",
        wf_version="0.5.0",
        bin_files={"helper-b": ("#!/bin/sh\necho '{\"from\": \"b\"}'\n", 0o755)},
    )
    cfg = _write_org_config(
        tmp_path / "org.json",
        [
            {"name": "pack-a", "path": "packs/pack-a", "rev": "rev-a"},
            {"name": "pack-b", "path": "packs/pack-b", "rev": "rev-b"},
        ],
        shared_roles=["worker"],
    )
    out_dir = tmp_path / "assembled"

    code, stdout, stderr = _cli(
        "assemble",
        "--config",
        str(cfg),
        "--out",
        str(out_dir),
        "--pack",
        f"pack-a={pack_a}",
        "--pack",
        f"pack-b={pack_b}",
    )
    assert code == 0, (stdout, stderr)

    # Executable bit preserved on bin/tool.
    tool_mode = stat.S_IMODE((out_dir / "bin" / "tool").stat().st_mode)
    assert tool_mode & 0o111 == 0o111, oct(tool_mode)

    # Core runtime + memory catalogs & collectors auto-included.
    assert (out_dir / "metrics.runtime.json").is_file()
    assert (out_dir / "metrics.memory.json").is_file()
    assert (out_dir / "collectors" / "runtime").is_dir()
    assert (out_dir / "collectors" / "memory").is_dir()

    # org.lock.json is valid org-lock/v1 with zero timestamps and exact pack/workflow versions.
    lock_text = (out_dir / "org.lock.json").read_text()
    lock = json.loads(lock_text)
    assert cv.validate_org_lock_schema(lock) == []
    assert "timestamp" not in lock_text and "generated_at" not in lock_text
    assert lock["packs"]["pack-a"]["version"] == "1.2.0"
    assert lock["packs"]["pack-a"]["workflows"] == {"wf-a": "0.4.0"}
    assert lock["packs"]["pack-b"]["version"] == "2.0.1"
    assert lock["packs"]["pack-b"]["workflows"] == {"wf-b": "0.5.0"}

    # Execute both workflows cleanly via OrgRuntime with strict allow_legacy_flat=False.
    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier())
    for wf_name, expected_pack in (("wf-a", "pack-a"), ("wf-b", "pack-b")):
        lpath = tmp_path / f"{wf_name}.ledger"
        rt = ort.OrgRuntime(
            out_dir,
            ledger_path=lpath,
            ledger_key=KEY,
            ring=ring,
            host=ScriptedHost(),
            snapshots=ort.UNENFORCED,
            frozen=ort.NO_OUTSIDE,
            allow_legacy_flat=False,
            collector=lambda *a, **k: 0,
        )
        res = rt.run(wf_name)
        assert res.status == "success", res.errors
        hdr = ort.RunLedger(lpath, KEY, readonly=True).read()[0]["body"]
        assert hdr["pack"]["name"] == expected_pack


# ---------------------------------------------------------------- AT-4-02


def test_at_4_02_cli_and_nix_mk_org_root_byte_identical(tmp_path):
    """AT-4-02: Identical 2 synthetic packs + org.json assembled via CLI and via Nix mkOrgRoot have 0 bytes diff."""
    if shutil.which("nix") is None:
        pytest.skip("nix is not available in this environment")
    # Skip inside Nix sandbox where nested `nix build` cannot reach the Nix daemon.
    if os.environ.get("NIX_BUILD_TOP"):
        pytest.skip("nested nix build unavailable inside Nix sandbox")

    packs_dir = tmp_path / "packs"
    pack_a = _make_pack(
        packs_dir,
        "pack-a",
        version="1.0.0",
        wf_name="wf-a",
        bin_files={"tool-a": ("#!/usr/bin/env python3\nprint('{\"ok\": true}')\n", 0o755)},
    )
    pack_b = _make_pack(
        packs_dir,
        "pack-b",
        version="1.1.0",
        wf_name="wf-b",
        bin_files={"tool-b": ("#!/usr/bin/env sh\necho '{\"ok\": true}'\n", 0o755)},
    )
    cfg = _write_org_config(
        tmp_path / "org.json",
        [
            {"name": "pack-a", "path": "packs/pack-a", "rev": "pin-a"},
            {"name": "pack-b", "path": "packs/pack-b", "rev": "pin-b"},
        ],
        shared_roles=["worker"],
    )

    cli_out = tmp_path / "cli-out"
    code, stdout, stderr = _cli(
        "assemble",
        "--config",
        str(cfg),
        "--out",
        str(cli_out),
        "--pack",
        f"pack-a={pack_a}",
        "--pack",
        f"pack-b={pack_b}",
    )
    assert code == 0, (stdout, stderr)

    # Determine current Nix system.
    sys_r = subprocess.run(
        ["nix", "eval", "--impure", "--raw", "--expr", "builtins.currentSystem"],
        capture_output=True,
        text=True,
        check=True,
    )
    nix_system = sys_r.stdout.strip()

    expr = (
        f'let f = builtins.getFlake "path:{REPO_ROOT}"; '
        f'in f.lib.{nix_system}.mkOrgRoot {{ '
        f'config = {cfg}; '
        f'packs = {{ "pack-a" = {pack_a}; "pack-b" = {pack_b}; }}; '
        f'}}'
    )
    nix_r = subprocess.run(
        ["nix", "build", "--impure", "--no-link", "--print-out-paths", "--expr", expr],
        capture_output=True,
        text=True,
    )
    assert nix_r.returncode == 0, (nix_r.stdout, nix_r.stderr)
    nix_out = Path(nix_r.stdout.strip().splitlines()[-1])

    diff_r = subprocess.run(["diff", "-ruN", str(cli_out), str(nix_out)], capture_output=True, text=True)
    assert diff_r.returncode == 0 and diff_r.stdout == "", f"CLI vs Nix diff:\n{diff_r.stdout}\n{diff_r.stderr}"


# ---------------------------------------------------------------- AT-4-03


def test_at_4_03_replace_and_link_publish_modes(tmp_path):
    """AT-4-03: Existing --out refused without flag; --replace swaps cleanly; --link updates symlink atomically."""
    packs_dir = tmp_path / "packs"
    pack_a = _make_pack(packs_dir, "pack-a", version="1.0.0", wf_name="wf-a")
    cfg = _write_org_config(tmp_path / "org.json", [{"name": "pack-a", "path": "packs/pack-a"}])

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    sentinel = out_dir / "keep.txt"
    sentinel.write_text("original")

    # (a) without flag -> exit 1, --out unchanged
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(out_dir), "--pack", f"pack-a={pack_a}")
    assert code == 1
    assert sentinel.read_text() == "original"

    # (b) --replace -> succeeds, zero leftover .assemble-* or .old dirs
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(out_dir), "--pack", f"pack-a={pack_a}", "--replace")
    assert code == 0, err
    assert (out_dir / "manifest.json").is_file()
    assert not sentinel.exists()
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".assemble")]
    assert leftovers == []

    # (c) --link -> creates symlink and atomically swaps on v2 update
    link_out = tmp_path / "current-root"
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(link_out), "--pack", f"pack-a={pack_a}", "--link")
    assert code == 0, err
    assert link_out.is_symlink()
    first_target = os.readlink(link_out)
    assert (link_out / "org.lock.json").is_file()

    # Bump pack version and re-run --link -> symlink updates atomically to new target.
    pdoc = json.loads((pack_a / "pack.json").read_text())
    pdoc["version"] = "1.0.1"
    (pack_a / "pack.json").write_text(json.dumps(pdoc, sort_keys=True))
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(link_out), "--pack", f"pack-a={pack_a}", "--link")
    assert code == 0, err
    assert link_out.is_symlink()
    assert os.readlink(link_out) != first_target
    assert json.loads((link_out / "org.lock.json").read_text())["packs"]["pack-a"]["version"] == "1.0.1"


# ---------------------------------------------------------------- AT-4-04


def test_at_4_04_standalone_validate_pack(tmp_path):
    """AT-4-04: Valid pack exits 0; unknown key in roles.x.extra or metric extra exits 1 naming bad key."""
    good = _make_pack(tmp_path, "good-pack")
    code, out, err = _cli("validate-pack", str(good))
    assert code == 0, (out, err)

    bad_role = _make_pack(
        tmp_path,
        "bad-role-extra",
        roles={"worker": {"escalates-to": "owner", "extra": {"rogue-flag": True}}},
    )
    code, out, err = _cli("validate-pack", str(bad_role))
    assert code == 1
    assert "rogue-flag" in (out + err)

    bad_metric = _make_pack(
        tmp_path,
        "bad-metric-extra",
        metrics={
            "m-bad": {
                "scope": "node",
                "unit": "count",
                "better": "lower",
                "formula": "bad",
                "collector": "collectors/bad_m.py",
                "reads": ["run-ledger"],
                "extra": {"rogue-metric-key": 1},
            }
        },
    )
    (bad_metric / "collectors").mkdir(exist_ok=True)
    (bad_metric / "collectors" / "bad_m.py").write_text("print(1)\n")
    code, out, err = _cli("validate-pack", str(bad_metric))
    assert code == 1
    assert "rogue-metric-key" in (out + err)


# ---------------------------------------------------------------- AT-4-05


def test_at_4_05_fail_closed_collisions(tmp_path):
    """AT-4-05: Two packs colliding on workflow, check, bin, metric, craft, brief, or role conflict all exit 1."""
    cases = []

    # (a) workflow name collision
    d = tmp_path / "a"
    pa = _make_pack(d, "pack-a", wf_name="same-wf")
    pb = _make_pack(d, "pack-b", wf_name="same-wf")
    cases.append(("workflow", d, pa, pb, "same-wf"))

    # (b) check name collision
    d = tmp_path / "b"
    pa = _make_pack(d, "pack-a", checks={"approver-independent": "shape"}, check_files={"approver-independent.py": "import sys\nsys.exit(0)\n"})
    pb = _make_pack(d, "pack-b", checks={"approver-independent": "shape"}, check_files={"approver-independent.py": "import sys\nsys.exit(0)\n"})
    cases.append(("check", d, pa, pb, "approver-independent"))

    # (c) bin/helper collision
    d = tmp_path / "c"
    pa = _make_pack(d, "pack-a", bin_files={"helper": ("#!/bin/sh\nexit 0\n", 0o755)})
    pb = _make_pack(d, "pack-b", bin_files={"helper": ("#!/bin/sh\nexit 0\n", 0o755)})
    cases.append(("bin", d, pa, pb, "bin/helper"))

    # (d) metric name collision
    d = tmp_path / "d"
    pa = _make_pack(d, "pack-a", metrics={"dup-metric": {"scope": "node", "unit": "count", "better": "lower", "formula": "f", "collector": "collectors/a.py", "reads": ["run-ledger"]}})
    (pa / "collectors").mkdir(exist_ok=True)
    (pa / "collectors" / "a.py").write_text("print(1)\n")
    pb = _make_pack(d, "pack-b", metrics={"dup-metric": {"scope": "node", "unit": "count", "better": "lower", "formula": "f", "collector": "collectors/b.py", "reads": ["run-ledger"]}})
    (pb / "collectors").mkdir(exist_ok=True)
    (pb / "collectors" / "b.py").write_text("print(1)\n")
    cases.append(("metric", d, pa, pb, "dup-metric"))

    # (e) craft name collision
    d = tmp_path / "e"
    pa = _make_pack(d, "pack-a", crafts={"demo/rule": "rule a\n"})
    pb = _make_pack(d, "pack-b", crafts={"demo/rule": "rule b\n"})
    cases.append(("craft", d, pa, pb, "demo/rule"))

    # (f) relative brief path collision
    d = tmp_path / "f"
    pa = _make_pack(d, "pack-a", briefs={"shared.md": "a\n"})
    pb = _make_pack(d, "pack-b", briefs={"shared.md": "b\n"})
    cases.append(("brief", d, pa, pb, "briefs/shared.md"))

    # (g) conflicting reviewer.escalates-to
    d = tmp_path / "g"
    pa = _make_pack(d, "pack-a", roles={"worker": {"escalates-to": "owner"}, "reviewer": {"escalates-to": "owner"}})
    pb = _make_pack(d, "pack-b", roles={"worker": {"escalates-to": "owner"}, "lead": {"escalates-to": "owner"}, "reviewer": {"escalates-to": "lead"}})
    cases.append(("role", d, pa, pb, "reviewer"))

    for label, d, pa, pb, expected in cases:
        cfg = _write_org_config(
            d / "org.json",
            [{"name": "pack-a", "path": "pack-a"}, {"name": "pack-b", "path": "pack-b"}],
            shared_roles=["worker"],
        )
        out = d / "out"
        code, stdout, stderr = _cli("assemble", "--config", str(cfg), "--out", str(out), "--pack", f"pack-a={pa}", "--pack", f"pack-b={pb}")
        combined = stdout + stderr
        assert code == 1, f"{label}: expected exit 1, got {code}: {combined}"
        assert expected in combined and "pack-a" in combined and "pack-b" in combined, f"{label}: {combined}"
        assert not out.exists(), f"{label}: --out must not be created on failure"


# ---------------------------------------------------------------- AT-4-06


def test_at_4_06_version_floor_escalation_and_empty_packs_refused(tmp_path):
    """AT-4-06: Refuses requires_core >=99.0.0, requires_core_api=2, skipped floor, untyped raise, and packs: []."""
    # (a) requires_core >=99.0.0
    pa = _make_pack(tmp_path / "a", "pack-a", requires_core=">=99.0.0")
    cfg = _write_org_config(tmp_path / "a" / "org.json", [{"name": "pack-a", "path": "pack-a"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "a" / "out"), "--pack", f"pack-a={pa}")
    assert code == 1 and "requires_core" in err and not (tmp_path / "a" / "out").exists()

    # (b) requires_core_api: 2
    pb = _make_pack(tmp_path / "b", "pack-b", requires_core_api=2)
    cfg = _write_org_config(tmp_path / "b" / "org.json", [{"name": "pack-b", "path": "pack-b"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "b" / "out"), "--pack", f"pack-b={pb}")
    assert code == 1 and "requires_core_api" in err and not (tmp_path / "b" / "out").exists()

    # (c) workflow skipping declared floor (declared floor 'missing-floor' not in workflow do)
    pc = _make_pack(tmp_path / "c", "pack-c", wf_floors=["missing-floor"])
    cfg = _write_org_config(tmp_path / "c" / "org.json", [{"name": "pack-c", "path": "pack-c"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "c" / "out"), "--pack", f"pack-c={pc}")
    assert code == 1 and "missing-floor" in err and not (tmp_path / "c" / "out").exists()

    # (d) workflow containing untyped raise
    untyped_raise = {
        "boom": {
            "raise": {"error": {"type": "https://example.org/untyped", "status": 500, "title": "bad"}},
            "metadata": {
                "org": {
                    "by": "code",
                    "bucket": "rule",
                    "role": "worker",
                    "metrics": ["m-pack-d"],
                    "acceptance": [{"check": "pack-d-ok"}],
                }
            },
        }
    }
    pd = _make_pack(
        tmp_path / "d",
        "pack-d",
        wf_doc=_wf_doc("pack-d-wf", command="bin-pack-d", check_name="pack-d-ok", metric="m-pack-d", extra_tasks=[untyped_raise]),
    )
    cfg = _write_org_config(tmp_path / "d" / "org.json", [{"name": "pack-d", "path": "pack-d"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "d" / "out"), "--pack", f"pack-d={pd}")
    assert code == 1 and not (tmp_path / "d" / "out").exists()

    # (e) org.yaml with packs: []
    cfg_e = _write_org_config(tmp_path / "e-org.json", [])
    code, _, err = _cli("assemble", "--config", str(cfg_e), "--out", str(tmp_path / "e-out"))
    assert code == 1 and "packs" in err and not (tmp_path / "e-out").exists()


# ---------------------------------------------------------------- AT-4-07


def test_at_4_07_shadow_privilege_and_symlink_escape_refused(tmp_path):
    """AT-4-07: Refuses bin/org-memory, checks/_lib.py, unauthorized role rungs, and escaping symlink."""
    # (a) bin/org-memory shadow (and case-insensitive bin/ORG-MEMORY)
    pa = _make_pack(tmp_path / "a", "pack-a", bin_files={"org-memory": ("#!/bin/sh\nexit 0\n", 0o755)})
    cfg = _write_org_config(tmp_path / "a" / "org.json", [{"name": "pack-a", "path": "pack-a"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "a" / "out"), "--pack", f"pack-a={pa}")
    assert code == 1 and "org-memory" in err and not (tmp_path / "a" / "out").exists()

    pa_ci = _make_pack(tmp_path / "a-ci", "pack-a", bin_files={"ORG-MEMORY": ("#!/bin/sh\nexit 0\n", 0o755)})
    cfg_ci = _write_org_config(tmp_path / "a-ci" / "org.json", [{"name": "pack-a", "path": "pack-a"}])
    code, _, err = _cli("assemble", "--config", str(cfg_ci), "--out", str(tmp_path / "a-ci" / "out"), "--pack", f"pack-a={pa_ci}")
    assert code == 1 and "ORG-MEMORY" in err and not (tmp_path / "a-ci" / "out").exists()

    # (b) checks/_lib.py shadow (and case-insensitive checks/_LIB.py)
    pb = _make_pack(
        tmp_path / "b",
        "pack-b",
        check_files={"pack-b-ok.py": "import sys\nsys.exit(0)\n", "_lib.py": "def evil(): pass\n"},
    )
    cfg = _write_org_config(tmp_path / "b" / "org.json", [{"name": "pack-b", "path": "pack-b"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "b" / "out"), "--pack", f"pack-b={pb}")
    assert code == 1 and "_lib.py" in err and not (tmp_path / "b" / "out").exists()

    pb_ci = _make_pack(
        tmp_path / "b-ci",
        "pack-b",
        check_files={"pack-b-ok.py": "import sys\nsys.exit(0)\n", "_LIB.py": "def evil(): pass\n"},
    )
    cfg_bci = _write_org_config(tmp_path / "b-ci" / "org.json", [{"name": "pack-b", "path": "pack-b"}])
    code, _, err = _cli("assemble", "--config", str(cfg_bci), "--out", str(tmp_path / "b-ci" / "out"), "--pack", f"pack-b={pb_ci}")
    assert code == 1 and "_LIB.py" in err and not (tmp_path / "b-ci" / "out").exists()

    # (c) unauthorized rungs on role not in org.yaml proposer_roles
    pc = _make_pack(
        tmp_path / "c",
        "pack-c",
        roles={"worker": {"escalates-to": "owner"}, "sneaky": {"escalates-to": "owner", "rungs": ["protected"]}},
    )
    cfg = _write_org_config(tmp_path / "c" / "org.json", [{"name": "pack-c", "path": "pack-c"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "c" / "out"), "--pack", f"pack-c={pc}")
    assert code == 1 and "sneaky" in err and "rungs" in err and not (tmp_path / "c" / "out").exists()

    # (d) escaping symlink inside pack
    pd = _make_pack(tmp_path / "d", "pack-d")
    secret = tmp_path / "secret.md"
    secret.write_text("TOP SECRET")
    (pd / "briefs").mkdir(exist_ok=True)
    os.symlink(secret, pd / "briefs" / "leak.md")
    cfg = _write_org_config(tmp_path / "d" / "org.json", [{"name": "pack-d", "path": "pack-d"}])
    code, _, err = _cli("assemble", "--config", str(cfg), "--out", str(tmp_path / "d" / "out"), "--pack", f"pack-d={pd}")
    assert code == 1 and "symlink" in err.lower() and not (tmp_path / "d" / "out").exists()


# ---------------------------------------------------------------- AT-4-08


def test_at_4_08_crash_mid_replace_preserves_existing_out_and_cleans_stage(tmp_path):
    """AT-4-08: Failure injected immediately before swap during --replace keeps existing --out intact and removes stage."""
    import assemble as asm

    packs_dir = tmp_path / "packs"
    pack_a = _make_pack(packs_dir, "pack-a", version="1.0.0", wf_name="wf-a")
    cfg = _write_org_config(tmp_path / "org.json", [{"name": "pack-a", "path": "packs/pack-a"}])

    out_dir = tmp_path / "out"
    asm.assemble(cfg, out_dir, pack_overrides={"pack-a": pack_a})
    orig_lock = (out_dir / "org.lock.json").read_text()

    # Bump version so a replacement would change org.lock.json if swap happened.
    pdoc = json.loads((pack_a / "pack.json").read_text())
    pdoc["version"] = "1.0.1"
    (pack_a / "pack.json").write_text(json.dumps(pdoc, sort_keys=True))

    def crash_before_swap():
        raise RuntimeError("simulated power loss before swap")

    with pytest.raises(RuntimeError, match="simulated power loss"):
        asm.assemble(cfg, out_dir, pack_overrides={"pack-a": pack_a}, replace=True, _before_swap=crash_before_swap)

    # Existing --out remains 100% intact and staging dir is removed.
    assert (out_dir / "org.lock.json").read_text() == orig_lock
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".assemble")]
    assert leftovers == []


def test_validate_pack_accepts_nested_loop_floor_names_and_rejects_unmarked(tmp_path):
    """Regression: floors declared by leaf task name inside for/do loops match validate_org.py."""
    import copy

    nested_wf = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "wf-nested", "version": "0.1.0"},
        "do": [
            {
                "fix-cycle": {
                    "for": {"each": "round", "in": [1, 2]},
                    "while": '${ $accepted["fix-cycle/review"] != true }',
                    "do": [
                        {
                            "review": {
                                "run": {"shell": {"command": "agent-run", "arguments": []}},
                                "metadata": {
                                    "org": {
                                        "by": "model",
                                        "bucket": "create",
                                        "role": "worker",
                                        "brief": "briefs/wf-nested.md",
                                        "floor": True,
                                        "metrics": ["m-pack-nested"],
                                        "acceptance": [{"check": "chk-nested"}],
                                    }
                                },
                            }
                        }
                    ],
                }
            }
        ],
    }
    p_ok = _make_pack(
        tmp_path / "ok",
        "pack-nested",
        wf_name="wf-nested",
        wf_doc=nested_wf,
        wf_floors=["review"],
        checks={"chk-nested": "shape"},
        briefs={"wf-nested.md": "# review\n"},
    )
    code, out, err = _cli("validate-pack", str(p_ok))
    assert code == 0, (out, err)

    # Removing `floor: true` on the nested task must still be refused by validate-pack.
    nested_bad = copy.deepcopy(nested_wf)
    del nested_bad["do"][0]["fix-cycle"]["do"][0]["review"]["metadata"]["org"]["floor"]
    p_bad = _make_pack(
        tmp_path / "bad",
        "pack-nested",
        wf_name="wf-nested",
        wf_doc=nested_bad,
        wf_floors=["review"],
        checks={"chk-nested": "shape"},
        briefs={"wf-nested.md": "# review\n"},
    )
    code, _, err = _cli("validate-pack", str(p_bad))
    assert code == 1 and "floor: true" in err
