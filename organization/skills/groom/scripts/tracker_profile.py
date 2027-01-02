"""Block 3: load and validate tracker profiles (`groom-profile/v1`).

A profile is data: ordered transports (`mcp`, and `gh` for GitHub), the seven abstract ops mapped to a
tool with a parameter template or to a `gh` argv or `gh api` form, paging, capabilities, the
allow-list, the classified deny list and the forbidden fields. This module validates a profile,
picks the transport for a run, renders an op to a planned call for `guard.decide`, runs the startup
tool self-check and emits permission deny rules. The format is documented in
`references/adapter-contract.md`.

Top-level imports are stdlib only; PyYAML and the schema validator load lazily, so the hook
(`guard.py`) never needs them.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402

SCHEMA_ID = "groom-profile/v1"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "profile.schema.json"
OPS = ("list_items", "get_item", "label_events", "set_parent", "clear_parent", "remove_label", "comment", "add_label",
       "add_link", "edit_text")
READ_OPS = guard.READ_OPS
REQUIRED_FORBIDDEN = ("state", "status")
# Each known tracker's own spellings of the fields that end an item's life, required on top of the above.
TRACKER_FORBIDDEN = {
    "github": ("state", "state_reason", "status", "closed"),
    "linear": ("state", "stateId", "completedAt", "canceledAt", "archivedAt", "trashed"),
    "kaneo": ("status",),
}
# gh forms that delete, edit or undo through a harmless-looking verb, and verbs that act outside the item.
GH_FORBIDDEN_FLAGS = ("--delete-last", "--edit-last")
GH_FORBIDDEN_FLAG_PREFIXES = ("--remove-", "--state")
GH_FORBIDDEN_VERBS = (("issue", "develop"), ("pr", "review"))
# Deny rules for gh, emitted for any profile with a gh transport, on top of its own `deny` list.
GH_DENY_BASELINE = (
    "issue close", "issue delete", "issue reopen", "issue transfer", "issue lock", "issue unlock",
    "issue pin", "issue unpin", "pr merge", "pr close", "pr reopen", "repo delete", "repo archive",
    "repo rename", "label delete", "release delete", "project item-delete", "project item-archive",
    "project close", "project delete",
    "api graphql", "api -X DELETE", "api -XDELETE", "api -X delete", "api --method DELETE",
    "api --method=DELETE", "api -X PATCH", "api -XPATCH", "api -X patch", "api --method PATCH",
    "api --method=PATCH",
)
# Each prefix is also denied after a repo flag and spelled `GH` (a case-insensitive file system runs it).
GH_DENY_LEADS = ("gh", "gh -R *", "gh --repo *", "GH")

is_destructive_name = guard.is_destructive_name


class ProfileError(ValueError):
    """The profile is invalid, or an op or transport cannot be used. `errors` lists every problem."""

    def __init__(self, errors: list[str] | str, name: str | None = None):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        head = f"profile {name}: " if name else ""
        super().__init__(head + "; ".join(self.errors))


# ---- loading and validation -----------------------------------------------------------------------


def load_profile(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Parse a YAML or JSON profile file and validate it."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise ProfileError(f"profile file not readable: {path}") from None
    try:
        if path.suffix in (".yaml", ".yml"):
            import yaml

            doc = yaml.safe_load(text)
        else:
            doc = json.loads(text)
    except Exception:  # noqa: BLE001 - parser messages may quote file content
        raise ProfileError(f"profile file does not parse: {path}") from None
    return validate_profile(doc)


def _schema_errors(doc: Any) -> list[str]:
    import manifest  # lazy: the small schema validator lives there (and imports PyYAML)

    return manifest.validate(doc, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _has_item(spec: Mapping[str, Any]) -> bool:
    return any("{item}" in s for s in _strings({k: spec.get(k) for k in ("params", "argv", "api")}))


def _template_keys(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from _template_keys(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _template_keys(v)


CLEAR_PARENT_FORM = ["gh", "issue", "edit", "{item}", "--repo", "{owner}/{repo}", "--remove-parent"]
REMOVE_LABEL_FORM = ["gh", "issue", "edit", "{item}", "--repo", "{owner}/{repo}", "--remove-label", "{label}"]
# The two ops that remove something, each exactly one gh argv form: a revert makes them, never a cluster.
REMOVING_FORMS = {"clear_parent": (CLEAR_PARENT_FORM, "a parent"), "remove_label": (REMOVE_LABEL_FORM, "a label")}


_GH_VERSION = re.compile(r"gh version ([0-9]+)\.([0-9]+)\.([0-9]+)(?:\s|$)")
_FLOOR = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def parse_gh_version(text: Any) -> tuple[int, int, int] | None:
    """The version of `gh --version` output (`gh version 2.106.1 (2026-06-30)`), or None. A pre-release
    (`2.94.0-rc.1`) or any other form is None: it is not known to hold a flag the release does."""
    m = _GH_VERSION.match(text) if isinstance(text, str) else None
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def parse_floor(value: Any) -> tuple[int, int, int] | None:
    """An op's `min_version` (`2.94.0`: three numbers, nothing else) as a tuple, or None when it is malformed."""
    if not isinstance(value, str) or not _FLOOR.fullmatch(value):
        return None
    a, b, c = (int(n) for n in value.split("."))
    return a, b, c


