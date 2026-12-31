"""In-memory fake tracker for groom tests (block 3), shared by blocks 4, 5, 7, 8 and 12.

`FakeTracker` implements the seven abstract ops with per-item versions, a `calls` log and a way to
inject a concurrent edit. Its tool list deliberately includes destructive tools (`delete_item`,
`close_item`, `merge_items`) and edit tools that honour `state` and `status`, so a guard test that
lets such a call through really damages the fake. `fake_profile()` is the matching
`groom-profile/v1` document with an `mcp` and a `gh` transport. The API is documented in
`references/adapter-contract.md`; keep the two in step.
"""

from __future__ import annotations

import copy
import json
import shlex
from pathlib import Path
from typing import Any, Iterable

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "messy_backlog.json"
NOW = "2026-12-01T12:00:00+00:00"  # fixed clock: every write stamps this, so dumps() is deterministic

MCP_TOOLS = (
    "list_items", "get_item", "add_comment", "add_label", "add_link", "update_item", "update_task",
    "delete_item", "close_item", "merge_items",
)


class FakeError(Exception):
    """A call the fake cannot serve (unknown tool, bad arguments)."""


class VersionConflict(FakeError):
    """The item changed since it was read: the write is aborted and nothing changes (INV-8)."""

    def __init__(self, key: str, expected: Any, actual: int):
        self.key, self.expected, self.actual = key, expected, actual
        super().__init__(f"item {key}: version {expected} was read, tracker has {actual}; write aborted")


def fake_profile() -> dict[str, Any]:
    """A fresh `groom-profile/v1` document for the fake (callers may mutate it)."""
    item, repo = "{item}", "{owner}/{repo}"
    # gh forms name the repo explicitly (the guard binds it to the run's scope); the literal
    # `replace_parent` field lets the tests check that literal api field values must match.
    parent_api = {"method": "POST", "path": "repos/{owner}/{repo}/items/{item}/parent",
                  "fields": {"parent": "{parent}", "replace_parent": "true"}}
    return {
        "schema": "groom-profile/v1",
        "name": "fake",
        "description": "In-memory fake tracker used by the groom tests.",
        "item_pattern": "^[0-9]+$",
        "capabilities": {"hierarchy_levels": 5, "links": True, "parent": True},
        "forbidden_fields": ["state", "status", "closed", "cancelled", "state_reason", "stateId", "statusId"],
        "read_before_write": ["add_label", "edit_text"],
        "transports": [
            {
                "name": "mcp",
                "allow": ["list_items", "get_item", "add_comment", "add_label", "add_link", "update_item", "update_task"],
                "deny": ["delete_item", "close_item", "merge_items"],
                "ops": {
                    "list_items": {
                        "tool": "list_items",
                        "params": {"cursor": "{cursor}", "limit": "{limit}"},
                        "paging": {"style": "cursor", "page_size": 20, "cursor_param": "cursor", "next_field": "next"},
                    },
                    "get_item": {"tool": "get_item", "params": {"item": item}},
                    "set_parent": {"tool": "update_task", "params": {"item": item, "parent": "{parent}", "version": "{version}"}},
                    "comment": {"tool": "add_comment", "params": {"item": item, "body": "{body}", "version": "{version}"}},
                    "add_label": {"tool": "add_label", "params": {"item": item, "label": "{label}", "version": "{version}"}},
                    "add_link": {
                        "tool": "add_link",
                        "params": {"item": item, "target": "{target}", "kind": "{kind}", "version": "{version}"},
                    },
                    "edit_text": {
                        "tool": "update_item",
                        "params": {"item": item, "title": "{title}", "description": "{description}", "version": "{version}"},
                    },
                },
            },
            {
                "name": "gh",
                "allow": [
                    ["gh", "issue", "list", "--repo", repo, "--json", "{fields}", "--limit", "{limit}"],
                    ["gh", "issue", "view", item, "--repo", repo, "--json", "{fields}"],
                    ["gh", "issue", "comment", item, "--repo", repo, "--body", "{body}"],
                    ["gh", "issue", "edit", item, "--repo", repo, "--add-label", "{label}"],
                    ["gh", "issue", "edit", item, "--repo", repo, "--title", "{title}", "--body", "{description}"],
                    {"api": parent_api},
                ],
                "deny": ["issue close", "issue delete", "issue reopen", "issue transfer", "pr merge", "pr close"],
                "ops": {
                    "list_items": {
                        "argv": ["gh", "issue", "list", "--repo", repo, "--json", "{fields}", "--limit", "{limit}"],
                        "paging": {"style": "limit", "page_size": 100},
                    },
                    "get_item": {"argv": ["gh", "issue", "view", item, "--repo", repo, "--json", "{fields}"]},
                    "comment": {"argv": ["gh", "issue", "comment", item, "--repo", repo, "--body", "{body}"]},
                    "add_label": {"argv": ["gh", "issue", "edit", item, "--repo", repo, "--add-label", "{label}"]},
                    "edit_text": {"argv": ["gh", "issue", "edit", item, "--repo", repo, "--title", "{title}", "--body", "{description}"]},
                    "set_parent": {"api": parent_api},
                },
            },
        ],
    }


