"""Issue #81: every guard denies on its own wall-clock deadline.

A hook that runs past its 5 s `timeout` is a non-blocking error in Claude Code,
so the tool call goes ahead. hooks/lib/deadline.py gives each guard
GUARD_DEADLINE (3 s) and writes a deny (ask-guard: a block when enforcing)
when it runs out. Run: python3 -m unittest discover -s tests
"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, "hooks")
LIB = os.path.join(HOOKS, "lib")
PAST = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
FUTURE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
LIMIT = 4.0  # wall clock, interpreter start-up included; the hook timeout is 5 s
REASON = "guard deadline reached"
WHY = {"deadline": REASON, "setup": "guard watchdog could not start",
       "reply": "guard ended without a valid decision", "watchdog": "guard watchdog failed"}
CATASTROPHIC = r"(a+)+$"  # exponential backtracking on "a"*40 + "b": one long C call

# Loads a hook as a module, swaps one name on its decision path for a slow
# version, then runs it the way its `__main__` block does.
RUNNER = textwrap.dedent(r"""
    import importlib.util, re, sys, time
    path, name, mode = sys.argv[1:4]
    if mode == "noimport":  # the helper can't be imported
        sys.modules["deadline"] = None
    spec = importlib.util.spec_from_file_location("hook_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if mode == "pattern":  # a real call site meets a backtracking regex
        setattr(mod, name, re.compile(sys.argv[4]))
    elif mode == "nofork":  # the watchdog can't start
        import os
        def no_fork():
            raise OSError(11, "fork refused")
        os.fork = no_fork
    elif mode == "fifo-config":  # the config turns into a FIFO while the guard runs
        import os
        orig = getattr(mod, name)
        def slow(*a, **k):
            os.remove(sys.argv[4])
            os.mkfifo(sys.argv[4])
            time.sleep(10)
            return orig(*a, **k)
        setattr(mod, name, slow)
    else:
        orig = getattr(mod, name)
        def slow(*a, **k):
            try:  # inside a broad except, as in the guards' main()
                time.sleep(10)
            except Exception:
                pass
            return orig(*a, **k)
        setattr(mod, name, slow)
    try:
        mod.main()
    except Exception:
        pass
    sys.exit(0)
""")


def objects(stdout):
    """Every JSON object on stdout; raises if anything else is there."""
    dec, i, out = json.JSONDecoder(), 0, []
    s = stdout.strip()
    while i < len(s):
        obj, i = dec.raw_decode(s, i)
        out.append(obj)
        while i < len(s) and s[i].isspace():
            i += 1
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self.claude = os.path.join(self.home, ".claude")
        os.makedirs(os.path.join(self.claude, "inbox"))
        self.cfg = os.path.join(self.claude, "agent-framework.local.json")
        self.log = os.path.join(self.claude, "hook-observe.jsonl")
        self.env = dict(os.environ, HOME=self.home, AGENT_FRAMEWORK_CONFIG=self.cfg,
                        AGENT_FRAMEWORK_OBSERVE_LOG=self.log,
                        AGENT_FRAMEWORK_STATE=os.path.join(self.claude, "state"),
                        AGENT_FRAMEWORK_INBOX=os.path.join(self.claude, "inbox"),
                        KUBECONFIG=os.path.join(self.home, "no-kubeconfig"))
        self.config({})

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, guards, **top):
        with open(self.cfg, "w") as f:
            json.dump(dict({"internal_repos": ["tools"], "guards": guards}, **top), f)

    def run_argv(self, argv, payload, env=None):
        t = time.monotonic()
        try:
            p = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                               env=env or self.env, timeout=8, check=False)
        except subprocess.TimeoutExpired:
            self.fail("no decision after 8 s: past the 5 s hook timeout, Claude Code allows")
        return p, time.monotonic() - t

    def hook(self, name, payload, slow=None, mode="sleep", arg=None, env=None):
        path = os.path.join(HOOKS, name)
        if slow is None:
            argv = [sys.executable, "-I", path]
        else:
            argv = [sys.executable, "-I", "-c", RUNNER, path, slow, mode] + ([arg] if arg else [])
        return self.run_argv(argv, payload, env)

    def events(self, path=None):
        try:
            with open(path or self.log) as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def assertDeadline(self, p, took, hook, key="pre", log=None, why="deadline"):
        self.assertEqual(p.returncode, 0, p.stderr)
        objs = objects(p.stdout)
        self.assertEqual(len(objs), 1, p.stdout)
        if key == "pre":
            out = objs[0]["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "deny")
            reason = out["permissionDecisionReason"]
        else:
            self.assertEqual(objs[0]["decision"], "block")
            reason = objs[0]["reason"]
        self.assertIn(hook + ": " + WHY[why], reason)
        self.assertLess(took, LIMIT)
        ev = [e for e in self.events(log) if e.get("event") == "deadline"]
        self.assertEqual(len(ev), 1, self.events(log))
        self.assertEqual(ev[0]["hook"], hook)
        self.assertEqual(ev[0].get("why", "deadline"), why)

    def assertFastAllow(self, p, took):
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "")
        self.assertLess(took, 2.0)
        self.assertEqual([e for e in self.events() if e.get("event") == "deadline"], [])


def bash(command, cwd, **extra):
    d = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
         "tool_input": {"command": command}, "cwd": cwd}
    d.update(extra)
    return d


# ---------------------------------------------------------------- the helper


class Helper(Base):
    """hooks/lib/deadline.py on its own, through a tiny script."""

    def script(self, body, payload=None, pre="", args=""):
        code = "import sys; sys.path.insert(0, %r)\nimport deadline, json, os, re, time, subprocess\n" % LIB
        code += textwrap.dedent(pre) + "deadline.start('t'%s)\n" % args + textwrap.dedent(body)
        return self.run_argv([sys.executable, "-I", "-c", code], payload or bash("ls", "/"))

    def test_deadline_fast_decision_single_write(self):
        p, took = self.script("""
            print(json.dumps({"decision": "main"}))
        """)
        self.assertEqual(objects(p.stdout), [{"decision": "main"}])
        self.assertLess(took, 2.0)
        self.assertEqual(self.events(), [])

    def test_deadline_single_write(self):
        # The main path decides, then stays busy until the watchdog fires.
        p, took = self.script("""
            print(json.dumps({"decision": "main"}))
            sys.stdout.flush()
            time.sleep(10)
        """)
        self.assertDeadline(p, took, "t")

    def test_deadline_watchdog_wins(self):
        p, took = self.script("time.sleep(10)\n")
        self.assertDeadline(p, took, "t")
        self.assertLess(took, 3.0 + 0.5 + 0.3)  # deadline + 0.5 s (+ start-up)

    def test_deadline_inside_broad_except(self):
        p, took = self.script("""
            try:
                time.sleep(10)
            except BaseException:
                pass
            print(json.dumps({"decision": "main"}))
        """)
        self.assertDeadline(p, took, "t")

    def test_deadline_long_regex(self):
        p, took = self.script("re.match(%r, 'a' * 40 + 'b')\n" % CATASTROPHIC)
        self.assertDeadline(p, took, "t")

    def test_deadline_kills_the_child_process_group(self):
        pidfile = os.path.join(self.home, "pid")
        p, took = self.script("""
            c = subprocess.Popen(["sleep", "30"])
            with open(%r, "w") as f:
                f.write(str(c.pid))
            c.wait()
        """ % pidfile)
        self.assertDeadline(p, took, "t")
        with open(pidfile) as f:
            pid = int(f.read())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            self.fail("sleep %d outlived the hook" % pid)

    def test_deadline_fast_allow_prints_nothing(self):
        p, took = self.script("pass\n")
        self.assertFastAllow(p, took)

    # Review round 1 (A1): a reply that is not a clean, complete decision
    # fails closed instead of passing for an allow.
    def test_deadline_crash_denies(self):
        p, took = self.script("raise RuntimeError('boom')\n")
        self.assertDeadline(p, took, "t", why="reply")
        self.assertIn("boom", p.stderr)

    def test_deadline_early_exit_without_reply_denies(self):
        p, took = self.script("sys.stdout.flush(); os._exit(0)\n")
        self.assertDeadline(p, took, "t", why="reply")

    def test_deadline_nonzero_exit_denies(self):
        p, took = self.script("print(json.dumps({'decision': 'main'})); sys.exit(1)\n")
        self.assertDeadline(p, took, "t", why="reply")

    def test_deadline_invalid_reply_denies(self):
        for body in ("print('not json')\n", "print('{}'); print('{}')\n", "print('[1]')\n",
                     "sys.stdout.write('{\"decision\": ')\n"):
            with self.subTest(body=body):
                open(self.log, "w").close()
                p, took = self.script(body)
                self.assertDeadline(p, took, "t", why="reply")

    # A3: a watchdog that can't start gives a bounded decision, not an unbounded guard.
    def test_deadline_setup_failure_denies(self):
        p, took = self.script("time.sleep(10)\n", pre="def nofork():\n    raise OSError(11, 'no')\nos.fork = nofork\n")
        self.assertDeadline(p, took, "t", why="setup")
        self.assertLess(took, 1.5)

    # Round 2 (2): an error in the watchdog itself still gives one fallback.
    def test_deadline_watchdog_error_denies(self):
        pre = """
            _sel = deadline.select.select
            def sel(rl, *a):
                if rl and rl[0] != 0:  # the pipe, not stdin
                    raise RuntimeError("watchdog broke")
                return _sel(rl, *a)
            deadline.select.select = sel
        """
        p, took = self.script("time.sleep(10)\n", pre=pre)
        self.assertDeadline(p, took, "t", why="watchdog")
        self.assertLess(took, 1.5)

    # C2: the fallback write can't be cut short by a timer: rc 0 and one object.
    def test_deadline_big_fallback_still_written(self):
        pre = """
            BIG = {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "t: guard deadline reached",
                   "pad": [i / 7 for i in range(2000000)]}}  # json.dumps: ~0.8 s
            def big(data, why=None):
                return BIG
        """
        p, took = self.script("time.sleep(10)\n", pre=pre, args=", None, big")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        objs = objects(p.stdout)
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_deadline_event_goes_to_home(self):
        env = dict(self.env)
        del env["AGENT_FRAMEWORK_OBSERVE_LOG"]
        code = "import sys; sys.path.insert(0, %r)\nimport deadline, time\n" % LIB
        code += "deadline.start('t')\ntime.sleep(10)\n"
        p, took = self.run_argv([sys.executable, "-I", "-c", code], bash("ls", "/"), env)
        self.assertDeadline(p, took, "t", log=os.path.join(self.home, ".claude", "hook-observe.jsonl"))


# ---------------------------------------------------------------- each guard, slow path injected


class Guards(Base):
    def test_guard_git(self):
        p, took = self.hook("guard-git.py", bash("git add -A", self.home), slow="evaluate")
        self.assertDeadline(p, took, "guard-git")

    def test_prod_guard_secret(self):
        self.config({"prod_guard": {"enforce_from": PAST}})
        p, took = self.hook("prod-guard.py", bash("cat .env", self.home), slow="evaluate")
        self.assertDeadline(p, took, "prod-guard")

    def test_prod_guard_kubectl_delete(self):
        self.config({"prod_guard": {"enforce_from": PAST, "prod_patterns": ["^gke_x_prodcluster$"]}})
        p, took = self.hook("prod-guard.py", bash("kubectl --context gke_x_prodcluster delete po x",
                                                  self.home), slow="evaluate")
        self.assertDeadline(p, took, "prod-guard")

    def director(self, slow=None):
        self.config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        start = {"session_id": "d1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct ship"}
        p, _ = self.hook("director-guard.py", start)
        self.assertEqual(p.stdout, "")
        call = {"session_id": "d1", "hook_event_name": "PreToolUse", "tool_name": "Read",
                "tool_input": {"file_path": "/repo/src/app.py"}, "cwd": "/repo"}
        return self.hook("director-guard.py", call, slow=slow)

    def test_director_guard(self):
        p, took = self.director(slow="on_tool")
        self.assertDeadline(p, took, "director-guard")

    def test_director_guard_bookkeeping_is_not_killed(self):
        # Round 2 (4): UserPromptSubmit only writes the /direct marker; a kill at
        # the deadline would lose it and let later own work through.
        import fcntl
        self.config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        lock_dir = os.path.join(self.claude, "state", "director")
        os.makedirs(lock_dir)
        with open(os.path.join(lock_dir, ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = subprocess.Popen([sys.executable, "-I", os.path.join(HOOKS, "director-guard.py")],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env=self.env)
            proc.stdin.write(json.dumps({"session_id": "d1", "hook_event_name": "UserPromptSubmit",
                                         "prompt": "/direct ship"}))
            proc.stdin.close()
            time.sleep(3.6)
            fcntl.flock(lock, fcntl.LOCK_UN)
        out, err = proc.communicate(timeout=8)
        self.assertEqual((proc.returncode, out), (0, ""), err)
        call = {"session_id": "d1", "hook_event_name": "PreToolUse", "tool_name": "Read",
                "tool_input": {"file_path": "/repo/src/app.py"}, "cwd": "/repo"}
        p, _ = self.hook("director-guard.py", call)
        objs = objects(p.stdout)
        self.assertEqual(len(objs), 1, p.stdout)
        self.assertEqual(objs[0]["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn(REASON, p.stdout)

    def effort(self):
        return {"tool_name": "Agent", "session_id": "s", "cwd": "/x", "hook_event_name": "PreToolUse",
                "tool_input": {"description": "d", "prompt": "Review.", "effort": "high"}}

    def test_effort_guard(self):
        self.config({"effort_guard": {"enforce_from": PAST}})
        p, took = self.hook("effort-guard.py", self.effort(), slow="decide")
        self.assertDeadline(p, took, "effort-guard")

    def stop(self, enforce_from):
        self.config({"ask_guard": {"enforce_from": enforce_from}}, internal_repos=["agent-framework"])
        t = os.path.join(self.home, "t.jsonl")
        with open(t, "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "CI is green on agent-framework. Should I merge it?"}]}}) + "\n")
        return {"session_id": "s1", "transcript_path": t, "cwd": self.home, "hook_event_name": "Stop"}

    def test_ask_guard_blocks_when_enforcing(self):
        p, took = self.hook("ask-guard.py", self.stop(PAST), slow="classify")
        self.assertDeadline(p, took, "ask-guard", key="stop")

    def test_ask_guard_observe_only_logs(self):
        p, took = self.hook("ask-guard.py", self.stop(FUTURE), slow="classify")
        self.assertEqual(p.stdout, "")
        self.assertLess(took, LIMIT)
        self.assertEqual([e["effect"] for e in self.events() if e["event"] == "deadline"], ["observe"])


class ReviewRound1(Base):
    """PR #83 review round 1: A2, A3, C1, C3."""

    def payloads(self):
        self.config({"director_guard": {"enforce_from": PAST, "budget": 0},
                     "prod_guard": {"enforce_from": PAST}, "effort_guard": {"enforce_from": PAST},
                     "ask_guard": {"enforce_from": PAST}})
        t = os.path.join(self.home, "t.jsonl")
        with open(t, "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Should I push the branch and open the PR?"}]}}) + "\n")
        return [
            ("guard-git.py", bash("git add -A", self.home), "pre"),
            ("prod-guard.py", bash("cat .env", self.home), "pre"),
            ("director-guard.py", bash("ls", self.home), "pre"),
            ("effort-guard.py", Guards.effort(self), "pre"),
            ("ask-guard.py", {"session_id": "s1", "transcript_path": t, "cwd": self.home,
                              "hook_event_name": "Stop"}, "stop"),
        ]

    def test_c1_stdin_after_the_deadline(self):
        # Claude Code's stdin arrives late: no input inside the deadline is a
        # deny (block), whatever the event would have been.
        for name, payload, key in self.payloads():
            with self.subTest(hook=name):
                open(self.log, "w").close()
                t = time.monotonic()
                proc = subprocess.Popen([sys.executable, "-I", os.path.join(HOOKS, name)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
                ended = None
                while time.monotonic() - t < 3.5:
                    if ended is None and proc.poll() is not None:
                        ended = time.monotonic() - t
                    time.sleep(0.01)
                try:
                    proc.stdin.write(json.dumps(payload))
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                out, err = proc.communicate(timeout=8)
                p = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
                self.assertDeadline(p, ended if ended is not None else time.monotonic() - t, name[:-3], key=key)

    def test_a3_watchdog_cannot_start(self):
        for name, payload, key in self.payloads():
            with self.subTest(hook=name):
                open(self.log, "w").close()
                p, took = self.hook(name, payload, slow="x", mode="nofork")
                self.assertDeadline(p, took, name[:-3], key=key, why="setup")

    def test_r2_helper_import_fails(self):
        # Round 2 (1): no helper means no deadline, so deny (block) at once,
        # without the slow work.
        for name, payload, key in self.payloads():
            with self.subTest(hook=name):
                slow = {"guard-git.py": "evaluate", "prod-guard.py": "evaluate", "director-guard.py": "on_tool",
                        "effort-guard.py": "decide", "ask-guard.py": "classify"}[name]
                p, took = self.hook(name, payload, slow=slow, mode="noimport")
                self.assertEqual(p.returncode, 0, p.stderr)
                objs = objects(p.stdout)
                self.assertEqual(len(objs), 1, p.stdout)
                text = objs[0]["reason"] if key == "stop" else objs[0]["hookSpecificOutput"]["permissionDecisionReason"]
                if key == "stop":
                    self.assertEqual(objs[0]["decision"], "block")
                else:
                    self.assertEqual(objs[0]["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn(name[:-3] + ": guard deadline unavailable", text)
                self.assertLess(took, 1.5)

    def test_r2_ask_guard_big_config_same_policy(self):
        # Round 2 (3): a valid config over 1 MiB enforces in the fallback too.
        payload = self.payloads()[-1][1]
        with open(self.cfg, "w") as f:
            json.dump({"pad": "x" * (2 << 20), "internal_repos": ["agent-framework"],
                       "guards": {"ask_guard": {"enforce_from": PAST}}}, f)
        p, took = self.hook("ask-guard.py", payload, slow="classify")
        self.assertDeadline(p, took, "ask-guard", key="stop")

    def test_r2_decisions_go_through_sys_stdout(self):
        # Round 2 (5): the watchdog only sees sys.stdout as start() leaves it.
        import re
        bad = re.compile(r"sys\.__stdout__|os\.write\(\s*1\b|os\.fdopen\(\s*1\b|sys\.stdout\s*=[^=]|open\(\s*1\b")
        for name in ("guard-git.py", "prod-guard.py", "director-guard.py", "effort-guard.py", "ask-guard.py"):
            with open(os.path.join(HOOKS, name)) as f:
                hits = [line for line in f if bad.search(line)]
            self.assertEqual(hits, [], name)

    def test_a2_ask_guard_fallback_does_no_io(self):
        # The config turns into a FIFO after start(): the fallback must not read it.
        payload = self.payloads()[-1][1]
        p, took = self.hook("ask-guard.py", payload, slow="classify", mode="fifo-config", arg=self.cfg)
        self.assertDeadline(p, took, "ask-guard", key="stop")

    def test_c3_two_thousand_heredocs(self):
        # Main: 5.8 s (guard-git, allow) to 11.6 s (director-guard). Never past 4 s now.
        self.config({"director_guard": {"enforce_from": PAST, "budget": 0}, "prod_guard": {"enforce_from": PAST}})
        start = {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"}
        self.hook("director-guard.py", start)
        cmd = "".join("cat <<EOF%d\nx\nEOF%d\n" % (i, i) for i in range(2000)) + "cat .env"
        for name in ("guard-git.py", "prod-guard.py", "director-guard.py"):
            with self.subTest(hook=name):
                p, took = self.hook(name, bash(cmd, self.home))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertLess(took, LIMIT)
                objs = objects(p.stdout)
                if name == "guard-git.py" and not objs:
                    continue  # a fast machine: guard-git allows this line, as on main
                self.assertEqual(len(objs), 1, p.stdout)
                self.assertEqual(objs[0]["hookSpecificOutput"]["permissionDecision"], "deny")


# ---------------------------------------------------------------- real inputs


class RealInputs(Base):
    def test_prod_guard_slow_glob(self):
        # Two symlinks to "." make `d/*/*/…/q*` list 2^20 directories (minutes on
        # main). secret_path() globs `cat` words; `cat .env` follows on the line.
        d = os.path.join(self.home, "d")
        os.makedirs(d)
        os.symlink(".", os.path.join(d, "a"))
        os.symlink(".", os.path.join(d, "b"))
        pattern = d + "/*" * 20 + "/q*"
        self.config({"prod_guard": {"enforce_from": PAST}})
        p, took = self.hook("prod-guard.py", bash("cat " + pattern + "; cat .env", self.home))
        self.assertDeadline(p, took, "prod-guard")

    def test_prod_guard_backtracking_regex(self):
        # No regex in prod-guard on main backtracks badly on a short word, so the
        # pattern is injected at a real call site: SECRET_FILE.search(word) in
        # secret_path(), one C-level call that never returns in time.
        self.config({"prod_guard": {"enforce_from": PAST}})
        p, took = self.hook("prod-guard.py", bash("cat " + "a" * 40 + "b; cat .env", self.home),
                            slow="SECRET_FILE", mode="pattern", arg=CATASTROPHIC)
        self.assertDeadline(p, took, "prod-guard")

    def test_guard_git_fifo_head(self):
        # `git push` resolves the current branch; git blocks opening a FIFO at
        # .git/HEAD and current_branch() waits its 5 s subprocess timeout.
        repo = os.path.join(self.home, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True)
        os.remove(os.path.join(repo, ".git", "HEAD"))
        os.mkfifo(os.path.join(repo, ".git", "HEAD"))
        env = dict(self.env)
        del env["AGENT_FRAMEWORK_OBSERVE_LOG"]  # the event goes to $HOME/.claude
        p, took = self.hook("guard-git.py", bash("git add -A; git push", repo), env=env)
        self.assertDeadline(p, took, "guard-git", log=self.log)

    def test_ask_guard_fifo_transcript(self):
        payload = Guards.stop(self, PAST)
        os.remove(payload["transcript_path"])
        os.mkfifo(payload["transcript_path"])
        p, took = self.hook("ask-guard.py", payload)
        self.assertDeadline(p, took, "ask-guard", key="stop")


# ---------------------------------------------------------------- fast paths


class FastPaths(Base):
    def test_fast_allow_each_guard(self):
        self.config({"director_guard": {"enforce_from": PAST}, "prod_guard": {"enforce_from": PAST},
                     "effort_guard": {"enforce_from": PAST}, "ask_guard": {"enforce_from": PAST}})
        cases = [
            ("guard-git.py", bash("git status", self.home)),
            ("prod-guard.py", bash("ls -la", self.home)),
            ("director-guard.py", bash("ls", self.home)),
            ("effort-guard.py", {"tool_name": "Agent", "session_id": "s", "hook_event_name": "PreToolUse",
                                 "tool_input": {"description": "d", "prompt": "Review."}}),
            ("ask-guard.py", {"session_id": "s1", "transcript_path": os.path.join(self.home, "none.jsonl"),
                              "hook_event_name": "Stop"}),
        ]
        for name, payload in cases:
            with self.subTest(hook=name):
                p, took = self.hook(name, payload)
                self.assertFastAllow(p, took)

    def test_fast_deny_unchanged(self):
        self.config({"prod_guard": {"enforce_from": PAST}})
        for name, cmd, text in (("guard-git.py", "git add -A", "add files by name"),
                                ("prod-guard.py", "cat .env", "Never tier")):
            with self.subTest(hook=name):
                p, took = self.hook(name, bash(cmd, self.home))
                objs = objects(p.stdout)
                self.assertEqual(len(objs), 1)
                self.assertIn(text, objs[0]["hookSpecificOutput"]["permissionDecisionReason"])
                self.assertNotIn(REASON, p.stdout)
                self.assertLess(took, 2.0)
        self.assertEqual([e for e in self.events() if e.get("event") == "deadline"], [])


if __name__ == "__main__":
    unittest.main()
