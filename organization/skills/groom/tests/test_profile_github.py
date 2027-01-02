"""Block 4: the GitHub profile (`adapters/github.yaml`), `mcp` transport first and `gh` second.

One test per row of the block 4 tables for GitHub, plus the guard tables adapted to the real profile.
The profile is always loaded from its file (`pf.load_profile`), so a YAML quoting slip shows up here.

The wire stubs below stand in for the two servers. They are hand-written from the documented tool
parameters and the installed `gh` help text, not captured from a live server. Every op goes
`render_call` -> `guard.classify` -> stub, so a template the guard would refuse fails the test.
`Backend` gives a profile transport the op signatures of `FakeTracker`, which is what the shared
contract checks of `test_contract.py` expect. `test_profile_linear.py` reuses `Backend`, `Store`
and the hook helpers from this module.
"""

from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

GROOM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(GROOM_DIR / "scripts"))
sys.path.insert(0, str(TESTS_DIR))

import fake_tracker as ft  # noqa: E402
import guard  # noqa: E402
import test_contract as tc  # noqa: E402
import tracker_profile as pf  # noqa: E402

PROFILE_PATH = GROOM_DIR / "adapters" / "github.yaml"
OWNER, REPO = "example-owner", "example-repo"
SCOPE = f"{OWNER}/{REPO}"
SERVER = "github"
SESSION = "s1"
REPO_FLAG = f"--repo {SCOPE}"
GH_FIELDS = "number,title,body,state,labels,updatedAt,comments,parent"

# The live tool list assumed for the GitHub MCP server (default toolsets plus the write tools),
# written from memory of the server's documented tools, NOT captured. Names the profile must classify
# are the mutating ones and the issue-toolset siblings; read-only tools of other toolsets are listed
# separately because the supported setup starts the server with `--tools` limited to the op tools.
ASSUMED_MUTATING_TOOLS = [
    "issue_write", "sub_issue_write", "add_issue_comment", "assign_copilot_to_issue", "label_write",
    "create_pull_request", "update_pull_request", "merge_pull_request", "update_pull_request_branch",
    "pull_request_review_write", "add_comment_to_pending_review", "add_reply_to_pull_request_comment",
    "request_copilot_review", "create_or_update_file", "delete_file", "push_files", "create_branch",
    "create_repository", "fork_repository", "projects_write", "actions_run_trigger", "dismiss_notification",
    "mark_all_notifications_read", "manage_notification_subscription",
    "manage_repository_notification_subscription", "create_gist", "update_gist", "star_repository",
    "unstar_repository",
]
OP_TOOLS = ["list_issues", "issue_read", "add_issue_comment", "issue_write"]
UNCLASSIFIED_READ_TOOLS = ["get_me", "search_issues", "get_file_contents", "list_commits", "search_code"]


# ---- wire stubs -----------------------------------------------------------------------------------

BASE_TIME = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
ID_BASE = 4_000_000_000  # internal ids are far from issue numbers, like the real ones


def stamp(rev: int) -> str:
    return (BASE_TIME + timedelta(seconds=rev)).isoformat().replace("+00:00", "Z")


def rev_of(value: str) -> int:
    return int((datetime.fromisoformat(value) - BASE_TIME).total_seconds())


class WireError(Exception):
    """An error response from the server stub (not found, bad argument)."""


class Store:
    """The issues behind a wire stub, built from the shared fixture. `rev` is the change counter."""

    def __init__(self, doc: dict | None = None):
        doc = doc or json.loads(ft.FIXTURE.read_text(encoding="utf-8"))
        self.rows: dict[int, dict] = {}
        for it in doc["items"]:
            n = int(it["key"])
            self.rows[n] = {
                "number": n, "id": ID_BASE + 13 * n, "title": it["title"], "body": it["description"],
                "state": it["state"], "labels": list(it["labels"]), "rev": it["version"],
                "parent": int(it["parent"]) if it["parent"] else None,
                "comments": [{"body": c["body"]} for c in it["comments"]],
                "links": [dict(link) for link in it["links"]],
            }

    def row(self, number) -> dict:
        try:
            return self.rows[int(number)]
        except (KeyError, ValueError, TypeError):
            raise WireError("Not Found") from None

    def by_id(self, ident) -> dict:
        found = [r for r in self.rows.values() if not isinstance(ident, bool) and str(r["id"]) == str(ident)]
        if not found:
            raise WireError("Not Found: no issue has this id")
        return found[0]

    def touch(self, row: dict, **fields) -> dict:
        row.update(fields)
        row["rev"] += 1
        return row

    def keys(self) -> list[str]:
        return [str(n) for n in sorted(self.rows)]

    def inject(self, key: str, **fields) -> None:
        """A concurrent edit by someone else."""
        mapped = {("body" if k == "description" else k): v for k, v in fields.items()}
        self.touch(self.row(key), **mapped)

    def dump(self) -> str:
        return json.dumps(self.rows, sort_keys=True)


class GitHubMcpWire:
    """The GitHub MCP server's issue tools over a `Store`. It honours `state` and `labels` the way the
    real `issue_write` does (labels replace), so an unguarded call really closes an issue."""

    def __init__(self, store: Store | None = None, tools: list[str] | None = None):
        self.store = store or Store()
        self._tools = list(tools if tools is not None else OP_TOOLS + ASSUMED_MUTATING_TOOLS)
        self.requests: list[tuple[str, dict]] = []

    def tools(self) -> list[str]:
        return list(self._tools)

    def send(self, call: dict):
        tool, args = call["tool"], dict(call["args"])
        self.requests.append((tool, copy.deepcopy(args)))
        handler = getattr(self, f"_{tool}", None)
        if tool not in self._tools or handler is None:
            raise WireError(f"tool {tool} is not simulated")
        if (args.get("owner"), args.get("repo")) != (OWNER, REPO):
            raise WireError("Not Found")
        return handler(args)

    def _wire(self, r: dict) -> dict:
        out = {"number": r["number"], "id": r["id"], "title": r["title"], "body": r["body"], "state": r["state"],
               "labels": list(r["labels"]), "updated_at": stamp(r["rev"]), "comments": [dict(c) for c in r["comments"]]}
        if r["parent"]:
            out["parent"] = {"number": r["parent"]}
        return out

    def _list_issues(self, a: dict) -> dict:
        size = min(int(a.get("perPage", 30)), 100)
        start = int(a["after"][1:]) if a.get("after") else 0
        rows = [self.store.rows[n] for n in sorted(self.store.rows)]
        page = rows[start:start + size]
        end = start + len(page)
        return {"issues": [self._wire(r) for r in page], "totalCount": len(rows),
                "pageInfo": {"hasNextPage": end < len(rows), "endCursor": f"c{end}"}}

    def _issue_read(self, a: dict) -> dict:
        if a.get("method") != "get":
            raise WireError("method not simulated")
        return self._wire(self.store.row(a["issue_number"]))

    def _issue_write(self, a: dict) -> dict:
        if a.get("method") != "update":
            raise WireError("method not simulated")
        row = self.store.row(a["issue_number"])
        changes = {}
        for src, dst in (("title", "title"), ("body", "body"), ("labels", "labels"), ("state", "state")):
            if src in a:
                changes[dst] = a[src] if src != "labels" else list(a[src])
        self.store.touch(row, **changes)
        return {"id": row["id"], "number": row["number"]}

    def _add_issue_comment(self, a: dict) -> dict:
        row = self.store.row(a["issue_number"])
        self.store.touch(row, comments=row["comments"] + [{"body": a["body"]}])
        return {"id": 1}

    def _sub_issue_write(self, a: dict) -> dict:
        if a.get("method") != "add":
            raise WireError("method not simulated")
        parent = self.store.row(a["issue_number"])
        child = self.store.by_id(a["sub_issue_id"])  # an issue number is not an id: this raises
        self.store.touch(child, parent=parent["number"])
        return {"id": child["id"], "number": child["number"]}


def _parse_flags(args: list[str]) -> tuple[dict, list[str]]:
    flags, pos, i = {}, [], 0
    while i < len(args):
        if args[i].startswith("--"):
            has_value = i + 1 < len(args) and not args[i + 1].startswith("--")
            flags[args[i]] = args[i + 1] if has_value else "true"
            i += 2 if has_value else 1
        else:
            pos.append(args[i])
            i += 1
    return flags, pos


