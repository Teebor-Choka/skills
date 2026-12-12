"""Tests for hooks/freehand-gate.py. Run: python3 -m pytest hooks/tests

The gate makes the `freehand` skill usable only on a model of the `reasoning` tier (tiers.json). It
watches two events: PreToolUse on the Skill tool, and UserPromptSubmit for a typed /freehand. It
fails closed for freehand and stays silent for everything else.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "freehand-gate.py")
PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")

OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
MAP = {"tiers": {"light": {"claude": "haiku"}, "execution": {"claude": "sonnet"},
                 "reasoning": {"claude": "opus", "codex": "TODO"}}}


def run_hook(payload=None, raw=None, env=None, args=()):
    return subprocess.run(
        [sys.executable, HOOK, *args],
        input=raw if raw is not None else json.dumps(payload),
        capture_output=True, text=True, timeout=20,
        env={**os.environ, "AGENT_HARNESS": "claude", **(env or {})},
    )


def assistant(model):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "model": model, "content": []}})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tiers = self.write("tiers.json", json.dumps(MAP))

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def transcript(self, *models, name="session.jsonl"):
        lines = ["not json", json.dumps({"type": "user", "message": {"content": "hi"}})]
        lines += [assistant(m) for m in models]
        return self.write(name, "\n".join(lines) + "\n")

    def skill_call(self, skill="freehand", transcript=None, **extra):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": {"skill": skill}, **extra}
        if transcript:
            payload["transcript_path"] = transcript
        return payload

    def prompt(self, text, transcript=None):
        payload = {"hook_event_name": "UserPromptSubmit", "prompt": text}
        if transcript:
            payload["transcript_path"] = transcript
        return payload

    def go(self, payload, **env):
        return run_hook(payload, env={"AGENT_TIERS_FILE": self.tiers, **env})

    def assert_silent(self, r):
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def assert_denied(self, r, *needles):
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual((out["hookEventName"], out["permissionDecision"]), ("PreToolUse", "deny"))
        for needle in needles:
            self.assertIn(needle, out["permissionDecisionReason"])
        self.assertIn("freehand", out["permissionDecisionReason"])

    def assert_blocked(self, r, *needles):
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        for needle in needles:
            self.assertIn(needle, out["reason"])


class TestSkillTool(Base):
    def test_reasoning_model_passes(self):
        self.assert_silent(self.go(self.skill_call(transcript=self.transcript(OPUS))))

    def test_plugin_prefixed_name_is_gated_too(self):
        self.assert_denied(self.go(self.skill_call("model:freehand", self.transcript(SONNET))), SONNET, "execution")

    def test_execution_model_is_refused_and_named(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.transcript(SONNET))),
                           SONNET, "execution", "reasoning", "opus")

    def test_light_model_is_refused(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.transcript(HAIKU))), HAIKU, "light")

    def test_model_outside_the_map_is_refused(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.transcript("claude-fable-5-2"))),
                           "claude-fable-5-2", "not in the tier map")

    def test_one_million_context_suffix_still_matches(self):
        self.assert_silent(self.go(self.skill_call(transcript=self.transcript("claude-opus-5-5[1m]"))))

    def test_latest_assistant_message_decides(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.transcript(OPUS, SONNET))), SONNET)
        self.assert_silent(self.go(self.skill_call(transcript=self.transcript(SONNET, OPUS))))

    def test_synthetic_entries_are_ignored(self):
        self.assert_silent(self.go(self.skill_call(transcript=self.transcript(OPUS, "<synthetic>"))))

    def test_no_transcript_means_unknown_and_refuses(self):
        self.assert_denied(self.go(self.skill_call()), "cannot tell", "AGENT_MODEL")

    def test_transcript_without_assistant_message_refuses(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.transcript())), "cannot tell")

    def test_unreadable_transcript_refuses(self):
        self.assert_denied(self.go(self.skill_call(transcript=self.tmp.name)), "cannot tell")

    def test_payload_model_field_is_used(self):
        self.assert_silent(self.go(self.skill_call(model=OPUS)))
        self.assert_denied(self.go(self.skill_call(model=SONNET)), SONNET)

    def test_agent_model_env_wins(self):
        t = self.transcript(OPUS)
        self.assert_denied(self.go(self.skill_call(transcript=t), AGENT_MODEL=SONNET), SONNET)
        self.assert_silent(self.go(self.skill_call(transcript=self.transcript(SONNET)), AGENT_MODEL=OPUS))

    def test_other_skills_and_lookalikes_are_ignored(self):
        t = self.transcript(HAIKU)
        for skill in ("tiers", "model:tiers", "freehandle", "my-freehand", ""):
            with self.subTest(skill=skill):
                self.assert_silent(self.go(self.skill_call(skill, t)))

    def test_other_tools_are_ignored(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"skill": "freehand"}}
        self.assert_silent(self.go(payload))


class TestSubagents(Base):
    def test_subagent_is_judged_by_its_own_transcript(self):
        parent = self.transcript(OPUS)
        self.write("session/subagents/agent-a1.jsonl", assistant(HAIKU) + "\n")
        self.assert_denied(self.go(self.skill_call(transcript=parent, agent_id="a1")), HAIKU)

    def test_subagent_on_reasoning_model_passes(self):
        parent = self.transcript(SONNET)
        self.write("session/subagents/agent-a2.jsonl", assistant(OPUS) + "\n")
        self.assert_silent(self.go(self.skill_call(transcript=parent, agent_id="a2")))

    def test_subagent_without_transcript_does_not_inherit_the_parent(self):
        parent = self.transcript(OPUS)
        self.assert_denied(self.go(self.skill_call(transcript=parent, agent_id="missing")), "cannot tell")


class TestTypedCommand(Base):
    def test_typed_command_on_weak_model_is_blocked(self):
        self.assert_blocked(self.go(self.prompt("/freehand fix the build", self.transcript(SONNET))),
                            SONNET, "reasoning")

    def test_prefixed_command_is_blocked(self):
        self.assert_blocked(self.go(self.prompt("/model:freehand", self.transcript(HAIKU))), HAIKU)

    def test_typed_command_on_reasoning_model_passes(self):
        self.assert_silent(self.go(self.prompt("/freehand fix the build", self.transcript(OPUS))))

    def test_first_prompt_without_history_is_blocked_with_a_reason(self):
        self.assert_blocked(self.go(self.prompt("/freehand")), "cannot tell")

    def test_other_prompts_are_ignored(self):
        t = self.transcript(HAIKU)
        for text in ("tell me about /freehand", "freehand", "/freehandle", "/tiers", "", "  hello  "):
            with self.subTest(text=text):
                self.assert_silent(self.go(self.prompt(text, t)))


class TestFailClosed(Base):
    def check_map(self, content=None, env=None, needle="tier map"):
        path = self.tiers if content is None else self.write("m.json", content)
        r = run_hook(self.skill_call(transcript=self.transcript(OPUS)),
                     env={"AGENT_TIERS_FILE": path, **(env or {})})
        self.assert_denied(r, needle)

    def test_unreadable_map(self):
        self.check_map("{not json")

    def test_missing_map_file(self):
        r = run_hook(self.skill_call(transcript=self.transcript(OPUS)),
                     env={"AGENT_TIERS_FILE": os.path.join(self.tmp.name, "nope.json")})
        self.assert_denied(r, "tier map")

    def test_todo_for_harness(self):
        self.check_map(env={"AGENT_HARNESS": "codex"})

    def test_harness_without_a_reasoning_key(self):
        self.check_map(env={"AGENT_HARNESS": "opencode"})

    def test_map_without_reasoning_tier(self):
        self.check_map(json.dumps({"tiers": {"light": {"claude": "haiku"}}}))

    def test_broken_map_leaves_other_skills_alone(self):
        self.write("bad.json", "{not json")
        r = run_hook(self.skill_call("tiers", self.transcript(OPUS)),
                     env={"AGENT_TIERS_FILE": os.path.join(self.tmp.name, "bad.json")})
        self.assert_silent(r)

    def test_garbage_input_is_ignored(self):
        for raw in ("", "not json", "[]", "null", '{"tool_name": 5}', '{"hook_event_name": "UserPromptSubmit", "prompt": 5}'):
            with self.subTest(raw=raw):
                self.assert_silent(run_hook(raw=raw, env={"AGENT_TIERS_FILE": self.tiers}))


class TestCommandLine(Base):
    def test_reasoning_model_exits_zero(self):
        r = run_hook(raw="", env={"AGENT_TIERS_FILE": self.tiers}, args=("--model", OPUS))
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_weak_model_exits_one_with_the_reason_on_stderr(self):
        r = run_hook(raw="", env={"AGENT_TIERS_FILE": self.tiers}, args=("--model", SONNET))
        self.assertEqual(r.returncode, 1)
        self.assertIn("execution", r.stderr)
        self.assertIn("freehand", r.stderr)

    def test_no_model_exits_one(self):
        r = run_hook(raw="", env={"AGENT_TIERS_FILE": self.tiers}, args=("--model",))
        self.assertEqual(r.returncode, 1)


class TestWiring(unittest.TestCase):
    def manifest(self):
        with open(os.path.join(PLUGIN, "hooks", "manifest.json")) as f:
            return {h["id"]: h for h in json.load(f)["hooks"]}

    def test_both_events_are_wired_and_block(self):
        hooks = self.manifest()
        tool, prompt = hooks["freehand-gate"], hooks["freehand-gate-prompt"]
        self.assertEqual((tool["event"], tool.get("matcher"), tool["enforce"]), ("tool.before", "Skill", "block"))
        self.assertEqual((prompt["event"], prompt["enforce"]), ("prompt.submit", "block"))
        self.assertEqual(tool["script"], prompt["script"])

    def test_rendered_hooks_cover_both_events(self):
        with open(os.path.join(PLUGIN, "hooks", "hooks.json")) as f:
            rendered = json.load(f)["hooks"]
        pre = [m for g in rendered.get("PreToolUse", []) for m in [g["matcher"]] if m == "Skill"]
        self.assertEqual(pre, ["Skill"])
        commands = json.dumps(rendered.get("UserPromptSubmit", []))
        self.assertIn("freehand-gate.py", commands)


class TestSkillText(unittest.TestCase):
    def test_skill_is_short_and_declares_the_gate(self):
        path = os.path.join(PLUGIN, "skills", "freehand", "SKILL.md")
        with open(path) as f:
            text = f.read()
        front, _, body = text[4:].partition("\n---\n")
        self.assertIn("name: freehand", front)
        self.assertIn("reasoning", front)
        self.assertLessEqual(len(body.split()), 220)
        self.assertIn("microsoft/FreeHand", body)


if __name__ == "__main__":
    unittest.main()
