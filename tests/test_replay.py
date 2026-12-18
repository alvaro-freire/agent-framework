import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/replay"


def sha(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def manifest(n):
    cases = [dict(base="a" * 40, brief=sha(i), hidden_tests=sha("tests"),
                  environment=sha("env"), budget=sha("limits"),
                  local=dict(tier="normal", effort="medium"),
                  jev=dict(tier="small", effort="medium"),
                  clef=dict(tier="small", effort="medium")) for i in range(n)]
    return dict(cases=cases, versions={k: sha(k) for k in ("local", "jev", "clef")})


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "study"

    def cli(self, command, obj=None, fail=False):
        result = subprocess.run([sys.executable, "-B", str(TOOL), command, str(self.root)],
                                input=obj if isinstance(obj, str) else json.dumps(obj),
                                text=True, capture_output=True)
        if fail:
            self.assertEqual(result.returncode, 1)
            self.assertFalse(result.stdout)
            self.assertNotIn("secret", result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def plan(self, data):
        receipt = self.cli("freeze", data)
        plan = self.cli("plan")
        self.assertEqual(receipt["study"], plan["study"])
        rows = {}
        for job in plan["runs"]:
            self.assertEqual(set(job), {"inputs", "action", "run"})
            key = job.pop("run")
            rows[key] = dict(job, artifact=sha(key), tokens=10 if job["action"]["tier"] == "small" else 20,
                             uncached=3, cache_read=4, known_cache_write=1,
                             output=2 if job["action"]["tier"] == "small" else 12,
                             elapsed_ms=2, fix_rounds=0)
        return dict(study=receipt["study"], results=rows)

    def score(self, data):
        self.cli("record", data)
        packets = self.cli("packets")
        for key, row in packets.items():
            self.assertNotIn(key, data["results"])
            self.assertEqual(set(row), {"brief", "base", "artifact"})
        return {k: dict(artifact=v["artifact"], tests="pass", review="pass", quality=5,
                        regression=False, material_findings=0)
                for k, v in packets.items()}

    def test_blind_complete_unique(self):
        cohort = manifest(20)
        cohort["cases"][0]["clef"] = cohort["cases"][0]["local"]
        batch = self.plan(cohort)
        self.assertEqual(len(batch["results"]), 40)
        self.cli("freeze", cohort, fail=True)
        self.cli("packets", fail=True)
        grades = self.score(batch)
        self.cli("record", batch, fail=True)
        self.assertNotIn("totals", self.cli("summary"))
        self.cli("grade", dict(list(grades.items())[1:]), fail=True)
        self.cli("grade", grades)
        self.cli("grade", grades, fail=True)
        report = self.cli("summary")
        self.assertTrue(report["ready"])
        self.assertEqual(list(report["eligible_actions"]), ["jev"])
        self.assertEqual(report["challengers"]["clef"]["disagreements"], 19)
        self.assertAlmostEqual(report["challengers"]["jev"]["zero_event_upper_95"], .1391, places=4)
        self.assertEqual(report["totals"]["jev"]["tokens"], 200)
        self.assertEqual(report["totals"]["jev"]["context"], 160)
        self.assertEqual(report["totals"]["jev"]["cache_read"], 80)
        self.assertEqual(report["totals"]["jev"]["known_cache_write"], 20)
        self.assertEqual(report["totals"]["jev"]["output"], 40)
        (self.root / "study").chmod(0o644)
        self.cli("summary", fail=True)

    def test_regression(self):
        batch = self.plan(manifest(20))
        grades = self.score(batch)
        bad = next(r["artifact"] for r in batch["results"].values() if r["tokens"] == 10)
        next(g for g in grades.values() if g["artifact"] == bad)["quality"] = 4
        self.cli("grade", grades)
        report = self.cli("summary")
        self.assertFalse(report["ready"])
        self.assertEqual(report["challengers"]["jev"]["regressions"], 1)

    def test_findings_and_regression_independently_block(self):
        data = manifest(20)
        for case in data["cases"]:
            case["clef"] = dict(tier="small", effort="low")
        batch = self.plan(data)
        grades = self.score(batch)
        for policy, field, value in (("jev", "material_findings", 1), ("clef", "regression", True)):
            bad = next(r["artifact"] for r in batch["results"].values()
                       if r["action"] == data["cases"][0][policy])
            next(g for g in grades.values() if g["artifact"] == bad)[field] = value
        self.cli("grade", grades)
        report = self.cli("summary")
        self.assertEqual(report["eligible_actions"], {})
        self.assertEqual(report["totals"]["jev"]["material_findings"], 1)
        self.assertEqual(report["totals"]["clef"]["regression"], 1)

    def test_reject_mismatch(self):
        self.cli("freeze", '{"secret":1,"secret":2}', fail=True)
        data = manifest(2)
        data["cases"][1]["brief"] = sha(0)
        self.cli("freeze", data, fail=True)
        batch = self.plan(manifest(1))
        row = next(iter(batch["results"].values()))
        for key, bad in (("tokens", True), ("cache_read", 6), ("output", -1), ("elapsed_ms", 0), ("action", {}), ("inputs", {})):
            old = row[key]
            row[key] = bad
            self.cli("record", batch, fail=True)
            row[key] = old
        grades = self.score(batch)
        grade = next(iter(grades.values()))
        self.cli("grade", {**grades, next(iter(grades)): dict(grade, regression=1)}, fail=True)
        self.cli("grade", {**grades, next(iter(grades)): dict(grade, material_findings=True)}, fail=True)
        grade["artifact"] = sha("other")
        self.cli("grade", grades, fail=True)
        self.assertFalse(self.cli("summary")["complete"])
