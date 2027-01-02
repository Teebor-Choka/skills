"""The L2 contract kit: drives any groom-connector/v1 connector with scripted replies and checks the rules every
connector follows (`skill-groom-impls/docs/connector-interface.md`, "Rules every connector follows").

`play` is the core's loop without the hook: plan, answer each planned call, plan again, until `Done`. A reply is
built by `answer(call) -> (kind, value, reason)`; the kit gives it an id and stores it under its call.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Callable

GROOM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GROOM_DIR / "scripts"))

import connector as cn  # noqa: E402

Answer = Callable[[cn.Call], "tuple[str, Any, str | None]"]


def ok(value: Any) -> tuple[str, Any, None]:
    return "ok", value, None


def play(conn: cn.Connector, ctx: cn.Ctx, answer: Answer, *, rounds: int = 60) -> tuple[cn.Done, list[tuple[cn.Call, ...]]]:
    """Returns the `Done` and the calls of every batch, in order."""
    replies: dict[str, cn.Reply] = {}
    batches: list[tuple[cn.Call, ...]] = []
    for batch in range(1, rounds + 1):
        out = conn.plan(ctx, replies)
        if isinstance(out, cn.Done):
            return out, batches
        batches.append(out.calls)
        for n, call in enumerate(out.calls, 1):
            kind, value, reason = answer(call)
            replies[cn.call_key(call)] = cn.Reply(f"b{batch}c{n}", call, kind, value, reason)
    raise AssertionError("the connector never finished")


def encode(done: cn.Done) -> str:
    return json.dumps(dataclasses.asdict(done), sort_keys=True, default=list)


def check_rules(conn: cn.Connector, ctx: cn.Ctx, answer: Answer, allowed_tools: set[str], *, repeat_ok: bool = False) -> cn.Done:
    """Runs the script twice and checks rules 1 (deterministic), 2 (no call twice), 5 (never widen) and the burst."""
    first, batches = play(conn, ctx, answer)
    second, _ = play(conn, ctx, answer)
    assert encode(first) == encode(second), "rule 1: the same replies gave different output"
    calls = [cn.call_key(c) for b in batches for c in b]
    assert repeat_ok or len(calls) == len(set(calls)), "rule 2: a call was planned twice"
    assert all(len(b) <= conn.capabilities().burst for b in batches), "a batch is over capabilities.burst"
    assert {c.tool for b in batches for c in b} <= allowed_tools, "rule 5: a call is outside the profile's allow list"
    return first
