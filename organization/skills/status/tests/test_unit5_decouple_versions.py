"""Acceptance tests for Unit 5: Status Viewer Decoupling & Version Surface (AT-5-01 through AT-5-04)."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from status_testlib import FIXTURE, SCRIPTS, SKILL, TESTS, load

NODE = shutil.which("node")


def resolve(argv, env, monkeypatch=None, no_sibling=True):
    config = load("config")
    if no_sibling and monkeypatch:
        monkeypatch.setattr(config, "FALLBACK_WORKFLOW_ROOT", Path("/nonexistent/workflow"))
    ap = argparse.ArgumentParser()
    config.add_args(ap)
    return config.resolve(ap.parse_args(argv), env=env)


def make_minimal_org_root(path, workflows=("tdd-unit",)):
    path.mkdir(parents=True, exist_ok=True)
    manifest = {
        "owner": "example-owner",
        "namespace": "org",
        "roles": {"lead": {"escalates-to": "owner"}},
        "workflows": {w: {"path": f"workflows/{w}.yaml", "floors": []} for w in workflows},
        "targets": {},
    }
    (path / "manifest.json").write_text(json.dumps(manifest, indent=2))
    wf_dir = path / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    for w in workflows:
        src = FIXTURE / "org-root" / "workflows" / f"{w}.yaml"
        if src.is_file():
            (wf_dir / f"{w}.yaml").write_text(src.read_text())
        else:
            (wf_dir / f"{w}.yaml").write_text(
                f"id: {w}\nname: {w.title()}\ngoal: Test workflow\nsteps:\n  - id: step-1\n    name: Step 1\n    action: echo\n"
            )
    metrics_src = FIXTURE / "org-root" / "metrics.json"
    if metrics_src.is_file():
        (path / "metrics.json").write_text(metrics_src.read_text())
    return path


def test_at_5_01_root_precedence(tmp_path, monkeypatch):
    """AT-5-01: When sibling workflow manifest is absent:

    --org-root > ORG_ROOT > ~/.local/share/org/root.
    """
    root_flag = make_minimal_org_root(tmp_path / "from-flag")
    root_env = make_minimal_org_root(tmp_path / "from-env")
    home = tmp_path / "home"
    root_share = make_minimal_org_root(home / ".local" / "share" / "org" / "root")

    # (c) only ~/.local/share/org/root present
    cfg = resolve([], {"HOME": str(home)}, monkeypatch=monkeypatch)
    assert cfg.org_root == root_share

    # (b) ORG_ROOT env set beats ~/.local/share/org/root
    cfg = resolve([], {"HOME": str(home), "ORG_ROOT": str(root_env)}, monkeypatch=monkeypatch)
    assert cfg.org_root == root_env

    # (a) --org-root flag beats both ORG_ROOT and ~/.local/share/org/root
    cfg = resolve(["--org-root", str(root_flag)], {"HOME": str(home), "ORG_ROOT": str(root_env)}, monkeypatch=monkeypatch)
    assert cfg.org_root == root_flag

    # Verify site generator runs successfully with each resolution
    gen = load("gen")
    out = tmp_path / "site-flag"
    gen.main(["--org-root", str(root_flag), "--data-dir", str(out), "--no-gh"])
    assert (out / "data" / "org.json").is_file()


def test_at_5_02_version_surface_and_render(tmp_path):
    """AT-5-02: Synthetic assembled root with org.lock.json (no org-layout.json) + v2 ledger

    (core_version: 8.0.0, workflow_version: 0.3.0, pack: devops@1.0.0) + suspended pair.
    Renders Platform + Other workflows, zero SW/research strings.
    HTML & JSON display 8.0.0, devops@1.0.0, 0.3.0, and version-skew badge.
    render.test.js exits 0.
    """
    # 1. Assembled org root without org-layout.json
    org_root = tmp_path / "assembled-root"
    org_root.mkdir()
    manifest = {
        "owner": "example-owner",
        "namespace": "org",
        "roles": {"lead": {"escalates-to": "owner"}},
        "workflows": {
            "deploy": {"path": "workflows/deploy.yaml", "floors": []},
        },
        "targets": {},
    }
    (org_root / "manifest.json").write_text(json.dumps(manifest))
    (org_root / "metrics.json").write_text(
        json.dumps({
            "lead-time": {
                "scope": "process",
                "unit": "seconds",
                "better": "lower",
                "formula": "Time from trigger to end.",
            }
        })
    )
    (org_root / "org.lock.json").write_text(
        json.dumps({
            "schema": "org-lock/v1",
            "core": {
                "version": "8.0.0",
                "api": 1,
                "engine_digest": "0123456789abcdef" * 4,
            },
            "org": {"owner": "example-owner", "namespace": "org"},
            "packs": {
                "devops": {
                    "version": "1.0.0",
                    "requires_core": ">=8.0.0-rc.1,<9.0.0",
                    "requires_core_api": 1,
                    "source": "local",
                    "rev": "abcdef1234567890",
                    "sha256": "a" * 64,
                    "workflows": {"deploy": "0.3.0"},
                }
            },
        })
    )
    (org_root / "workflows").mkdir()
    (org_root / "workflows" / "deploy.yaml").write_text(
        """document:
  dsl: 1.1.0
  namespace: org
  name: deploy
  version: 0.3.0
  title: Deploy Service
  summary: Deploy application revision to target cluster.
