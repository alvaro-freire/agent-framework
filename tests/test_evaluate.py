"""Private, offline evaluation against the shadow writer's schema."""
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/evaluate"
module = runpy.run_path(str(TOOL))
shadow = module["shadow"]["process"]
digest = module["dispatch"]._id
BASE = dict(tier="normal", effort="medium")
NOW = 1000000


class Evaluate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.request("private", child_thread_id="secret")
        self.request("probe", synthetic=True)

    def request(self, key, risk="small", **extra):
        shadow(self.db, "request", dict(request_id=key, role="implement", risk=risk,
                                        scope="single", complexity="routine", parent=BASE, **extra))

    def report(self, rows=(), path=None):
        records = module["evidence"](map(json.dumps, rows), True, NOW)
        with self.db:
            return module["evaluate"](self.db, records, path, NOW)["groups"]["implement/small"]

    def test_partition(self):
        for key, tier, effort in (("a", "small", "medium"), ("b", "normal", "low"),
                                  ("c", "normal", "medium"), ("d", "top", "high")):
            self.request(key)
            shadow(self.db, "import", dict(request_id=key, source="jev", choice=dict(tier=tier, effort=effort)))
        self.request("other", "risky")
        self.request("reserved")
        with self.db:
            self.db.execute("INSERT INTO suggestions VALUES (?,'jev',NULL,1)", (digest("reserved"),))
        shadow(self.db, "outcome", dict(request_id="b", result="failed"))
        group = self.report()
        for key in ("tier", "effort", "tier_effort", "agree", "missing", "unresolved"):
            self.assertEqual(group[key]["trials"], 1)
        self.assertEqual(group["effort"]["failed"], 1)
        self.assertEqual(group["all"]["pending"], 5)
        self.assertEqual(group["all"]["ci_missing"], 6)

    def test_followup(self):
        row = dict(trial=digest("private"), tests="pass", ci="fail", review="fail",
                   opened_at=100, merged_at=200, checked_at=604999, reopened_7d=True, regression_7d=False)
        self.assertEqual(self.report([row])["all"]["reopened_7d_unknown"], 1)
        row["checked_at"] += 1
        counts = self.report([row])["all"]
        for key in ("tests_pass", "ci_fail", "review_fail", "reopened_7d_yes", "regression_7d_no"):
            self.assertEqual(counts[key], 1)
        self.assertEqual(counts["merge_seconds_sum"], 100)
        row.update(merged_at=NOW, checked_at=NOW)
        self.assertEqual(self.report([row])["all"]["regression_7d_unknown"], 1)

    def test_window(self):
        shadow(self.db, "outcome", dict(request_id="private", result="rework", tokens=700))
        row = dict(child=digest("secret"), trials=[digest("private")], reused_thread=False,
                   usage=dict(total=200), followup_runs=3, repeat_attempts=1)
        path = self.path.with_name("details")

        def measure(*rows):
            path.write_text(json.dumps(dict(children=len(rows), details=rows)))
            return self.report([dict(request_id="private", tokens=700, fix_rounds=2)], path)["all"]

        counts = measure(row)
        self.assertEqual(counts["tokens_sum"], 700)
        self.assertEqual(counts["window_tokens_sum"], 200)
        self.assertEqual(counts["fix_rounds_sum"], 2)
        self.assertEqual(counts["window_followup_runs_sum"], 3)
        self.assertEqual(counts["window_repeat_attempts_sum"], 1)
        self.assertNotIn("window_tokens_sum", measure(dict(row, usage=None)))
        self.assertNotIn("window_tokens_sum", measure(dict(row, reused_thread=True, trials=None)))
        self.assertNotIn("window_tokens_sum", measure(dict(row, trials=row["trials"]+[digest("other")])))
        with self.assertRaises(ValueError):
            measure(row, row)
        with self.assertRaises(ValueError):
            measure(dict(row, child=digest("other")))

    def test_invalid(self):
        shadow(self.db, "outcome", dict(request_id="private", result="first_pass", tokens=10))
        for value in (dict(tokens=9), dict(tokens=True), dict(fix_rounds=1), dict(extra=1),
                      dict(tests="unknown"), dict(checked_at=5), dict(regression_7d=False),
                      dict(merged_at=NOW+1), dict(merged_at=1, opened_at=2)):
            with self.assertRaises(ValueError):
                self.report([dict(request_id="private", **value)])
        for key in ("probe", "unknown", "private"):
            with self.assertRaises(ValueError):
                self.report([dict(request_id=key, tokens=10), dict(trial=digest("private"), tokens=10)])

    def test_cli(self):
        before = self.path.read_bytes()
        cmd = [sys.executable, "-B", str(TOOL), "--db", str(self.path), "--evidence"]
        raw = '{"request_id":"private","tokens":0}'
        file = self.path.with_name("evidence")
        file.write_text(raw)
        for arg, data in ((str(file), ""), ("-", raw.replace("{", '{"tokens":2,')), ("-", raw)):
            run = subprocess.run(cmd+[arg], input=data, capture_output=True, text=True)
            self.assertEqual(run.returncode == 0, data == raw)
            for value in ("private", digest("private"), digest("secret"), str(self.path)):
                self.assertNotIn(value, run.stdout+run.stderr)
        self.assertEqual(json.loads(run.stdout)["real_trials"], 1)
        self.assertEqual(before, self.path.read_bytes())
