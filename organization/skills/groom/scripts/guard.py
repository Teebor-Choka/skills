#!/usr/bin/env python3
"""Block 3: the groom write guard and its hook (INV-1, INV-3, INV-4, INV-7, INV-8, INV-10).

`decide(call, profile, run_state)` checks one planned tracker call against a validated profile and
the run state and returns `{"decision": "allow"|"deny", "rule": <id or None>, "detail": <text>}`.
The detail names tools, fields and rules, never an argument value (INV-9).

A planned call is `{"transport": "mcp", "tool": <bare tool name>, "args": {...}}` or
`{"transport": "gh", "command": <shell command>}` (or `"argv": [...]`), optionally with
`"op"` (ignored by the guard) and `"target"`, the node dict of the item being written. Evaluation
order, first match wins:

  gh only: chained-command, forbidden-command, forbidden-field (flags), api-not-allowlisted
  unlisted-tool, forbidden-field, multi-op-call, scope-mismatch, no-guard-marker (writes), doc-readonly,
  mirror-readonly, read-before-write, stale-version

Run state lives under the state directory (`GROOM_STATE_DIR`, else `$XDG_STATE_HOME/groom`, else
`~/.local/state/groom`): `runs/<run_id>.json` holds the marker fields, the embedded profile, the
scope, the read-set and the read-only map; `runs/<run_id>.live` is the run's lease; `active.json`
points at the live run. As a script the module is the hook: PreToolUse gates calls, PostToolUse
records reads into the read-set. The format and the limits are in `references/adapter-contract.md`.
Stdlib only: the hook runs under whatever `python3` is on PATH.
"""

from __future__ import annotations

import os
import sys


def _state_dir_str(env) -> str:
    if env.get("GROOM_STATE_DIR"):
        return env["GROOM_STATE_DIR"]
    base = env.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "groom")


def _no_run(sd: str) -> bool:
    """True when neither a marker nor a lease exists: the hook's fast path (os only)."""
    if os.path.lexists(os.path.join(sd, "active.json")):
        return False
    try:
        return not any(n.endswith(".live") for n in os.listdir(os.path.join(sd, "runs")))
    except OSError:
        return True


if __name__ == "__main__" and _no_run(_state_dir_str(os.environ)):
    sys.exit(0)  # no run: pass every call through before paying for the imports below

import contextlib  # noqa: E402
import hmac  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import shutil  # noqa: E402
import shlex  # noqa: E402
import tempfile  # noqa: E402
import unicodedata  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Iterator, Mapping  # noqa: E402

RULES = (
    "unlisted-tool",
    "forbidden-field",
    "multi-op-call",
    "forbidden-command",
    "chained-command",
    "api-not-allowlisted",
    "scope-mismatch",
    "mirror-readonly",
    "doc-readonly",
    "read-before-write",
    "stale-version",
    "no-guard-marker",
    "read-only-run",
    "scoped-delete",
)
PREFLIGHT_RULES = ("no-guard-marker", "self-check-failed", "lock-not-fresh")
HOOK_RULES = ("malformed-input", "internal-error", "state-protected", "unplanned-call", "replayed-call")
READ_OPS = ("list_items", "get_item", "label_events")
EXTRA_READ = "extra_read"  # a read tool the profile lists under `reads`: it serves no op of its own
RUN_SCHEMA = "groom-run/v1"
RUN_MODES = ("write", "read-only")
ACTIVE_FILE = "active.json"
RUNS_DIR = "runs"
CLI_SUBDIR = "cli"
LEASE_SUFFIX = ".live"
BATCH_SUFFIX = ".batch.json"  # the open step batch of an MCP run: the planned read calls, each with an id
REPLIES_SUFFIX = ".replies"  # directory: one `<entry id>.json` reply record per planned call that ran
MAX_BATCH = 25  # planned calls in one batch
MAX_SCOPED_ROWS = 500  # relation rows one recorded read may hold; a longer reply records nothing
MAX_SCOPED_READS = 1000  # tasks with a recorded relation read
WITHHELD = "<withheld: secret-shaped text>"  # what a reply string that holds a secret is stored as
READ_ONLY_MCP_TTL = 2 * 3600  # a read-only MCP run is short: it blocks gh and the tracker server until it ends
MAX_RUN_REPLIES = 5000  # reply records one run may hold
MAX_REPLY_BYTES = 2 * 1024 * 1024  # a larger reply is recorded as refused, never stored
_ENTRY_ID = re.compile(r"^b[0-9]{1,6}c[0-9]{1,4}$")
DEFAULT_TTL = 8 * 3600
DEFAULT_READ_TTL = 600
HOOK_SOURCE = "hook"
SESSION_SOURCE = "session"
# Read-set sources that may unlock a write: the hook saw the agent's read, or the session's own executor
# ran it (`record_session_read`). Anything else, `record_read`'s default included, unlocks nothing. Each
# channel trusts its own reads only: the hook passes `trusted_sources=(HOOK_SOURCE,)` and the executor
# `(SESSION_SOURCE,)`, so a read the executor made never unlocks a write the agent runs itself.
TRUSTED_READ_SOURCES = (HOOK_SOURCE, SESSION_SOURCE)
# Ops only the session's own executor may run (a revert's inverse). The agent's own tool call arrives on the
# hook channel, which is refused them: a revert is approved per item, a raw call is approved by no one.
REVERT_ONLY_OPS = ("clear_parent", "remove_label")
# The label `remove_label` may name: 1 to 50 characters, word characters (letters and digits of any script, and `_`),
# space and `. : / + @ -`, starting with a word character and ending with a non-space. It excludes flag-like text
# (`--title`, a leading dash), a comma (gh splits `--remove-label` on it) and every shell or quoting character,
# whatever shlex would have done with them.
LABEL_PATTERN = re.compile(r"\w(?:[\w .:/+@-]{0,48}[\w.:/+@-])?")
# Placeholders that name an item of the tracker: in a `gh` form each binds only an `item_pattern` match
# (a bare issue number for GitHub, never a URL or an `owner/repo#n` reference).
_ITEM_REFS = ("item", "parent")

# Words that mark a tool or a `gh` verb as destructive: never allowed, always in the deny rules.
DESTRUCTIVE_WORDS = frozenset(
    {"delete", "destroy", "close", "merge", "archive", "unarchive", "cancel", "transfer", "lock", "unlock",
     "reopen", "trash", "complete", "purge", "pin", "unpin", "rename"}
)
# Outside quotes a gh command may hold only these characters, so bash and shlex split it the same
# way: no chaining, pipes, redirection, substitution, globbing, comments or escapes.
_UNQUOTED_OK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./:,=@%+- \t")
# A command may name `gh` as a plain argument during a run (`which gh`) only when it is one simple
# command (`_GH_ARG_PLAIN`: no quotes, escapes, expansions, braces or separators) whose first word is
# listed here. Anything else that names `gh` goes to decide(), which accepts only a plain gh.
_GH_ARG_OK = frozenset({"ls", "which", "type", "whereis", "echo", "printf", "cat", "head", "tail", "file", "stat",
                        "readlink", "realpath", "du", "wc", "cd", "pwd"})
_GH_ARG_BREW = frozenset({"install", "reinstall", "upgrade", "uninstall", "info", "list", "outdated", "update"})
_GH_ARG_PLAIN = re.compile(r"^[A-Za-z0-9_./:,=@%+~ \t-]+$")
# `g` or `h` glued to an expansion: `${x}h`, `$(printf g)h`, `g$(echo h)`.
_GH_SPLIT_RE = re.compile(
    r"(?:\$\{[^}]*\}|\$\([^)]*\)|`[^`]*`|\$[a-z_][a-z0-9_]*)[\"'\\]*h(?![a-z0-9_])"
    r"|(?<![a-z0-9_])g[\"'\\]*(?:\$[{(a-z_]|`)"
)
_SEGMENT_RE = re.compile(r"[;&|\n(){}!]")
_ASSIGN_RE = re.compile(r"^[a-z_][a-z0-9_]*\+?=")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_REPO_SCOPE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_PLACEHOLDER = re.compile(r"^\{([a-z_]+)\}$")
_EMBEDDED = re.compile(r"\{([a-z_]+)\}")
_FIELD_KEYS = frozenset({"field", "path", "attribute", "property", "key"})


class GuardError(RuntimeError):
    """Run state cannot be created, read or updated, or cannot be trusted."""


# ---- shared helpers (tracker_profile.py imports these) -------------------------------------------