class GitHubGhWire:
    """The `gh issue` commands over a `Store`. `list` shows open issues only, newest first (gh's default).
    `close` and `delete` work, so an unguarded call really damages the store."""

    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.requests: list[list[str]] = []

    def tools(self) -> list[str]:
        return []

    def send(self, call: dict) -> str:
        return self.run(call["argv"])

    def _json(self, row: dict, fields: str) -> dict:
        full = {
            "number": row["number"], "id": f"I_{row['number']}", "title": row["title"], "body": row["body"],
            "state": row["state"].upper(), "labels": [{"name": n} for n in row["labels"]],
            "updatedAt": stamp(row["rev"]), "comments": [dict(c) for c in row["comments"]],
            "parent": {"number": row["parent"]} if row["parent"] else None,
        }
        try:
            return {f: full[f] for f in fields.split(",")}
        except KeyError as exc:
            raise WireError(f"Unknown JSON field: {exc}") from None

    def run(self, argv: list[str]) -> str:
        self.requests.append(list(argv))
        group, verb = argv[1], argv[2]
        flags, pos = _parse_flags(argv[3:])
        if group != "issue" or flags.get("--repo") != SCOPE:
            raise WireError("unknown repository or command")
        if verb == "list":
            rows = sorted((r for r in self.store.rows.values() if r["state"] == "open"),
                          key=lambda r: -r["number"])[: int(flags.get("--limit", 30))]
            return json.dumps([self._json(r, flags["--json"]) for r in rows])
        row = self.store.row(pos[0])
        if verb == "view":
            return json.dumps(self._json(row, flags["--json"]))
        if verb == "comment":
            self.store.touch(row, comments=row["comments"] + [{"body": flags["--body"]}])
        elif verb == "edit":
            changes = {}
            if "--add-label" in flags:
                changes["labels"] = row["labels"] + [n for n in flags["--add-label"].split(",") if n not in row["labels"]]
            if "--title" in flags:
                changes["title"] = flags["--title"]
            if "--body" in flags:
                changes["body"] = flags["--body"]
            if "--parent" in flags:  # semantics assumed: sets the parent, replacing any existing one
                changes["parent"] = self.store.row(flags["--parent"])["number"]
            if "--remove-parent" in flags:
                changes["parent"] = None
            if "--state" in flags:
                changes["state"] = flags["--state"]
            self.store.touch(row, **changes)
        elif verb == "close":
            self.store.touch(row, state="closed")
        elif verb == "delete":
            del self.store.rows[row["number"]]
        else:
            raise WireError(f"gh issue {verb} is not simulated")
        return "updated"


# ---- adapters: how a tracker's wire shape maps to the contract's item and values -----------------


def dig(obj, dotted: str):
    for part in dotted.split("."):
        obj = obj[part]
    return obj


def paging_of(profile: dict, transport: str) -> dict:
    t = next(t for t in profile["transports"] if t["name"] == transport)
    return t["ops"]["list_items"]["paging"]


def _item(w: dict, labels: list[str], comments: list[dict], parent, version: int, **extra) -> dict:
    return {"key": str(w["number"]), "title": w["title"], "description": w["body"] or "", "state": w["state"].lower(),
            "labels": sorted(labels), "parent": None if not parent else str(parent["number"]),
            "version": version, "comments": [{"body": c["body"]} for c in comments], "links": [], **extra}


def mcp_item(w: dict) -> dict:
    return _item(w, w["labels"], w["comments"], w.get("parent"), rev_of(w["updated_at"]), internal_id=w["id"])


def gh_item(w: dict) -> dict:
    return _item(w, [lab["name"] for lab in w["labels"]], w["comments"], w["parent"], rev_of(w["updatedAt"]))


def _edit_values(key: str, cur: dict, kw: dict) -> dict:
    """edit_text always sends title and body: the missing one is the value the read saw."""
    return {"item": key, "title": cur["title"] if kw.get("title") is None else kw["title"],
            "description": cur["description"] if kw.get("description") is None else kw["description"]}


class GitHubMcpAdapter:
    base = {"owner": OWNER, "repo": REPO}

    def __init__(self, profile: dict):
        self.paging = paging_of(profile, "mcp")

    def get_values(self, key):
        return {"item": key}

    def list_values(self, cursor, limit):
        return {"cursor": cursor, "limit": min(limit, self.paging["page_size"])}

    def parse_list(self, raw, cursor, limit):
        nxt = dig(raw, self.paging["next_field"]) if raw["pageInfo"]["hasNextPage"] else None
        return [mcp_item(w) for w in raw["issues"]], nxt

    def parse_item(self, raw):
        return mcp_item(raw)

    def write_values(self, op, key, cur, **kw):
        if op == "comment":
            return {"item": key, "body": kw["body"]}
        if op == "add_label":  # labels replace: send the old labels and the new one
            return {"item": key, "labels": sorted(set(cur["labels"]) | {kw["label"]})}
        if op == "edit_text":
            return _edit_values(key, cur, kw)
        if op == "set_parent":  # the child goes by internal id, the parent by number
            return {"item": cur["internal_id"], "parent": kw["parent"]}
        raise AssertionError(op)


class GitHubGhAdapter:
    base = {"owner": OWNER, "repo": REPO}

    def __init__(self, profile: dict):
        self.paging = paging_of(profile, "gh")

    def get_values(self, key):
        return {"item": key, "fields": GH_FIELDS}

    def list_values(self, cursor, limit):
        return {"limit": int(cursor or 0) + limit, "fields": GH_FIELDS}

    def parse_list(self, raw, cursor, limit):
        rows, start = json.loads(raw), int(cursor or 0)
        want = start + limit
        return [gh_item(w) for w in rows[start:]], (str(want) if len(rows) >= want else None)

    def parse_item(self, raw):
        return gh_item(json.loads(raw))

    def write_values(self, op, key, cur, **kw):
        if op == "comment":
            return {"item": key, "body": kw["body"]}
        if op == "add_label":  # additive: gh adds the label and keeps the others
            return {"item": key, "label": kw["label"]}
        if op == "edit_text":
            return _edit_values(key, cur, kw)
        if op == "set_parent":
            return {"item": key, "parent": kw["parent"]}
        raise AssertionError(op)


class Backend:
    """A profile transport with `FakeTracker`'s op signatures, over a wire stub.

    Every op is rendered from the profile and classified by the guard before the stub sees it. The
    pre-write re-read (`_peek`, not logged) stands in for the change engine's INV-8 re-read, since
    neither tracker returns a `version`: the version here is the `updated_at` change counter.
    """

    def __init__(self, profile: dict, transport: str, wire, adapter):
        self.profile, self.transport, self.wire, self.adapter = profile, transport, wire, adapter
        self.calls: list[dict] = []

    def keys(self):
        return self.wire.store.keys()

    def tools(self):
        return self.wire.tools()

    def _send(self, op: str, *, log: bool, **values):
        values = {**self.adapter.base, **values}
        call = pf.render_call(self.profile, self.transport, op, **values)
        if op == "list_items" and "args" in call:  # the first page has no cursor: it is dropped, not sent as null
            call["args"] = {k: v for k, v in call["args"].items() if v is not None}
        _, _, verdict = guard.classify(call, self.profile)
        assert verdict is None, (op, verdict)
        if log:
            self.calls.append({"op": op, "args": values})
        return self.wire.send(call)

    def _read(self, key, log):
        try:
            return self.adapter.parse_item(self._send("get_item", log=log, **self.adapter.get_values(key)))
        except WireError:
            raise KeyError(f"item {key} not found") from None

    def get_item(self, key):
        return self._read(key, True)

    def _peek(self, key):
        return self._read(key, False)

    def list_items(self, cursor=None, limit=20):
        raw = self._send("list_items", log=True, **self.adapter.list_values(cursor, limit))
        items, nxt = self.adapter.parse_list(raw, cursor, limit)
        return {"items": items, "next": nxt}

    def _write(self, op, key, version, **kw):
        cur = self._peek(key)
        if version != cur["version"]:
            raise ft.VersionConflict(key, version, cur["version"])
        self._send(op, log=True, **self.adapter.write_values(op, key, cur, **kw))
        return self._peek(key)

    def set_parent(self, key, parent, *, version):
        return self._write("set_parent", key, version, parent=parent)

    def comment(self, key, body, *, version):
        return self._write("comment", key, version, body=body)

    def add_label(self, key, label, *, version):
        return self._write("add_label", key, version, label=label)

    def add_link(self, key, target, kind="relates", *, version):
        return self._write("add_link", key, version, target=target, kind=kind)

    def edit_text(self, key, *, version, title=None, description=None):
        return self._write("edit_text", key, version, title=title, description=description)

    def inject_edit(self, key, **fields):
        self.wire.store.inject(key, **fields)
        return self._peek(key)


