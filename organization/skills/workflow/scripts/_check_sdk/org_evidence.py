"""Shared helper for check scripts (spec 6.1, evidence file of update 6).

The runtime runs `checks/<name>.py <full task key>` with ORG_EVIDENCE, ORG_KEY and ORG_RUN set (and
ORG_ALLOWED_RUNGS for the rung check). The evidence file is
`{"run", "key", "output", "steps", "outputs", "decisions", "change", "calls", "accepted", "start"}`; see README.md
for what each check reads. A model step's entry holds the agent-run outcome; `out()` and `claim()` give the model's
own JSON object from it, `fact()` never unwraps.

Exit 0 pass, 1 fail (reasons on stderr), 2 evidence missing, unreadable, or for another key or run.
"""
import json
import os
import sys


def die(code, msg):
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def is_int(v):
    return type(v) is int and v >= 0


def is_str(v):
    return isinstance(v, str) and bool(v.strip())


def _entry(e, label):
    if not (isinstance(e, dict) and type(e.get("exit")) is int and isinstance(e.get("stdout"), str)):
        die(2, f"{label} must be an entry with an integer exit and a string stdout")
    return e


def _json(e, label):
    try:
        data = json.loads(_entry(e, label)["stdout"])
    except ValueError as err:
        die(2, f"stdout of {label} is not JSON: {err}")
    if not isinstance(data, dict):
        die(2, f"stdout of {label} must be a JSON object")
    return data


def _model_result(data, label):
    """The model's own JSON object when `data` is an agent-run outcome `{event, evidence, cost}` (what a model step
    prints, with the model's answer as text in `event.data.result`); any other object as it is. Unwrapped once, and
    only the result text is taken: nothing in it can stand in for a field of the outcome or of the evidence."""
    event = data.get("event")
    if not (set(data) == {"event", "evidence", "cost"} and isinstance(event, dict)
            and event.get("type") == "org.agent-result"):
        return data
    d = event.get("data")
    text = d.get("result") if isinstance(d, dict) else None
    if not isinstance(text, str):
        die(1, f"{label} is an agent-run outcome with no result text")
    try:
        result = json.loads(text)
    except ValueError as err:
        die(1, f"the model's result in {label} is not JSON: {err}")
    if not isinstance(result, dict):
        die(1, f"the model's result in {label} must be a JSON object")
    return result


def _find(table, rel, what):
    """Entry for a relative key. A task inside a loop has a path (`spec-cycle/spec`); a check names the task
    by its own name (`spec`), so fall back to the one key that ends in it. Two matches are an error."""
    if rel in table:
        return table[rel]
    hits = [k for k in table if k.rsplit("/", 1)[-1] == rel]
    if len(hits) > 1:
        die(2, f"evidence has several {what} entries for '{rel}': {', '.join(sorted(hits))}")
    if not hits:
        die(2, f"evidence has no {what} entry for '{rel}'")
    return table[hits[0]]


class Evidence:
    def __init__(self, raw):
        self.raw = raw
        self.run = raw["run"]
        self.key = raw["key"]
        self.output = _entry(raw.get("output"), "output")

    def _part(self, name):
        part = self.raw.get(name)
        if not isinstance(part, dict):
            die(2, f"evidence has no map '{name}'")
        return part

    def out(self):
        """The checked task's own output, parsed. A claim when the task is a model step (the model's own JSON
        object, taken from the agent-run outcome), a fact when code."""
        return _model_result(self.outcome(), "output")

    def outcome(self):
        """The checked task's own stdout as printed, parsed: for a model step the agent-run outcome itself."""
        return _json(self.output, "output")

    def claim(self, rel):
        """The output of an earlier task: a claim to validate, never trusted. For a model step, the model's own
        JSON object."""
        label = f"outputs['{rel}']"
        return _model_result(_json(_find(self._part("outputs"), rel, "outputs"), label), label)

    def fact(self, rel):
        """The result of an earlier by: code step."""
        return _json(_find(self._part("steps"), rel, "steps"), f"steps['{rel}']")

    def decision(self, rel):
        found = _find(self._part("decisions"), rel, "decisions")
        if not isinstance(found, dict):
            die(2, f"decision '{rel}' must be a map")
        return found

    def change(self):
        c = self._part("change")
        if not (is_str(c.get("head")) and is_str(c.get("worktree"))):
            die(2, "change needs a head and a worktree")
        return c

    def accepted(self, rel):
        """Whether an earlier task passed its acceptance (runtime-built), by relative key."""
        return _find(self._part("accepted"), rel, "accepted")

    def calls(self):
        """The runtime's record of every agent-run step so far: `{key, role, model, isolated, head}` each."""
        calls = self.raw.get("calls")
        if not (isinstance(calls, list) and all(isinstance(c, dict) and is_str(c.get("key")) for c in calls)):
            die(2, "evidence has no list 'calls' of entries with a key")
        return calls