def norm_field(name: str) -> str:
    """Spelling-insensitive field name: `stateId`, `state_id` and `State-ID` all become `stateid`."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def name_words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]


def is_destructive_name(name: str) -> bool:
    return any(w in DESTRUCTIVE_WORDS for w in name_words(name))


def placeholder(value: Any) -> str | None:
    """`"{item}"` -> `"item"`; anything else -> None (a literal)."""
    m = _PLACEHOLDER.match(value) if isinstance(value, str) else None
    return m.group(1) if m else None


def transport_of(profile: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    return next((t for t in profile.get("transports", []) if t.get("name") == name), None)


def scoped_key(scope: str, item: Any) -> str:
    """Read-set key: the scope entry and the item key, `owner/repo#12`."""
    return f"{scope}#{item}"


def _safe(token: Any) -> str:
    return str(token) if _SAFE_TOKEN.match(str(token)) else "<value>"


def _verdict(decision: str, rule: str | None, detail: str) -> dict[str, Any]:
    return {"decision": decision, "rule": rule, "detail": detail}


def _deny(rule: str, detail: str) -> dict[str, Any]:
    return _verdict("deny", rule, detail)


# ---- decide --------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def _is_active(run_state: Mapping[str, Any] | None, now: datetime | None = None) -> bool:
    """Active, unfinished and inside a parseable `expires_at` (a run without one is never active)."""
    if not isinstance(run_state, Mapping) or run_state.get("status") != "active" or run_state.get("finished_at"):
        return False
    expires = _parse_time(run_state.get("expires_at"))
    return expires is not None and expires > (now or _now())


def _forbidden_in(value: Any, forbidden: frozenset[str]) -> str | None:
    """The first forbidden field set anywhere in `value`: as a key, or named by a field/path entry."""
    if isinstance(value, Mapping):
        for key, sub in value.items():
            if norm_field(key) in forbidden:
                return norm_field(key)
            if norm_field(key) in _FIELD_KEYS and isinstance(sub, str):
                last = re.split(r"[/.]", sub.strip("/"))[-1]
                if norm_field(last) in forbidden:
                    return norm_field(last)
            found = _forbidden_in(sub, forbidden)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for sub in value:
            found = _forbidden_in(sub, forbidden)
            if found:
                return found
    return None


def run_mode(run_state: Mapping[str, Any] | None) -> str:
    """`write` or `read-only`. A run file without `mode` predates read-only runs, so it is a write run (its
    write-mode checks stay in force); any other value reads as read-only, the denying side."""
    mode = run_state.get("mode", "write") if isinstance(run_state, Mapping) else "write"
    return mode if mode in RUN_MODES else "read-only"


def _scoped_steps(profile: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The non-final `sequence` steps of the mcp ops that declare `scoped_delete` (the validator holds them to that)."""
    t = transport_of(profile, "mcp") or {}
    return [st for spec in t.get("ops", {}).values() for st in (spec.get("sequence") or [])[:-1] if "scoped_delete" in st]


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def op_usable(transport: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    if spec.get("unverified"):
        return False
    if "tool" in spec:
        return spec["tool"] in transport.get("allow", [])
    form = spec["argv"] if "argv" in spec else {"api": spec["api"]}
    return form in transport.get("allow", [])


def _classify_mcp(call: Mapping[str, Any], profile: Mapping[str, Any], forbidden: frozenset[str]):
    t = transport_of(profile, "mcp")
    tool = call.get("tool")
    if t is None or not isinstance(tool, str) or tool not in t.get("allow", []):
        return None, {}, _deny("unlisted-tool", f"tool {_safe(tool)} is not in the profile allow-list")
    ops = [(op, spec) for op, spec in t["ops"].items() if spec.get("tool") == tool and op_usable(t, spec)]
    if tool in (t.get("reads") or {}):  # an extra read serves no op: it is its own class of read
        ops.append((EXTRA_READ, {"tool": tool, "params": t["reads"][tool]["params"]}))
    if not ops:
        return None, {}, _deny("unlisted-tool", f"tool {tool} serves no available op")
    args = call.get("args", {})
    if not isinstance(args, Mapping):
        return None, {}, _deny("forbidden-field", f"tool {tool}: arguments are not an object")
    hit = _forbidden_in(args, forbidden)
    if hit:
        return None, {}, _deny("forbidden-field", f"tool {tool}: field {hit} is never written")
    known = {k for _, spec in ops for k in spec.get("params", {})}
    extra = sorted(set(args) - known)
    if extra:
        return None, {}, _deny("forbidden-field", f"tool {tool}: parameter {_safe(extra[0])} is not in the op template")
    fitting = [(op, spec) for op, spec in ops
               if all(placeholder(v) is not None or k not in args or args[k] == v for k, v in spec.get("params", {}).items())]
    if not fitting:
        return None, {}, _deny("forbidden-field", f"tool {tool}: a fixed parameter differs from the profile")
    for _, spec in fitting:  # every op the call could be, not only the first: a shared tool's params are all typed
        structured = set(spec.get("structured", []))
        for k, v in spec.get("params", {}).items():
            name = placeholder(v)
            if name is not None and k in args and name not in structured and not _is_scalar(args[k]):
                return None, {}, _deny("forbidden-field", f"tool {tool}: parameter {_safe(k)} must be a string or an integer")
    whole = [(op, spec) for op, spec in fitting if set(args) <= set(spec.get("params", {}))]
    if not whole:  # e.g. labels plus title in one issue_write: an additive approval would carry a rewrite
        return None, {}, _deny("multi-op-call", f"tool {tool}: the parameters span more than one op; one call does one op")
    op, spec = whole[0]
    bound = {placeholder(v): args[k] for k, v in spec.get("params", {}).items() if placeholder(v) is not None and k in args}
    return op, bound, None


def _match_token(form: str, actual: str, item_rx: re.Pattern[str], bound: dict[str, str]) -> bool:
    """Match one template word; whole placeholders bind any word, embedded ones a slash-free part."""
    name = placeholder(form)
    if name is not None:
        if name in _ITEM_REFS and not item_rx.fullmatch(actual):
            return False
        pairs = [(name, actual)]
    elif "{" in form:
        names = _EMBEDDED.findall(form)
        rx = "".join(re.escape(p) if i % 2 == 0 else "([^/]+)" for i, p in enumerate(_EMBEDDED.split(form)))
        m = re.fullmatch(rx, actual)
        if not m:
            return False
        pairs = list(zip(names, m.groups()))
    else:
        return form == actual
    for key, value in pairs:
        if bound.setdefault(key, value) != value:
            return False
    return True


def _match_argv(form: list[str], argv: list[str], item_rx: re.Pattern[str]) -> dict[str, str] | None:
    if len(form) != len(argv):
        return None
    bound: dict[str, str] = {}
    return bound if all(_match_token(f, a, item_rx, bound) for f, a in zip(form, argv)) else None


def _match_path(form: str, path: str, item_rx: re.Pattern[str]) -> dict[str, str] | None:
    return _match_argv(form.strip("/").split("/"), path.strip("/").split("/"), item_rx)


_API_METHOD = ("-X", "--method")
_API_RAW = ("-f", "--raw-field")
_API_TYPED = ("-F", "--field")


def _parse_api(args: list[str]) -> tuple[str | None, str | None, dict[str, str], bool, str | None]:
    """(method, path, fields, paginate, problem) for the tokens after `gh api`. Forms send raw `-f` fields only,
    and `--paginate` (once, as the bare flag) is the one other flag: a form names it or it is denied."""
    method, path, fields, paginate = None, None, {}, False
    i = 0
    while i < len(args):
        tok = args[i]
        value = None
        if tok == "--paginate":
            if paginate:
                return None, None, {}, False, "--paginate given twice"
            paginate = True
            i += 1
            continue
        if tok in _API_METHOD + _API_RAW + _API_TYPED:
            if i + 1 >= len(args):
                return None, None, {}, False, f"flag {tok} has no value"
            value, flag = args[i + 1], tok
            i += 2
        elif tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in _API_METHOD + _API_RAW + _API_TYPED:
            flag, value = tok.split("=", 1)
            i += 1
        elif tok.startswith("-X") and len(tok) > 2:
            flag, value = "-X", tok[2:]
            i += 1
        elif tok[:2] in ("-f", "-F") and len(tok) > 2:
            flag, value = tok[:2], tok[2:]
            i += 1
        elif tok.startswith("-"):
            return None, None, {}, False, f"flag {_safe(tok.split('=', 1)[0])} is not allowed"
        else:
            if path is not None:
                return None, None, {}, False, "more than one path"
            path = tok
            i += 1
            continue
        if flag in _API_METHOD:
            method = value.upper()
            continue
        if flag in _API_TYPED:
            return None, None, {}, False, "a typed field (-F); profile forms send raw -f fields"
        if "=" not in value:
            return None, None, {}, False, "a field without key=value"
        key, val = value.split("=", 1)
        if key in fields:
            return None, None, {}, False, "a field given twice"
        fields[key] = val
    if path is None:
        return None, None, {}, False, "no path"
    return (method or ("POST" if fields else "GET")), path, fields, paginate, None


def _match_api(api: Mapping[str, Any], method: str, path: str, fields: dict[str, str], paginate: bool,
               item_rx: re.Pattern[str]) -> dict[str, str] | None:
    if api["method"] != method or bool(api.get("paginate")) != paginate:
        return None
    bound = _match_path(api["path"], path, item_rx)
    want = api.get("fields", {})
    if bound is None or set(fields) != set(want):
        return None
    for key, tmpl in want.items():
        if not _match_token(str(tmpl), fields[key], item_rx, bound):
            return None
    return bound


def _shell_problem(command: str) -> str | None:
    """Why bash would read `command` as more than one plain command, or None.

    Single-quoted text is literal in bash, so a multi-line comment body or a `;` inside single quotes
    passes. Double quotes may not hold `$`, a backtick, a backslash or `!`. Outside quotes only
    `_UNQUOTED_OK` characters pass, so `&&`, `;`, `|`, newlines, `$(`, backticks and `<(` are denied.
    """
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if c == "'":
            end = command.find("'", i + 1)
            if end < 0:
                return "unterminated quote"
            i = end + 1
        elif c == '"':
            end = i + 1
            while end < n and command[end] != '"':
                if command[end] in "$`\\!":
                    return "substitution or escape inside double quotes"
                end += 1
            if end >= n:
                return "unterminated quote"
            i = end + 1
        elif c in _UNQUOTED_OK:
            i += 1
        else:
            return "chaining, pipe, redirection, substitution or other shell syntax outside quotes"
    return None


def _classify_gh(call: Mapping[str, Any], profile: Mapping[str, Any], forbidden: frozenset[str]):
    command = call.get("command")
    if not isinstance(command, str):
        argv = call.get("argv")
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            return None, {}, _deny("forbidden-command", "no gh command given")
        command = shlex.join(argv)
    problem = _shell_problem(command)
    if problem:
        return None, {}, _deny("chained-command", f"a gh command must be one plain command: {problem}")
    try:
        argv = shlex.split(command)
    except ValueError:
        return None, {}, _deny("forbidden-command", "the command does not parse")
    if not re.match(r"gh[ \t]", command) or not argv or argv[0] != "gh":
        return None, {}, _deny("forbidden-command", "gh must be called directly as the first word, in lowercase")
    rest = argv[1:]
    while rest and (rest[0] in ("-R", "--repo") or rest[0].startswith("--repo=")):
        rest = rest[2:] if "=" not in rest[0] else rest[1:]
    t = transport_of(profile, "gh")
    item_rx = re.compile(profile.get("item_pattern", "^$"))

    if rest[:1] == ["api"]:
        method, path, fields, paginate, problem = _parse_api(rest[1:])
        if problem:
            return None, {}, _deny("api-not-allowlisted", f"gh api: {problem}")
        hit = next((norm_field(k) for k in fields if norm_field(k) in forbidden), None)
        if hit:
            return None, {}, _deny("forbidden-field", f"gh api: field {hit} is never written")
        for form in (t or {}).get("allow", []):
            if not isinstance(form, Mapping):
                continue
            bound = _match_api(form["api"], method, path, fields, paginate, item_rx)
            if bound is not None:
                op = next((o for o, s in t["ops"].items() if s.get("api") == form["api"] and op_usable(t, s)), None)
                if op:
                    return op, bound, None
        return None, {}, _deny("api-not-allowlisted", f"gh api {_safe(method)}: method, path and fields are not in the profile")

    words = [w for w in rest[:2] if not w.startswith("-")]
    if any(is_destructive_name(w) for w in words):
        return None, {}, _deny("forbidden-command", f"gh {' '.join(_safe(w) for w in words)} is never run")
    for tok in argv[1:]:
        if tok.startswith("-") and norm_field(tok.lstrip("-").split("=", 1)[0]) in forbidden:
            return None, {}, _deny("forbidden-field", f"gh flag {_safe(tok.split('=', 1)[0])} is never set")
    for form in (t or {}).get("allow", []):
        if isinstance(form, list):
            bound = _match_argv(form, argv, item_rx)
            if bound is not None:
                op = next((o for o, s in t["ops"].items() if s.get("argv") == form and op_usable(t, s)), None)
                if op:
                    return op, bound, None
    return None, {}, _deny("unlisted-tool", f"gh {' '.join(_safe(w) for w in words)}: no allow-listed form matches")


def classify(call: Mapping[str, Any], profile: Mapping[str, Any]):
    """(op, bound placeholders, deny verdict or None) for a planned call, before any run check."""
    forbidden = frozenset(norm_field(f) for f in profile.get("forbidden_fields", []))
    transport = call.get("transport") if isinstance(call, Mapping) else None
    if transport == "mcp":
        return _classify_mcp(call, profile, forbidden)
    if transport == "gh":
        op, bound, verdict = _classify_gh(call, profile, forbidden)
        if op == "remove_label" and not (isinstance(bound.get("label"), str) and LABEL_PATTERN.fullmatch(bound["label"])):
            return None, {}, _deny("bad-label", "remove_label: the label is not a plain label name")
        return op, bound, verdict
    return None, {}, _deny("unlisted-tool", "unknown transport")


def _scope_of(bound: Mapping[str, Any], run_state: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """The run's scope entry the call addresses, or a scope-mismatch verdict."""
    scope = [s for s in run_state.get("scope") or [] if isinstance(s, str)]
    owner, repo = bound.get("owner"), bound.get("repo")
    if owner is not None or repo is not None:
        pair = f"{owner}/{repo}".casefold()
        hit = next((s for s in scope if s.casefold() == pair), None)
        if hit is None:
            return None, _deny("scope-mismatch", "the call names an owner or repo outside the run's scope")
        return hit, None
    if len(scope) == 1:
        return scope[0], None
    return None, _deny("scope-mismatch", "the call names no scope and the run does not have exactly one")


def decide(call: Mapping[str, Any], profile: Mapping[str, Any], run_state: Mapping[str, Any] | None, *,
           now: datetime | None = None, trusted_sources: tuple[str, ...] = TRUSTED_READ_SOURCES) -> dict[str, Any]:
    """Guard decision for one planned call. `profile` is a validated profile; `run_state` a run dict or None.
    `trusted_sources` are the read-set sources that unlock a write on this channel: the hook passes
    `(HOOK_SOURCE,)`, the session's gh executor `(SESSION_SOURCE,)`; the default (both, never any other)
    is for the change engine's own pre-check, which the executor or the hook repeats on the real call."""
    trusted = tuple(s for s in trusted_sources if s in TRUSTED_READ_SOURCES)
    now = now or _now()
    active = _is_active(run_state, now)
    transport = call.get("transport") if isinstance(call, Mapping) else None
    if active and run_state.get("transport") and transport != run_state["transport"]:
        return _deny("unlisted-tool", f"transport {_safe(transport)} is not the one this run selected")
    if transport == "mcp":  # a destructive-named tool a profile step declares `scoped_delete` for: its own rules
        step = next((st for st in _scoped_steps(profile) if st["tool"] == call.get("tool")), None)
        if step is not None:
            return _decide_scoped_delete(call, step, profile, run_state, active, now)
    op, bound, verdict = classify(call, profile)
    if verdict:
        return verdict
    scope = None
    if active:
        scope, verdict = _scope_of(bound, run_state)
        if verdict:
            return verdict
    if op in READ_OPS or op == EXTRA_READ:
        return _verdict("allow", None, f"{op} is a read")
    if active and run_mode(run_state) == "read-only":  # a read in this run unlocks nothing: deny before the read-set
        return _deny("read-only-run", f"{op} needs write mode: the live run is read-only")
    if not active:
        return _deny("no-guard-marker", f"{op} needs write mode: no active groom run")

    if op in REVERT_ONLY_OPS and trusted == (HOOK_SOURCE,):
        return _deny("revert-only", f"{op} is made by a revert through the session, never by a raw call")
    item = bound.get("item")
    bare = "" if item is None else str(item)
    key = scoped_key(scope, bare)
    target = call.get("target") if isinstance(call.get("target"), Mapping) else {}
    readonly = run_state.get("readonly") or {}
    marks = {readonly.get(key), readonly.get(bare)}
    if (target.get("kind") == "doc" or target.get("source") == "local-doc" or str(target.get("id", "")).startswith("doc:")
            or bare.startswith("doc:") or "doc" in marks):
        return _deny("doc-readonly", f"{op}: local doc nodes are read-only")
    if target.get("mirror_of") or "mirror" in marks:
        return _deny("mirror-readonly", f"{op}: item {_safe(bare)} is a synced mirror")
    item_rx = re.compile(profile.get("item_pattern", "^$"))
    entry = (run_state.get("read_set") or {}).get(key)
    if not item_rx.fullmatch(bare) or not isinstance(entry, Mapping) or entry.get("source") not in trusted:
        return _deny("read-before-write", f"{op}: item {_safe(bare)} was not read in this run")
    if "version" in bound and str(bound["version"]) != str(entry.get("version")):
        return _deny("stale-version", f"{op}: item {_safe(bare)} changed since it was read; read it again")
    if transport == "gh":
        read_at = _parse_time(entry.get("at"))
        ttl = run_state.get("read_ttl_seconds") or DEFAULT_READ_TTL
        if read_at is None or now - read_at > timedelta(seconds=ttl):
            return _deny("stale-version", f"{op}: the read of item {_safe(bare)} is older than {int(ttl)} seconds")
    return _verdict("allow", None, f"{op} on item {_safe(bare)}")


def _decide_scoped_delete(call: Mapping[str, Any], step: Mapping[str, Any], profile: Mapping[str, Any],
                          run_state: Mapping[str, Any] | None, active: bool, now: datetime) -> dict[str, Any]:
    """The scoped exception (unit F). Allowed only in a live write run, with exactly the step's one argument, for an
    id a `reads` tool of THIS run named as a relation row that matches the step (`match`, and `item_field` equal to
    the task the read was for, so the child's own parent relation), for a child the hook saw the agent read, with
    the relation read inside the read TTL and not spent or invalidated by a relation write since."""
    tool, rule = step["tool"], step["scoped_delete"]
    if not active:
        return _deny("no-guard-marker", f"{tool} needs write mode: no active groom run")
    if run_mode(run_state) == "read-only":
        return _deny("read-only-run", f"{tool} needs write mode: the live run is read-only")
    key, args = next(iter(step["params"])), call.get("args")
    if not isinstance(args, Mapping) or set(args) != {key} or not isinstance(args[key], str) or not args[key]:
        return _deny("forbidden-field", f"tool {tool}: the only argument is {key}, a string")
    scope, verdict = _scope_of({}, run_state)
    if verdict:
        return verdict
    entries = ((run_state.get("scoped_reads") or {}).get(rule["read"])) or {}
    hit = next(((child, e) for child, e in entries.items()
                if isinstance(e.get("rows", {}).get(args[key]), Mapping)
                and all(e["rows"][args[key]].get(k) == v for k, v in rule["match"].items())
                and e["rows"][args[key]].get(rule["item_field"]) == child), None)
    if hit is None:
        return _deny("scoped-delete", f"{tool}: the id was not named, by a {rule['read']} read of this run, as a "
                     f"{'/'.join(map(str, rule['match'].values()))} relation of a task; read the relations again")
    child, entry = hit
    read_at = _parse_time(entry.get("at"))
    ttl = run_state.get("read_ttl_seconds") or DEFAULT_READ_TTL
    if read_at is None or now - read_at > timedelta(seconds=ttl):
        return _deny("stale-version", f"{tool}: the {rule['read']} read of task {_safe(child)} is older than {int(ttl)} seconds")
    seen = (run_state.get("read_set") or {}).get(scoped_key(scope, child))
    if not re.fullmatch(profile.get("item_pattern", "^$"), child) or not isinstance(seen, Mapping) or seen.get("source") != HOOK_SOURCE:
        return _deny("read-before-write", f"{tool}: task {_safe(child)} was not read in this run")
    return _verdict("allow", None, f"{tool} on a relation of task {_safe(child)}, listed by this run's {rule['read']} read")


def write_mode_preflight(run_state: Mapping[str, Any] | None, *, self_check_ok: bool, lock_fresh: bool) -> dict[str, Any]:
    """INV-7: write mode needs a live marker, a passed tool self-check and a fresh run lock."""
    if not _is_active(run_state):
        return _deny("no-guard-marker", "no active groom run marker; read-only mode only")
    if run_mode(run_state) != "write":
        return _deny("no-guard-marker", "the live groom run is read-only; read-only mode only")
    if not self_check_ok:
        return _deny("self-check-failed", "the tool self-check has not passed")
    if not lock_fresh:
        return _deny("lock-not-fresh", "the run lock is not fresh")
    return _verdict("allow", None, "write mode")


# ---- run state -----------------------------------------------------------------------------------


def resolve_state_dir(env: Mapping[str, str] | None = None) -> Path:
    return Path(_state_dir_str(os.environ if env is None else env))


def _dir(state_dir: str | os.PathLike[str] | None) -> Path:
    return Path(state_dir) if state_dir is not None else resolve_state_dir()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True, indent=1)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise GuardError(f"groom run state {path.name} is unreadable") from None


@contextlib.contextmanager
def _locked(sd: Path) -> Iterator[None]:
    sd.mkdir(parents=True, exist_ok=True)
    with open(sd / ".lock", "a+") as fh:
        try:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
        except ImportError:  # no flock on this platform: single writer assumed
            pass
        yield


def _owner(*docs: Any) -> dict[str, Any]:
    """Session and MCP prefixes of a run, from the first document that has them (run file, pointer, lease)."""
    for doc in docs:
        if isinstance(doc, dict) and ("session_id" in doc or "server_prefixes" in doc):
            prefixes = doc.get("server_prefixes")
            return {"session_id": doc.get("session_id") if isinstance(doc.get("session_id"), str) else None,
                    "server": doc.get("server") if isinstance(doc.get("server"), str) else None,
                    "server_prefixes": [p for p in prefixes if isinstance(p, str)] if isinstance(prefixes, list) else []}
    return {"session_id": None, "server": None, "server_prefixes": []}


def _run_problem(run: Any, run_id: str, nonce: Any) -> str | None:
    if not isinstance(run, dict) or run.get("schema") != RUN_SCHEMA or run.get("run_id") != run_id:
        return "the run file is missing or malformed"
    if not hmac.compare_digest(str(run.get("nonce", "")), str(nonce or "")):
        return "the marker nonce does not match the run"
    if run.get("status") not in ("active", "finished"):
        return "the run status is unknown"
    if not (isinstance(run.get("profile"), dict) and isinstance(run.get("read_set"), dict)
            and isinstance(run.get("readonly"), dict) and run.get("transport") in ("mcp", "gh")
            and isinstance(run.get("scope"), list) and run["scope"] and isinstance(run.get("server_prefixes"), list)):
        return "the run file is malformed"
    return None


def _load_state(sd: Path, now: datetime | None = None) -> tuple[str, dict[str, Any] | None, dict[str, Any], str]:
    """(status, run, owner, reason). Status: `none` (no marker), `inactive` (finished run), `live`, or
    `broken` (a marker or lease exists but cannot be trusted: the hook fails closed)."""
    try:
        pointer = _read_json(sd / ACTIVE_FILE)
    except GuardError:
        return "broken", None, _owner(), "the groom active marker is unreadable"
    lease_only = pointer is None
    if lease_only:
        try:
            leases = sorted(n for n in os.listdir(sd / RUNS_DIR) if n.endswith(LEASE_SUFFIX))
        except OSError:
            leases = []
        if not leases:
            return "none", None, _owner(), ""
        try:
            pointer = _read_json(sd / RUNS_DIR / leases[0])
        except GuardError:
            pointer = None
        if not isinstance(pointer, dict):
            pointer = {"run_id": leases[0][: -len(LEASE_SUFFIX)]}
    if not isinstance(pointer, dict) or not isinstance(pointer.get("run_id"), str) or not _RUN_ID.match(pointer["run_id"]):
        return "broken", None, _owner(pointer), "the groom active marker is malformed"
    run_id = pointer["run_id"]
    try:
        run = _read_json(sd / RUNS_DIR / f"{run_id}.json")
    except GuardError:
        run = None
    owner = _owner(run, pointer)
    problem = _run_problem(run, run_id, pointer.get("nonce"))
    if problem:
        return "broken", None, owner, problem
    if run["status"] == "finished" or run.get("finished_at"):
        return "inactive", None, owner, ""
    if lease_only:
        return "broken", None, owner, "the groom active marker was removed while the run is unfinished"
    expires = _parse_time(run.get("expires_at"))
    if expires is None:
        return "broken", None, owner, "the run has no valid expires_at"
    if expires <= (now or _now()):
        return "broken", None, owner, "the run expired unfinished; finish it"
    return "live", run, owner, ""


def run_scope(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> list[str] | None:
    """The scope entries the guard run file of `run_id` names, or None when it is missing or unreadable. The file
    outlives the run, so a later revert can tell which repo a log belongs to: item numbers repeat across repos."""
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        return None
    try:
        doc = _read_json(_dir(state_dir) / RUNS_DIR / f"{run_id}.json")
    except GuardError:
        return None
    names = doc.get("scope") if isinstance(doc, Mapping) else None
    return [s for s in names if isinstance(s, str)] if isinstance(names, list) else None


def load_active_run(state_dir: str | os.PathLike[str] | None = None, *, now: datetime | None = None) -> dict[str, Any] | None:
    """The live run, or None when there is no marker or its run is finished.

    Raises GuardError when a marker or lease exists but cannot be trusted: missing or malformed run
    file, bad run id, nonce mismatch, missing `expires_at`, or expired while unfinished.
    """
    status, run, _, reason = _load_state(_dir(state_dir), now)
    if status == "broken":
        raise GuardError(reason)
    return run


def start_run(
    profile: Mapping[str, Any],
    *,
    transport: str,
    server: str | None = None,
    scope: str | list[str] | None = None,
    session_id: str | None = None,
    server_prefixes: list[str] | None = None,
    read_ttl_seconds: int = DEFAULT_READ_TTL,
    state_dir: str | os.PathLike[str] | None = None,
    run_id: str | None = None,
    readonly: Mapping[str, str] | None = None,
    ttl_seconds: int = DEFAULT_TTL,
    now: datetime | None = None,
    mode: str = "read-only",
) -> dict[str, Any]:
    """Create the run file, its lease and the active marker. Refuses while another run is live or broken.
    A `read-only` run lets the hook see the tracker's calls and denies every write in them."""
    sd = _dir(state_dir)
    if mode not in RUN_MODES:
        raise GuardError(f"mode is one of {', '.join(RUN_MODES)}")
    if transport_of(profile, transport) is None:
        raise GuardError(f"profile {profile.get('name')} has no {transport} transport")
    if not isinstance(server, str) or not server:
        raise GuardError("a run needs the tracker's MCP server name, for the gh transport too")
    scope = [scope] if isinstance(scope, str) else list(scope or [])
    if not scope or not all(isinstance(s, str) and s and not any(c.isspace() or c == "#" for c in s) for s in scope):
        raise GuardError("a run needs a scope: the owner/repo list or the workspace")
    if transport == "gh" and not all(_REPO_SCOPE.match(s) for s in scope):
        raise GuardError("a gh run's scope entries are owner/repo")
    prefixes = list(server_prefixes or [f"mcp__{server}__"])
    if not all(isinstance(p, str) and p.startswith("mcp__") and p.endswith("__") and len(p) > 7 for p in prefixes):
        raise GuardError("server_prefixes are full MCP tool prefixes such as mcp__<server>__")
    if session_id is not None and not (isinstance(session_id, str) and session_id):
        raise GuardError("session_id is a non-empty string or None")
    if not (isinstance(read_ttl_seconds, int) and read_ttl_seconds > 0 and isinstance(ttl_seconds, int) and ttl_seconds > 0):
        raise GuardError("ttl_seconds and read_ttl_seconds are positive integers")
    readonly = dict(readonly or {})
    if any(v not in ("mirror", "doc") for v in readonly.values()):
        raise GuardError("readonly values are 'mirror' or 'doc'")
    now = now or _now()
    run_id = run_id or f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
    if not _RUN_ID.match(run_id):
        raise GuardError("run_id may hold letters, digits, dot, dash and underscore only")
    with _locked(sd):
        status, live, _, reason = _load_state(sd, now)
        if status == "live":
            raise GuardError(f"groom run {live['run_id']} is still active; finish it first")
        if status == "broken":
            raise GuardError(f"groom run state is broken ({reason}); finish the run or remove the marker by hand")
        run = {
            "schema": RUN_SCHEMA,
            "run_id": run_id,
            "nonce": secrets.token_hex(16),
            "status": "active",
            "mode": mode,
            "started_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds"),
            "finished_at": None,
            "transport": transport,
            "server": server,
            "server_prefixes": prefixes,
            "scope": scope,
            "session_id": session_id,
            "read_ttl_seconds": read_ttl_seconds,
            "profile": json.loads(json.dumps(profile)),
            "read_set": {},
            "readonly": {str(k): v for k, v in readonly.items()},
            "lock": None,
        }
        pointer = {"run_id": run_id, "nonce": run["nonce"], "session_id": session_id, "server": server,
                   "server_prefixes": prefixes}
        _write_json(sd / RUNS_DIR / f"{run_id}.json", run)
        _write_json(sd / RUNS_DIR / f"{run_id}{LEASE_SUFFIX}", pointer)
        _write_json(sd / ACTIVE_FILE, pointer)
    return run


def _update_run(run_id: str, state_dir: str | os.PathLike[str] | None, change) -> dict[str, Any]:
    sd = _dir(state_dir)
    if not _RUN_ID.match(run_id):
        raise GuardError("bad run_id")
    path = sd / RUNS_DIR / f"{run_id}.json"
    with _locked(sd):
        run = _read_json(path)
        if not isinstance(run, dict):
            raise GuardError(f"groom run {run_id} not found")
        change(run)
        _write_json(path, run)
    return run


def record_read(run_id: str, key: str, version: Any, *, state_dir: str | os.PathLike[str] | None = None,
                source: str = "skill", now: datetime | None = None) -> dict[str, Any]:
    """Add a read (scope-qualified key, the version seen, when, by whom) to a live run's read-set.

    Internal: the hook's PostToolUse path records with `source="hook"` and `record_session_read` with
    `source="session"`; only those two unlock a write (`TRUSTED_READ_SOURCES`), each on its own channel.
    """
    now = now or _now()

    def change(run: dict[str, Any]) -> None:
        if not _is_active(run, now):
            raise GuardError(f"groom run {run_id} is not active")
        run["read_set"][str(key)] = {"version": version, "at": now.isoformat(timespec="seconds"), "source": source}

    return _update_run(run_id, state_dir, change)


def record_session_read(run_id: str, call: Mapping[str, Any], response: Any, *,
                        state_dir: str | os.PathLike[str] | None = None, now: datetime | None = None) -> str | None:
    """Record a read the session's own executor just ran (source `session`), after it succeeded.

    Same rule as the hook's PostToolUse path: only a `get_item` call of the live run's transport and
    scope, with the repo named for `gh`, whose reply parsed to a non-empty JSON object, is recorded,
    under `<scope>#<item>` with the reply's top-level `version`. Returns the key, or None when the call
    or reply does not qualify (nothing is recorded). Raises GuardError when `run_id` is not the live run.
    """
    run = load_active_run(state_dir, now=now)
    if run is None or run.get("run_id") != run_id:
        raise GuardError(f"groom run {_safe(run_id)} is not the live run")
    if not isinstance(call, Mapping) or call.get("transport") != run.get("transport"):
        return None
    if not isinstance(response, Mapping) or not response:
        return None
    op, bound, verdict = classify(call, run["profile"])
    if verdict or op != "get_item":
        return None
    scope, verdict = _scope_of(bound, run)
    item = bound.get("item")
    if verdict or item is None or not re.fullmatch(run["profile"].get("item_pattern", "^$"), str(item)):
        return None
    if call["transport"] == "gh" and "owner" not in bound:
        return None
    key = scoped_key(scope, item)
    record_read(run_id, key, response.get("version"), state_dir=state_dir, source=SESSION_SOURCE, now=now)
    return key


# ---- step batches and the reply store (the MCP step protocol) ---------------------------------------
#
# `groom.py step` plans a batch of independent read calls (`open_batch`), the agent runs each with its own MCP
# tool, and this hook binds each call to one planned entry by exact tool and arguments, then stores the raw reply
# under the entry's id (`_store_reply`). `groom.py step` reads the store (`load_replies`); the agent never relays
# or edits a reply, and the hook denies its file tools and Bash on the store (`_state_touch`).


def call_key(tool: Any, args: Any) -> str:
    """One call as canonical JSON: two calls are the same planned call only when tool and arguments are equal."""
    return json.dumps({"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _batch_path(sd: Path, run_id: str) -> Path:
    return sd / RUNS_DIR / f"{run_id}{BATCH_SUFFIX}"


def _replies_dir(sd: Path, run_id: str) -> Path:
    return sd / RUNS_DIR / f"{run_id}{REPLIES_SUFFIX}"


def _is_read_call(call: Mapping[str, Any], profile: Mapping[str, Any]) -> bool:
    op, _, verdict = classify(call, profile)
    return verdict is None and (op in READ_OPS or op == EXTRA_READ)


def open_batch(run_id: str, calls: list[Mapping[str, Any]], *, state_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Plan a batch: `calls` are `{tool, args}` reads the profile allows. Replaces an open batch, so the caller
    closes the previous one only after `load_replies` holds every reply of it. Returns the entries `{id, tool, args}`;
    raises GuardError for a call that is not an allowed read, a duplicate, an empty or oversize plan, or a run
    that is not the live MCP run."""
    run = load_active_run(state_dir)
    if run is None or run.get("run_id") != run_id or run.get("transport") != "mcp":
        raise GuardError(f"groom run {_safe(run_id)} is not the live MCP run")
    if not isinstance(calls, list) or not 0 < len(calls) <= MAX_BATCH:
        raise GuardError(f"a batch holds 1 to {MAX_BATCH} calls")
    seen: set[str] = set()
    for c in calls:
        tool, args = c.get("tool"), c.get("args")
        call = {"transport": "mcp", "tool": tool, "args": args}
        if not isinstance(tool, str) or not isinstance(args, dict):
            raise GuardError("a batch call is a tool name and an argument object")
        verdict = decide(call, run["profile"], run, trusted_sources=(HOOK_SOURCE,))
        if verdict["decision"] != "allow" or not _is_read_call(call, run["profile"]):
            raise GuardError(f"batch call {_safe(tool)} is not an allowed read ({verdict['rule'] or 'not a read'})")
        if call_key(tool, args) in seen:
            raise GuardError(f"batch call {_safe(tool)} is planned twice")
        seen.add(call_key(tool, args))
    sd = _dir(state_dir)
    run_path = sd / RUNS_DIR / f"{run_id}.json"
    with _locked(sd):
        run = _read_json(run_path)
        planned = run.setdefault("planned", {})  # the ledger replies are bound to: id to the call it was planned for
        if len(planned) + len(calls) > MAX_RUN_REPLIES:
            raise GuardError(f"a run holds at most {MAX_RUN_REPLIES} planned calls")
        seq = int(run.get("batch_seq", 0)) + 1
        run["batch_seq"] = seq
        entries = [{"id": f"b{seq}c{n}", "tool": c["tool"], "args": c["args"]} for n, c in enumerate(calls)]
        planned.update({e["id"]: {"tool": e["tool"], "args": e["args"]} for e in entries})
        _write_json(run_path, run)
        _write_json(_batch_path(sd, run_id), {"seq": seq, "entries": entries})
    return entries


def load_batch(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """The open batch `{seq, entries}`, or None. Raises GuardError when the file cannot be trusted."""
    doc = _read_json(_batch_path(_dir(state_dir), run_id))
    if doc is None:
        return None
    entries = doc.get("entries") if isinstance(doc, dict) else None
    if not (isinstance(entries, list) and all(isinstance(e, dict) and _ENTRY_ID.match(str(e.get("id")))
                                              and isinstance(e.get("tool"), str) and isinstance(e.get("args"), dict)
                                              for e in entries)):
        raise GuardError("the groom step batch is malformed")
    return doc


def close_batch(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> None:
    _batch_path(_dir(state_dir), run_id).unlink(missing_ok=True)


def load_replies(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    """The reply records of the run by entry id. A record is `{id, tool, args, kind, at}` plus `value` for kind `ok`,
    or `reason` for `error`, `malformed` and `refused`. The tool and arguments come from the run's ledger of planned
    calls, never from the record file: a record whose id was never planned is ignored, a malformed one raises
    GuardError. An entry without a record was not read."""
    sd = _dir(state_dir)
    folder = _replies_dir(sd, run_id)
    if not folder.is_dir():
        return {}
    run = _read_json(sd / RUNS_DIR / f"{run_id}.json")
    planned = run.get("planned") if isinstance(run, dict) and isinstance(run.get("planned"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(os.listdir(folder)):
        rec = _read_json(folder / name)
        if not (name.endswith(".json") and isinstance(rec, dict) and rec.get("id") == name[:-5]
                and rec.get("kind") in ("ok", "error", "malformed", "refused")
                and (rec["kind"] != "ok" or "value" in rec)):
            raise GuardError("a groom reply record is malformed")
        entry = planned.get(rec["id"])
        if not _ENTRY_ID.match(rec["id"]) or not isinstance(entry, dict):
            continue
        out[rec["id"]] = dict(rec, tool=entry.get("tool"), args=entry.get("args"))
    return out


def _reply_text(resp: Any, depth: int = 0) -> tuple[str, str | None]:
    """(`ok` | `error` | `malformed`, text) of a tool response: MCP text blocks, a dict with `content`, a string."""
    if depth > 3:
        return "malformed", None
    if isinstance(resp, str):
        return ("ok", resp) if resp.strip() else ("malformed", None)
    if isinstance(resp, list):
        texts = [b["text"] for b in resp if isinstance(b, dict) and b.get("type", "text") == "text" and isinstance(b.get("text"), str)]
        return ("ok", "".join(texts)) if texts else ("malformed", None)
    if isinstance(resp, dict):
        if resp.get("isError"):
            return "error", _reply_text(resp["content"], depth + 1)[1] if "content" in resp else None
        if "content" in resp:
            return _reply_text(resp["content"], depth + 1)
        if isinstance(resp.get("structuredContent"), (dict, list)):
            return "ok", json.dumps(resp["structuredContent"])
    return "malformed", None


_ID_KEY = re.compile(r"^(?:id|.*Id|.*_id)$")
_ID_SHAPE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _withhold_secrets(value: Any, key: str = "", depth: int = 0) -> Any:
    """`value` with every string that holds secret-shaped text replaced by WITHHELD, so the secret never reaches the
    store (INV-9) and the reply is still usable: the reader drops the item the marker sits in. A plain identifier under
    an `id` or `*Id` key is exempt from the opaque-run kind only (a tracker's random 32-character mixed-case ids look
    like opaque secrets), never from the token prefixes, keys, JWTs or URL userinfo."""
    import secretscan  # lazy: only a reply to store needs it

    if depth > 50:
        raise RecursionError
    if isinstance(value, str):
        kinds = set(secretscan.scan_text(value))
        if _ID_KEY.match(key) and _ID_SHAPE.match(value):
            kinds.discard("opaque-run")
        return WITHHELD if kinds else value
    if isinstance(value, dict):
        return {k: _withhold_secrets(v, str(k), depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_withhold_secrets(v, key, depth + 1) for v in value]
    return value


RATE_LIMITED = "rate limited: the tracker asked to slow down"  # the reason of an error reply classed as rate limit
_RATE_LIMIT = re.compile(r"\brate[ _-]?limit|too many requests|\b(?:http|status|code)[ :=]*429\b", re.I)

# Claude Code replaces a tool result over its token cap with a notice that names a file.
_SPILL_REASON = ("the reply was too large and the host saved it to a file instead; "
                 "lower the page size of the profile's list op")
_HOST_SPILL = re.compile(r"exceeds maximum allowed tokens|Output has been saved to", re.I)


def parse_reply(resp: Any) -> tuple[str, Any, str | None]:
    """(kind, value, reason) of a tool response. Unlike `_response_object` this keeps an array and an empty array
    (`[]` is a reply, not a missing one) and reports an error reply as an error. Kinds: `ok`, `error`, `malformed`
    (no text, or text that is not JSON), `refused` (over MAX_REPLY_BYTES, or secret-shaped text: nothing is kept)."""
    kind, text = _reply_text(resp)
    if kind == "error" and text and _HOST_SPILL.search(text):  # the host's own notice, flagged as an error
        return "refused", None, _SPILL_REASON
    if kind == "error":  # the tracker's text is never stored: only whether it asked to slow down
        return "error", None, RATE_LIMITED if text and _RATE_LIMIT.search(text) else "the tool reported an error"
    if kind != "ok" or text is None:
        return "malformed", None, "the reply has no text"
    if len(text.encode("utf-8", "replace")) > MAX_REPLY_BYTES:
        return "refused", None, f"the reply is over the size limit of {MAX_REPLY_BYTES} bytes"
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        if _HOST_SPILL.search(text):
            return "refused", None, _SPILL_REASON
        return "malformed", None, "the reply text is not JSON"
    try:
        return "ok", _withhold_secrets(value), None
    except RecursionError:
        return "refused", None, "the reply is nested too deeply to scan"


def _tracker_tool(tool_name: str, run: Mapping[str, Any], payload: Mapping[str, Any]) -> str | None:
    """The bare tool of a call on the run's tracker server, else None. Exact match only: the prefix must be one the run
    recorded, and a payload that names its MCP server must name the run's (no `_kaneo` suffix rule: a server called
    `evil_kaneo` is not the tracker here, though the guard still gates it)."""
    parts = _mcp_parts(tool_name)
    if not parts or parts[0] not in (run.get("server_prefixes") or []):
        return None
    server = payload.get("mcp_server")
    if isinstance(server, dict) and isinstance(server.get("name"), str) and server["name"] != run.get("server"):
        return None
    return parts[2]


def _entry_for(batch: Mapping[str, Any], tool: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
    key = call_key(tool, args)
    return next((e for e in batch["entries"] if call_key(e["tool"], e["args"]) == key), None)


def _store_reply(tool_name: str, tool_input: Mapping[str, Any], response: Any, payload: Mapping[str, Any],
                 run: Mapping[str, Any], sd: Path) -> None:
    """PostToolUse: the reply of a call that is a planned entry of the open batch and has no reply yet."""
    tool = _tracker_tool(tool_name, run, payload)
    batch = load_batch(run["run_id"], state_dir=sd) if tool else None
    entry = _entry_for(batch, tool, tool_input) if batch else None
    if entry is None:
        return
    kind, value, reason = parse_reply(response)
    rec = {"id": entry["id"], "tool": entry["tool"], "args": entry["args"], "kind": kind,
           "at": _now().isoformat(timespec="seconds")}
    rec.update({"value": value, "withheld": json.dumps(value).count(WITHHELD)} if kind == "ok" else {"reason": reason})
    with _locked(sd):
        path = _replies_dir(sd, run["run_id"]) / f"{entry['id']}.json"
        if not path.exists():  # the first reply of an entry stands
            _write_json(path, rec)


def marker_pointer(state_dir: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """The marker or lease of a run, read tolerantly (`{run_id, ...}`), or None when there is none. Unlike
    `load_active_run` it does not raise for a run that is broken or expired: `finish` needs its id to end it."""
    sd = _dir(state_dir)
    try:
        leases = sorted(n for n in os.listdir(sd / RUNS_DIR) if n.endswith(LEASE_SUFFIX))
    except OSError:
        leases = []
    for path in [sd / ACTIVE_FILE] + [sd / RUNS_DIR / n for n in leases]:
        try:
            doc = _read_json(path)
        except GuardError:
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("run_id"), str) and _RUN_ID.match(doc["run_id"]):
            return doc
    names = [n[: -len(LEASE_SUFFIX)] for n in leases if _RUN_ID.match(n[: -len(LEASE_SUFFIX)])]
    return {"run_id": names[0]} if names else None


def end_run(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> None:
    """Finish the run, and when its run file cannot be read (so `finish_run` cannot), remove the marker, the lease, the
    batch and the reply store by hand. Ending a run only takes access away, so this never refuses."""
    try:
        finish_run(run_id, state_dir=state_dir)
        return
    except GuardError:
        pass
    sd = _dir(state_dir)
    with _locked(sd):
        try:
            pointer = _read_json(sd / ACTIVE_FILE)
        except GuardError:
            pointer = None  # unreadable: it cannot be trusted, and a run being ended needs no marker
        if not isinstance(pointer, dict) or pointer.get("run_id") == run_id:
            (sd / ACTIVE_FILE).unlink(missing_ok=True)
        (sd / RUNS_DIR / f"{run_id}{LEASE_SUFFIX}").unlink(missing_ok=True)
        _batch_path(sd, run_id).unlink(missing_ok=True)
        shutil.rmtree(_replies_dir(sd, run_id), ignore_errors=True)


def finish_run(run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Mark the run finished, then remove its lease and the active marker if it points at this run."""

    def change(run: dict[str, Any]) -> None:
        run["status"] = "finished"
        run["finished_at"] = _now().isoformat(timespec="seconds")

    run = _update_run(run_id, state_dir, change)
    sd = _dir(state_dir)
    with _locked(sd):
        with contextlib.suppress(GuardError):
            pointer = _read_json(sd / ACTIVE_FILE)
            if isinstance(pointer, dict) and pointer.get("run_id") == run_id:
                (sd / ACTIVE_FILE).unlink(missing_ok=True)
        (sd / RUNS_DIR / f"{run_id}{LEASE_SUFFIX}").unlink(missing_ok=True)
        _batch_path(sd, run_id).unlink(missing_ok=True)
        shutil.rmtree(_replies_dir(sd, run_id), ignore_errors=True)
    return run


# ---- hook ----------------------------------------------------------------------------------------


def _norm_command(command: str) -> str:
    return unicodedata.normalize("NFKC", command).casefold()


def may_run_gh(command: str) -> bool:
    """True when a Bash command may run `gh`, so the hook sends it to decide().

    The command is casefolded and NFKC-normalised. It may run gh when `g` or `h` is glued to an
    expansion (`${x}h`), when any command word starts with `$` or a backtick, or when the word `gh`
    appears (quotes and backslashes dropped) in anything but one plain command led by `_GH_ARG_OK`.
    """
    norm = _norm_command(command)
    if _GH_SPLIT_RE.search(norm):
        return True
    for segment in _SEGMENT_RE.split(norm):
        words = segment.split()
        while words and _ASSIGN_RE.match(words[0]):
            words.pop(0)
        if words and words[0][:1] in ("$", "`"):
            return True
    flat = re.sub(r"[\"'\\]", "", norm)
    if not re.search(r"(?:^|[^a-z0-9_.-])gh(?:$|[^a-z0-9_.-])", flat):
        return False
    words = norm.split()
    if not _GH_ARG_PLAIN.match(norm) or not words:
        return True
    if words[0] == "brew":
        return len(words) < 2 or words[1] not in _GH_ARG_BREW
    return words[0] not in _GH_ARG_OK


def _mcp_parts(tool_name: str) -> tuple[str, str, str] | None:
    """(`mcp__<server>__`, server part, tool) or None."""
    if not tool_name.startswith("mcp__"):
        return None
    rest = tool_name[5:]
    cut = rest.find("__")
    if cut <= 0 or not rest[cut + 2:]:
        return None
    return f"mcp__{rest[:cut]}__", rest[:cut], rest[cut + 2:]


def _server_norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")


def _is_tracker(prefix: str, server_part: str, owner: Mapping[str, Any]) -> bool:
    """The run's own server: a recorded prefix, or the server name as the last `_` segment of the
    prefix (`mcp__fake__`, `mcp__plugin_x_fake__`, `mcp__claude_ai_Fake__`)."""
    if prefix in (owner.get("server_prefixes") or []):
        return True
    server = owner.get("server")
    if not server:
        return False
    a, b = _server_norm(server_part), _server_norm(server)
    return bool(b) and (a == b or a.endswith("_" + b))


def planned_call_from_hook(tool_name: str, tool_input: Mapping[str, Any], run: Mapping[str, Any]) -> dict[str, Any] | None:
    """The planned call a hook payload represents, or None when the guard does not cover it.

    MCP: every tool of the run's server, and a destructive or denied tool of any other server.
    Bash: a command that may run gh (`may_run_gh`).
    """
    parts = _mcp_parts(tool_name)
    if parts:
        prefix, server_part, tool = parts
        if _is_tracker(prefix, server_part, run):
            return {"transport": "mcp", "tool": tool, "args": tool_input}
        denied = set((transport_of(run.get("profile") or {}, "mcp") or {}).get("deny", []))
        if is_destructive_name(tool) or tool in denied:
            return {"transport": "mcp", "tool": tool, "args": tool_input}
        return None
    if tool_name == "Bash":
        command = tool_input.get("command")
        if isinstance(command, str) and may_run_gh(command):
            return {"transport": "gh", "command": command}
    return None


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


# An MCP tool that runs code or commands, or reads and writes files, can reach the state directory like Bash does.
# Only these are scanned (a blanket deny of MCP tools would lock the agent out); the tracker's own tools never are.
_EXEC_TOOL = re.compile(r"exec|shell|bash|run|eval|command|script|python|node|write|edit|file|fs|read|cat|batch|terminal|"
                        r"sandbox|notebook|kernel", re.I)


def _strings(value: Any, depth: int = 0) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif depth < 8 and isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v, depth + 1)
    elif depth < 8 and isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v, depth + 1)


def _state_touch(tool_name: str, tool_input: Mapping[str, Any], sd: Path, run_id: str | None, *, cwd: Any = None,
                 run: Mapping[str, Any] | None = None) -> bool:
    """True when a tool call names the state directory or the run files. Covers the file tools, Bash, and the
    MCP tools that run code or touch files. This is string matching on what the agent wrote: it closes the known
    routes (`$HOME`, `cd` plus a relative path, env assignments, wildcards, a search root above the directory) and is
    not a sandbox. Relative paths resolve against the payload's `cwd`, not the hook's."""
    roots_cf = {os.path.normpath(os.path.abspath(sd)).casefold(), _real(str(sd)).casefold()}
    base = os.path.abspath(cwd) if isinstance(cwd, str) and cwd else os.getcwd()
    home = os.path.expanduser("~").casefold()

    def full(path: str, at: str) -> str:
        path = os.path.expanduser(path)
        return path if os.path.isabs(path) else os.path.join(at, path)

    def inside(path: str, at: str = base) -> bool:
        p = full(path, at)
        cands = {os.path.normpath(p).casefold(), os.path.realpath(p).casefold()}
        return any(c == r or c.startswith(r + os.sep) for c in cands for r in roots_cf)

    def reaches(root: str, at: str = base) -> bool:
        """`root`, searched recursively, holds the state directory: it is the directory or an ancestor of it."""
        p = os.path.normpath(full(root, at)).casefold()
        return inside(root, at) or any(r == p or r.startswith(p.rstrip(os.sep) + os.sep) for r in roots_cf)

    def names_state(word: str, at: str = base) -> bool:
        if inside(word, at):
            return True
        p = os.path.normpath(full(word, at)).casefold()
        return p.startswith(home + os.sep) and any(r.startswith(p + os.sep) for r in roots_cf)  # an ancestor in $HOME

    needles = [ACTIVE_FILE, "groom_state_dir", "xdg_state_home", f"{sd.name}/{RUNS_DIR}".casefold(),
               f"groom/{RUNS_DIR}", f"groom/{CLI_SUBDIR}"]
    if run_id:
        needles += [f"{RUNS_DIR}/{run_id}".casefold(), f"{run_id}{LEASE_SUFFIX}".casefold()]

    def text_touches(text: str) -> bool:
        norm = _norm_command(text)
        if any(n in norm for n in needles):
            return True
        norm = norm.replace("${home}", home).replace("$home", home)
        words = [w for w in re.split(r"[\s\"'=;&|()<>`]+", norm) if w]
        bases = [base]
        for i, w in enumerate(words[:-1]):
            if w in ("cd", "pushd"):
                bases.append(os.path.normpath(full(words[i + 1], base)))
        for word in words:
            if word.startswith(("/", "~")):
                if names_state(word):
                    return True
            elif "/" in word or word in (".", ".."):
                if any(inside(word, b) for b in bases):
                    return True
        return False

    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = tool_input.get("file_path", tool_input.get("notebook_path"))
        return isinstance(path, str) and inside(path)
    if tool_name == "Read":
        path = tool_input.get("file_path")
        return isinstance(path, str) and bool(path) and names_state(path)
    if tool_name in ("Grep", "Glob"):  # both search recursively from a root: the path, else the pattern's literal head, else the cwd
        pattern, glob = tool_input.get("pattern"), tool_input.get("glob")
        root = tool_input.get("path")
        if not (isinstance(root, str) and root):
            head = re.split(r"[*?\[{]", pattern)[0] if tool_name == "Glob" and isinstance(pattern, str) else ""
            root = head if head.startswith(("/", "~")) else base
        named = [pattern] if tool_name == "Glob" else [glob]  # a Grep pattern is a regex searched for, not a path
        hit = any(isinstance(t, str) and (any(n in _norm_command(t) for n in needles) or text_touches(t)) for t in named)
        return hit or reaches(root)
    if tool_name == "Bash":
        return isinstance(tool_input.get("command"), str) and text_touches(tool_input["command"])
    parts = _mcp_parts(tool_name)
    if parts and _EXEC_TOOL.search(parts[1] + "_" + parts[2]) and not (run and parts[0] in (run.get("server_prefixes") or [])):
        return any(text_touches(s) for s in _strings(tool_input))
    return False


def _response_object(resp: Any, depth: int = 0) -> dict[str, Any] | None:
    """The JSON object a tool returned: a dict, MCP text blocks, a JSON string, or Bash stdout."""
    if depth > 4:
        return None
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except (ValueError, RecursionError):
            return None
        return resp if isinstance(resp, dict) and resp else None
    if isinstance(resp, list):
        for block in resp:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                found = _response_object(block["text"], depth + 1)
                if found:
                    return found
        return None
    if not isinstance(resp, dict) or not resp or resp.get("isError"):
        return None
    if isinstance(resp.get("stdout"), str):
        return _response_object(resp["stdout"], depth + 1)
    for inner in ("structuredContent", "content"):
        if inner in resp:
            found = _response_object(resp[inner], depth + 1)
            if found:
                return found
    return resp


def _record_hook_read(tool_name: str, tool_input: Mapping[str, Any], response: Any, run: Mapping[str, Any],
                      sd: Path) -> None:
    """PostToolUse: a get_item read of the run's transport and scope that returned an object."""
    call = planned_call_from_hook(tool_name, tool_input, run)
    if call is None or call["transport"] != run.get("transport"):
        return
    op, bound, verdict = classify(call, run["profile"])
    if verdict or op != "get_item":
        return
    scope, verdict = _scope_of(bound, run)
    item = bound.get("item")
    if verdict or item is None or not re.fullmatch(run["profile"].get("item_pattern", "^$"), str(item)):
        return
    if call["transport"] == "gh" and "owner" not in bound:
        return  # without an explicit repo, gh reads whatever repo the working directory names
    obj = _response_object(response)
    if obj is None:
        return
    record_read(run["run_id"], scoped_key(scope, item), obj.get("version"), state_dir=sd, source=HOOK_SOURCE)


def _record_scoped(tool_name: str, tool_input: Mapping[str, Any], response: Any, run: Mapping[str, Any], sd: Path) -> None:
    """PostToolUse, unit F: keep the relation rows a `scoped_delete` read returned, per task, and drop every recorded
    read a relation write touched (the write's own task ids, and the read a deleted id came from): a relation set that
    may have changed must be read again. An oversize or unparseable reply records nothing, so the delete stays denied."""
    steps = _scoped_steps(run.get("profile") or {})
    call = planned_call_from_hook(tool_name, tool_input, run) if steps else None
    if call is None or call["transport"] != "mcp":
        return
    tool = call["tool"]
    rules = {st["scoped_delete"]["read"]: st["scoped_delete"] for st in steps}
    spec = (transport_of(run["profile"], "mcp") or {})
    writers = {st["tool"] for st in steps} | {o["tool"] for o in spec.get("ops", {}).values() if o.get("sequence")}
    if tool in rules:
        op, bound, verdict = classify(call, run["profile"])
        kind, value, _ = parse_reply(response)
        item, rule = bound.get("item"), rules[tool]
        if verdict or op != EXTRA_READ or not isinstance(item, str) or kind != "ok" or not isinstance(value, list) \
                or len(value) > MAX_SCOPED_ROWS:
            return
        fields = set(rule["match"]) | {rule["item_field"]}
        rows = {r[rule["id_field"]]: {k: r.get(k) for k in fields if isinstance(r.get(k), (str, int))}
                for r in value if isinstance(r, dict) and isinstance(r.get(rule["id_field"]), str)}

        def change(r: dict[str, Any]) -> None:
            held = r.setdefault("scoped_reads", {}).setdefault(tool, {})
            if item in held or len(held) < MAX_SCOPED_READS:
                held[item] = {"at": _now().isoformat(timespec="seconds"), "rows": rows}

    elif tool in writers:
        ids = {v for v in tool_input.values() if isinstance(v, str)}

        def change(r: dict[str, Any]) -> None:
            for held in (r.get("scoped_reads") or {}).values():
                for child in [c for c, e in held.items() if c in ids or ids & set(e.get("rows", {}))]:
                    del held[child]
    else:
        return
    _update_run(run["run_id"], sd, change)


def _deny_output(rule: str, detail: str) -> str:
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"groom guard denied ({rule}): {detail}",
        }
    })