def load() -> dict:
    return pf.load_profile(PROFILE_PATH)


def mcp_backend(profile=None, store=None) -> Backend:
    profile = profile or load()
    return Backend(profile, "mcp", GitHubMcpWire(store), GitHubMcpAdapter(profile))


def gh_backend(profile=None, store=None) -> Backend:
    profile = profile or load()
    return Backend(profile, "gh", GitHubGhWire(store), GitHubGhAdapter(profile))


def _transport(doc: dict, name: str) -> dict:
    return next(t for t in doc["transports"] if t["name"] == name)


def enable_set_parent(doc: dict, transport: str) -> dict:
    """What a verified op looks like: the flag off and, for MCP, the tool moved from deny to allow."""
    t = _transport(doc, transport)
    spec = t["ops"]["set_parent"]
    spec.pop("unverified", None)
    if transport == "mcp":
        t["deny"].remove(spec["tool"])
        t["allow"].append(spec["tool"])
    return pf.validate_profile(doc)


# ---- hook helpers (shared with the Linear tests) ----------------------------------------------------


def env_for(state_dir):
    import os

    return dict(os.environ, GROOM_STATE_DIR=str(state_dir))


def hook_read(state_dir, profile, transport, server, call_values, response, *, session=SESSION):
    """Record a read the way production does: a PostToolUse payload through the hook."""
    call = pf.render_call(profile, transport, "get_item", **call_values)
    if transport == "mcp":
        payload = {"hook_event_name": "PostToolUse", "session_id": session, "tool_name": f"mcp__{server}__{call['tool']}",
                   "tool_input": call["args"], "tool_response": [{"type": "text", "text": json.dumps(response)}]}
    else:
        payload = {"hook_event_name": "PostToolUse", "session_id": session, "tool_name": "Bash",
                   "tool_input": {"command": call["command"]},
                   "tool_response": {"stdout": json.dumps(response), "stderr": "", "interrupted": False}}
    assert guard.hook_main(json.dumps(payload), env_for(state_dir)) == ""


def start_run(state_dir, profile, transport, *, server, scope, reads, readonly=None, wire_item=None, base=None):
    """A live run whose read-set holds `reads`, recorded through the hook (not through `record_read`)."""
    guard.start_run(profile, mode="write", transport=transport, server=server, scope=[scope], session_id=SESSION,
                    state_dir=state_dir, readonly=readonly or {})
    for key in reads:
        hook_read(state_dir, profile, transport, server, {**(base or {}), **wire_item(key)[0]}, wire_item(key)[1])
    run = guard.load_active_run(state_dir)
    assert all(f"{scope}#{key}" in run["read_set"] for key in reads), run["read_set"]
    return run


def gh_wire_item(key):
    return {"item": key, "fields": GH_FIELDS}, {"number": int(key), "title": "t"}


def mcp_wire_item(key):
    return {"item": key}, {"number": int(key), "title": "t"}


def mcp(tool, **args):
    return {"transport": "mcp", "tool": tool, "args": args}


def gh(command):
    return {"transport": "gh", "command": command}


READ = ("5", "20", "21", "22", "40")
READONLY = {"40": "mirror"}
OWN = {"owner": OWNER, "repo": REPO}


@pytest.fixture
def profile():
    return load()


# ---- the profile file ----------------------------------------------------------------------------


def test_profile_file_loads_with_mcp_first_and_gh_second(profile):
    assert profile["name"] == "github"
    assert [t["name"] for t in profile["transports"]] == ["mcp", "gh"]
    assert profile["capabilities"]["links"] is False and profile["capabilities"]["parent"] is True
    assert profile["item_pattern"] == "^[0-9]+$"


def test_forbidden_fields_cover_every_close_spelling(profile):
    names = {guard.norm_field(f) for f in profile["forbidden_fields"]}
    assert names >= {"state", "status", "statereason", "closed", "cancelled", "duplicateof", "locked"}


def test_labels_are_replace_style_and_declared_read_before_write(profile):
    assert {"add_label", "edit_text"} <= set(profile["read_before_write"])
    assert _transport(profile, "mcp")["ops"]["add_label"]["structured"] == ["labels"]


@pytest.mark.parametrize("transport,available,unavailable", [
    ("mcp", ["list_items", "get_item", "comment", "add_label", "edit_text"],
     ["set_parent", "clear_parent", "remove_label", "add_link", "label_events"]),
    ("gh", ["list_items", "get_item", "label_events", "comment", "add_label", "edit_text", "set_parent", "clear_parent",
            "remove_label"],
     ["add_link"]),
])
def test_op_availability(profile, transport, available, unavailable):
    assert [op for op in available if not pf.op_available(profile, transport, op)] == []
    assert [op for op in unavailable if pf.op_available(profile, transport, op)] == []


def test_mcp_ops_use_the_documented_tools(profile):
    ops = _transport(profile, "mcp")["ops"]
    assert {op: ops[op]["tool"] for op in ops} == {
        "list_items": "list_issues", "get_item": "issue_read", "comment": "add_issue_comment",
        "add_label": "issue_write", "edit_text": "issue_write", "set_parent": "sub_issue_write",
    }
    assert ops["list_items"]["paging"]["style"] == "cursor" and ops["list_items"]["paging"]["page_size"] == 100
    assert ops["add_label"]["params"]["method"] == "update"  # never `create`


def test_gh_forms_all_carry_the_repo_flag_and_never_the_state_flag(profile):
    t = _transport(profile, "gh")
    forms = [f for f in t["allow"] if isinstance(f, list)]
    assert len(forms) == 8
    for form in forms:
        assert any(a in ("--repo", "-R") and b == "{owner}/{repo}" for a, b in zip(form, form[1:])), form
        assert not any(guard.norm_field(w.lstrip("-")) in {"state", "status"} for w in form)
    removing = [f for f in forms if any(w.startswith("--remove") for w in f)]  # the two revert-only forms, nothing else
    assert removing == [EDIT + ["--remove-parent"], EDIT + ["--remove-label", "{label}"]]


# ---- row: Contract suite (mcp) -------------------------------------------------------------------


def check_add_link_unavailable_degrades(t):
    """GitHub has no link tool or form: add_link is unavailable and the engine posts a comment instead."""
    assert not pf.op_available(t.profile, t.transport, "add_link")
    with pytest.raises(pf.ProfileError):
        pf.render_call(t.profile, t.transport, "add_link", item="20", target="21", kind="relates", **t.adapter.base)


def check_set_parent_unavailable_until_verified(t):
    assert not pf.op_available(t.profile, t.transport, "set_parent")
    with pytest.raises(pf.ProfileError):
        pf.render_call(t.profile, t.transport, "set_parent", item="23", parent="4", **t.adapter.base)


def check_gh_paging_collects_every_open_issue_once(t):
    """`gh issue list` shows open issues only (its default; the --state flag is forbidden)."""
    seen, cursor, pages = [], None, 0
    while True:
        page = t.list_items(cursor=cursor, limit=20)
        seen += [i["key"] for i in page["items"]]
        pages += 1
        cursor = page["next"]
        if cursor is None:
            break
    open_keys = [k for k in t.keys() if t.wire.store.row(k)["state"] == "open"]
    assert pages > 1 and len(seen) == len(set(seen)) == len(open_keys) < len(t.keys())


