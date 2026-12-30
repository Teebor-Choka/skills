"""Acceptance and regression tests for issue #120: four-bucket step sort, confidence cascade,
shadow-band promotion gate, pinned model & ledger logging, versioned criteria, and rung guards."""
import copy
import io
import json
import math
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_run as ar  # noqa: E402
import check_change as cc  # noqa: E402
import core_version as cv  # noqa: E402
import interpreter as it  # noqa: E402
import org_runtime as rt  # noqa: E402
import validate_catalog as vc  # noqa: E402
import validate_org as vo  # noqa: E402

RID = "0123456789abcdef0123456789abcdef"
LEDGER_KEY = b"k" * 32


def _write_lock(root):
    ident = cv.identity()
    lock = {
        "schema": "org-lock/v1",
        "core": {"version": ident.version, "api": ident.api, "engine_digest": ident.digest},
        "org": {"owner": "example-owner", "namespace": "org"},
        "packs": {
            "test": {
                "version": "1.0.0",
                "requires_core": f">={ident.version},<9.0.0",
                "requires_core_api": ident.api,
                "source": "local",
                "rev": "abc1234",
                "sha256": "0" * 64,
                "workflows": {"triage-demo": "1.0.0"},
            }
        },
    }
    (Path(root) / "org.lock.json").write_text(json.dumps(lock, sort_keys=True, indent=2))


def _import_cascade():
    import cascade  # noqa: PLC0415
    return cascade


def _sample_pick_workflow(mode="shadow", threshold=0.85, shadow_floor=0.95, min_shadow_samples=20,
                          model="qwen2.5-coder:7b", criteria_version="1.0.0", confidence="logprobs",
                          samples=None, fallback=None):
    pk = {
        "choices": ["bug", "feature", "docs", "other"],
        "exit": "other",
        "threshold": threshold,
        "criteria_version": criteria_version,
        "mode": mode,
        "confidence": confidence,
        "shadow_floor": shadow_floor,
        "min_shadow_samples": min_shadow_samples,
        "fallback": fallback or {
            "role": "lead",
            "model": "claude-sonnet-4-6-20260201",
            "threshold": 0.70,
            "human_floor": "owner",
        },
    }
    if samples is not None:
        pk["samples"] = samples
    return {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": "triage-demo", "version": "0.1.0"},
        "do": [
            {
                "classify": {
                    "run": {"shell": {"command": "agent-run", "arguments": ["--isolated"]}},
                    "metadata": {
                        "org": {
                            "by": "model",
                            "bucket": "pick",
                            "role": "pm",
                            "model": model,
                            "brief": "briefs/classify.md",
                            "metrics": ["escalations"],
                            "acceptance": [{"check": "handoff-has-no-open-items"}],
                            "pick": pk,
                        }
                    },
                }
            }
        ],
    }


def _mini_manifest():
    return {
        "owner": "example-owner",
        "namespace": "org",
        "roles": {
            "lead": {"escalates-to": "owner"},
            "pm": {"escalates-to": "lead"},
            "ci": {"escalates-to": "lead"},
        },
        "workflows": {"triage-demo": {"path": "workflows/triage-demo.yaml", "floors": []}},
        "vetoes": ["no uncalibrated auto-pick"],
        "checks": {"handoff-has-no-open-items": "shape"},
    }


def _mini_catalog():
    return {
        "escalations": {
            "scope": "process",
            "unit": "count",
            "better": "lower",
            "formula": "count",
            "collector": "collectors/escalations.py",
            "reads": ["run-ledger"],
        }
    }


# ---------------------------------------------------------------- 1. validate_org & example workflow


def test_validate_org_refuses_missing_bucket_and_incomplete_pick():
    doc = _sample_pick_workflow()
    assert vo.validate_org(copy.deepcopy(doc), _mini_catalog(), _mini_manifest()) == []

    no_bucket = copy.deepcopy(doc)
    del no_bucket["do"][0]["classify"]["metadata"]["org"]["bucket"]
    errs = vo.validate_org(no_bucket, _mini_catalog(), _mini_manifest())
    assert any("metadata.org.bucket: required" in e for e in errs), errs

    no_thresh = copy.deepcopy(doc)
    del no_thresh["do"][0]["classify"]["metadata"]["org"]["pick"]["threshold"]
    errs = vo.validate_org(no_thresh, _mini_catalog(), _mini_manifest())
    assert any("metadata.org.pick.threshold: required" in e for e in errs), errs

    no_fb = copy.deepcopy(doc)
    del no_fb["do"][0]["classify"]["metadata"]["org"]["pick"]["fallback"]
    errs = vo.validate_org(no_fb, _mini_catalog(), _mini_manifest())
    assert any("metadata.org.pick.fallback: required" in e for e in errs), errs


