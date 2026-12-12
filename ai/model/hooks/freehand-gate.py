#!/usr/bin/env python3
"""Gate for the freehand skill: usable only on a model of the `reasoning` tier.

Two events reach it (one script, see hooks/manifest.json):
  PreToolUse on the Skill tool    a model-started `freehand` or `model:freehand` is denied.
  UserPromptSubmit                a typed `/freehand` or `/model:freehand` is blocked. A typed command expands
                                  without a Skill tool call, so the first event never sees it.
Every other skill and prompt passes silently, also when the tier map is broken. For freehand the gate fails
closed: an unknown model, a model outside the map, an unreadable map and a `TODO` entry all refuse, and so does
any error inside the gate. A hook that raises is a non-blocking error in Claude Code, hence the catch-all.

The session model, in order: AGENT_MODEL (env), `model` in the payload, the latest assistant message in the
transcript, else unknown. A subagent (payload `agent_id`) skips the first two and reads its own transcript,
never the parent's. Entries named like "<synthetic>" and, outside a subagent, sidechain entries are skipped.
A `/model` command after the last reply makes the model unknown, because a switch writes no assistant entry.
The tier map is tiers.json (AGENT_TIERS_FILE, AGENT_HARNESS, default "claude"). A tier names its models in two
places: the harness entry (`tiers.<tier>.<harness>`, one name) and `families.<tier>` (a list of names that hold
on every harness, because opencode or codex can run a model of any lab). A session model matches a mapped name
when the parts of the name (split on any non-alphanumeric character) occur in the id as one run and only version noise follows the run
(digits, `v1`, preview, exp, beta, thinking, 1m; not `latest`, which a local route may point at a small
build): "opus" matches "claude-opus-5-5" and
"claude-opus-5-5[1m]", "gpt-5" does not match "gpt-5-nano". When several tiers match, the longest mapped name
decides, so "gpt-5" and "gpt-5-mini" cannot be confused. A model outside the map is refused, because the map is
the one place that says which models are the reasoning tier. The gate cannot see the route: a bare
"deepseek-r1" served by a local runtime passes, so do not map names a local runtime reuses for a small build.

Harnesses without hooks run `freehand-gate.py --model <id>`: exit 0 when allowed, 1 with the reason on stderr.
Tests: hooks/tests/test_freehand_gate.py.
"""
import json
import os
import re
import sys

SKILL = re.compile(r"/?(?:[\w.-]+:)?freehand", re.IGNORECASE)  # any plugin prefix, a stray leading slash
COMMAND = re.compile(r"\s*/(?:[\w.-]+:)?freehand(?:\s|$)", re.IGNORECASE)
MODEL_SWITCH = "<command-name>/model</command-name>"
NOISE = re.compile(r"\d+|v\d+|1m|preview|exp|beta|thinking")  # words that do not change the model
DEFAULT_MAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tiers.json")
TIERS = ("reasoning", "execution", "light", "speed")


def words(name):
    return [w for w in re.split(r"[^a-z0-9]+", str(name).lower()) if w]


def match_length(model, mapped):
    """Number of parts of `mapped` when its parts occur in `model` as one run followed only by version noise,
    else 0. A prefix of the id may be anything (a lab, a route); an unlisted variant ("-nano") is no match."""
    want, have = words(mapped), words(model)
    n = len(want)
    for i in range(len(have) - n + 1):
        if n and have[i:i + n] == want and all(NOISE.fullmatch(w) for w in have[i + n:]):
            return n
    return 0


def load_tiers():
    """({tier: [mapped models]}, harness, path). Raises on an unreadable or malformed map."""
    harness = os.environ.get("AGENT_HARNESS") or "claude"
    path = os.environ.get("AGENT_TIERS_FILE") or DEFAULT_MAP
    with open(path) as f:
        data = json.load(f)
    tiers, families = data["tiers"], data.get("families", {})
    if not isinstance(families, dict):
        raise ValueError("families is not an object")
    found = {}
    for tier in TIERS:
        names = []
        entry = tiers.get(tier)
        value = entry.get(harness) if isinstance(entry, dict) else None
        if isinstance(value, str) and value and value != "TODO":
            names.append(value)
        listed = families.get(tier, [])
        if not isinstance(listed, list) or not all(isinstance(n, str) and n.strip() for n in listed):
            raise ValueError(f"families.{tier} is not a list of names")
        names += [n for n in listed if n not in names]
        if names:
            found[tier] = names
    return found, harness, path


