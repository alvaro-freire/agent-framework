"""Offline app-check tests with fake commands and a fake memory reading."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/app-check"
# Starts a child in its own session and an orphan already reparented to PID 1.
FAKE = '''
import os, signal, subprocess, sys, time
from pathlib import Path
out, mode = Path(sys.argv[1]), sys.argv[2]
def spawn(code, **kw):
    return subprocess.Popen([sys.executable, "-c", code], **kw)
sleep = "import time; time.sleep(60)"
if mode == "timeout":
    sleep = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); " + sleep
own = spawn(sleep, start_new_session=True)
middle = ("import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', 'import time; "
          "time.sleep(60)'], start_new_session=True, stdout=subprocess.DEVNULL).pid)")
with spawn(middle, stdout=subprocess.PIPE, text=True) as parent:
    orphan = int(parent.communicate()[0])
def close(*_):
    (out / "closed").touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, close)
Path("results").mkdir(exist_ok=True)
Path(os.environ["APP_CHECK_TMP"], "scratch").touch()
(out / "new").write_text(" ".join([str(os.getpid()), str(own.pid), str(orphan),
                                   os.environ["APP_CHECK_PORT"], os.environ["TMPDIR"]]))
os.replace(out / "new", out / "info")
if mode in ("ok", "fail"):
    sys.exit(3 if mode == "fail" else 0)
while out.exists() and not (out / "go").exists():
    time.sleep(0.05)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class AppCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        for name in ("work", "tmp"):
            (self.root / name).mkdir()
        (self.root / "fake.py").write_text(FAKE)
        self.pids, self.procs = [], []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        for proc in self.procs:
            proc.kill()
            proc.wait()
        for pid in self.pids:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)

    def launch(self, *options, mode="hold", name="a", free=10000, command=None):
        out = self.root / name
        out.mkdir(exist_ok=True)
        command = command or [sys.executable, self.root / "fake.py", out, mode]
        env = dict(os.environ, APP_CHECK_STATE=str(self.root / "state"),
                   APP_CHECK_FREE_MB=str(free), TMPDIR=str(self.root / "tmp"))
        # A file, not a pipe: processes that outlive a killed wrapper hold it open.
        with open(out / "stderr", "w") as err:
            proc = subprocess.Popen([sys.executable, "-B", TOOL, *options, "--", *command],
                                    cwd=self.work, env=env, stderr=err)
        proc.err = out / "stderr"
        self.procs.append(proc)
        return proc

    def info(self, name="a"):
        path = self.root / name / "info"
        deadline = time.monotonic() + 20
        while not path.exists():
            self.assertLess(time.monotonic(), deadline, "command did not start")
            time.sleep(0.05)
        *pids, port, tmp = path.read_text().split(" ", 4)
        pids = [int(pid) for pid in pids]
        self.pids += pids
        return pids, int(port), Path(tmp)

    def finish(self, proc, expected):
        proc.wait(timeout=30)
        err = proc.err.read_text()
        self.assertEqual(proc.returncode, expected, err)
        return err

    def assert_gone(self, pids, tmp):
        deadline = time.monotonic() + 3
        while any(map(alive, pids)) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([pid for pid in pids if alive(pid)], [])
        self.assertFalse(tmp.exists())

    def state(self):
        return json.loads((self.root / "state/state.json").read_text())

    def test_two_that_fit_run_together(self):
        options = ("--ram-mb", "100", "--wait", "0")
        first = self.launch(*options, name="a", free=2300)
        _, port_a, tmp_a = self.info("a")
        second = self.launch(*options, name="b", free=2300)
        _, port_b, tmp_b = self.info("b")
        self.assertIsNone(first.poll())
        self.assertEqual(len(self.state()), 2)
        self.assertNotEqual(port_a, port_b)
        self.assertNotEqual(tmp_a, tmp_b)
        for name, proc in (("a", first), ("b", second)):
            (self.root / name / "go").touch()
            self.finish(proc, 0)

    def test_no_room(self):
        first = self.launch("--ram-mb", "100", name="a", free=2200)
        self.info("a")
        err = self.finish(self.launch("--ram-mb", "100", "--wait", "1", name="b", free=2200), 75)
        self.assertIn("use CI or the cloud", err)
        self.assertFalse((self.root / "b/info").exists())
        # The same request starts once the first run ends.
        later = self.launch("--ram-mb", "100", "--wait", "30", name="c", free=2200, mode="ok")
        (self.root / "a/go").touch()
        self.finish(first, 0)
        self.finish(later, 0)
        self.info("c")

    def test_cleanup(self):
        for mode, expected in (("ok", 0), ("fail", 3), ("timeout", 124), ("term", 143)):
            with self.subTest(mode):
                options = ["--remove", "results"]
                if mode == "timeout":
                    options += ["--timeout", "3"]
                proc = self.launch(*options, mode=mode, name=mode)
                pids, _, tmp = self.info(mode)
                if mode == "term":
                    proc.terminate()
                self.finish(proc, expected)
                self.assert_gone(pids, tmp)
                self.assertFalse((self.work / "results").exists())
                self.assertEqual(self.state(), {})
                if mode in ("term", "timeout"):
                    self.assertTrue((self.root / mode / "closed").exists())

    def test_recovery_after_kill(self):
        proc = self.launch(name="a")
        pids, _, tmp = self.info("a")
        proc.kill()
        proc.wait()
        self.assertTrue(all(map(alive, pids)))
        self.finish(self.launch(mode="ok", name="b"), 0)
        self.assert_gone(pids, tmp)
        self.assertEqual(self.state(), {})

    def test_reused_pid_is_not_touched(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.procs.append(other)
        (self.root / "state").mkdir()
        (self.root / "state/state.json").write_text(json.dumps({"deadbeef0000": {
            "wrapper": [other.pid, "earlier"], "ram": 100, "port": 1, "remove": [],
            "tmp": str(self.root / "tmp/ac-deadbeef0000"),
            "procs": {str(other.pid): "earlier"}}}))
        self.finish(self.launch(mode="ok"), 0)
        self.info()
        self.assertIsNone(other.poll())
        self.assertEqual(self.state(), {})

    def test_remove_refused(self):
        (self.work / "old").mkdir()
        (self.work / "link").symlink_to(self.root / "nowhere")
        (self.work / "away").symlink_to(self.root)
        for path in ("old", "link", "away/new", "../new", str(self.root / "new"), "."):
            with self.subTest(path):
                self.finish(self.launch("--remove", path), 2)
        self.assertFalse((self.root / "a/info").exists())
        self.assertTrue((self.work / "old").is_dir())

    def test_command_not_found(self):
        self.finish(self.launch(command=["./missing"]), 127)
        self.assertEqual(self.state(), {})
        self.assertEqual(list((self.root / "tmp").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