PICK_CASCADE_YAML = """
document:
  dsl: 1.1.0
  namespace: org
  name: pick-cascade
  version: 0.1.0
  title: Work-item triage with confidence cascade and human floor
  summary: Example four-bucket cascade
schedule:
  on:
    one:
      with:
        type: org.triage-requested
do:
  - filter-evidence:
      run:
        shell: { command: work-item, arguments: [] }
      output:
        as: ${ $input }
      metadata:
        org:
          by: code
          bucket: rule
          role: ci
          metrics: [escalations]
          acceptance:
            - check: work-item-criteria
  - classify:
      run:
        shell: { command: agent-run, arguments: [--isolated] }
      metadata:
        org:
          by: model
          bucket: pick
          role: pm
          model: qwen2.5-coder:7b
          brief: briefs/classify.md
          floor: true
          metrics: [escalations]
          acceptance:
            - check: handoff-has-no-open-items
          pick:
            choices: [bug, feature, docs, other]
            exit: other
            threshold: 0.85
            confidence: logprobs
            criteria_version: "1.0.0"
            mode: shadow
            shadow_floor: 0.95
            min_shadow_samples: 20
            fallback:
              role: lead
              model: claude-sonnet-4-6-20260201
              threshold: 0.70
              human_floor: owner
  - human-floor:
      if: ${ .answering_layer == "human" }
      listen:
        to:
          one:
            with:
              type: org.owner-triage-decided
      timeout:
        after: { days: 2 }
      metadata:
        org:
          by: human
          bucket: irreversible
          role: owner
          metrics: [escalations, decision-latency]
          acceptance:
            - human: owner resolves low-confidence or exit triage decision with primary and fallback answers side by side
  - emit-route:
      emit:
        event:
          with:
            type: org.triage-routed
            source: pick-cascade
            data:
              run: ${ $workflow.id }
              subject: triage route decided by cascade
      metadata:
        org:
          by: code
          bucket: rule
          role: ci
          metrics: [escalations]
          acceptance:
            - check: event-names-its-subject
"""


def test_example_pick_cascade_workflow_validates_and_has_human_floor(tmp_path):
    pytest.importorskip("yaml")
    wf_path = tmp_path / "pick-cascade.yaml"
    wf_path.write_text(PICK_CASCADE_YAML.strip())
    doc = vc.load_document(str(wf_path))
    cat = {
        "escalations": {"scope": "node", "unit": "count", "better": "lower"},
        "decision-latency": {"scope": "node", "unit": "seconds", "better": "lower"},
    }
    man = {
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": [],
        "checks": {
            "work-item-criteria": "shape",
            "handoff-has-no-open-items": "shape",
            "event-names-its-subject": "shape",
        },
        "roles": {
            "ci": {"escalates-to": "owner"},
            "pm": {"escalates-to": "lead"},
            "lead": {"escalates-to": "owner"},
            "owner": {},
        },
        "workflows": {
            "pick-cascade": {
                "path": "workflows/pick-cascade.yaml",
                "floors": ["classify"],
            }
        },
    }
    assert "pick-cascade" in man["workflows"]
    assert vo.validate_org(doc, cat, man) == []
    tasks = dict(it._walk(doc["do"]))
    picks = [t for t in tasks.values() if t.get("metadata", {}).get("org", {}).get("bucket") == "pick"]
    irreversibles = [t for t in tasks.values() if t.get("metadata", {}).get("org", {}).get("bucket") == "irreversible"]
    rules = [t for t in tasks.values() if t.get("metadata", {}).get("org", {}).get("bucket") == "rule"]
    assert len(picks) >= 1 and len(irreversibles) >= 1 and len(rules) >= 1
    assert picks[0]["metadata"]["org"]["pick"]["fallback"].get("human_floor") == "owner"


# ---------------------------------------------------------------- 2. calibrated confidence (logprobs + vote + fail-closed)


def test_confidence_from_logprobs_computes_true_mass_and_fails_closed():
    cascade = _import_cascade()
    choices = ["bug", "feature", "docs", "other"]
    top = [
        {"token": "bug", "logprob": math.log(0.90)},
        {"token": "feature", "logprob": math.log(0.06)},
        {"token": "other", "logprob": math.log(0.02)},
        {"token": "unrelated", "logprob": math.log(0.02)},
    ]
    choice, conf, dist, method = cascade.confidence_from_logprobs(choices, top, "other")
    assert choice == "bug"
    assert method == "logprobs"
    assert conf == pytest.approx(0.90, abs=1e-6)
    assert dist["docs"] == 0.0

    # Regression (Finding #2): non-matching token holding 90% mass MUST NOT inflate valid choice confidence
    inflated_attack = [
        {"token": "unrelated", "logprob": math.log(0.90)},
        {"token": "bug", "logprob": math.log(0.09)},
        {"token": "feature", "logprob": math.log(0.01)},
    ]
    c_att, cf_att, d_att, m_att = cascade.confidence_from_logprobs(choices, inflated_attack, "other")
    assert c_att == "other" and cf_att == 0.0 and d_att["bug"] == pytest.approx(0.09, abs=1e-6) and m_att == "logprobs"

    # Non-matching token holding 30% mass: bug gets 0.65 (NOT 0.65/0.70 = 0.93!)
    partial_attack = [
        {"token": "bug", "logprob": math.log(0.65)},
        {"token": "unrelated", "logprob": math.log(0.30)},
        {"token": "feature", "logprob": math.log(0.05)},
    ]
    c_part, cf_part, d_part, _ = cascade.confidence_from_logprobs(choices, partial_attack, "other")
    assert c_part == "bug" and cf_part == pytest.approx(0.65, abs=1e-6)

    # Missing / malformed / NaN / positive logprob / sum>1 fail closed (confidence 0.0 -> escalates)
    for bad in (
        None, [], [{"token": "noise", "logprob": -0.1}],
        [{"token": "bug", "logprob": float("nan")}],
        [{"token": "bug", "logprob": 0.5}],
        [{"token": "bug", "logprob": math.log(0.8)}, {"token": "unrelated", "logprob": math.log(0.8)}],
    ):
        c, cf, d, m = cascade.confidence_from_logprobs(choices, bad, "other")
        assert c == "other" and cf == 0.0 and m == "logprobs-unavailable"


