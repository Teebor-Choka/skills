"""Acceptance tests for Unit 3 (#149): Org-Root Verified Crafts, Floor-Craft frozen Rungs & Declarative extra.compute Metrics.

Covers AT-3-01 through AT-3-06 in acceptance-tests.md.
"""
import copy
import hashlib
import io
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKFLOW_DIR = HERE.parent
SCRIPTS = WORKFLOW_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_run as ar  # noqa: E402
import check_change as cc  # noqa: E402
import core_version as cv  # noqa: E402
import crafts  # noqa: E402
import metric_collectors as mc  # noqa: E402
import org_runtime as ort  # noqa: E402
import validate_catalog as vc  # noqa: E402
from interpreter import ScriptedHost  # noqa: E402

KEY = b"k" * 32


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _make_lock(
    *,
    workflows=None,
    pack_name="devops",
    pack_version="1.0.0",
    requires_core=">=8.0.0-rc.1,<9.0.0",
    requires_core_api=1,
):
    ident = cv.identity()
    return {
        "schema": "org-lock/v1",
        "core": {
            "version": ident.version,
            "api": ident.api,
            "engine_digest": ident.digest,
        },
        "org": {"owner": "example-owner", "namespace": "org"},
        "packs": {
            pack_name: {
                "version": pack_version,
                "requires_core": requires_core,
                "requires_core_api": requires_core_api,
                "source": "local",
                "rev": "abc1234",
                "sha256": "a" * 64,
                "workflows": workflows or {"work": "0.2.0"},
            }
        },
    }


def _make_state(tmp):
    state, inbox = tmp / "state", tmp / "inbox"
    state.mkdir(parents=True, exist_ok=True)
    inbox.mkdir(parents=True, exist_ok=True)
    (state / "ledger.key").write_bytes(KEY)
    os.chmod(state / "ledger.key", 0o600)
    return state, inbox


def test_at_3_01_external_root_verified_crafts(tmp_path):
    """AT-3-01: External --root with crafts/crafts.lock.json, crafts/demo/rule.md, and briefs/work.md containing

    <!-- craft: demo/rule -->; no crafts/ in plugin dir. Expands from external --root only; ledger step
    records crafts: {"demo/rule": "<sha256>"}.
    """
    root = tmp_path / "org-root"
    for d in ("workflows", "collectors", "checks", "briefs", "criteria", "bin", "crafts/demo"):
        (root / d).mkdir(parents=True, exist_ok=True)

    rule_bytes = b"## Demo Rule\nAlways verify crafts.\n"
    rule_sha = _sha(rule_bytes)
    (root / "crafts" / "demo" / "rule.md").write_bytes(rule_bytes)
    crafts_lock = {
        "crafts": [
            {
                "name": "demo/rule",
                "source": "demo/SKILL.md",
                "sha256": rule_sha,
                "dest": "crafts/demo/rule.md",
            }
        ]
    }
    (root / "crafts" / "crafts.lock.json").write_text(json.dumps(crafts_lock))

    brief_text = "# Work Brief\n\n<!-- craft: demo/rule -->\n\n## Rules\nFollow it.\n"
    (root / "briefs" / "work.md").write_text(brief_text)

    man = {
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": ["v"],
        "checks": {"c": "shape"},
        "roles": {"worker": {"escalates-to": "owner"}},
        "workflows": {"work": {"path": "workflows/work.json", "floors": []}},
    }
    (root / "manifest.json").write_text(json.dumps(man))
    cat = {
        "m1": {
            "scope": "node",
            "unit": "count",
            "better": "lower",
            "formula": "f",
            "collector": "collectors/m1.py",
            "reads": ["run-ledger"],
        }
    }
    (root / "metrics.json").write_text(json.dumps(cat))
    (root / "org.lock.json").write_text(json.dumps(_make_lock(workflows={"work": "0.2.0"})))
    (root / "checks" / "c.py").write_text("import sys\nsys.exit(0)\n")
    (root / "collectors" / "m1.py").write_text("print(1)\n")
    (root / "bin" / "work").write_text("#!/bin/sh\nexit 0\n")
    os.chmod(root / "bin" / "work", 0o755)

    wf = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "work", "version": "0.2.0"},
        "do": [
            {
                "step1": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {
                        "org": {
                            "by": "model",
                            "bucket": "create",
                            "role": "worker",
                            "brief": "briefs/work.md",
                            "metrics": ["m1"],
                            "acceptance": [{"check": "c"}],
                        }
                    },
                }
            }
        ],
    }
    (root / "workflows" / "work.json").write_text(json.dumps(wf))

    # 1. Verify build_file_map and check_files on files
    files = ort.build_file_map(root)
    assert "crafts/crafts.lock.json" in files
    assert "crafts/demo/rule.md" in files
    errs = crafts.check_files(files)
    assert errs == [], errs

    # 2. Verify agent_run resolves craft from ORG_ROOT/crafts/
    session_dir = tmp_path / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"result": "done"}]))
    env = {
        "ORG_ROOT": str(root),
        "ORG_RUN": "a" * 32,
        "ORG_KEY": "step1",
        "ORG_SESSION_DIR": str(session_dir),
        "ORG_HARNESS": "scripted",
        "ORG_TEST_HARNESS": "1",
        "ORG_HARNESS_SCRIPT": str(script),
    }
    out, err = io.StringIO(), io.StringIO()
    code = ar.main(["--role", "worker", "--brief", "briefs/work.md"], env=env, stdout=out, stderr=err)
    assert code == 0, err.getvalue()

    # 3. Run OrgRuntime and verify ledger step records crafts
    state, inbox = _make_state(tmp_path)
    host = ScriptedHost([("step", {"status": "pass", "exit_code": 0, "output": {}}), ("check", {"status": "pass"})])
    host.bind_policies = lambda p: None
    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]})
    ledger_path = tmp_path / "run.ledger"
    rt = ort.OrgRuntime(
        root,
        ledger_path=ledger_path,
        ledger_key=KEY,
        ring=ring,
        host=host,
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
    )
    res = rt.run("work", {})
    assert res.status == "success", getattr(res, "errors", None)
    entries = ort.RunLedger(ledger_path, KEY, readonly=True).read()
    step_logs = [e["body"] for e in entries if e["kind"] == "log" and e["body"].get("kind") == "step"]
    assert len(step_logs) == 1
    assert step_logs[0].get("crafts") == {"demo/rule": rule_sha}


