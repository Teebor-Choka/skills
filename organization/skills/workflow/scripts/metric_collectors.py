"""Metric collectors: a registry keyed by the catalog's `reads` sources (spec update 13, P62 to P64).

A collector serves one source name, for example `run-ledger` or `session-record`. It turns that source's bytes into
data once (`parse`) and computes the metrics it knows (`metrics`: name -> fn(data, key)). `data` maps every source
the metric reads to its parsed form; `key` is the task key for a per-node row, None for a run or turn row.

A metric gets exactly one result, never a silent skip and never a zero by accident:
  {"value": n}    a finite JSON number;
  {"reason": s}   no value: `no collector for <source>` (the first source in `reads` with no collector),
                  `no input for <source>` (the source has a collector but no bytes at this point),
                  `no collector computes <metric>`, or a collector's own NoValue reason;
  {"error": s}    the collector raised or returned no finite number; the run goes on.

Collectors are pure: bytes in, numbers out. No clock, file, environment, network or randomness. Times come from the
interpreter's virtual `t` in the ledger.
"""
import json
import math
import os
import re
import sys
from typing import Callable, Mapping, Protocol

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import session_export  # noqa: E402

RUN_LEDGER = "run-ledger"
SESSION_RECORD = "session-record"


class NoValue(Exception):
    """The metric has no value at this point; the message is the recorded reason."""


class Collector(Protocol):
    source: str
    metrics: Mapping[str, Callable[[dict, "str | None"], float]]

    def parse(self, data: bytes) -> object: ...


