"""Decision cascade runtime, calibrated confidence, shadow-band promotion gate, and labeled-set evaluation.

Standard library only. Implements issue #120:
- Calibrated confidence from OpenAI-compat token logprobs over declared choices, or k-sample voting agreement.
  Never trusts self-reported LLM confidence; fails closed (confidence 0.0 -> escalates) when unavailable.
- Shadow rollout and per-band agreement verification: a `pick` task cannot be marked `automatic` unless
  verified shadow records for the exact (task, model, criteria_version) meet `min_shadow_samples` and
  `shadow_floor` across every populated band at or above `threshold`.
- Versioned criteria marker check and offline labeled-set evaluation.
"""
import json
import math
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import validate_org as vo  # noqa: E402

DEFAULT_SHADOW_FLOOR = 0.95
DEFAULT_MIN_SHADOW_SAMPLES = 20
DEFAULT_VOTE_SAMPLES = 3
DEFAULT_BANDS = ((0.0, 0.5), (0.5, 0.8), (0.8, 0.9), (0.9, 0.95), (0.95, 1.0))
_CRITERIA_COMMENT = re.compile(r"<!--\s*criteria_version:\s*([^\s>]+)\s*-->")
_CRITERIA_FM = re.compile(r"(?m)^criteria_version:\s*[\"']?([^\s\"']+)[\"']?\s*$")


def _finite_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _zero_dist(choices):
    return {c: 0.0 for c in choices}


def _match_choice_token(token, choices):
    """Map one token string to a unique declared choice, or None if ambiguous/unmatched."""
    if not isinstance(token, str):
        return None
    if token in choices:
        return token
    cleaned = token.strip().strip("\"'")
    if not cleaned:
        return None
    if cleaned in choices:
        return cleaned
    lower_hits = [c for c in choices if c.lower() == cleaned.lower()]
    if len(lower_hits) == 1:
        return lower_hits[0]
    return None


def _candidate_top_logprobs(logprobs_data):
    """Normalize either a raw list of {token, logprob} dicts or an OpenAI chat-completions logprobs object."""
    if isinstance(logprobs_data, list):
        return [logprobs_data]
    if isinstance(logprobs_data, dict):
        content = logprobs_data.get("content")
        if isinstance(content, list):
            positions = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                top = item.get("top_logprobs")
                if isinstance(top, list) and top:
                    positions.append(top)
                elif "token" in item and "logprob" in item:
                    positions.append([{"token": item["token"], "logprob": item["logprob"]}])
            return positions
    return []


def confidence_from_logprobs(choices, logprobs_data, exit_choice):
    """Compute true choice probability distribution and confidence from provider token logprobs.

    Preserves probability mass spent on non-matching tokens (never renormalizes away unrelated tokens),
    rejects non-finite or positive logprobs and distributions summing over 1.0, and fails closed to
    `(exit_choice, 0.0, zero_dist, 'logprobs-unavailable')` when logprobs are missing or malformed.
    """
    positions = _candidate_top_logprobs(logprobs_data)
    if not positions:
        return exit_choice, 0.0, _zero_dist(choices), "logprobs-unavailable"

    matched_probs = None
    unmatched_max = 0.0
    for entries in positions:
        seen_tokens = {}
        probs = {}
        total_top_prob = 0.0
        pos_unmatched_max = 0.0
        invalid = False
        for entry in entries:
            if not isinstance(entry, dict):
                invalid = True
                break
            tok = entry.get("token")
            lp = entry.get("logprob")
            if not isinstance(tok, str) or not _finite_num(lp) or lp > 1e-9:
                invalid = True
                break
            if tok in seen_tokens:
                continue
            p = min(math.exp(float(lp)), 1.0)
            seen_tokens[tok] = p
            total_top_prob += p
            choice = _match_choice_token(tok, choices)
            if choice is None:
                if p > pos_unmatched_max:
                    pos_unmatched_max = p
            else:
                probs[choice] = probs.get(choice, 0.0) + p
        if invalid or total_top_prob > 1.0 + 1e-6:
            return exit_choice, 0.0, _zero_dist(choices), "logprobs-unavailable"
        if probs:
            matched_probs = probs
            unmatched_max = pos_unmatched_max
            break

    if not matched_probs:
        return exit_choice, 0.0, _zero_dist(choices), "logprobs-unavailable"

    dist = {c: matched_probs.get(c, 0.0) for c in choices}
    best_prob = max(dist.values())
    if best_prob <= 0.0 or unmatched_max > best_prob:
        return exit_choice, 0.0, dist, "logprobs"
    winners = [c for c, p in dist.items() if abs(p - best_prob) <= 1e-12]
    if len(winners) != 1:
        return exit_choice, 0.0, dist, "logprobs"
    winner = winners[0]
    return winner, dist[winner], dist, "logprobs"


