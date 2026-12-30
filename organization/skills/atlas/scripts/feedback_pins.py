#!/usr/bin/env python3
"""Node-anchored human feedback pins stored under .agents/atlas/feedback.jsonl (Phase 5).

Standard library only (Python 3.11+). Append-only, hash-chained JSONL log (mode 0600 in 0700 dir,
O_NOFOLLOW symlink-safe, fcntl file lock). Never auto-signs gates, never merges PRs, and never
edits repository source files.
"""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

import atlas_ir

VALID_PIN_KINDS = frozenset({"approve", "flag", "question", "change-request", "promote-adr", "promote-memory"})
MAX_NOTE_LEN = 1000
MAX_PIN_BODY = 4096
MAX_LOG_BYTES = 10 * 1024 * 1024


class PinChainBroken(Exception):
    """Raised when feedback.jsonl's SHA-256 hash chain does not verify."""


def pins_path(workspace: Path) -> Path:
    return workspace / ".agents" / "atlas" / "feedback.jsonl"


def _hash_entry(prev: str, entry: dict[str, Any]) -> str:
    payload = json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + "\n" + payload).encode("utf-8")).hexdigest()


def read_pins(path: Path, *, node_id: str | None = None) -> dict[str, Any]:
    """Read and verify the hash chain of feedback.jsonl without following symlinks."""
    if path.is_symlink():
        raise ValueError(f"refusing symlink pins file: {path}")
    if not path.exists():
        return {"seq": 0, "prev": "0" * 64, "pins": [], "broken": False}

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing non-regular pins file: {path}")
        if st.st_size > MAX_LOG_BYTES:
            raise ValueError(f"pins file exceeds {MAX_LOG_BYTES} byte limit")
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            fd = -1
            raw = fh.read(MAX_LOG_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw.encode("utf-8")) > MAX_LOG_BYTES:
        raise ValueError(f"pins file exceeds {MAX_LOG_BYTES} byte limit")
    lines = raw.splitlines()

    pins: list[dict[str, Any]] = []
    prev = "0" * 64
    seq = 0
    broken = False
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            broken = True
            break
        if not isinstance(rec, dict) or rec.get("seq") != seq + 1 or rec.get("prev") != prev:
            broken = True
            break
        expected = _hash_entry(prev, rec)
        if rec.get("hash") != expected:
            broken = True
            break
        seq = rec["seq"]
        prev = expected
        if node_id is None or rec.get("node_id") == node_id:
            pins.append(rec)
    return {"seq": seq, "prev": prev, "pins": pins, "broken": broken}


def append_pin(
    workspace: Path,
    *,
    node_id: str,
    kind: str,
    note: str,
    author: str = "owner",
) -> dict[str, Any]:
    """Validate, secret-scrub, and append one hash-chained pin to .agents/atlas/feedback.jsonl."""
    if not atlas_ir.is_valid_uri(node_id):
        raise ValueError(f"invalid node_id URI: {node_id!r}")
    if kind not in VALID_PIN_KINDS:
        raise ValueError(f"invalid pin kind: {kind!r} (expected one of {sorted(VALID_PIN_KINDS)})")
    clean_note = atlas_ir.scrub_secrets(str(note or "").strip())
    if not clean_note or len(clean_note) > MAX_NOTE_LEN:
        raise ValueError(f"note must be 1..{MAX_NOTE_LEN} chars")

    target = pins_path(workspace)
    atlas_dir = target.parent
    if atlas_dir.is_symlink() or target.is_symlink():
        raise ValueError("refusing symlink under .agents/atlas/")
    atlas_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(atlas_dir, 0o700)

    lock_path = atlas_dir / ".feedback.lock"
    if lock_path.is_symlink():
        raise ValueError("refusing symlink lock file")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        state = read_pins(target)
        if state["broken"]:
            raise PinChainBroken("feedback.jsonl hash chain is broken; move it aside to start a new log")

        rec: dict[str, Any] = {
            "seq": state["seq"] + 1,
            "prev": state["prev"],
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "node_id": node_id,
            "kind": kind,
            "note": clean_note,
            "author": atlas_ir.scrub_secrets(str(author or "owner"))[:64],
        }
        rec["hash"] = _hash_entry(state["prev"], rec)
        line = json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n"
        if len(line.encode("utf-8")) > MAX_PIN_BODY:
            raise ValueError("serialized pin exceeds max size")

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fd = -1
                fh.write(line)
        finally:
            if fd >= 0:
                os.close(fd)
        return rec
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def export_agent_brief(workspace: Path) -> str:
    """Format pinned feedback as a concise markdown handoff brief for an active coding agent."""
    state = read_pins(pins_path(workspace))
    pins = state["pins"]
    if not pins:
        return "No Atlas feedback pins recorded."
    lines = ["# Atlas Feedback Pins", ""]
    for p in pins:
        lines.append(f"- **#{p['seq']} [{p['kind']}]** `{p['node_id']}` ({p['at']}): {p['note']}")
    return "\n".join(lines) + "\n"