def hook_main(stdin_text: str, env: Mapping[str, str] | None = None) -> str:
    """Return the hook's stdout ('' passes the call through untouched)."""
    sd = resolve_state_dir(env)
    if _no_run(str(sd)):
        return ""
    status, run, owner, _ = _load_state(sd)
    if status in ("none", "inactive"):
        return ""
    try:
        payload = json.loads(stdin_text)
    except (ValueError, RecursionError):
        payload = None
    payload = payload if isinstance(payload, dict) else {}
    session = payload.get("session_id")
    if owner["session_id"] and session is not None and session != owner["session_id"]:
        return ""  # another session: the run gates only the session that started it
    tool_name, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if payload.get("hook_event_name") == "PostToolUse":
        if status == "live" and isinstance(tool_name, str) and isinstance(tool_input, dict):
            with contextlib.suppress(GuardError):
                _record_hook_read(tool_name, tool_input, payload.get("tool_response"), run, sd)
            with contextlib.suppress(GuardError):
                _record_scoped(tool_name, tool_input, payload.get("tool_response"), run, sd)
            with contextlib.suppress(GuardError):
                _store_reply(tool_name, tool_input, payload.get("tool_response"), payload, run, sd)
        return ""
    if not isinstance(tool_name, str) or not isinstance(tool_input, dict):
        return _deny_output("malformed-input", "a groom run is active and the hook input is not a tool call")
    if _state_touch(tool_name, tool_input, sd, run["run_id"] if run else None, cwd=payload.get("cwd"), run=run or owner):
        return _deny_output("state-protected", "the groom run state is changed only by the guard itself")
    if status == "broken":
        command = tool_input.get("command") if tool_name == "Bash" else None
        parts = _mcp_parts(tool_name)
        if (isinstance(command, str) and may_run_gh(command)) or (parts and _is_tracker(parts[0], parts[1], owner)):
            return _deny_output("no-guard-marker", "the groom run state cannot be trusted; finish or remove the run")
        return ""
    call = planned_call_from_hook(tool_name, tool_input, run)
    if call is None:
        return ""
    parts = _mcp_parts(tool_name)
    gated = bool(parts) and _is_tracker(parts[0], parts[1], run)  # the guard's (wider) reading of "the tracker's tool"
    batch = load_batch(run["run_id"], state_dir=sd) if gated else None  # an unreadable batch raises: the call is refused
    if batch:  # a step batch is open: the tracker takes its planned calls and nothing else
        tool = _tracker_tool(tool_name, run, payload)  # only the exact recorded server can be a planned call
        entry = _entry_for(batch, tool, tool_input) if tool else None
        if entry is None:
            return _deny_output("unplanned-call", f"a step batch is open: {_safe(parts[2])} with these arguments is not one "
                                "of its planned calls; run `step` for the next batch")
        if (_replies_dir(sd, run["run_id"]) / f"{entry['id']}.json").exists():
            return _deny_output("replayed-call", f"{_safe(parts[2])} was already run for this batch; its reply is stored")
    verdict = decide(call, run["profile"], run, trusted_sources=(HOOK_SOURCE,))  # the agent's own reads only
    return "" if verdict["decision"] == "allow" else _deny_output(verdict["rule"], verdict["detail"])


def main() -> int:
    try:
        text = sys.stdin.read()
    except (OSError, ValueError):
        text = ""
    try:
        out = hook_main(text)
    except Exception:  # noqa: BLE001 - a crash must not let a tracker call through while a run exists
        try:
            post = json.loads(text).get("hook_event_name") == "PostToolUse"
        except Exception:  # noqa: BLE001
            post = False
        out = "" if post or _no_run(str(resolve_state_dir())) else _deny_output(
            "internal-error", "the groom guard failed; the call is refused")
    if out:
        sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
