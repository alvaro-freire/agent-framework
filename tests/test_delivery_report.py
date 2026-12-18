from datetime import datetime, timezone
import json
import subprocess
import sys
import unittest

import test_measure
from test_t3_token_report import TOOL, digest

REPORT = TOOL.with_name("delivery-report")
DAY = "2026-12-16"
TASK = digest("private-task")
ROW = dict(task=TASK, scope="implementation", accepted=True, closed_at=DAY+"T22:00:00Z",
           issue_at=DAY+"T17:00:00Z", pr=digest("private-pr"), merged_at=DAY+"T21:00:00Z",
           first_pass=False, fully_linked=True, human_interventions=0, review_rounds=2,
           regression_7d=None, checked_at=None)


class Delivery(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_measure.Measure()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.add("fix", 1)
        f.add("review", 2)
        self.records = f.home / "closures"
        self.export = f.home / "export"
        self.dispatch = f.home / "dispatch"
        self.write(self.records, ROW)
        self.write(self.export, f.report())

    def write(self, path, *rows):
        path.write_text("\n".join(map(json.dumps, rows)))
        path.chmod(0o600)

    def cli(self, *args, day=DAY, error=False):
        result = subprocess.run([sys.executable, "-IB", REPORT, "--closures", self.records,
                                 "--measure", self.export, "--as-of", datetime.now(timezone.utc).isoformat(),
                                 *(["--day", day] if day else ["--closed-tasks"]), *args],
                                capture_output=True, text=True)
        for marker in ("private-", ROW["pr"], digest("private-child0-trial")):
            self.assertNotIn(marker, result.stdout + result.stderr)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            if day:
                self.assertNotIn(TASK, result.stdout)
            return json.loads(result.stdout)

    def test_two_pass_and_missing_coverage(self):
        other = dict(ROW, task="e"*32, pr=None, merged_at=None, review_rounds=None,
                     first_pass=True, human_interventions=None)
        self.write(self.records, ROW, ROW, other)
        self.assertIsNone(self.cli()["implementation_tokens"]["mean"])
        closed = self.cli(day=None)
        self.assertEqual(closed, [TASK])
        self.write(self.fixture.closed, closed)
        data = self.fixture.report("--closed-tasks", self.fixture.closed)
        self.write(self.export, data)
        result = self.cli()
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(result["accepted_without_measure"], 1)
        self.assertEqual(result["implementation_tokens"], dict(mean=46, total=46, eligible=2, known=1, missing=1))
        self.assertEqual(result["delivery_tokens"]["mean"], 69)
        self.assertEqual(result["issue_to_merge_hours"]["mean"], 4)
        self.assertEqual(result["review_rounds"]["mean"], 2)
        self.assertEqual(result["first_pass"]["mean"], .5)
        self.assertEqual(result["human_interventions"]["missing"], 1)
        self.assertIsNone(result["exhausted_runs"])
        data["tasks"][0]["implementation"]["total"] += 1
        self.write(self.export, data)
        self.cli(error=True)

    def test_maturity_and_missing_followup(self):
        early = dict(ROW, task="b"*32, closed_at="2025-01-01T22:00:00Z", issue_at=None,
                     merged_at="2025-01-01T21:00:00Z")
        self.write(self.records, early)
        self.assertEqual(self.cli(day="2025-01-01")["regression_7d"]["missing"], 1)
        self.write(self.records, dict(early, regression_7d=True, checked_at="2025-01-08T21:00:00Z"))
        self.assertEqual(self.cli(day="2025-01-01")["regression_7d"]["mean"], 1)
        self.write(self.records, dict(early, regression_7d=False, checked_at="2025-01-08T20:59:59Z"))
        self.cli(error=True)

    def test_stale_snapshot_and_partial_links(self):
        self.write(self.records, dict(ROW, fully_linked=False))
        self.assertEqual(self.cli(day=None), [])
        data = json.loads(self.export.read_text())
        data["until"] = DAY+"T21:59:59Z"
        self.write(self.export, data)
        self.cli(day=None, error=True)

    def test_unlinked_history(self):
        self.fixture.db.execute("DROP TABLE task_links")
        self.write(self.export, self.fixture.report())
        self.assertEqual(self.cli(day=None), [])
        result = self.cli()
        self.assertEqual(result["snapshot_unlinked_trials"], 3)
        self.assertIsNone(result["delivery_tokens"]["total"])

    def test_bad_evidence(self):
        for fields in (dict(task="private-task"), dict(scope="review"), dict(accepted=1),
                       dict(review_rounds=True), dict(human_interventions=-1), dict(extra="private-text"),
                       dict(first_pass=True), dict(merged_at=DAY+"T15:00:00Z")):
            self.write(self.records, dict(ROW, **fields))
            self.cli(error=True)
        for fields in (dict(task="b"*32), dict(review_rounds=3)):
            self.write(self.records, ROW, dict(ROW, **fields))
            self.cli(error=True)
        self.write(self.records, ROW)
        self.records.chmod(0o644)
        self.cli(error=True)

    def test_dispatch_window_and_unique_instances(self):
        instance = dict(vendor="codex", instance="b"*32, errors=dict(exhausted=2))
        data = dict(since=DAY+"T00:00:00Z", until="2026-12-17T00:00:00Z", instances=[instance])
        self.write(self.dispatch, data)
        self.assertEqual(self.cli("--dispatch", self.dispatch)["exhausted_runs"], {"codex": 2})
        for fields in (dict(until=DAY+"T20:00:00Z"), dict(instances=[instance, instance])):
            self.write(self.dispatch, dict(data, **fields))
            self.cli("--dispatch", self.dispatch, error=True)

    def test_cutoff_excludes_partial_costs(self):
        self.write(self.records, dict(ROW, closed_at=test_measure.END, merged_at=test_measure.END))
        data = self.fixture.report("--closed-tasks", self.fixture.closed, "--until", test_measure.END)
        self.write(self.export, data)
        result = self.cli()
        for field in ("implementation_tokens", "delivery_tokens"):
            self.assertEqual(result[field]["missing"], 1)
            self.assertIsNone(result[field]["total"])
