"""A Kaneo server double with the reply shapes the live @kaneo/mcp 0.1.14 gave, and the agent plus hook around it.

Ids and text are synthetic. `LiveKaneo.call` answers a tool call with the Python value the JSON text block
holds; `Agent.run_batch` plays the agent: each planned call goes through the hook's PreToolUse, the fake, and the
hook's PostToolUse (which stores the reply), exactly as in a session. Shapes not seen live are marked UNVERIFIED in
`references/adapter-kaneo.md`: the related pages (`relatedPage` >= 2 carry the labels of the page's tasks), the
comment reply, and the archived and planned lists.
"""

from __future__ import annotations

import json
import math

import guard

PROJECT = "proj0000000000000000000001"
PAGE_SIZE = 50  # the live server default; its maximum is 100


def tid(n: int) -> str:
    return f"cm0task{n:018d}"


def task(n: int, *, column: str = "open", labels=(), description: str | None = None, deferred: bool = False, **extra) -> dict:
    return {"id": tid(n), "title": f"Task {n}", "description": f"Problem {n}. Done when it works." if description is None else description,
            "descriptionDeferred": deferred, "column": column, "labels": list(labels), "assignee": extra.pop("assignee", "Example Owner"),
            "createdAt": extra.pop("createdAt", "2026-11-01T10:00:00.000Z"), **extra}


def relation(rid: str, source: int, target: int, kind: str = "subtask") -> dict:
    return {"id": rid, "sourceTaskId": tid(source), "targetTaskId": tid(target), "relationType": kind,
            "createdAt": "2026-11-01T10:00:00.000Z", "sourceTask": {"id": tid(source)}, "targetTask": {"id": tid(target)}}


class LiveKaneo:
    def __init__(self, tasks, relations=(), comments=None, *, label_chunk: int = 100, archived=(), planned=()):
        self.tasks = list(tasks)
        self.relations = [dict(r) for r in relations]
        self.comments = dict(comments or {})
        self.label_chunk = label_chunk
        self.archived, self.planned = list(archived), list(planned)
        self.calls: list[tuple[str, dict]] = []

    def _row(self, t: dict, related: int) -> dict:
        labels = t["labels"][(related - 1) * self.label_chunk: related * self.label_chunk]
        return {"id": t["id"], "isSubtask": False, "title": t["title"], "number": t.get("number", 1),
                "description": None if t["descriptionDeferred"] else t["description"],
                "descriptionDeferred": t["descriptionDeferred"], "status": t["column"], "priority": "no-priority",
                "createdAt": t["createdAt"], "userId": t.get("userId", "user0000000000000000001"), "assigneeName": t["assignee"],
                "projectId": PROJECT, "subtaskCounts": {"completed": 0, "total": 0},
                "labels": [{"id": f"lab{n:021d}", "name": name} for n, name in enumerate(labels)], "externalLinks": []}

    def call(self, tool: str, args: dict):
        self.calls.append((tool, dict(args)))
        if tool == "list_tasks":
            page, limit, related = int(args.get("page", 1)), int(args.get("limit", PAGE_SIZE)), int(args.get("relatedPage", 1))
            chunk = self.tasks[(page - 1) * limit: page * limit]
            columns = []
            for name in dict.fromkeys(t["column"] for t in chunk):
                columns.append({"id": f"col-{name}", "columnId": f"col-{name}", "slug": name, "name": name, "position": 0,
                                "isFinal": name == "done", "tasks": [self._row(t, related) for t in chunk if t["column"] == name]})
            longest = max([len(t["labels"]) for t in self.tasks] + [0])
            return {"data": {"id": args["projectId"], "name": "Example", "slug": "example", "columns": columns,
                             "archivedTasks": [self._row(t, 1) for t in self.archived],
                             "plannedTasks": [self._row(t, 1) for t in self.planned]},
                    "pagination": {"total": len(self.tasks), "page": page, "pageSize": limit,
                                   "totalPages": math.ceil(len(self.tasks) / limit), "relatedPage": related,
                                   "relatedPageSize": self.label_chunk,
                                   "relatedTotalPages": max(1, math.ceil(longest / self.label_chunk))}}
        if tool == "get_task_relations":
            return [r for r in self.relations if args["taskId"] in (r["sourceTaskId"], r["targetTaskId"])]
        if tool == "list_task_comments":
            return self.comments.get(args["taskId"], [])
        if tool == "get_task":
            t = next(t for t in self.tasks if t["id"] == args["taskId"])
            return dict(self._row(t, 1), description=t["description"], columnId=f"col-{t['column']}")
        raise AssertionError(f"the double does not answer {tool}")

    def count(self, tool: str) -> int:
        return sum(1 for t, _ in self.calls if t == tool)


SPILL_TEXT = "Error: result exceeds maximum allowed tokens. Output has been saved to /tmp/spill.txt"  # what the host returns


def is_raw(reply) -> bool:
    """A reply the double returns as it is (an `isError` response, or the host's spill notice), not wrapped in text blocks."""
    return (isinstance(reply, dict) and reply.get("isError") is True) or (isinstance(reply, list) and reply[:1] == [{"type": "text", "text": SPILL_TEXT}])


def blocks(value) -> list:
    return [{"type": "text", "text": json.dumps(value)}]


class Agent:
    """The agent and the hook around a LiveKaneo: the part of a session `groom.py step` does not do itself."""

    def __init__(self, state_dir, server: LiveKaneo, *, session_id: str | None = None):
        self.env = {"GROOM_STATE_DIR": str(state_dir)}
        self.server, self.session_id = server, session_id

    def _payload(self, event: str, tool: str, args: dict, **extra) -> str:
        doc = {"hook_event_name": event, "tool_name": f"mcp__kaneo__{tool}", "tool_input": args,
               "mcp_server": {"name": "kaneo", "source": "user"}, **extra}
        if self.session_id:
            doc["session_id"] = self.session_id
        return json.dumps(doc)

    def run_call(self, tool: str, args: dict):
        denied = guard.hook_main(self._payload("PreToolUse", tool, args), self.env)
        assert denied == "", denied
        reply = self.server.call(tool, args)
        guard.hook_main(self._payload("PostToolUse", tool, args, tool_response=reply if is_raw(reply) else blocks(reply)), self.env)
        return reply

    def run_batch(self, calls) -> None:
        for c in calls:
            self.run_call(c["tool"], c["args"])
