"""Offline app-check tests with fake commands and a fake memory reading."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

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

# Runs the tool with one thing broken, chosen by the environment.
BROKEN = '''
import os, runpy, shutil, subprocess, sys
real, calls = subprocess.run, [0]
def run(args, **kw):
    flag = os.environ.get("FAKE_PS_FAILS")
    if args[0] == "ps" and flag and os.path.exists(flag):
        calls[0] += 1
        with open(flag) as mode:
            if mode.read() == "all" or calls[0] % 2:
                raise subprocess.TimeoutExpired(args, 1)
    return real(args, **kw)
subprocess.run = run
if os.environ.get("FAKE_NO_RMTREE"):
    shutil.rmtree = lambda *args, **kw: None
if os.environ.get("FAKE_NO_WAITID") and hasattr(os, "waitid"):
    del os.waitid
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
SLEEP = "import time; time.sleep(60)"
# A group whose leader exits, leaving two members that hide their environment.
GROUP = f'''
import subprocess, sys
print(*[subprocess.Popen([sys.executable, "-c", {SLEEP!r}], env={{}},
                         stdout=subprocess.DEVNULL).pid for _ in range(2)])
'''


def load_tool():
    loader = SourceFileLoader("app_check", str(TOOL))
    module = module_from_spec(spec_from_loader("app_check", loader))
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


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

    def launch(self, *options, mode="hold", name="a", free=10000, command=None, broken=None):
        out = self.root / name
        out.mkdir(exist_ok=True)
        command = command or [sys.executable, self.root / "fake.py", out, mode]
        env = dict(os.environ, APP_CHECK_STATE=str(self.root / "state"),
                   APP_CHECK_FREE_MB=str(free), TMPDIR=str(self.root / "tmp"), **(broken or {}))
        tool = [TOOL] if broken is None else ["-c", BROKEN, TOOL]
        # A file, not a pipe: processes that outlive a killed wrapper hold it open.
        with open(out / "stderr", "w") as err:
            proc = subprocess.Popen([sys.executable, "-B", *tool, *options, "--", *command],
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
        proc = self.launch("--remove", "results", name="a")
        pids, _, tmp = self.info("a")
        proc.kill()
        proc.wait()
        self.assertTrue(all(map(alive, pids)))
        err = self.finish(self.launch(mode="ok", name="b"), 0)
        self.assert_gone(pids, tmp)
        self.assertEqual(self.state(), {})
        # Listed, not deleted: nobody can tell who created it.
        self.assertIn(str(self.work / "results"), err)
        self.assertTrue((self.work / "results").is_dir())

    def start(self, *argv, **kwargs):
        proc = subprocess.Popen(list(map(str, argv)), **kwargs)
        self.procs.append(proc)
        return proc

    def test_mentioning_a_run_does_not_make_a_process_part_of_it(self):
        for end in ("normal", "recovery"):
            with self.subTest(end):
                proc = self.launch(name=end)
                pids, _, tmp = self.info(end)
                run_id, = self.state()
                (tmp / "log").touch()
                words = [tmp, f"APP_CHECK_RUN={run_id}", run_id,
                         f"see --user-data-dir={tmp}/profile", f"--log={tmp}/log"]
                outsiders = [
                    self.start("tail", "-f", tmp / "log", stdout=subprocess.DEVNULL),
                    self.start(sys.executable, "-c", SLEEP, *words, cwd=tmp,
                               env=dict(os.environ, PWD=str(tmp), NOTE=f"APP_CHECK_RUN={run_id} "))]
                # A browser that lost its parent and hides its environment.
                browser = self.start(sys.executable, "-c", SLEEP, f"--user-data-dir={tmp}/profile",
                                     env={}, start_new_session=True)
                if end == "normal":
                    (self.root / end / "go").touch()
                    self.finish(proc, 0)
                else:
                    proc.kill()
                    proc.wait()
                    self.finish(self.launch(mode="ok", name="next"), 0)
                browser.wait(timeout=5)
                self.assert_gone(pids, tmp)
                self.assertEqual([other.poll() for other in outsiders], [None, None])

    def test_read_only_folders_are_removed(self):
        outside = self.root / "outside"
        outside.mkdir()
        outside.chmod(0o500)
        self.addCleanup(outside.chmod, 0o700)
        code = f'''
import os
from pathlib import Path
for base in (Path(os.environ["TMPDIR"]), Path("results")):
    (base / "locked/deeper").mkdir(parents=True)
    (base / "locked/deeper/file").touch()
    (base / "locked/link").symlink_to({str(outside)!r})
    (base / "locked/deeper").chmod(0)
    (base / "locked").chmod(0o500)
'''
        self.finish(self.launch("--remove", "results", command=[sys.executable, "-c", code]), 0)
        self.assertEqual(list((self.root / "tmp").iterdir()), [])
        self.assertFalse((self.work / "results").exists())
        self.assertEqual(self.state(), {})
        self.assertEqual(outside.stat().st_mode & 0o777, 0o500)

    def test_files_left_behind_hold_no_memory(self):
        broken = {"FAKE_NO_RMTREE": "1"}
        command = [sys.executable, "-c", "import os; open(os.environ['TMPDIR'] + '/f', 'w')"]
        options = ("--ram-mb", "100", "--wait", "0")
        first = self.launch(*options, command=command, free=2200, broken=broken)
        self.assertIn("cleanup incomplete", self.finish(first, 1))
        self.assertEqual([run["ram"] for run in self.state().values()], [0])
        # Admitted (not 75): the files of the first run reserve nothing.
        err = self.finish(self.launch(*options, command=["true"], free=2200, broken=broken), 1)
        self.assertIn("files of a dead run remain", err)

    def test_damaged_state(self):
        (self.root / "state").mkdir()
        for number, content in enumerate((b"", b"{half", b"\xff", b"[1]", b'{"x": 1}'), 1):
            with self.subTest(content):
                (self.root / "state/state.json").write_bytes(content)
                err = self.finish(self.launch(command=["true"]), 0)
                self.assertIn("damaged state moved", err)
                self.assertEqual(self.state(), {})
                self.assertEqual(len(list((self.root / "state").glob("state.damaged-*"))), number)

    def test_live_run_restores_its_record_after_damage(self):
        first = self.launch("--ram-mb", "100", free=2200)
        self.info()
        before = self.state()
        (self.root / "state/state.json").write_text("")
        # The next run finds the damage and must still count the first one.
        second = self.launch("--ram-mb", "100", "--wait", "0", name="b", free=2200)
        self.finish(second, 75)
        self.assertEqual(list(self.state()), list(before))
        (self.root / "a/go").touch()
        self.finish(first, 0)

    def test_failed_samples_do_not_end_a_run(self):
        flag = self.root / "flag"
        proc = self.launch(broken={"FAKE_PS_FAILS": str(flag)})
        pids, _, tmp = self.info()
        flag.write_text("every other")
        time.sleep(1.5)
        self.assertIsNone(proc.poll(), proc.err.read_text())
        (self.root / "a/go").touch()
        self.finish(proc, 0)
        self.assert_gone(pids, tmp)
        self.assertEqual(self.state(), {})

    def test_cleanup_without_any_sample(self):
        flag = self.root / "flag"
        proc = self.launch(broken={"FAKE_PS_FAILS": str(flag)})
        pids, _, tmp = self.info()
        time.sleep(1)
        flag.write_text("all")
        proc.terminate()
        self.assertIn("cannot confirm", self.finish(proc, 143))
        deadline = time.monotonic() + 3
        while any(map(alive, pids)) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([pid for pid in pids if alive(pid)], [])
        # Not confirmed, so the record stays for the next run.
        self.assertEqual(len(self.state()), 1)
        self.finish(self.launch(mode="ok", name="b"), 0)
        self.assert_gone(pids, tmp)
        self.assertEqual(self.state(), {})

    def hold_lock(self):
        """As another wrapper does while it recovers dead runs."""
        lock = open(self.root / "state/lock", "a")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def test_sampling_does_not_wait_for_the_lock(self):
        out = self.root / "a"
        # Its parent lives 1 s, then nothing links it to the run but a sample.
        middle = (f"import subprocess, sys, time; print(subprocess.Popen([sys.executable, '-c', "
                  f"{SLEEP!r}], env={{}}, start_new_session=True, stdout=subprocess.DEVNULL).pid, "
                  "flush=True); time.sleep(1)")
        code = f'''
import os, subprocess, sys, time
from pathlib import Path
out = Path({str(out)!r})
(out / "ready").touch()
while not (out / "go").exists():
    time.sleep(0.05)
pid = subprocess.run([sys.executable, "-c", {middle!r}], stdout=subprocess.PIPE, text=True).stdout
(out / "new").write_text(pid.strip() + " 0 " + os.environ["TMPDIR"])
os.replace(out / "new", out / "info")
'''
        proc = self.launch(command=[sys.executable, "-c", code])
        while not (out / "ready").exists():
            self.assertIsNone(proc.poll(), proc.err.read_text())
            time.sleep(0.05)
        lock = self.hold_lock()
        (out / "go").touch()
        pids, _, tmp = self.info()
        lock.close()
        self.finish(proc, 0)
        self.assert_gone(pids, tmp)
        self.assertEqual(self.state(), {})

    def test_signal_does_not_wait_for_the_lock(self):
        proc = self.launch()
        pids, _, _ = self.info()
        lock = self.hold_lock()
        proc.terminate()
        deadline = time.monotonic() + 5
        while any(map(alive, pids)) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([pid for pid in pids if alive(pid)], [])
        lock.close()
        self.finish(proc, 143)
        self.assertEqual(self.state(), {})

    @unittest.skipUnless(sys.platform == "darwin", "macOS process arguments")
    def test_marker_survives_a_shortened_title(self):
        tool = load_tool()
        data = ((4).to_bytes(4, sys.byteorder) + b"/bin/node\0\0\0next\0\0\0\0\0\0\0\0"
                b"A=1\0APP_CHECK_RUN=abc\0\0other=1\0")

        def sysctl(mib, length, buffer, size, *_):
            tool.ctypes.memmove(buffer, data, len(data))
            size._obj.value = len(data)
            return 0

        tool._procargs = sysctl, tool.ctypes.create_string_buffer(1 << 10)
        self.assertEqual(tool.argv_env(1)[1], ["A=1", "APP_CHECK_RUN=abc"])
        self.assertTrue(tool.marked(1, "abc"))

    def test_folder_replaced_by_a_link(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file").touch()
        code = ("import os; tmp = os.environ['TMPDIR']; os.rmdir(tmp); "
                f"os.symlink({str(outside)!r}, tmp)")
        self.finish(self.launch(command=[sys.executable, "-c", code]), 0)
        self.assertEqual(list((self.root / "tmp").iterdir()), [])
        self.assertTrue((outside / "file").exists())
        self.assertEqual(self.state(), {})

    def test_probes_run_in_their_own_session(self):
        tool, seen = load_tool(), []

        def fake(out):
            def call(args, **kwargs):
                seen.append((args[0], kwargs.get("start_new_session")))
                return out(args)
            return call

        row = f"{os.getpid()} 1 1 1 S Thu Jan  1 00:00:00 1970\n"
        with mock.patch.object(tool.subprocess, "run",
                               fake(lambda args: subprocess.CompletedProcess(args, 0, row))), \
             mock.patch.object(tool.subprocess, "check_output", fake(lambda args: "1 2")), \
             mock.patch.dict(os.environ, clear=True):
            tool.snapshot()
            tool.free_mb()
        self.assertEqual(seen, [("ps", True), ("/usr/sbin/sysctl", True)])

    def test_sampling_is_faster_at_first(self):
        tool = load_tool()
        self.assertLess(tool.pause(0.5), tool.pause(2))

    def test_python_without_waitid(self):
        proc = self.launch(broken={"FAKE_NO_WAITID": "1"})
        self.assertIn("os.waitid", self.finish(proc, 2))
        self.assertFalse((self.root / "state").exists())
        self.assertFalse((self.root / "a/info").exists())

    def test_recovery_uses_the_command_group(self):
        code = f'''
import subprocess, sys, time
from pathlib import Path
middle = subprocess.run([sys.executable, "-c",
    "import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', {SLEEP!r}], env={{}}, "
    "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"], stdout=subprocess.PIPE, text=True)
out = Path({str(self.root / "a")!r})
import os
(out / "new").write_text(f"{{os.getpid()}} {{int(middle.stdout)}} 0 0 {{os.environ['TMPDIR']}}")
os.replace(out / "new", out / "info")
time.sleep(60)
'''
        proc = self.launch(command=[sys.executable, "-c", code])
        while not (self.root / "a/info").exists():
            self.assertIsNone(proc.poll(), proc.err.read_text())
            time.sleep(0.05)
        leader, orphan = map(int, (self.root / "a/info").read_text().split()[:2])
        self.pids += [leader, orphan]
        time.sleep(0.5)
        proc.kill()
        proc.wait()
        state = self.state()
        run, = state.values()
        self.assertEqual(run["leader"][0], leader)
        run["procs"] = {}  # As if the orphan had never been sampled.
        (self.root / "state/state.json").write_text(json.dumps(state))
        self.finish(self.launch(mode="ok", name="b"), 0)
        self.assert_gone([leader, orphan], Path(run["tmp"]))

    def leaderless_group(self):
        leader = self.start(sys.executable, "-c", GROUP, start_new_session=True,
                            stdout=subprocess.PIPE, text=True)
        pids = [int(pid) for pid in leader.communicate(timeout=10)[0].split()]
        self.pids += pids
        return leader.pid, pids

    def write_dead_run(self, leader, procs):
        (self.root / "state").mkdir(exist_ok=True)
        (self.root / "state/state.json").write_text(json.dumps({"deadbeef0000": {
            "wrapper": [os.getpid(), "earlier"], "ram": 100, "port": 1, "remove": [],
            "leader": [leader, "earlier"], "procs": procs,
            "tmp": str(self.root / "tmp/ac-deadbeef0000")}}))

    def test_group_is_proven_by_a_recorded_member(self):
        leader, pids = self.leaderless_group()
        start = load_tool().snapshot()[pids[0]][4]
        self.write_dead_run(leader, {str(pids[0]): start})
        self.finish(self.launch(mode="ok"), 0)
        self.assert_gone(pids, self.root / "tmp/ac-deadbeef0000")
        self.assertEqual(self.state(), {})

    def test_unproven_group_is_reported_not_ended(self):
        leader, pids = self.leaderless_group()
        self.write_dead_run(leader, {})
        err = self.finish(self.launch(mode="ok"), 0)
        self.assertIn("possible leftover", err)
        self.assertIn(str(sorted(pids)), err)
        self.assertTrue(all(map(alive, pids)))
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