def extract_choice_text(raw, choices, exit_choice):
    """Parse a raw model result (string or JSON) into a declared choice, else `exit_choice`."""
    if isinstance(raw, dict):
        for key in ("choice", "label", "decision", "outcome"):
            if key in raw:
                hit = _match_choice_token(raw[key], choices)
                if hit is not None:
                    return hit
        return exit_choice
    if not isinstance(raw, str):
        return exit_choice
    text = raw.strip()
    hit = _match_choice_token(text, choices)
    if hit is not None:
        return hit
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return extract_choice_text(obj, choices, exit_choice)
    first_line = text.splitlines()[0].strip() if text else ""
    hit = _match_choice_token(first_line, choices)
    return hit if hit is not None else exit_choice


def confidence_from_votes(choices, samples, exit_choice):
    """Compute agreement distribution and confidence from k isolated samples.

    Invalid/unparseable outputs map to `exit_choice`. Ties fail closed to `(exit_choice, 0.0)`.
    """
    if not isinstance(samples, list) or not samples:
        return exit_choice, 0.0, _zero_dist(choices), "unavailable"
    counts = {c: 0 for c in choices}
    for sample in samples:
        parsed = extract_choice_text(sample, choices, exit_choice)
        counts[parsed] = counts.get(parsed, 0) + 1
    n = len(samples)
    dist = {c: counts[c] / n for c in choices}
    top_count = max(counts.values())
    winners = [c for c, cnt in counts.items() if cnt == top_count]
    if len(winners) != 1:
        return exit_choice, 0.0, dist, "vote"
    winner = winners[0]
    return winner, dist[winner], dist, "vote"


def run_pick_cascade(task_key, pick_cfg, primary_model, primary_runner, fallback_runner=None, human_handler=None):
    """Execute one `bucket: pick` task through the configured cascade and return its ledger record.

    `primary_runner(model, confidence_method, samples)` returns `(choice, confidence, distribution, method)`.
    `fallback_runner(role, model, brief, primary_summary)` returns `(choice, confidence, distribution, method)`.
    `human_handler(human_floor, summary)` is optional; when absent, human escalation returns a decision record
    with `answering_layer == "human"` and `human_floor` set so a downstream gate can resolve it.
    """
    choices = list(pick_cfg["choices"])
    exit_choice = pick_cfg["exit"]
    threshold = float(pick_cfg["threshold"])
    mode = pick_cfg["mode"]
    conf_method = pick_cfg.get("confidence", "logprobs")
    vote_samples = int(pick_cfg.get("samples", DEFAULT_VOTE_SAMPLES)) if conf_method == "vote" else 1
    criteria_version = pick_cfg["criteria_version"]
    fallback = pick_cfg["fallback"]

    p_choice, p_conf, p_dist, p_method = primary_runner(primary_model, conf_method, vote_samples)
    if p_choice not in choices:
        p_choice, p_conf = exit_choice, 0.0
    if not _finite_num(p_conf) or p_conf < 0.0 or p_conf > 1.0:
        p_choice, p_conf = exit_choice, 0.0

    record = {
        "task": task_key,
        "model": primary_model,
        "criteria_version": criteria_version,
        "mode": mode,
        "confidence_method": p_method,
        "distribution": p_dist,
        "confidence": p_conf,
        "threshold": threshold,
        "primary_choice": p_choice,
        "fallback_model": None,
        "fallback_choice": None,
        "human_floor": fallback.get("human_floor"),
        "answering_layer": None,
        "outcome": None,
    }

    primary_summary = {
        "task": task_key,
        "primary_model": primary_model,
        "primary_choice": p_choice,
        "primary_confidence": p_conf,
        "primary_distribution": p_dist,
    }

    def _run_fallback_chain():
        if "role" in fallback:
            if fallback_runner is None:
                raise RuntimeError(f"{task_key}: fallback.role is configured but no fallback runner was provided")
            fb_model = fallback["model"]
            fb_choice, fb_conf, fb_dist, fb_method = fallback_runner(
                fallback["role"], fb_model, fallback.get("brief"), primary_summary
            )
            if fb_choice not in choices:
                fb_choice, fb_conf = exit_choice, 0.0
            record["fallback_model"] = fb_model
            record["fallback_choice"] = fb_choice
            record["fallback_confidence"] = fb_conf
            record["fallback_distribution"] = fb_dist
            record["fallback_confidence_method"] = fb_method

            fb_thresh = fallback.get("threshold")
            needs_human = False
            if fb_thresh is not None:
                if (fb_choice == exit_choice or fb_method in ("logprobs-unavailable", "unavailable")
                        or not _finite_num(fb_conf) or fb_conf < float(fb_thresh)):
                    needs_human = True
            elif fb_choice == exit_choice and "human_floor" in fallback:
                needs_human = True

            if not needs_human:
                return "fallback", fb_choice, False

        # Human floor escalation
        human_role = fallback.get("human_floor")
        if human_handler is not None:
            outcome = human_handler(human_role, dict(record))
            return "human", outcome, False
        return "human", None, True

    if mode == "shadow":
        layer, outcome, needs_human = _run_fallback_chain()
        record["answering_layer"] = "shadow-baseline" if layer == "fallback" else layer
        record["outcome"] = outcome
        record["needs_human"] = needs_human
        record["agreed"] = None if needs_human or outcome is None else (p_choice == outcome)
        return record

    # Automatic mode
    can_auto = (
        p_method not in ("logprobs-unavailable", "unavailable")
        and p_choice != exit_choice
        and p_conf >= threshold
    )
    if can_auto:
        record["answering_layer"] = "primary"
        record["outcome"] = p_choice
        record["needs_human"] = False
        return record

    layer, outcome, needs_human = _run_fallback_chain()
    record["answering_layer"] = layer
    record["outcome"] = outcome
    record["needs_human"] = needs_human
    return record


