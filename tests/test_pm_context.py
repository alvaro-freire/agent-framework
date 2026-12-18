"""Offline context lookup with synthetic T3 data and transcripts."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "pm_context", Path(__file__).resolve().parents[1] / "tools/pm_context.py")
pm_context = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pm_context)

NATIVE = "01234567-1234-1234-1234-0123456789ab"
START = "2026-01-02T00:00:00.000Z"
RUNS = "orchestration_v2_projection_runs"
THREADS = "orchestration_v2_projection_provider_threads"


class Context(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name)
        env = patch.dict(os.environ, HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.db = home / ".t3/userdata/statev2.sqlite"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(f"""
                CREATE TABLE {RUNS}(thread_id, ordinal, provider, provider_thread_id, requested_at);
                CREATE TABLE {THREADS}(thread_id, provider, provider_thread_id, payload_json);
            """)

    def bind(self, vendor="codex", thread="pm", ordinal=1):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(f"INSERT INTO {RUNS} VALUES(?,?,?,?,?)", (thread, ordinal, vendor, ordinal, START))
            db.execute(f"INSERT INTO {THREADS} VALUES(?,?,?,?)", (
                thread, vendor, ordinal, json.dumps({"nativeThreadRef": {"nativeId": NATIVE}})))
        folder = (".codex/sessions/2026/01/02/rollout-date-" if vendor == "codex"
                  else ".claude/projects/project/")
        path = self.home / (folder + NATIVE + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def append(self, path, **row):
        with path.open("a") as out:
            row.setdefault("timestamp", START)
            print(json.dumps(row), file=out)

    def codex(self, path, **extra):
        usage = dict(input_tokens=42, cached_input_tokens=20, output_tokens=3)
        info = dict(last_token_usage=usage, total_token_usage=dict(total_tokens=999999))
        self.append(path, type="event_msg", payload=dict(type="token_count", info=info), **extra)

    def test_codex_stale_compacted_and_bounded(self):
        path = self.bind()
        self.codex(path, timestamp="2025-12-01T10:00:00Z")
        self.assertIsNone(pm_context.active_tokens("pm"))
        self.codex(path)
        self.assertEqual(pm_context.active_tokens("pm"), 45)
        with patch.object(pm_context, "TAIL", 25):
            self.assertIsNone(pm_context.active_tokens("pm"))
        self.append(path, type="compacted")
        self.assertIsNone(pm_context.active_tokens("pm"))

    def test_claude_after_compaction(self):
        path = self.bind("claudeAgent_2")
        usage = dict(input_tokens=30, output_tokens=2, cache_creation_input_tokens=4,
                     cache_read_input_tokens=120000)
        self.append(path, type="assistant", message=dict(usage=usage))
        self.append(path, subtype="compact_boundary")
        self.append(path, type="assistant", isSidechain=True, message=dict(usage=usage))
        self.assertIsNone(pm_context.active_tokens("pm"))
        self.append(path, type="assistant", message=dict(usage=usage))
        self.assertEqual(pm_context.active_tokens("pm"), 120036)
        self.append(path, type="assistant", message=dict(usage=dict(usage, input_tokens=True)))
        self.assertIsNone(pm_context.active_tokens("pm"))

    def test_latest_run_missing_or_ambiguous(self):
        path = self.bind()
        self.codex(path)
        self.assertEqual(pm_context.active_tokens("pm"), 45)
        self.bind("claudeAgent", ordinal=2)
        self.assertIsNone(pm_context.active_tokens("pm"))
        self.bind(ordinal=2)
        self.assertIsNone(pm_context.active_tokens("pm"))

    def test_shared_session_or_duplicate_transcripts(self):
        path = self.bind()
        self.codex(path)
        other = path.with_name("rollout-another-" + NATIVE + ".jsonl")
        other.touch()
        self.assertIsNone(pm_context.active_tokens("pm"))
        other.unlink()
        self.bind(thread="another")
        self.assertIsNone(pm_context.active_tokens("pm"))

    def test_missing_database_no_creation(self):
        self.db.unlink()
        self.assertIsNone(pm_context.active_tokens("pm"))
        self.assertFalse(self.db.exists())
