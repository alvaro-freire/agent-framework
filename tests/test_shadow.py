"""Offline typed decision experiments. Mock both spend and HTTPS."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/shadow"
shadow = runpy.run_path(str(TOOL))
PARENT = dict(tier="normal", effort="medium")
SAMPLE = dict(role="implement", risk="small", scope="single", complexity="routine", parent=PARENT)
OTHER = dict(tier="small", effort="low")


class Shadow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, HOME=tmp.name, SHADOW_LIVE="1", SHADOW_BORROW="0", SHADOW_TYPED_RATES="0", SHADOW_JEV_MODEL="private",
                         TYPESAFE_API_KEY="secret", CLOUDFLARE_API_TOKEN="secret",
                         CLOUDFLARE_ACCOUNT_ID="a"*32, SHADOW_CF_MODEL="@cf/cloudflare/private")
        env.start()
        self.addCleanup(env.stop)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for name, target in [("web", "http.client.HTTPSConnection"), ("check", "subprocess.run")]:
            mock = patch(target)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.response = self.web.return_value.getresponse.return_value
        self.response.status = 200
        self.body = dict(answers={k: dict(choice=v) for k, v in OTHER.items()})
        self.request = self.call("request", **SAMPLE)

    def call(self, mode, request_id="sensitive", **req):
        return shadow["process"](self.db, mode, dict(req, request_id=request_id))

    def test_import_replay_and_report(self):
        self.assertEqual(self.call("request", **SAMPLE), self.request)
        for _ in range(2):
            self.call("import", source="jev", choice=OTHER)
            self.call("outcome", result="rework", tokens=100)
        self.call("request", "probe", synthetic=True, **SAMPLE)
        self.call("outcome", "probe", result="first_pass")
        self.assertEqual(self.call("report")["missing"], {"clef":1, "jev":0})
        report = self.call("report")["by_source"]
        self.assertEqual(report["parent"]["agree"], report["jev"]["disagree"])
        self.assertEqual(report["parent"]["agree"], dict(samples=1, first_pass=0, failed=0,
                                                           rework=1, measured=1, tokens=100))
        with self.assertRaises(ValueError):
            self.call("import", source="jev", choice=PARENT)
        with self.assertRaises(ValueError):
            self.call("outcome", result="failed")
        with self.assertRaises(ValueError):
            self.call("predict", source="clef")
        self.web.assert_not_called()
        self.check.assert_not_called()

    def test_sanitized_live_requests(self):
        for source in ("jev", "clef"):
            body = self.body if source == "jev" else dict(success=True, result=self.body)
            self.response.read.return_value = json.dumps(body).encode()
            for _ in range(2):
                self.assertEqual(self.call("predict", source=source), {"choice": OTHER})
            args = self.web.return_value.request.call_args.args
            self.assertEqual(json.loads(args[2]), dict(self.request, model="private"))
            self.assertEqual(self.request["state"], {k: v for k, v in SAMPLE.items() if k != "parent"})
            self.assertEqual(self.check.call_args.args[0][3:5], ["0.01", "--record"])
        self.assertEqual(self.check.call_count, 2)
        self.assertEqual(self.web.call_count, 2)
        data = str(list(self.db.iterdump()))
        for value in ("sensitive", "private", "secret", "a"*32):
            self.assertNotIn(value, data)

    def test_optional_features_bounded_and_validated_before_spend(self):
        observations = {k: max(v, key=len) for k, v in shadow["FEATURES"].items()}
        for name in [*observations, "task_key", "phase", "brief"]:
            with self.assertRaises(ValueError):
                self.call("request", "extra", **SAMPLE, **{name: "private"})
        request = self.call("request", "extra", **SAMPLE, **observations)
        self.assertEqual(request["state"], dict(self.request["state"], **observations))
        with self.assertRaises(ValueError):
            self.call("request", "extra", **SAMPLE)
        for source in ("jev", "clef"):
            body = self.body if source == "jev" else dict(success=True, result=self.body)
            self.response.read.return_value = json.dumps(body).encode()
            self.call("predict", "extra", source=source)
            raw = self.web.return_value.request.call_args.args[2]
            self.assertLessEqual(len(raw), 2048)
            self.assertEqual(json.loads(raw), dict(request, model="private"))
        self.assertEqual(self.call("report")["missing"], {"jev": 1, "clef": 1})

    def test_invalid_stored_state_never_leaves_host(self):
        with self.db:
            self.db.execute("UPDATE trials SET state=?", (json.dumps(dict(self.request["state"], brief="private")),))
        with self.assertRaises(ValueError):
            self.call("predict", source="jev")
        self.web.assert_not_called()
        self.check.assert_not_called()

    def test_child_link_is_private_and_immutable(self):
        for _ in range(2):
            self.assertEqual(self.call("request", "launch", child_thread_id="private-child", **SAMPLE), self.request)
        link = self.db.execute("SELECT * FROM child_links").fetchone()
        digest = shadow["dispatch"]._id
        self.assertEqual(link, (digest("launch"), digest("private-child")))
        for other in ("changed", "", None):
            with self.assertRaises(ValueError):
                self.call("request", "launch", child_thread_id=other, **SAMPLE)
        self.response.read.return_value = json.dumps(self.body).encode()
        self.call("predict", "launch", source="jev")
        self.assertEqual(json.loads(self.web.return_value.request.call_args.args[2]),
                         dict(self.request, model="private"))
        self.call("outcome", "launch", result="first_pass")
        self.assertNotIn("private-child", str(list(self.db.iterdump())))

    def test_spend_denied(self):
        self.check.side_effect = subprocess.CalledProcessError(1, "check")
        with self.assertRaises(subprocess.CalledProcessError):
            self.call("predict", source="clef")
        self.web.assert_not_called()

        self.assertEqual(self.call("report")["failures"], [dict(reason="daily-spend", source="clef", count=1)])
        self.call("request", "probe", synthetic=True, **SAMPLE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.call("predict", "probe", source="clef")
        self.assertEqual(self.call("report")["failures"][0]["count"], 1)

    def test_legacy_and_skip_integrity(self):
        self.db.executescript("""
            DROP TABLE failures;
            DROP TABLE allocations;
            DROP TABLE candidates;
            CREATE TABLE candidates(id TEXT PRIMARY KEY, day TEXT, role TEXT, skip TEXT);
        """)
        self.db.execute("INSERT INTO candidates VALUES(?,date('now'),'implement',NULL)",
                        (shadow["dispatch"]._id("child"),))
        self.db.commit()
        self.assertEqual(self.call("report")["by_source"]["parent"]["agree"]["samples"], 1)
        self.assertEqual(self.db.execute("SELECT risk FROM candidates").fetchone(), ("small",))
        for args in (dict(SAMPLE, synthetic=True), dict(SAMPLE, role="extract"), dict(SAMPLE, risk="risky")):
            with self.assertRaises(ValueError):
                self.call("request", "child", **args)
        with self.assertRaises(ValueError):
            self.call("skip", "child", reason="secret")
        self.call("skip", "child", reason="retry")
        with self.assertRaises(ValueError):
            self.call("skip", "child", reason="sensitive")
        with self.assertRaises(ValueError):
            self.call("request", "child", **SAMPLE)

    def test_external_handoff_is_advisory_only(self):
        for role in ("director", "pm", "design", "debug", "implement", "extract", "review"):
            result = self.call("request", role, **dict(SAMPLE, role=role, risk="risky"))
            self.assertEqual(set(result), {"state", "questions"})
            self.assertEqual(result["state"]["role"], role)
        self.assertEqual(self.call("report")["allocations"], [])
        self.check.assert_not_called()
        self.web.assert_not_called()

    def test_opt_in_and_budget(self):
        os.environ["SHADOW_LIVE"] = "0"
        with self.assertRaises(ValueError):
            self.call("predict", source="jev")
        os.environ["SHADOW_LIVE"] = "1"
        with self.db:
            self.db.executemany("INSERT INTO suggestions VALUES(?,'jev',NULL,9999999999)",
                                [(i,) for i in range(300)])
        with self.assertRaises(ValueError):
            self.call("predict", source="clef")
        self.assertEqual(self.call("report")["failures"], [dict(reason="weekly-cap", source="clef", count=1)])
        self.check.assert_not_called()
        self.web.assert_not_called()

    def test_typed_reservations_and_replays(self):
        os.environ["SHADOW_TYPED_RATES"] = "1"
        for source, cost in (("clef", 156), ("jev", 173)):
            body = self.body if source == "jev" else dict(success=True, result=self.body)
            self.response.read.return_value = json.dumps(body).encode()
            for _ in range(2):
                self.call("predict", source=source)
            self.assertEqual(self.check.call_args.args[0][3:5], [f"0.{cost:06d}", "--record"])
            self.assertEqual(self.call("report")["budget"][source], dict(
                limit_microusd=1500000, used_microusd=cost, remaining_microusd=1500000-cost))
        self.assertEqual(self.call("report")["budget"]["shared"]["used_microusd"], 329)
        self.assertEqual(self.web.call_count, 2)
        self.assertEqual(self.check.call_count, 2)

    @patch("time.time", return_value=1000000)
    def test_legacy_migration_limits_and_rolloff(self, clock):
        os.environ["SHADOW_TYPED_RATES"] = "1"
        with self.db:
            self.db.execute("DROP TABLE reservation_costs")
            self.db.executemany("INSERT INTO suggestions VALUES(?,'jev',NULL,395200)",
                                [(i,) for i in range(150)])
        with self.assertRaises(ValueError):
            self.call("predict", source="jev")
        self.assertEqual(self.call("report")["budget"]["jev"]["remaining_microusd"], 0)
        with self.db:
            self.db.executemany("INSERT INTO suggestions VALUES(?,'jev',NULL,395200)",
                                [(i,) for i in range(150, 300)])
        with self.assertRaises(ValueError):
            self.call("predict", source="clef")
        self.check.assert_not_called()
        self.web.assert_not_called()
        clock.return_value += 1
        self.assertEqual(self.call("report")["budget"]["shared"]["remaining_microusd"], 3000000)
        self.response.read.return_value = json.dumps(self.body).encode()
        self.call("predict", source="jev")

    def test_borrowing_requires_typed_rates_and_respects_legacy_usage(self):
        os.environ["SHADOW_BORROW"] = "1"
        with self.db:
            self.db.executemany("INSERT INTO suggestions VALUES(?,'jev',NULL,9999999999)",
                                [(i,) for i in range(225)])
        legacy = self.call("report")
        self.assertFalse(legacy["budget_policy"]["borrowing"])
        self.assertEqual(legacy["budget"]["jev"]["limit_microusd"], 3000000)
        os.environ["SHADOW_TYPED_RATES"] = "1"
        self.assertEqual(self.call("report")["budget_policy"], dict(
            borrowing=True, protected_per_source_microusd=750000,
            above_half_microusd=dict(jev=750000, clef=0),
            spendable_microusd=dict(jev=0, clef=750000)))
        with self.assertRaises(ValueError):
            self.call("predict", source="jev")
        self.check.assert_not_called()
        self.web.assert_not_called()
        self.response.read.return_value = json.dumps(dict(success=True, result=self.body)).encode()
        self.call("predict", source="clef")
        self.assertEqual(self.check.call_args.args[0][3:5], ["0.000156", "--record"])
        os.environ["SHADOW_BORROW"] = "0"
        report = self.call("report")
        self.assertFalse(report["budget_policy"]["borrowing"])
        self.assertEqual(report["budget"]["jev"]["limit_microusd"], 1500000)
        self.assertEqual(report["budget_policy"]["spendable_microusd"], dict(jev=0, clef=749844))

    def test_concurrent_borrowers_serialize_last_reservation(self):
        os.environ.update(SHADOW_TYPED_RATES="1", SHADOW_BORROW="1")
        self.response.read.return_value = json.dumps(self.body).encode()
        self.call("request", "other", **SAMPLE)
        path = Path.home() / "claims.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            self.db.backup(db)
            with db:
                db.execute("INSERT INTO suggestions VALUES('old','jev',NULL,9999999999)")
                db.execute("INSERT INTO reservation_costs VALUES('old','jev',?)", (2250000 - 173,))
            start = Barrier(2)

            def claim(key):
                with closing(sqlite3.connect(path)) as peer:
                    start.wait(timeout=5)
                    try:
                        shadow["process"](peer, "predict", dict(request_id=key, source="jev"))
                    except ValueError:
                        return False
                    return True

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(claim, ("sensitive", "other")), [True, False])
            report = shadow["process"](db, "report", {})
            self.assertEqual(report["budget"]["jev"]["used_microusd"], 2250000)
            self.assertEqual(report["failures"], [dict(reason="weekly-cap", source="jev", count=1)])
            self.check.assert_called_once()
            self.web.assert_called_once()

    def test_typed_denial_consumes_reservation(self):
        os.environ["SHADOW_TYPED_RATES"] = "1"
        self.check.side_effect = subprocess.CalledProcessError(1, "check")
        with self.assertRaises(subprocess.CalledProcessError):
            self.call("predict", source="clef")
        with self.assertRaises(ValueError):
            self.call("predict", source="clef")
        self.assertEqual(self.call("report")["budget"]["shared"]["used_microusd"], 156)
        self.check.assert_called_once()
        self.web.assert_not_called()

    def test_oversize_payload(self):
        os.environ["SHADOW_TYPED_RATES"] = "1"
        with patch.dict(shadow["QUESTIONS"]["tier"], instructions="x"*2048):
            with self.assertRaises(ValueError):
                self.call("predict", source="jev")
        self.assertEqual(self.call("report")["budget"]["shared"]["used_microusd"], 0)
        self.check.assert_not_called()
        self.web.assert_not_called()

    def test_malformed_and_replays(self):
        for mode, req in [("request", dict(SAMPLE, brief="sensitive")),
                          ("request", dict(SAMPLE, parent=OTHER)),
                          ("request", dict(SAMPLE, complexity="sensitive")),
                          ("import", dict(source="jev", choice=dict(OTHER, model="sensitive"))),
                          ("outcome", dict(result="rework", tokens=True))]:
            with self.assertRaises(ValueError):
                self.call(mode, **req)
        self.response.status = 302
        with self.assertRaises(ValueError):
            self.call("predict", source="clef")
        self.response.status = 200
        self.response.read.return_value = b'{"answers":{"tier":{"choice":"unknown"}}}'
        with self.assertRaises(KeyError):
            self.call("predict", source="jev")
        for source in ("jev", "clef"):
            with self.assertRaises(ValueError):
                self.call("predict", source=source)
        self.assertEqual(self.web.call_count, 2)
        self.assertEqual(self.call("report")["unresolved"], 2)
        self.assertEqual(self.call("report")["failures"],
                         [dict(source=s, reason="provider", count=1) for s in ("clef", "jev")])


class ShadowCLI(unittest.TestCase):
    def test_invalid_input_stays_private(self):
        with tempfile.TemporaryDirectory() as home:
            run = subprocess.run([sys.executable, "-IB", TOOL, "request"], text=True,
                                 env=dict(os.environ, HOME=home), capture_output=True,
                                 input='{"request_id":"private","request_id":"other"}')
            self.assertEqual(run.returncode, 1)
            self.assertNotIn("private", run.stderr + run.stdout)
