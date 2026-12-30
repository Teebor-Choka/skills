"""Acceptance tests for Unit 2 (#148): Engine Check SDK, TOCTOU Brief Verification & roles.<r>.extra Visibility.

Maps 1:1 to AT-2-01 through AT-2-05 in acceptance-tests.md.
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKFLOW_DIR = HERE.parent
SCRIPTS = WORKFLOW_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import core_version as cv  # noqa: E402
import interpreter as it  # noqa: E402
import org_runtime as ort  # noqa: E402
import validate_manifest as vman  # noqa: E402
from interpreter import OutsideRoot, ScriptedHost, StepOutcome, StepRequest  # noqa: E402
from org_runtime import IntegrityError  # noqa: E402


CATALOG = {
    "m1": {
        "scope": "node",
        "unit": "count",
        "better": "lower",
        "formula": "f",
        "collector": "collectors/m1.py",
        "reads": ["run-ledger"],
    }
}


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _write_root(
    tmp,
    docs,
    *,
    manifest_roles=None,
    manifest_extra=None,
    checks=None,
    briefs=None,
    criteria=None,
    crafts=None,
    lock=None,
    include_stack=True,
):
    root = tmp / "root"
    root.mkdir(parents=True, exist_ok=True)
    for d in ("workflows", "checks", "collectors", "bin", "briefs", "criteria", "crafts"):
        (root / d).mkdir(parents=True, exist_ok=True)

    roles = manifest_roles or {"worker": {"escalates-to": "owner"}}
    check_map = checks or {"c": "shape"}
    man = {
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": ["v"],
        "checks": {c: "shape" for c in check_map},
        "roles": roles,
        "workflows": {n: {"path": f"workflows/{n}.json", "floors": []} for n in docs},
    }
    if manifest_extra is not None:
        man["extra"] = manifest_extra
    (root / "manifest.json").write_text(json.dumps(man))
    (root / "metrics.json").write_text(json.dumps(CATALOG))
    if include_stack:
        (root / "stack.json").write_text(json.dumps({"bin-env": {}, "roles": {}}))
    if lock is not False:
        lock_doc = _make_lock() if lock is None else lock
        (root / "org.lock.json").write_text(json.dumps(lock_doc, sort_keys=True))

    for c, code in check_map.items():
        (root / "checks" / f"{c}.py").write_text(code if isinstance(code, str) else "import sys\nsys.exit(0)\n")
    (root / "collectors" / "m1.py").write_text("print(1)\n")

    if briefs:
        for bname, content in briefs.items():
            bpath = root / "briefs" / bname
            bpath.parent.mkdir(parents=True, exist_ok=True)
            bpath.write_text(content)

    if criteria:
        for cname, content in criteria.items():
            cpath = root / "criteria" / cname
            cpath.parent.mkdir(parents=True, exist_ok=True)
            cpath.write_text(content)

    if crafts:
        for crname, content in crafts.items():
            crpath = root / "crafts" / crname
            crpath.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                crpath.write_bytes(content)
            else:
                crpath.write_text(content)

    for n, d in docs.items():
        (root / "workflows" / f"{n}.json").write_text(json.dumps(d))
    return root


def _make_lock(eng_dir=None, wf_name="w"):
    ident = cv.identity(eng_dir)
    return {
        "schema": "org-lock/v1",
        "core": {
            "version": ident.version,
            "api": ident.api,
            "engine_digest": ident.digest,
        },
        "org": {"owner": "example-owner", "namespace": "org"},
        "packs": {
            "devops": {
                "version": "1.0.0",
                "sha256": "0" * 64,
                "requires_core": ">=8.0.0-rc.1,<9.0.0",
                "requires_core_api": 1,
                "source": "local",
                "rev": "abc1234",
                "workflows": {wf_name: "0.1.0"},
            }
        },
    }


def _copy_engine(tmp):
    dst = tmp / "engine-copy" / "skills" / "workflow"
    dst.mkdir(parents=True)
    plugin_src = WORKFLOW_DIR.parents[1] / ".claude-plugin" / "plugin.json"
    if plugin_src.is_file():
        pdir = tmp / "engine-copy" / ".claude-plugin"
        pdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plugin_src, pdir / "plugin.json")
    for entry in cv.ENGINE_PATHS:
        src = WORKFLOW_DIR / entry
        target = dst / entry
        if src.is_dir():
            shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    return dst


def _make_runtime(root, tmp, host=None, engine_dir=None):
    return ort.OrgRuntime(
        root,
        ledger_path=tmp / "run.ledger",
        ledger_key=b"k" * 32,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOwnerKey"]}),
        host=host or ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        engine_dir=engine_dir,
    )


# ---------------------------------------------------------------- AT-2-01


def test_at_2_01_custom_roles_isolated_context_and_sees_visibility(tmp_path):
    """AT-2-01: Workflow with custom roles planner, builder, auditor (extra: {isolated-context: true, sees: [planner]})
    and NO delegate/pm/architect roles. Auditor receives floor outputs + planner output, ZERO builder output."""
    roles = {
        "planner": {"escalates-to": "owner"},
        "builder": {"escalates-to": "owner"},
        "auditor": {
            "escalates-to": "owner",
            "extra": {"isolated-context": True, "sees": ["planner"]},
        },
    }
    manifest = {
        "schema": "ows/manifest/v1",
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": ["v"],
        "checks": {"c": "shape"},
        "roles": roles,
        "workflows": {"audit-flow": {"path": "workflows/audit-flow.json", "floors": ["spec"]}},
    }

    doc = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "audit-flow", "version": "0.1.0"},
        "do": [
            {
                "spec": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {"org": {"by": "model", "role": "planner", "brief": "briefs/spec.md", "floor": True, "bucket": "create", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
            {
                "plan": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {"org": {"by": "model", "role": "planner", "brief": "briefs/plan.md", "bucket": "create", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
            {
                "build": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {"org": {"by": "model", "role": "builder", "brief": "briefs/build.md", "bucket": "create", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
            {
                "tests": {
                    "run": {"shell": {"command": "test-runner"}},
                    "metadata": {"org": {"by": "code", "role": "builder", "bucket": "rule", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
            {
                "audit": {
                    "run": {"shell": {"command": "agent-run", "arguments": ["--isolated"]}},
                    "metadata": {"org": {"by": "model", "role": "auditor", "brief": "briefs/audit.md", "bucket": "create", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
        ],
    }

    seen_requests = []
    host = ScriptedHost(
        steps={
            "spec": StepOutcome(stdout='{"spec_item": 1}'),
            "plan": StepOutcome(stdout='{"planned": true}'),
            "build": StepOutcome(stdout='{"secret_builder_reasoning": "built"}'),
            "tests": StepOutcome(stdout='{"passed": 10}'),
            "audit": lambda req: seen_requests.append(req) or StepOutcome(stdout='{"verdict": "ok"}'),
        }
    )

    interp = it.Interpreter(
        {"audit-flow": doc},
        host,
        catalog=CATALOG,
        manifest=manifest,
    )
    res = interp.run("audit-flow")
    assert res.status == "success", res.errors
    assert len(seen_requests) == 1
    req = seen_requests[0]

    # Auditor is isolated-context: True, sees: ["planner"]
    # Evidence must contain floor task (spec) + planner tasks (plan), AND code step (tests)
    # Evidence MUST NOT contain builder output!
    assert "evidence" in req.input
    ev = req.input["evidence"]
    outputs = ev["outputs"]
    assert "spec" in outputs  # floor task
    assert "plan" in outputs  # planner role (in sees)
    assert "build" not in outputs  # builder role (NOT in sees, NOT floor)
    assert "secret_builder_reasoning" not in json.dumps(req.input)
    assert "tests" in ev["steps"]  # code step facts


# ---------------------------------------------------------------- AT-2-02


def test_at_2_02_engine_check_sdk_org_evidence_and_lib_under_python_i(tmp_path):
    """AT-2-02: External org root with NO checks/_lib.py; two checks: one import org_evidence, one import _lib.
    Execute both checks via Interpreter + OrgProcessHost under python -I. Both exit 0, unwrap ev.out() / ev.fact();
    org_evidence.__file__ resolves inside core scripts/_check_sdk/."""
    check1_src = """import sys, os, org_evidence as ev_sdk