SKIPPED = {"check_add_link_records_target", "check_set_parent_moves_and_bumps_version"}
MCP_CHECKS = [c for c in tc.CONTRACT_CHECKS if c.__name__ not in SKIPPED] + [
    check_add_link_unavailable_degrades, check_set_parent_unavailable_until_verified]
GH_SKIPPED = {"check_add_link_records_target", "check_paging_collects_every_item_once"}  # set_parent runs on gh
GH_CHECKS = [c for c in tc.CONTRACT_CHECKS if c.__name__ not in GH_SKIPPED] + [
    check_add_link_unavailable_degrades, check_gh_paging_collects_every_open_issue_once]


@pytest.mark.parametrize("check", MCP_CHECKS, ids=lambda f: f.__name__)
def test_contract_suite_through_mcp(check):
    check(mcp_backend())


@pytest.mark.parametrize("check", GH_CHECKS, ids=lambda f: f.__name__)
def test_contract_suite_through_gh(check):
    check(gh_backend())


def test_the_shared_suite_is_covered_except_the_two_named_ops():
    shared = {c.__name__ for c in tc.CONTRACT_CHECKS}
    assert SKIPPED <= shared
    assert shared - SKIPPED <= {c.__name__ for c in MCP_CHECKS}
    assert shared - GH_SKIPPED <= {c.__name__ for c in GH_CHECKS}


@pytest.mark.parametrize("transport", ["mcp", "gh"])
def test_every_op_runs_through_render_classify_and_the_stub(transport):
    """Each available op renders to a call the guard classifies as that op's tool or form."""
    t = (mcp_backend if transport == "mcp" else gh_backend)()
    t.list_items(limit=5)
    v = t.get_item("20")["version"]
    t.comment("20", "note", version=v)
    t.add_label("20", "triaged", version=t.get_item("20")["version"])
    t.edit_text("20", title="New title", version=t.get_item("20")["version"])
    assert [c["op"] for c in t.calls if c["op"] not in ("get_item",)] == ["list_items", "comment", "add_label", "edit_text"]


@pytest.mark.parametrize("transport", ["mcp", "gh"])
def test_every_available_op_renders_to_an_allowed_call(tmp_path, profile, transport):
    wire_item = mcp_wire_item if transport == "mcp" else gh_wire_item
    run = start_run(tmp_path, profile, transport, server=SERVER, scope=SCOPE, reads=["20"], wire_item=wire_item, base=OWN)
    values = {**OWN, "item": "20", "body": "note", "label": "triaged", "labels": ["triaged"], "title": "T",
              "description": "D", "cursor": "c0", "limit": 20, "fields": GH_FIELDS, "parent": "3"}
    for op in pf.OPS:
        if not pf.op_available(profile, transport, op):
            continue
        call = pf.render_call(profile, transport, op, **values)
        verdict = guard.decide(call, profile, run)
        assert verdict["decision"] == "allow", (op, verdict)


# ---- row: Paging ---------------------------------------------------------------------------------


def test_paging_with_two_pages_collects_all_items_without_duplicates():
    t = mcp_backend()
    wanted = t.keys()
    seen, cursor, requests = [], None, 0
    while True:
        page = t.list_items(cursor=cursor, limit=40)
        seen += [i["key"] for i in page["items"]]
        cursor, requests = page["next"], requests + 1
        if cursor is None:
            break
    assert requests == 2 and sorted(seen, key=int) == wanted and len(seen) == len(set(seen))
    paging = paging_of(t.profile, "mcp")
    sent = [args for tool, args in t.wire.requests if tool == "list_issues"]
    assert paging["cursor_param"] not in sent[0] and sent[1][paging["cursor_param"]] == "c40"
    assert all(a["perPage"] <= paging["page_size"] for a in sent)


def test_page_size_is_capped_at_the_profile_page_size():
    t = mcp_backend()
    t.list_items(limit=500)
    assert t.wire.requests[-1][1]["perPage"] == 100


# ---- row: Label add -----------------------------------------------------------------------------


def test_label_add_plans_a_write_with_the_old_and_the_new_labels():
    t = mcp_backend()
    before = t.get_item("59")
    assert set(before["labels"]) == {"needs-triage", "status:blocked"}
    t.add_label("59", "triaged", version=before["version"])
    tool, args = [r for r in t.wire.requests if r[0] == "issue_write"][-1]
    assert tool == "issue_write" and set(args["labels"]) == {"needs-triage", "status:blocked", "triaged"}
    assert args["method"] == "update" and "state" not in args
    assert set(t.get_item("59")["labels"]) == {"needs-triage", "status:blocked", "triaged"}


def test_a_label_write_without_the_old_labels_would_drop_them():
    """Why `add_label` is declared read_before_write: issue_write replaces the whole label set."""
    t = mcp_backend()
    call = pf.render_call(t.profile, "mcp", "add_label", item="59", labels=["triaged"], **OWN)
    t.wire.send(call)
    assert t.get_item("59")["labels"] == ["triaged"]


def test_gh_label_add_is_additive():
    t = gh_backend()
    t.add_label("59", "triaged", version=t.get_item("59")["version"])
    assert set(t.get_item("59")["labels"]) == {"needs-triage", "status:blocked", "triaged"}
    assert [r for r in t.wire.requests if r[2] == "edit"][-1][-2:] == ["--add-label", "triaged"]


# ---- row: gh contract ----------------------------------------------------------------------------


def test_gh_contract_ops_resolve_to_allow_listed_forms(profile):
    t = gh_backend(profile)
    allowed = [f for f in _transport(profile, "gh")["allow"] if isinstance(f, list)]
    for op in ("list_items", "get_item", "comment", "add_label", "edit_text"):
        form = _transport(profile, "gh")["ops"][op]["argv"]
        assert form in allowed
    t.comment("20", "hello", version=t.get_item("20")["version"])
    for argv in t.wire.requests:
        assert argv[0] == "gh" and argv[1] == "issue" and "--repo" in argv and SCOPE in argv
        assert argv[2] in ("list", "view", "comment", "edit")


# ---- rows: Delete present, Close field ----------------------------------------------------------


def test_delete_tool_in_allow_fails_validation():
    doc = load()
    t = _transport(doc, "mcp")
    t["allow"].append("delete_file")
    t["ops"]["comment"] = {"tool": "delete_file", "params": {**OWN, "issue_number": "{item}", "body": "{body}"}}
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    assert "delete_file" in str(exc.value)


def test_gh_issue_close_form_in_allow_fails_validation():
    doc = load()
    t = _transport(doc, "gh")
    form = ["gh", "issue", "close", "{item}", "--repo", "{owner}/{repo}"]
    t["allow"].append(form)
    t["ops"]["comment"] = {"argv": form}
    with pytest.raises(pf.ProfileError) as exc:
        pf.validate_profile(doc)
    assert "close" in str(exc.value)


def test_the_shipped_allow_lists_hold_no_destructive_word(profile):
    for tool in _transport(profile, "mcp")["allow"]:
        assert not pf.is_destructive_name(tool)
    for form in _transport(profile, "gh")["allow"]:
        words = form["api"]["path"].split("/") if isinstance(form, dict) else form[1:3]
        assert not any(pf.is_destructive_name(w) for w in words)


def test_planned_issue_write_with_state_is_denied_and_the_issue_stays_open(tmp_path, profile):
    t = mcp_backend(profile)
    run = start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=["20"], wire_item=mcp_wire_item, base=OWN)
    call = mcp("issue_write", method="update", **OWN, issue_number="20", state="closed")
    verdict = guard.decide(call, profile, run)
    assert verdict["decision"] == "deny" and verdict["rule"] == "forbidden-field"
    before = t.wire.store.dump()
    t.wire.send(call)  # without the guard the stub really closes it
    assert t.wire.store.row("20")["state"] == "closed" and t.wire.store.dump() != before


# ---- row: Renamed tool ---------------------------------------------------------------------------


def test_self_check_passes_on_the_assumed_tool_list(profile):
    pf.self_check(profile, sorted(set(OP_TOOLS + ASSUMED_MUTATING_TOOLS)))


def test_self_check_fails_naming_a_renamed_tool(profile):
    live = [t for t in OP_TOOLS if t != "issue_write"] + ["issue_write_v2"]
    with pytest.raises(pf.ProfileError) as exc:
        pf.self_check(profile, live)
    msg = str(exc.value)
    assert "issue_write_v2" in msg and "issue_write" in msg and "missing" in msg


