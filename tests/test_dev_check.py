"""Offline dev-check integration with a real local socket and fake package manager."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dev-check"
MANAGER = '''
import json, os, signal, socket, sys, time
from pathlib import Path
Path("argv").write_text(json.dumps(sys.argv[1:]))
if os.fork():
    if os.environ["MODE"] == "exit":
        sys.exit(1)
    os.wait()
    sys.exit(0)
if os.environ["MODE"] != "201":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.environ["MODE"] == "exit":
    time.sleep(0.25)
s = socket.socket()
s.bind(("127.0.0.1", int(sys.argv[sys.argv.index("--port")+1])))
s.listen()
Path("ready").touch()
conn, _ = s.accept()
conn.recv(4096)
if os.environ["MODE"].isdigit():
    conn.sendall(b"HTTP/1.1 " + os.environ["MODE"].encode() + b" Test\\r\\nContent-Length: 0\\r\\n\\r\\n")
    conn.close()
time.sleep(10)
'''


@unittest.skipUnless(shutil.which("lsof"), "dev-check requires lsof")
class DevCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for manager in ("npm", "pnpm", "yarn"):
            exe = self.root / manager
            exe.write_text(f"#!{sys.executable}\n" + MANAGER)
            exe.chmod(0o700)
        binary = self.root / "node_modules/.bin/next"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(self.root / "npm")
        self.other = socket.socket()
        self.addCleanup(self.other.close)
        self.other.bind(("127.0.0.1", 0))
        self.other.listen()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def launch(self, mode, *extra, manager="npm", script="vite", hooks=None):
        (self.root / "package.json").write_text(json.dumps({"scripts": {"dev": script, **(hooks or {})}}))
        return subprocess.Popen(
            [sys.executable, "-B", TOOL, manager, "run", "dev", "--port", str(self.port),
             "--timeout", "1" if mode == "timeout" else "5", *extra],
            cwd=self.root, env=dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", MODE=mode),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def verify(self, proc, expected):
        with proc:
            out, err = proc.communicate(timeout=9)
        self.assertEqual(proc.returncode, expected, out + err)
        with socket.create_connection(self.other.getsockname(), timeout=1):
            self.other.accept()[0].close()
        if self.port != self.other.getsockname()[1]:
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(("127.0.0.1", self.port)), 0)

    def test_graceful_group_exit(self):
        self.verify(self.launch("201"), 0)

    def test_smoke(self):
        self.verify(self.launch("200"), 0)
        self.assertEqual(json.loads((self.root / "argv").read_text()),
                         ["run", "dev", "--", "--host", "127.0.0.1", "--port",
                          str(self.port), "--strictPort"])

    def test_local_next_hold(self):
        start = time.monotonic()
        self.verify(self.launch("200", "--hold-seconds", "1",
                                script="next dev -H localhost -p 3100"), 0)
        self.assertGreaterEqual(time.monotonic() - start, 1)
        self.assertEqual(json.loads((self.root / "argv").read_text()),
                         ["dev", "--hostname", "127.0.0.1", "--port", str(self.port)])

    def test_http_failure(self):
        self.verify(self.launch("503", manager="pnpm", script="next dev"), 1)
        self.assertIn("--hostname", (self.root / "argv").read_text())

    def test_timeout(self):
        self.verify(self.launch("timeout", manager="yarn"), 124)
        self.assertTrue((self.root / "ready").exists())

    def test_interrupt(self):
        with subprocess.Popen(["sleep", "20"]) as unrelated:
            try:
                proc = self.launch("hang")
                for _ in range(100):
                    if (self.root / "ready").exists():
                        break
                    time.sleep(0.03)
                proc.terminate()
                self.verify(proc, 128 + signal.SIGTERM)
                self.assertTrue((self.root / "ready").exists())
                self.assertIsNone(unrelated.poll())
            finally:
                unrelated.terminate()

    def test_manager_exits_first(self):
        self.verify(self.launch("exit"), 1)

    def test_occupied(self):
        self.port = self.other.getsockname()[1]
        self.verify(self.launch("200"), 1)
        self.assertFalse((self.root / "argv").exists())

    def test_wildcard_occupied(self):
        for family, wildcard in [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")]:
            if family == socket.AF_INET6 and not socket.has_ipv6:
                continue
            with self.subTest(address=wildcard), socket.socket(family) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((wildcard, 0))
                listener.listen()
                self.port = listener.getsockname()[1]
                with self.launch("200") as proc:
                    proc.communicate(timeout=9)
                    self.assertEqual(proc.returncode, 1)
                self.assertFalse((self.root / "argv").exists())
                host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
                listener.settimeout(2)
                with socket.create_connection((host, self.port), timeout=2):
                    listener.accept()[0].close()

    def test_no_custom_commands(self):
        for name in ("predev", "postdev"):
            self.verify(self.launch("200", hooks={name: "echo"}), 2)
        self.verify(self.launch("200", "--hold-seconds", "301"), 2)
        self.verify(self.launch("200", "--", "echo"), 2)
        self.verify(self.launch("200", script="vite && echo"), 2)
        self.assertFalse((self.root / "argv").exists())
