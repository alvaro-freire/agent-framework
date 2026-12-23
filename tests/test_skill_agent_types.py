"""Check pinned agent types and the documented review routing rules.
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


class ReviewRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = " ".join(read("skills", "review-panel", "SKILL.md").split())
        cls.routing = " ".join(read("docs", "model-routing.md").split())

    def test_primary_reviewer_differs_from_author(self):
        self.assertIn("reviewer vendor is never the author vendor", self.panel)
        self.assertIn("Reviewer vendor ≠ author vendor", self.routing)
        for policy in (self.panel, self.routing):
            self.assertIn("reviewer 1's passing verdict is always required", policy)

    def test_reviewer_matrix(self):
        small, risky = self.panel.split("- **SMALL**: one reviewer", 1)[1].split(
            "- **RISKY**: two reviewers in parallel", 1
        )
        for author, primary, secondary in (
            ("Claude", "Astra", "Claude"),
            ("Codex", "Claude Opus", "Astra"),
        ):
            with self.subTest(author=author):
                self.assertIn(f"- {author} author: {primary} (", small)
                self.assertIn(f"- {author} author: {primary} + a fresh adversarial {secondary}", risky)
                self.assertRegex(
                    self.routing,
                    rf"Review, SMALL PR \(one reviewer\), change written by {author}[^|]*\| {primary}\b",
                )
                self.assertRegex(
                    self.routing,
                    rf"Review, RISKY PR \(two reviewers in parallel\), change written by {author}"
                    rf" \| Reviewer 1: {primary}[^|]*Reviewer 2: fresh adversarial {secondary}\b",
                )
        self.assertIn("Other author vendor (Cursor, Grok, ...): Astra.", small)
        self.assertIn("Other author vendor: Astra + a fresh adversarial Claude.", risky)
        self.assertIn("else a second fresh Claude with the adversarial brief", risky)
        self.assertIn("A second fresh Claude with the adversarial brief (documented exception", self.routing)
        self.assertIn("Reviewer 1: Astra. RISKY adds a fresh adversarial Claude", self.routing)

    def test_risky_exception_and_quota_fallback_are_distinct(self):
        panel_depth = self.panel.split("## Depth", 1)[1]
        panel_exception, panel_fallback = panel_depth.split("A reviewer's provider at its limit (", 1)
        routing_rules = self.routing.split("Rules:", 1)[1]
        routing_exception, routing_fallback = routing_rules.split("**Provider at its limit:**", 1)
        for exception in (panel_exception, routing_exception):
            with self.subTest(exception=exception[:60]):
                self.assertIn("it may be the author's vendor", exception)
                self.assertIn("of a different vendor where possible", exception)
                self.assertIn("adds nothing to `not_checked`", exception)

        for fallback in (panel_fallback, routing_fallback):
            with self.subTest(fallback=fallback[:60]):
                self.assertRegex(
                    fallback,
                    r"next available non-author vendor.*?Only when every non-author vendor is "
                    r"exhausted.*?fresh reviewer of the author's vendor.*?"
                    r"reviewer 1.*?only then.*?\"no second vendor\".*?`not_checked`",
                )

    def test_docs_only_changes_are_small(self):
        for policy in (self.panel, self.routing):
            with self.subTest(policy=policy[:60]):
                self.assertRegex(
                    policy,
                    r"Docs, SKILL\.md and agent prompt text, READMEs, policy docs, comments, "
                    r"and JSON schemas with no runtime enforcement are SMALL",
                )
                self.assertIn("executable code only", policy)

    def test_post_triage_pass_on_current_head(self):
        for policy in (self.panel, self.routing):
            with self.subTest(policy=policy[:60]):
                disposition = policy.split("Post-triage pass:", 1)[1].split(" - ", 1)[0]
                self.assertRegex(
                    disposition,
                    r"every `block`/`fix` finding was demoted.*?base-branch evidence.*?"
                    r"dropped as a nit.*?no acceptance criterion is unmet",
                )
                self.assertIn("on that head", disposition)
                self.assertRegex(disposition, r"(?:no re-run is needed|without rerunning the review)")


if __name__ == "__main__":
    unittest.main()