def run(check, parse_output=True):
    """Load and bind the evidence, call check(Evidence) -> list of problems, and exit."""
    if len(sys.argv) != 2:
        die(2, "usage: <check>.py <full task key>")
    key = sys.argv[1]
    path, org_key, org_run = (os.environ.get(n) for n in ("ORG_EVIDENCE", "ORG_KEY", "ORG_RUN"))
    if not (path and org_key and org_run):
        die(2, "ORG_EVIDENCE, ORG_KEY and ORG_RUN must be set")
    if key != org_key:
        die(2, f"argv key {key!r} differs from ORG_KEY {org_key!r}")
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        die(2, f"cannot read evidence {path}: {e}")
    if not isinstance(raw, dict):
        die(2, "evidence must be a JSON object")
    if raw.get("key") != org_key:
        die(2, f"evidence key {raw.get('key')!r} differs from ORG_KEY {org_key!r}")
    if raw.get("run") != org_run:
        die(2, f"evidence run {raw.get('run')!r} differs from ORG_RUN {org_run!r}")
    ev = Evidence(raw)
    if ev.output["exit"] != 0:
        die(1, f"the checked task ended with exit {ev.output['exit']}")
    if parse_output:
        ev.out()  # exit 2 now when the output is not a JSON object
    try:
        problems = check(ev)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as e:
        problems = [f"evidence has the wrong shape: {e!r}"]
    for p in problems:
        sys.stderr.write(p + "\n")
    sys.exit(1 if problems else 0)


def assertion_failures(runs, expected=None):
    """Problems unless every recorded run failed on an assertion, and there is at least one run."""
    if not isinstance(runs, list) or not runs:
        return ["no test run recorded"]
    problems = []
    for r in runs:
        if not (isinstance(r, dict) and is_str(r.get("test")) and is_str(r.get("outcome"))):
            return ["each run needs a test id and an outcome"]
        if r["outcome"] != "assertion":
            problems.append(f"{r['test']}: red run ended with '{r['outcome']}', not an assertion failure")
    if expected is not None:
        if not (isinstance(expected, list) and expected and all(is_str(t) for t in expected)):
            return ["no claimed acceptance tests to compare the run with"]
        seen = {r["test"] for r in runs}
        problems += [f"claimed test {t} is absent from the run" for t in expected if t not in seen]
    return problems


def green_problems(data):
    suite = data["suite"]
    if not (isinstance(suite, dict) and is_int(suite.get("passed")) and is_int(suite.get("failed"))):
        return ["suite needs integer counts passed and failed"]
    edited = data["tests_edited"]
    if not (isinstance(edited, list) and all(isinstance(p, str) for p in edited)):
        return ["tests_edited must be a list of paths"]
    problems = []
    if suite["failed"] != 0:
        problems.append(f"{suite['failed']} test(s) fail")
    if suite["passed"] <= 0:
        problems.append("no test passed; an empty suite is not green")
    if "skipped" in suite:
        if not is_int(suite["skipped"]):
            problems.append("suite skipped count must be a non-negative integer")
        elif suite["skipped"] != 0:
            problems.append(f"{suite['skipped']} test(s) skipped")
    if "unparsed" in suite:
        if not is_int(suite["unparsed"]):
            problems.append("suite unparsed count must be a non-negative integer")
        elif suite["unparsed"] != 0:
            problems.append(f"{suite['unparsed']} unparsed test runner output(s)")
    problems += [f"test file edited: {p}" for p in edited]
    oows = data.get("out_of_write_set")
    if oows is not None:
        if not (isinstance(oows, list) and all(isinstance(p, str) for p in oows)):
            problems.append("out_of_write_set must be a list of paths")
        else:
            problems += [f"file edited outside write-set: {p}" for p in oows]
    return problems


PLAN_ACTIONS = {"create", "update", "delete", "replace", "no-op"}


def plan_problems(plan):
    """Problems unless `plan` is a plan-mode resource list (the neutral format the `devops-evidence plan` program
    emits): mode "plan", a hash, nothing applied, unique addresses, at least one real change."""
    problems = []
    if plan["mode"] != "plan":
        problems.append(f"plan mode is {plan['mode']!r}, not 'plan'")
    if not is_str(plan["plan_hash"]):
        problems.append("plan_hash must be a non-empty string")
    if plan["applied"] != 0 or not is_int(plan["applied"]):
        problems.append(f"the plan step applied {plan['applied']!r} change(s); a plan applies none")
    res = plan["resources"]
    if not (isinstance(res, list) and res):
        return problems + ["the plan lists no resources"]
    seen = set()
    for r in res:
        if not (isinstance(r, dict) and is_str(r.get("address")) and r.get("action") in PLAN_ACTIONS):
            return problems + [f"each resource needs an address and an action in {sorted(PLAN_ACTIONS)}"]
        if r["address"] in seen:
            problems.append(f"resource {r['address']} is listed twice")
        seen.add(r["address"])
    if not planned_changes(plan):
        problems.append("the plan changes nothing; there is nothing to deliver")
    return problems


def planned_changes(plan):
    """Addresses of the resources the plan would change."""
    return {r["address"] for r in plan["resources"] if r["action"] != "no-op"}
