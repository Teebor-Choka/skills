"""Tests for hooks/session-name-nudge.py (UserPromptSubmit). Run: python3 -m pytest hooks/tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "session-name-nudge.py")


class SessionNameNudge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_hook(self, session="s1", title=None, raw=None, tmpdir=None, prompt="hi", cwd="/work/My_Repo"):
        payload = {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt}
        if cwd is not None:
            payload["cwd"] = cwd
        if title is not None:
            payload["session_title"] = title
        return subprocess.run(
            [sys.executable, HOOK], input=raw if raw is not None else json.dumps(payload),
            capture_output=True, text=True, timeout=20,
            env={**os.environ, "TMPDIR": self.tmp.name if tmpdir is None else tmpdir})

    def title(self, r):
        """The sessionTitle the hook set, or None when it stayed silent."""
        self.assertEqual(r.returncode, 0, r.stderr)
        if not r.stdout:
            return None
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "UserPromptSubmit")
        self.assertEqual(list(out), ["hookEventName", "sessionTitle"])
        return out["sessionTitle"]

    def test_first_real_prompt_names_the_session_dir_then_goal(self):
        r = self.run_hook(prompt="Improve the hook in the session naming to name automatically")
        self.assertEqual(self.title(r), "my-repo-improve-hook-session-naming-name")

    def test_title_is_lowercase_hyphenated_and_safe(self):
        r = self.run_hook(prompt="Fix: the `rebuild` script (macOS) -- it hangs!!", cwd="/a/b/nix.config")
        self.assertRegex(self.title(r), r"^[a-z0-9]+(-[a-z0-9]+)*$")

    def test_goal_is_capped_in_words_and_length(self):
        words = " ".join("wordnumber%d" % i for i in range(30))
        self.assertEqual(self.title(self.run_hook("a", prompt=words, cwd="/x/repo")),
                         "repo-wordnumber0-wordnumber1-wordnumber2-wordnumber3-wordnumber4"[:60].rsplit("-", 1)[0])
        t = self.title(self.run_hook("b", prompt="build release notes", cwd="/x/" + "d" * 80))
        self.assertEqual(t, "d" * 30 + "-build-release-notes")

    def test_non_ascii_words_and_dirs_keep_whole_words(self):
        self.assertEqual(self.title(self.run_hook("a", prompt="přidať funkciu exportu", cwd="/w/café")),
                         "cafe-pridat-funkciu-exportu")
        self.assertEqual(self.title(self.run_hook("b", prompt="добавить экспорт данных", cwd="/w/проект")),
                         "проект-добавить-экспорт-данных")

    def test_urls_numbers_and_single_letters_are_not_goal_words(self):
        self.assertEqual(self.title(self.run_hook(prompt="read https://github.com/foo/bar x 42 the changelog")),
                         "my-repo-read-changelog")

    def test_absolute_path_prompt_is_a_goal_not_a_command(self):
        self.assertEqual(self.title(self.run_hook(prompt="/Users/x/proj fix the build")), "my-repo-users-proj-fix-build")

    def test_fallback_is_final_even_with_nothing_to_name(self):
        for p in ("hi", "ok", "yes"):
            self.assertIsNone(self.title(self.run_hook(prompt=p, cwd="/")))
        self.assertIsNone(self.title(self.run_hook(prompt="build the release notes", cwd="/")))

    def test_non_string_prompt_and_cwd_are_silent(self):
        r = self.run_hook(raw=json.dumps({"session_id": "s8", "prompt": 5, "cwd": ["x"]}))
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_throwaway_prompt_waits_for_a_real_one(self):
        self.assertIsNone(self.title(self.run_hook(prompt="hi")))
        self.assertIsNone(self.title(self.run_hook(prompt="ok thanks")))
        self.assertEqual(self.title(self.run_hook(prompt="deploy the transwarp mac")), "my-repo-deploy-transwarp-mac")

    def test_slash_command_prompt_is_not_a_goal(self):
        self.assertIsNone(self.title(self.run_hook(prompt="/rename something else entirely")))

    def test_third_prompt_names_by_directory_alone(self):
        self.run_hook(prompt="hi")
        self.run_hook(prompt="ok")
        self.assertEqual(self.title(self.run_hook(prompt="yes")), "my-repo")

    def test_names_once(self):
        self.assertIsNotNone(self.title(self.run_hook(prompt="build the release notes")))
        for _ in range(3):
            self.assertIsNone(self.title(self.run_hook(prompt="build the release notes")))

    def test_named_session_is_never_renamed(self):
        for _ in range(5):
            self.assertIsNone(self.title(self.run_hook(title="my-own-name", prompt="build the release notes")))

    def test_manual_rename_after_auto_name_is_kept(self):
        self.run_hook(prompt="hi")
        self.assertIsNone(self.title(self.run_hook(title="my-own-name", prompt="build the release notes")))
        self.assertIsNone(self.title(self.run_hook(prompt="build the release notes")))

    def test_name_set_late_cancels_the_auto_name(self):
        self.run_hook(prompt="hi")
        self.run_hook(title="named", prompt="hi")
        self.assertIsNone(self.title(self.run_hook(prompt="build the release notes")))

    def test_sessions_are_counted_separately(self):
        self.run_hook("a")
        self.run_hook("a")
        self.assertIsNone(self.title(self.run_hook("b")))
        self.assertIsNotNone(self.title(self.run_hook("a")))

    def test_blank_title_counts_as_unnamed(self):
        self.assertIsNotNone(self.title(self.run_hook(title="  ", prompt="build the release notes")))

    def test_missing_cwd_names_by_goal_alone(self):
        self.assertEqual(self.title(self.run_hook(prompt="build the release notes", cwd=None)), "build-release-notes")

    def test_missing_prompt_and_cwd_is_silent(self):
        r = self.run_hook(raw=json.dumps({"session_id": "s9"}))
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_malformed_input_is_silent(self):
        for raw in ("", "not json", "[]", "{}", '{"session_id": 5}'):
            with self.subTest(raw=raw):
                r = self.run_hook(raw=raw)
                self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_session_id_cannot_escape_the_temp_dir(self):
        self.run_hook(session="../../evil")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "..", "..", "evil")))
        self.assertEqual(len(os.listdir(self.tmp.name)), 1)

    def test_d8_a_planted_symlink_is_not_followed(self):
        victim = os.path.join(self.tmp.name, "victim")
        with open(victim, "w") as f:
            f.write("VICTIM")
        os.symlink(victim, os.path.join(self.tmp.name, "agent-session-name-nudge.s1"))
        r = self.run_hook()
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(victim) as f:
            self.assertEqual(f.read(), "VICTIM")

    def test_d8_counter_file_is_private(self):
        self.run_hook("p2")
        mode = os.stat(os.path.join(self.tmp.name, "agent-session-name-nudge.p2")).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_empty_tmpdir_does_not_write_into_the_project(self):
        self.addCleanup(lambda: os.path.exists("/tmp/agent-session-name-nudge.e1")
                        and os.remove("/tmp/agent-session-name-nudge.e1"))
        with tempfile.TemporaryDirectory() as proj:
            subprocess.run([sys.executable, HOOK], input=json.dumps({"session_id": "e1"}), capture_output=True,
                           text=True, cwd=proj, timeout=20, env={**os.environ, "TMPDIR": ""})
            self.assertEqual(os.listdir(proj), [])

    def test_counter_file_uses_the_agent_prefix(self):
        self.run_hook("p1")
        self.assertEqual(os.listdir(self.tmp.name), ["agent-session-name-nudge.p1"])

    def test_corrupt_counter_file_is_not_fatal(self):
        with open(os.path.join(self.tmp.name, "agent-session-name-nudge.c1"), "w") as f:
            f.write("{{{")
        r = self.run_hook("c1")
        self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