def floor_unsupported(profile: Mapping[str, Any], transport: str, version_text: Any) -> dict[str, str]:
    """`{op: note}` for each op of the transport whose `min_version` the `gh --version` output (`version_text`) is
    below, or whose version cannot be read. The note says what is off and why; ops of one floor share it."""
    t = guard.transport_of(profile, transport)
    floors: dict[str, list[str]] = {}
    for op, spec in ((t or {}).get("ops") or {}).items():
        if "min_version" in spec:
            floors.setdefault(spec["min_version"], []).append(op)
    seen = parse_gh_version(version_text)
    out: dict[str, str] = {}
    for floor, ops in floors.items():
        if seen is not None and seen >= parse_floor(floor):
            continue
        names = " and ".join(ops) if len(ops) < 3 else ", ".join(ops[:-1]) + " and " + ops[-1]
        are = "it is" if len(ops) == 1 else "both are" if len(ops) == 2 else "all are"
        if seen is None:
            note = (f"gh version could not be read (`gh --version` failed or printed an unknown form): {names} "
                    f"(minimum {floor}) {'is' if len(ops) == 1 else 'are'} off for this run")
        else:
            note = f"gh {'.'.join(map(str, seen))} is older than {floor}, the minimum for {names}: {are} off for this run"
        out.update({op: note for op in ops})
    return out


# The one read that lists an issue's label history for a revert: a paged GET of the issue events, as a gh api form.
LABEL_EVENTS_FORM = {"method": "GET", "path": "repos/{owner}/{repo}/issues/{item}/events", "paginate": True}


def _gh_argv_errors(argv: list[str], op: str | None = None) -> list[str]:
    """A gh form starts `gh <group> <verb>` with literal, non-destructive words and names its repo. No form
    removes anything (`--remove-` is refused), except that the ops in REMOVING_FORMS are exactly their form."""
    if op in REMOVING_FORMS:
        form, what = REMOVING_FORMS[op]
        return [] if argv == form else [f"{op} is exactly `{' '.join(form)}`; it is one of the two ops that remove, "
                                        f"and only {what}"]
    errors = []
    if argv[0] != "gh":
        errors.append("a gh form starts with gh")
    words = argv[1:3]
    if len(words) < 2 or any("{" in w or w.startswith("-") for w in words):
        errors.append("gh command words 1 and 2 must be literal subcommands, not placeholders or flags")
    elif any(guard.is_destructive_name(w) for w in words) or tuple(words) in GH_FORBIDDEN_VERBS:
        errors.append(f"gh {' '.join(words)} is never allowed")
    for tok in argv[3:]:
        flag = tok.split("=", 1)[0]
        if flag in GH_FORBIDDEN_FLAGS or flag.startswith(GH_FORBIDDEN_FLAG_PREFIXES):
            errors.append(f"gh flag {flag} is never allowed (it deletes, edits an earlier comment, removes or sets state)")
    repo_flags = [t for t in argv if t in ("--repo", "-R") or t.startswith(("--repo=", "-R"))]
    if len(repo_flags) != 1 or not any(a in ("--repo", "-R") and b == "{owner}/{repo}" for a, b in zip(argv, argv[1:])):
        errors.append("a gh form must name the repo exactly once, as --repo {owner}/{repo}")
    return errors


def _api_names_repo(api: Mapping[str, Any]) -> bool:
    parts = api["path"].strip("/").split("/")
    return any(a == "{owner}" and b == "{repo}" for a, b in zip(parts, parts[1:]))