def test_confidence_from_votes_computes_agreement_and_breaks_ties_fail_closed():
    cascade = _import_cascade()
    choices = ["bug", "feature", "other"]
    choice, conf, dist, method = cascade.confidence_from_votes(choices, ["bug", "bug", "bug", "feature", "bug"], "other")
    assert choice == "bug" and conf == pytest.approx(0.8) and method == "vote"
    assert dist == {"bug": pytest.approx(0.8), "feature": pytest.approx(0.2), "other": 0.0}

    # Unparseable outputs map to exit; ties fail closed to exit with confidence 0.0
    c_tie, cf_tie, _, _ = cascade.confidence_from_votes(choices, ["bug", "feature"], "other")
    assert c_tie == "other" and cf_tie == 0.0

    c_bad, cf_bad, d_bad, _ = cascade.confidence_from_votes(choices, ["hallucinated", "hallucinated", "bug"], "other")
    assert c_bad == "other" and d_bad["other"] == pytest.approx(2 / 3)


def test_openai_compat_adapter_requests_and_returns_logprobs():
    seen = []

    class _FakeResp:
        def __init__(self, body):
            self._b = io.BytesIO(json.dumps(body).encode("utf-8"))

        def read(self):
            return self._b.read()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_opener(req, timeout=None):
        payload = json.loads(req.data.decode("utf-8"))
        seen.append(payload)
        return _FakeResp({
            "choices": [{
                "message": {"content": "bug"},
                "logprobs": {"content": [{"token": "bug", "logprob": -0.05,
                                          "top_logprobs": [{"token": "bug", "logprob": -0.05},
                                                           {"token": "feature", "logprob": -3.0}]}]},
            }],
            "usage": {"prompt_tokens": 20, "completion_tokens": 1},
        })

    adapter = ar.OpenAICompatAdapter(base_url="http://localhost:11434/v1", platform="linux", opener=fake_opener)
    out = adapter.call("run", {
        "role": "pm", "brief": "Classify.", "tools": [], "isolated": True,
        "trust": "trusted", "context": [], "task": {"run": RID, "task": "classify"},
        "model": "qwen2.5-coder:7b", "logprobs": True, "top_logprobs": 5,
    })
    assert seen[-1]["logprobs"] is True and seen[-1]["top_logprobs"] == 5
    assert out["logprobs"]["content"][0]["top_logprobs"][0]["token"] == "bug"


# ---------------------------------------------------------------- 3. shadow-band promotion gate (Acceptance #3)


def _shadow_entry(task="classify", model="qwen2.5-coder:7b", criteria_version="1.0.0",
                  conf=0.96, primary="bug", outcome="bug", agreed=True):
    return {
        "task": task,
        "model": model,
        "criteria_version": criteria_version,
        "mode": "shadow",
        "confidence_method": "logprobs",
        "distribution": {primary: conf, "other": round(1.0 - conf, 6)},
        "confidence": conf,
        "threshold": 0.85,
        "primary_choice": primary,
        "answering_layer": "shadow-baseline",
        "outcome": outcome,
        "agreed": agreed,
    }