def test_at_3_02_declarative_compute_metrics():
    """AT-3-02: Synthetic catalog with ship-hours (hours-to-pass, target: "ship-it"), check-rounds (rounds-until-pass),

    verify-fails (failed-accepts, task: "verify-it") + declarative catalog metrics.
    All custom metrics return exact expected numbers; zero domain task/metric names in metric_collectors.py.
    """
    synthetic_catalog = {
        "ship-hours": {
            "scope": "process",
            "unit": "hours",
            "better": "lower",
            "formula": "Hours until ship-it passes.",
            "collector": "collectors/ship_hours.py",
            "reads": ["run-ledger"],
            "extra": {"compute": {"kind": "hours-to-pass", "target": "ship-it"}},
        },
        "check-rounds": {
            "scope": "stage",
            "unit": "count",
            "better": "lower",
            "formula": "Rounds until check passes.",
            "collector": "collectors/check_rounds.py",
            "reads": ["run-ledger"],
            "extra": {"compute": {"kind": "rounds-until-pass"}},
        },
        "verify-fails": {
            "scope": "node",
            "unit": "count",
            "better": "lower",
            "formula": "Failed verify-it accepts.",
            "collector": "collectors/verify_fails.py",
            "reads": ["run-ledger"],
            "extra": {"compute": {"kind": "failed-accepts", "task": "verify-it"}},
        },
    }

    # Build ledger lines
    lines = [
        {"seq": 1, "prev": "m0", "kind": "log", "body": {"kind": "run-start", "t": 0.0}, "mac": "m1"},
        {"seq": 2, "prev": "m1", "kind": "log", "body": {"kind": "accept", "t": 3600.0, "key": "build/verify-it", "status": "fail", "ok": False}, "mac": "m2"},
        {"seq": 3, "prev": "m2", "kind": "log", "body": {"kind": "accept", "t": 7200.0, "key": "build/verify-it", "status": "fail", "ok": False}, "mac": "m3"},
        {"seq": 4, "prev": "m3", "kind": "metric", "body": {"key": "build/check", "metric": "check-rounds", "value": 0}, "mac": "m4"},
        {"seq": 5, "prev": "m4", "kind": "log", "body": {"kind": "accept", "t": 7200.0, "key": "build/check", "status": "fail", "ok": False}, "mac": "m5"},
        {"seq": 6, "prev": "m5", "kind": "log", "body": {"kind": "accept", "t": 10800.0, "key": "build/check", "status": "pass", "ok": True}, "mac": "m6"},
        {"seq": 7, "prev": "m6", "kind": "metric", "body": {"key": "ship-it", "metric": "ship-hours", "value": 0}, "mac": "m7"},
        {"seq": 8, "prev": "m7", "kind": "log", "body": {"kind": "accept", "t": 14400.0, "key": "ship-it", "status": "pass", "ok": True}, "mac": "m8"},
        {"seq": 9, "prev": "m8", "kind": "log", "body": {"kind": "run-end", "t": 14400.0, "status": "success"}, "mac": "m9"},
    ]
    raw_ledger = ("\n".join(json.dumps(line) for line in lines) + "\n").encode()
    reg = mc.default_registry()

    res_ship = reg.compute("ship-hours", synthetic_catalog["ship-hours"], {"run-ledger": raw_ledger})
    assert res_ship == {"value": 4.0}

    res_check = reg.compute("check-rounds", synthetic_catalog["check-rounds"], {"run-ledger": raw_ledger})
    assert res_check == {"value": 2}

    res_verify = reg.compute("verify-fails", synthetic_catalog["verify-fails"], {"run-ledger": raw_ledger})
    assert res_verify == {"value": 2}

    # Verify zero domain task/metric names hardcoded in metric_collectors.py
    code = (SCRIPTS / "metric_collectors.py").read_text()
    banned_domain_strings = (
        '"green-evidence"',
        "'green-evidence'",
        '"merge"',
        "'merge'",
        '"publish"',
        "'publish'",
        '"lead-time"',
        "'lead-time'",
        '"question-turnaround"',
        "'question-turnaround'",
    )
    for s in banned_domain_strings:
        assert s not in code, f"Domain string {s} leaked into metric_collectors.py (INV-1)"


