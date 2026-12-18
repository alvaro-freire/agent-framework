"""Private synthetic replay and allocation, no host actions."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools/dispatch"
SPEC = importlib.util.spec_from_file_location("pilot", TOOLS / "pilot.py")
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)
ACTION = dict(tier="small", effort="low")


def sha(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / ".claude/dispatch/pilot"
        self.root.parent.mkdir(parents=True, mode=0o700)
        self.source = self.home / "source"
        self.versions = {k: sha(k) for k in ("local", "jev", "clef")}
        self.proposal = dict(eligibility=pilot.ELIGIBLE, versions=self.versions,
                             local=pilot.LOCAL, clef=ACTION)

    def prepare(self, local=pilot.LOCAL, action=ACTION, n=20):
        cases = [dict(base="1" * 40, brief=sha(i), hidden_tests=sha("tests"),
                      environment=sha("env"), budget=sha("budget"), local=local,
                      jev=dict(tier="small", effort="medium"), clef=action) for i in range(n)]
        receipt = pilot.replay["freeze"](self.source, dict(cases=cases, versions=self.versions))
        results, grades = {}, {}
        for job in pilot.replay["load"](self.source)["runs"]:
            cost = 30 if job["action"] == local else 10 if job["action"] == action else 20
            artifact = sha(job["run"])
            results[job["run"]] = dict(inputs=job["inputs"], action=job["action"], artifact=artifact,
                                       tokens=cost, uncached=cost-1, output=1, cache_read=0,
                                       known_cache_write=0, elapsed_ms=3, fix_rounds=0)
            grades[job["packet"]] = dict(artifact=artifact, review="pass", tests="pass", quality=5,
                                         material_findings=0, regression=False)
        pilot.publish(self.source / "results", dict(study=receipt["study"], results=results))
        pilot.publish(self.source / "grades", grades)
        return pilot.init(self.root, self.source)

    def run_pilot(self, cmd, key=None, data=None):
        return pilot.run(self.root, cmd, key, data)

    def test_require_ready(self):
        with self.assertRaises(ValueError):
            self.prepare(n=19)
        self.assertFalse(self.root.exists())

    def test_local_fixed(self):
        with self.assertRaises(ValueError):
            self.prepare(local=dict(tier="top", effort="medium"))

    def test_unsafe_winner_excluded(self):
        self.assertEqual(self.prepare(action=dict(tier="top", effort="high"))["policy"], "jev")

    def test_propensity(self):
        self.prepare()
        config = pilot.read(self.root / "config")
        seen = set()
        for i in range(500):
            choice = pilot.assignment(config, pilot.task_hash(str(i)), self.proposal)
            seen.add((choice["arm"], choice["arm_pct"], choice["propensity_pct"]))
        self.assertEqual(seen, {("local", 70, 75), ("clef", 20, 25), ("explore", 10, 25), ("explore", 10, 75)})
        same = dict(self.proposal, clef=pilot.LOCAL)
        self.assertEqual(self.run_pilot("enroll", "test", same)["propensity_pct"], 100)

    def test_limit_expiry_and_retries(self):
        self.prepare()
        for i in range(30):
            self.run_pilot("enroll", str(i), self.proposal)
        with self.assertRaises(ValueError):
            self.run_pilot("enroll", "31", self.proposal)
        a = self.run_pilot("enroll", "29", self.proposal)
        self.assertEqual(a["action"]["tier"], pilot.select(self.root, "29")["tier"])
        with patch.object(pilot.time, "time", return_value=pilot.read(self.root / "config")["started"] + pilot.HORIZON):
            self.assertTrue(self.run_pilot("report")["expired"])
            with self.assertRaises(ValueError):
                pilot.select(self.root, "29")

    def test_eligibility_and_integrity(self):
        self.prepare()
        for data in (dict(self.proposal, extra=True), dict(self.proposal, versions={}),
                     dict(self.proposal, eligibility=dict(pilot.ELIGIBLE, security=True)),
                     dict(self.proposal, eligibility=dict(pilot.ELIGIBLE, automated_checks=False)),
                     dict(self.proposal, clef=dict(tier="normal", effort="low"))):
            with self.assertRaises(ValueError):
                self.run_pilot("enroll", "task", data)
        self.run_pilot("enroll", "task", self.proposal)
        with self.assertRaises(ValueError):
            self.run_pilot("enroll", "task", dict(self.proposal, clef=pilot.LOCAL))
        self.assertEqual(self.run_pilot("report")["stop"], "integrity")

    def test_deleted_stop_fails_closed(self):
        self.prepare()
        self.run_pilot("enroll", "task", self.proposal)
        self.run_pilot("stop", data="manual")
        (self.root / "events/00000001").unlink()
        with self.assertRaises(ValueError):
            pilot.select(self.root, "task")

    def test_incomplete_snapshot(self):
        self.prepare()
        self.run_pilot("enroll", "task", self.proposal)
        (self.root / "replay/grades").unlink()
        with self.assertRaises(ValueError):
            pilot.select(self.root, "task")

    def test_itt(self):
        self.prepare()
        first = self.run_pilot("enroll", "task", self.proposal)
        self.run_pilot("enroll", "other", self.proposal)
        self.run_pilot("attempt", "task", dict(actual=None, fallback="capacity", request=None))
        self.run_pilot("attempt", "task", dict(actual=pilot.LOCAL, fallback="unavailable", request="a"*32))
        result = dict(result="rework", incident="budget", tokens=3, elapsed_ms=None)
        report = self.run_pilot("outcome", "task", result)
        arm = report["intention_to_treat"][first["arm"]]
        self.assertEqual((arm["fallback"], arm["rework"], arm["attempts"]), (1, 1, 2))
        self.assertEqual(report["stop"], "budget")
        with self.assertRaises(ValueError):
            pilot.select(self.root, "other")
        with self.assertRaises(ValueError):
            self.run_pilot("outcome", "task", result)

    def test_outcome_closes_key_only(self):
        self.prepare()
        self.run_pilot("enroll", "task", self.proposal)
        self.run_pilot("attempt", "task", dict(actual=None, fallback="blocked", request=None))
        self.run_pilot("outcome", "task", dict(result="blocked", incident=None, tokens=None, elapsed_ms=None))
        with self.assertRaises(ValueError):
            pilot.select(self.root, "task")
        self.assertFalse(self.run_pilot("report")["stop"])

    def test_allocate(self):
        study = self.prepare()["study"]
        pool = self.root.parent / "pool.json"
        pool.write_text(json.dumps(dict(instances=[dict(id="codex_private", vendor="codex", slots=2)])))
        pool.chmod(0o600)
        path = self.home / ".t3/userdata/statev2.sqlite"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_runs(provider_instance_id,status);
            CREATE TABLE orchestration_v2_projection_subagents(provider_instance_id,status,origin);
        """)

        def allocate():
            args = [sys.executable, "-IB", TOOLS / "allocate", "implement", "key",
                    "--pilot", "--risk", "small", "--catalog"]
            return json.loads(subprocess.check_output(args, env=dict(os.environ, HOME=str(self.home)),
                              input=b'{"codex_private":{"small":"S","normal":"N"}}'))

        self.assertEqual(allocate()["action"], "manual")
        choice = self.run_pilot("enroll", "key", self.proposal)
        result = allocate()
        self.assertEqual(result["action"], "spawn")
        self.assertEqual(result["tier"], choice["action"]["tier"])
        self.assertEqual(result["target"]["options"]["reasoningEffort"], choice["action"]["effort"])
        self.assertEqual(result["constraints"]["pilot_study"], study)
        self.run_pilot("stop", data="manual")
        self.assertEqual(allocate()["action"], "manual")
        self.assertEqual(self.run_pilot("report")["stop"], "manual")

    def enroll_pair(self):
        self.prepare()
        for key in ("first", "second"):
            self.run_pilot("enroll", key, dict(self.proposal, clef=pilot.LOCAL))
        return dict(actual=pilot.LOCAL, fallback=None, request="a"*32)

    def rejected(self, command, data):
        with self.assertRaises(ValueError):
            self.run_pilot(command, "second", data)
        self.assertEqual(self.run_pilot("report")["stop"], "integrity")

    def test_request_cannot_be_reused(self):
        attempt = self.enroll_pair()
        self.run_pilot("attempt", "first", attempt)
        self.rejected("attempt", attempt)

    def test_failure_alone_stops_selection(self):
        self.run_pilot("attempt", "first", self.enroll_pair())
        result = dict(result="failed", incident=None, tokens=None, elapsed_ms=None)
        self.assertEqual(self.run_pilot("outcome", "first", result)["stop"], "quality")
        with self.assertRaises(ValueError):
            pilot.select(self.root, "second")

    def test_invalid_attempt_is_rejected(self):
        unsafe = dict(tier="top", effort="high")
        self.assertFalse(pilot.safe(unsafe))
        self.rejected("attempt", dict(self.enroll_pair(), actual=unsafe))

    def test_unassigned_challenger_is_rejected(self):
        self.rejected("attempt", dict(self.enroll_pair(), actual=ACTION))

    def test_launched_task_cannot_be_blocked(self):
        self.run_pilot("attempt", "second", self.enroll_pair())
        self.rejected("outcome", dict(result="blocked", incident=None, tokens=None, elapsed_ms=None))

    def test_interrupted_receipt_blocks_selection(self):
        self.enroll_pair()
        (self.root / "next").touch()
        with self.assertRaises(ValueError):
            pilot.select(self.root, "second")
