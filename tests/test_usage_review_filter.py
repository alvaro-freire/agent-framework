"""Tests for skills/agent-usage-review/filters.py. Run: python3 -m unittest discover -s tests"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "agent-usage-review"))
import filters  # noqa: E402

SDK = {"promptSource": "sdk", "turnOrigin": "sdk"}
HUMAN = {"promptSource": "typed", "origin": {"kind": "human"}}


def rule(txt, entry=SDK, child=False):
    return filters.drop_rule(entry, txt, child)


class Filter(unittest.TestCase):
    def test_delegated_brief(self):
        self.assertEqual(rule('Delegated task "x": merge it, never use --admin'), "delegation")
        self.assertEqual(rule('[T3 Code: the agent in T3 thread "t" sent this message, not the user.]\nhi'), "delegation")

    def test_child_session_from_first_message(self):
        first = {"promptSource": "sdk"}
        self.assertTrue(filters.child_session(first, "[T3 Code: the agent in T3 thread x]"))
        self.assertFalse(filters.child_session(first, "si"))
        self.assertFalse(filters.child_session(HUMAN, "Delegated task quoted"))
        self.assertEqual(rule("<task-notification>x", SDK, child=True), "child-session")
        self.assertEqual(rule("hola", {"isSidechain": True}), "child-session")

    def test_human_typing_in_child_session_kept(self):
        self.assertIsNone(rule("dont wait for codex, use claude", SDK, child=True))

    def test_pasted_gh_error_not_admin(self):
        t = "To use administrator privileges, add the `--admin` flag to merge"
        self.assertFalse(filters.is_admin_request(t))

    def test_task_notification(self):
        self.assertEqual(rule("<task-notification><task-id>1</task-id></task-notification>"), "notification")
        self.assertEqual(rule("x", {"turnOrigin": "task_notification"}), "origin")

    def test_idle_notification_json(self):
        self.assertEqual(rule(json.dumps({"type": "idle_notification", "from": "a"})), "json")

    def test_reviewer_verdict_json(self):
        self.assertEqual(rule(json.dumps({"intent": "x", "head_sha": "abc", "verdict": "pass"})), "json")

    def test_long_paste(self):
        self.assertEqual(rule("a " * 3000), "long")

    def test_plain_approval_kept_and_counted(self):
        self.assertIsNone(rule("si"))
        self.assertEqual(filters.metrics(["si"])["bare approvals"], 1)

    def test_admin_negation_not_counted(self):
        for t in ("no admin bypass", "never use `--admin`", "don't merge with admin",
                  "sin admin, nunca bypass admin"):
            self.assertFalse(filters.is_admin_request(t), t)

    def test_admin_request_counted(self):
        for t in ("merge it with --admin", "usa --admin", "bypass the ruleset please"):
            self.assertTrue(filters.is_admin_request(t), t)


if __name__ == "__main__":
    unittest.main()
