import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/t3-token-report"
PREFIX = "orchestration_v2_projection_"
START = "2026-12-16T18:08:00Z"
END = "2026-12-16T20:56:56.841Z"
SESSION = "12345678-1234-1234-1234-123456789012"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def event(stamp, total):
    info = dict(total_token_usage=dict(total_tokens=total),
                last_token_usage=dict(input_tokens=20, cached_input_tokens=15, output_tokens=3))
    return dict(timestamp=stamp, payload=dict(type="token_count", info=info))


class TokenReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        path = self.home / ".t3/userdata/statev2.sqlite"
        path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.executescript(f"""
            CREATE TABLE {PREFIX}subagents(child_thread_id,thread_id,started_at,completed_at,
                origin,provider,payload_json);
            CREATE TABLE {PREFIX}provider_threads(thread_id,provider,payload_json);
            CREATE TABLE {PREFIX}runs(thread_id,requested_at,completed_at,ordinal);
            CREATE TABLE {PREFIX}run_attempts(thread_id,attempt_ordinal,payload_json);
            INSERT INTO {PREFIX}subagents VALUES('private-child','private-root','2026-12-10T00:00:00Z',
                '2026-12-10T00:10:00Z','app_owned','codex','{{}}');
            INSERT INTO {PREFIX}runs VALUES('private-child','{START}',NULL,2);
            INSERT INTO {PREFIX}run_attempts VALUES('private-child',2,'{{"startedAt":"{START}"}}');
        """)
        self.link("private-child")

    def link(self, child):
        self.db.execute(f"INSERT INTO {PREFIX}provider_threads VALUES(?,?,?)",
                        (child, "codex", json.dumps(dict(nativeThreadRef=dict(nativeId=SESSION)))))

    def log(self, name, records):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def report(self, *args):
        self.db.commit()
        raw = subprocess.check_output([sys.executable, TOOL, "--since", START, "--until", END, *args],
                                      env=dict(os.environ, HOME=str(self.home)), text=True)
        self.assertNotIn("private-", raw)
        self.assertNotIn(SESSION, raw)
        return json.loads(raw)

    def test_codex_replay_archive_boundaries_and_join(self):
        self.link("private-child")
        records = [event("2026-12-16T18:07:59Z", 23), event(START, 23), event(START, 46),
                   event("2026-12-16T21:56:56.840+01:00", 69), event(END, 92)]
        for base in ("sessions", "archived_sessions"):
            self.log(f".codex/{base}/rollout-{SESSION}.jsonl", records)
        shadow = self.home / "shadow.db"
        db = sqlite3.connect(shadow)
        db.execute("CREATE TABLE child_links(id, child_hash)")
        db.executemany("INSERT INTO child_links VALUES(?,?)",
                       [(i, digest("private-child")) for i in ("private-id", digest("trial"))])
        db.commit()
        db.close()
        result = self.report("--details", "--shadow-db", shadow)
        self.assertEqual(result["usage"], dict(events=2, context=40, uncached=10, cache_read=30,
                                             known_cache_write=0, events_without_write_metric=2,
                                             output=6, total=46))
        row, = result["details"]
        self.assertEqual(row["trials"], [digest("trial")])
        self.assertEqual((row["runs"], row["followup_runs"], row["repeat_attempts"]), (1, 1, 1))
        self.assertIsNone(result["review_rounds"])

    def test_vendor_runs_and_linked_outcomes_are_separate(self):
        self.db.executescript(f"""
            ALTER TABLE {PREFIX}runs ADD COLUMN provider;
            ALTER TABLE {PREFIX}runs ADD COLUMN status;
            UPDATE {PREFIX}runs SET provider='codex',status='completed',completed_at='{END}';
            INSERT INTO {PREFIX}runs VALUES('private-child','{START}','{END}',1,'codex','failed');
            INSERT INTO {PREFIX}subagents VALUES('private-other','private-root','{START}',NULL,
                'app_owned','private-provider','{{}}');
        """)
        self.log(f".codex/sessions/{SESSION}.jsonl", [event(START, 23)])
        shadow = self.home / "shadow.db"
        db = sqlite3.connect(shadow)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE child_links(id, child_hash)")
        db.execute("CREATE TABLE trials(id, result, synthetic)")
        for child, synthetic in (("private-child", 0), ("private-other", 1)):
            db.execute("INSERT INTO child_links VALUES(?,?)", (digest(child), digest(child)))
            db.execute("INSERT INTO trials VALUES(?,?,?)", (digest(child), "rework", synthetic))
        db.commit()
        buckets = self.report("--shadow-db", shadow)["by_vendor"]
        codex = buckets["codex"]
        self.assertEqual((codex["fresh_runs"], codex["continued_runs"]), (1, 1))
        self.assertEqual((codex["completed_runs"], codex["failed_runs"]), (1, 1))
        self.assertEqual(codex["usage"]["total"], 23)
        self.assertEqual(codex["outcomes"], dict(first_pass=0, failed=0, rework=1, unknown=0))
        self.assertEqual(buckets["unknown"]["outcomes"]["unknown"], 1)
        self.db.execute(f"UPDATE {PREFIX}runs SET provider='claudeAgent' WHERE ordinal=2")
        buckets = self.report()["by_vendor"]
        self.assertEqual(buckets["mixed"]["runs"], 2)
        self.assertEqual(buckets["mixed"]["outcomes"]["unknown"], 1)
        self.assertIsNone(buckets["codex"]["usage"])

    def test_native_and_missing(self):
        payload = dict(nativeTaskRef=dict(nativeId="task:secret"),
                       prompt="Act as the review sub-agent for private-task")
        self.db.execute(f"""INSERT INTO {PREFIX}subagents VALUES('private-native','private-root',
            ?,NULL,'provider_native','claudeAgent',?)""", (START, json.dumps(payload)))
        msg = dict(id="private-message", usage=dict(input_tokens=10, cache_read_input_tokens=8,
                                                   cache_creation_input_tokens=4, output_tokens=2))
        row = dict(type="assistant", message=msg, timestamp=START)
        self.log(".claude/projects/subagents/agent-secret.jsonl", [row, row])
        result = self.report("--details")
        self.assertEqual((result["measured_children"], result["children"]), (1, 2))
        self.assertEqual(result["usage"]["total"], 24)
        self.assertEqual(result["usage"]["known_cache_write"], 4)
        self.assertEqual(result["review_usage"]["total"], 24)
        self.assertEqual(result["review_delegations"], 1)
        self.db.execute(f"""INSERT INTO {PREFIX}subagents VALUES('private-native','private-root',
            ?,NULL,'app_owned','claudeAgent','{{}}')""", (START,))
        self.assertIsNone(self.report()["review_usage"])
        missing, = [r for r in result["details"] if r["usage"] is None]
        self.assertEqual(missing["missing_files"], 1)

    def test_shared_session_counted_once_outside_attributed_total(self):
        self.link("private-root")
        self.log(f".codex/sessions/{SESSION}.jsonl", [event(START, 23)])
        result = self.report()
        self.assertNotIn("details", result)
        self.assertIsNone(result["usage"])
        self.assertEqual(result["unattributed_shared"]["total"], 23)

    def test_two_reviewers_share_one_head(self):
        shadow = self.home / "shadow.db"
        db = sqlite3.connect(shadow)
        db.execute("CREATE TABLE child_links(id, child_hash)")
        db.execute("CREATE TABLE candidates(id, head_hash, slot)")
        for slot in ("primary", "adversarial"):
            prompt = json.dumps(dict(prompt="Act as the review sub-agent for private-task"))
            self.db.execute(f"""INSERT INTO {PREFIX}subagents VALUES(?,'private-root',
                ?,NULL,'app_owned','codex',?)""", (slot, START, prompt))
            db.execute("INSERT INTO child_links VALUES(?,?)", (digest(slot), digest(slot)))
            db.execute("INSERT INTO candidates VALUES(?,?,?)", (digest(slot), digest("head"), slot))
        db.commit()
        db.close()
        result = self.report("--shadow-db", shadow)
        self.assertEqual(result["review_rounds"], 1)
        self.assertEqual(result["linked_review_children"], 2)
        self.assertEqual(result["review_delegations"], 2)

    def test_completed_at_start_does_not_overlap(self):
        self.db.execute(f"UPDATE {PREFIX}subagents SET completed_at=?", (START,))
        self.db.execute(f"UPDATE {PREFIX}runs SET requested_at=?,completed_at=?",
                        ("2026-12-10T00:00:00Z", START))
        result = self.report()
        self.assertEqual((result["delegations"], result["runs"]), (0, 0))

    def test_reused_review_thread_does_not_inherit_older_trial(self):
        prompt = json.dumps(dict(prompt="Act as the review sub-agent for private-task"))
        self.db.execute(f"UPDATE {PREFIX}subagents SET payload_json=?", (prompt,))
        self.db.execute(f"""INSERT INTO {PREFIX}subagents VALUES('private-child','private-root',
            ?,NULL,'app_owned','codex',?)""", (START, prompt))
        shadow = self.home / "shadow.db"
        db = sqlite3.connect(shadow)
        db.execute("CREATE TABLE child_links(id, child_hash)")
        db.execute("CREATE TABLE candidates(id, head_hash, slot)")
        db.execute("INSERT INTO child_links VALUES(?,?)", (digest("old"), digest("private-child")))
        db.execute("INSERT INTO candidates VALUES(?,?,'primary')", (digest("old"), digest("old-head")))
        db.commit()
        db.close()
        result = self.report("--details", "--shadow-db", shadow)
        row, = result["details"]
        self.assertEqual(result["review_delegations"], 1)
        self.assertEqual(result["linked_review_children"], 0)
        self.assertIsNone(result["review_rounds"])
        self.assertTrue(row["reused_thread"])
        for field in ("trials", "head_hash", "slot"):
            self.assertIsNone(row[field])

    def test_extra_homes_and_missing_session_summary(self):
        self.db.execute(f"""INSERT INTO {PREFIX}subagents VALUES('private-other','private-root',
            ?,NULL,'provider_native','claudeAgent','{{"nativeTaskRef":{{"nativeId":"task:secret"}}}}')""", (START,))
        msg = dict(id="private-message", usage=dict(input_tokens=10, cache_read_input_tokens=8,
                                                   cache_creation_input_tokens=4, output_tokens=2))
        self.log(".claude-second/projects/agent-secret.jsonl", [dict(type="assistant", message=msg, timestamp=START)])
        self.log(f".codex-second/archived_sessions/rollout-{SESSION}.jsonl", [event(START, 23)])
        self.assertEqual(self.report()["diagnostics"]["sessions_without_files"], 2)
        alias = self.home / "other"
        alias.symlink_to(self.home / ".claude-second")
        result = self.report("--claude-dir", self.home / ".claude-second", "--claude-dir", alias,
                             "--codex-dir", self.home / ".codex-second", "--codex-dir", self.home / ".codex-second")
        self.assertEqual(result["diagnostics"]["sessions_without_files"], 0)
        self.assertEqual(result["usage"]["total"], 47)

    def test_unstarted_and_malformed_projection_times(self):
        self.db.execute(f"UPDATE {PREFIX}subagents SET started_at=NULL")
        self.db.execute(f"UPDATE {PREFIX}runs SET completed_at='private-invalid'")
        self.db.execute(f"UPDATE {PREFIX}run_attempts SET payload_json=?", (json.dumps({"startedAt":42}),))
        self.log(f".codex/sessions/{SESSION}.jsonl", [event(START, 23)])
        result = self.report("--details")
        self.assertEqual((result["delegations"], result["runs"], result["repeat_attempts"]), (0, 0, 0))
        self.assertEqual(result["diagnostics"]["unstarted_intervals"], 1)
        self.assertEqual(result["diagnostics"]["invalid_timestamps"], 2)
        self.assertEqual(result["usage"]["total"], 23)

    def test_missing_optional_paths(self):
        missing = self.home / "private-missing"
        result = self.report("--claude-dir", missing, "--codex-dir", missing)
        self.assertEqual(result["diagnostics"]["missing_extra_homes"], 2)
        run = subprocess.run([sys.executable, TOOL, "--since", START, "--shadow-db", missing],
                             env=dict(os.environ, HOME=str(self.home)), capture_output=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(b"--shadow-db", run.stderr)
        self.assertNotIn(b"private-missing", run.stderr)
        self.assertFalse(missing.exists())
