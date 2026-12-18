"""Offline sampling through an isolated wrapper and a fixture T3 projection."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/sample"
REQUEST = "a" * 32
KEY = hashlib.sha256(REQUEST.encode()).hexdigest()[:32]
HANDOFF = ["handoff", REQUEST, "--released", "--non-sensitive", "--scope", "single",
           "--complexity", "simple", "--parent-tier", "normal", "--parent-effort", "low",
           "--child-thread-id", "child-private"]


class Sample(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        root = self.home / ".claude/dispatch"
        root.mkdir(parents=True, mode=0o700)
        self.db = sqlite3.connect(root / "decisions.sqlite3")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE candidates(id TEXT PRIMARY KEY,day,role,skip,risk)")
        with self.db:
            self.db.execute("INSERT INTO candidates VALUES(?,'day','review',NULL,'risky')", (KEY,))
        self.log = root / "invocations"
        self.wrapper = root / "clef-shadow"
        self.wrapper.write_text(f"""#!{sys.executable}
import sys, subprocess
raw = sys.stdin.buffer.read()
with open({str(self.log)!r}, "ab") as out:
    out.write(raw)
subprocess.run([sys.executable, "-IB", {str(TOOL.with_name("shadow"))!r}, "request"],
               input=raw, check=True)
print("private diagnostics", file=sys.stderr)
""")
        self.wrapper.chmod(0o700)

    def cli(self, *args, error=False):
        result = subprocess.run([sys.executable, "-IB", TOOL, *args], env={"HOME": str(self.home)},
                                text=True, capture_output=True)
        for marker in (REQUEST, "private"):
            self.assertNotIn(marker, result.stdout + result.stderr)
        if error:
            self.assertNotEqual(result.returncode, 0)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def test_metadata_and_once(self):
        self.assertTrue(self.cli(*HANDOFF)["sampled"])
        self.cli(*HANDOFF, error=True)
        self.assertEqual(json.loads(self.log.read_text()), dict(request_id=REQUEST, role="review",
            risk="risky", scope="single", complexity="routine", child_thread_id="child-private",
            parent=dict(tier="normal", effort="low")))
        self.cli("outcome", REQUEST, "rework", "--tokens", "123")
        self.cli("outcome", REQUEST, "failed", error=True)
        self.assertEqual(self.db.execute("SELECT result,tokens FROM trials").fetchone(), ("rework", 123))

    def test_local_task_binding_and_features(self):
        for args in (["--task-key", "private brief"], ["--task-key", "x"*257], ["--phase", "fix"],
                     ["--tests", "private"], ["--task-key", "task", "--phase", "private"]):
            self.cli(*HANDOFF, *args, error=True)
        self.assertFalse(self.log.exists())
        self.cli(*HANDOFF, "--task-key", "private-task", "--phase", "retry", "--task-kind", "bugfix",
                 "--file-band", "few", "--verification", "both")
        digest = hashlib.sha256(b"private-task").hexdigest()[:32]
        self.assertEqual(self.db.execute("SELECT * FROM task_links").fetchall(), [(KEY, digest, "retry")])
        self.assertNotIn("private-task", str(list(self.db.iterdump())))
        raw = self.log.read_text()
        for marker in ("private-task", digest, "retry"):
            self.assertNotIn(marker, raw)
        state = json.loads(self.db.execute("SELECT state FROM trials").fetchone()[0])
        self.assertEqual(state, dict(role="review", risk="risky", scope="single", complexity="routine",
                                     task_kind="bugfix", file_band="few", verification="both"))
        self.cli(*HANDOFF, "--task-key", "new", error=True)

    def test_default_phase(self):
        self.cli(*HANDOFF, "--task-key", "task")
        self.assertEqual(self.db.execute("SELECT phase FROM task_links").fetchone(), ("review",))

    def test_pm_only_rejects_review_before_side_effects(self):
        self.cli(*HANDOFF, "--pm-only", error=True)
        self.cli("skip", REQUEST, "sensitive", "--pm-only", error=True)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.db.execute("SELECT skip FROM candidates").fetchone(), (None,))
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='sample_attempts'").fetchone())
        self.cli(*HANDOFF)
        self.cli("outcome", REQUEST, "failed", "--pm-only", error=True)
        self.assertEqual(self.db.execute("SELECT result FROM trials").fetchone(), (None,))

    def test_pm_only_lifecycle(self):
        other = "b" * 32
        with self.db:
            self.db.execute("UPDATE candidates SET role='pm'")
            self.db.execute("INSERT INTO candidates VALUES(?,'day','pm',NULL,'small')",
                            (hashlib.sha256(other.encode()).hexdigest()[:32],))
        self.assertTrue(self.cli(*HANDOFF, "--pm-only")["sampled"])
        self.assertTrue(self.cli("outcome", REQUEST, "failed", "--pm-only")["recorded"])
        self.assertTrue(self.cli("skip", other, "abandoned", "--pm-only")["recorded"])

    def test_invalid_and_skipped(self):
        for arg in ("--released", "--non-sensitive"):
            self.cli(*(v for v in HANDOFF if v != arg), error=True)
        for index, value in [(1, "b"*32), (7, "private"), (-1, "private brief")]:
            args = HANDOFF.copy()
            args[index] = value
            self.cli(*args, error=True)
        self.assertEqual(self.cli("reconcile", "--apply")["unsampled"], [KEY])
        self.cli("skip", REQUEST, "sensitive")
        self.cli(*HANDOFF, error=True)
        self.assertFalse(self.log.exists())

    def test_encoded_thread_and_exact_options(self):
        for index in (2, 3):
            args = HANDOFF.copy()
            args[index] = args[index][:-1]
            self.cli(*args, error=True)
        child = "thread:delegated-task:command%3Amcp%3AUUID%3Adelegate-task%3AUUID"
        self.cli(*HANDOFF[:-1], child)
        self.assertEqual(json.loads(self.log.read_text())["child_thread_id"], child)

    def test_unavailable(self):
        self.wrapper.unlink()
        self.assertEqual(self.cli(*HANDOFF), {"skipped": "unavailable"})
        self.assertEqual(self.db.execute("SELECT skip FROM candidates").fetchone(), ("unavailable",))

    def test_partial_failure(self):
        with self.wrapper.open("a") as out:
            out.write("sys.exit(1)\n")
        args = HANDOFF[:-2]
        args[7] = "complex"
        self.assertFalse(self.cli(*args)["wrapper_completed"])
        self.assertEqual(json.loads(self.log.read_text())["complexity"], "novel")
        self.assertEqual(self.cli("reconcile", "--apply")["pending"], [KEY])
        self.cli("outcome", REQUEST, "failed")

    def test_reconcile(self):
        self.cli(*HANDOFF)
        self.assertIn("warning", self.cli("reconcile"))
        path = self.home / ".t3/userdata/statev2.sqlite"
        path.parent.mkdir(parents=True)
        prefix = "orchestration_v2_projection_"
        with closing(sqlite3.connect(path)) as t3:
            t3.executescript(f"""
                CREATE TABLE {prefix}runs(thread_id,ordinal,status,completed_at);
                CREATE TABLE {prefix}subagents(thread_id,child_thread_id,status,completed_at);
                INSERT INTO {prefix}subagents VALUES('parent','child-private','failed','end');
                INSERT INTO {prefix}runs VALUES('child-private',1,'completed','end');
            """)
            self.assertEqual(self.cli("reconcile", "--apply")["pending"], [KEY])
            t3.executescript(f"""
                UPDATE {prefix}runs SET status='failed';
                INSERT INTO {prefix}runs VALUES('child-private',2,'failed','end');
            """)
            self.assertEqual(self.cli("reconcile", "--apply")["pending"], [KEY])
            t3.executescript(f"DELETE FROM {prefix}runs WHERE ordinal=2;")
        with self.db:
            self.db.execute("INSERT INTO child_links SELECT 'other',child_hash FROM child_links")
        self.assertEqual(self.cli("reconcile", "--apply")["pending"], [KEY])
        with self.db:
            self.db.execute("DELETE FROM child_links WHERE id='other'")
        self.assertEqual(self.cli("reconcile")["confirmed_failed"], [KEY])
        self.assertEqual(self.cli("reconcile", "--apply")["recorded"], 1)
        self.assertEqual(self.cli("reconcile", "--apply")["recorded"], 0)
        self.assertEqual(self.db.execute("SELECT result FROM trials").fetchone(), ("failed",))
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
