"""Contracts for prompts that both hosts load directly."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def prose(path):
    return " ".join((ROOT / path).read_text(encoding="utf-8").split())


class ProviderPolicy(unittest.TestCase):
    def test_same_operation_checks_in_host_rules_and_routing(self):
        for path in ("templates/provider-common.md", "docs/model-routing.md"):
            with self.subTest(path=path):
                policy = prose(path)
                for probe in ("gh api repos/OWNER/REPO --jq .permissions",
                              "git ls-remote HTTPS_URL HEAD",
                              "kubectl --context CONTEXT auth can-i VERB RESOURCE -n NAMESPACE"):
                    self.assertIn(probe, policy)
                for constraint in ("Claude and Codex", "supersedes", "explicit pins",
                                   "production", "read-only", "approval"):
                    self.assertIn(constraint, policy)
                self.assertNotIn("--vendor", policy)

    def test_pm_rotation_precedes_generic_context_warning(self):
        for path in ("templates/provider-common.md", "skills/direct/SKILL.md",
                     "docs/principles.md"):
            with self.subTest(path=path):
                policy = prose(path)
                self.assertIn("180000 active context tokens", policy)
                self.assertIn("pm-state.md", policy)
                self.assertNotIn("handoff block and keeps working", policy)

    def test_one_allocation_protocol(self):
        common = prose("templates/provider-common.md")
        self.assertIn("~/.claude/agent-framework/docs/allocation.md", common)
        self.assertIn("Only `spawn`", common)
        self.assertIn("even without hooks", common)
        self.assertNotIn("## Autonomy", common)
        allocation = prose("docs/allocation.md")
        self.assertIn("model-routing.md#action-eligibility", allocation)
        self.assertIn("only the affected instance for that operation", allocation)

    def test_repository_routing_on_both_hosts_and_resume(self):
        for path in ("templates/provider-common.md", "skills/direct/SKILL.md",
                     "skills/resume-project/SKILL.md"):
            with self.subTest(path=path):
                policy = prose(path)
                for rule in ("Before PM launch or rotation for isolated edits",
                             "Repository routing", "docs/allocation.md",
                             "T3 workspace root, Git root, remote and parent checkout",
                             "the PM makes its own worktree as described there",
                             "Never ask the user to create a repo director for that",
                             "acknowledgement before cutover"):
                    self.assertIn(rule, policy)

        direct = prose("skills/direct/SKILL.md")
        self.assertIn("This exception never applies to child launches", direct)
        self.assertIn("Repeat Repository routing before isolated worker allocation",
                      direct.partition("## PM brief")[2])

        routing = prose("docs/allocation.md").split(" ## Repository routing ")[1].split(" ## ")[0]
        for rule in ("t3_project_list", "git rev-parse --show-toplevel",
                     "rejects a different `target.projectId`", "t3_thread_search",
                     "t3_thread_list", "t3_thread_read", "t3_thread_send",
                     "original director IDs",
                     "Never ask the user to paste a brief or create PMs",
                     "keep the current owner and watches", "one watch owner per queue",
                     "Run fresh preflight", "quiesce the old consumer", "preserve the exact target",
                     "Before editing, workers verify"):
            self.assertIn(rule, routing)

    def test_own_worktree_is_the_default_and_keeps_its_limits(self):
        routing = prose("docs/allocation.md").split(" ## Repository routing ")[1].split(" ## ")[0]
        for rule in ("the PM makes its own worktree. This is the default",
                     "no question to the user",
                     "explicit exception to T3's advice against checkouts made in the shell",
                     "Only `isolation` changes",
                     "live director or PM that already owns this work",
                     "Never switch, edit or commit in the main clone",
                     "Never use `--force`",
                     "never launch an implementer as shared",
                     "Use one writer per worktree",
                     '`isolation: "shared"` instead of `worktree`',
                     "worktree add ~/dev/worktrees/REPO/TASK",
                     "`--no-track -b BRANCH origin/BASE`",
                     "Verify the main clone's remote owner/repo and `git fetch` it",
                     "The worker verifies path, remote and base before writing",
                     "It is in use while its worker is live or its PR is open. Never remove it then",
                     "leftover keep ID",
                     "After the merge the PM removes it",
                     "A director in the target repo is optional"):
            self.assertIn(rule, routing)
        for path in ("templates/provider-common.md", "docs/allocation.md",
                     "skills/direct/SKILL.md", "skills/resume-project/SKILL.md"):
            with self.subTest(path=path):
                self.assertNotIn("ask once for explicit authorization", prose(path))
                self.assertNotIn("create manual worktrees as a workaround", prose(path))
        brief = prose("skills/direct/SKILL.md").partition("## PM brief")[2]
        self.assertIn("the PM makes its own worktree", brief)
        self.assertIn("except an own worktree whose worker is live or whose PR is open", brief)
        scoped = prose("docs/allocation.md").split(" ### Scoped risky work ")[1].split(" ## ")[0]
        self.assertIn("If T3 cannot create it, follow [Own worktree](#own-worktree)", scoped)

    def test_director_is_quiet_and_checks_the_shortest_path(self):
        direct = prose("skills/direct/SKILL.md")
        for rule in ("Write to the person only for a finished result",
                     "State each ask once",
                     "finish with exactly `No news.`",
                     "If the person writes during that turn or still waits for an answer, "
                     "answer them normally",
                     "launch one read-only PM to answer from the code and data",
                     "more than three PRs, a data migration or a production switch",
                     "It never removes required reviews, CI or approvals, and the fix round "
                     "limits still apply"):
            self.assertIn(rule, direct)
        self.assertLess(direct.index("## Shortest safe path first"), direct.index("## PM launch"))

    def test_fewer_fix_rounds(self):
        flow = prose("docs/efficient-workflow.md")
        for rule in ("Aim for at most 400 changed lines per PR, tests included",
                     "starts one fresh read-only reviewer before any code is written",
                     "From the second review on, only these block",
                     "the PM decides without asking the person",
                     "Require fresh full final-head review"):
            self.assertIn(rule, flow)
        for path in ("skills/direct/SKILL.md", "skills/review-panel/SKILL.md"):
            self.assertIn("efficient-workflow.md#pr-size", prose(path))
        self.assertIn("block only on what", prose("agents/reviewer.md"))
        panel = prose("skills/review-panel/SKILL.md")
        self.assertIn("except the ones marked `Follow-up:`", panel)
        self.assertIn("drop nits not marked `Follow-up:`", panel)
        self.assertNotIn("skip nits", panel)
        self.assertIn("drops nits not marked `Follow-up:`", prose("docs/model-routing.md"))

    def test_directors_relay_setup_to_authorized_host(self):
        for path in ("templates/provider-common.md", "docs/allocation.md",
                     "skills/direct/SKILL.md", "skills/resume-project/SKILL.md"):
            with self.subTest(path=path):
                policy = prose(path)
                self.assertIn("Only an authorized non-director host session may set up "
                              "the project and launch a reusable top-level director "
                              "after an explicit user request", policy)
                self.assertIn("Directors ask that host to perform setup and never "
                              "launch a director themselves", policy)

    def test_argument_skills_accept_host_without_substitution(self):
        for name in ("direct", "resume-project", "review-panel"):
            with self.subTest(name=name):
                skill = prose(f"skills/{name}/SKILL.md")
                self.assertRegex(skill, r"`\$ARGUMENTS` (?:is )?unexpanded")
                self.assertIn("docs/allocation.md", skill)

    def test_hands_on_requires_user_and_real_grant(self):
        skill = prose("skills/hands-on/SKILL.md")
        self.assertIn("disable-model-invocation: true", skill.split("---")[1])
        self.assertIn("Only the user's explicit invocation", skill)
        self.assertIn("without a verified grant, this skill grants no extra calls", skill)
        self.assertIn("Never simulate a grant", skill)

    def test_portable_skills_keep_host_boundaries(self):
        for skill, rule in (
            ("direct", "Verify an open MERGE-ASK"),
            ("review-panel", "Missing native tools never justify self-review"),
            ("agent-usage-review", "extractor excludes Codex sessions"),
            ("slack-context", "Send only authorized replies"),
            ("harden", "hooks do not enforce Codex policy"),
        ):
            with self.subTest(skill=skill):
                self.assertIn(rule, prose(f"skills/{skill}/SKILL.md"))
