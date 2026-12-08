"""Antigravity plugin, agent, command and hook-payload compatibility checks across the public marketplace."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VALID_TIERS = {"light", "execution", "reasoning"}
VALID_AGY_MODELS = {"inherit", "flash_lite", "flash", "pro"}
KNOWN_TOOLS = {
    # Claude tool names translated by agent-env's antigravity-plugin-lib.nix
    "Read",
    "Edit",
    "MultiEdit",
    "Write",
    "Bash",
    "Grep",
    "Glob",
    "WebFetch",
    "WebSearch",
    "Agent",
    "AskUserQuestion",
    "SendMessage",
    "ScheduleWakeup",
    "CronCreate",
    # Native Antigravity tool names
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "search_web",
    "invoke_subagent",
    "ask_question",
    "send_message",
    "schedule",
}


def load_marketplace():
    return json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))


def dir_plugins():
    out = []
    for entry in load_marketplace()["plugins"]:
        src = entry.get("source", "")
        rel = src[2:] if src.startswith("./") else src
        if rel:
            out.append((entry["name"], ROOT / rel))
    return out


def parse_frontmatter(path: Path):
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path}: missing YAML frontmatter"
    end = text.find("\n---\n", 4)
    assert end > 0, f"{path}: unclosed YAML frontmatter"
    fm = yaml.safe_load(text[4:end])
    assert isinstance(fm, dict), f"{path}: frontmatter must be a YAML mapping"
    return fm


def test_plugin_names_match_antigravity_schema():
    names = [p["name"] for p in load_marketplace()["plugins"]]
    assert names, "marketplace must declare plugins"
    for name in names:
        assert KEBAB_RE.match(name), f"plugin {name!r} violates Antigravity kebab-case schema"


def test_bundled_agents_translate_cleanly_to_antigravity():
    agent_files = []
    for pname, pdir in dir_plugins():
        adir = pdir / "agents"
        if not adir.is_dir():
            continue
        for md in sorted(adir.glob("*.md")):
            agent_files.append((pname, md))
            fm = parse_frontmatter(md)
            assert isinstance(fm.get("name"), str) and KEBAB_RE.match(fm["name"]), f"{md}: invalid agent name"
            assert isinstance(fm.get("description"), str) and fm["description"].strip(), f"{md}: missing description"
            if "tier" in fm:
                assert fm["tier"] in VALID_TIERS, f"{md}: unknown tier {fm['tier']!r}"
            if "model" in fm:
                assert fm["model"] in VALID_AGY_MODELS, f"{md}: unknown Antigravity model {fm['model']!r}"
            if "tools" in fm:
                raw = fm["tools"]
                tools = [t.strip() for t in raw.split(",") if t.strip()] if isinstance(raw, str) else list(raw)
                assert tools, f"{md}: empty tools field"
                unknown = [t for t in tools if t not in KNOWN_TOOLS]
                assert not unknown, f"{md}: unmapped tool(s) for Antigravity: {unknown}"
    assert agent_files, "expected at least one bundled agent across marketplace plugins"


def test_bundled_commands_convert_to_skills_without_colliding():
    for pname, pdir in dir_plugins():
        cdir = pdir / "commands"
        if not cdir.is_dir():
            continue
        for md in sorted(cdir.glob("*.md")):
            stem = md.stem
            assert KEBAB_RE.match(stem), f"{md}: command filename must be kebab-case for Antigravity skill conversion"
            fm = parse_frontmatter(md)
            assert isinstance(fm.get("description"), str) and fm["description"].strip(), (
                f"{md}: command must declare description for Antigravity skill conversion"
            )
            assert not (pdir / "skills" / stem / "SKILL.md").exists(), (
                f"{pname}: command {stem}.md collides with existing skill skills/{stem}/SKILL.md"
            )


def test_hook_manifests_reference_executable_scripts():
    manifests = []
    for pname, pdir in dir_plugins():
        mpath = pdir / "hooks" / "manifest.json"
        if not mpath.is_file():
            continue
        manifests.append(pname)
        data = json.loads(mpath.read_text(encoding="utf-8"))
        hooks = data.get("hooks", [])
        assert hooks, f"{mpath}: empty hooks list"
        for h in hooks:
            script = pdir / h["script"]
            assert script.is_file(), f"{pname}/{h['id']}: missing hook script {script}"
            assert os.access(script, os.X_OK), f"{pname}/{h['id']}: hook script not executable: {script}"
    assert manifests, "expected hook manifests in public plugins"


def test_git_guard_accepts_antigravity_translated_run_command_payload(tmp_path):
    script = ROOT / "engineering" / "tools" / "git" / "hooks" / "git-guard"
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "agy-conv-1",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {
            "CommandLine": "git add -A",
            "command": "git add -A",
        },
    }
    res = subprocess.run(
        [sys.executable, str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_secret_read_guard_accepts_antigravity_translated_payloads(tmp_path):
    script = ROOT / "ai" / "harness" / "hooks" / "secret-read-guard"
    for tool_name, tool_input in (
        ("Read", {"Path": str(tmp_path / ".env"), "file_path": str(tmp_path / ".env")}),
        ("Bash", {"CommandLine": "cat .env", "command": "cat .env"}),
    ):
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": "agy-conv-2",
            "cwd": str(tmp_path),
            "tool_name": tool_name,
            "tool_input": tool_input,
        }
        res = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
        out = json.loads(res.stdout)
        assert out["hookSpecificOutput"]["permissionDecision"] == "ask", (tool_name, out)
