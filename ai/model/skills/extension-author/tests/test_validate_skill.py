"""Tests for the harness-neutral wording lint in scripts/validate_skill.py. Run: python3 -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import validate_skill as vs  # noqa: E402


class UnlabelledClaudeTools(unittest.TestCase):
    def test_bare_tool_names_are_reported(self):
        body = "Ask with AskUserQuestion.\nLoad it with ToolSearch select:Monitor.\nUse the Skill tool.\n"
        self.assertEqual(vs.unlabelled_claude_tools(body), ["AskUserQuestion", "Skill tool", "ToolSearch"])

    def test_a_claude_code_label_on_the_same_or_previous_line_passes(self):
        body = "Ask a question (Claude Code: AskUserQuestion; Antigravity: ask_question).\nOn Claude Code\nuse ToolSearch.\n"
        self.assertEqual(vs.unlabelled_claude_tools(body), [])

    def test_ordinary_words_and_other_harness_names_pass(self):
        body = "Monitor the build. Run a background watcher. Antigravity: ask_question. The Monitor of a lizard.\n"
        self.assertEqual(vs.unlabelled_claude_tools(body), [])

    def test_empty_body(self):
        self.assertEqual(vs.unlabelled_claude_tools(None), [])


if __name__ == "__main__":
    unittest.main()
