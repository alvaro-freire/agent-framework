"""Integration tests with no real project data."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"


class CompactLog(unittest.TestCase):
    def test_middle_diagnostic_and_tail(self):
        noise = b"compiling module\n" * 10000
        data = (noise + b"nearby context\n\x1b[31mERROR: missing index\x1b[0m\nexpected value\n"
                + noise + b"\x1b]0;title\x07FAILED (errors=1)\n")
        result = subprocess.check_output([TOOLS / "compact-log"], input=data)
        self.assertIn(b"nearby context\nERROR: missing index\nexpected value", result)
        self.assertIn(b"FAILED (errors=1)", result)
        self.assertIn(b"omitted", result)
        self.assertNotIn(b"\x1b", result)
        self.assertLess(len(result), 8192)

    def test_zero_counts_do_not_displace_a_real_failure(self):
        noise = b"progress\n" * 50
        zeros = b"Tests run: 3, Failures: 0, Errors: 0\n0 failed, 0 errors\nfailures=0\n"
        for message in (b"Traceback (most recent call last):", b"Failures: 0, Errors: 1",
                        b"0 errors, 10 failed", b"failures=2"):
            with self.subTest(message=message):
                data = zeros + noise + message + b"\nreal context\n" + noise
                result = subprocess.check_output([TOOLS / "compact-log"], input=data)
                self.assertIn(message + b"\nreal context", result)

    def test_long_lines_and_no_final_newline(self):
        data = (b"x" * 1000000 + b"\n") * 12 + b"\xffdone"
        result = subprocess.check_output([TOOLS / "compact-log"], input=data)
        self.assertIn(b"clipped", result)
        self.assertIn(b"done", result)
        self.assertLess(len(result), 8192)

    def test_exact_chunk_boundary_keeps_trailing_summary(self):
        data = b"." * (16384 * 2 - 6) + b"passed\n"
        result = subprocess.check_output([TOOLS / "compact-log"], input=data)
        self.assertIn(b"passed", result)
        self.assertIn(b"clipped", result)

    def test_pipeline_failure_survives(self):
        result = subprocess.run(["bash", "-o", "pipefail", "-c",
                                 '(echo failed; exit 23) | "$1"', "test", TOOLS / "compact-log"],
                                capture_output=True)
        self.assertEqual(result.returncode, 23)
        self.assertIn(b"failed", result.stdout)


    def test_private_bounded_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"abc" * 3000000 + b"finished\n"
            paths = set()
            for payload in (data, b"example"):
                result = subprocess.run([TOOLS / "compact-log", "--save"], input=payload,
                                        capture_output=True, check=True, env=dict(os.environ, TMPDIR=tmp))
                path = Path(result.stderr.decode().split("private log ")[1].split(" [")[0].strip())
                self.assertNotIn(path, paths)
                paths.add(path)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.read_bytes(), payload[:8388608])
                self.assertEqual(b"truncated" in result.stderr, len(payload) > 8388608)
                self.assertLess(len(result.stdout), 8192)

    def test_check_summary(self):
        rows = [{"name": "build", "state": "SUCCESS"}] * 1000
        for state, code in [("PENDING", 8), ("FAILURE", 1), ("NEW", 2)]:
            rows.append({"name": "test", "state": state})
            result = subprocess.run([TOOLS / "compact-log", "--checks"],
                                    input=json.dumps(rows).encode(), capture_output=True)
            self.assertEqual(result.returncode, code)
            self.assertIn(b"pass=1000", result.stdout)
            self.assertIn(state.encode(), result.stdout)
            self.assertLess(len(result.stdout), 8192)
        for state, code in [("SUCCESS", 0), ("SKIPPED", 3), ("NEUTRAL", 3)]:
            payload = json.dumps([{"name": "build", "state": state}]).encode()
            result = subprocess.run([TOOLS / "compact-log", "--checks"], input=payload, capture_output=True)
            self.assertEqual(result.returncode, code)
        for payload in (b"[]", b"error", b"[null]",
                        b'[{"name":"a","state":"FAILURE","state":"SUCCESS"}]'):
            result = subprocess.run([TOOLS / "compact-log", "--checks"], input=payload, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"unknown", result.stdout)


class ReviewPacket(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "commit.gpgSign", "false")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.org")
        (self.root / "before").write_text("private\n")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self):
        self.git("add", "--", *[name for name in ("before", "after\t\n") if (self.root / name).exists()])
        self.git("commit", "-qam", "test")
        return self.git("rev-parse", "HEAD")

    def packet(self, *args, status=0):
        proc = subprocess.run([TOOLS / "review-packet", self.base, *args], cwd=self.root, capture_output=True)
        self.assertEqual(proc.returncode, status, proc.stderr)
        self.assertNotIn(b"private", proc.stdout + proc.stderr)
        self.assertLess(len(proc.stdout), 8192)
        return json.loads(proc.stdout) if proc.stdout else None

    def test_rename_binary_and_delta(self):
        (self.root / "before").rename(self.root / "after\t\n")
        previous = self.commit()
        (self.root / "image").write_bytes(b"\x00private")
        self.git("add", "--", "image")
        head = self.commit()
        self.git("config", "diff.external", "false")
        obj = self.packet(head, "--previous", previous)
        self.assertEqual((obj["head"], obj["merge_base"]), (head, self.base))
        self.assertEqual(obj["change"]["files"], 2)
        self.assertEqual(obj["change"]["binary"], 1)
        self.assertIn(["before", "after\t\n"], obj["change"]["paths"])
        self.assertEqual(obj["delta"]["paths"], ["image"])

    def test_size_limit(self):
        for lines, size, status in ((400, "ok", 0), (401, "over_target", 0),
                                    (1000, "over_target", 0), (1001, "over_limit", 3)):
            # "before" loses its one line, so it counts too.
            (self.root / "before").write_text("x\n" * (lines - 1))
            head = self.commit()
            packet = self.packet(head, status=status)
            self.assertEqual((packet["change"]["counted"], packet["size"]), (lines, size))
        packet = self.packet(head, "--size-reason", "generated client")
        self.assertEqual(packet["size_reason"], "generated client")
        self.packet(head, "--size-reason", " ", status=3)
        (self.root / "before").write_text("x \n" * 1001)
        self.assertEqual(self.packet(self.commit(), status=1)["size"], "over_limit")
        self.git("reset", "-q", "--hard", head)
        self.git("mv", "before", "yarn.lock")
        self.git("commit", "-qm", "test")
        packet = self.packet(self.git("rev-parse", "HEAD"))
        self.assertEqual((packet["change"]["counted"], packet["size"]), (1, "ok"))

    def test_diverged_base_and_subdirectory(self):
        ancestor = self.base
        (self.root / "other").write_text("elsewhere\n")
        self.git("add", "--", "other")
        self.base = self.commit()
        self.git("checkout", "-q", "--detach", ancestor)
        (self.root / "before").write_text("change\n")
        head = self.commit()
        self.git("config", "diff.relative", "true")
        (self.root / "sub").mkdir()
        self.root /= "sub"
        obj = self.packet(head)
        self.assertEqual(obj["merge_base"], ancestor)
        self.assertEqual(obj["change"]["paths"], ["before"])
        self.assertEqual(obj["change"]["deleted"], 1)

    def test_omissions_and_check_failure(self):
        names = ["long-name-" + str(i) + "x" * 100 for i in range(90)]
        for name in names:
            (self.root / name).write_text("private  \n")
        self.git("add", "--", *names)
        obj = self.packet(self.commit(), status=1)
        self.assertFalse(obj["check_ok"])
        change = obj["change"]
        self.assertEqual(change["added"], 90)
        self.assertGreater(change["omitted"], 0)
        self.assertEqual(len(change["paths"]) + change["omitted"], 90)

    def test_refuse_refs_unknown_and_noncommits(self):
        for arg in ("HEAD", "--ext-diff", "a" * 40, self.git("rev-parse", "HEAD^{tree}")):
            self.assertIsNone(self.packet(arg, status=2))