def test_pick_task_below_shadow_agreement_floor_cannot_be_marked_automatic():
    cascade = _import_cascade()
    doc = _sample_pick_workflow(mode="automatic", threshold=0.85, shadow_floor=0.95, min_shadow_samples=20)

    # 1. No shadow records at all -> refused
    errs_empty = cascade.verify_automatic_promotion(doc, [])
    assert errs_empty and any("shadow" in e.lower() for e in errs_empty), errs_empty

    # 2. Agreement 0.85 < shadow_floor 0.95 -> refused
    low_records = [_shadow_entry(conf=0.92, agreed=(i < 17)) for i in range(20)]
    errs_low = cascade.verify_automatic_promotion(doc, low_records)
    assert errs_low and any("below" in e.lower() or "agreement" in e.lower() for e in errs_low), errs_low

    # 3. Too few samples (19 < 20) even at 100% agreement -> refused
    few_records = [_shadow_entry(conf=0.96, agreed=True) for _ in range(19)]
    errs_few = cascade.verify_automatic_promotion(doc, few_records)
    assert errs_few and any("sample" in e.lower() for e in errs_few), errs_few

    # 4. Band-level protection: [0.95, 1.0] is 20/20 (1.0) but [0.85, 0.95) is 3/5 (0.60) ->
    #    threshold=0.85 MUST be refused even though aggregate is 23/25 (0.92 < 0.95);
    #    even with 40/40 in top band (43/45 = 0.955 >= 0.95), bad lower band [0.85, 0.95) STILL blocks threshold=0.85!
    mixed_band = ([_shadow_entry(conf=0.97, agreed=True) for _ in range(40)]
                  + [_shadow_entry(conf=0.88, agreed=(i < 3)) for i in range(5)])
    errs_band = cascade.verify_automatic_promotion(doc, mixed_band)
    assert errs_band and any("band" in e.lower() for e in errs_band), errs_band

    # Raising threshold to 0.95 excludes the weak band -> allowed!
    doc_hi = _sample_pick_workflow(mode="automatic", threshold=0.95, shadow_floor=0.95, min_shadow_samples=20)
    assert cascade.verify_automatic_promotion(doc_hi, mixed_band) == []

    # 5. Stale criteria_version or model invalidates shadow approval -> refused
    doc_new_ver = _sample_pick_workflow(mode="automatic", threshold=0.95, criteria_version="1.1.0")
    assert cascade.verify_automatic_promotion(doc_new_ver, mixed_band) != []
    doc_new_model = _sample_pick_workflow(mode="automatic", threshold=0.95, model="qwen2.5-coder:14b")
    assert cascade.verify_automatic_promotion(doc_new_model, mixed_band) != []


# ---------------------------------------------------------------- 4. runtime cascade execution + ledger logging


def test_interpreter_runs_pick_cascade_layers_and_logs_full_decision(tmp_path):
    wf = _sample_pick_workflow(mode="automatic", threshold=0.85, confidence="logprobs")

    def make_outcome(task_key, role, text, logprobs=None):
        ev = {
            "event": {"type": "org.agent-result", "data": {"run": RID, "task": task_key, "role": role, "result": text}},
            "evidence": [],
            "cost": {"usd": 0.001, "seconds": 0.1},
        }
        if logprobs is not None:
            ev["logprobs"] = logprobs
        return ev

    # Case A: high-confidence non-exit stops at primary layer
    calls_a = []

    def step_a(req):
        calls_a.append(req.argv)
        lp = {"content": [{"token": "bug", "logprob": math.log(0.93),
                           "top_logprobs": [{"token": "bug", "logprob": math.log(0.93)},
                                            {"token": "feature", "logprob": math.log(0.05)},
                                            {"token": "other", "logprob": math.log(0.02)}]}]}
        return it.StepOutcome(exit_code=0, output=make_outcome(req.key, req.role, "bug", logprobs=lp))

    host_a = it.ScriptedHost(steps={"classify": step_a})
    res_a = it.Interpreter({"triage-demo": wf}, host_a).run("triage-demo", run_id=RID)
    assert res_a.status == "success", res_a.errors
    assert len(calls_a) == 1
    assert "--model" in calls_a[0] and calls_a[0][calls_a[0].index("--model") + 1] == "qwen2.5-coder:7b"
    assert res_a.output["outcome"] == "bug" and res_a.output["answering_layer"] == "primary"
    pick_ev = [e for e in res_a.events if e["kind"] == "org.pick-decision"]
    assert len(pick_ev) == 1
    rec = pick_ev[0]
    assert rec["model"] == "qwen2.5-coder:7b" and rec["criteria_version"] == "1.0.0"
    assert rec["threshold"] == 0.85 and rec["answering_layer"] == "primary" and rec["outcome"] == "bug"
    assert rec["distribution"]["bug"] == pytest.approx(0.93, abs=1e-4)

    # Case B: exit option even with 0.99 confidence escalates to fallback; low fallback confidence escalates to human floor
    calls_b = []

    def step_b(req):
        calls_b.append((req.role, req.argv))
        if len(calls_b) == 1:
            lp = {"content": [{"token": "other", "logprob": math.log(0.99),
                               "top_logprobs": [{"token": "other", "logprob": math.log(0.99)},
                                                {"token": "bug", "logprob": math.log(0.01)}]}]}
            return it.StepOutcome(exit_code=0, output=make_outcome(req.key, req.role, "other", logprobs=lp))
        # Fallback model also uncertain (0.55 < 0.70)
        lp2 = {"content": [{"token": "feature", "logprob": math.log(0.55),
                            "top_logprobs": [{"token": "feature", "logprob": math.log(0.55)},
                                             {"token": "bug", "logprob": math.log(0.45)}]}]}
        return it.StepOutcome(exit_code=0, output=make_outcome(req.key, req.role, "feature", logprobs=lp2))

    host_b = it.ScriptedHost(steps={"classify": step_b})
    res_b = it.Interpreter({"triage-demo": wf}, host_b).run("triage-demo", run_id=RID)
    assert res_b.status == "success", res_b.errors
    assert len(calls_b) == 2
    assert calls_b[1][0] == "lead"
    assert calls_b[1][1][calls_b[1][1].index("--model") + 1] == "claude-sonnet-4-6-20260201"
    assert res_b.output["answering_layer"] == "human"
    assert res_b.output["human_floor"] == "owner"
    assert res_b.output["outcome"] is None and res_b.output["needs_human"] is True
    assert res_b.output["primary_choice"] == "other" and res_b.output["fallback_choice"] == "feature"

    # Case C: provider omits logprobs -> fails closed (never trusts self-reported JSON confidence) and escalates
    calls_c = []

    def step_c(req):
        calls_c.append(req.role)
        if len(calls_c) == 1:
            return it.StepOutcome(exit_code=0, output=make_outcome(
                req.key, req.role, json.dumps({"choice": "bug", "confidence": 0.99}), logprobs=None
            ))
        lp2 = {"content": [{"token": "docs", "logprob": math.log(0.92),
                            "top_logprobs": [{"token": "docs", "logprob": math.log(0.92)},
                                             {"token": "other", "logprob": math.log(0.08)}]}]}
        return it.StepOutcome(exit_code=0, output=make_outcome(req.key, req.role, "docs", logprobs=lp2))

    res_c = it.Interpreter({"triage-demo": wf}, it.ScriptedHost(steps={"classify": step_c})).run("triage-demo", run_id=RID)
    assert res_c.status == "success", res_c.errors
    assert calls_c == ["pm", "lead"]
    assert res_c.output["answering_layer"] == "fallback" and res_c.output["outcome"] == "docs"