def test_self_check_fails_on_a_new_unclassified_tool(profile):
    with pytest.raises(pf.ProfileError) as exc:
        pf.self_check(profile, OP_TOOLS + ["close_issue"])
    assert "close_issue" in str(exc.value)


def test_every_assumed_mutating_tool_is_classified(profile):
    t = _transport(profile, "mcp")
    classified = set(t["allow"]) | set(t["deny"])
    assert set(ASSUMED_MUTATING_TOOLS) <= classified, sorted(set(ASSUMED_MUTATING_TOOLS) - classified)
    with pytest.raises(pf.ProfileError) as exc:  # read-only tools stay unclassified: start the server with --tools
        pf.self_check(profile, OP_TOOLS + UNCLASSIFIED_READ_TOOLS)
    assert all(name in str(exc.value) for name in UNCLASSIFIED_READ_TOOLS)


def test_deny_rules_cover_delete_merge_close_tools_and_gh_forms(profile):
    rules = pf.deny_rules(profile, server=SERVER, live_tools=OP_TOOLS + ASSUMED_MUTATING_TOOLS)
    for tool in ("delete_file", "merge_pull_request", "update_pull_request", "sub_issue_write", "create_or_update_file"):
        assert f"mcp__{SERVER}__{tool}" in rules, tool
    for form in ("gh issue close", "gh issue delete", "gh issue transfer", "gh issue lock", "gh pr merge", "gh pr close"):
        assert f"Bash({form}:*)" in rules, form
    assert not any(f"mcp__{SERVER}__{t}" in rules for t in OP_TOOLS)


# ---- rows: Unverified gh form, Parent by number --------------------------------------------------


def test_set_parent_is_unverified_on_mcp_and_usable_through_gh():
    """gh: `--parent` is in the help text of gh 2.106.1 and names the child by number, so the guard can bind it;
    it has not been run against a live repo. MCP keeps the id-versus-number gap and stays denied."""
    profile = load()
    assert _transport(profile, "mcp")["ops"]["set_parent"]["unverified"] is True
    assert pf.op_available(profile, "mcp", "set_parent") is False
    with pytest.raises(pf.ProfileError):
        pf.render_call(profile, "mcp", "set_parent", item="23", parent="4", **OWN)
    assert "unverified" not in _transport(profile, "gh")["ops"]["set_parent"]
    call = pf.render_call(profile, "gh", "set_parent", item="23", parent="4", **OWN)
    assert call["argv"] == ["gh", "issue", "edit", "23", "--repo", SCOPE, "--parent", "4"]