def _base_change_root():
    fix = HERE / "fixtures" / "validate_org"
    return {
        "manifest.json": (fix / "manifest.json").read_bytes(),
        "metrics.json": (fix / "catalog.json").read_bytes(),
        "workflows/delivery-flow.json": (fix / "delivery-flow.json").read_bytes(),
        "workflows/tdd-unit.json": (fix / "tdd-unit.json").read_bytes(),
        "briefs/review.md": b"review the change\n<!-- craft: demo/floor-rule -->\n",
        "briefs/design.md": b"write the design\n<!-- craft: demo/non-floor-rule -->\n",
        "briefs/spec.md": b"write the spec\n",
        "criteria/review.md": b"a review is good when\n",
        "criteria/design.md": b"a design is good when\n",
        "criteria/spec.md": b"a spec is good when\n",
        "checks/spec-check.py": b"print('spec')\n",
        "checks/acceptance-suite-green.py": b"print('green')\n",
        "checks/other-check.py": b"print('other')\n",
        "schemas/item.json": b"{}\n",
        "collectors/spec_rework.py": b"# spec-rework\n",
        "collectors/lead_time.py": b"# lead-time\n",
        "collectors/defects_escaped.py": b"# defects-escaped\n",
        "bin/merge-change": b"#!/bin/sh\n",
        "stack.yaml": b"tools: []\n",
        "crafts/demo/floor-rule.md": b"floor craft content\n",
        "crafts/demo/non-floor-rule.md": b"non-floor craft content\n",
        "crafts/crafts.lock.json": json.dumps({
            "crafts": [
                {
                    "name": "demo/floor-rule",
                    "source": "demo/SKILL.md",
                    "sha256": _sha(b"floor craft content\n"),
                    "dest": "crafts/demo/floor-rule.md",
                },
                {
                    "name": "demo/non-floor-rule",
                    "source": "demo/SKILL.md",
                    "sha256": _sha(b"non-floor craft content\n"),
                    "dest": "crafts/demo/non-floor-rule.md",
                },
            ]
        }).encode(),
        "org.lock.json": b"{}",
    }