def test_interpreter_shadow_mode_runs_primary_and_baseline_and_records_agreement():
    wf = _sample_pick_workflow(mode="shadow", threshold=0.85, confidence="vote", samples=3)
    calls = []

    def step_fn(req):
        calls.append(req.role)
        if req.role == "pm":
            # 3 primary votes: ["bug", "bug", "bug"] -> confidence 1.0
            return it.StepOutcome(exit_code=0, output={
                "event": {"type": "org.agent-result", "data": {"run": RID, "task": req.key, "role": req.role, "result": "bug"}},
                "evidence": [], "cost": {"usd": 0.001, "seconds": 0.05},
            })
        # Baseline fallback returns "feature" -> disagrees with primary, baseline wins outcome
        return it.StepOutcome(exit_code=0, output={
            "event": {"type": "org.agent-result", "data": {"run": RID, "task": req.key, "role": req.role, "result": "feature"}},
            "evidence": [], "cost": {"usd": 0.01, "seconds": 0.2},
        })

    res = it.Interpreter({"triage-demo": wf}, it.ScriptedHost(steps={"classify": step_fn})).run("triage-demo", run_id=RID)
    assert res.status == "success", res.errors
    assert calls == ["pm", "pm", "pm", "lead"]
    assert res.output["mode"] == "shadow"
    assert res.output["outcome"] == "feature"
    assert res.output["primary_choice"] == "bug"
    assert res.output["agreed"] is False
    pick_ev = [e for e in res.events if e["kind"] == "org.pick-decision"][0]
    assert pick_ev["confidence_method"] == "vote" and pick_ev["confidence"] == 1.0 and pick_ev["agreed"] is False


