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

    def test_direct_names_worker_types_only_in_the_pm_brief(self):
        s = read("skills", "direct", "SKILL.md")
        head, brief = s.split("## PM brief", 1)
        for t in ("`implementer`", "`reviewer`", "`scout`", "subagent_type"):
            self.assertIn(t, brief, "PM brief lacks %s" % t)
        self.assertIn("~/.claude/agents/<type>.md", brief)
        self.assertIn("Act as the PM", brief)
        # above the brief the types appear only inside the "never start" ban
        self.assertIn("Your only children are PMs", head)
        self.assertIn("Never start workers yourself", head)
        self.assertIn("`delegate_task`", head)

    def test_resume_project_requires_pm_and_forbids_workers(self):
        s = read("skills", "resume-project", "SKILL.md")
        self.assertIn("director -> PM -> workers", s)
        self.assertIn("Act as the PM", s)
        self.assertIn("never start workers", s)
        for banned in ("Claude workers started with `Agent`", "Check it live (`gh`"):
            self.assertNotIn(banned, s)

    def test_agent_files_exist(self):
        for t in ("reviewer", "implementer", "scout"):
            self.assertIn("name: %s\n" % t, read("agents", t + ".md"))


if __name__ == "__main__":
    unittest.main()
