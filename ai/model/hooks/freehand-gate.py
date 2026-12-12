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
transcript (a subagent reads its own transcript, never the parent's), else unknown. Entries named like
"<synthetic>" are skipped. The tier map is tiers.json (AGENT_TIERS_FILE, AGENT_HARNESS, default "claude").
A session model matches a mapped name when every dash-separated part of the mapped name occurs in the id:
"opus" matches "claude-opus-5-5" and "claude-opus-5-5[1m]". A model outside the map, such as fable, is
refused, because the map is the one place that says which models are the reasoning tier.

Harnesses without hooks run `freehand-gate.py --model <id>`: exit 0 when allowed, 1 with the reason on stderr.
Tests: hooks/tests/test_freehand_gate.py.
"""
import json
import os
import re
import sys

SKILL = re.compile(r"(?:model:)?freehand", re.IGNORECASE)
COMMAND = re.compile(r"\s*/(?:model:)?freehand(?:\s|$)", re.IGNORECASE)
DEFAULT_MAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tiers.json")
TIERS = ("reasoning", "execution", "light", "speed")


def words(name):
    return [w for w in re.split(r"[^a-z0-9]+", str(name).lower()) if w]


def matches(model, mapped):
    return bool(words(mapped)) and set(words(mapped)) <= set(words(model))


def load_tiers():
    """({tier: mapped model}, harness, path). Raises on an unreadable map."""
    harness = os.environ.get("AGENT_HARNESS") or "claude"
    path = os.environ.get("AGENT_TIERS_FILE") or DEFAULT_MAP
    with open(path) as f:
        tiers = json.load(f)["tiers"]
    found = {}
    for tier in TIERS:
        value = tiers.get(tier, {}).get(harness) if isinstance(tiers.get(tier), dict) else None
        if isinstance(value, str) and value and value != "TODO":
            found[tier] = value
    return found, harness, path


def latest_model(transcript):
    """The model of the last assistant message in a JSONL transcript, else None."""
    model = None
    with open(transcript) as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            value = message.get("model") if isinstance(message, dict) else None
            if (isinstance(entry, dict) and entry.get("type") == "assistant"
                    and isinstance(value, str) and value and not value.startswith("<")):
                model = value
    return model


def session_model(payload):
    env = os.environ.get("AGENT_MODEL")
    if env:
        return env
    value = payload.get("model")
    if isinstance(value, str) and value:
        return value
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    agent_id = payload.get("agent_id")
    if agent_id:  # a subagent never inherits the parent's model: it has its own transcript
        path = os.path.join(os.path.splitext(path)[0], "subagents", f"agent-{agent_id}.jsonl")
    try:
        return latest_model(path)
    except OSError:
        return None


def verdict(model):
    """"" when `model` is on the reasoning tier, else the reason to refuse."""
    try:
        tiers, harness, path = load_tiers()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ("freehand refused: the tier map is missing or unreadable. Fix it or set AGENT_TIERS_FILE, then "
                "retry.")
    reasoning = tiers.get("reasoning")
    if not reasoning:
        return (f"freehand refused: the tier map {path} has no reasoning model for harness {harness}. Set one "
                f"(a TODO entry counts as none), then retry.")
    if not model:
        return ("freehand refused: cannot tell which model this session runs. Send one normal message first, "
                "or set AGENT_MODEL, then retry.")
    if matches(model, reasoning):
        return ""
    tier = next((t for t in TIERS if t in tiers and matches(model, tiers[t])), None)
    if tier:
        return (f"freehand refused: the session model {model} is tier {tier}. freehand needs the reasoning "
                f"tier (model {reasoning} on harness {harness}). Switch the model, then retry.")
    return (f"freehand refused: the session model {model} is not in the tier map {path} for harness "
            f"{harness}, so it is not known to be the reasoning tier (model {reasoning}). Switch the model, "
            f"then retry.")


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
    if "--model" in sys.argv:
        rest = sys.argv[sys.argv.index("--model") + 1:]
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