def test_org_runtime_refuses_automatic_pick_without_verified_shadow_evidence(tmp_path):
    org_root = tmp_path / "org"
    (org_root / "workflows").mkdir(parents=True)
    (org_root / "briefs").mkdir(parents=True)
    (org_root / "checks").mkdir(parents=True)
    (org_root / "collectors").mkdir(parents=True)
    (org_root / "briefs" / "classify.md").write_text(
        "<!-- criteria_version: 1.0.0 -->\nClassify into bug, feature, docs, or other.\n"
    )
    (org_root / "checks" / "handoff-has-no-open-items.py").write_text("import sys; sys.exit(0)\n")
    (org_root / "collectors" / "escalations.py").write_text("import sys; sys.exit(3)\n")
    (org_root / "metrics.json").write_text(json.dumps(_mini_catalog()))
    (org_root / "manifest.json").write_text(json.dumps(_mini_manifest()))
    _write_lock(org_root)
    wf = _sample_pick_workflow(mode="automatic", threshold=0.90, shadow_floor=0.95, min_shadow_samples=20)
    (org_root / "workflows" / "triage-demo.yaml").write_text(json.dumps(wf))

    ledger_dir = tmp_path / "ledgers"
    ledger_dir.mkdir()
    ring = rt.KeyRing({})
    runtime = rt.OrgRuntime(org_root, ledger_path=ledger_dir / "r1.jsonl", ledger_key=LEDGER_KEY,
                            ring=ring, host=it.ScriptedHost(), snapshots=rt.UNENFORCED,
                            frozen=rt.NO_OUTSIDE, allow_run_id=True, shadow_records=[])
    res_bad = runtime.run("triage-demo", run_id=RID)
    assert res_bad.status == "refused" and any("shadow" in e.lower() for e in res_bad.errors), res_bad.errors

    # With passing shadow records, load succeeds and runs
    good_shadow = [_shadow_entry(conf=0.96, agreed=True) for _ in range(20)]
    runtime_ok = rt.OrgRuntime(
        org_root, ledger_path=ledger_dir / "r2.jsonl", ledger_key=LEDGER_KEY,
        ring=ring, snapshots=rt.UNENFORCED, frozen=rt.NO_OUTSIDE, allow_run_id=True,
        host=it.ScriptedHost(steps={"classify": lambda req: it.StepOutcome(
            exit_code=0, output={"event": {"type": "org.agent-result", "data": {
                "run": RID, "task": req.key, "role": req.role, "result": "bug"}},
                "evidence": [], "cost": {"usd": 0.0, "seconds": 0.0},
                "logprobs": {"content": [{"token": "bug", "logprob": -0.01,
                                          "top_logprobs": [{"token": "bug", "logprob": -0.01}]}]}}
        )}), shadow_records=good_shadow,
    )
    res = runtime_ok.run("triage-demo", run_id=RID)
    assert res.status == "success", res.errors


# ---------------------------------------------------------------- 5. versioned criteria & labeled set


def test_versioned_criteria_and_labeled_set_evaluation(tmp_path):
    cascade = _import_cascade()
    brief = tmp_path / "triage-classify.md"
    brief.write_text("<!-- criteria_version: 1.0.0 -->\nClassify items.\n")
    assert cascade.verify_criteria_version(brief, "1.0.0") == []
    assert cascade.verify_criteria_version(brief, "2.0.0") != []

    cases = [
        {"id": "c1", "input": "crash on login", "expected": "bug", "criteria_version": "1.0.0"},
        {"id": "c2", "input": "add dark mode", "expected": "feature", "criteria_version": "1.0.0"},
        {"id": "c3", "input": "fix typo in readme", "expected": "docs", "criteria_version": "1.0.0"},
    ]
    res_ok = cascade.evaluate_labeled_set(
        cases, lambda inp: "bug" if "crash" in inp else ("feature" if "dark" in inp else "docs"),
        expected_version="1.0.0", min_accuracy=0.90,
    )
    assert res_ok["passed"] is True and res_ok["accuracy"] == 1.0

    res_bad = cascade.evaluate_labeled_set(cases, lambda inp: "bug", expected_version="1.0.0", min_accuracy=0.90)
    assert res_bad["passed"] is False and res_bad["accuracy"] == pytest.approx(1 / 3)

    res_ver = cascade.evaluate_labeled_set(cases, lambda inp: "bug", expected_version="2.0.0", min_accuracy=0.90)
    assert res_ver["passed"] is False and "version" in res_ver["reason"].lower()


# ---------------------------------------------------------------- 6. rung guards in check_change.py


def test_check_change_classifies_pick_weakening_and_auto_promotion_as_frozen():
    base_wf = _sample_pick_workflow(mode="shadow", threshold=0.85, shadow_floor=0.95, min_shadow_samples=20)
    base = {
        "manifest.json": json.dumps(_mini_manifest()).encode(),
        "metrics.json": json.dumps(_mini_catalog()).encode(),
        "workflows/triage-demo.yaml": json.dumps(base_wf).encode(),
    }

    def run_diff(mutate):
        nw = copy.deepcopy(base_wf)
        mutate(nw)
        new = dict(base)
        new["workflows/triage-demo.yaml"] = json.dumps(nw).encode()
        entries, _ = cc.check_change(base, new, {"free", "ordinary"})
        return {r for _, _, _, r in entries}

    # Promoting shadow -> automatic is FROZEN
    assert cc.FROZEN in run_diff(lambda w: w["do"][0]["classify"]["metadata"]["org"]["pick"].__setitem__("mode", "automatic"))
    # Lowering threshold is FROZEN
    assert cc.FROZEN in run_diff(lambda w: w["do"][0]["classify"]["metadata"]["org"]["pick"].__setitem__("threshold", 0.50))
    # Lowering shadow_floor is FROZEN
    assert cc.FROZEN in run_diff(lambda w: w["do"][0]["classify"]["metadata"]["org"]["pick"].__setitem__("shadow_floor", 0.80))
    # Removing human_floor is FROZEN
    assert cc.FROZEN in run_diff(lambda w: w["do"][0]["classify"]["metadata"]["org"]["pick"]["fallback"].pop("human_floor"))
    # Raising threshold is PROTECTED (never free/ordinary)
    rungs_raise = run_diff(lambda w: w["do"][0]["classify"]["metadata"]["org"]["pick"].__setitem__("threshold", 0.95))
    assert cc.PROTECTED in rungs_raise and cc.FROZEN not in rungs_raise


