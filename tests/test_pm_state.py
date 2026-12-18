"""Private temporary PM databases, no host calls."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "pm-state"
PR = "https://github.com/acme/demo/pull/1"
HEAD = "a" * 40
DATA = json.dumps(dict(objective="fix", ownership="worker", decisions="none",
                       evidence="report", next="check"))


class PMState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.call("save", "k", "d", "p", data=DATA)

    def call(self, *args, data="", fails=False):
        result = subprocess.run([TOOL, *args], env=dict(os.environ, HOME=self.home),
                                capture_output=True, input=data, text=True)
        if fails:
            self.assertNotEqual(result.returncode, 0)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_private_and_validation(self):
        root = Path(self.home) / ".claude" / "pm-state"
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((root / "state.sqlite3").stat().st_mode & 0o777, 0o600)
        self.call("save", "k", "d", "p", data="{}", fails=True)
        self.call("watch", "k", "p", PR, "abc", fails=True)
        self.call("watch", "k", "p", "https://other.invalid", HEAD, fails=True)
        self.call("save", "k", "x", "p", data=DATA, fails=True)

    def test_rotation_and_wake(self):
        watch = self.call("watch", "k", "p", PR, HEAD)
        self.assertEqual(self.call("pending", "d"), [watch])
        self.assertEqual(self.call("pending", "x"), [])
        self.call("armed", "k", "d", watch["id"])
        self.assertEqual(self.call("pending", "d"), [])
        wake = ("event", "k", "d", watch["id"], "b" * 40)
        self.assertTrue(self.call(*wake)["stale"])
        self.assertEqual(self.call(*wake)["action"], "ignore")
        task = self.call("rotate", "k", "d", "p", "new")
        self.assertIn("Invalidated", task["checkpoint"]["evidence"])
        self.assertIn("Verify the live head", task["checkpoint"]["next"])
        self.assertEqual(self.call("pending", "d")[0]["pm"], "new")
        self.call("save", "k", "d", "p", data=DATA, fails=True)
        self.call("ack", "k", "p", watch["id"], fails=True)
        self.call("ack", "k", "new", watch["id"])
        self.assertEqual(self.call(*wake)["action"], "ignore")
        self.assertEqual(self.call("pending", "d"), [])

    def test_races_and_replacement(self):
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _: self.call("watch", "k", "p", PR, HEAD)["id"], range(4)))
            self.assertEqual(len(set(ids)), 1)
            actions = list(pool.map(lambda _: self.call("event", "k", "d", ids[0], HEAD)["action"], range(4)))
            self.assertCountEqual(actions, ["deliver", "ignore", "ignore", "ignore"])
        new = self.call("watch", "k", "p", PR, "c" * 40)
        self.assertEqual(self.call("event", "k", "d", ids[0], HEAD)["action"], "ignore")
        self.assertEqual(self.call("pending", "d"), [new])

    def test_rotation_threshold(self):
        prefix = ("context", "k", "p")
        self.assertEqual(self.call(*prefix, "119999")["action"], "continue")
        self.assertEqual(self.call(*prefix, "120000", "--defer", "finish save")["action"], "defer")
        self.assertEqual(self.call(*prefix, "120001", "--defer", "again")["action"], "rotate")
        self.call("rotate", "k", "d", "p", "new")
        self.call("rotate", "k", "d", "new", "p", fails=True)
        self.assertEqual(self.call("context", "k", "new", "120000")["action"], "rotate")

    def test_delivery_generation(self):
        old = self.call("watch", "k", "p", PR, HEAD)["id"]
        self.call("event", "k", "d", old, HEAD)
        new = self.call("event", "k", "d", old, "b" * 40)
        self.assertNotEqual(old, new["id"])
        self.assertEqual(self.call("ack", "k", "p", old)["action"], "ignore")
        self.assertEqual(self.call("pending", "d"), [new])

    def test_save_context_and_symlink(self):
        result = self.call("save", "other", "d", "thread:delegated-task:command%3Amcp",
                           "--active-tokens", "120001", data=DATA)
        self.assertEqual(result["action"], "rotate")
        db = Path(self.home) / ".claude" / "pm-state" / "state.sqlite3"
        db.rename(db.with_suffix(".original"))
        db.symlink_to(db.with_suffix(".original"))
        self.call("show", "k", fails=True)

    def test_isolated_automatic_context(self):
        reader = Path(self.home) / "pm_context.py"
        tool = Path(self.home) / "pm-state"
        tool.write_bytes(TOOL.read_bytes())
        for value, action in [(120000, "rotate"), (None, "unknown")]:
            revision = self.call("show", "k")["revision"]
            reader.write_text(f"def active_tokens(thread): return {value} if thread == 'p' else 0")
            result = subprocess.check_output(
                [sys.executable, "-I", tool, "save", "k", "d", "p", "--revision", str(revision)],
                env=dict(os.environ, HOME=self.home), text=True, input=DATA)
            self.assertEqual(json.loads(result)["action"], action)
            self.assertEqual(self.call("show", "k")["context"]["active_tokens"], value)
        self.assertFalse((Path(self.home) / "__pycache__").exists())

    def test_delayed_save_cannot_restore_invalidated_merge_on_rotation(self):
        save = ("save", "k", "d", "p")
        first = self.call("show", "k")["revision"]
        merge = json.dumps(dict(json.loads(DATA), evidence="approved " + HEAD, next="merge"))
        saved = self.call(*save, "--revision", str(first), data=merge)
        self.assertGreater(saved["revision"], first)
        self.call(*save, data=merge, fails=True)
        self.call(*save, "--revision", str(first), data=merge, fails=True)
        watch = self.call("watch", "k", "p", PR, HEAD)
        snapshot = self.call("show", "k")
        self.call("event", "k", "d", watch["id"], "b" * 40)
        self.call(*save, "--revision", str(snapshot["revision"]), data=merge, fails=True)
        rotated = self.call("rotate", "k", "d", "p", "new")
        self.assertGreater(rotated["revision"], snapshot["revision"])
        self.assertIn("Invalidated", rotated["checkpoint"]["evidence"])
        self.assertIn("Verify the live head", rotated["checkpoint"]["next"])
        self.assertTrue(rotated["watches"][PR]["stale"])

    def test_watch_replacement_rejects_stale_checkpoint(self):
        self.call("watch", "k", "p", PR, HEAD)
        old = self.call("show", "k")["revision"]
        self.call("watch", "k", "p", PR, "c" * 40)
        self.call("save", "k", "d", "p", "--revision", str(old), data=DATA, fails=True)
