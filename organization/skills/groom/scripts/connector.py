"""groom-connector/v1: the boundary between groom's tracker-neutral core and one tracker's MCP read planner.

A connector is a pure function of its inputs: it never runs a call, reads the clock (`Ctx.now` is the only time),
touches the file system or the guard state. The agent runs every call and the hook stores every reply; the core
applies what a connector returns (run steps, warnings, state). Design and the rules every connector follows:
`skill-groom-impls/docs/connector-interface.md`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

API = "groom-connector/v1"

RATE_LIMITED = "rate limited"  # how the `reason` of a rate-limit error reply starts (the hook writes it)
OVERSIZE = ("size limit", "too large")  # words in the `reason` of a refused reply that was over the size cap
MAX_ATTEMPTS = 2  # a rate-limited call is run again once: two runs in all

Item = dict[str, Any]  # the normalized item groom's checks read (`session.normalize_item` documents the keys)


@dataclass(frozen=True)
class Call:
    """One planned tracker call. `op` is the profile op it renders; the core forwards it as planned."""

    tool: str
    args: Mapping[str, Any]
    op: str = ""


def call_key(call: Call) -> str:
    """Two calls are the same call only when tool and arguments are equal. Twin of `guard.call_key`: keep them equal
    (a test pins it), or every reply lookup misses."""
    return json.dumps({"tool": call.tool, "args": call.args}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True)
class Reply:
    """What the hook stored for one call. `kind`: ok, error, refused (the hook or host withheld it) or malformed.
    A rate-limited error has a `reason` that starts with `RATE_LIMITED`."""

    id: str
    call: Call
    kind: str
    value: Any = None
    reason: str | None = None
    attempts: int = 1  # how many times the call was run in this run (a retry stores one more reply)


Replies = Mapping[str, Reply]  # by `call_key`; a call planned again later is answered by its newest reply


@dataclass(frozen=True)
class Ctx:
    """The run facts a planner may read. The core resolves all of them, including `now`."""

    scope: tuple[str, ...]
    budget: Mapping[str, int]  # max_items, max_pages
    vocabulary: tuple[str, ...]  # the labels that mark an epic
    now: str  # ISO timestamp with a UTC offset; the core always resolves it
    stale_days: int
    reply_ledger: int  # how many reply records one run may hold
    withheld_marker: str  # the text the hook leaves where it removed a secret


@dataclass(frozen=True)
class Capabilities:
    page_max_items: int
    burst: int  # calls per batch before the tracker rate-limits; the core also caps a batch at its own maximum
    reply_max_bytes: int | None = None  # the host's cap on one reply, when it has one
    key_format: str | None = None  # how a human writes an item key, e.g. "COM-{n}"
    update_time: str = "none"  # none | comments | activity | field: what tells when an item last changed
    ops: tuple[str, ...] = ()  # the write ops `render` offers


@dataclass(frozen=True)
class Needs:
    """The next batch of calls to run: at most `Capabilities.burst`, each distinct by tool and arguments."""

    calls: tuple[Call, ...]


@dataclass(frozen=True)
class Done:
    items: tuple[Item, ...]
    warnings: tuple[str, ...] = ()
    stats: Mapping[str, Any] = field(default_factory=dict)  # pages, truncated, comments_read: the core records them


class ConnectorError(Exception):
    """A connector cannot go on. The core maps each subclass to its own refusal."""


class ReplyUnusable(ConnectorError):
    """A stored reply cannot be used (error, refused, unparseable): the run has to be restarted."""


class OpNotOffered(ConnectorError):
    """`render` was asked for a write op the connector does not offer."""


class Connector(Protocol):
    api: str
    name: str

    def capabilities(self) -> Capabilities: ...

    def plan(self, ctx: Ctx, replies: Replies) -> Needs | Done: ...

    def render(self, op: str, item: Mapping[str, Any], args: Mapping[str, Any]) -> Call: ...  # writes; none offered yet