def test_org_runtime_shadow_ledgers_end_to_end_hmac_verified(tmp_path):
    org_root = tmp_path / "org"
    (org_root / "workflows").mkdir(parents=True)
    (org_root / "briefs").mkdir(parents=True)
    (org_root / "checks").mkdir(parents=True)
    (org_root / "collectors").mkdir(parents=True)
    (org_root / "briefs" / "classify.md").write_text(
        "<!-- criteria_version: 1.0.0 -->\nClassify items.\n"
    )
    (org_root / "checks" / "handoff-has-no-open-items.py").write_text("import sys; sys.exit(0)\n")
    (org_root / "collectors" / "escalations.py").write_text("import sys; sys.exit(3)\n")
    (org_root / "metrics.json").write_text(json.dumps(_mini_catalog()))
    (org_root / "manifest.json").write_text(json.dumps(_mini_manifest()))
    _write_lock(org_root)

    # Run 2 real shadow runs with min_shadow_samples=2 and write HMAC-signed ledgers
    wf_shadow = _sample_pick_workflow(mode="shadow", threshold=0.90, shadow_floor=0.95, min_shadow_samples=2)
    (org_root / "workflows" / "triage-demo.yaml").write_text(json.dumps(wf_shadow))
    ring = rt.KeyRing({})
    ledgers = []
    for i in range(2):
        rid = f"run-shadow-{i:02d}"
        lp = tmp_path / f"shadow-{i}.jsonl"
        host = it.ScriptedHost(steps={"classify": lambda req, _rid=rid: it.StepOutcome(
            exit_code=0, output={"event": {"type": "org.agent-result", "data": {
                "run": _rid, "task": req.key, "role": req.role, "result": "bug"}},
                "evidence": [], "cost": {"usd": 0.0, "seconds": 0.0},
                "logprobs": {"content": [{"token": "bug", "logprob": -0.02,
                                          "top_logprobs": [{"token": "bug", "logprob": -0.02}]}]}}
        )})
        r = rt.OrgRuntime(org_root, ledger_path=lp, ledger_key=LEDGER_KEY, ring=ring, host=host,
                          snapshots=rt.UNENFORCED, frozen=rt.NO_OUTSIDE, allow_run_id=True)
        res = r.run("triage-demo", run_id=rid)
        assert res.status == "success", res.errors
        ledgers.append(lp)

    # Switch workflow to automatic and pass the 2 verified shadow ledgers -> allowed!
    wf_auto = _sample_pick_workflow(mode="automatic", threshold=0.90, shadow_floor=0.95, min_shadow_samples=2)
    (org_root / "workflows" / "triage-demo.yaml").write_text(json.dumps(wf_auto))
    auto_host = it.ScriptedHost(steps={"classify": lambda req: it.StepOutcome(
        exit_code=0, output={"event": {"type": "org.agent-result", "data": {
            "run": "run-auto-01", "task": req.key, "role": req.role, "result": "bug"}},
            "evidence": [], "cost": {"usd": 0.0, "seconds": 0.0},
            "logprobs": {"content": [{"token": "bug", "logprob": -0.01,
                                      "top_logprobs": [{"token": "bug", "logprob": -0.01}]}]}}
    )})
    r_auto = rt.OrgRuntime(org_root, ledger_path=tmp_path / "auto.jsonl", ledger_key=LEDGER_KEY, ring=ring,
                           host=auto_host, snapshots=rt.UNENFORCED, frozen=rt.NO_OUTSIDE,
                           allow_run_id=True, shadow_ledgers=ledgers)
    res_auto = r_auto.run("triage-demo", run_id="run-auto-01")
    assert res_auto.status == "success", res_auto.errors
    assert res_auto.output["answering_layer"] == "primary"

    # Passing only 1 shadow ledger fails min_shadow_samples=2
    r_short = rt.OrgRuntime(org_root, ledger_path=tmp_path / "auto2.jsonl", ledger_key=LEDGER_KEY, ring=ring,
                            host=auto_host, snapshots=rt.UNENFORCED, frozen=rt.NO_OUTSIDE,
                            allow_run_id=True, shadow_ledgers=ledgers[:1])
    res_short = r_short.run("triage-demo", run_id="run-auto-02")
    assert res_short.status == "refused" and any("sample" in e.lower() for e in res_short.errors), res_short.errors