def _scoped_delete_errors(t: Mapping[str, Any], spec: Mapping[str, Any], here: str) -> list[str]:
    """A `sequence` step may declare `scoped_delete`: the guard then lets that destructive-named tool through for an
    id a `reads` tool named in the run (`guard._decide_scoped_delete`). It is a non-final step of an op whose final
    step is the op's own non-destructive tool; the tool stays in `deny` and never enters `allow`."""
    seq = spec.get("sequence") or []
    errors = []
    for i, step in enumerate(seq):
        rule = step.get("scoped_delete")
        if rule is None:
            continue
        at = f"{here}.sequence[{i}]"
        if i == len(seq) - 1:
            errors.append(f"{at}: scoped_delete belongs on a non-final step")
            continue
        if seq[-1]["tool"] != spec.get("tool") or guard.is_destructive_name(seq[-1]["tool"]):
            errors.append(f"{at}: the final step must be the op's own non-destructive tool")
        if rule["read"] not in (t.get("reads") or {}) or rule["read"] not in t["allow"]:
            errors.append(f"{at}: scoped_delete.read {rule['read']} must be an allowed tool listed under reads")
        params = step["params"]
        if len(params) != 1 or guard.placeholder(next(iter(params.values()))) is None:
            errors.append(f"{at}: the step params are exactly one placeholder naming the id")
        if step["tool"] not in t.get("deny", []):
            errors.append(f"{at}: {step['tool']} stays in deny")
        if not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in rule["match"].values()):
            errors.append(f"{at}: scoped_delete.match values are strings or integers")
    return errors


