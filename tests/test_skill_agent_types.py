"""The skills that start Claude workers name the pinned agent types.
Run: python3 -m unittest discover -s tests"""

import os
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


class SkillAgentTypes(unittest.TestCase):
    def test_review_panel_uses_reviewer_type(self):
        s = read("skills", "review-panel", "SKILL.md")
        self.assertIn("subagent_type: reviewer", s)
        self.assertIn("pass `model`", s)
        self.assertIn("delegate_task", s)
        self.assertIn("~/.claude/agents/reviewer.md", s)

    def test_direct_and_resume_name_all_three(self):
        for skill in ("direct", "resume-project"):
            s = read("skills", skill, "SKILL.md")
            for t in ("`implementer`", "`reviewer`", "`scout`", "subagent_type"):
                self.assertIn(t, s, "%s lacks %s" % (skill, t))
            self.assertIn("~/.claude/agents/<type>.md", s, skill)

    def test_agent_files_exist(self):
        for t in ("reviewer", "implementer", "scout"):
            self.assertIn("name: %s\n" % t, read("agents", t + ".md"))


if __name__ == "__main__":
    unittest.main()