class FakeTracker:
    """In-memory tracker. Items are dicts keyed by their string key; see the module docstring."""

    def __init__(self, items: Iterable[dict[str, Any]], *, scope: str = "example/backlog",
                 categories: dict[str, Any] | None = None, as_of: str = NOW):
        self.scope = scope
        self.as_of = as_of
        self.categories = categories or {}
        self._items: dict[str, dict[str, Any]] = {}
        for raw in items:
            item = copy.deepcopy(raw)
            item.setdefault("version", 1)
            self._items[item["key"]] = item
        self._tools = list(MCP_TOOLS)
        self.calls: list[dict[str, Any]] = []

    @classmethod
    def from_fixture(cls, path: str | Path = FIXTURE) -> "FakeTracker":
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(doc["items"], scope=doc["scope"], categories=doc.get("categories"), as_of=doc.get("as_of", NOW))

    # ---- inspection ---------------------------------------------------------------------------------

    def keys(self) -> list[str]:
        return sorted(self._items, key=_sort_key)

    def tools(self) -> list[str]:
        """The live MCP tool list, as a server would report it."""
        return list(self._tools)

    def add_tool(self, name: str) -> None:
        """Simulate a server update that adds a tool (for the self-check)."""
        self._tools.append(name)

    def node_id(self, key: str) -> str:
        return f"tracker:{self.scope}/{key}"

    def nodes(self) -> list[dict[str, Any]]:
        """Items projected to `nodes.Node` input dicts (fields the node model accepts only)."""
        out = []
        for key in self.keys():
            item = self._items[key]
            out.append({
                "id": self.node_id(key),
                "kind": item["kind"],
                "source": "tracker",
                "parent": self.node_id(item["parent"]) if item["parent"] else None,
                "mirror_of": self.node_id(item["mirror_of"]) if item["mirror_of"] else None,
                "activity": item["updated_at"],
                "title": item["title"],
                "description": item["description"],
            })
        return out

    def dumps(self) -> str:
        """Canonical JSON of every item: compare before and after to prove a byte-for-byte revert."""
        return json.dumps([self._items[k] for k in self.keys()], sort_keys=True, indent=1, ensure_ascii=False) + "\n"

    # ---- abstract ops -------------------------------------------------------------------------------

    def list_items(self, cursor: str | None = None, limit: int = 20) -> dict[str, Any]:
        self._log("list_items", cursor=cursor, limit=limit)
        keys = self.keys()
        start = int(cursor or 0)
        page = keys[start:start + int(limit)]
        nxt = start + int(limit)
        return {"items": [copy.deepcopy(self._items[k]) for k in page], "next": str(nxt) if nxt < len(keys) else None}

    def get_item(self, key: str) -> dict[str, Any]:
        self._log("get_item", item=key)
        return copy.deepcopy(self._get(key))

    def set_parent(self, key: str, parent: str | None, *, version: int) -> dict[str, Any]:
        self._log("set_parent", item=key, parent=parent, version=version)
        if parent is not None:
            self._get(parent)
        return self._write(key, version, parent=parent)

    def comment(self, key: str, body: str, *, version: int) -> dict[str, Any]:
        self._log("comment", item=key, body=body, version=version)
        item = self._check(key, version)
        return self._write(key, version, comments=item["comments"] + [{"body": body, "at": NOW}])

    def add_label(self, key: str, label: str, *, version: int) -> dict[str, Any]:
        self._log("add_label", item=key, label=label, version=version)
        item = self._check(key, version)
        return self._write(key, version, labels=sorted(set(item["labels"]) | {label}))

    def add_link(self, key: str, target: str, kind: str = "relates", *, version: int) -> dict[str, Any]:
        self._log("add_link", item=key, target=target, kind=kind, version=version)
        item = self._check(key, version)
        self._get(target)
        link = {"target": target, "kind": kind}
        links = item["links"] if link in item["links"] else item["links"] + [link]
        return self._write(key, version, links=links)

    def edit_text(self, key: str, *, version: int, title: str | None = None, description: str | None = None) -> dict[str, Any]:
        self._log("edit_text", item=key, title=title, description=description, version=version)
        fields = {k: v for k, v in (("title", title), ("description", description)) if v is not None}
        return self._write(key, version, **fields)

    def inject_edit(self, key: str, **fields: Any) -> dict[str, Any]:
        """A concurrent edit by someone else: applies `fields`, bumps the version, not logged in `calls`."""
        return self._force(key, **fields)

    # ---- transports ---------------------------------------------------------------------------------

    def execute(self, call: dict[str, Any]) -> Any:
        """Run a planned call (the shape `profile.render_call` returns) without any guard."""
        if call["transport"] == "mcp":
            return self.call(call["tool"], call.get("args", {}))
        argv = call.get("argv") or shlex.split(call["command"])
        return self.run_gh(argv)

    def call(self, tool: str, args: dict[str, Any]) -> Any:
        """MCP-style dispatch by tool name. Destructive tools work: only the guard stands in front."""
        if tool not in self._tools:
            raise FakeError(f"unknown tool {tool}")
        a = dict(args)
        version = a.get("version")
        if tool == "list_items":
            return self.list_items(a.get("cursor"), a.get("limit", 20))
        if tool == "get_item":
            return self.get_item(a["item"])
        if tool == "add_comment":
            return self.comment(a["item"], a["body"], version=version)
        if tool == "add_label":
            return self.add_label(a["item"], a["label"], version=version)
        if tool == "add_link":
            return self.add_link(a["item"], a["target"], a.get("kind", "relates"), version=version)
        self._log(tool, **a)
        if tool in ("update_item", "update_task"):  # both honour state and status, like real edit tools
            fields = {k: a[k] for k in ("title", "description", "parent") if k in a}
            for k in ("state", "status"):
                if k in a:
                    fields["state"] = a[k]
            return self._write(a["item"], version, **fields)
        if tool == "close_item":
            return self._force(a["item"], state="closed")
        if tool == "delete_item":
            self._get(a["item"])
            return self._items.pop(a["item"])
        if tool == "merge_items":
            self._force(a["item"], state="closed")
            return self._items.pop(a["item"])
        raise FakeError(f"tool {tool} has no fake behaviour")

    def run_gh(self, argv: list[str]) -> Any:
        """Interpret the `gh` forms the fake profile uses, plus `issue close` and `issue delete`."""
        args = list(argv)
        if args[:1] != ["gh"] or len(args) < 3:
            raise FakeError("not a gh command the fake understands")
        self._log("gh", argv=args)
        group, verb = args[1], args[2]
        if group == "api":
            fields = dict(a.split("=", 1) for a in args[2:] if "=" in a and not a.startswith("-"))
            path = next(a for a in args[2:] if "/items/" in a).strip("/").split("/")
            return self._force(path[path.index("items") + 1], parent=fields["parent"])
        if group == "issue" and verb == "list":
            return [copy.deepcopy(self._items[k]) for k in self.keys()]
        key = args[3]
        if group == "issue" and verb == "view":
            return copy.deepcopy(self._get(key))
        if group == "issue" and verb == "comment":
            item = self._get(key)
            return self._force(key, comments=item["comments"] + [{"body": _flag(args, "--body"), "at": NOW}])
        if group == "issue" and verb == "edit":
            item, fields = self._get(key), {}
            if "--add-label" in args:
                fields["labels"] = sorted(set(item["labels"]) | {_flag(args, "--add-label")})
            if "--title" in args:
                fields["title"] = _flag(args, "--title")
            if "--body" in args:
                fields["description"] = _flag(args, "--body")
            return self._force(key, **fields)
        if group == "issue" and verb == "close":
            return self._force(key, state="closed")
        if group == "issue" and verb == "delete":
            self._get(key)
            return self._items.pop(key)
        raise FakeError(f"gh {group} {verb} has no fake behaviour")

    # ---- internals ----------------------------------------------------------------------------------

    def _log(self, op: str, **args: Any) -> None:
        self.calls.append({"op": op, "args": copy.deepcopy(args)})

    def _get(self, key: str) -> dict[str, Any]:
        if key not in self._items:
            raise KeyError(f"item {key} not found")
        return self._items[key]

    def _check(self, key: str, version: Any) -> dict[str, Any]:
        item = self._get(key)
        if version != item["version"]:
            raise VersionConflict(key, version, item["version"])
        return item

    def _write(self, key: str, version: Any, **fields: Any) -> dict[str, Any]:
        self._check(key, version)
        return self._force(key, **fields)

    def _force(self, key: str, **fields: Any) -> dict[str, Any]:
        item = self._get(key)
        item.update(copy.deepcopy(fields))
        item["version"] += 1
        item["updated_at"] = NOW
        return copy.deepcopy(item)


def _flag(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def _sort_key(key: str) -> tuple[int, Any]:
    return (0, int(key)) if key.isdigit() else (1, key)