def test_at_3_03_check_change_floor_crafts_and_extra_rungs():
    """AT-3-03: check_change diffs modifying:

    (a) craft used by floor brief -> frozen
    (b) crafts.lock.json entry for floor craft -> frozen
    (c) craft used ONLY by non-floor brief -> protected
    (d) org.lock.json -> frozen
    (e) extra.compute on targeted metric -> frozen
    (f) extra.compute on non-targeted metric -> protected
    """
    base = _base_change_root()

    # Case (a): craft used by floor brief (briefs/review.md is review floor's brief)
    new_a = dict(base)
    new_a["crafts/demo/floor-rule.md"] = b"mutated floor craft\n"
    entries_a, _ = cc.check_change(base, new_a, {"free"})
    rung_a = max((e[3] for e in entries_a if e[0] == "crafts/demo/floor-rule.md"), key=["free", "ordinary", "protected", "frozen"].index)
    assert rung_a == "frozen"

    # Case (b): crafts.lock.json entry for floor craft modified
    new_b = dict(base)
    new_b["crafts/crafts.lock.json"] = json.dumps({
        "crafts": [
            {
                "name": "demo/floor-rule",
                "source": "demo/SKILL.md",
                "sha256": "1" * 64,
                "dest": "crafts/demo/floor-rule.md",
            },
            {
                "name": "demo/non-floor-rule",
                "source": "demo/SKILL.md",
                "sha256": _sha(b"non-floor craft content\n"),
                "dest": "crafts/demo/non-floor-rule.md",
            },
        ]
    }).encode()
    entries_b, _ = cc.check_change(base, new_b, {"free"})
    rung_b = max((e[3] for e in entries_b if e[0] == "crafts/crafts.lock.json"), key=["free", "ordinary", "protected", "frozen"].index)
    assert rung_b == "frozen"

    # Case (c): craft used ONLY by non-floor brief (briefs/design.md is non-floor)
    new_c = dict(base)
    new_c["crafts/demo/non-floor-rule.md"] = b"mutated non-floor craft\n"
    entries_c, _ = cc.check_change(base, new_c, {"free"})
    rung_c = max((e[3] for e in entries_c if e[0] == "crafts/demo/non-floor-rule.md"), key=["free", "ordinary", "protected", "frozen"].index)
    assert rung_c == "protected"

    # Case (d): org.lock.json modified
    new_d = dict(base)
    new_d["org.lock.json"] = b'{"version": "2.0.0"}'
    entries_d, _ = cc.check_change(base, new_d, {"free"})
    rung_d = max((e[3] for e in entries_d if e[0] == "org.lock.json"), key=["free", "ordinary", "protected", "frozen"].index)
    assert rung_d == "frozen"

    # Set up catalog with targeted and non-targeted metrics
    cat = json.loads(base["metrics.json"])
    cat["targeted-metric"] = {
        "scope": "node",
        "unit": "hours",
        "better": "lower",
        "formula": "f",
        "collector": "collectors/lead_time.py",
        "reads": ["run-ledger"],
        "extra": {"compute": {"kind": "hours-to-pass", "target": "merge"}},
    }
    cat["nontargeted-metric"] = {
        "scope": "node",
        "unit": "count",
        "better": "lower",
        "formula": "f",
        "collector": "collectors/spec_rework.py",
        "reads": ["run-ledger"],
        "extra": {"compute": {"kind": "rounds-until-pass"}},
    }
    man = json.loads(base["manifest.json"])
    man["targets"] = {"targeted-metric": 1.0}
    base["metrics.json"] = json.dumps(cat).encode()
    base["manifest.json"] = json.dumps(man).encode()

    # Case (e): extra.compute on targeted metric modified
    new_e = dict(base)
    cat_e = copy.deepcopy(cat)
    cat_e["targeted-metric"]["extra"]["compute"]["target"] = "ship"
    new_e["metrics.json"] = json.dumps(cat_e).encode()
    entries_e, _ = cc.check_change(base, new_e, {"free"})
    target_entries = [e for e in entries_e if "targeted-metric" in e[2]]
    assert target_entries and target_entries[0][3] == "frozen"

    # Case (f): extra.compute on non-targeted metric modified
    new_f = dict(base)
    cat_f = copy.deepcopy(cat)
    cat_f["nontargeted-metric"]["extra"]["compute"]["task"] = "check"
    new_f["metrics.json"] = json.dumps(cat_f).encode()
    entries_f, _ = cc.check_change(base, new_f, {"free"})
    nontarget_entries = [e for e in entries_f if "nontargeted-metric" in e[2]]
    assert nontarget_entries and nontarget_entries[0][3] == "protected"


