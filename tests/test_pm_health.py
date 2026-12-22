import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
PR = "https://github.com/acme/demo/pull/42"
HEAD = "a" * 40
SAVE = json.dumps(dict(objective="secret", ownership="worker", decisions="none",
                       evidence="report", next="check"))


def hashed(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


class Health(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name)
        self.t3 = self.home / ".t3/userdata/statev2.sqlite"
        self.trials = self.home / ".claude/dispatch/decisions.sqlite3"

    def state(self, *args, fail=False):
        result = subprocess.run([TOOLS / "pm-state", *args], env=self.env, input=SAVE,
                                text=True, capture_output=True)
        if fail:
            self.assertNotEqual(result.returncode, 0)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def report(self):
        raw = subprocess.check_output([TOOLS / "pm-health"], env=self.env, text=True)
        for word in ("secret", "acme", "private", "https:", HEAD):
            self.assertNotIn(word, raw)
        return json.loads(raw)

    def fixtures(self):
        self.t3.parent.mkdir(parents=True)
        self.trials.parent.mkdir(parents=True)
        db = sqlite3.connect(self.t3)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_subagents(child_thread_id,thread_id,status,completed_at);
            CREATE TABLE orchestration_v2_projection_runs(thread_id,ordinal,status,completed_at);
            INSERT INTO orchestration_v2_projection_subagents VALUES('private-pm','d','completed','end');
            INSERT INTO orchestration_v2_projection_runs VALUES('private-pm',1,'completed','end');
        """)
        trial = sqlite3.connect(self.trials)
        self.addCleanup(trial.close)
        trial.executescript("""
            CREATE TABLE trials(id PRIMARY KEY,result,synthetic);
            CREATE TABLE child_links(id PRIMARY KEY,child_hash);
        """)
        trial.execute("INSERT INTO trials VALUES(?,NULL,0)", (hashed("first"),))
        trial.execute("INSERT INTO child_links VALUES(?,?)", (hashed("first"), hashed("private-pm")))
        trial.commit()
        return db, trial

    def test_missing_and_duplicate(self):
        self.assertEqual(self.report(), dict(assignments=None, pending_trials=None, t3_available=False))
        self.assertEqual(list(self.home.iterdir()), [])
        for key in ("private-one", "private-two"):
            self.state("save", key, "d", key, "--task-key", "private-scope")
            self.state("watch", key, key, PR if key.endswith("one") else PR.replace("acme", "Acme"), HEAD)
        self.state("context", "private-one", "private-one", "180000", "--defer", "secret")
        report = self.report()["assignments"]
        self.assertEqual([x["kind"] for x in report["duplicate_ownership"]], ["pr", "task"])
        for name, count in (("rotation_due", 1), ("deferred", 1), ("unregistered", 2),
                            ("context_unknown", 1), ("pm_unknown", 2)):
            self.assertEqual(report["findings"][name]["count"], count)
        self.state("save", "private-one", "d", "private-one", "--task-key", "other",
                   "--revision", "1", fail=True)

    def test_stale_and_unique(self):
        db, trial = self.fixtures()
        self.state("save", "private-task", "d", "private-pm")
        before = self.trials.read_bytes()
        report = self.report()
        self.assertEqual(self.trials.read_bytes(), before)
        self.assertEqual(report["assignments"]["findings"]["possibly_stale"]["count"], 1)
        self.assertEqual(report["pending_trials"]["missing_outcome"]["refs"], [hashed("first")])
        trial.execute("INSERT INTO child_links VALUES(?,?)", (hashed("other"), hashed("private-pm")))
        trial.commit()
        self.assertIn("unknown", self.report()["pending_trials"])
        db.executescript("INSERT INTO orchestration_v2_projection_runs VALUES('private-pm',2,'completed','end')")
        self.assertIn("pm_unknown", self.report()["assignments"]["findings"])

    def test_finish(self):
        self.fixtures()
        self.state("save", "k", "d", "private-pm")
        finish = ("finish", "k", "d", "private-pm")
        watch = self.state("watch", "k", "private-pm", PR, HEAD)["id"]
        self.state(*finish, "1", fail=True)
        self.state("armed", "k", "d", watch)
        self.state(*finish, "1", fail=True)
        self.assertEqual(self.report()["assignments"]["findings"]["waiting"]["count"], 1)
        self.state("event", "k", "d", watch, "b" * 40)
        self.state(*finish, "2", fail=True)
        self.assertIn("unacknowledged", self.report()["assignments"]["findings"])
        self.state("ack", "k", "private-pm", watch)
        self.state(*finish, "2", fail=True)
        self.state("save", "k", "d", "private-pm", "--revision", "2")
        self.state(*finish, "2", fail=True)
        self.state("finish", "k", "d", "wrong", "3", fail=True)
        self.state("finish", "k", "wrong", "private-pm", "3", fail=True)
        self.state(*finish, "3")
        self.assertTrue(self.state("show", "k")["finished"])
        self.state("watch", "k", "private-pm", PR, HEAD, fail=True)
        self.assertEqual(self.report()["assignments"]["counts"], {"active": 0, "finished": 1})