def latest_model(transcript, sidechain=False):
    """The model of the last assistant message in a JSONL transcript, else None. None also when a /model
    command came after it: the switch writes no assistant entry, so the last reply may be on the old model.
    Sidechain entries belong to another agent and are skipped, except in a subagent's own transcript."""
    model = None
    switched = False
    with open(transcript, "rb") as f:
        for raw in f:
            if MODEL_SWITCH.encode() in raw:
                switched = True
            if b'"assistant"' not in raw:  # cheap prefilter: a session file can be large
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            value = message.get("model") if isinstance(message, dict) else None
            if (isinstance(entry, dict) and entry.get("type") == "assistant"
                    and (sidechain or not entry.get("isSidechain"))
                    and isinstance(value, str) and value and not value.startswith("<")):
                model, switched = value, False
    return None if switched else model


def session_model(payload):
    agent_id = payload.get("agent_id")
    path = payload.get("transcript_path")
    if agent_id:
        # A subagent never inherits the parent's model, so neither AGENT_MODEL nor the payload counts for it:
        # only its own transcript does.
        if not isinstance(path, str) or not path:
            return None
        path = os.path.join(os.path.splitext(path)[0], "subagents",
                            "agent-" + re.sub(r"[^\w.-]", "_", str(agent_id)).lstrip(".") + ".jsonl")
        sidechain = True
    else:
        env = os.environ.get("AGENT_MODEL")
        if env:
            return env
        value = payload.get("model")
        if isinstance(value, str) and value:
            return value
        if not isinstance(path, str) or not path:
            return None
        sidechain = False
    try:
        return latest_model(path, sidechain)
    except OSError:
        return None


def verdict(model):
    """"" when `model` is on the reasoning tier, else the reason to refuse."""
    try:
        tiers, harness, path = load_tiers()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ("freehand refused: the tier map is missing or unreadable. Fix it or set AGENT_TIERS_FILE, then "
                "retry.")
    reasoning = ", ".join(tiers.get("reasoning", []))
    if not reasoning:
        return (f"freehand refused: the tier map {path} has no reasoning model for harness {harness}. Set one "
                f"(a TODO entry counts as none), then retry.")
    if not model:
        return ("freehand refused: cannot tell which model this session runs. Send one normal message first, "
                "or set AGENT_MODEL, then retry.")
    # The longest mapped name that fits decides, so "gpt-5-mini" is its own tier, not the "gpt-5" one.
    fits = sorted(((match_length(model, name), t) for t in TIERS for name in tiers.get(t, [])), reverse=True)
    fits = [f for f in fits if f[0]]
    top = {f[1] for f in fits if f[0] == fits[0][0]} if fits else set()
    if len(top) > 1:
        return (f"freehand refused: the session model {model} is listed under more than one tier "
                f"({', '.join(sorted(top))}) in the tier map {path}. Keep one, then retry.")
    tier = next(iter(top), None)
    if tier == "reasoning":
        return ""
    if tier:
        return (f"freehand refused: the session model {model} is tier {tier}. freehand needs the reasoning "
                f"tier (models {reasoning}). Switch the model, then retry.")
    return (f"freehand refused: the session model {model} is not in the tier map {path} for harness "
            f"{harness}, so it is not known to be the reasoning tier (models {reasoning}). Switch the model, "
            f"or add this one to families.reasoning, then retry.")


def reply(event, reason):
    if event == "UserPromptSubmit":
        print(json.dumps({"decision": "block", "reason": reason}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


def target(payload):
    """The event name when this payload invokes freehand, else None."""
    if payload.get("hook_event_name") == "UserPromptSubmit" or (
            "prompt" in payload and "tool_name" not in payload):
        text = payload.get("prompt")
        return "UserPromptSubmit" if isinstance(text, str) and COMMAND.match(text) else None
    tool_input = payload.get("tool_input")
    name = tool_input.get("skill") if isinstance(tool_input, dict) else None
    if payload.get("tool_name") == "Skill" and isinstance(name, str) and SKILL.fullmatch(name.strip()):
        return "PreToolUse"
    return None


def main():
    cli = next((i for i, a in enumerate(sys.argv[1:], 1) if a == "--model" or a.startswith("--model=")), None)
    if cli is not None:
        arg = sys.argv[cli]
        rest = [arg.partition("=")[2]] if "=" in arg else sys.argv[cli + 1:]
        try:
            reason = verdict(rest[0] if rest else None)
        except Exception as exc:
            reason = f"freehand refused: the gate failed ({type(exc).__name__})."
        if reason:
            print(reason, file=sys.stderr)
            sys.exit(1)
        return
    try:
        payload = json.load(sys.stdin)
        event = target(payload) if isinstance(payload, dict) else None
    except Exception:
        return
    if not event:
        return
    try:
        reason = verdict(session_model(payload))
    except Exception as exc:
        reason = f"freehand refused: the gate failed ({type(exc).__name__}). Retry."
    if reason:
        reply(event, reason)


if __name__ == "__main__":
    main()
