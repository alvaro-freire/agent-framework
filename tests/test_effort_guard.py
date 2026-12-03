"""Tests for hooks/effort-guard.py. Run: python3 -m unittest discover -s tests"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "effort-guard.py")
T3 = "mcp__t3-code__delegate_task"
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
    def delegate(options, task="Do the thing."):
        return {"tool_name": T3, "session_id": "s", "cwd": "/x", "tool_input": {
            "task": task, "target": {"provider": "claudeAgent", "options": options}}}


class Enforcing(Base):
    def setUp(self):
        super().setUp()
        self.config(PAST)

    def test_effort_missing_allows(self):
        self.assertIsNone(self.run_hook(self.agent()))
        self.assertIsNone(self.run_hook(self.delegate({})))
        self.assertIsNone(self.run_hook({"tool_name": T3, "tool_input": {"task": "x"}}))
        self.assertEqual(self.logged(), [])

    def test_medium_and_low_allow(self):
        for e in ("medium", "low", "MEDIUM"):
            self.assertIsNone(self.run_hook(self.agent(e)))
            self.assertIsNone(self.run_hook(self.delegate({"effort": e})))
        self.assertEqual(self.logged(), [])

    def test_high_without_reason_denied(self):
        for e in ("high", "xhigh", "max", "ultrathink", "High"):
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
        self.assertIsNone(self.run_hook(self.delegate([{"id": "model", "value": "opus"}, "junk", 3])))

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


class Observe(Base):
    def test_observe_logs_only(self):
        self.config(FUTURE)
        self.assertIsNone(self.run_hook(self.agent("high")))
        self.assertIsNone(self.run_hook(self.delegate({"effort": "max"})))
        self.assertEqual([r["event"] for r in self.logged()], ["effort-would-deny", "effort-would-deny"])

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


if __name__ == "__main__":
    unittest.main()
