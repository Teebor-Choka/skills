#!/usr/bin/env python3
"""UserPromptSubmit + PreToolUse(file.edit) hook: nudge visual-first schematics on structural topics.

Stays completely silent on routine prompts, slash commands, or when disabled via
ATLAS_VISUAL_MODE=off or .agents/atlas/config.yaml (`visual_mode: off`). Throttles PreToolUse file
nudges to once per session so editing many infra/workflow files does not repeat the same line.
Always exits 0 and fails open on malformed input.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

PROMPT_TRIGGER_RE = re.compile(
    r"\b("
    r"architect(?:ure|ural)?|topology|schematic|diagram|system design|data flow|call graph|"
    r"infra(?:structure)?|devops|terraform|opentofu|tofu|kubernetes|k8s|argocd|headscale|traefik|"
    r"nixos|proxmox|talos|network plane|trust boundary|blast radius|rollout|migration|"
    r"ows|metadata\.org|workflow schema|floor|escalation|decision tree|adr|work package"
    r")\b"
    r"|(?:^|[\s`\"'])(?:tf|k8s|nix)/|\.agents/(?:workflows|atlas)/|docs/(?:decisions|design)/",
    re.IGNORECASE,
)

PATH_TRIGGER_RE = re.compile(
    r"(?:^|/)(?:tf|k8s|nix)/|"
    r"(?:^|/)\.agents/workflows/|"
    r"(?:^|/)\.agents/atlas/topology\.json$|"
    r"(?:^|/)docs/(?:decisions|design)/|"
    r"(?:^|/)docs/(?:overview|spec|process)\.md$",
    re.IGNORECASE,
)

SLASH_CMD_RE = re.compile(r"^\s*/[\w:-]+(?:\s|$)")
YAML_MODE_RE = re.compile(r"^\s*visual_mode\s*:\s*[\"']?(off|auto|strict)[\"']?\s*(?:#.*)?$", re.MULTILINE)
MARKER_TTL = 4 * 3600

NUDGE_MESSAGE = (
    "Visual-first mode (organization:atlas): lead with a <=68-col vertical box diagram inline "
    "(<=8 nodes), or render a clickable per-repo/branch /tmp HTML view with atlas's render_view.py; "
    "do not repeat the diagram in prose."
)


def safe_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value)).lstrip(".") or "nosession"


def read_visual_mode(cwd: str | None) -> str:
    env_mode = os.environ.get("ATLAS_VISUAL_MODE", "").strip().lower()
    if env_mode in ("off", "auto", "strict"):
        return env_mode

    if not cwd:
        return "auto"

    base = Path(cwd) / ".agents" / "atlas"
    yaml_cfg = base / "config.yaml"
    if yaml_cfg.is_file():
        try:
            match = YAML_MODE_RE.search(yaml_cfg.read_text(encoding="utf-8", errors="replace"))
            if match:
                return match.group(1).lower()
        except OSError:
            pass
    json_cfg = base / "config.json"
    if json_cfg.is_file():
        try:
            data = json.loads(json_cfg.read_text(encoding="utf-8"))
            mode = str(data.get("visual_mode", "")).strip().lower()
            if mode in ("off", "auto", "strict"):
                return mode
        except (OSError, ValueError):
            pass
    return "auto"


def marker_fresh(path: str) -> bool:
    try:
        return time.time() - os.path.getmtime(path) < MARKER_TTL
    except OSError:
        return False


def touch_marker(path: str) -> bool:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
        os.close(fd)
        return True
    except OSError:
        return False


def should_nudge(payload: dict) -> tuple[bool, str]:
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    mode = read_visual_mode(cwd)
    if mode == "off":
        return False, ""

    # PreToolUse (file.edit)
    tool_name = payload.get("tool_name")
    if isinstance(tool_name, str) and tool_name:
        file_path = (payload.get("tool_input") or {}).get("file_path")
        if not isinstance(file_path, str) or not PATH_TRIGGER_RE.search(file_path):
            return False, ""
        session = safe_id(payload.get("session_id") or "nosession")
        marker = os.path.join(os.environ.get("TMPDIR") or "/tmp", f"atlas-visual-edit-{session}")
        if marker_fresh(marker):
            return False, ""
        if not touch_marker(marker):
            return False, ""
        return True, "PreToolUse"

    # UserPromptSubmit
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or SLASH_CMD_RE.match(prompt):
        return False, ""
    if mode == "strict" and len(prompt.split()) >= 3:
        return True, "UserPromptSubmit"
    if PROMPT_TRIGGER_RE.search(prompt):
        return True, "UserPromptSubmit"
    return False, ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
    except Exception:
        return 0

    fire, event_name = should_nudge(payload)
    if not fire:
        return 0

    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": NUDGE_MESSAGE,
        }
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