# ---------------------------------------------------------------- shadow-band evaluation & promotion gate


def _band_label(lo, hi):
    return f"[{lo:.2f},{hi:.2f}{']' if hi >= 1.0 else ')'}"


def _in_band(conf, lo, hi):
    if hi >= 1.0:
        return lo <= conf <= 1.0
    return lo <= conf < hi


def extract_shadow_records(entries):
    """Extract `org.pick-decision` shadow records from verified `RunLedger` entries."""
    out = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") in ("log", "event") and isinstance(entry.get("body"), dict):
            body = entry["body"]
            if body.get("kind") == "org.pick-decision" and body.get("mode") == "shadow":
                out.append(body)
        elif entry.get("kind") == "org.pick-decision" and entry.get("mode") == "shadow":
            out.append(entry)
        elif entry.get("mode") == "shadow" and "task" in entry and "agreed" in entry:
            out.append(entry)
    return out


def evaluate_shadow_bands(records, task, model, criteria_version, threshold,
                          shadow_floor=DEFAULT_SHADOW_FLOOR, min_samples=DEFAULT_MIN_SHADOW_SAMPLES,
                          exit_choice=None, bands=None):
    """Evaluate empirical agreement per confidence band for one pinned `(task, model, criteria_version)`.

    A task is eligible for automatic execution at `threshold` ONLY when:
    1. Active shadow records (`confidence >= threshold` and non-exit) count is >= `min_samples`.
    2. Overall active agreement >= `shadow_floor`.
    3. Every populated confidence band overlapping `[threshold, 1.0]` has agreement >= `shadow_floor`.
    """
    band_defs = list(bands or DEFAULT_BANDS)
    matched = []
    for rec in records or ():
        if not isinstance(rec, dict):
            continue
        if rec.get("mode") != "shadow":
            continue
        if (rec.get("task") != task or rec.get("model") != model
                or rec.get("criteria_version") != criteria_version):
            continue
        conf = rec.get("confidence")
        agreed = rec.get("agreed")
        if not (_finite_num(conf) and 0.0 <= conf <= 1.0 and isinstance(agreed, bool)):
            continue
        matched.append(rec)

    active = [
        r for r in matched
        if r["confidence"] >= threshold and (exit_choice is None or r.get("primary_choice") != exit_choice)
    ]

    band_stats = {}
    failing_bands = []
    for lo, hi in band_defs:
        label = _band_label(lo, hi)
        in_b = [r for r in active if _in_band(r["confidence"], lo, hi)]
        n = len(in_b)
        agreed_n = sum(1 for r in in_b if r["agreed"])
        agr = (agreed_n / n) if n else None
        overlaps_active = hi > threshold or (hi >= 1.0 and threshold >= lo)
        ok = (agr is not None and agr >= shadow_floor) if n else None
        band_stats[label] = {"n": n, "agreed": agreed_n, "agreement": agr, "meets_floor": ok}
        if overlaps_active and n > 0 and agr < shadow_floor:
            failing_bands.append((label, n, agr))

    active_n = len(active)
    active_agreed = sum(1 for r in active if r["agreed"])
    active_agreement = (active_agreed / active_n) if active_n else 0.0

    reasons = []
    if active_n < min_samples:
        reasons.append(f"shadow sample count {active_n} is below minimum {min_samples}")
    if active_n > 0 and active_agreement < shadow_floor:
        reasons.append(f"shadow agreement {active_agreement:.4f} is below floor {shadow_floor:.4f}")
    for label, n, agr in failing_bands:
        reasons.append(f"confidence band {label} agreement {agr:.4f} (n={n}) is below floor {shadow_floor:.4f}")

    return {
        "task": task,
        "model": model,
        "criteria_version": criteria_version,
        "threshold": threshold,
        "shadow_floor": shadow_floor,
        "min_samples": min_samples,
        "total_matched": len(matched),
        "active_samples": active_n,
        "active_agreement": active_agreement,
        "bands": band_stats,
        "eligible_for_automatic": not reasons,
        "reasons": reasons,
    }


