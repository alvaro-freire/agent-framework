"""Offline allocation tests. All providers and T3 data are synthetic."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/allocate"


class Allocate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name)
        self.pool = home / ".claude/dispatch/pool.json"
        self.pool.parent.mkdir(mode=0o700, parents=True)
        self.pool.write_text(json.dumps({"instances": [
            dict(id="codex_private", vendor="codex", slots=3),
            dict(id="claudeAgent_2", vendor="claude", slots=3)]}))
        self.pool.chmod(0o600)
        self.source = home / ".t3/userdata/statev2.sqlite"
        self.source.parent.mkdir(parents=True)
        self.sql(self.source, """
            CREATE TABLE orchestration_v2_projection_runs(provider_instance_id,status);
            CREATE TABLE orchestration_v2_projection_subagents(provider_instance_id,status,origin);
        """)
        self.state = self.pool.with_name("shadow.sqlite3")

    def sql(self, path, sql):
        db = sqlite3.connect(path)
        try:
            db.executescript(sql)
        finally:
            db.close()

    def cli(self, *args):
        return json.loads(subprocess.check_output([sys.executable, "-IB", TOOL, *args], env=self.env))

    def test_live_catalog(self):
        def choose(data):
            return json.loads(subprocess.check_output([sys.executable, "-IB", TOOL, "design", "a",
                "--risk", "small", "--catalog"], input=json.dumps(data).encode(), env=self.env))
        self.assertEqual(choose(None)["action"], "manual")
        self.assertEqual(choose({"codex_private":{"small":"other"}})["action"], "queue")
        route = choose({"codex_private":{"top":"live-choice"}})
        self.assertEqual(route["target"]["model"], "live-choice")
        self.assertNotIn(b"live-choice", self.state.read_bytes())

    def test_safety_and_pins(self):
        for args, action in [
            (["status", "a"], "tool"), (["news", "a", "--risk", "small"], "manual"),
            (["extract","a","--risk","small","--instance",""], "manual"),
            (["extract","a","--risk","small","--available",""], "manual"),
            (["debug", "a"], "manual"), (["debug", "a", "--risk", "risky"], "manual"),
            (["design", "a", "--risk", "small", "--retry"], "manual"),
            (["extract", "a", "--risk", "small", "--warm", "--instance", "codex_private"], "inline"),
            (["implement", "a", "--risk", "small", "--vendor", "claude",
              "--available", "codex_private"], "queue")]:
            self.assertEqual(self.cli(*args)["action"], action)
        self.pool.chmod(0o644)
        self.assertEqual(self.cli("extract", "a", "--risk", "small")["action"], "manual")
        self.pool.chmod(0o600)
        self.source.unlink()
        self.assertEqual(self.cli("extract", "a", "--risk", "small")["action"], "manual")
        self.assertFalse(self.source.exists())

    def test_bad_pool_and_bounded_concurrency(self):
        def launch(i):
            return self.cli("debug", str(i), "--risk", "small", "--vendor", "codex")["action"]
        with ThreadPoolExecutor(5) as pool:
            self.assertCountEqual(list(pool.map(launch, range(5))), ["spawn"]*2 + ["queue"]*3)
        for data in (None, {}, {"instances":[{"vendor":"unsupported"}]}):
            self.pool.write_text(json.dumps(data))
            self.assertEqual(launch(10), "manual")

    def test_atomic_claim_release_expiry_and_privacy(self):
        args = ("implement", "private-work", "--risk", "small")
        with ThreadPoolExecutor(5) as pool:
            rows = list(pool.map(lambda _: self.cli(*args), range(5)))
        self.assertCountEqual([row["action"] for row in rows], ["spawn"] + ["join"] * 4)
        lease = next(row["lease"] for row in rows if row["action"] == "spawn")
        self.assertNotIn(b"private", self.state.read_bytes())
        self.assertTrue(self.cli("release", lease)["released"])
        self.assertFalse(self.cli("release", lease)["released"])
        self.assertEqual(self.cli(*args)["tier"], "normal")
        self.sql(self.state, "UPDATE leases SET expires=0")
        self.assertEqual(self.cli(*args)["action"], "spawn")

    def test_live_load_and_review_headroom(self):
        self.sql(self.source, """
            INSERT INTO orchestration_v2_projection_runs VALUES ('codex_private','running');
            INSERT INTO orchestration_v2_projection_subagents VALUES
                ('codex_private','running','provider_native'),('codex_private','running','app_owned');
        """)
        before = self.source.read_bytes()
        result = self.cli("extract", "a", "--risk", "small")
        self.assertEqual((result["alias"], result["target"]["options"]), ("fast", {"effort":"medium"}))
        self.assertEqual(self.cli("implement","b","--risk","small","--vendor","codex")["action"], "queue")
        rev = self.cli("review","c","--risk","small","--fresh","--author","claude",
                       "--slot","primary","--head","f"*40)
        self.assertEqual(rev["target"]["options"], {"reasoningEffort":"medium"})
        self.assertEqual(before, self.source.read_bytes())

    def test_explicit_capacity_and_shared_cap(self):
        opts = ["--risk", "small", "--instance", "claudeAgent_2"]
        for state in ("exhausted", "throttled", "available"):
            subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                           input=json.dumps(dict(instance="claudeAgent_2", state=state, until=1)),
                           env=self.env, text=True, capture_output=True, check=True)
            result = self.cli("design", "a", *opts)
            self.assertEqual(result["action"], "spawn" if state == "available" else "queue")
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                 ",".join(["('claudeAgent','queued')"] * 5))
        self.assertEqual(self.cli("debug","b", *opts)["action"], "queue")

    def test_independent_reviews(self):
        args = ["review", "pr", "--author", "codex", "--risk", "risky"]
        self.assertEqual(self.cli(*args)["action"], "manual")
        args += ["--fresh", "--head", "a"*40, "--slot"]
        self.assertEqual(self.cli(*args, "primary", "--vendor", "codex")["action"], "queue")
        first = self.cli(*args, "primary")
        self.assertEqual(first["target"]["providerInstanceId"], "claudeAgent_2")
        self.assertEqual(self.cli(*args, "primary")["action"], "join")
        self.assertEqual(self.cli(*args, "adversarial")["target"]["providerInstanceId"], "codex_private")
        self.assertEqual(self.cli(*args[:-2], "b"*40, "--slot", "primary")["action"], "spawn")