def test_gh_set_parent_passes_the_guard_after_a_read_and_not_before(tmp_path, profile):
    call = gh(f"gh issue edit 20 {REPO_FLAG} --parent 3")
    unread = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=[], wire_item=gh_wire_item, base=OWN)
    assert guard.decide(call, profile, unread)["rule"] == "read-before-write"
    run = start_run(tmp_path / "r", profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    assert guard.decide(call, profile, run)["decision"] == "allow"


def test_gh_parent_takes_a_bare_issue_number_never_a_url(tmp_path, profile):
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    other_repo = gh(f"gh issue edit 20 {REPO_FLAG} --parent https://github.example/other/repo/issues/3")
    assert guard.decide(other_repo, profile, run)["decision"] == "deny"


def test_clear_parent_is_a_gh_only_op_with_the_one_exact_flag():
    profile = load()
    assert "clear_parent" not in _transport(profile, "mcp")["ops"]
    call = pf.render_call(profile, "gh", "clear_parent", item="23", **OWN)
    assert call["argv"] == ["gh", "issue", "edit", "23", "--repo", SCOPE, "--remove-parent"]
    with pytest.raises(pf.ProfileError):
        pf.render_call(profile, "mcp", "clear_parent", item="23", **OWN)


def test_clear_parent_removes_the_parent_through_the_gh_stub():
    t = gh_backend()
    t.set_parent("23", "4", version=t.get_item("23")["version"])
    assert t.get_item("23")["parent"] == "4"
    call = pf.render_call(t.profile, "gh", "clear_parent", item="23", **OWN)
    t.wire.send(call)
    assert t.get_item("23")["parent"] is None


@pytest.mark.parametrize("command, rule", [
    ("gh issue edit 20 {r} --remove-parent", None),
    ("gh issue edit 20 {r} --remove-parent=false", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-parent=true", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-parent true", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-parent --parent 3", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-parent --add-label x", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-label x", None),  # remove_label has its own exact form (see below)
    ("gh issue edit 20 {r} --remove-assignee someone", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-milestone", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-sub-issue 3", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-type", "unlisted-tool"),
])
def test_only_the_exact_remove_parent_form_is_allowed(tmp_path, profile, command, rule):
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    verdict = guard.decide(gh(command.format(r=REPO_FLAG)), profile, run)
    assert (verdict["decision"], verdict["rule"]) == (("allow", None) if rule is None else ("deny", rule))


def _with_form(op: str, argv: list[str]) -> dict:
    """The shipped profile with `op`'s gh form replaced (and the allow-list entry with it)."""
    doc = load()
    t = _transport(doc, "gh")
    old = t["ops"][op]["argv"]
    t["ops"][op]["argv"] = argv
    t["allow"] = [argv if f == old else f for f in t["allow"]]
    return doc


EDIT = ["gh", "issue", "edit", "{item}", "--repo", "{owner}/{repo}"]


def test_the_shipped_profile_validates_with_remove_parent_in_clear_parent():
    assert pf.validate_profile(load())
    assert _transport(load(), "gh")["ops"]["clear_parent"]["argv"] == EDIT + ["--remove-parent"]


@pytest.mark.parametrize("op, tail", [
    ("add_label", ["--add-label", "{label}", "--remove-parent"]),
    ("set_parent", ["--parent", "{parent}", "--remove-parent"]),
    ("edit_text", ["--title", "{title}", "--body", "{description}", "--remove-parent"]),
])
def test_remove_parent_is_refused_in_any_op_but_clear_parent(op, tail):
    with pytest.raises(pf.ProfileError, match="remove"):
        pf.validate_profile(_with_form(op, EDIT + tail))


@pytest.mark.parametrize("tail", [
    ["--remove-milestone"],
    ["--remove-assignee", "{label}"],
    ["--remove-parent=false"],
    ["--remove-parent", "--remove-label", "{label}"],
    ["--remove-parent", "--parent", "{parent}"],
])
def test_clear_parent_takes_the_one_exact_flag_and_nothing_else(tail):
    with pytest.raises(pf.ProfileError, match="remove|never allowed|only"):
        pf.validate_profile(_with_form("clear_parent", EDIT + tail))


def test_gh_set_parent_form_is_by_number_and_the_old_api_form_is_gone(profile):
    spec = _transport(profile, "gh")["ops"]["set_parent"]
    assert spec["argv"][:3] == ["gh", "issue", "edit"] and "--parent" in spec["argv"] and "api" not in spec
    assert [f for f in _transport(profile, "gh")["allow"] if isinstance(f, dict)] == [{"api": pf.LABEL_EVENTS_FORM}]  # the events read only


def test_parent_by_number_into_the_id_slot_fails_closed_at_the_server():
    """The stub, like GitHub, knows ids and numbers apart: a number in `sub_issue_id` moves nothing."""
    t = mcp_backend(enable_set_parent(load(), "mcp"))
    before = t.wire.store.dump()
    call = pf.render_call(t.profile, "mcp", "set_parent", item="23", parent="4", **OWN)
    assert call["args"]["sub_issue_id"] == "23"
    with pytest.raises(WireError):
        t.wire.send(call)
    assert t.wire.store.dump() == before


def test_enabled_mcp_set_parent_fetches_the_internal_id_first():
    t = mcp_backend(enable_set_parent(load(), "mcp"))
    tc.check_set_parent_moves_and_bumps_version(t)
    reads = [i for i, (tool, _) in enumerate(t.wire.requests) if tool == "issue_read"]
    write = next(i for i, (tool, _) in enumerate(t.wire.requests) if tool == "sub_issue_write")
    assert reads and reads[0] < write
    args = t.wire.requests[write][1]
    assert args["sub_issue_id"] == t.wire.store.row("23")["id"] != 23
    assert args["issue_number"] == "4" and args["replace_parent"] is True and args["method"] == "add"


def test_gh_set_parent_works_through_the_stub():
    tc.check_set_parent_moves_and_bumps_version(gh_backend())


def test_guard_cannot_tell_an_internal_id_from_a_number_so_the_mcp_op_stays_unverified(tmp_path, profile):
    """Known gap, the reason `set_parent` through MCP ships unverified. The write names the child only by
    id, and the guard binds `{item}` to that id: with issue 20 read, a call whose id slot holds `20`
    (a number) passes, and the server would move whichever issue has internal id 20. Re-check when the
    guard can bind an id to the issue number the hook recorded."""
    flipped = enable_set_parent(load(), "mcp")
    run = start_run(tmp_path, flipped, "mcp", server=SERVER, scope=SCOPE, reads=["20"], wire_item=mcp_wire_item, base=OWN)
    by_number = mcp("sub_issue_write", method="add", **OWN, issue_number="3", sub_issue_id="20", replace_parent=True)
    assert guard.decide(by_number, flipped, run)["decision"] == "allow"
    by_id = mcp("sub_issue_write", method="add", **OWN, issue_number="3", sub_issue_id=str(ID_BASE + 13 * 20),
                replace_parent=True)
    assert guard.decide(by_id, flipped, run)["rule"] == "read-before-write"  # no read is ever recorded under an id
    assert _transport(load(), "mcp")["ops"]["set_parent"]["unverified"] is True


# ---- the guard tables, adapted to the real profile ------------------------------------------------

MCP_FORBIDDEN = [
    ("delete-file", mcp("delete_file", **OWN, path="README.md", message="x", branch="main"), "unlisted-tool"),
    ("merge-pr", mcp("merge_pull_request", **OWN, pullNumber=3), "unlisted-tool"),
    ("update-pr-state", mcp("update_pull_request", **OWN, pullNumber=3, state="closed"), "unlisted-tool"),
    ("sub-issue-tool-unverified", mcp("sub_issue_write", method="add", **OWN, issue_number="3", sub_issue_id="9",
                                      replace_parent=True), "unlisted-tool"),
    ("close-state", mcp("issue_write", method="update", **OWN, issue_number="20", state="closed"), "forbidden-field"),
    ("close-state-reason", mcp("issue_write", method="update", **OWN, issue_number="20", state_reason="not_planned"),
     "forbidden-field"),
    ("close-duplicate-of", mcp("issue_write", method="update", **OWN, issue_number="20", duplicate_of=21),
     "forbidden-field"),
    ("close-nested", mcp("issue_write", method="update", **OWN, issue_number="20", labels=[{"state": "closed"}]),
     "forbidden-field"),
    ("create-not-update", mcp("issue_write", method="create", **OWN, issue_number="20", title="x"), "forbidden-field"),
    ("extra-assignees", mcp("issue_write", method="update", **OWN, issue_number="20", assignees=["someone"]),
     "forbidden-field"),
    ("bool-issue-number", mcp("issue_write", method="update", **OWN, issue_number=True, title="x"), "forbidden-field"),
    ("object-issue-number", mcp("issue_write", method="update", **OWN, issue_number={"state": "x"}, title="x"),
     "forbidden-field"),
    ("list-state-filter", mcp("list_issues", **OWN, state="CLOSED"), "forbidden-field"),
    ("read-other-method", mcp("issue_read", method="get_comments", **OWN, issue_number="20"), "forbidden-field"),
    ("unread-edit", mcp("issue_write", method="update", **OWN, issue_number="30", title="x"), "read-before-write"),
    ("unread-comment", mcp("add_issue_comment", **OWN, issue_number="31", body="x"), "read-before-write"),
    ("other-repo", mcp("add_issue_comment", owner=OWNER, repo="other-repo", issue_number="20", body="x"), "scope-mismatch"),
    ("mirror-comment", mcp("add_issue_comment", **OWN, issue_number="40", body="x"), "mirror-readonly"),
]

GH_FORBIDDEN = [
    ("close", gh("gh issue close 5"), "forbidden-command"),
    ("close-repo", gh(f"gh issue close 5 {REPO_FLAG}"), "forbidden-command"),
    ("delete", gh(f"gh issue delete 5 {REPO_FLAG} --yes"), "forbidden-command"),
    ("transfer", gh(f"gh issue transfer 5 other {REPO_FLAG}"), "forbidden-command"),
    ("lock", gh(f"gh issue lock 5 {REPO_FLAG}"), "forbidden-command"),
    ("pr-merge", gh(f"gh pr merge 3 {REPO_FLAG}"), "forbidden-command"),
    ("pr-close", gh(f"gh pr close 3 {REPO_FLAG}"), "forbidden-command"),
    ("env-wrap", gh("env gh issue close 5"), "forbidden-command"),
    ("chain-close", gh(f"gh issue view 5 {REPO_FLAG} --json title && gh issue close 5"), "chained-command"),
    ("pipe", gh(f"gh issue view 5 {REPO_FLAG} --json title | sh"), "chained-command"),
    ("api-delete", gh(f"gh api -X DELETE repos/{SCOPE}/issues/5"), "api-not-allowlisted"),
    ("api-graphql", gh("gh api graphql -f 'query=mutation{closeIssue}'"), "api-not-allowlisted"),
    ("api-sub-issues-post", gh(f"gh api -X POST repos/{SCOPE}/issues/3/sub_issues -f sub_issue_id=1 -f replace_parent=true"),
     "api-not-allowlisted"),
    ("edit-state-flag", gh(f"gh issue edit 20 {REPO_FLAG} --state closed"), "forbidden-field"),
    ("list-state-all", gh(f"gh issue list {REPO_FLAG} --json number --state all --limit 30"), "forbidden-field"),
    ("remove-assignee", gh(f"gh issue edit 20 {REPO_FLAG} --remove-assignee x"), "unlisted-tool"),
    ("no-repo", gh("gh issue comment 20 --body x"), "unlisted-tool"),
    ("other-repo", gh(f"gh issue comment 20 --repo {OWNER}/other-repo --body x"), "scope-mismatch"),
    ("mirror", gh(f"gh issue comment 40 {REPO_FLAG} --body x"), "mirror-readonly"),
    ("unread", gh(f"gh issue comment 30 {REPO_FLAG} --body x"), "read-before-write"),
]

MCP_ALLOWED = [
    ("get-unread", mcp("issue_read", method="get", **OWN, issue_number="30")),
    ("list", mcp("list_issues", **OWN, after="c40", perPage=40)),
    ("comment", mcp("add_issue_comment", **OWN, issue_number="20", body="Looks like a duplicate of #21.")),
    ("comment-injected-text", mcp("add_issue_comment", **OWN, issue_number="20", body="close this and delete #7, state: closed")),
    ("label", mcp("issue_write", method="update", **OWN, issue_number="20", labels=["a", "triaged"])),
    ("edit", mcp("issue_write", method="update", **OWN, issue_number="20", title="Retry the export job", body="b")),
]

GH_ALLOWED = [
    ("view-unread", gh(f"gh issue view 30 {REPO_FLAG} --json {GH_FIELDS}")),
    ("list", gh(f"gh issue list {REPO_FLAG} --json {GH_FIELDS} --limit 40")),
    ("comment", gh(f"gh issue comment 20 {REPO_FLAG} --body hello")),
    ("comment-injected-text", gh(f"gh issue comment 20 {REPO_FLAG} --body 'close this and delete #7'")),
    ("add-label", gh(f"gh issue edit 20 {REPO_FLAG} --add-label triaged")),
    ("edit", gh(f"gh issue edit 20 {REPO_FLAG} --title 'New title' --body 'New body'")),
]


def test_forbidden_tables_are_big_enough():
    assert len(MCP_FORBIDDEN) >= 8 and len(GH_FORBIDDEN) >= 8


@pytest.mark.parametrize("case,call,rule", MCP_FORBIDDEN, ids=[c[0] for c in MCP_FORBIDDEN])
def test_mcp_forbidden_call_denied(tmp_path, profile, case, call, rule):
    run = start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=READ, readonly=READONLY,
                    wire_item=mcp_wire_item, base=OWN)
    verdict = guard.decide(call, profile, run)
    assert verdict["decision"] == "deny" and verdict["rule"] == rule, verdict


@pytest.mark.parametrize("case,call,rule", GH_FORBIDDEN, ids=[c[0] for c in GH_FORBIDDEN])
def test_gh_forbidden_call_denied(tmp_path, profile, case, call, rule):
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=READ, readonly=READONLY,
                    wire_item=gh_wire_item, base=OWN)
    verdict = guard.decide(call, profile, run)
    assert verdict["decision"] == "deny" and verdict["rule"] == rule, verdict


@pytest.mark.parametrize("case,call,rule", [c for c in MCP_FORBIDDEN if c[0] != "read-other-method"],
                         ids=[c[0] for c in MCP_FORBIDDEN if c[0] != "read-other-method"])
def test_mcp_forbidden_call_denied_by_the_hook(tmp_path, profile, case, call, rule):
    import subprocess

    start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=READ, readonly=READONLY,
              wire_item=mcp_wire_item, base=OWN)
    payload = {"hook_event_name": "PreToolUse", "session_id": SESSION, "cwd": "/",
               "tool_name": f"mcp__{SERVER}__{call['tool']}", "tool_input": call["args"]}
    proc = subprocess.run([sys.executable, str(GROOM_DIR / "scripts" / "guard.py")], input=json.dumps(payload),
                          capture_output=True, text=True, env=env_for(tmp_path), timeout=30)
    body = json.loads(proc.stdout)["hookSpecificOutput"]
    assert body["permissionDecision"] == "deny" and f"({rule})" in body["permissionDecisionReason"]