def test_at_3_04_proposer_modifies_floor_craft_or_org_lock_refused(tmp_path):
    """AT-3-04: Proposer with rungs: ["free", "ordinary", "protected"] modifies a floor-embedded craft

    or org.lock.json -> OrgRuntime._rung_refusals(files) refused with change needs rung 'frozen' and has no owner signature.
    """
    root = tmp_path / "org-root"
    for d in ("workflows", "collectors", "checks", "briefs", "criteria", "bin", "crafts/demo"):
        (root / d).mkdir(parents=True, exist_ok=True)

    rule_bytes = b"floor craft\n"
    (root / "crafts" / "demo" / "rule.md").write_bytes(rule_bytes)
    (root / "crafts" / "crafts.lock.json").write_text(json.dumps({
        "crafts": [{"name": "demo/rule", "source": "s", "sha256": _sha(rule_bytes), "dest": "crafts/demo/rule.md"}]
    }))
    (root / "briefs" / "review.md").write_text("review brief\n<!-- craft: demo/rule -->\n")
    (root / "checks" / "c.py").write_text("import sys\nsys.exit(0)\n")
    (root / "collectors" / "m1.py").write_text("print(1)\n")
    (root / "bin" / "work").write_text("#!/bin/sh\nexit 0\n")
    os.chmod(root / "bin" / "work", 0o755)

    wf = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "work", "version": "0.2.0"},
        "do": [
            {
                "review": {
                    "run": {"shell": {"command": "work", "arguments": []}},
                    "metadata": {
                        "org": {
                            "floor": True,
                            "by": "code",
                            "bucket": "rule",
                            "role": "worker",
                            "brief": "briefs/review.md",
                            "metrics": ["m1"],
                            "acceptance": [{"check": "c"}],
                        }
                    },
                }
            }
        ],
    }
    (root / "workflows" / "work.json").write_text(json.dumps(wf))
    man = {
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": ["v"],
        "checks": {"c": "shape"},
        "roles": {
            "worker": {"escalates-to": "owner"},
            "proposer": {"escalates-to": "owner", "rungs": ["free", "ordinary", "protected"]},
        },
        "workflows": {"work": {"path": "workflows/work.json", "floors": []}},
    }
    (root / "manifest.json").write_text(json.dumps(man))
    cat = {
        "m1": {
            "scope": "node",
            "unit": "count",
            "better": "lower",
            "formula": "f",
            "collector": "collectors/m1.py",
            "reads": ["run-ledger"],
        }
    }
    (root / "metrics.json").write_text(json.dumps(cat))
    (root / "org.lock.json").write_text(json.dumps(_make_lock(workflows={"work": "0.2.0"})))

    state, inbox = _make_state(tmp_path)
    base_files = ort.build_file_map(root)

    # Fake SnapshotStore with base_files signed
    class FakeSnapshots:
        def latest_valid(self, ring, root_id, require_engine=False):
            return {
                "seq": 1,
                "hash": "h1",
                "files": dict(base_files),
                "outside": {},
                "engine": None,
            }

    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]})
    rt = ort.OrgRuntime(
        root,
        ledger_path=tmp_path / "run.ledger",
        ledger_key=KEY,
        ring=ring,
        host=ScriptedHost(),
        snapshots=FakeSnapshots(),
        frozen=ort.NO_OUTSIDE,
        proposer_role="proposer",
    )

    # 1. Modify floor-embedded craft
    files_craft_mod = dict(base_files)
    files_craft_mod["crafts/demo/rule.md"] = b"injected floor craft\n"
    refusals, _ = rt._rung_refusals(files_craft_mod)
    assert any("change needs rung 'frozen' and has no owner signature" in r for r in refusals), refusals

    # 2. Modify org.lock.json
    files_lock_mod = dict(base_files)
    files_lock_mod["org.lock.json"] = b'{"modified": true}'
    refusals, _ = rt._rung_refusals(files_lock_mod)
    assert any("change needs rung 'frozen' and has no owner signature" in r for r in refusals), refusals