def _semantic_errors(doc: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    forbidden = {guard.norm_field(f) for f in doc["forbidden_fields"]}
    required = REQUIRED_FORBIDDEN + TRACKER_FORBIDDEN.get(doc.get("name"), ())
    missing = [f for f in dict.fromkeys(required) if guard.norm_field(f) not in forbidden]
    if missing:
        errors.append(f"forbidden_fields: must include {', '.join(missing)}")
    try:
        re.compile(doc["item_pattern"])
    except re.error:
        errors.append("item_pattern: not a valid regular expression")
    names = [t["name"] for t in doc["transports"]]
    if len(set(names)) != len(names):
        errors.append("transports: each transport may appear once")

    for t in doc["transports"]:
        where = f"transports.{t['name']}"
        allow, deny = t["allow"], t.get("deny", [])
        for op, spec in t["ops"].items():
            here = f"{where}.ops.{op}"
            kinds = [k for k in ("tool", "argv", "api") if k in spec]
            expected = ["tool"] if t["name"] == "mcp" else ["argv", "api"]
            if op in REMOVING_FORMS and not (t["name"] == "gh" and kinds == ["argv"]):
                errors.append(f"{here}: {op} is a gh argv form only (it is one of the two ops that remove)")
                continue
            if op == "label_events" and not (t["name"] == "gh" and kinds == ["api"] and spec["api"] == LABEL_EVENTS_FORM):
                errors.append(f"{here}: label_events is exactly the gh api form {LABEL_EVENTS_FORM}")
                continue
            if "min_version" in spec and (t["name"] != "gh" or parse_floor(spec["min_version"]) is None):
                errors.append(f"{here}: min_version is a gh version of three numbers (2.94.0) on a gh op")
            if "paginate" in spec.get("api", {}) and not isinstance(spec["api"]["paginate"], bool):
                errors.append(f"{here}: paginate is true or false")
            if len(kinds) != 1 or kinds[0] not in expected:
                errors.append(f"{here}: needs exactly one of {' or '.join(expected)}")
                continue
            if "tool" in spec and not isinstance(spec.get("params"), Mapping):
                errors.append(f"{here}: an mcp op needs a params template")
            if op not in READ_OPS and not _has_item(spec):
                errors.append(f"{here}: a write op needs an {{item}} placeholder")
            if "paging" in spec and op != "list_items":
                errors.append(f"{here}: paging belongs to list_items only")
            bad = sorted({k for k in _template_keys(spec.get("params", {})) if guard.norm_field(k) in forbidden}
                         | {k for k in _template_keys((spec.get("api") or {}).get("fields", {}))
                            if guard.norm_field(k) in forbidden})
            if bad:
                errors.append(f"{here}: template sets forbidden field {', '.join(bad)}")
            keys = set(_template_keys(spec.get("params", {}))) | set(_template_keys((spec.get("api") or {}).get("fields", {})))
            removing = sorted(k for k in keys if guard.norm_field(k).startswith("remove"))
            if removing:
                errors.append(f"{here}: template key {', '.join(removing)} removes; no op removes anything")
            if "argv" in spec:
                errors += [f"{here}: {e}" for e in _gh_argv_errors(spec["argv"], op)]
            if "api" in spec and not _api_names_repo(spec["api"]):
                errors.append(f"{here}: a gh api path must name the repo as {{owner}}/{{repo}}")
            errors += _scoped_delete_errors(t, spec, here)
            holders = {guard.placeholder(v) for v in _strings(spec.get("params", {}))} - {None}
            for name in spec.get("structured", []):
                if name not in holders:
                    errors.append(f"{here}: structured placeholder {name} is not in the params template")
        if t["name"] == "mcp":
            op_tools = {s.get("tool") for s in t["ops"].values()}
            for tool in allow:
                if not isinstance(tool, str):
                    errors.append(f"{where}.allow: mcp entries are tool names")
                elif guard.is_destructive_name(tool):
                    errors.append(f"{where}.allow: {tool} is a delete, close or merge tool and is never allowed")
                elif tool not in op_tools and tool not in t.get("reads", {}):
                    errors.append(f"{where}.allow: {tool} serves no op (only op tools and `reads` tools may be allowed)")
            for tool, spec in t.get("reads", {}).items():
                here = f"{where}.reads.{tool}"
                if not isinstance(spec, Mapping) or not isinstance(spec.get("params"), Mapping) or set(spec) - {"params"}:
                    extra = sorted(str(k) for k in spec) if isinstance(spec, Mapping) else []
                    errors.append(f"{here}: a read is exactly a params template (got {', '.join(extra) or 'no mapping'})")
                    continue
                if tool not in allow:
                    errors.append(f"{here}: {tool} is not in allow")
                if guard.is_destructive_name(tool):
                    errors.append(f"{here}: {tool} is a delete, close or merge tool and is never a read")
                if tool in op_tools:
                    errors.append(f"{here}: {tool} serves an op; it belongs under ops, not reads")
                keys = set(_template_keys(spec["params"]))
                bad = sorted(k for k in keys if guard.norm_field(k) in forbidden)
                if bad:
                    errors.append(f"{here}: template sets forbidden field {', '.join(bad)}")
                removing = sorted(k for k in keys if guard.norm_field(k).startswith("remove"))
                if removing:
                    errors.append(f"{here}: template key {', '.join(removing)} removes; no read removes anything")
            both = sorted(set(a for a in allow if isinstance(a, str)) & set(deny))
            if both:
                errors.append(f"{where}: {', '.join(both)} is both allowed and denied")
        else:
            if "reads" in t:
                errors.append(f"{where}: reads belong to an mcp transport")
            forms = [s["argv"] if "argv" in s else {"api": s["api"]} for s in t["ops"].values() if "argv" in s or "api" in s]
            for entry in allow:
                if isinstance(entry, str):
                    errors.append(f"{where}.allow: gh entries are argv or api forms")
                    continue
                if isinstance(entry, list):
                    words = [w for w in entry[1:3] if not w.startswith("-")]
                    if any(guard.is_destructive_name(w) for w in words):
                        errors.append(f"{where}.allow: gh {' '.join(words)} is never allowed")
                        continue
                if entry not in forms:
                    errors.append(f"{where}.allow: a form serves no op (only op forms may be allowed)")
    return errors


def validate_profile(doc: Any) -> dict[str, Any]:
    """Validate a profile document and return a deep copy. Raises ProfileError listing every problem."""
    if not isinstance(doc, Mapping):
        raise ProfileError("a profile is a mapping at the top level")
    name = doc.get("name") if isinstance(doc.get("name"), str) else None
    errors = _schema_errors(doc)
    if not errors:
        errors = _semantic_errors(doc)
    if errors:
        raise ProfileError(errors, name)
    return copy.deepcopy(dict(doc))


# ---- transports and ops ---------------------------------------------------------------------------


def gh_ready() -> bool:
    """True when `gh` is on PATH and `gh auth status` succeeds (uses gh's own stored login, INV-2)."""
    exe = shutil.which("gh")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "auth", "status"], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def pick_transport(
    profile: Mapping[str, Any],
    *,
    server: str | None,
    connected_servers: Iterable[str],
    gh_ready: bool,
    order: Iterable[str] | None = None,
) -> str:
    """The first available transport in `order` (the manifest's), else the profile's order."""
    have = [t["name"] for t in profile["transports"]]
    wanted = [n for n in (list(order) if order else have) if n in have]
    connected = set(connected_servers)
    for name in wanted:
        if name == "mcp" and server and server in connected:
            return "mcp"
        if name == "gh" and gh_ready:
            return "gh"
    why = [f"MCP server '{server}' is not connected" if "mcp" in wanted else "the profile offers no mcp transport",
           "gh is not installed and logged in" if "gh" in wanted else "the profile offers no gh transport"]
    raise ProfileError(f"no transport available, refusing to run: {'; '.join(why)}", profile.get("name"))