def _finite(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _err(e):
    # No object address (`at 0x...`) and a fixed cap, so an error row is the same bytes in every process.
    text = re.sub(r" at 0x[0-9a-fA-F]+", "", f"{type(e).__name__}: {e}")
    return {"error": text[:300]}


_CAUGHT = (Exception, SystemExit)  # a collector that calls exit is an error row; a real kill still ends the run


class Registry:
    """Collectors by source name. One collector per source."""

    def __init__(self, collectors=()):
        self._by = {}
        for c in collectors:
            if c.source in self._by:
                raise ValueError(f"two collectors for source {c.source}")
            self._by[c.source] = c

    def sources(self):
        return list(self._by)

    def compute(self, metric, entry, inputs, key=None, _parsed=None):
        parsed = {} if _parsed is None else _parsed
        reads = list(entry.get("reads") or [])
        for s in reads:
            if s not in self._by:
                return {"reason": f"no collector for {s}"}
        for s in reads:
            if s not in inputs:
                return {"reason": f"no input for {s}"}
        fn = next((self._by[s].metrics[metric] for s in reads if metric in self._by[s].metrics), None)
        if fn is None:
            compute_decl = (entry.get("extra") or {}).get("compute")
            if compute_decl and isinstance(compute_decl, dict):
                for s in reads:
                    coll = self._by[s]
                    if hasattr(coll, "declarative"):
                        fn = coll.declarative(metric, compute_decl)
                        if fn is not None:
                            break
        if fn is None:
            return {"reason": f"no collector computes {metric}"}
        data = {}
        for s in reads:
            if s not in parsed:
                try:
                    parsed[s] = ("ok", self._by[s].parse(inputs[s]))
                except NoValue as e:
                    parsed[s] = ("stop", {"reason": str(e)})
                except _CAUGHT as e:  # a bad source is an error row for each metric that reads it
                    parsed[s] = ("stop", _err(e))
            state, v = parsed[s]
            if state == "stop":
                return dict(v)
            data[s] = v
        try:
            v = fn(data, key)
            if not _finite(v):
                return {"error": f"collector returned no finite number ({type(v).__name__})"}
        except NoValue as e:
            return {"reason": str(e)}
        except _CAUGHT as e:  # never abort the run over a metric (OverflowError from a huge int included)
            return _err(e)
        return {"value": v}


def collect(catalog, registry, inputs, key=None):
    """Every catalog metric, in name order. Each source is parsed once."""
    parsed = {}
    return {m: registry.compute(m, catalog[m], inputs, key, parsed) for m in sorted(catalog)}


# ---------------------------------------------------------------- run-ledger


def _last(key):
    return re.sub(r"#[0-9]+$", "", re.split(r"[>/]", key)[-1]) if isinstance(key, str) else None


class LedgerView:
    """The ledger's entries in order. Parsing only: the runtime has verified the chain before it hands bytes over."""

    def __init__(self, data):
        self.entries = []
        for n, line in enumerate(data.split(b"\n"), 1):
            if not line.strip():
                continue
            e = json.loads(line.decode("utf-8"))
            if not isinstance(e, dict) or not isinstance(e.get("body"), (dict, list, str, int, float, type(None))):
                raise ValueError(f"line {n} is not a ledger entry")
            self.entries.append((e.get("kind"), e.get("body")))

    def logs(self, kind=None):
        return [b for k, b in self.entries if k == "log" and isinstance(b, dict) and (kind is None or b.get("kind") == kind)]

    def accepts(self, key):
        return [b for b in self.logs("accept") if b.get("key") == key]

    def nodes(self, metric):
        """Keys the runtime wrote a per-node row for: the nodes of this run that carry the metric."""
        out = []
        for k, b in self.entries:
            if k == "metric" and isinstance(b, dict) and b.get("metric") == metric and b.get("key") not in out:
                out.append(b.get("key"))
        return out

    def start_t(self):
        s = self.logs("run-start")
        return s[0]["t"] if s else 0.0

    def decided(self):
        """(key, start t, accept t) of every gate execution that consumed a signed decision.

        An owner-judged rubric item also records a decision id under its task's key; its execution logs a `rubric`
        item, so it is left out: it is a judged step, not a gate."""
        start, pending, out = {}, {}, []
        for k, b in self.entries:
            if not isinstance(b, dict):
                continue
            if k == "log" and b.get("kind") == "task-start":
                start[b.get("key")] = b["t"]
            elif k == "decision-id" and b.get("key") in start:
                pending[b["key"]] = start[b["key"]]
            elif k == "log" and b.get("kind") == "item" and b.get("item") == "rubric":
                pending.pop(b.get("key"), None)
            elif k == "log" and b.get("kind") == "accept" and b.get("key") in pending:
                out.append((b["key"], pending.pop(b["key"]), b["t"]))
        return out

    def costs(self):
        out = []
        for k, b in self.entries:
            if k != "host" or not isinstance(b, dict):
                continue
            call = b.get("call")
            res = b.get("result") or {}
            if call == "step":
                o = res.get("output")
                if isinstance(o, dict) and isinstance(o.get("cost"), dict):
                    out.append(o["cost"])
            elif call == "judge":
                if isinstance(res, dict) and isinstance(res.get("cost"), dict):
                    out.append(res["cost"])
        return out


def _rounds(view, key):
    # Keys repeat across loop rounds, and an outer loop may rerun a node that passed: every executed round counts.
    return sum(1 for b in view.accepts(key) if b.get("status") != "cancelled")


def _first_pass_hours(view, key):
    t = next((b["t"] for b in view.accepts(key) if b.get("status") == "pass"), None)
    return None if t is None else (t - view.start_t()) / 3600


def _nodes_or_reason(view, metric):
    nodes = view.nodes(metric)
    if not nodes:
        raise NoValue(f"no node of this run carries {metric}")
    return nodes


def escalations(d, key):
    # "Escalations taken in the run". The event carries the raise task's key and no raise task names the metric,
    # so a node row also reports the run's count so far.
    return len(d[RUN_LEDGER].logs("escalation"))


def failed_accepts(task=None):
    def fn(d, key):
        return sum(
            1 for b in d[RUN_LEDGER].logs("accept")
            if b.get("status") == "fail" and (b.get("key") == key if key is not None else (task is None or _last(b.get("key")) == task))
        )
    return fn


def rounds_until_pass(metric, task=None):
    def fn(d, key):
        v = d[RUN_LEDGER]
        if key is not None:
            return _rounds(v, key)
        nodes = _nodes_or_reason(v, metric)
        if task is not None:
            nodes = [k for k in nodes if _last(k) == task]
            if not nodes:
                raise NoValue(f"no {task} node carries {metric} in this run")
        return max(_rounds(v, k) for k in nodes)
    return fn


def hours_to_pass(metric, target):
    """Per node: run start to that node's first pass. The run: to the first pass of the node named `target`."""
    def fn(d, key):
        v = d[RUN_LEDGER]
        keys = [key] if key is not None else [k for k in v.nodes(metric) if _last(k) == target]
        hours = [h for h in (_first_pass_hours(v, k) for k in keys) if h is not None]
        if not hours:
            raise NoValue(f"no passing {key or target} node carries {metric} in this run")
        return min(hours)
    return fn


def decision_latency(d, key):
    lat = [(a - s) / 3600 for k, s, a in d[RUN_LEDGER].decided() if key is None or k == key]
    if not lat:
        raise NoValue("no signed decision in this run")
    return lat[-1] if key is not None else sum(lat) / len(lat)


def run_duration(d, key):
    logs = d[RUN_LEDGER].logs()
    if not logs:
        raise NoValue("no event in the ledger")
    end = next((b["t"] for b in logs if b.get("kind") == "run-end"), logs[-1]["t"])
    return end - d[RUN_LEDGER].start_t()


def model_calls(d, key):
    return len(d[RUN_LEDGER].costs())


def model_cost(d, key):
    return sum(c["usd"] for c in d[RUN_LEDGER].costs() if _finite(c.get("usd")))


def model_tokens(d, key):
    counts = [v for c in d[RUN_LEDGER].costs() for k, v in sorted(c.items()) if k.endswith("_tokens") and _finite(v)]
    if not counts:
        raise NoValue("no step reported a token count")
    return sum(counts)


def task_reruns(d, key):
    seen = {}
    for b in d[RUN_LEDGER].logs("task-start"):
        seen[b.get("key")] = seen.get(b.get("key"), 0) + 1
    return sum(n - 1 for n in seen.values())


def skipped_tasks(d, key):
    return len(d[RUN_LEDGER].logs("task-skip"))


def failed_items(kind):
    def fn(d, key):
        return sum(1 for b in d[RUN_LEDGER].logs("item") if b.get("item") == kind and b.get("result") == "fail")
    return fn


def gate_wait(d, key):
    v = d[RUN_LEDGER]
    decided = v.decided()
    total = sum(a - s for _, s, a in decided)
    listens = {b.get("key") for b in v.logs("until")} - {k for k, _, _ in decided}
    start = {}
    for b in v.logs():
        if b.get("key") not in listens:
            continue
        if b.get("kind") == "task-start":
            start[b["key"]] = b["t"]
        elif b.get("kind") == "accept" and b["key"] in start:
            total += b["t"] - start.pop(b["key"])
    return total


class RunLedgerCollector:
    source = RUN_LEDGER
    metrics = {
        "escalations": escalations,
        "decision-latency": decision_latency,
        "run-duration": run_duration,
        "model-calls": model_calls,
        "model-cost": model_cost,
        "model-tokens": model_tokens,
        "task-reruns": task_reruns,
        "skipped-tasks": skipped_tasks,
        "check-failures": failed_items("check"),
        "judge-failures": failed_items("rubric"),
        "gate-wait": gate_wait,
    }

    def declarative(self, metric, compute):
        kind = compute.get("kind")
        if kind == "hours-to-pass":
            return hours_to_pass(metric, compute["target"])
        if kind == "rounds-until-pass":
            return rounds_until_pass(metric, compute.get("task"))
        if kind == "failed-accepts":
            return failed_accepts(compute.get("task"))
        return None

    def parse(self, data):
        return LedgerView(data)


# ---------------------------------------------------------------- session-record (U11)


def _records(kind, pred=lambda r: True):
    def fn(d, key):
        return sum(1 for r in d[SESSION_RECORD] if r["kind"] == kind and pred(r))
    return fn


class SessionRecordCollector:
    """The U11 record, one JSON object per line, checked with the exporter's own validator. Schema 1 has no token
    counts: tokens come from the run ledger's agent-run costs (model-tokens)."""

    source = SESSION_RECORD
    metrics = {
        "session-tool-calls": _records("tool_call"),
        "session-tool-errors": _records("tool_result", lambda r: r["is_error"]),
        "session-compactions": _records("compaction"),
    }

    def parse(self, data):
        out = []
        for n, line in enumerate(data.split(b"\n"), 1):
            if not line.strip():
                continue
            try:
                r = session_export._loads(line.decode("utf-8"))
                session_export.validate_record(r)
            except (ValueError, UnicodeDecodeError) as e:
                raise ValueError(f"session record line {n}: {e}") from None
            out.append(r)
        return out


def default_registry():
    return Registry([RunLedgerCollector(), SessionRecordCollector()])


def catalog_extra_validator(path, extra, context=None):
    errs = []
    if not isinstance(extra, dict):
        return [f"{path}: must be a mapping"]
    for k in extra:
        if k != "compute":
            errs.append(f"{path}: unknown key '{k}' (only 'compute' is allowed)")
    if "compute" in extra:
        compute = extra["compute"]
        cpath = f"{path}.compute"
        if not isinstance(compute, dict):
            errs.append(f"{cpath}: must be a mapping")
            return errs
        if "kind" not in compute:
            errs.append(f"{cpath}: missing required field 'kind'")
        elif compute["kind"] not in ("hours-to-pass", "rounds-until-pass", "failed-accepts"):
            errs.append(f"{cpath}.kind: '{compute['kind']}' is not a valid compute kind (must be one of: hours-to-pass, rounds-until-pass, failed-accepts)")
        else:
            kind = compute["kind"]
            if kind == "hours-to-pass":
                for k in compute:
                    if k not in ("kind", "target"):
                        errs.append(f"{cpath}: unknown key '{k}'")
                if "target" not in compute:
                    errs.append(f"{cpath}.target: missing required field 'target'")
                elif not (isinstance(compute["target"], str) and compute["target"].strip()):
                    errs.append(f"{cpath}.target: must be a non-empty string")
            elif kind == "rounds-until-pass":
                for k in compute:
                    if k not in ("kind", "task"):
                        errs.append(f"{cpath}: unknown key '{k}'")
                if "task" in compute and not (isinstance(compute["task"], str) and compute["task"].strip()):
                    errs.append(f"{cpath}.task: must be a non-empty string")
            elif kind == "failed-accepts":
                for k in compute:
                    if k not in ("kind", "task"):
                        errs.append(f"{cpath}: unknown key '{k}'")
                if "task" in compute and not (isinstance(compute["task"], str) and compute["task"].strip()):
                    errs.append(f"{cpath}.task: must be a non-empty string")
    return errs

