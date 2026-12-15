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
CATASTROPHIC = r"(a+)+$"  # exponential backtracking on "a"*40 + "b": one long C call

# Loads a hook as a module, swaps one name on its decision path for a slow
# version, then runs it the way its `__main__` block does.
RUNNER = textwrap.dedent(r"""
    import importlib.util, re, sys, time
    path, name, mode = sys.argv[1:4]
    spec = importlib.util.spec_from_file_location("hook_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if mode == "pattern":  # a real call site meets a backtracking regex
        setattr(mod, name, re.compile(sys.argv[4]))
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

    def assertDeadline(self, p, took, hook, key="pre", log=None):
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
        self.assertIn(hook + ": " + REASON, reason)
        self.assertLess(took, LIMIT)
        ev = [e for e in self.events(log) if e.get("event") == "deadline"]
        self.assertEqual(len(ev), 1, self.events(log))
        self.assertEqual(ev[0]["hook"], hook)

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

    def script(self, body, payload=None):
        code = "import sys; sys.path.insert(0, %r)\nimport deadline, json, re, time, subprocess\n" % LIB
        code += "deadline.start('t')\n" + textwrap.dedent(body)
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

    def test_deadline_crash_keeps_today_s_behaviour(self):
        p, _ = self.script("raise RuntimeError('boom')\n")
        self.assertEqual(p.stdout, "")
        self.assertEqual(p.returncode, 1)
        self.assertIn("boom", p.stderr)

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

    def test_director_guard_other_events_only_log(self):
        self.config({"director_guard": {"enforce_from": PAST}})
        p, took = self.hook("director-guard.py", {"session_id": "d1", "hook_event_name": "UserPromptSubmit",
                                                  "prompt": "/direct x"}, slow="on_prompt")
        self.assertEqual(p.stdout, "")
        self.assertLess(took, LIMIT)
        self.assertEqual([e["effect"] for e in self.events() if e["event"] == "deadline"], ["observe"])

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