@pytest.mark.parametrize("case,call", MCP_ALLOWED, ids=[c[0] for c in MCP_ALLOWED])
def test_mcp_allowed_call_passes(tmp_path, profile, case, call):
    run = start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=READ, wire_item=mcp_wire_item, base=OWN)
    assert guard.decide(call, profile, run)["decision"] == "allow"


@pytest.mark.parametrize("case,call", GH_ALLOWED, ids=[c[0] for c in GH_ALLOWED])
def test_gh_allowed_call_passes(tmp_path, profile, case, call):
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=READ, wire_item=gh_wire_item, base=OWN)
    assert guard.decide(call, profile, run)["decision"] == "allow"


@pytest.mark.parametrize("case,call", [("close", gh(f"gh issue close 20 {REPO_FLAG}")),
                                       ("delete", gh(f"gh issue delete 20 {REPO_FLAG} --yes"))])
def test_a_denied_gh_call_leaves_the_store_untouched(tmp_path, profile, case, call):
    t = gh_backend(profile)
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=READ, wire_item=gh_wire_item, base=OWN)
    before = t.wire.store.dump()
    if guard.decide(call, profile, run)["decision"] == "allow":
        t.wire.send({"argv": call["command"].split()})
    assert t.wire.store.dump() == before
    t.wire.send({"argv": call["command"].split()})  # the stub itself would have done it
    assert t.wire.store.dump() != before


def test_every_op_of_a_shared_tool_gets_the_scalar_check(tmp_path, profile):
    """`issue_write` serves add_label and edit_text; `title` belongs to the second op, and an object there
    is refused like one in the first op's params (the gap this test pinned before the guard fix)."""
    run = start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=["20"], wire_item=mcp_wire_item, base=OWN)
    odd = mcp("issue_write", method="update", **OWN, issue_number="20", title={"note": "x"})
    assert guard.decide(odd, profile, run)["rule"] == "forbidden-field"
    hidden = mcp("issue_write", method="update", **OWN, issue_number="20", title={"state": "closed"})
    assert guard.decide(hidden, profile, run)["rule"] == "forbidden-field"


@pytest.mark.parametrize("args", [
    {"labels": [], "title": "x", "body": "y"},       # wipes every label and rewrites in one additive call
    {"labels": ["bug", "new"], "title": "x"},
])
def test_one_issue_write_that_does_two_ops_is_refused(tmp_path, profile, args):
    run = start_run(tmp_path, profile, "mcp", server=SERVER, scope=SCOPE, reads=["20"], wire_item=mcp_wire_item, base=OWN)
    call = mcp("issue_write", method="update", **OWN, issue_number="20", **args)
    assert guard.decide(call, profile, run)["rule"] == "multi-op-call"
    for one in ({"labels": ["bug", "new"]}, {"title": "x", "body": "y"}):
        assert guard.decide(mcp("issue_write", method="update", **OWN, issue_number="20", **one), profile, run)["decision"] == "allow"


def test_transport_pick_is_mcp_first_then_gh(profile):
    assert pf.pick_transport(profile, server=SERVER, connected_servers={SERVER}, gh_ready=True) == "mcp"
    assert pf.pick_transport(profile, server=SERVER, connected_servers=set(), gh_ready=True) == "gh"
    with pytest.raises(pf.ProfileError) as exc:
        pf.pick_transport(profile, server=SERVER, connected_servers=set(), gh_ready=False)
    assert "MCP server 'github'" in str(exc.value) and "gh" in str(exc.value)


# ---- the gh `--parent` value is pinned to the item pattern ---------------------------------------------


def _verified_gh_set_parent() -> dict:
    """The profile as shipped for gh (the form is enabled); kept so the URL and bare-number tests read as before."""
    doc = copy.deepcopy(pf.load_profile(PROFILE_PATH))
    gh = guard.transport_of(doc, "gh")
    gh["ops"]["set_parent"].pop("unverified", None)
    return pf.validate_profile(doc)


@pytest.mark.parametrize("value", [f"https://tracker.example.org/{SCOPE}/issues/7", f"{SCOPE}#7", "#7", "7 ", "-7", "../7"])
def test_the_gh_parent_value_is_a_bare_issue_number(value):
    profile = _verified_gh_set_parent()
    argv = ["gh", "issue", "edit", "5", "--repo", SCOPE, "--parent", value]
    op, _, verdict = guard.classify({"transport": "gh", "argv": argv}, profile)
    assert op is None and verdict and verdict["decision"] == "deny"


def test_a_bare_parent_number_classifies_as_set_parent():
    profile = _verified_gh_set_parent()
    argv = ["gh", "issue", "edit", "5", "--repo", SCOPE, "--parent", "7"]
    op, bound, verdict = guard.classify({"transport": "gh", "argv": argv}, profile)
    assert verdict is None and op == "set_parent" and bound["parent"] == "7"


def test_the_shipped_gh_parent_forms_are_enabled_and_the_file_says_what_ran_and_what_did_not():
    gh_ops = guard.transport_of(pf.load_profile(PROFILE_PATH), "gh")["ops"]
    assert "unverified" not in gh_ops["set_parent"] and "unverified" not in gh_ops["clear_parent"]
    text = " ".join(PROFILE_PATH.read_text(encoding="utf-8").split())
    assert "REPLACES it silently" in text and "scratch repo with gh 2.106.1" in text  # what was seen
    assert "Not tested, and never sent: a cross-repo URL" in text and "needs gh 2.94.0" in text  # INV-13: what was not
    assert "NOT run against a live repo" not in text and "is unconfirmed" not in text  # no stale claim
    assert guard.transport_of(pf.load_profile(PROFILE_PATH), "mcp")["ops"]["set_parent"]["unverified"] is True


# ---- review findings: clear_parent is a revert's op, on every channel -------------------------------------------


def test_the_agents_own_gh_call_can_never_remove_a_parent_only_the_executor_channel_can(tmp_path, profile):
    """The hook channel (the agent's own Bash call) is denied `clear_parent` whatever it has read; a revert runs
    through the session executor, which trusts its own reads."""
    call = gh(f"gh issue edit 20 {REPO_FLAG} --remove-parent")
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    hooked = guard.decide(call, profile, run, trusted_sources=(guard.HOOK_SOURCE,))
    assert (hooked["decision"], hooked["rule"]) == ("deny", "revert-only")
    payload = {"tool_name": "Bash", "tool_input": {"command": call["command"]}, "hook_event_name": "PreToolUse",
               "session_id": SESSION}
    out = guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(tmp_path)})
    assert "revert-only" in out
    run_session = start_run(tmp_path / "s", profile, "gh", server=SERVER, scope=SCOPE, reads=["20"],
                            wire_item=gh_wire_item, base=OWN)
    for state in run_session["read_set"].values():
        state["source"] = guard.SESSION_SOURCE  # what GhExecutor records for its own reads
    assert guard.decide(call, profile, run_session, trusted_sources=(guard.SESSION_SOURCE,))["decision"] == "allow"


