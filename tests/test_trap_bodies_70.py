"""#70: commands inside a `trap` body are checked, each body as its own line.

The body is parsed and judged in isolation (findings only). It never changes
the surrounding line: cwd, pipes, redirects, secret-file taint, command order.
A body that cannot be known before it runs fails closed.
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))

import shellparse  # noqa: E402
import test_guards as tg  # noqa: E402
import test_pysafe_hardening as tph  # noqa: E402

PROD = "kubectl --context gke_x_prodcluster delete pod p"
NO_FALSE_DENY = [
    "trap - EXIT", "trap -p", "trap -p EXIT", "trap -l", "trap -P", "trap '' INT", "trap EXIT", "trap 2",
    "trap 2 3", "trap", "trap -- 'rm -f \"$tmp\"' EXIT", "trap 'rm -f \"$tmp\"' EXIT",
    "tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT; echo hi > \"$tmp\"",
]
DYNAMIC = ["trap \"$CMD\" EXIT", "trap \"$(cat f)\" EXIT", "trap \"`cat f`\" EXIT",
           "trap $'cat .env' EXIT", "trap \"cat $F\" EXIT", "trap 'cat \"' EXIT",
           "trap \"echo '\" EXIT"]


def bodies_of(command):
    _c, _b, bodies, bad = shellparse.all_commands_isolated(command)
    return [[x.argv for x in b] for _t, b in bodies], bad


class ParserTrap(unittest.TestCase):
    def test_body_is_a_separate_list(self):
        cmds, _bad, bodies, trap_bad = shellparse.all_commands_isolated("trap 'cat .env' EXIT; ls")
        self.assertEqual([c.argv for c in cmds], [["trap", "cat .env", "EXIT"], ["ls"]])
        self.assertEqual([[c.argv for c in b] for _t, b in bodies], [[["cat", ".env"]]])
        self.assertEqual(trap_bad, [])

    def test_wrappers_and_nesting(self):
        for cmd in ("builtin trap 'cat .env' EXIT", "command trap 'cat .env' EXIT",
                    "trap -- 'cat .env' EXIT", "trap 'trap \"cat .env\" INT' EXIT",
                    "trap 'sh -c \"cat .env\"' EXIT", "eval \"trap 'cat .env' EXIT\"",
                    "bash -c \"trap 'cat .env' EXIT\"", "F=.env; trap \"cat $F\" EXIT"):
            bodies, bad = bodies_of(cmd)
            self.assertIn(["cat", ".env"], [a for b in bodies for a in b], cmd)
            self.assertEqual(bad, [], cmd)

    def test_signal_only_forms_have_no_body(self):
        for cmd in NO_FALSE_DENY[:-3]:
            self.assertEqual(bodies_of(cmd), ([], []), cmd)

    def test_dynamic_or_unparsable_body(self):
        for cmd in DYNAMIC:
            _bodies, bad = bodies_of(cmd)
            self.assertTrue(bad, cmd)

    def test_line_unchanged_by_trap(self):
        # all_commands/walk keep the trap as one ordinary command
        cmds = shellparse.all_commands("trap 'cd /x; cat .env' EXIT | tee out > log; cat s")
        self.assertEqual([c.argv for c in cmds], [["trap", "cd /x; cat .env", "EXIT"], ["tee", "out"], ["cat", "s"]])
        self.assertEqual(cmds[0].pipe_next, [cmds[1]])
        self.assertTrue(cmds[1].piped_in)
        self.assertEqual(cmds[1].redirects, [(">", "", "log")])
        self.assertEqual(cmds[0].redirects, [])

    def test_wrapper_redirect_stays_on_last_inner_command(self):
        cmds = shellparse.walk("sh -c \"echo hi; trap 'rm -f x' EXIT\" > out")
        self.assertEqual([c.argv for c in cmds], [["echo", "hi"], ["trap", "rm -f x", "EXIT"]])
        self.assertEqual(cmds[-1].redirects, [(">", "", "out")])
        cmds = shellparse.walk("sh -c \"trap 'rm -f x' EXIT; cat s\" | sh")
        self.assertEqual([c.argv for c in cmds], [["trap", "rm -f x", "EXIT"], ["cat", "s"], ["sh"]])
        self.assertEqual(cmds[1].pipe_next, [cmds[2]])
        self.assertEqual(cmds[0].pipe_next, [])


class PerfTrap(unittest.TestCase):
    LIMIT = 2.0

    def timed(self, fn, *a):
        t = time.time()
        out = fn(*a)
        self.assertLess(time.time() - t, self.LIMIT)
        return out

    def lines(self):
        nested = "cat .env"
        for _ in range(shellparse.MAX_DEPTH + 2):
            nested = "trap " + shlex.quote(nested) + " EXIT"
        return {
            "sequential": "; ".join("trap 'rm -f /tmp/f%d' EXIT" % i for i in range(2000)),
            "nested": nested,
            "big_body": "trap '" + "; ".join("echo %d" % i for i in range(3000)) + "' EXIT",
            "many_short": "; ".join("trap 'trap \"true\" INT; true' EXIT" for _ in range(150)),
        }

    def test_parser_bounded_and_fails_closed_over_budget(self):
        lines = self.lines()
        for name, line in lines.items():
            _c, _b, bodies, bad = self.timed(shellparse.all_commands_isolated, line)
            if name == "big_body":
                self.assertEqual(bad, [])
                self.assertEqual(len(bodies[0][1]), 3000)
            else:
                self.assertTrue(bad, name)  # over the body budget or depth cap: fail closed

    def test_hooks_bounded(self):
        base = tg.R3Base("run")
        base.setUp()
        try:
            for name, line in self.lines().items():
                for hook in ("prod-guard.py", "guard-git.py", "director-guard.py"):
                    t = time.time()
                    out = base.sh(line, hook=hook)
                    self.assertLess(time.time() - t, 3.0, (name, hook))
                    if hook != "director-guard.py" and name != "big_body":
                        base.assertDeny(out, (name, hook))
        finally:
            base.tearDown()


class ProdGuardTrap(tg.R3Base):
    def test_trap_bodies_denied(self):
        self.denied([PROD], word="prod")  # the plain form, for parity
        self.denied(["trap '%s' EXIT" % PROD, "builtin trap '%s' EXIT" % PROD,
                     "command trap -- '%s' EXIT" % PROD, "trap 'trap \"%s\" INT' EXIT" % PROD,
                     "trap 'true' EXIT; trap '%s' ERR; echo ok" % PROD], word="prod")
        self.denied(["trap 'cat .env' EXIT", "builtin trap 'cat .env' EXIT",
                     "trap 'trap \"cat .env\" INT' EXIT", "trap 'sh -c \"cat .env\"' EXIT"], word="secret")

    def test_dynamic_body_fails_closed(self):
        self.denied(DYNAMIC)

    def test_no_false_deny(self):
        self.allowed(NO_FALSE_DENY)

    def test_pipe_after_leading_trap_kept(self):
        line = "echo x | kubectl --context gke_x_prodcluster apply -f -"
        self.assertDeny(self.sh(line), line)
        self.assertDeny(self.sh("trap 'true' EXIT; " + line), line)
        self.denied(["sh -c 'trap : EXIT; cat .env' | sh", "sh -c 'trap : EXIT; cat .env' | cat"])

    def test_body_does_not_clear_taint(self):
        self.denied(["cp .env s; trap 'rm -f s' EXIT; cat s", "cp .env s; trap 'echo > s' EXIT; cat s"])


class ProdGuardTrapInProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg = tg.load_hook("prod-guard")

    def test_taint_untouched_by_body(self):
        pg = self.pg
        cfg = {"prod_patterns": ["^gke_x_prodcluster$"]}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = os.path.realpath(tmp.name)
        with open(os.path.join(d, ".env"), "w") as f:
            f.write("K=v\n")
        t = pg.Taint([os.path.join(d, "s")])
        t.changed = False
        before = dict(t.d)
        found = pg.evaluate("trap 'cat .env > o; cp .env p; cat .env; rm -f s' EXIT; true", cfg, d, t)
        self.assertEqual(t.d, before)
        self.assertFalse(t.changed)
        self.assertIn("secret", [k for k, _r in found])  # the body's own secret read is judged

    def test_cd_in_body_does_not_move_cwd_and_globals_restored(self):
        pg = self.pg
        seen = []
        orig = pg.prod_reason

        def spy(c, cfg, cwd, *a, **k):
            seen.append((c.argv[0], cwd))
            return orig(c, cfg, cwd, *a, **k)

        pg.prod_reason = spy
        try:
            pg.evaluate("trap 'cd /elsewhere; ls' EXIT; ls", {}, "/start")
        finally:
            pg.prod_reason = orig
        self.assertEqual(seen, [("trap", "/start"), ("ls", "/start"), ("ls", "/elsewhere")])
        pg.evaluate("ls", {}, "/a")
        self.assertEqual(pg._EVAL_COMMAND, "ls")
        pg.evaluate("trap 'cd /b; ls' EXIT; ls", {}, "/a")
        self.assertEqual(pg._EVAL_COMMAND, "trap 'cd /b; ls' EXIT; ls")
        self.assertEqual(pg._EVAL_CWD, "/a")


class GuardGitTrap(tg.R3Base):
    hook = "guard-git.py"

    def test_force_push_parity(self):
        plain = self.sh("git push --force origin main")
        self.assertIsNotNone(plain)
        for cmd in ("trap 'git push --force origin main' EXIT", "command trap 'git push -f origin main' EXIT",
                    "trap 'trap \"git push --force origin main\" INT' EXIT"):
            out = self.sh(cmd)
            self.assertIsNotNone(out, cmd)
            self.assertEqual(out["permissionDecision"], plain["permissionDecision"], cmd)

    def test_dynamic_body_denied(self):
        self.denied(DYNAMIC, word="trap")

    def test_no_false_deny(self):
        self.allowed(NO_FALSE_DENY)

    def test_cd_in_body_does_not_move_cwd(self):
        gg = tg.load_hook("guard-git")
        seen = []
        gg.check_segment = lambda argv, cwd: seen.append((argv[0], cwd))
        gg.evaluate("trap 'cd /elsewhere; git status' EXIT; git status", "/start")
        self.assertEqual(seen, [("trap", "/start"), ("git", "/start"), ("git", "/elsewhere")])


class DirectorTrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dg = tg.load_hook("director-guard")

    def test_body_findings(self):
        hits = self.dg.direct_work("Bash", {"command": "trap 'kubectl -n x delete pod p' EXIT"})
        self.assertIn(("kubectl", "kubectl -n x delete pod p"), hits)
        hits = self.dg.direct_work("Bash", {"command": "trap 'trap \"git push origin x\" INT' EXIT"})
        self.assertEqual([k for k, _w in hits], ["git-write"])

    def test_dynamic_body_is_a_finding(self):
        for cmd in DYNAMIC:
            hits = self.dg.direct_work("Bash", {"command": cmd})
            self.assertIn("unparsable-trap", [k for k, _w in hits], cmd)
            self.assertFalse(self.dg.free_bash(cmd, "/"), cmd)

    def test_no_finding_for_signal_forms(self):
        for cmd in NO_FALSE_DENY:
            self.assertEqual(self.dg.direct_work("Bash", {"command": cmd}), [], cmd)

    def test_cd_in_body_does_not_move_cwd(self):
        dg = tg.load_hook("director-guard")
        seen = []
        dg.free_command = lambda c, cwd, moved=False: seen.append((c.argv[0], cwd)) or True
        dg.free_bash("trap 'cd /elsewhere; ls' EXIT; ls", "/start")
        self.assertEqual(seen, [("trap", "/start"), ("ls", "/start"), ("ls", "/elsewhere")])


DEEP = "echo " + '"$(echo ' * 550 + "true" + ')"' * 550  # round 1, item 1


class Round1(tg.R3Base):
    """PR #79 review round 1: one test per finding (items 1-8)."""

    def test_1_deep_body_keeps_outer_deny(self):
        line = "git add -A; trap " + shlex.quote(DEEP) + " EXIT"
        _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
        self.assertTrue(bad)
        for hook in ("guard-git.py", "prod-guard.py"):
            t = time.time()
            out = self.sh(line, hook=hook)
            self.assertLess(time.time() - t, 5.0, hook)
            self.assertDeny(out, hook)

    def test_1_deep_body_director_still_counts(self):
        dg = tg.load_hook("director-guard")
        line = "kubectl version; trap " + shlex.quote(DEEP) + " EXIT"
        self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": line})])
        self.assertFalse(dg.free_bash(line, "/"))
        self.write_config({"director_guard": {"enforce_from": tg.PAST, "budget": 0}})
        self.run_hook({"session_id": "d1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"},
                      hook="director-guard.py")
        t = time.time()
        out = self.run_hook({"session_id": "d1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                             "tool_input": {"command": line}, "cwd": "/repo"}, hook="director-guard.py")
        self.assertLess(time.time() - t, 5.0)
        self.assertDeny(out, line)

    def test_2_linear_snapshots_and_utf8_cap(self):
        line = "".join("v%d=1;trap true EXIT;" % i for i in range(1000))
        cmds = shellparse.walk(line)
        self.assertEqual(sum(len(c.trap_vars or {}) for c in cmds), 0)  # no per-trap copy of the map
        t = time.time()
        _c, _b, bodies, bad = shellparse.all_commands_isolated(line)
        self.assertLess(time.time() - t, 2.0)
        self.assertTrue(bad)  # 1000 bodies: over the body budget, fail closed
        _c, _b, _bodies, bad = shellparse.all_commands_isolated("trap '%s' EXIT" % ("€" * 22000))
        self.assertTrue(bad)  # 66 KB of UTF-8 > 64 KiB

    def test_3_body_local_assignment(self):
        self.denied(["F=.env; cat $F", "F=public; trap 'F=.env; cat $F' EXIT"], word="secret")

    def test_4_trap_through_a_variable(self):
        self.denied(["T=trap; $T \"$(cat f)\" EXIT", "T=trap; $T $'cat .env' EXIT",
                     "T=trap; \"$T\" \"$(cat f)\" EXIT"])
        self.denied(["T=trap; $T \"$(cat f)\" EXIT"], hook="guard-git.py")

    def test_5_empty_unquoted_word_dropped(self):
        self.denied(["X=; trap $X 'cat .env' EXIT", "X=''; trap $X 'cat .env' EXIT"], word="secret")
        self.denied(["X=; trap $X '%s' EXIT" % PROD], word="prod")
        self.assertIsNotNone(self.sh("X=; trap $X 'git push --force origin main' EXIT", hook="guard-git.py"))
        self.allowed(["X=; trap \"$X\" INT", "trap '' INT"])

    def test_6_zsh_dash_body(self):
        self.denied(["trap '-x; cat .env' EXIT"], word="secret")
        self.denied(["trap '-:; %s' EXIT" % PROD], word="prod")
        self.allowed(["trap -lp", "trap -p EXIT"])

    def test_7_late_assignment(self):
        self.denied(["trap 'eval $X' EXIT; X='cat .env'", "trap '$X' EXIT; X='cat .env'",
                     "trap 'cat $F' EXIT; F=.env"])
        self.denied(["trap 'cat $F' EXIT; F=.env"], word="secret")
        self.denied(["trap '$X' EXIT", "trap 'eval $X' EXIT", "trap 'source $X' EXIT"])  # unknown command
        self.allowed(["trap 'rm -f \"$tmp\"' EXIT", "tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT; tmp=/tmp/y"])

    def test_8_body_judged_from_final_cwd_too(self):
        gg = tg.load_hook("guard-git")
        seen = []
        gg.check_segment = lambda argv, cwd: seen.append((argv[0], cwd))
        gg.evaluate("cd /b && trap 'git status' EXIT", "/a")
        self.assertEqual(seen, [("trap", "/b"), ("git", "/a"), ("git", "/b")])
        dg = tg.load_hook("director-guard")
        seen = []
        dg.free_command = lambda c, cwd, moved=False: seen.append((c.argv[0], cwd)) or True
        dg.free_bash("cd /b && trap 'ls' EXIT", "/a")
        self.assertEqual(seen, [("trap", "/b"), ("ls", "/a"), ("ls", "/b")])
        pg = tg.load_hook("prod-guard")
        seen, orig = [], pg.prod_reason
        pg.prod_reason = lambda c, cfg, cwd, *a, **k: seen.append((c.argv[0], cwd)) or orig(c, cfg, cwd, *a, **k)
        pg.evaluate("cd /b && trap 'ls' EXIT", {}, "/a")
        self.assertEqual(seen, [("trap", "/b"), ("ls", "/a"), ("ls", "/b")])


DRIVER = r"""
import io, json, sys
from importlib import util
spec = util.spec_from_file_location("prod_guard", sys.argv[1])
pg = util.module_from_spec(spec)
spec.loader.exec_module(pg)
cases, cwd, out = json.load(open(sys.argv[2])), sys.argv[3], {}
for session, cmd in cases:
    sys.stdin = io.StringIO(json.dumps({"session_id": session, "hook_event_name": "PreToolUse",
                                        "tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": cwd}))
    buf, sys.stdout = io.StringIO(), io.StringIO()
    pg.main()
    text, sys.stdout = sys.stdout.getvalue(), sys.__stdout__
    out[session + ":" + cmd] = '"deny"' in text
print(json.dumps(out))
"""


class NeverLooserThanMain(tph.MainDenyTable):
    """Every main deny still denies when wrapped in harmless traps."""

    test_every_main_deny_still_denies = None  # runs in test_pysafe_hardening
    # PR #79 review round 1 repros: all deny on this branch (prod-guard).
    ROUND1 = ["git add -A; trap " + shlex.quote(DEEP) + " EXIT", "kubectl version; trap " + shlex.quote(DEEP) + " EXIT",
              "".join("v%d=1;trap true EXIT;" % i for i in range(1000)), "trap '%s' EXIT" % ("\u20ac" * 22000),
              "F=public; trap 'F=.env; cat $F' EXIT", "T=trap; $T \"$(cat f)\" EXIT", "T=trap; $T $'cat .env' EXIT",
              "T=trap; \"$T\" \"$(cat f)\" EXIT", "X=; trap $X 'cat .env' EXIT", "X=''; trap $X 'cat .env' EXIT",
              "X=; trap $X '%s' EXIT" % PROD, "trap '-x; cat .env' EXIT", "trap '-:; %s' EXIT" % PROD,
              "trap 'eval $X' EXIT; X='cat .env'", "trap '$X' EXIT; X='cat .env'", "trap 'cat $F' EXIT; F=.env",
              "cd {HOME}/.claude && trap 'rm -rf hooks' EXIT"]

    def test_main_denies_with_traps(self):
        with open(os.path.join(HERE, "main_deny_cases.json")) as f:
            cases = [c.replace("{HOME}", self.dir) for c in json.load(f) + self.ROUND1]
        wrapped = ["trap 'true' EXIT\n%s\ntrap - EXIT" % c for c in cases]
        path = os.path.join(self.dir, "cases.json")
        with open(path, "w") as f:
            json.dump([["plain", c] for c in cases] + [["wrapped", c] for c in wrapped], f)
        drv = os.path.join(self.dir, "driver.py")
        with open(drv, "w") as f:
            f.write(DRIVER)
        env = dict(os.environ, AGENT_FRAMEWORK_CONFIG=self.config, AGENT_FRAMEWORK_OBSERVE_LOG=self.observe,
                   AGENT_FRAMEWORK_INBOX=self.inbox, AGENT_FRAMEWORK_STATE=self.state, HOME=self.home,
                   KUBECONFIG=os.path.join(self.dir, "no-kubeconfig"))
        r = subprocess.run([sys.executable, "-I", drv, os.path.join(tg.HOOKS, "prod-guard.py"), path, self.dir],
                           capture_output=True, text=True, env=env, timeout=300, check=False)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        res = json.loads(r.stdout.strip().splitlines()[-1])
        looser = [c for c, w in zip(cases, wrapped) if res["plain:" + c] and not res["wrapped:" + w]]
        self.assertEqual(looser, [])
        self.assertEqual([c for c in self.ROUND1 if not res["plain:" + c.replace("{HOME}", self.dir)]], [])
        self.assertGreater(sum(res["plain:" + c] for c in cases), 300)


if __name__ == "__main__":
    unittest.main()
