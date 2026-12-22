"""Tests for hooks/effort-guard.py. Run: python3 -m unittest discover -s tests"""

import datetime
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "hooks", "lib"))
import review_rounds  # noqa: E402
HOOK = os.path.join(HERE, "..", "hooks", "effort-guard.py")
T3 = "mcp__t3-code__delegate_task"
TOP = "ultra" + "think"  # the literal keyword raises effort when it appears in a prompt
GOOD = "Effort: high because the failure only reproduces under load and needs deep tracing"
PAST = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
FUTURE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        os.makedirs(os.path.join(self.home, ".claude"))
        self.cfg = os.path.join(self.home, ".claude", "agent-framework.local.json")
        self.log = os.path.join(self.home, ".claude", "hook-observe.jsonl")
        self.env = dict(os.environ, HOME=self.home, AGENT_FRAMEWORK_CONFIG=self.cfg,
                        AGENT_FRAMEWORK_OBSERVE_LOG=self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, enforce_from):
        with open(self.cfg, "w") as f:
            json.dump({"guards": {"effort_guard": {"enforce_from": enforce_from}}}, f)

    def run_hook(self, payload, raw=None):
        p = subprocess.run([sys.executable, "-I", HOOK],
                           input=raw if raw is not None else json.dumps(payload),
                           capture_output=True, text=True, env=self.env, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def logged(self):
        try:
            with open(self.log) as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    @staticmethod
    def denied(out):
        return bool(out) and out["hookSpecificOutput"]["permissionDecision"] == "deny"

    @staticmethod
    def agent(effort=None, prompt="Review the PR.", **extra):
        ti = {"description": "d", "prompt": prompt, "subagent_type": "reviewer", **extra}
        if effort is not None:
            ti["effort"] = effort
        return {"tool_name": "Agent", "tool_input": ti, "session_id": "s", "cwd": "/x"}

    @staticmethod
    def delegate(options, task="Do the thing.", provider="claudeAgent", **target):
        return {"tool_name": T3, "session_id": "s", "cwd": "/x", "tool_input": {
            "task": task, "target": {"provider": provider, "options": options, **target}}}


class Enforcing(Base):
    def setUp(self):
        super().setUp()
        self.config(PAST)

    def test_effort_missing_allows(self):
        self.assertIsNone(self.run_hook(self.agent()))  # pinned agent types carry medium
        self.assertIsNone(self.run_hook(self.delegate({}, provider="codex")))
        self.assertIsNone(self.run_hook(self.delegate({}, provider="cursor", model="gpt-5")))
        self.assertEqual(self.logged(), [])

    def test_medium_and_low_allow(self):
        for e in ("medium", "low", "MEDIUM"):
            self.assertIsNone(self.run_hook(self.agent(e)))
            self.assertIsNone(self.run_hook(self.delegate({"effort": e})))
        self.assertEqual(self.logged(), [])

    def test_high_without_reason_denied(self):
        for e in ("high", "xhigh", "max", TOP, "High"):
            out = self.run_hook(self.agent(e))
            self.assertTrue(self.denied(out), e)
            self.assertIn("Effort: high because", out["hookSpecificOutput"]["permissionDecisionReason"])
            self.assertTrue(self.denied(self.run_hook(self.delegate({"effort": e}))), e)

    def test_reason_too_short_or_not_a_line_start_denied(self):
        self.assertTrue(self.denied(self.run_hook(self.agent("high", "Effort: high because bug"))))
        self.assertTrue(self.denied(self.run_hook(self.agent("high", "note: Effort: high because " + "x" * 30))))
        self.assertTrue(self.denied(self.run_hook(self.agent("high", "Effort: medium because " + "x" * 30))))

    def test_high_with_reason_allows_and_logs(self):
        out = self.run_hook(self.agent("high", "Fix the race.\n" + GOOD + "\nThanks."))
        self.assertIsNone(out)
        [rec] = self.logged()
        self.assertEqual((rec["hook"], rec["event"], rec["effort"], rec["tool"]),
                         ("effort-guard", "effort-grant", "high", "Agent"))
        self.assertIn("because the failure only reproduces", rec["reason"])
        self.assertEqual(rec["subagent_type"], "reviewer")

    def test_any_level_line_accepts_any_high_effort(self):
        self.assertIsNone(self.run_hook(self.agent("max", "Effort: xhigh because " + "x" * 20)))

    def test_delegate_task_object_options(self):
        self.assertIsNone(self.run_hook(self.delegate({"effort": "max"}, GOOD)))
        self.assertEqual(self.logged()[-1]["tool"], T3)
        self.assertTrue(self.denied(self.run_hook(self.delegate({"effort": {"value": "max"}}))))

    def test_delegate_task_list_options(self):
        opts = [{"id": "model", "value": "opus"}, {"id": "effort", "value": "xhigh"}]
        self.assertTrue(self.denied(self.run_hook(self.delegate(opts))))
        self.assertIsNone(self.run_hook(self.delegate(opts, "x\n" + GOOD)))
        self.assertEqual(self.logged()[-1]["effort"], "xhigh")
        self.assertIsNone(self.run_hook(self.delegate([{"id": "effort", "value": "medium"}])))
        self.assertIsNone(self.run_hook(self.delegate([{"id": "model", "value": "opus"}, "junk", 3], provider="codex")))

    def test_keyword_in_brief_needs_reason(self):
        for tool_input in ({"prompt": "Think hard: " + TOP.upper() + " please"},):
            self.assertTrue(self.denied(self.run_hook(
                {"tool_name": "Agent", "tool_input": tool_input})))
        self.assertTrue(self.denied(self.run_hook(self.delegate({"effort": "medium"}, "go " + TOP))))
        self.assertTrue(self.denied(self.run_hook(self.delegate({"effort": "medium"}, "go " + TOP.title()))))
        ok = "Effort: " + TOP + " because the design needs deep multi-file reasoning"
        self.assertIsNone(self.run_hook(self.delegate({"effort": "medium"}, ok)))
        self.assertEqual(self.logged()[-1]["effort"], TOP)

    def test_unset_effort_denied_for_claude_or_no_target(self):
        hint = "set target.options effort: medium (or justify higher)"
        for payload in (
            self.delegate({}),
            self.delegate(None),
            self.delegate([{"id": "fastMode", "value": False}]),
            self.delegate({}, provider="x", providerInstanceId="claudeAgent_2"),
            self.delegate({}, provider="cursor", model="claude-opus-5"),
            {"tool_name": T3, "tool_input": {"task": "x"}},
            {"tool_name": T3, "tool_input": {"task": "x", "target": {}}},
        ):
            out = self.run_hook(payload)
            self.assertTrue(self.denied(out), payload)
            self.assertIn(hint, out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.run_hook(self.delegate({}, provider="x", providerInstanceId="codex_1")))

    def test_unset_effort_reason_line_does_not_help(self):
        self.assertTrue(self.denied(self.run_hook(self.delegate({}, GOOD))))

    def test_codex_and_cursor_effort_keys_follow_the_rule(self):
        for opts in ({"reasoningEffort": "high"}, {"reasoning_effort": "xhigh"},
                     [{"id": "reasoningEffort", "value": "high"}]):
            self.assertTrue(self.denied(self.run_hook(self.delegate(opts, provider="codex"))), opts)
            self.assertIsNone(self.run_hook(self.delegate(opts, GOOD, provider="codex")))
        self.assertIsNone(self.run_hook(self.delegate({"reasoningEffort": "medium"}, provider="codex")))
        self.assertTrue(self.denied(self.run_hook(self.delegate({"effort": "high"}, provider="grok"))))

    def test_codex_ultra_needs_a_reason(self):
        opts = {"reasoningEffort": "ultra"}
        self.assertTrue(self.denied(self.run_hook(self.delegate(opts, provider="codex"))))
        good = "Effort: ultra because hard debugging across several services"
        self.assertIsNone(self.run_hook(self.delegate(opts, good, provider="codex")))

    def test_driver_kind_decides_claude_or_not(self):
        def payload(**target):
            return {"tool_name": T3, "session_id": "s", "cwd": "/x",
                    "tool_input": {"task": "Do the thing.", "target": target}}
        self.assertIsNone(self.run_hook(payload(driverKind="codex")))
        self.assertTrue(self.denied(self.run_hook(payload(driverKind="claudeAgent"))))

    def test_other_tools_ignored(self):
        self.assertIsNone(self.run_hook({"tool_name": "Bash", "tool_input": {"command": "ls", "effort": "max"}}))

    def test_malformed_payloads_allow(self):
        for raw in ("", "not json", "[]", "null", '{"tool_name": "Agent"}',
                    '{"tool_name": "Agent", "tool_input": "x"}',
                    json.dumps({"tool_name": T3, "tool_input": {"target": "x", "task": 5}}),
                    json.dumps({"tool_name": T3, "tool_input": {"target": {"options": 7}}}),
                    json.dumps({"tool_name": "Agent", "tool_input": {"effort": ["high"], "prompt": None}})):
            self.assertIsNone(self.run_hook(None, raw=raw), raw)

    def test_unreadable_config_does_not_crash(self):
        with open(self.cfg, "w") as f:
            f.write("{not json")
        out = self.run_hook(self.agent("high"))  # default date decides
        if datetime.date.today() >= datetime.date(2026, 12, 6):
            self.assertTrue(self.denied(out))
        else:
            self.assertIsNone(out)


class Boundary(Base):
    @classmethod
    def load(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("effort_guard", HOOK)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_enforcement_starts_on_the_date_itself(self):
        mod = self.load()
        d = datetime.date(2026, 12, 6)
        self.assertTrue(mod.enforcing({"enforce_from": d.isoformat()}, today=d))
        self.assertFalse(mod.enforcing({"enforce_from": d.isoformat()}, today=d - datetime.timedelta(days=1)))

    def test_enforce_from_today_denies(self):
        self.config(datetime.date.today().isoformat())
        self.assertTrue(self.denied(self.run_hook(self.agent("high"))))

    def test_reason_minimum_is_15_characters(self):
        self.config(PAST)
        self.assertTrue(self.denied(self.run_hook(self.agent("high", "Effort: high because " + "x" * 14))))
        self.assertIsNone(self.run_hook(self.agent("high", "Effort: high because " + "x" * 15)))


class Observe(Base):
    def test_observe_logs_only(self):
        self.config(FUTURE)
        self.assertIsNone(self.run_hook(self.agent("high")))
        self.assertIsNone(self.run_hook(self.delegate({"effort": "max"})))
        self.assertEqual([r["event"] for r in self.logged()], ["effort-would-deny", "effort-would-deny"])

    def test_observe_unset_effort_logs_only(self):
        self.config(FUTURE)
        self.assertIsNone(self.run_hook(self.delegate({})))
        self.assertEqual([r["event"] for r in self.logged()], ["effort-unset-would-deny"])

    def test_observe_still_logs_grants(self):
        self.config(FUTURE)
        self.assertIsNone(self.run_hook(self.agent("high", GOOD)))
        self.assertEqual([r["event"] for r in self.logged()], ["effort-grant"])

    def test_malformed_date_observes_and_warns(self):
        self.config("soon")
        self.assertIsNone(self.run_hook(self.agent("high")))
        self.assertEqual([r["event"] for r in self.logged()], ["config-warning", "effort-would-deny"])

    def test_default_date_is_2026_12_06(self):
        out = self.run_hook(self.agent("high"))  # no config file
        if datetime.date.today() >= datetime.date(2026, 12, 6):
            self.assertTrue(self.denied(out))
        else:
            self.assertIsNone(out)
            self.assertEqual(self.logged()[-1]["event"], "effort-would-deny")


class ReviewRounds(Base):
    PR = "https://github.com/o/r/pull/7"

    def review(self, n, pr=PR, extra="", **kw):
        return self.run_hook(self.agent(prompt=f"Review {pr} at head {n:040x} (base {'b' * 40}).\n{extra}", **kw))

    def test_stops_after_two_fix_rounds(self):
        for n in (1, 1, 2, 3, 3, 1):  # two reviewers on one head are one round
            self.assertIsNone(self.review(n))
        out = self.review(4)
        self.assertTrue(self.denied(out))
        message = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("Split it", message)
        self.assertIn("already a restart, send the blockers to the inbox", message)
        self.assertTrue(self.denied(self.review(4)), "a refused head is not recorded")
        self.assertTrue(self.denied(self.review(4, extra="Extra round: ok")))
        self.assertIsNone(self.review(3))
        self.assertIsNone(self.review(4, extra="Extra round: base update"))
        self.assertIsNone(self.review(4), "the second reviewer of an allowed head")
        rows = [r for r in self.logged() if r["event"].startswith("review-round")]
        self.assertEqual([r["event"] for r in rows], ["review-round-deny"] * 3 + ["review-round-extra"])
        self.assertEqual([rows[-1][k] for k in ("pr", "head", "round", "reason")],
                         ["o/r#7", f"{4:040x}", 4, "base update"])
        self.assertTrue(self.denied(self.review(5, extra="- text")))
        self.assertIsNone(self.review(5, extra="- **Extra round:** person approved one more"))
        self.assertIsNone(self.review(5, pr="https://github.com/o/r/pull/8"))

    def test_marked_base_updates_use_no_round(self):
        self.assertIsNone(self.review(1))
        for n in (2, 3):
            self.assertIsNone(self.review(n, extra="Extra round: base update"))
        for n in (4, 5):
            self.assertIsNone(self.review(n), "a real fix round is still free")
        self.assertTrue(self.denied(self.review(6)))

    def test_framework_gets_four_more_then_the_inbox(self):
        pr = "https://github.com/Alvaro-Freire/agent-framework/pull/7"
        for n in range(1, 8):
            self.assertIsNone(self.review(n, pr=pr))
        message = self.review(8, pr=pr)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("send the open blockers to the inbox", message)
        self.assertNotIn("Split it", message)

    def test_reads_the_right_head(self):
        old, new = "a" * 40, "c" * 40
        for brief in (f"at head {new} (base {old})", f"base {old}, head {new}", f"Base main, head {new}",
                      f"at its current head. Base {old}, head {new}.",
                      f"Check the head did not move. Base SHA {old}. Head SHA {new}",
                      f"New head; the previous head was {old}. Head: {new}", f"head_sha: {new}", f"Head:\n{new}",
                      f"earlier head {old}, now head {new.upper()}"):
            self.assertEqual(review_rounds.head_shas(brief), [new], brief)
        for brief in (f"head moved from {old} to {new}", f"base/head: {old} / {new}",
                      f"Verify the head and base {old}. Commit {new}", f"head {new}0", f"ahead {new}"):
            self.assertEqual(review_rounds.head_shas(brief), [], brief)

    def test_an_earlier_head_in_the_brief_is_not_the_new_round(self):
        def recheck(n):
            return self.run_hook(self.agent(prompt=f"{self.PR} round 1 head {1:040x}: fix. Now at head {n:040x}"))
        for n in (1, 2, 3):
            self.assertIsNone(recheck(n))
        self.assertTrue(self.denied(recheck(4)))

    def test_huge_brief_is_fast(self):
        start = time.monotonic()
        for text in ("a." * 200000, "head " * 80000, "o/r" * 100000, "read-only, " * 40000, "c" * 400000):
            review_rounds.target({"subagent_type": "reviewer"}, text)
            review_rounds.target({}, text)
        self.assertLess(time.monotonic() - start, 5)

    def test_t3_review_and_previous_head(self):
        def t3(n, opening="Act as the `reviewer` agent in `x`: read-only."):
            return self.run_hook({"tool_name": T3, "session_id": "s", "tool_input": {
                "task": f"{opening}\n{self.PR}, previous head {'a' * 40}, head SHA: `{n:040x}`",
                "target": {"options": {"effort": "medium"}}}})
        for n in (1, 2, 3):
            self.assertIsNone(t3(n))
        self.assertTrue(self.denied(t3(4)))
        for opening in ("You are reviewer 2 (adversarial) for a RISKY PR.", "READ-ONLY primary code review.",
                        "Act as reviewer 1 for this PR.", "You are a fresh, read-only PRIMARY reviewer.",
                        "You are an independent reviewer.", "Read-only PR reviewer, one pass.",
                        "Read-only, fresh-context primary review."):
            self.assertTrue(self.denied(t3(4, opening)), opening)
        for opening in ("Act as the implementer.", "Act as the PM for the two final reviews.",
                        "You are the PM who gets the two reviews.", "Fix the review findings.",
                        "Review and merge this PR."):
            self.assertIsNone(t3(4, opening), opening)
        self.assertTrue(self.denied(self.review(4, pr="o/r PR #7 (issue o/r#5)")))
        self.assertTrue(self.denied(self.review(4, pr="O/R#7")))

    def test_other_launches_pass(self):
        for n in range(1, 4):
            self.review(n)
        for prompt in ("Review the plan.", f"Review {self.PR} at head abc1234",
                       f"Review {self.PR} and https://github.com/o/r/pull/9 at head {'c' * 40}"):
            self.assertIsNone(self.run_hook(self.agent(prompt=prompt)))
        self.assertIsNone(self.review(9, subagent_type="implementer"))

    def test_refused_effort_uses_no_round(self):
        self.config(PAST)
        self.assertTrue(self.denied(self.review(1, effort="high")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "state", "review-rounds")))

    def state_file(self):
        state = os.path.join(self.home, ".claude", "state", "review-rounds")
        return os.path.join(state, next(n for n in os.listdir(state) if n.endswith(".json")))

    def state_errors(self):
        return [r["why"] for r in self.logged() if r["event"] == "review-round-state-error"]

    def test_broken_state_does_not_block(self):
        self.review(1)
        self.assertEqual(self.state_errors(), [], "a first review has no state yet")
        for broken in ("{", "[]", "3", '{"counted": 1, "extra": 2}'):
            with open(self.state_file(), "w") as f:
                f.write(broken)
            self.assertIsNone(self.review(2), broken)
            self.assertEqual(review_rounds.load(self.state_file(), self.fail), ([f"{2:040x}"], []))
        self.assertEqual(len(self.state_errors()), 4)

    def test_unusable_state_folder_does_not_block(self):
        os.makedirs(os.path.join(self.home, ".claude", "state"))
        open(os.path.join(self.home, ".claude", "state", "review-rounds"), "w").close()
        for n in range(1, 6):
            self.assertIsNone(self.review(n))
        self.assertEqual(self.state_errors(), ["FileExistsError"] * 5)

    def test_parallel_launches_lose_no_round(self):
        payloads = [json.dumps(self.agent(prompt=f"Review {self.PR} at head {n:040x}")) for n in range(1, 9)]
        runs = [subprocess.Popen([sys.executable, "-I", HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True, env=self.env) for _ in payloads]
        for run, payload in zip(runs, payloads):
            run.stdin.write(payload)
            run.stdin.close()
        replies = []
        for run in runs:
            replies.append(run.stdout.read())
            run.stdout.close()
            run.wait(timeout=10)
        self.assertEqual(sum(not r.strip() for r in replies), 3, replies)
        self.assertEqual(len(review_rounds.load(self.state_file(), self.fail)[0]), 3)
        self.assertEqual(self.state_errors(), [])

    def test_held_lock_allows_and_logs_before_the_deadline(self):
        for n in (1, 2, 3):
            self.review(n)
        with open(self.state_file()[:-len(".json")] + ".lock") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertIsNone(self.review(4))
        self.assertEqual(self.state_errors(), ["TimeoutError"])
        self.assertNotIn("deadline", [r["event"] for r in self.logged()])
        self.assertTrue(self.denied(self.review(4)))

    @staticmethod
    def cloud(*texts, action="create", shape="job_config", role="user"):
        """A RemoteTrigger call, in either body shape the API accepts."""
        messages = [{"role": role, "content": t} for t in texts]
        body = {"name": "Cloud review", "run_once_at": "2026-12-22T17:03:30Z", "clear_mcp_connections": True}
        if shape == "job_config":
            body["job_config"] = {"ccr": {"environment_id": "env_x", "events": [
                {"data": {"uuid": "u", "session_id": "", "type": "user", "message": m}} for m in messages]}}
        else:
            body["session_request"] = {"environment_id": "env_x", "events": [
                {"payload": {"type": "user", "message": m}} for m in messages]}
        return {"tool_name": "RemoteTrigger", "session_id": "s", "cwd": "/x",
                "tool_input": {"action": action, "body": body}}

    def brief(self, n, extra=""):
        return (f"You are the single read-only reviewer for {self.PR} at head {n:040x} (base: main).\n{extra}")

    def test_cloud_reviews_count_with_local_ones(self):
        self.assertIsNone(self.run_hook(self.cloud(self.brief(1))))
        self.assertIsNone(self.review(1), "a local reviewer of the same head")
        self.assertIsNone(self.review(2))
        self.assertIsNone(self.run_hook(self.cloud(self.brief(3), shape="session_request")))
        blocks = [{"type": "text", "text": self.brief(4)}, {"type": "image"}]
        for call in (self.cloud(self.brief(4)), self.cloud(self.brief(4), shape="session_request"),
                     self.cloud(self.brief(4), action="update"), self.cloud(blocks),
                     self.cloud("Read AGENTS.md first.", self.brief(4))):
            out = self.run_hook(call)
            self.assertTrue(self.denied(out), call)
            self.assertIn("Split it", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertTrue(self.denied(self.review(4)))
        self.assertIsNone(self.run_hook(self.cloud(self.brief(4, "Extra round: base update"))))

    def test_other_cloud_calls_pass_and_use_no_round(self):
        self.config(PAST)
        implement = f"Implement one issue. {self.PR} at head {9:040x} is related. {TOP} Effort: high"
        calls = [self.cloud(implement), self.cloud(self.brief(9), role="assistant"), self.cloud()]
        calls += [self.cloud(self.brief(9), action=a) for a in ("run", "list", "get", None, ["create"])]
        for body in (None, "x", [], {"job_config": []}, {"job_config": {"ccr": {"events": {}}}},
                     {"job_config": {"ccr": {"events": [None, {"data": "x"}, {"data": {"message": []}}]}}},
                     {"session_request": {"events": [{"payload": {"message": {"role": "user", "content": [1]}}}]}}):
            calls.append({"tool_name": "RemoteTrigger", "tool_input": {"action": "create", "body": body}})
        for call in calls:
            self.assertIsNone(self.run_hook(call), call)
        self.assertEqual(self.logged(), [])
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "state", "review-rounds")))


if __name__ == "__main__":
    unittest.main()
