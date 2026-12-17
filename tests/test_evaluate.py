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

    def request(self, key, risk="small", role="implement", **extra):
        shadow(self.db, "request", dict(request_id=key, role=role, risk=risk,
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
        self.request("extract", role="extract")
        self.request("reserved")
        with self.db:
            self.db.execute("INSERT INTO suggestions VALUES (?,'jev',NULL,1)", (digest("reserved"),))
        for key, result in (("a", "first_pass"), ("b", "failed"), ("c", "rework"),
                            ("other", "failed"), ("extract", "first_pass")):
            shadow(self.db, "outcome", dict(request_id=key, result=result))
        with self.db:
            report = module["evaluate"](self.db, {}, None, NOW)
        groups = report["groups"]
        self.assertEqual(report["real_trials"], 8)
        self.assertEqual(set(groups), {"implement/small", "implement/risky", "extract/small"})
        labels = ("first_pass", "rework", "failed", "pending")
        for name, expected in (("implement/small", (1, 1, 1, 3)), ("implement/risky", (0, 0, 1, 0)),
                               ("extract/small", (1, 0, 0, 0))):
            self.assertEqual(tuple(groups[name]["all"][k] for k in labels), expected)
            for counts in groups[name].values():
                self.assertEqual(sum(counts[k] for k in labels), counts["trials"])
        group = groups["implement/small"]
        for key in ("tier", "effort", "tier_effort", "agree", "missing", "unresolved"):
            self.assertEqual(group[key]["trials"], 1)
        self.assertEqual(group["effort"]["failed"], 1)
        self.assertEqual(group["tier"]["first_pass"], 1)
        self.assertEqual(group["agree"]["rework"], 1)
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
        for metric in ("tokens", "window_tokens", "fix_rounds"):
            self.assertEqual(counts[metric + "_known"], 1)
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

    def test_known_zero_and_missing(self):
        self.request("unknown")
        self.request("extra")
        shadow(self.db, "outcome", dict(request_id="private", result="first_pass", tokens=0))
        counts = self.report([dict(request_id="private", fix_rounds=0),
                              dict(request_id="extra", tokens=37)])["all"]
        self.assertEqual(counts["trials"], 3)
        self.assertEqual(counts["tokens_known"], 2)
        self.assertEqual(counts["tokens_sum"], 37)
        self.assertEqual(counts["fix_rounds_known"], 1)
        self.assertIn("fix_rounds_sum", counts)
        self.assertEqual(counts["fix_rounds_sum"], 0)

    def test_missing_database(self):
        path = self.path.with_name("missing")
        run = subprocess.run([sys.executable, "-B", str(TOOL), "--db", str(path)],
                             capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(path.exists())
        self.assertEqual(run.stdout, "")
        self.assertNotIn(str(path), run.stderr)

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