def test_review_regressions_nan_fallback_tools_human_shadow_and_brief_traversal(tmp_path):
    # Finding #1: NaN/Inf in check_change._num returns False and unloadable NaN workflow fails closed as FROZEN
    assert cc._num(float("nan")) is False and cc._num(float("inf")) is False
    base_wf = _sample_pick_workflow(mode="shadow", threshold=0.90)
    base_files = {
        "manifest.json": json.dumps(_mini_manifest()).encode(),
        "metrics.json": json.dumps(_mini_catalog()).encode(),
        "workflows/triage-demo.yaml": json.dumps(base_wf).encode(),
    }
    nan_files = dict(base_files)
    nan_files["workflows/triage-demo.yaml"] = json.dumps(base_wf).replace("0.9", "NaN").encode()
    entries, refused = cc.check_change(base_files, nan_files, {"free", "ordinary", "protected"})
    assert refused and any(r == cc.FROZEN for _, _, _, r in entries), entries

    # Finding #3: human-floor-only shadow run with no human_handler sets outcome=None and agreed=None (not True!)
    cascade = _import_cascade()
    rec_sh = cascade.run_pick_cascade(
        "classify",
        {"choices": ["bug", "other"], "exit": "other", "threshold": 0.9, "criteria_version": "1.0.0",
         "mode": "shadow", "fallback": {"human_floor": "owner"}},
        "m1",
        primary_runner=lambda _m, _cm, _s: ("other", 0.95, {"bug": 0.05, "other": 0.95}, "logprobs"),
    )
    assert rec_sh["outcome"] is None and rec_sh["needs_human"] is True and rec_sh["agreed"] is None

    # Finding #4: fallback role executes with its OWN stack tools/workdir, not the primary role's
    wt_pm = tmp_path / "wt-pm"
    wt_lead = tmp_path / "wt-lead"
    wt_pm.mkdir()
    wt_lead.mkdir()
    wf = _sample_pick_workflow(mode="automatic", threshold=0.90)
    seen = {}

    def step_fn(req):
        seen[req.role] = (list(req.tools), req.workdir)
        if req.role == "pm":
            return it.StepOutcome(exit_code=0, output={
                "event": {"type": "org.agent-result", "data": {"run": RID, "task": req.key, "role": "pm", "result": "other"}},
                "evidence": [], "cost": {"usd": 0.0, "seconds": 0.0},
            })
        return it.StepOutcome(exit_code=0, output={
            "event": {"type": "org.agent-result", "data": {"run": RID, "task": req.key, "role": "lead", "result": "bug"}},
            "evidence": [], "cost": {"usd": 0.0, "seconds": 0.0},
            "logprobs": {"content": [{"token": "bug", "logprob": -0.02, "top_logprobs": [{"token": "bug", "logprob": -0.02}]}]},
        })

    stack = {
        "bin-env": {"triage-demo": {"WT_PM": str(wt_pm), "WT_LEAD": str(wt_lead)}},
        "roles": {"triage-demo": {
            "pm": {"tools": ["Read"], "workdir": "WT_PM"},
            "lead": {"tools": ["Read", "Grep", "Glob"], "workdir": "WT_LEAD"},
        }},
    }
    res = it.Interpreter({"triage-demo": wf}, it.ScriptedHost(steps={"classify": step_fn}), stack=stack).run(
        "triage-demo", run_id=RID
    )
    assert res.status == "success", res.errors
    assert seen["pm"] == (["Read"], str(wt_pm))
    assert seen["lead"] == (["Read", "Grep", "Glob"], str(wt_lead))

    # Finding #5: path traversal brief outside briefs/ is refused by OrgRuntime without reading outside root
    outside = tmp_path / "forged.md"
    outside.write_text("<!-- criteria_version: 1.0.0 -->\nforged\n")
    org_root = tmp_path / "org2"
    (org_root / "workflows").mkdir(parents=True)
    (org_root / "briefs").mkdir()
    (org_root / "checks").mkdir()
    (org_root / "collectors").mkdir()
    (org_root / "checks" / "handoff-has-no-open-items.py").write_text("import sys; sys.exit(0)\n")
    (org_root / "collectors" / "escalations.py").write_text("import sys; sys.exit(3)\n")
    (org_root / "metrics.json").write_text(json.dumps(_mini_catalog()))
    (org_root / "manifest.json").write_text(json.dumps(_mini_manifest()))
    _write_lock(org_root)
    bad_wf = _sample_pick_workflow(mode="shadow")
    bad_wf["do"][0]["classify"]["metadata"]["org"]["brief"] = str(outside)
    (org_root / "workflows" / "triage-demo.yaml").write_text(json.dumps(bad_wf))
    r_trav = rt.OrgRuntime(org_root, ledger_path=tmp_path / "trav.jsonl", ledger_key=LEDGER_KEY,
                           ring=rt.KeyRing({}), host=it.ScriptedHost(), snapshots=rt.UNENFORCED,
                           frozen=rt.NO_OUTSIDE, allow_run_id=True)
    res_trav = r_trav.run("triage-demo", run_id="run-trav-01")
    assert res_trav.status == "refused" and any("briefs/*.md" in e for e in res_trav.errors), res_trav.errors