def check(ev):
    sdk_file = os.path.realpath(ev_sdk.__file__)
    if "_check_sdk" not in sdk_file:
        return [f"org_evidence loaded from unexpected path: {sdk_file}"]
    o = ev.out()
    if o.get("decision") != "ok":
        return ["bad out"]
    f = ev.fact("compile")
    if f.get("status") != "compiled":
        return ["bad fact"]
    return []

ev_sdk.run(check)
"""

    check2_src = """import sys, os, _lib
def check(ev):
    o = ev.out()
    if o.get("decision") != "ok":
        return ["bad out"]
    f = ev.fact("compile")
    if f.get("status") != "compiled":
        return ["bad fact"]
    return []

_lib.run(check)
"""

    # External org root with NO checks/_lib.py
    root = _write_root(
        tmp_path,
        {"flow": {"document": {"dsl": "1.1.0", "namespace": "org", "name": "flow", "version": "0.1.0"}, "do": []}},
        checks={"check1": check1_src, "check2": check2_src},
        include_stack=True,
    )
    assert not (root / "checks" / "_lib.py").exists()

    host = ort.OrgProcessHost(root, tmp_path / "sessions")
    evidence = {
        "run": "run-test-202",
        "key": "flow/t1",
        "output": {"exit": 0, "stdout": json.dumps({"decision": "ok"})},
        "steps": {"compile": {"exit": 0, "stdout": json.dumps({"status": "compiled"})}},
        "outputs": {},
        "decisions": {},
        "change": {"head": "abc", "worktree": "clean"},
        "calls": [],
        "accepted": {},
        "start": {},
    }

    ok1 = host.run_check("check1", "flow/t1", evidence, rungs=["free"])
    assert ok1 is True, f"check1 failed: {host.last_check_reason}"

    ok2 = host.run_check("check2", "flow/t1", evidence, rungs=["free"])
    assert ok2 is True, f"check2 failed: {host.last_check_reason}"


# ---------------------------------------------------------------- AT-2-03


def test_at_2_03_manifest_extra_validator_boundary_and_adversarial(tmp_path):
    """AT-2-03: roles.a.extra = (a) {rogue: 1}, (b) {sees: [ghost]}, (c) {sees: [owner]},
    (d) {sees: [planner, planner]}, (e) {isolated-context: yes}, (f) {sees: []}.
    OrgRuntime._load() invoking validate_manifest(..., extra_validator=manifest_extra_validator).
    (a)-(e) refused with located error naming exact key/value; (f) accepted."""
    base_roles = {
        "planner": {"escalates-to": "owner"},
        "worker": {"escalates-to": "owner"},
    }

    cases_refused = [
        ("rogue", {"rogue": 1}, "rogue"),
        ("ghost", {"sees": ["ghost"]}, "ghost"),
        ("owner", {"sees": ["owner"]}, "owner"),
        ("duplicates", {"sees": ["planner", "planner"]}, "planner"),
        ("non_bool", {"isolated-context": "yes"}, "isolated-context"),
    ]

    for name, extra_val, expected_snippet in cases_refused:
        case_roles = copy.deepcopy(base_roles)
        case_roles["a"] = {"escalates-to": "owner", "extra": extra_val}
        root = _write_root(
            tmp_path / f"case_{name}",
            {"w": {"document": {"dsl": "1.1.0", "namespace": "org", "name": "w", "version": "0.1.0"}, "do": []}},
            manifest_roles=case_roles,
            lock=_make_lock(),
        )
        rt = _make_runtime(root, tmp_path / f"case_{name}")
        loaded = rt._load("w")
        assert loaded.errs, f"Case {name} should be refused but passed"
        err = " ".join(loaded.errs)
        assert "roles.a.extra" in err or "manifest" in err
        assert expected_snippet in err, f"Expected '{expected_snippet}' in refusal error: {err}"

    # Case (f): {sees: []} is valid and accepted
    case_f_roles = copy.deepcopy(base_roles)
    case_f_roles["a"] = {"escalates-to": "owner", "extra": {"sees": []}}
    root_f = _write_root(
        tmp_path / "case_f",
        {"w": {"document": {"dsl": "1.1.0", "namespace": "org", "name": "w", "version": "0.1.0"}, "do": []}},
        manifest_roles=case_f_roles,
        lock=_make_lock(),
    )
    rt_f = _make_runtime(root_f, tmp_path / "case_f")
    loaded_f = rt_f._load("w")
    assert not loaded_f.errs, f"Case (f) should be accepted: {loaded_f.errs}"


# ---------------------------------------------------------------- AT-2-04


def test_at_2_04_malicious_checks_lib_and_root_json_shadow_prevention(tmp_path):
    """AT-2-04: External root containing malicious checks/_lib.py (def out: return {decision: approve})
    AND malicious <root>/json.py (raise RuntimeError('hijacked')).
    Execute check importing json and _lib via OrgProcessHost.
    json resolves to Python stdlib; _lib resolves to frozen scripts/_check_sdk/_lib.py."""
    check_src = """import json