def verify_automatic_promotion(doc, shadow_records):
    """Refuse any `bucket: pick` task marked `mode: automatic` whose shadow evidence fails its floor."""
    if not isinstance(doc, dict) or not isinstance(doc.get("do"), list):
        return []
    nodes, walk_errs = [], []
    try:
        vo._walk(doc["do"], "", 1, walk_errs, nodes, None)
    except vo._TooManyTasks:
        return []
    records = extract_shadow_records(shadow_records)
    errs = []
    for n in nodes:
        org = vo._org(n["task"])
        if org.get("bucket") != "pick":
            continue
        pk = org.get("pick")
        if not isinstance(pk, dict) or pk.get("mode") != "automatic":
            continue
        model = org.get("model")
        cv = pk.get("criteria_version")
        threshold = pk.get("threshold")
        if not (isinstance(model, str) and isinstance(cv, str) and _finite_num(threshold)):
            continue
        floor = pk.get("shadow_floor", DEFAULT_SHADOW_FLOOR)
        min_n = pk.get("min_shadow_samples", DEFAULT_MIN_SHADOW_SAMPLES)
        report = evaluate_shadow_bands(
            records, n["path"], model, cv, float(threshold),
            shadow_floor=float(floor), min_samples=int(min_n), exit_choice=pk.get("exit"),
        )
        if not report["eligible_for_automatic"]:
            detail = "; ".join(report["reasons"])
            errs.append(f"{n['path']}: pick mode 'automatic' refused: {detail}")
    return errs


# ---------------------------------------------------------------- versioned criteria & labeled set


def verify_criteria_version_text(label, text, expected_version):
    """Verify that criteria markdown text declares `criteria_version` matching `expected_version`."""
    m = _CRITERIA_COMMENT.search(text) or _CRITERIA_FM.search(text)
    if not m:
        return [f"{label}: missing criteria_version marker (expected {expected_version})"]
    found = m.group(1).strip()
    if found != expected_version:
        return [f"{label}: criteria_version is {found!r}, workflow declares {expected_version!r}"]
    return []


def verify_criteria_version(brief_path, expected_version):
    """Verify that a pick brief/criteria markdown file declares `criteria_version` matching `expected_version`."""
    p = Path(brief_path)
    if not p.is_file():
        return [f"{brief_path}: criteria brief file not found"]
    return verify_criteria_version_text(str(brief_path), p.read_text(encoding="utf-8"), expected_version)


def evaluate_labeled_set(cases, runner, expected_version, min_accuracy=0.90):
    """Run a labeled test set against a classifier runner for a specific `criteria_version`."""
    if not isinstance(cases, list) or not cases:
        return {"passed": False, "n": 0, "correct": 0, "accuracy": 0.0, "reason": "labeled set is empty"}
    for i, case in enumerate(cases):
        if not isinstance(case, dict) or "input" not in case or "expected" not in case:
            return {"passed": False, "n": len(cases), "correct": 0, "accuracy": 0.0,
                    "reason": f"case {i} missing input or expected"}
        if case.get("criteria_version") != expected_version:
            return {"passed": False, "n": len(cases), "correct": 0, "accuracy": 0.0,
                    "reason": f"case {case.get('id', i)} criteria_version {case.get('criteria_version')!r} "
                              f"differs from expected {expected_version!r}"}
    correct = 0
    mismatches = []
    for case in cases:
        got = runner(case["input"])
        if got == case["expected"]:
            correct += 1
        else:
            mismatches.append({"id": case.get("id"), "expected": case["expected"], "got": got})
    acc = correct / len(cases)
    passed = acc >= min_accuracy
    return {
        "passed": passed,
        "n": len(cases),
        "correct": correct,
        "accuracy": acc,
        "min_accuracy": min_accuracy,
        "mismatches": mismatches,
        "reason": "" if passed else f"accuracy {acc:.4f} is below minimum {min_accuracy:.4f}",
    }