def render_read(profile: Mapping[str, Any], tool: str, **values: Any) -> dict[str, Any]:
    """Resolve an extra-read tool (a `reads` entry of the mcp transport) to a planned call."""
    t = guard.transport_of(profile, "mcp")
    spec = ((t or {}).get("reads") or {}).get(tool)
    if spec is None or tool not in t["allow"]:
        raise ProfileError(f"{tool} is not an extra-read tool of this profile", profile.get("name"))
    return {"transport": "mcp", "op": guard.EXTRA_READ, "tool": tool, "args": _fill(spec["params"], values, tool)}


def op_available(profile: Mapping[str, Any], transport: str, op: str) -> bool:
    """False when the transport lacks the op, marks it unverified or does not allow its tool or form.

    A missing op degrades to "suggest only", never to a failure (proposal section 4, step 2).
    """
    t = guard.transport_of(profile, transport)
    spec = (t or {}).get("ops", {}).get(op)
    return bool(spec) and guard.op_usable(t, spec)


def _fill(template: Any, values: Mapping[str, Any], op: str) -> Any:
    if isinstance(template, Mapping):
        return {k: _fill(v, values, op) for k, v in template.items()}
    if isinstance(template, list):
        return [_fill(v, values, op) for v in template]
    if not isinstance(template, str):
        return template
    whole = guard.placeholder(template)
    if whole is not None:
        if whole not in values:
            raise ProfileError(f"op {op}: value for {{{whole}}} missing")
        return values[whole]

    def one(m: re.Match[str]) -> str:
        if m.group(1) not in values:
            raise ProfileError(f"op {op}: value for {{{m.group(1)}}} missing")
        return str(values[m.group(1)])

    return re.sub(r"\{([a-z_]+)\}", one, template)


def render_call(profile: Mapping[str, Any], transport: str, op: str, **values: Any) -> dict[str, Any]:
    """Resolve an abstract op to a planned call for `guard.decide` and the transport."""
    if op not in OPS:
        raise ProfileError(f"unknown op {op}")
    if not op_available(profile, transport, op):
        raise ProfileError(f"op {op} is not available through {transport}; suggest it instead", profile.get("name"))
    spec = guard.transport_of(profile, transport)["ops"][op]
    if "tool" in spec:
        return {"transport": "mcp", "op": op, "tool": spec["tool"], "args": _fill(spec["params"], values, op)}
    if "argv" in spec:
        argv = [str(_fill(tok, values, op)) for tok in spec["argv"]]
    else:
        api = spec["api"]
        argv = ["gh", "api", "-X", api["method"], _fill(api["path"], values, op)]
        if api.get("paginate"):
            argv.append("--paginate")
        for key, val in api.get("fields", {}).items():
            argv += ["-f", f"{key}={_fill(val, values, op)}"]
    return {"transport": "gh", "op": op, "argv": argv, "command": shlex.join(argv)}


# ---- self-check and deny rules --------------------------------------------------------------------


def self_check(profile: Mapping[str, Any], live_tools: Iterable[str], *, transport: str = "mcp") -> None:
    """Fail the run when the live tool list has a tool the profile does not classify (allow or deny),
    or lacks an allowed tool (renamed or removed). Raises ProfileError naming each tool."""
    t = guard.transport_of(profile, transport)
    if t is None:
        raise ProfileError(f"no {transport} transport to check", profile.get("name"))
    live = set(live_tools)
    allow = {a for a in t["allow"] if isinstance(a, str)}
    classified = allow | set(t.get("deny", []))
    errors = [f"live tool {x} is not classified by the profile" for x in sorted(live - classified)]
    errors += [f"allowed tool {x} is missing from the live server (renamed or removed?)" for x in sorted(allow - live)]
    if errors:
        raise ProfileError(errors, profile.get("name"))


def deny_rules(profile: Mapping[str, Any], *, server: str, live_tools: Iterable[str] = ()) -> list[str]:
    """Permission deny rules (settings `permissions.deny` syntax) for every delete, close and merge tool:
    the profile's `deny` list plus any live tool with a destructive name, and the gh forms."""
    rules: set[str] = set()
    mcp = guard.transport_of(profile, "mcp")
    if mcp is not None:
        tools = set(mcp.get("deny", [])) | {t for t in live_tools if guard.is_destructive_name(t)}
        rules |= {f"mcp__{server}__{t}" for t in tools}
    gh = guard.transport_of(profile, "gh")
    if gh is not None:
        rules |= {f"Bash({lead} {p}:*)" for lead in GH_DENY_LEADS for p in (*GH_DENY_BASELINE, *gh.get("deny", []))}
    return sorted(rules)
