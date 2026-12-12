#!/usr/bin/env python3
"""UserPromptSubmit hook: name a session that is still unnamed, as <directory>-<goal> in hyphens.

UserPromptSubmit input carries `session_title` only when the session has a custom title (--name,
/rename, a hook's sessionTitle output); a generated title is not included, so a missing or blank
field means unnamed (https://code.claude.com/docs/en/hooks, UserPromptSubmit input). On the first
prompt that states a goal (two or more content words), or at the third prompt whatever it says, the
hook answers with `sessionTitle`: the basename of `cwd` plus the first goal words of the prompt,
lowercase and hyphenated. The hook never asks the user. A title seen at any prompt retires it for
good, so a manual rename is never overridden. The prompt count lives in a JSON file in $TMPDIR (or
/tmp when unset or empty), keyed by the sanitised session id. Fails open and silent on malformed input.
Tests: hooks/tests/test_session_name_nudge.py.
"""
import json
import os
import re
import sys
import unicodedata

FALLBACK_PROMPT = 3
MIN_GOAL_WORDS = 2
MAX_GOAL_WORDS = 5
MAX_TITLE = 60
MAX_DIR = 30
STOPWORDS = frozenset(
    "a an the and or but to of in on at for with from by as is are be was were it its this that these those "
    "i me my we our you your please can could would should will just so do does did not no yes ok okay "
    "thanks thank hi hello hey now then also".split())


def fold(text):
    """Lowercase and drop accents, so "Přidať" gives "pridat"; other scripts stay as they are."""
    decomposed = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def slug(text):
    return "-".join(re.findall(r"[^\W_]+", fold(text)))


def goal_words(prompt):
    """First content words of a prompt; none for a slash command, URLs, one-character words and bare numbers."""
    if not isinstance(prompt, str) or re.match(r"\s*/[\w:-]+(\s|$)", prompt):
        return []
    text = re.sub(r"\w+://\S+", " ", fold(prompt))
    words = [w for w in re.findall(r"[^\W_]+", text) if w not in STOPWORDS and len(w) > 1 and not w.isdigit()]
    return words[:MAX_GOAL_WORDS]


def make_title(cwd, words):
    """<dir>-<words>, cut at a word boundary within MAX_TITLE; the dir part is capped so goal words fit."""
    base = os.path.basename(cwd.rstrip("/")) if isinstance(cwd, str) else ""
    title = slug(base)[:MAX_DIR].strip("-")
    for word in words:
        candidate = title + "-" + word if title else word
        if len(candidate) > MAX_TITLE:
            break
        title = candidate
    return title


def safe(value):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value)).lstrip(".") or "nosession"


def open_state(path, write):
    """Open a state file without following a symlink planted in a shared temp dir; private when created."""
    flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC if write else os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0)
    return os.fdopen(os.open(path, flags, 0o600), "w" if write else "r")


def main():
    try:
        payload = json.load(sys.stdin)
        session = payload.get("session_id")
        if not isinstance(session, str) or not session:
            return
        title = payload.get("session_title")
        prompt, cwd = payload.get("prompt"), payload.get("cwd")
    except Exception:
        return
    named = isinstance(title, str) and bool(title.strip())

    path = os.path.join(os.environ.get("TMPDIR") or "/tmp", "agent-session-name-nudge." + safe(session))
    state = {}
    try:
        with open_state(path, False) as f:
            data = json.load(f)
        if isinstance(data, dict):
            state = data
    except (OSError, ValueError):
        pass
    if state.get("done"):
        return
    count = state.get("prompts", 0) if isinstance(state.get("prompts"), int) else 0
    count += 1
    words = goal_words(prompt)
    name = "" if named or not (len(words) >= MIN_GOAL_WORDS or count >= FALLBACK_PROMPT) else make_title(cwd, words)
    fire = bool(name)
    state = {"prompts": count, "done": named or fire or count >= FALLBACK_PROMPT}
    try:
        with open_state(path, True) as f:
            json.dump(state, f)
    except OSError:
        return  # cannot remember: stay silent rather than rename every prompt
    if fire:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "sessionTitle": name}}))


if __name__ == "__main__":
    main()
