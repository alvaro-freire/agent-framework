"""Tests for bin/merge-ask (reuses the stub harness of test_merge_watch). Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import os
import subprocess
import unittest

from test_merge_watch import ASK, FALLBACK, PR, WATCH, Base


class MergeAskTests(Base):
    def ask(self, *args, thread_env="thread:abc%3Adef"):
        env = self.env()
        env["T3CODE_THREAD_ID"] = thread_env
        return subprocess.run(["python3", "-I", ASK, *args], env=env, capture_output=True, text=True, timeout=60)

    def test_writes_parseable_line_with_own_thread(self):
        r = self.ask(PR, "--after", "verify Argo; then stage 2", "--fallback", FALLBACK)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read_inbox()
        self.assertIn("## Merge asks", text)
        spec = importlib.util.spec_from_loader("mw", importlib.machinery.SourceFileLoader("mw", WATCH))
        mw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mw)
        line = [l for l in text.split("\n") if "MERGE-ASK" in l][0]
        d = dict(mw.parse(line)[1])
        self.assertEqual(d["pr"], PR)
        self.assertEqual(d["thread"], "thread:abc%3Adef")
        self.assertEqual(d["fallback"], FALLBACK)
        self.assertEqual(d["state"], "open")
        self.assertEqual(d["after"], "verify Argo; then stage 2")
        self.assertRegex(d["asked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        self.assertEqual(r.stdout.strip(), line.strip())

    def test_heading_and_thread_flags_and_append_keeps_existing_text(self):
        self.write_inbox("## Ask\n\n1. Merge it?\n")
        r = self.ask(PR, "--after", "x", "--thread", "none", "--inbox-heading", "Ask")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read_inbox()
        self.assertTrue(text.startswith("## Ask\n\n1. Merge it?\n   MERGE-ASK pr="))
        self.assertEqual(text.count("## Ask"), 1)
        self.assertIn("thread=none", text)

    def test_rejects_bad_pr_and_missing_after(self):
        self.assertNotEqual(self.ask("https://github.com/acme/repo/issues/7", "--after", "x").returncode, 0)
        self.assertNotEqual(self.ask(PR).returncode, 0)
        self.assertNotEqual(self.ask(PR, "--after", "x", "--thread", "a b").returncode, 0)

    def test_after_with_quotes_stays_parseable_and_end_to_end_with_watch(self):
        self.ask(PR, "--after", 'say "hi"\nthen stop')
        self.set_pr(PR)
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("state=merged", out)
        self.assertEqual(len(self.calls("sent.log")), 1)

    def test_ids_starting_with_dash_are_rejected(self):
        for flag in ("--thread", "--fallback"):
            r = self.ask(PR, "--after", "x", flag + "=-bad")
            self.assertNotEqual(r.returncode, 0, flag)
            self.assertIn("not starting with", r.stderr)
        self.assertNotEqual(self.ask(PR, "--after", "x", thread_env="-evil").returncode, 0)
        self.assertEqual(self.read_inbox() if os.path.exists(self.inbox_file()) else "", "")


if __name__ == "__main__":
    unittest.main()
