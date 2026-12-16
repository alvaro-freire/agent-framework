"""T3 telemetry fixture, including an isolated shadow store."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/t3-dispatch-report"
START = "2026-12-10T00:00:00.000Z"
END = "2026-12-10T00:00:10.000Z"


class T3DispatchReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "db?#.sqlite"
        self.store = self.home / ".claude/dispatch/shadow.sqlite3"
        self.args = [sys.executable, "-I", str(TOOL), "--db", str(self.db),
                     "--since", "2026-12-10T01:00:00+01:00", "--until", END]
        db = sqlite3.connect(self.db)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_runs(run_id,thread_id,provider,
                provider_instance_id,requested_at,completed_at,payload_json);
            CREATE TABLE orchestration_v2_projection_subagents(subagent_id,thread_id,provider,
                provider_instance_id,started_at,completed_at,payload_json,origin,child_thread_id);
            CREATE TABLE orchestration_v2_projection_messages(run_id,role,payload_json);
            CREATE TABLE orchestration_v2_projection_turn_items(run_id,type,status,updated_at,payload_json);
        """)
        opts = json.dumps({"modelSelection": {"model": "private",
                          "options": [{"id": "reasoningEffort", "value": "medium"}]}})
        db.executemany("INSERT INTO orchestration_v2_projection_runs VALUES(?,?,?,?,?,?,?)", [
            ("private1", "root1", "codex_private", "private", START, END, "{}"),
            ("private2", "thread:delegated1", "codex_private", "private", START,
             "2026-12-10T00:00:03Z", opts),
            ("private3", "thread:delegated1", "codex_private", "private", END, None, opts)])
        db.executemany("INSERT INTO orchestration_v2_projection_subagents VALUES(?,?,?,?,?,?,?,?,?)", [
            ("a", "root1", "codex_private", "private", START, END,
             '{"prompt":"Act as the review sub-agent for private"}', "app_owned", "thread:delegated1"),
            ("b", "root1", "claudeAgent", None, START, None, "{}", "provider_native", "native")])
        db.executemany("INSERT INTO orchestration_v2_projection_turn_items VALUES(?,?,?,?,?)", [
            ("private1", "error", "failed", ts, json.dumps({"failure": {"message": msg}}))
            for ts, msg in [(START, "rate limit"), (START, "RATE LIMIT"), (END, "out of credits")]])
        db.commit()
        db.close()

    def report(self, *args):
        return subprocess.check_output(self.args + list(args), env=dict(os.environ, HOME=str(self.home)))

    def test_boundaries_privacy_and_distinct_runs(self):
        before = self.db.read_bytes()
        output = self.report()
        self.assertNotIn(b"private", output)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(self.store.exists())
        native, codex = json.loads(output)["instances"]
        self.assertEqual(native["launches"], {"native": 1})
        self.assertEqual(codex["launches"], {"root": 1, "t3": 1})
        self.assertEqual(codex["effort"], {"medium": 1, "unknown": 1})
        self.assertEqual(codex["roles"], {"review": 1, "unknown": 1})
        self.assertEqual(codex["errors"], {"throttle": 1})
        self.assertEqual(codex["elapsed_ms"], 3000)

    def test_only_anchored_pm_prefix(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        for prefix, roles in [("Act as the PM for private", {"pm":1,"unknown":1}),
                              ("Act as the PMO", {"unknown":2}), ("x Act as the PM", {"unknown":2})]:
            with db:
                db.execute("UPDATE orchestration_v2_projection_subagents SET payload_json=? WHERE subagent_id='a'",
                           (json.dumps({"prompt":prefix}),))
            self.assertEqual(json.loads(self.report())["instances"][-1]["roles"], roles)

    def test_no_role_reuse_across_report_windows(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        db.execute("""UPDATE orchestration_v2_projection_runs
            SET requested_at='2026-12-10T00:00:00.500Z' WHERE run_id='private3'""")
        db.commit()
        split = "2026-12-10T00:00:00.250Z"

        def roles(*args):
            return json.loads(self.report(*args))["instances"][-1]["roles"]

        self.assertEqual(roles(), {"review": 1, "unknown": 2})
        self.assertEqual(roles("--since", split), {"unknown": 1})
        db.execute("""UPDATE orchestration_v2_projection_subagents
            SET started_at='2026-12-10T00:00:00.200Z' WHERE origin='app_owned'""")
        db.commit()
        self.assertEqual(roles(), {"unknown": 3})
        self.assertEqual(roles("--until", split), {"unknown": 2})
        self.assertEqual(roles("--since", split), {"unknown": 1})

    def test_monthly_exhaustion_requires_same_run_assistant_notice_and_rate_error(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        notice = "You've hit your org's monthly spend limit. private"
        db.executemany("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?)", [
            ("private1", "user", json.dumps({"text": notice})),
            ("private2", "assistant", json.dumps({"text": notice})),
            ("private1", "assistant", json.dumps({"text": "Discussion of " + notice}))])
        db.commit()
        self.assertEqual(json.loads(self.report())["instances"][-1]["errors"], {"throttle": 1})
        db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?)",
                   ("private1", "assistant", json.dumps({"text": notice})))
        db.commit()
        output = self.report()
        self.assertNotIn(b"private", output)
        self.assertEqual(json.loads(output)["instances"][-1]["errors"], {"exhausted": 1})

    def test_usage_limit_notice_with_either_apostrophe(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        for apostrophe in ("’", "'"):
            with self.subTest(apostrophe=apostrophe):
                notice = f"You{apostrophe}ve hit your usage limit. Try again later."
                db.execute("UPDATE orchestration_v2_projection_turn_items SET payload_json=?",
                           (json.dumps({"failure": {"message": notice}}),))
                db.commit()
                self.assertEqual(json.loads(self.report())["instances"][-1]["errors"],
                                 {"exhausted": 1})

    def test_shadow_idempotent_and_no_capacity_writes(self):
        self.report("--shadow")
        self.report("--shadow")
        db = sqlite3.connect(self.store)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT count(*) FROM routes").fetchone()[0], 3)
        self.assertEqual(db.execute("SELECT count(*) FROM limits").fetchone()[0], 0)
        self.assertNotIn("private", str(db.execute("SELECT * FROM routes").fetchall()))

    def test_split_window_competing_request_beyond_one_second(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        db.execute("""UPDATE orchestration_v2_projection_subagents
            SET started_at='2026-12-09T23:59:59.100Z' WHERE origin='app_owned'""")
        db.commit()
        self.assertEqual(json.loads(self.report())["instances"][-1]["roles"],
                         {"review": 1, "unknown": 1})
        db.execute("""UPDATE orchestration_v2_projection_runs
            SET requested_at='2026-12-09T23:59:58.200Z' WHERE run_id='private3'""")
        db.commit()
        self.assertEqual(json.loads(self.report())["instances"][-1]["roles"], {"unknown": 2})
        wider = self.report("--since", "2026-12-09T23:59:58Z")
        self.assertEqual(json.loads(wider)["instances"][-1]["roles"], {"unknown": 3})

    def test_session_and_budget_notices_only_for_matching_rate_failures(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        for notice, expected in [
            ("You've hit your 5-hour limit · resets 6:50pm", "exhausted"),
            ("You’ve hit your limit · resets 3pm", "exhausted"),
            ("You’ve hit your org’s monthly spend limit", "exhausted"),
            ("You've hit your org’s monthly spend limit", "exhausted"),
            ("You've hit your limit", "throttle"),
            ("Discussion of You've hit your limit · resets tomorrow", "throttle"),
            ("Rate limit reached, retry later", "throttle"),
        ]:
            with self.subTest(notice=notice):
                payload = json.dumps({"text": notice})
                db.execute("DELETE FROM orchestration_v2_projection_messages")
                db.executemany("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?)",
                               [("private1", "user", payload), ("private2", "assistant", payload)])
                db.commit()
                self.assertEqual(json.loads(self.report())["instances"][-1]["errors"], {"throttle": 1})
                db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?)",
                           ("private1", "assistant", payload))
                db.commit()
                before = self.db.read_bytes()
                output = self.report()
                self.assertEqual(self.db.read_bytes(), before)
                self.assertNotIn(notice.encode(), output)
                self.assertEqual(json.loads(output)["instances"][-1]["errors"], {expected: 1})