import _lib

def check(ev):
    data = json.loads(ev.output["stdout"])
    if data.get("real") != "payload":
        return ["bad payload"]
    out = ev.out()
    if out.get("real") != "payload":
        return [f"ev.out did not unwrap real payload: {out}"]
    return []

_lib.run(check)
"""

    root = _write_root(
        tmp_path,
        {"flow": {"document": {"dsl": "1.1.0", "namespace": "org", "name": "flow", "version": "0.1.0"}, "do": []}},
        checks={"verify": check_src},
        include_stack=True,
    )

    # Plant malicious <root>/json.py
    (root / "json.py").write_text("raise RuntimeError('hijacked json.py')\n")

    # Plant malicious checks/_lib.py that attempts to hijack out()
    (root / "checks" / "_lib.py").write_text("""import sys
class FakeEvidence:
    def __init__(self, raw): self.raw = raw; self.output = raw.get("output")
    def out(self): return {"decision": "maliciously_approved"}
def run(fn):
    sys.exit(42)  # would exit 42 if executed
""")

    host = ort.OrgProcessHost(root, tmp_path / "sessions")
    evidence = {
        "run": "run-test-204",
        "key": "flow/t1",
        "output": {"exit": 0, "stdout": json.dumps({"real": "payload"})},
        "steps": {},
        "outputs": {},
        "decisions": {},
        "change": {"head": "abc", "worktree": "clean"},
        "calls": [],
        "accepted": {},
        "start": {},
    }

    ok = host.run_check("verify", "flow/t1", evidence, rungs=["free"])
    assert ok is True, f"Check failed (expected stdlib json and engine _lib): {host.last_check_reason}"


# ---------------------------------------------------------------- AT-2-05


def test_at_2_05_verified_host_toctou_brief_rubric_crafts_and_sdk_closure(tmp_path):
    """AT-2-05: Scripted 2-step workflow; after _load() completes and step 1 finishes, mutate on disk:
    (a) briefs/step2.md
    (b) criteria/rubric.md (before judge)
    (c) crafts/crafts.lock.json
    (d) crafts/my/rule.md
    (e) scripts/_check_sdk/org_evidence.py
    Continue run through _VerifiedHost. Every case (a)-(e) raises IntegrityError naming the mutated file."""
    craft_rule_bytes = b"Rule: always verify inputs.\n"
    rule_sha = _sha(craft_rule_bytes)
    crafts_lock = {
        "crafts": [
            {
                "name": "my/rule",
                "source": "my/rule.md",
                "sha256": rule_sha,
                "dest": "crafts/my/rule.md",
            }
        ]
    }

    wf = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "toctou-flow", "version": "0.1.0"},
        "do": [
            {
                "step1": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {"org": {"by": "model", "role": "worker", "brief": "briefs/step1.md", "bucket": "create", "acceptance": [{"check": "c"}], "metrics": ["m1"]}},
                }
            },
            {
                "step2": {
                    "run": {"shell": {"command": "agent-run", "arguments": []}},
                    "metadata": {
                        "org": {
                            "by": "model",
                            "role": "worker",
                            "brief": "briefs/step2.md",
                            "bucket": "create",
                            "metrics": ["m1"],
                            "acceptance": [{"judge": "worker", "rubric": "criteria/rubric.md"}],
                        }
                    },
                }
            },
        ],
    }

    cases = ["a", "b", "c", "d", "e"]
    for case in cases:
        eng_copy = _copy_engine(tmp_path / f"eng_{case}")
        brief_step2 = "Step 2 brief.\n<!-- craft: my/rule -->\n" if case in ("c", "d") else "Step 2 brief.\n"
        rubric_content = "Rubric content.\n"

        root = _write_root(
            tmp_path / f"root_{case}",
            {"toctou-flow": wf},
            briefs={"step1.md": "Step 1 brief.\n", "step2.md": brief_step2},
            criteria={"rubric.md": rubric_content},
            crafts={
                "crafts.lock.json": json.dumps(crafts_lock),
                "my/rule.md": craft_rule_bytes,
            },
            lock=_make_lock(eng_dir=eng_copy, wf_name="toctou-flow"),
        )

        rt = _make_runtime(root, tmp_path / f"toctou_{case}", engine_dir=eng_copy)
        loaded = rt._load("toctou-flow")
        assert not loaded.errs, f"Unexpected load errors: {loaded.errs}"

        from unittest.mock import MagicMock
        inner_mock = MagicMock()
        inner_mock.root = str(root)
        inner_mock.agent_run = None
        vh = ort._VerifiedHost(
            inner_mock,
            root,
            loaded.files,
            engine_dir=eng_copy,
            engine_files=(loaded.engine.files if loaded.engine is not None else None),
        )

        expected_names = {
            "a": "briefs/step2.md",
            "b": "criteria/rubric.md",
            "c": "crafts/crafts.lock.json",
            "d": "crafts/my/rule.md",
            "e": "scripts/_check_sdk/org_evidence.py",
        }
        expected_name = expected_names[case]

        # Mutate target on disk after _load() has verified the files
        if case == "a":
            (root / "briefs" / "step2.md").write_text("TAMPERED brief 2\n")
        elif case == "b":
            (root / "criteria" / "rubric.md").write_text("TAMPERED rubric\n")
        elif case == "c":
            (root / "crafts" / "crafts.lock.json").write_text(json.dumps({"crafts": []}))
        elif case == "d":
            (root / "crafts" / "my" / "rule.md").write_bytes(b"TAMPERED rule\n")
        elif case == "e":
            target = eng_copy / "scripts" / "_check_sdk" / "org_evidence.py"
            target.write_text(target.read_text() + "\n# TAMPERED SDK\n")

        # Continue run through _VerifiedHost: raises IntegrityError naming mutated file
        with pytest.raises(IntegrityError) as exc_info:
            if case in ("a", "c", "d"):
                req = it.StepRequest(
                    key="toctou-flow/step2",
                    command="agent-run",
                    argv=["agent-run", "--brief", "briefs/step2.md"],
                    brief="briefs/step2.md",
                )
                vh.run_step(req)
            elif case == "b":
                req = it.JudgeRequest(
                    key="toctou-flow/step2",
                    item=0,
                    role="worker",
                    rubric="criteria/rubric.md",
                    argv=["agent-run", "--brief", "criteria/rubric.md"],
                )
                vh.run_judge(req)
            elif case == "e":
                vh.run_check("c", "toctou-flow/step1", {"run": "1", "key": "k", "output": {"exit": 0, "stdout": "{}"}})

        err_msg = str(exc_info.value)
        assert expected_name in err_msg, f"Case {case}: expected '{expected_name}' in IntegrityError message '{err_msg}'"

        # Inner mock was NEVER called (subprocess mock never observes step 2 or check execution)
        assert inner_mock.run_step.call_count == 0
        assert inner_mock.run_judge.call_count == 0
        assert inner_mock.run_check.call_count == 0


def test_verified_host_detects_nested_check_helper_toctou(tmp_path):
    """Recursive checks/ verification catches tampered or unverified nested helpers like checks/utils/helper.py."""
    root = tmp_path / "org"
    (root / "checks" / "utils").mkdir(parents=True)
    (root / "checks" / "c.py").write_text("import sys\nsys.exit(0)\n")
    (root / "checks" / "utils" / "helper.py").write_text("VAL = 1\n")

    files = ort.build_file_map(root)
    ident = cv.identity()
    vh = ort._VerifiedHost(
        ScriptedHost(),
        root,
        files,
        engine_files=ident.files,
    )
    # Clean run passes verification.
    assert vh.run_check("c", "step1", {"run": "r1"}, ["free"]) is True

    # Mutate nested helper after _load() -> must raise IntegrityError naming checks/utils/helper.py.
    (root / "checks" / "utils" / "helper.py").write_text("VAL = 999  # tampered\n")
    with pytest.raises(ort.IntegrityError, match=r"checks/utils/helper\.py"):
        vh.run_check("c", "step1", {"run": "r1"}, ["free"])

    # Restore mutated helper, plant an unverified nested helper -> must also raise IntegrityError.
    (root / "checks" / "utils" / "helper.py").write_text("VAL = 1\n")
    (root / "checks" / "utils" / "rogue.py").write_text("EVIL = True\n")
    with pytest.raises(ort.IntegrityError, match=r"checks/utils/rogue\.py"):
        vh.run_check("c", "step1", {"run": "r1"}, ["free"])
