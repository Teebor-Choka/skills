"""Tests for hooks/freehand-gate.py. Run: python3 -m pytest hooks/tests

The gate makes the `freehand` skill usable only on a model of the `reasoning` tier (tiers.json). It
watches two events: PreToolUse on the Skill tool, and UserPromptSubmit for a typed /freehand. It
fails closed for freehand and stays silent for everything else.
"""
import json
import os
import re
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
    base = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
    return subprocess.run(
        [sys.executable, HOOK, *args],
        input=raw if raw is not None else json.dumps(payload),
        capture_output=True, text=True, timeout=20,
        env={**base, "AGENT_HARNESS": "claude", **(env or {})},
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

    def test_model_switch_after_the_last_reply_makes_the_model_unknown(self):
        t = self.write("switch.jsonl", assistant(OPUS) + "\n" + json.dumps(
            {"type": "user", "message": {"role": "user", "content":
             "<command-name>/model</command-name>\n<command-args>sonnet</command-args>"}}) + "\n")
        self.assert_denied(self.go(self.skill_call(transcript=t)), "cannot tell")
        self.assert_blocked(self.go(self.prompt("/freehand", t)), "cannot tell")

    def test_a_reply_after_the_switch_settles_the_model_again(self):
        switch = json.dumps({"type": "user", "message": {"role": "user", "content":
                             "<command-name>/model</command-name>"}})
        t = self.write("switch2.jsonl", "\n".join([assistant(SONNET), switch, assistant(OPUS)]) + "\n")
        self.assert_silent(self.go(self.skill_call(transcript=t)))

    def test_prefix_case_whitespace_and_slash_variants_are_gated(self):
        t = self.transcript(SONNET)
        for skill in ("Freehand", " model:freehand ", "other:freehand", "/freehand", "FREEHAND"):
            with self.subTest(skill=skill):
                self.assert_denied(self.go(self.skill_call(skill, t)), SONNET)

    def test_prompt_variants_are_gated(self):
        t = self.transcript(SONNET)
        for text in ("  /freehand", "/Freehand x", "/other:freehand", "/freehand\nmore", "\n/freehand"):
            with self.subTest(text=text):
                self.assert_blocked(self.go(self.prompt(text, t)), SONNET)

    def test_invalid_utf8_and_deep_nesting_never_crash_the_gate(self):
        deep = '{"type":"assistant","message":' + "[" * 200000 + "\n"
        t = self.write("bad.jsonl", "")
        with open(t, "wb") as f:
            f.write(b'\xff\xfe {"type":"assistant"}\n' + deep.encode() + assistant(OPUS).encode() + b"\n")
        r = self.go(self.skill_call(transcript=t))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertTrue(r.stdout == "" or "deny" in r.stdout)

    def test_internal_error_still_denies(self):
        deep = '{"type":"assistant","message":' + "[" * 200000 + "}\n"
        t = self.write("deep.jsonl", deep)
        self.assert_denied(self.go(self.skill_call(transcript=t)), "gate failed")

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

    def test_env_and_payload_model_do_not_rescue_a_subagent(self):
        parent = self.transcript(OPUS)
        self.write("session/subagents/agent-a3.jsonl", assistant(HAIKU) + "\n")
        call = self.skill_call(transcript=parent, agent_id="a3", model=OPUS)
        self.assert_denied(self.go(call, AGENT_MODEL=OPUS), HAIKU)

    def test_agent_id_cannot_climb_out_of_the_subagent_directory(self):
        parent = self.transcript(SONNET)
        self.write("elsewhere.jsonl", assistant(OPUS) + "\n")
        self.assert_denied(self.go(self.skill_call(transcript=parent, agent_id="../../elsewhere")), "cannot tell")

    def test_sidechain_lines_in_the_parent_are_not_the_session_model(self):
        lines = [assistant(OPUS), json.dumps({"type": "assistant", "isSidechain": True,
                                              "message": {"model": HAIKU}})]
        t = self.write("side.jsonl", "\n".join(lines) + "\n")
        self.assert_silent(self.go(self.skill_call(transcript=t)))

    def test_subagent_transcript_lines_are_sidechain_and_still_count(self):
        parent = self.transcript(OPUS)
        line = json.dumps({"type": "assistant", "isSidechain": True, "message": {"model": HAIKU}})
        self.write("session/subagents/agent-a4.jsonl", line + "\n")
        self.assert_denied(self.go(self.skill_call(transcript=parent, agent_id="a4")), HAIKU)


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

    def test_equals_form_is_a_check_too(self):
        r = run_hook(raw="", env={"AGENT_TIERS_FILE": self.tiers}, args=("--model=" + HAIKU,))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("light", r.stderr)
        ok = run_hook(raw="", env={"AGENT_TIERS_FILE": self.tiers}, args=("--model=" + OPUS,))
        self.assertEqual(ok.returncode, 0, ok.stderr)


class TestMatching(Base):
    """A mapped name is a run of parts inside the id, and the longest mapped name decides."""

    def with_map(self, tiers, harness="codex"):
        path = self.write("m2.json", json.dumps({"tiers": {t: {harness: m} for t, m in tiers.items()}}))
        return {"AGENT_TIERS_FILE": path, "AGENT_HARNESS": harness}

    def cli(self, model, env):
        return run_hook(raw="", env=env, args=("--model", model))

    def test_a_lighter_model_that_extends_the_reasoning_name_is_not_reasoning(self):
        env = self.with_map({"reasoning": "gpt-5", "light": "gpt-5-mini"})
        self.assertEqual(self.cli("gpt-5-mini", env).returncode, 1)
        self.assertEqual(self.cli("gpt-5", env).returncode, 0)

    def test_extension_of_reasoning_name_with_no_lighter_entry_still_counts(self):
        env = self.with_map({"reasoning": "gpt-5"})
        self.assertEqual(self.cli("gpt-5-2026-12-01", env).returncode, 0)

    def test_parts_must_stay_together_and_in_order(self):
        env = self.with_map({"reasoning": "claude-opus-5-5"})
        self.assertEqual(self.cli("claude-opus-1-5", env).returncode, 1)
        self.assertEqual(self.cli("5-5-opus-claude", env).returncode, 1)
        self.assertEqual(self.cli("claude-opus-5-5-20261201", env).returncode, 0)

    def test_same_name_in_two_tiers_is_ambiguous_and_refused(self):
        env = self.with_map({"reasoning": "gpt-5", "execution": "gpt-5"})
        self.assertEqual(self.cli("gpt-5", env).returncode, 1)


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
        skill = [g for g in rendered.get("PreToolUse", []) if g.get("matcher") == "Skill"]
        self.assertEqual(len(skill), 1)
        self.assertIn("freehand-gate.py", json.dumps(skill[0]))
        self.assertIn("freehand-gate.py", json.dumps(rendered.get("UserPromptSubmit", [])))

    def test_script_is_executable(self):
        # the rendered hook runs it by path; a missing bit is exit 126, which Claude Code does not block on
        self.assertTrue(os.access(HOOK, os.X_OK))


def cli(model, **env):
    return run_hook(args=("--model", model), raw="", env=env)


class TestShippedMap(unittest.TestCase):
    """The tiers.json that ships: Anthropic, Google, OpenAI and Chinese-lab models, on any harness."""

    ALLOWED = (
        "claude-opus-5-5", "claude-opus-5-5[1m]", "claude-fable-5-2",
        "us.anthropic.claude-opus-5-5-20260101-v1:0",
        "gemini-3-pro-preview", "gemini-2.5-pro", "google/gemini-2.5-pro-exp-03-25",
        "gpt-5", "gpt-5-2025-08-07", "o3",
        "deepseek-reasoner", "deepseek/deepseek-r1-0528",
        "z-ai/glm-4.6", "glm-4.7", "glm-5",
        "kimi-k2-thinking", "qwen3-235b-a22b-thinking-2507",
        # December 2026 generation, ids from each lab's own docs
        "gemini-4-neon", "gemini-4-carbon", "google/gemini-3.1-pro-preview",
        "gpt-6.3-astra", "grok-4.7", "x-ai/grok-4.7",
        "deepseek-v4-pro", "deepseek-v4-pro-0813", "qwen4-max", "qwen/qwen4-max",
        "kimi-k3.1-pro", "kimi-k3", "glm-5.4", "z-ai/glm-5.3", "glm-5.1", "glm-5.2",
        "mistral-large-4",
    )
    REFUSED = (
        "claude-sonnet-5-5", "claude-haiku-5-5",
        "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3-flash",
        "gpt-5-mini", "gpt-5-nano", "gpt-5-chat-latest",
        "deepseek-chat", "glm-4.5-air", "glm-4.6-flash", "glm-4.6v",
        "kimi-k2-instruct", "qwen-flash", "qwen3-coder-plus", "minimax-m2",
        "mystery-model-1",
        "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gpt-6.2-sol", "gpt-6.1-terra",
        "gpt-6-luna", "deepseek-flash", "qwen3.8-flash", "qwen3.7-plus", "glm-5.3-flash", "glm-5.3-flashx",
        "glm-5-turbo", "mistral-medium-3-5", "mistral-small-2603", "mistral-large-latest", "grok-4.3",
        "deepseek-r1:latest", "deepseek-r1:7b", "qwen3-max", "kimi-k2.5",
    )

    def test_reasoning_models_pass_on_every_harness(self):
        for harness in ("claude", "opencode", "codex", "omp"):
            for model in self.ALLOWED:
                with self.subTest(harness=harness, model=model):
                    r = cli(model, AGENT_HARNESS=harness)
                    self.assertEqual(r.returncode, 0, r.stderr)

    def test_other_models_are_refused(self):
        for model in self.REFUSED:
            with self.subTest(model=model):
                r = cli(model)
                self.assertEqual(r.returncode, 1)
                self.assertIn(model, r.stderr)

    def test_refusal_for_an_unknown_model_lists_what_is_accepted(self):
        r = cli("mystery-model-1")
        for name in ("opus", "gemini-3-pro", "deepseek-reasoner", "glm-5"):
            self.assertIn(name, r.stderr)

    def test_no_name_sits_in_two_tiers(self):
        with open(os.path.join(PLUGIN, "tiers.json")) as f:
            families = json.load(f)["families"]
        with open(os.path.join(PLUGIN, "tiers.json")) as f:
            tiers = json.load(f)["tiers"]
        seen = {}
        entries = [(t, n) for t, names in families.items() for n in names]
        entries += [(t, n) for t, per in tiers.items() for n in per.values() if n != "TODO"]
        for tier, name in entries:
            self.assertIsInstance(name, str)
            key = tuple(re.split(r"[^a-z0-9]+", name.lower()))
            self.assertTrue(name.strip(), tier)
            self.assertIn(seen.setdefault(key, tier), (tier,), f"{name} in two tiers")


class TestMapForms(Base):
    def go_cli(self, model, data, **env):
        path = self.write("map.json", json.dumps(data))
        return cli(model, AGENT_TIERS_FILE=path, **env)

    def test_unlisted_suffix_of_a_reasoning_name_is_not_reasoning(self):
        data = {"tiers": {"reasoning": {"claude": "gpt-5"}}}
        self.assertEqual(self.go_cli("gpt-5-nano", data).returncode, 1)
        self.assertEqual(self.go_cli("gpt-5-2025-08-07", data).returncode, 0)
        self.assertEqual(self.go_cli("openai/gpt-5-preview", data).returncode, 0)
        self.assertEqual(self.go_cli("gpt-5:latest", data).returncode, 1)  # a local route may serve a small build

    def test_families_apply_when_the_harness_entry_is_todo(self):
        data = {"tiers": {"reasoning": {"claude": "TODO"}}, "families": {"reasoning": ["glm-5"]}}
        self.assertEqual(self.go_cli("glm-5", data).returncode, 0)

    def test_longest_name_wins_across_families_and_harness(self):
        data = {"tiers": {"reasoning": {"claude": "glm-4"}}, "families": {"light": ["glm-4-air"]}}
        r = self.go_cli("glm-4-air", data)
        self.assertEqual(r.returncode, 1)
        self.assertIn("light", r.stderr)

    def test_name_in_two_tiers_refuses_and_says_so(self):
        data = {"tiers": {"light": {"claude": "opus"}}, "families": {"reasoning": ["opus"]}}
        r = self.go_cli("claude-opus-5-5", data)
        self.assertEqual(r.returncode, 1)
        self.assertIn("more than one tier", r.stderr)

    def test_malformed_families_refuse_instead_of_crashing(self):
        for bad in ("glm-5", 5, {"reasoning": "glm-5"}, {"reasoning": [5, None]}):
            with self.subTest(bad=bad):
                r = self.go_cli("glm-5", {"tiers": {}, "families": bad})
                self.assertEqual(r.returncode, 1)
                self.assertIn("refused", r.stderr)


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
