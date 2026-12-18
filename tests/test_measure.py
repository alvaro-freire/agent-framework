import json
import os
import sqlite3
import subprocess
import sys
import unittest

import test_t3_token_report as fixture
from test_t3_token_report import PREFIX, SESSION, START, END, digest


class Measure(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixture.TokenReport()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.home = f.home
        self.shadow = self.home / "db"
        db = self.db = sqlite3.connect(self.shadow)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE trials(id,state,result,synthetic);
            CREATE TABLE child_links(id,child_hash);
            CREATE TABLE task_links(id,task_hash,phase);
            CREATE TABLE launch_choices(id,instance_hash,model_hash,tier,effort,vendor,vendor_pin,instance_pin,routing_reason);
        """)
        f.db.executescript(f"""
            DELETE FROM {PREFIX}subagents;
            DELETE FROM {PREFIX}provider_threads;
            DELETE FROM {PREFIX}runs;
            ALTER TABLE {PREFIX}runs ADD COLUMN provider_instance_id;
            ALTER TABLE {PREFIX}runs ADD COLUMN payload_json;
        """)
        self.closed = self.home / "closed"
        self.closed.write_text(json.dumps([digest("private-task")]))
        self.catalog = self.home / "catalog"
        self.catalog.write_text(json.dumps({"private-seat": {"normal": "private-choice"}}))
        self.add("implement", 0)

    def add(self, phase, index):
        f = self.fixture
        ref = SESSION[:-1] + str(index)
        child = "private-child" + str(index)
        trial = digest(child + "-trial")
        role = "review" if phase == "review" else "implement"
        self.db.execute("INSERT INTO trials VALUES(?,?,?,0)", (trial, json.dumps(dict(role=role)), "first_pass"))
        self.db.execute("INSERT INTO child_links VALUES(?,?)", (trial, digest(child)))
        self.db.execute("INSERT INTO task_links VALUES(?,?,?)", (trial, digest("private-task"), phase))
        self.db.execute("INSERT INTO launch_choices VALUES(?,?,?,?,?,'codex',1,0,'pinned')", (
            trial, digest("private-seat"), digest("private-choice"), "normal", "medium"))
        f.db.execute(f"INSERT INTO {PREFIX}subagents VALUES(?,'parent',?,?,'app_owned','codex','{{}}')",
                     (child, START, END))
        selection = dict(instanceId="private-seat", model="private-choice",
                         options=[dict(id="reasoningEffort", value="high")])
        f.db.execute(f"INSERT INTO {PREFIX}runs VALUES(?,?,?,1,?,?)",
                     (child, START, END, "private-seat", json.dumps(dict(startedAt=START, modelSelection=selection))))
        f.db.execute(f"INSERT INTO {PREFIX}provider_threads VALUES(?,?,?)",
                     (child, "codex", json.dumps(dict(nativeThreadRef=dict(nativeId=ref)))))
        for folder in ("sessions", "archived_sessions"):
            f.log(f".codex/{folder}/rollout-{ref}.jsonl", [
                dict(type="turn_context", timestamp=START, payload=dict(model="private-choice", effort="high")),
                fixture.event(START, 23)])

    def report(self, *args):
        self.db.commit()
        self.fixture.db.commit()
        raw = subprocess.check_output([sys.executable, "-IB", fixture.TOOL.with_name("measure"),
                                       "--db", self.shadow, *args], text=True, env=dict(os.environ, HOME=str(self.home)))
        self.assertNotIn("private-", raw)
        self.assertNotIn(SESSION[:-1], raw)
        return json.loads(raw)

    def test_scopes_and_execution(self):
        for i, phase in enumerate(("fix", "retry", "review", "verify"), 1):
            self.add(phase, i)
        self.assertFalse(self.report()["tasks"][0]["complete"])
        result = self.report("--closed-tasks", self.closed, "--catalog", self.catalog)
        task, = result["tasks"]
        self.assertTrue(task["complete"])
        self.assertEqual(task["implementation"]["total"], 69)
        self.assertEqual(task["primary_outcome"], "first_pass")
        self.assertEqual(task["outcome"], "rework")
        self.assertEqual(result["by_outcome"]["rework"]["delivery"]["complete"], 115)
        self.assertEqual([task["delivery"][k] for k in ("uncached", "cache_read", "output")], [25, 75, 15])
        actual = task["trials"][0]["runs"][0]["executed"]
        self.assertEqual((actual["tier"], actual["effort"], actual["differences"]), ("normal", "high", ["effort"]))

    def test_historical_and_ambiguous_catalog(self):
        self.db.executescript("DROP TABLE task_links; DROP TABLE launch_choices;")

        task, = self.report()["tasks"]
        self.assertIsNone(task["task"])
        self.assertFalse(task["complete"])
        self.assertIsNone(task["trials"][0]["requested"])
        self.assertEqual(task["trials"][0]["runs"][0]["executed"]["tier"], "unknown")
        self.catalog.write_text(json.dumps({"private-seat": dict(normal="private-choice", top="private-choice")}))
        task, = self.report("--catalog", self.catalog)["tasks"]
        self.assertEqual(task["trials"][0]["runs"][0]["executed"]["tier"], "unknown")

    def test_open_clipped_and_shared(self):
        def task(*args):
            row, = self.report("--closed-tasks", self.closed, *args)["tasks"]
            self.assertFalse(row["complete"])
            return row
        self.assertIsNone(task("--since", END)["delivery"])
        self.fixture.db.execute(f"UPDATE {PREFIX}runs SET completed_at=NULL")
        self.assertEqual(task()["delivery"]["total"], 23)
        self.fixture.db.execute(f"INSERT INTO {PREFIX}provider_threads SELECT 'parent',provider,payload_json FROM {PREFIX}provider_threads")
        self.assertIsNone(task()["delivery"])

    def test_duplicate_assignment_and_missing_binding(self):
        self.add("fix", 1)
        self.db.execute("UPDATE child_links SET child_hash=?", (digest("private-child0"),))
        task, = self.report("--closed-tasks", self.closed)["tasks"]
        self.assertIsNone(task["delivery"])
        self.db.execute("DELETE FROM trials")
        task, = self.report("--closed-tasks", self.closed)["tasks"]
        self.assertFalse(task["complete"])

    def test_selection_does_not_prove_execution(self):
        for path in self.home.rglob("*.jsonl"):
            path.write_text(json.dumps(fixture.event(START, 23)) + "\n")
        task, = self.report("--catalog", self.catalog)["tasks"]
        run, = task["trials"][0]["runs"]
        self.assertEqual(run["selected"]["tier"], "normal")
        self.assertIsNone(run["executed"])

    def test_failed_fix(self):
        self.add("fix", 1)
        self.db.execute("UPDATE trials SET result='failed' WHERE id=?", (digest("private-child1-trial"),))
        task, = self.report()["tasks"]
        self.assertEqual(task["outcome"], "failed")

    def test_inclusive_run_end_at_exclusive_cutoff(self):
        for path in (self.home / ".codex").rglob("*.jsonl"):
            with path.open("a") as output:
                print(json.dumps(fixture.event(END, 46)), file=output)
        args = ("--closed-tasks", self.closed)
        full, = self.report(*args)["tasks"]
        self.assertTrue(full["complete"])
        self.assertEqual(full["delivery"]["total"], 46)
        clipped, = self.report(*args, "--until", END)["tasks"]
        self.assertEqual(clipped["delivery"]["total"], 23)
        self.assertIn("open_or_clipped", clipped["trials"][0]["gaps"])
        self.assertFalse(clipped["complete"])

    def test_unmeasured_and_overlapping_runs(self):
        db = self.fixture.db
        db.execute(f"UPDATE {PREFIX}runs SET completed_at='2026-12-16T19:00:00Z'")
        db.execute(f"INSERT INTO {PREFIX}runs VALUES(?,?,?,2,?,?)",
                   ("private-child0", "2026-12-16T20:00:00Z", END, "private-seat", "{}"))
        for gap in ("unmeasured_run", "overlap"):
            task, = self.report("--closed-tasks", self.closed)["tasks"]
            self.assertIn(gap, task["trials"][0]["gaps"])
            self.assertFalse(task["complete"])
            db.execute(f"UPDATE {PREFIX}runs SET completed_at=?", (END,))