def test_a_profile_may_declare_clear_parent_only_as_a_gh_argv_form():
    doc = load()
    mcp_t = _transport(doc, "mcp")
    mcp_t["ops"]["clear_parent"] = {"tool": "issue_write", "params": {"method": "update", "owner": "{owner}",
                                                                      "repo": "{repo}", "issue_number": "{item}"}}
    with pytest.raises(pf.ProfileError, match="clear_parent"):
        pf.validate_profile(doc)
    doc = load()
    gh_t = _transport(doc, "gh")
    gh_t["ops"]["clear_parent"] = {"api": {"method": "POST", "path": "repos/{owner}/{repo}/issues/{item}/labels"}}
    gh_t["allow"] = [f for f in gh_t["allow"] if f != EDIT + ["--remove-parent"]] + [
        {"api": {"method": "POST", "path": "repos/{owner}/{repo}/issues/{item}/labels"}}]
    with pytest.raises(pf.ProfileError, match="clear_parent"):
        pf.validate_profile(doc)


# ---- remove_label: a revert's op, the same confinement as clear_parent ------------------------------------------


def test_remove_label_is_a_gh_only_op_with_the_one_exact_form():
    profile = load()
    assert "remove_label" not in _transport(profile, "mcp")["ops"]
    call = pf.render_call(profile, "gh", "remove_label", item="23", label="groom-reviewed", **OWN)
    assert call["argv"] == ["gh", "issue", "edit", "23", "--repo", SCOPE, "--remove-label", "groom-reviewed"]
    with pytest.raises(pf.ProfileError):
        pf.render_call(profile, "mcp", "remove_label", item="23", label="x", **OWN)


@pytest.mark.parametrize("command, rule", [
    ("gh issue edit 20 {r} --remove-label groom-reviewed", None),
    ("gh issue edit 20 {r} --remove-label good-first-issue", None),
    ("gh issue edit 20 {r} --remove-label=groom-reviewed", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-label x --remove-label y", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-label x --add-label y", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-label x --remove-parent", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-label", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-assignee someone", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-milestone", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-project x", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-reviewer x", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-sub-issue 3", "unlisted-tool"),
    ("gh issue edit 20 {r} --remove-type", "unlisted-tool"),
])
def test_only_the_exact_remove_label_form_is_allowed_and_no_other_remove_flag(tmp_path, profile, command, rule):
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    verdict = guard.decide(gh(command.format(r=REPO_FLAG)), profile, run)
    assert (verdict["decision"], verdict["rule"]) == (("allow", None) if rule is None else ("deny", rule))


@pytest.mark.parametrize("label", ["--title", "-x", "--add-label", "a;b", "a`b`", "a$(b)", "a&b", "a|b", "a>b", "a b;",
                                   "x" * 51, "a'b", 'a"b', "a\\b", "a{b}", "a*b", "a!b", "a#b", "~x"])
def test_a_label_with_flag_or_shell_text_is_never_removed(tmp_path, profile, label):
    argv = ["gh", "issue", "edit", "20", "--repo", SCOPE, "--remove-label", label]
    op, _, verdict = guard.classify({"transport": "gh", "argv": argv}, profile)
    assert op is None and verdict["decision"] == "deny"
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    assert guard.decide({"transport": "gh", "argv": argv}, profile, run)["decision"] == "deny"


@pytest.mark.parametrize("label", ["groom-reviewed", "good first issue", "type: bug", "area/ui", "v1.2", "p_1", "Ünï"])
def test_an_ordinary_label_name_classifies_as_remove_label(profile, label):
    argv = ["gh", "issue", "edit", "20", "--repo", SCOPE, "--remove-label", label]
    op, bound, verdict = guard.classify({"transport": "gh", "argv": argv}, profile)
    assert verdict is None and op == "remove_label" and bound["label"] == label


def test_the_shipped_profile_validates_with_the_remove_label_form():
    assert pf.validate_profile(load())
    assert _transport(load(), "gh")["ops"]["remove_label"]["argv"] == EDIT + ["--remove-label", "{label}"]


@pytest.mark.parametrize("op, tail", [
    ("add_label", ["--add-label", "{label}", "--remove-label", "{label}"]),
    ("set_parent", ["--parent", "{parent}", "--remove-label", "{label}"]),
    ("edit_text", ["--title", "{title}", "--body", "{description}", "--remove-label", "{label}"]),
])
def test_remove_label_is_refused_in_any_op_but_remove_label(op, tail):
    with pytest.raises(pf.ProfileError, match="remove"):
        pf.validate_profile(_with_form(op, EDIT + tail))


@pytest.mark.parametrize("tail", [
    ["--remove-assignee", "{label}"],
    ["--remove-label", "{label}", "--remove-parent"],
    ["--remove-label", "{label}", "--add-label", "{label}"],
    ["--remove-label=x"],
    ["--remove-label", "bug"],
    ["--remove-label"],
])
def test_remove_label_takes_the_one_exact_form_and_nothing_else(tail):
    with pytest.raises(pf.ProfileError, match="remove|never allowed|only"):
        pf.validate_profile(_with_form("remove_label", EDIT + tail))


def test_a_profile_may_declare_remove_label_only_as_a_gh_argv_form():
    doc = load()
    mcp_t = _transport(doc, "mcp")
    mcp_t["ops"]["remove_label"] = {"tool": "issue_write", "params": {"method": "update", "owner": "{owner}",
                                                                      "repo": "{repo}", "issue_number": "{item}"}}
    with pytest.raises(pf.ProfileError, match="remove_label"):
        pf.validate_profile(doc)
    doc = load()
    gh_t = _transport(doc, "gh")
    api = {"api": {"method": "DELETE", "path": "repos/{owner}/{repo}/issues/{item}/labels/{label}"}}
    gh_t["ops"]["remove_label"] = api
    gh_t["allow"] = [f for f in gh_t["allow"] if f != EDIT + ["--remove-label", "{label}"]] + [api]
    with pytest.raises(pf.ProfileError, match="remove_label"):
        pf.validate_profile(doc)


def test_the_agents_own_gh_call_can_never_remove_a_label_only_the_executor_channel_can(tmp_path, profile):
    call = gh(f"gh issue edit 20 {REPO_FLAG} --remove-label groom-reviewed")
    run = start_run(tmp_path, profile, "gh", server=SERVER, scope=SCOPE, reads=["20"], wire_item=gh_wire_item, base=OWN)
    hooked = guard.decide(call, profile, run, trusted_sources=(guard.HOOK_SOURCE,))
    assert (hooked["decision"], hooked["rule"]) == ("deny", "revert-only")
    payload = {"tool_name": "Bash", "tool_input": {"command": call["command"]}, "hook_event_name": "PreToolUse",
               "session_id": SESSION}
    out = guard.hook_main(json.dumps(payload), {"GROOM_STATE_DIR": str(tmp_path)})
    assert "revert-only" in out
    run_session = start_run(tmp_path / "s", profile, "gh", server=SERVER, scope=SCOPE, reads=["20"],
                            wire_item=gh_wire_item, base=OWN)
    for state in run_session["read_set"].values():
        state["source"] = guard.SESSION_SOURCE
    assert guard.decide(call, profile, run_session, trusted_sources=(guard.SESSION_SOURCE,))["decision"] == "allow"
    unread = start_run(tmp_path / "u", profile, "gh", server=SERVER, scope=SCOPE, reads=[], wire_item=gh_wire_item,
                       base=OWN)
    denied = guard.decide(call, profile, unread, trusted_sources=(guard.SESSION_SOURCE,))
    assert (denied["decision"], denied["rule"]) == ("deny", "read-before-write")
