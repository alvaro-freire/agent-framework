import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from test_delivery_report import REPORT, ROW, TASK


class TaskOutcomes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "snapshot?#"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE candidates(id PRIMARY KEY,role,skip);
            CREATE TABLE trials(id PRIMARY KEY,result,synthetic);
            CREATE TABLE task_links(id PRIMARY KEY,task_hash,phase);
        """)
        self.n = 0

    def add(self, task=TASK, phase="implement", result="first_pass", role="implement", synthetic=0):
        self.n += 1
        self.db.execute("INSERT INTO candidates VALUES(?,?,NULL)", (self.n, role))
        if task:
            self.db.execute("INSERT INTO task_links VALUES(?,?,?)", (self.n, task, phase))
        if result != "missing":
            self.db.execute("INSERT INTO trials VALUES(?,?,?)", (self.n, result, synthetic))

    def report(self, *args, error=False):
        self.db.commit()
        before = self.path.read_bytes()
        p = subprocess.run([REPORT.with_name("task-outcomes"), "--db", self.path, *args],
                           capture_output=True, text=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(TASK, p.stdout + p.stderr)
        if error:
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(p.stdout)
        else:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

    def test_cohorts(self):
        self.add()
        self.add(phase="review", role="review")
        self.add(synthetic=1)
        self.add(None)
        self.add("a"*32, "fix")
        self.add("b"*32)
        self.add("b"*32)
        self.add("c"*32, result="missing")
        self.add("d"*32, role="pm")
        self.add("e"*32, result="failed")
        self.add("e"*32, "retry")
        result = self.report()
        self.assertIsNone(result["delivery"])
        self.assertEqual(result["coverage"]["unlinked_implement_trials"], 1)
        self.assertEqual(result["initial_assignments"], dict(first_pass=1, pending=1, failed=1, rework=0))
        self.assertEqual(result["implementation_tasks"], dict(
            unique_initial=3, ambiguous=2, missing_initial=1, with_fix=1, with_retry=1,
            pending=1, first_pass_without_followup=1))

    def test_delivery_needs_explicit_evidence(self):
        ledger = self.path.with_name("closures")
        ledger.write_text(json.dumps(dict(ROW, first_pass=True)))
        ledger.chmod(0o600)
        self.add()
        self.assertEqual(self.report("--closures", ledger)["delivery"]["first_pass"], 1)
        self.add(phase="fix")
        report = self.report("--closures", ledger)
        self.assertEqual(report["implementation_tasks"]["first_pass_without_followup"], 0)
        self.assertEqual(report["delivery"]["conflicting_first_pass"], 1)
        ledger.write_text(json.dumps(ROW))
        self.assertEqual(self.report("--closures", ledger)["delivery"]["accepted"], 1)
        ledger.chmod(0o644)
        self.report("--closures", ledger, error=True)

    def test_legacy_unlinked(self):
        self.add(None)
        self.db.execute("DROP TABLE task_links")
        self.assertEqual(self.report()["coverage"]["unlinked_implement_trials"], 1)

    def test_candidate_only(self):
        self.add(None, result="missing")
        self.db.executescript("DROP TABLE trials; DROP TABLE task_links;")
        result = self.report()
        self.assertEqual(result["coverage"]["unsampled_implement_candidates"], 1)
        self.assertEqual(sum(result["initial_assignments"].values()), 0)

    def test_link_before_first_trial_and_terminal_skips(self):
        self.add(result="missing")
        self.db.execute("DROP TABLE trials")
        result = self.report()
        self.assertEqual(result["initial_assignments"]["pending"], 1)
        self.assertEqual(result["coverage"]["unsampled_implement_candidates"], 1)
        self.assertEqual(result["implementation_tasks"]["pending"], 1)
        for reason in ("unavailable", "abandoned", "sensitive"):
            with self.subTest(reason=reason):
                self.db.execute("UPDATE candidates SET skip=?", (reason,))
                result = self.report()
                self.assertEqual(result["coverage"]["skipped_implement_candidates"], 1)
                self.assertEqual(result["coverage"]["unsampled_implement_candidates"], 0)
                self.assertEqual(result["implementation_tasks"]["ambiguous"], 1)
                self.assertEqual(result["implementation_tasks"]["pending"], 0)
                self.assertEqual(sum(result["initial_assignments"].values()), 0)

    def test_pending_retry_with_skipped_initial(self):
        self.add(result="missing")
        self.db.execute("UPDATE candidates SET skip='unavailable'")
        self.add(phase="retry", result=None)
        tasks = self.report()["implementation_tasks"]
        self.assertEqual(tasks["ambiguous"], 1)
        self.assertEqual(tasks["pending"], 1)
        self.db.execute("UPDATE trials SET result='first_pass'")
        self.assertEqual(self.report()["implementation_tasks"]["pending"], 0)

    def test_trials_only(self):
        self.add()
        self.add(synthetic=1)
        self.db.executescript("DROP TABLE candidates; DROP TABLE task_links;")
        result = self.report()
        self.assertEqual(result["coverage"]["missing_candidate_trials"], 1)
        self.assertEqual(sum(result["implementation_tasks"].values()), 0)

    def test_invalid_snapshots(self):
        self.db.executescript("DROP TABLE candidates; DROP TABLE trials; DROP TABLE task_links;")
        self.report(error=True)
        self.db.execute("CREATE TABLE unrelated(id PRIMARY KEY)")
        self.report(error=True)
        self.db.execute("CREATE TABLE candidates(id TEXT PRIMARY KEY,role TEXT,skip TEXT)")
        for ddl in ("CREATE TABLE trials(id PRIMARY KEY,result)",
                    "CREATE TABLE trials(id,result,synthetic)",
                    "CREATE TABLE trials(id PRIMARY KEY,result,synthetic TEXT)",
                    "CREATE VIEW trials AS SELECT id, role AS result, 0 AS synthetic FROM candidates"):
            self.db.execute(ddl)
            self.report(error=True)
            self.db.execute("DROP VIEW trials" if "VIEW" in ddl else "DROP TABLE trials")
