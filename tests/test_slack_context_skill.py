"""The slack-context skill points at the Slack tools and keeps its rules.
Run: python3 -m unittest discover -s tests"""

import os
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


class SlackContextSkill(unittest.TestCase):
    def setUp(self):
        self.s = read("skills", "slack-context", "SKILL.md")

    def test_frontmatter_and_triggers(self):
        self.assertTrue(self.s.startswith("---\nname: slack-context\n"))
        head = self.s.split("---", 2)[1]
        for t in ("slack.com/archives", "mira lo que me dice", "ya contestó",
                  "look at what X says on Slack"):
            self.assertIn(t, head)

    def test_link_parsing_example(self):
        self.assertIn("p1796240567968369", self.s)
        self.assertIn("1796240567.968369", self.s)
        self.assertIn("thread_ts", self.s)

    def test_rules(self):
        for t in ("slack_search_users", "slack_search_public_and_private",
                  "slack_read_thread", "Never stop to ask", "§ Autonomy",
                  "slack-wait.sh"):
            self.assertIn(t, self.s)

    def test_short_and_public_safe(self):
        self.assertLessEqual(len(self.s.splitlines()), 40)
        self.assertIn("<ws>", self.s)

    def test_readme_row(self):
        self.assertIn("`skills/slack-context`", read("README.md"))


if __name__ == "__main__":
    unittest.main()