def test_at_3_05_catalog_extra_validator():
    """AT-3-05: Catalog entries with:

    (a) extra: {"compute": {"kind": "eval", "expr": "1"}}
    (b) extra: {"compute": {"kind": "hours-to-pass"}} (missing target)
    (c) extra: {"compute": {"kind": "hours-to-pass", "target": ""}}
    (d) extra: {"rogue": true}
    Every case (a)-(d) fails closed with located error naming the invalid field.
    """
    from metric_collectors import catalog_extra_validator

    base_metric = {
        "scope": "node",
        "unit": "hours",
        "better": "lower",
        "formula": "f",
        "collector": "collectors/x.py",
        "reads": ["run-ledger"],
    }

    # Case (a): invalid kind "eval"
    cat_a = [("metrics.json", {"bad": {**base_metric, "extra": {"compute": {"kind": "eval", "expr": "1"}}}})]
    errs_a = vc.validate_catalog(cat_a, str(WORKFLOW_DIR), extra_validator=catalog_extra_validator)
    assert errs_a and any("kind" in e and "eval" in e for e in errs_a), errs_a

    # Case (b): missing target
    cat_b = [("metrics.json", {"bad": {**base_metric, "extra": {"compute": {"kind": "hours-to-pass"}}}})]
    errs_b = vc.validate_catalog(cat_b, str(WORKFLOW_DIR), extra_validator=catalog_extra_validator)
    assert errs_b and any("target" in e for e in errs_b), errs_b

    # Case (c): empty target
    cat_c = [("metrics.json", {"bad": {**base_metric, "extra": {"compute": {"kind": "hours-to-pass", "target": ""}}}})]
    errs_c = vc.validate_catalog(cat_c, str(WORKFLOW_DIR), extra_validator=catalog_extra_validator)
    assert errs_c and any("target" in e for e in errs_c), errs_c

    # Case (d): unknown extra key "rogue"
    cat_d = [("metrics.json", {"bad": {**base_metric, "extra": {"rogue": True}}})]
    errs_d = vc.validate_catalog(cat_d, str(WORKFLOW_DIR), extra_validator=catalog_extra_validator)
    assert errs_d and any("rogue" in e for e in errs_d), errs_d


def test_at_3_06_verified_file_map_zero_toctou_and_agent_run_refusal(tmp_path):
    """AT-3-06: Build files = build_file_map(root); then overwrite crafts/demo/rule.md on disk with "INJECTED".

    Call crafts.expand("briefs/work.md", text, files=files) AND run agent_run.py.
    crafts.expand(..., files=files) returns original verified bytes (never "INJECTED");
    agent_run.py refuses on SHA-256 mismatch against crafts.lock.json.
    """
    root = tmp_path / "org-root"
    for d in ("briefs", "crafts/demo", "criteria"):
        (root / d).mkdir(parents=True, exist_ok=True)

    rule_bytes = b"## Original Verified Rule\nStrict integrity.\n"
    rule_sha = _sha(rule_bytes)
    (root / "crafts" / "demo" / "rule.md").write_bytes(rule_bytes)
    crafts_lock = {
        "crafts": [
            {
                "name": "demo/rule",
                "source": "demo/SKILL.md",
                "sha256": rule_sha,
                "dest": "crafts/demo/rule.md",
            }
        ]
    }
    (root / "crafts" / "crafts.lock.json").write_text(json.dumps(crafts_lock))
    brief_text = "<!-- craft: demo/rule -->\n"
    (root / "briefs" / "work.md").write_text(brief_text)
    (root / "manifest.json").write_text(json.dumps({"owner": "example-owner", "roles": {"worker": {"escalates-to": "owner"}}}))

    # Build verified file map
    files = ort.build_file_map(root)
    assert files["crafts/demo/rule.md"] == rule_bytes

    # Now mutate disk file with "INJECTED"
    (root / "crafts" / "demo" / "rule.md").write_text("INJECTED\n")

    # 1. crafts.expand with files=files MUST return original verified bytes, never "INJECTED"
    expanded, used = crafts.expand("briefs/work.md", brief_text, files=files)
    assert "INJECTED" not in expanded
    assert "## Original Verified Rule" in expanded
    assert used == {"demo/rule": rule_sha}

    # 2. agent_run.py reading from disk MUST refuse on SHA-256 mismatch against crafts.lock.json
    session_dir = tmp_path / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"result": "done"}]))
    env = {
        "ORG_ROOT": str(root),
        "ORG_RUN": "b" * 32,
        "ORG_KEY": "step1",
        "ORG_SESSION_DIR": str(session_dir),
        "ORG_HARNESS": "scripted",
        "ORG_TEST_HARNESS": "1",
        "ORG_HARNESS_SCRIPT": str(script),
    }
    out, err = io.StringIO(), io.StringIO()
    code = ar.main(["--role", "worker", "--brief", "briefs/work.md"], env=env, stdout=out, stderr=err)
    assert code == 1
    assert "brief-refused" in err.getvalue()
    assert "crafts/demo/rule.md: sha256 " in err.getvalue()
    assert "is not the locked" in err.getvalue()