schedule:
  on:
    one:
      with:
        type: org.deploy.dispatched
input:
  schema:
    format: json
    document:
      type: object
      required: [unit]
do:
  - prep:
      run:
        shell: { command: echo, arguments: ["prep"] }
      metadata:
        org:
          by: code
          bucket: deploy
          role: worker
          acceptance:
            - check: prep-ok
  - apply:
      run:
        shell: { command: kubectl, arguments: [] }
      metadata:
        org:
          by: code
          bucket: deploy
          role: worker
          metrics: [lead-time]
          acceptance:
            - check: rollout-status
"""
    )

    # Confirm NO org-layout.json exists in the assembled root
    assert not (org_root / "org-layout.json").exists()

    # 2. State dir with dispatcher.json and v2 ledger
    state_dir = tmp_path / "state"
    ledgers_dir = state_dir / "ledgers"
    ledgers_dir.mkdir(parents=True)

    ledger_name = "deploy-1.ledger"
    ledger_path = ledgers_dir / ledger_name

    (state_dir / "dispatcher.json").write_text(
        json.dumps({
            "pairs": {
                "event-1\ndeploy": {
                    "ledger": ledger_name,
                    "state": "suspended",
                    "status": "waiting",
                    "suspended": "version-skew",
                    "reason": "core 8.0.0 required but runner is 7.3.0",
                }
            }
        })
    )

    header = {
        "seq": 1,
        "prev": "0" * 64,
        "kind": "header",
        "mac": "mac1",
        "body": {
            "run_id": "r-deploy-1",
            "workflow": "deploy",
            "workflow_version": "0.3.0",
            "core_version": "8.0.0",
            "core_api": 1,
            "pack": {"name": "devops", "version": "1.0.0"},
            "input": {"unit": {"id": "dep-1", "title": "Deploy v1.2"}},
        },
    }
    start_entry = {
        "seq": 2,
        "prev": "mac1",
        "kind": "log",
        "mac": "mac2",
        "body": {"kind": "run-start", "run": "r-deploy-1", "seq": 0, "t": 0.0, "workflow": "deploy"},
    }
    metric_entry = {
        "seq": 3,
        "prev": "mac2",
        "kind": "metric",
        "mac": "mac3",
        "body": {"metric": "lead-time", "value": 12.5, "reason": "fast rollout", "t": 1.0},
    }
    task_entry = {
        "seq": 4,
        "prev": "mac3",
        "kind": "log",
        "mac": "mac4",
        "body": {"kind": "task-start", "key": "apply", "path": "apply", "seq": 2, "t": 1.1},
    }
    ledger_path.write_text(
        "\n".join([json.dumps(header), json.dumps(start_entry), json.dumps(metric_entry), json.dumps(task_entry)]) + "\n"
    )

    # 3. Generate site
    data_dir = tmp_path / "data-out"
    gen = load("gen")
    gen.main([
        "--org-root", str(org_root),
        "--state-dir", str(state_dir),
        "--data-dir", str(data_dir),
        "--no-gh",
    ])

    out = data_dir / "data"
    org_json = json.loads((out / "org.json").read_text())
    live_json = json.loads((out / "live.json").read_text())

    # Verify segments: generic Platform + Other workflows
    seg_names = [s["name"] for s in org_json["segments"]]
    assert "Platform" in seg_names
    assert "Other workflows" in seg_names

    # Verify org.json only carries the assembled pack's workflow (no hardcoded workflows)
    wf_items = [k for k, v in org_json["items"].items() if v.get("kind") == "workflow"]
    assert wf_items == ["deploy"]

    # Verify org lock version surface in org.json
    assert org_json["core_version"] == "8.0.0"
    assert org_json["core_api"] == 1
    assert org_json["packs"][0]["name"] == "devops"
    assert org_json["packs"][0]["version"] == "1.0.0"

    # Verify per-run version surface & suspended in live.json
    runs = live_json["runs"]
    assert len(runs) == 1
    run = runs[0]
    assert run["workflow"] == "deploy"
    assert run["workflow_version"] == "0.3.0"
    assert run["pack"] == "devops@1.0.0"
    assert run["core_version"] == "8.0.0"
    assert run["core_api"] == 1
    assert run["suspended"] == "version-skew"

    # 4. Run render.test.js and HTML assertions when node is available (always true in Nix check)
    if NODE is None:
        pytest.skip("node is not on PATH; run with nodejs to verify render.test.js and HTML views")
    p = subprocess.run(
        [NODE, str(TESTS / "render.test.js"), str(out / "data.js")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert p.returncode == 0, f"render.test.js failed: {p.stdout}\n{p.stderr}"
    assert "PASS" in p.stdout

    # 5. Verify HTML view rendering contains version strings and version-skew badge
    views_test = f"""
    const fs = require('fs');
    const vm = require('vm');
    const G = require('{TESTS.parent}/assets/js/graph.js');
    global.G = G;
    const V = require('{TESTS.parent}/assets/js/views.js');
    const sandbox = {{ window: {{}} }};
    vm.runInNewContext(fs.readFileSync('{out}/data.js', 'utf8'), sandbox);
    const D = sandbox.window.ORG_DATA;

    const homeHtml = V.render(V.parse('#/'), D, {{ width: 1200, now: D.live.at }});
    const runHtml = V.render(V.parse('#/w/deploy?run=r-deploy-1'), D, {{ width: 1200, now: D.live.at }});

    const combined = homeHtml + runHtml;
    const required = ['8.0.0', 'devops@1.0.0', '0.3.0', 'version-skew'];
    for (const req of required) {{
      if (!combined.includes(req)) {{
        console.error('Missing expected string: ' + req);
        process.exit(1);
      }}
    }}
    console.log('HTML checks OK');
    """
    p_views = subprocess.run([NODE, "-e", views_test], capture_output=True, text=True)
    assert p_views.returncode == 0, f"HTML check failed: {p_views.stderr}"


def test_at_5_03_missing_org_root_everywhere(tmp_path, monkeypatch):
    """AT-5-03: No --org-root, ORG_ROOT unset, empty HOME, no manifest under skills/workflow.

    config.resolve raises ConfigError naming --org-root and ORG_ROOT.
    """
    config = load("config")
    monkeypatch.setattr(config, "FALLBACK_WORKFLOW_ROOT", tmp_path / "nonexistent-workflow")
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()

    with pytest.raises(config.ConfigError) as exc_info:
        resolve([], {"HOME": str(empty_home)}, monkeypatch=monkeypatch)

    err_msg = str(exc_info.value)
    assert "--org-root" in err_msg
    assert "ORG_ROOT" in err_msg


def test_at_5_04a_legacy_ledger(tmp_path):
    """AT-5-04a: Legacy v7.3 ledger without core_version/pack renders 'legacy' cleanly without KeyError."""
    org_root = make_minimal_org_root(tmp_path / "org-root")
    state_dir = tmp_path / "state"
    ledgers_dir = state_dir / "ledgers"
    ledgers_dir.mkdir(parents=True)

    ledger_path = ledgers_dir / "legacy.ledger"
    legacy_header = {
        "seq": 1,
        "prev": "0" * 64,
        "kind": "header",
        "mac": "m1",
        "body": {
            "run_id": "r-leg-1",
            "workflow": "tdd-unit",
            # No core_version, no pack, no workflow_version
            "input": {"unit": {"id": "u-leg", "title": "Legacy Run"}},
        },
    }
    legacy_log = {
        "seq": 2,
        "prev": "m1",
        "kind": "log",
        "mac": "m2",
        "body": {"kind": "run-start", "run": "r-leg-1", "seq": 0, "t": 0.0, "workflow": "tdd-unit"},
    }
    ledger_path.write_text("\n".join([json.dumps(legacy_header), json.dumps(legacy_log)]) + "\n")

    data_dir = tmp_path / "data-legacy"
    gen = load("gen")
    gen.main([
        "--org-root", str(org_root),
        "--state-dir", str(state_dir),
        "--data-dir", str(data_dir),
        "--no-gh",
    ])

    out = data_dir / "data"
    live_json = json.loads((out / "live.json").read_text())
    assert len(live_json["runs"]) == 1
    run = live_json["runs"][0]
    assert run["core_version"] == "legacy"
    assert run["pack"] == "legacy"
    assert run["workflow_version"] == "legacy"


def test_at_5_04b_corrupt_org_layout(tmp_path, capsys):
    """AT-5-04b: Syntactically corrupt <org-root>/org-layout.json exits non-zero naming <org-root>/org-layout.json."""
    org_root = make_minimal_org_root(tmp_path / "org-root-corrupt")
    corrupt_layout = org_root / "org-layout.json"
    corrupt_layout.write_text("{\n  this is not valid json : [\n")

    data_dir = tmp_path / "data-corrupt"
    gen = load("gen")

    with pytest.raises(SystemExit) as exc_info:
        gen.main([
            "--org-root", str(org_root),
            "--data-dir", str(data_dir),
            "--no-gh",
        ])

    assert exc_info.value.code != 0
    stderr = capsys.readouterr().err
    assert str(corrupt_layout) in stderr
