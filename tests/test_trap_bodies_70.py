"""#70: commands inside a `trap` body are checked, each body as its own line.

Option (b): a body is judged by parsing alone. Each body command must be in
shellparse's static table (`:`, true, false, exit, return, plain echo/printf,
kill/wait of a pid, rm of a temp path, a nested trap); anything else denies.
No hook check runs on a body (no glob, file access or subprocess), so a body
can never push a hook past its timeout. The body never changes the
surrounding line: cwd, pipes, redirects, secret-file taint, command order.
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
    "trap 2 3", "trap", "tmp=/tmp/x; trap -- 'rm -f \"$tmp\"' EXIT", "trap 'rm -f /tmp/x' EXIT",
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
            "many_short": "; ".join("trap 'trap \"true %d\" INT; true' EXIT" % i for i in range(150)),
        }

    def test_parser_bounded_and_fails_closed_over_budget(self):
        lines = self.lines()
        for name, line in lines.items():
            _c, _b, bodies, bad = self.timed(shellparse.all_commands_isolated, line)
            # over the body budget, the depth cap or (round 4, big_body) the
            # command cap of shellparse.TRAP_MAX_BODY_COMMANDS: fail closed
            self.assertTrue(bad, name)

    def test_hooks_bounded(self):
        base = tg.R3Base("run")
        base.setUp()
        try:
            for name, line in self.lines().items():
                for hook in ("prod-guard.py", "guard-git.py", "director-guard.py"):
                    t = time.time()
                    out = base.sh(line, hook=hook)
                    self.assertLess(time.time() - t, 3.0, (name, hook))
                    if hook != "director-guard.py":
                        base.assertDeny(out, (name, hook))
        finally:
            base.tearDown()


class ProdGuardTrap(tg.R3Base):
    def test_trap_bodies_denied(self):
        self.denied([PROD], word="prod")  # the plain form, for parity
        # option (b): a body command outside the static table is a `trap` finding
        self.denied(["trap '%s' EXIT" % PROD, "builtin trap '%s' EXIT" % PROD,
                     "command trap -- '%s' EXIT" % PROD, "trap 'trap \"%s\" INT' EXIT" % PROD,
                     "trap 'true' EXIT; trap '%s' ERR; echo ok" % PROD], word="trap body")
        self.denied(["trap 'cat .env' EXIT", "builtin trap 'cat .env' EXIT",
                     "trap 'trap \"cat .env\" INT' EXIT", "trap 'sh -c \"cat .env\"' EXIT"], word="trap body")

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
        self.assertIn("trap", [k for k, _r in found])  # option (b): the body is denied, statically

    def test_body_never_reaches_the_per_command_checks(self):
        pg = self.pg
        seen = []
        orig = pg.prod_reason

        def spy(c, cfg, cwd, *a, **k):
            seen.append((c.argv[0], cwd))
            return orig(c, cfg, cwd, *a, **k)

        pg.prod_reason = spy
        try:
            found = pg.evaluate("trap 'cd /elsewhere; ls' EXIT; ls", {}, "/start")
        finally:
            pg.prod_reason = orig
        self.assertEqual(seen, [("trap", "/start"), ("ls", "/start")])  # the line only
        self.assertIn("trap", [k for k, _r in found])  # cd, ls: outside the static table
        pg.evaluate("trap 'cd /b; ls' EXIT; ls", {}, "/a")
        self.assertEqual(pg._EVAL_COMMAND, "trap 'cd /b; ls' EXIT; ls")
        self.assertEqual(pg._EVAL_CWD, "/a")


class GuardGitTrap(tg.R3Base):
    hook = "guard-git.py"

    def test_force_push_denied(self):
        plain = self.sh("git push --force origin main")
        self.assertIsNotNone(plain)
        for cmd in ("trap 'git push --force origin main' EXIT", "command trap 'git push -f origin main' EXIT",
                    "trap 'trap \"git push --force origin main\" INT' EXIT"):
            self.assertDeny(self.sh(cmd), cmd)  # option (b): at least as strict as the plain form

    def test_dynamic_body_denied(self):
        self.denied(DYNAMIC, word="trap")

    def test_no_false_deny(self):
        self.allowed(NO_FALSE_DENY)

    def test_body_never_reaches_check_segment(self):
        gg = tg.load_hook("guard-git")
        seen = []
        gg.check_segment = lambda argv, cwd: seen.append((argv[0], cwd))
        v = gg.evaluate("trap 'cd /elsewhere; git status' EXIT; git status", "/start")
        self.assertEqual(seen, [("trap", "/start"), ("git", "/start")])  # the line only
        self.assertEqual(v, ("deny", gg.UNPARSABLE_TRAP_MSG))


class DirectorTrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dg = tg.load_hook("director-guard")

    def test_body_findings(self):
        hits = self.dg.direct_work("Bash", {"command": "trap 'kubectl -n x delete pod p' EXIT"})
        self.assertIn(("kubectl", "kubectl -n x delete pod p"), hits)
        hits = self.dg.direct_work("Bash", {"command": "trap 'trap \"git push origin x\" INT' EXIT"})
        self.assertEqual([k for k, _w in hits], ["git-write", "unparsable-trap"])

    def test_dynamic_body_is_a_finding(self):
        for cmd in DYNAMIC:
            hits = self.dg.direct_work("Bash", {"command": cmd})
            self.assertIn("unparsable-trap", [k for k, _w in hits], cmd)
            self.assertFalse(self.dg.free_bash(cmd, "/"), cmd)

    def test_no_finding_for_signal_forms(self):
        for cmd in NO_FALSE_DENY:
            self.assertEqual(self.dg.direct_work("Bash", {"command": cmd}), [], cmd)

    def test_trap_line_is_never_free(self):
        dg = tg.load_hook("director-guard")
        for line in ["trap 'cd /elsewhere; ls' EXIT; ls"] + NO_FALSE_DENY[:3]:
            self.assertFalse(dg.free_bash(line, "/start"), line)  # `trap` is not bookkeeping (as on main)
        hits = dg.direct_work("Bash", {"command": "trap 'cd /elsewhere; ls' EXIT; ls"})
        self.assertIn(("unparsable-trap", "trap body command not allowed: cd /elsewhere"), hits)  # outside the static table: own work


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
        self.assertEqual((len(bodies), bad), (1, []))  # round 2: the same body is judged once
        line = "".join("v%d=1;trap 'true %d' EXIT;" % (i, i) for i in range(1000))
        _c, _b, bodies, bad = shellparse.all_commands_isolated(line)
        self.assertTrue(bad)  # 1000 distinct bodies: over the body budget, fail closed
        _c, _b, _bodies, bad = shellparse.all_commands_isolated("trap '%s' EXIT" % ("€" * 22000))
        self.assertTrue(bad)  # 66 KB of UTF-8 > 64 KiB

    def test_3_body_local_assignment(self):
        self.denied(["F=.env; cat $F"], word="secret")
        self.denied(["F=public; trap 'F=.env; cat $F' EXIT"], word="trap body")

    def test_4_trap_through_a_variable(self):
        self.denied(["T=trap; $T \"$(cat f)\" EXIT", "T=trap; $T $'cat .env' EXIT",
                     "T=trap; \"$T\" \"$(cat f)\" EXIT"])
        self.denied(["T=trap; $T \"$(cat f)\" EXIT"], hook="guard-git.py")

    def test_5_empty_unquoted_word_dropped(self):
        # round 2: an unquoted $X in a trap operand fails closed
        self.denied(["X=; trap $X 'cat .env' EXIT", "X=''; trap $X 'cat .env' EXIT", "X=; trap $X '%s' EXIT" % PROD])
        self.assertIsNotNone(self.sh("X=; trap $X 'git push --force origin main' EXIT", hook="guard-git.py"))
        self.allowed(["X=; trap \"$X\" INT", "trap '' INT"])

    def test_6_zsh_dash_body(self):
        self.denied(["trap '-x; cat .env' EXIT", "trap '-:; %s' EXIT" % PROD], word="trap body")
        self.allowed(["trap -lp", "trap -p EXIT"])

    def test_7_late_assignment(self):
        self.denied(["trap 'eval $X' EXIT; X='cat .env'", "trap '$X' EXIT; X='cat .env'",
                     "trap 'cat $F' EXIT; F=.env"])
        self.denied(["trap '$X' EXIT", "trap 'eval $X' EXIT", "trap 'source $X' EXIT"])  # unknown command
        self.allowed(["tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT"])
        self.denied(["trap 'rm -f \"$tmp\"' EXIT"])  # round b2: no value on the line
        # round 2: reassigned after the trap: its value when the trap runs is not guessed
        self.denied(["tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT; tmp=/tmp/y"])

    def test_8_body_verdict_independent_of_cwd(self):
        # option (b): a body's verdict never depends on the directory (only
        # absolute temp paths pass), so no `cd` of the line can change it
        gg = tg.load_hook("guard-git")
        for line in ("cd /b && trap 'git status' EXIT", "cd /b && trap 'rm -rf hooks' EXIT",
                     "false && cd /b; trap 'rm -f x' EXIT"):
            self.assertEqual(gg.evaluate(line, "/a"), ("deny", gg.UNPARSABLE_TRAP_MSG), line)
        self.assertIsNone(gg.evaluate("cd /b && trap 'rm -f /tmp/x' EXIT", "/a"))
        self.denied(["cd /b && trap 'ls' EXIT", "cd {}/.claude && trap 'rm -rf hooks' EXIT".format(self.home)],
                    word="trap body")


SURROGATE = "\ud800"  # a lone surrogate: str.encode("utf-8") raises (round 2, item a)
CHAIN = 1000
# round 2, item b: guard-git ran current_branch per push x body x cwd (5 s timeout = allow)
SLOW = "git add -A; cd /tmp; F=x;" + "trap 'echo $F;git push;git push;git push;' EXIT;" * 66 + "F=y"
SLOW_DISTINCT = "git add -A; cd /tmp; " + "".join(
    "trap 'echo %d;git push;git push;git push;' EXIT;" % i for i in range(66))
LATE = ["trap 'cat $F' EXIT; exit; F=.env", "trap 'cat $F' EXIT; false || F=.env",
        "trap 'cat $F' EXIT; eval 'F=.env'", "X='F=.env'; trap 'cat $F' EXIT; eval \"$X\"",
        "N=F; trap 'cat $F' EXIT; read $N", "trap 'cat $F' EXIT; read F", "trap 'cat $F' EXIT; printf -v F .env",
        "trap 'cat $F' EXIT; for F in .env; do :; done", "trap 'cat $F' EXIT; ((F=1))",
        "trap 'cat $F' EXIT; declare F=.env", "F=.env; false && F=public; trap 'cat $F' EXIT",
        "trap 'cat $F' EXIT; source ./x", "trap 'cat $1' EXIT; set -- .env", "N=F; trap 'cat ${!N}' EXIT",
        "trap 'rm -rf $PWD/x' EXIT; cd /", "trap 'trap \"cat $F\" INT' EXIT"]
BARE = ["trap 'cat .env'${IFS}EXIT", "trap 'cat .env' {EXIT,INT}", "trap 'cat .env' EXI?",
        "trap 'cat .env' $SIG", "T=trap; $T 'echo hi' EXIT", "trap 'cat .env'$(echo) EXIT"]


class Round2(tg.R3Base):
    """PR #79 review round 2: fail closed instead of guessing the line's state."""

    def test_r2_1_exception_in_trap_pass_denies(self):
        line = "git add -A; trap 'echo %s' EXIT" % SURROGATE
        _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
        self.assertTrue(bad)
        # the error stays on that body: the other bodies are still judged
        bodies, bad = bodies_of("trap 'echo %s' EXIT; trap 'cat .env' INT" % SURROGATE)
        self.assertTrue(bad)
        self.assertIn(["cat", ".env"], [a for b in bodies for a in b])
        out = self.sh(line, hook="guard-git.py")
        self.assertDeny(out, "guard-git surrogate")
        self.assertIn("git add", out["permissionDecisionReason"])  # the outer decision is kept
        self.denied(["cat .env; trap 'echo %s' EXIT" % SURROGATE, "trap 'echo %s; cat .env' EXIT" % SURROGATE])
        dg = tg.load_hook("director-guard")
        self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": line})])
        self.assertFalse(dg.free_bash(line, "/"))

    def test_r2_1_any_error_fails_closed(self):
        orig_bodies, orig_static = shellparse.trap_bodies, shellparse.trap_static

        def boom(*_a, **_k):
            raise KeyError("x")

        try:
            shellparse.trap_bodies = boom
            cmds, _b, bodies, bad = shellparse.all_commands_isolated("git status; trap 'ls' EXIT")
            self.assertEqual(([c.argv[0] for c in cmds], bodies, bad), (["git", "trap"], [], ["unparsable-trap"]))
        finally:
            shellparse.trap_bodies = orig_bodies
        gg, dg, pg = tg.load_hook("guard-git"), tg.load_hook("director-guard"), tg.load_hook("prod-guard")
        mods = list({id(m): m for m in (shellparse, gg.shellparse, dg.shellparse, pg.shellparse)}.values())
        for name, orig in (("trap_static", orig_static), ("trap_static_ok", shellparse.trap_static_ok),
                           ("trap_bodies", orig_bodies)):
            try:
                for mod in mods:
                    setattr(mod, name, boom)
                line = "trap 'rm -f /tmp/x' EXIT"  # allowed without the fault
                v = gg.evaluate(line, "/a")
                self.assertEqual(v, ("deny", gg.UNPARSABLE_TRAP_MSG), name)
                self.assertFalse(dg.free_bash(line, "/a"), name)
                if name != "trap_static":  # director-guard asks trap_static_ok per command
                    self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": line})], name)
                # round 3: an enforced `trap` finding (was a ParseError for main())
                self.assertIn("trap", [k for k, _r in pg.evaluate(line, {}, "/a")], name)
            finally:
                for mod in mods:
                    setattr(mod, name, orig)

    def test_r2_2_bounded_and_no_branch_lookup(self):
        for line in (SLOW, SLOW_DISTINCT):
            t = time.time()
            out = self.sh(line, hook="guard-git.py")
            self.assertLess(time.time() - t, 3.0, line[:40])
            self.assertDeny(out, line[:40])
        gg = tg.load_hook("guard-git")
        calls = []
        orig = gg.current_branch
        gg.current_branch = lambda cwd: calls.append(cwd) or orig(cwd)
        v = gg.evaluate(SLOW_DISTINCT.replace("git add -A; ", ""), self.dir)
        self.assertEqual((v, calls), (("deny", gg.UNPARSABLE_TRAP_MSG), []))  # option (b): no lookup at all

    def test_r2_2_bodies_outside_the_table_deny(self):
        gg, pg = tg.load_hook("guard-git"), tg.load_hook("prod-guard")
        line = "trap 'git status' EXIT; trap 'git log' INT"  # round 4 allowed these after a git lookup
        self.assertEqual(gg.evaluate(line, "/a"), ("deny", gg.UNPARSABLE_TRAP_MSG))
        self.assertIn("trap", [k for k, _r in pg.evaluate(line, {}, "/a")])
        many_cd = "".join("cd /d%d; " % i for i in range(16)) + "trap 'ls' EXIT"
        self.denied([many_cd])

    def test_r2_3_variable_chain_linear(self):
        sizes = {}
        for n in (CHAIN, 2 * CHAIN):
            line = "".join("v%d=$v%d;" % (i, i + 1) for i in range(n)) + "trap 'echo $v0' EXIT;" * n
            t = time.time()
            cmds, _b, bodies, bad = shellparse.all_commands_isolated(line)
            self.assertLess(time.time() - t, 2.0, n)
            sizes[n] = sum(len(c.trap_vars or {}) for c in cmds)
            self.assertLessEqual(sizes[n], 2 * n)  # a few names per trap, not the chain
            self.assertEqual((len(bodies), bad), (2, []))
        self.assertEqual(sizes[2 * CHAIN], 2 * sizes[CHAIN])

    def test_r2_4_bare_operands_fail_closed(self):
        for line in BARE:
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad, line)
        self.denied(BARE)
        self.denied(BARE, hook="guard-git.py", word="trap")

    def test_r2_4_late_values_fail_closed(self):
        for line in LATE:
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad, line)
        self.denied(LATE)
        self.denied(["trap 'git push --force origin $B' EXIT; B=main"], hook="guard-git.py")

    def test_r2_4_every_cd_target(self):
        # round 2 judged each body from every directory; option (b) needs no
        # directory: a relative path in a body is outside the table
        gg, dg = tg.load_hook("guard-git"), tg.load_hook("director-guard")
        for line in ("false && cd /b; trap 'git status' EXIT", "cd /b; cd /nonexistent; trap 'git status' EXIT",
                     "trap 'cd /b' INT; trap 'git status' EXIT", "cd \"$D\"; trap 'ls' EXIT", "cd -; trap 'ls' EXIT",
                     "popd; trap 'ls' EXIT", "cd ~/x*; trap 'ls' EXIT", "cd ~root; trap 'ls' EXIT",
                     "cd \"$D\"; trap 'rm -f x' EXIT", "trap 'cd /b' INT; trap 'rm -f x' EXIT"):
            self.assertEqual(gg.evaluate(line, "/a"), ("deny", gg.UNPARSABLE_TRAP_MSG), line)
            self.assertFalse(dg.free_bash(line, "/a"), line)
        self.denied(["cd \"$D\"; trap 'ls' EXIT", "false && cd /b; trap 'ls' EXIT"])

    def test_r2_5_plain_bodies_still_allowed(self):
        ok = NO_FALSE_DENY + ["tmp=$(mktemp /tmp/x.XXXX); trap 'rc=$?; rm -f \"$tmp\"; exit $rc' EXIT; make",
                              "trap 'kill $!' EXIT", "cd /tmp && trap 'rm -f /tmp/x' EXIT",
                              "trap 'true' EXIT\n" + NO_FALSE_DENY[-1] + "\ntrap - EXIT"]  # per-trap, not first-trap
        self.allowed(ok)
        self.allowed(ok, hook="guard-git.py")
        dg = tg.load_hook("director-guard")
        for line in ok:
            self.assertEqual(dg.direct_work("Bash", {"command": line}), [], line)


# Round 3 (PR #79 review round 2): hard caps before any variable work.
BIG_NAMES = "trap 'echo " + " ".join("$v%d" % i for i in range(3500)) + "' EXIT"  # ~23 KB, 3500 names
# ~144 KB line whose trap fails the late check (F assigned after the trap)
LATE_144K = "trap 'cat $F' EXIT; " + "".join("x%d=1; " % i for i in range(15500)) + "F=.env"
ITEM_A = ["trap 'echo F; cat $F' EXIT; F=.env", "trap 'echo F=x; cat $F' EXIT; F=.env",
          "trap 'F=x cat $F' EXIT; F=.env", "trap 'true && F=x; cat $F' EXIT; F=.env",
          "trap 'F+=x; cat $F' EXIT; F=.env", "trap ': F; cat $F' EXIT; F=.env"]
ITEM_B = ["trap 'cat ${F:-.env}' EXIT", "trap 'cat ${F:=.env}' EXIT", "trap 'cat ${F-.env}' EXIT",
          "a=(.env); trap 'cat ${a[@]}' EXIT", "a=(.env); trap 'cat ${a[0]}' EXIT", "a=(.env); trap 'cat $a' EXIT",
          "trap 'cat $F' EXIT; F[0]=.env", "trap 'cat $F' EXIT; F+=(.env)", "trap 'cat $F' EXIT; echo ${F:=.env}",
          "read -a F < f; trap 'cat $F' EXIT", "trap 'cat $_' EXIT; echo .env",
          "trap 'cat $BASH_REMATCH' EXIT; [[ .env =~ .* ]]", "trap 'cat $F' EXIT; ((F++))",
          "trap 'cat $F' EXIT; declare -n r=F; r=.env"]
ITEM_E = ["tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT; echo tmp", "tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT; ls tmp; echo tmp",
          "tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT; grep -r tmp ."]


class Round3(tg.R3Base):
    """PR #79 review round 2 findings: caps before variable work, linear scan,
    prod-guard finding instead of the fallback, Astra items (a)-(e)."""

    FAST = 0.5

    def timed_sh(self, line, hook):
        t = time.time()
        out = self.sh(line, hook=hook)
        return out, time.time() - t

    def startup(self, hook):
        """The hook's own start-up time on this machine now (a trivial line):
        the decision time is measured above it, so a loaded CI host does not flake."""
        return min(self.timed_sh("true", hook)[1] for _ in range(2))

    def director_deny(self, line):
        self.write_config({"director_guard": {"enforce_from": tg.PAST, "budget": 0}})
        self.run_hook({"session_id": "d3", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"},
                      hook="director-guard.py")
        t = time.time()
        out = self.run_hook({"session_id": "d3", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                             "tool_input": {"command": line}, "cwd": "/repo"}, hook="director-guard.py")
        return out, time.time() - t

    def observed(self):
        try:
            with open(self.observe) as f:
                return [json.loads(x) for x in f if x.strip()]
        except OSError:
            return []

    def test_r3_1_cap_before_variable_work(self):
        calls = []
        orig = (shellparse._Late, shellparse._named_vars)

        def spy(*_a, **_k):
            calls.append(1)
            raise AssertionError("variable work before the cap")

        try:
            shellparse._Late = shellparse._named_vars = spy
            for line in (BIG_NAMES, "git add -A; " + BIG_NAMES, "trap 'echo %s' EXIT" % ("x" * 33000)):
                _c, _b, bodies, bad = shellparse.all_commands_isolated(line)
                self.assertEqual(bodies, [])
                self.assertTrue(bad and "size cap" in bad[0], (line[:40], bad))
        finally:
            shellparse._Late, shellparse._named_vars = orig
        self.assertEqual(calls, [])
        for hook in ("guard-git.py", "prod-guard.py"):
            base = self.startup(hook)
            for line in (BIG_NAMES, "git add -A; " + BIG_NAMES, "cat .env; " + BIG_NAMES):
                out, took = self.timed_sh(line, hook)
                self.assertDeny(out, (hook, line[:30]))
                self.assertLess(took - base, self.FAST, (hook, line[:30], took, base))  # was > 5 s (timeout)
        base = self.director_deny("true")[1]
        out, took = self.director_deny(BIG_NAMES)
        self.assertDeny(out, "director-guard")
        self.assertLess(took - base, self.FAST, (took, base))
        dg = tg.load_hook("director-guard")
        self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": BIG_NAMES})])

    def test_r3_1_line_caps(self):
        def body(i, n):
            return "trap 'echo " + " ".join("$b%d_%d" % (i, j) for j in range(n)) + "' S%d" % i
        under = "; ".join(body(i, 60) for i in range(4))  # 240 names
        over_names = "; ".join(body(i, 60) for i in range(5))  # 300 names > 256
        over_chars = "; ".join("trap '%s' S%d" % (("echo %d; " % i) * 3000, i) for i in range(3))  # 3 x 27 KB
        nested = "trap 'trap \"echo %s\" INT' EXIT" % " ".join("$n%d" % j for j in range(70))
        _c, _b, _bodies, bad = shellparse.all_commands_isolated(under)
        self.assertEqual(bad, [])
        for line in (over_names, over_chars, nested):
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad and "size cap" in bad[0], (line[:40], bad))
        self.denied([over_names, over_chars])

    def test_r3_2_linear_variable_scan(self):
        # 4 bodies x 64 names (under the caps) and ~300 KB of later text
        names = ["$n%d_%d" % (i, j) for i in range(4) for j in range(64)]
        line = "; ".join("trap 'echo %s' S%d" % (" ".join(names[i * 64:(i + 1) * 64]), i) for i in range(4))
        line += "; " + "".join("echo w%d; " % i for i in range(30000))
        shellparse._body_scan.cache_clear()
        cmds, _bad = shellparse.all_commands_partial(line)
        t = time.time()
        bodies, bad = shellparse.trap_bodies(cmds, line)  # the trap pass alone (the walk is main's cost)
        self.assertLess(time.time() - t, 2.0)  # ~0.15 s idle; a per-name scan of the line takes ~7 s
        self.assertEqual((len(bodies), bad), (4, []))
        self.assertLessEqual(shellparse._body_scan.cache_info().misses, 4)  # each body scanned once

    def test_r3_3_prod_guard_trap_failure_is_a_finding(self):
        pg = tg.load_hook("prod-guard")
        self.assertEqual(pg.evaluate("trap 'cat $F' EXIT; F=.env", {}, self.dir),
                         [("trap", "trap body cannot be checked: cat $F")])
        kinds = [k for k, _r in pg.evaluate("cat .env; trap 'cat $F' EXIT; F=x", {}, self.dir)]
        self.assertEqual(sorted(kinds), ["secret", "trap"])  # the line itself is still judged
        base = self.timed_sh(LATE_144K.split("; ", 1)[1], "prod-guard.py")[1]  # the same line, no trap
        out, took = self.timed_sh(LATE_144K, "prod-guard.py")
        self.assertDeny(out, "144 KB")
        self.assertLess(took - base, self.FAST, (took, base))  # the trap adds well under 0.5 s
        kinds = [r.get("kind") for r in self.observed()]
        self.assertNotIn("error", kinds)  # no coarse fallback
        self.assertIn("trap", kinds)

    def test_r3_4a_ownership_only_from_real_assignments(self):
        for line in ITEM_A:
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad, line)
        self.denied(ITEM_A)
        self.denied(["trap 'echo B; git push --force origin $B' EXIT; B=main"], hook="guard-git.py")
        self.allowed(["trap 'f=/tmp/x; rm -f $f' EXIT", "trap 'rc=$?; rm -f /tmp/x; exit $rc' EXIT"])
        # round b3: a body variable named anywhere else on the line (here assigned again): denied outright
        self.denied(["f=/tmp/p; trap 'f=/tmp/x; rm -f $f' EXIT; f=y", "trap 'rc=$?; rm -f /tmp/x; exit $rc' EXIT; rc=1"])

    def test_r3_4b_operator_and_array_forms(self):
        for line in ITEM_B:
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad, line)
        self.denied(ITEM_B)
        self.denied(["trap 'git push --force origin ${B:-main}' EXIT"], hook="guard-git.py")
        self.allowed(["tmp=/tmp/x; trap 'rm -f \"${tmp}\"' EXIT"])

    def test_r3_4c_walk_time_errors_fail_closed(self):
        def boom(*_a, **_k):
            raise KeyError("fault")

        gg, dg, pg = tg.load_hook("guard-git"), tg.load_hook("director-guard"), tg.load_hook("prod-guard")
        mods = list({id(m): m for m in (shellparse, gg.shellparse, dg.shellparse, pg.shellparse)}.values())
        for name in ("_named_vars", "_trap_action", "_trap_cap"):
            orig = getattr(shellparse, name)
            try:
                for mod in mods:
                    setattr(mod, name, boom)
                line = "git status; trap 'ls' EXIT"
                cmds, _b, bodies, bad = shellparse.all_commands_isolated(line)
                self.assertEqual(([c.argv[0] for c in cmds], bodies), (["git", "trap"], []), name)
                self.assertTrue(bad, name)
                self.assertEqual(gg.evaluate("git add -A; trap 'ls' EXIT", "/a")[0], "deny", name)
                self.assertEqual(gg.evaluate(line, "/a"), ("deny", gg.UNPARSABLE_TRAP_MSG), name)
                self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": line})], name)
                self.assertFalse(dg.free_bash(line, "/a"), name)
                self.assertIn("trap", [k for k, _r in pg.evaluate(line, {}, "/a")], name)
            finally:
                for mod in mods:
                    setattr(mod, name, orig)

    def test_r3_4d_director_reports_body_commands(self):
        dg = tg.load_hook("director-guard")
        for line in ("cd \"$D\"; trap 'ls' EXIT", "cd -; trap 'ls' EXIT", "popd; trap 'ls' EXIT",
                     "trap 'ls' EXIT; trap 'pwd' INT"):
            self.assertIn(("unparsable-trap", "trap body command not allowed: ls"), dg.direct_work("Bash", {"command": line}), line)
        self.assertEqual(dg.direct_work("Bash", {"command": "trap 'rm -f /tmp/x' EXIT; trap 'kill $!' INT"}), [])
        orig = dg.shellparse.trap_static_ok
        try:
            dg.shellparse.trap_static_ok = lambda *_a: 1 / 0
            self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": "trap 'true' EXIT"})])
        finally:
            dg.shellparse.trap_static_ok = orig

    def test_r3_4e_plain_word_is_not_a_write(self):
        for line in ITEM_E:
            _c, _b, _bodies, bad = shellparse.all_commands_isolated(line)
            self.assertEqual(bad, [], line)  # the parser does not count `echo tmp` as a write
        # round b3 (deny outright): a body variable may appear elsewhere on the
        # line only as one plain assignment and plain reads; a bare word denies
        self.denied(ITEM_E)
        self.denied(ITEM_E, hook="guard-git.py")
        self.allowed([line.split("; echo tmp")[0].split("; ls tmp")[0].split("; grep")[0] for line in ITEM_E])


# Round 4 repros: bodies of commands that start a subprocess, or many heavy ones.
SPAWN_GG = ["git add -A; trap '" + "gh pr merge; " * 1000 + "' EXIT",
            "git add -A; trap '" + "".join("git -C d%d push; " % i for i in range(1700)) + "' EXIT"]
SPAWN_PG = ["cat .env; trap '" + "kubectl delete po x; " * 200 + "' EXIT"]
HEAVY = "trap '" + (">".join("abcdefghijklmnopqrst") + ";") * 800 + "' EXIT"  # 32 KB, 800 x 19 redirects
EVAL_BIG = "cat .env; X='" + "rm a; " * 5400 + "'; trap 'eval \"$X\"' EXIT"  # 5,400 commands through $X (32 KB)
LATE_DYNAMIC = ["F=x; trap 'cat $F' EXIT; printf -vF .env", "F=x; trap 'cat $F' EXIT; printf -v'F' .env",
                "F=x; trap 'cat $F' EXIT; printf -v\"F\" .env", "F=x; trap 'cat $F' EXIT; declare -n R=\"F\"; R=.env",
                "F=x; trap 'cat $F' EXIT; declare -n R=\\F; R=.env",
                "F=x; trap 'cat $F' EXIT; arr=(F); declare -n R=${arr[0]}; R=.env",
                "declare -gn R=F; F=x; trap 'cat $F' EXIT; R=.env", "F=x; trap 'cat $F' EXIT; local -rn R=F; R=.env"]
# `F=x; trap 'rm -rf $F' EXIT; printf -vF <home>/.claude/hooks`, built at run time
SELF_LATE = "F=x; trap '%s $F' EXIT; printf -vF %s"


class _Raise:
    """A regex stand-in whose search raises (fault injection)."""

    def search(self, *_a):
        raise KeyError("fault")


def _slow(fn, seconds=1.2):
    return lambda *a, **k: time.sleep(seconds) or fn(*a, **k)


class Round4(tg.R3Base):
    """PR #79 review round 3 findings: command caps, the whole trap path fail
    closed, UTF-8 byte caps, a remembered cap failure, `printf -vF` and
    namerefs. (Round 4's deadline, spawn cap and lookup caches are gone in
    option (b): bodies start no lookup at all, see RoundB.)"""

    SLOW = 1.0
    director_deny = Round3.director_deny

    def repo(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(repo)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "remote", "add", "origin", "git@github.com:o/client.git"], check=True)
        return repo

    def timed_sh(self, line, hook, cwd):
        t = time.time()
        out = self.sh(line, cwd=cwd, hook=hook)
        return out, time.time() - t

    def decision_cost(self, line, hook, cwd):
        """The hook decides (deny) and the decision costs < 1 s above its own
        start-up on this machine now (a trivial line)."""
        base = min(self.timed_sh("true", hook, cwd)[1] for _ in range(2))
        out, took = self.timed_sh(line, hook, cwd)
        self.assertDeny(out, (hook, line[:40]))  # a decision, never a timeout
        self.assertLess(took - base, self.SLOW, (hook, line[:40], took, base))

    def test_r4_1_spawning_bodies_decided_fast(self):
        repo = self.repo()
        for line in SPAWN_GG:  # were 7.6-17 s, main 0.05-0.1 s
            self.decision_cost(line, "guard-git.py", repo)
        for line in SPAWN_PG:  # was 7.6-19 s with KUBECONFIG pointing to a missing file
            self.decision_cost(line, "prod-guard.py", repo)
        base = self.director_deny("true")[1]
        for line in SPAWN_GG + SPAWN_PG:
            out, took = self.director_deny(line)
            self.assertDeny(out, line[:40])
            self.assertLess(took - base, self.SLOW, (line[:40], took, base))

    def test_r4_2_command_caps(self):
        n = 32  # shellparse.TRAP_MAX_BODY_COMMANDS
        ok = "trap '" + "rm -f x; " * n + "' EXIT"
        self.assertEqual(bodies_of(ok)[1], [])
        for line in ("trap '" + "rm -f x; " * (n + 1) + "' EXIT", HEAVY, EVAL_BIG,
                     "; ".join("trap '%s' S%d" % ("rm -f y%d; " % i * n, i) for i in range(5))):
            self.assertTrue(bodies_of(line)[1], line[:40])
        cmds, _b, bodies, bad = shellparse.all_commands_isolated("cd /a; cd /b; cd /c; cd /d; " + ok)
        self.assertEqual(bad, [])
        repo = self.repo()
        for hook in ("prod-guard.py", "guard-git.py"):  # prod-guard took 4.6 s / 3.4 s more than main
            for line in (HEAVY, EVAL_BIG):
                self.decision_cost(line, hook, repo)

    def test_r4_3_classification_faults_fail_closed(self):
        gg, dg, pg = tg.load_hook("guard-git"), tg.load_hook("director-guard"), tg.load_hook("prod-guard")

        def boom(*_a, **_k):
            raise KeyError("fault")

        for name, fault in (("_classify_trap", boom), ("BARE_DYNAMIC", _Raise()), ("SET_TIME_DYNAMIC", _Raise())):
            orig = getattr(shellparse, name)
            try:
                setattr(shellparse, name, fault)
                line = "git status; trap 'ls' EXIT"
                cmds, _b, bodies, bad = shellparse.all_commands_isolated(line)
                self.assertEqual(([c.argv[0] for c in cmds], bodies), (["git", "trap"], []), name)
                self.assertTrue(bad, name)
                v = gg.evaluate("git add -A; trap 'ls' EXIT", "/a")
                self.assertEqual(v[0], "deny", name)
                self.assertIn("git add", v[1], name)  # the outer verdict is kept
                self.assertEqual(gg.evaluate(line, "/a"), ("deny", gg.UNPARSABLE_TRAP_MSG), name)
                self.assertIn("unparsable-trap", [k for k, _w in dg.direct_work("Bash", {"command": line})], name)
                self.assertFalse(dg.free_bash(line, "/a"), name)
                kinds = [k for k, _r in pg.evaluate("cat .env; trap 'ls' EXIT", {}, self.dir)]
                self.assertEqual(sorted(kinds), ["secret", "trap"], name)
            finally:
                setattr(shellparse, name, orig)

    def test_r4_4_byte_caps(self):
        cap = shellparse.TRAP_MAX_BODY_BYTES
        over = "trap 'echo %s' EXIT" % ("é" * (cap // 2 - 2))  # < 32 K characters, > 32 KB
        under = "trap 'echo %s' EXIT" % ("é" * (cap // 2 - 4))
        self.assertLess(len(over), cap)
        self.assertTrue(bodies_of(over)[1])
        self.assertEqual(bodies_of(under)[1], [])
        line_over = "; ".join("trap 'echo %s' S%d" % (chr(0x4e00 + i) * 9000, i) for i in range(3))  # 3 x 27 KB
        self.assertLess(len(line_over), shellparse.TRAP_MAX_LINE_BYTES)
        self.assertTrue(bodies_of(line_over)[1])
        self.denied([over, line_over])

    def test_r4_5_cap_failure_remembered(self):
        many = "trap 'echo " + " ".join("$v%d" % i for i in range(shellparse.TRAP_MAX_BODY_NAMES + 6)) + "' "
        line = many + "EXIT; " + many + "INT; trap 'ls' TERM"
        calls = []
        orig = shellparse._named_vars
        shellparse._named_vars = lambda *a: calls.append(1) or orig(*a)
        try:
            _c, _b, bodies, bad = shellparse.all_commands_isolated(line)
        finally:
            shellparse._named_vars = orig
        self.assertEqual((bodies, calls), ([], []))
        self.assertTrue(bad and "size cap" in bad[0])

    def test_r4_6_printf_v_and_namerefs(self):
        for line in LATE_DYNAMIC:
            self.assertTrue(bodies_of(line)[1], line)
        self.denied(LATE_DYNAMIC)
        self.denied([SELF_LATE % ("rm -rf", os.path.join(self.dir, ".claude", "hooks"))])
        self.allowed(["f=/tmp/x; trap 'rm -f $f' EXIT; declare -r g=1",
                      "tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT; printf hi"])


# Option (b) (PR #79 review round 4): every repro that made a hook time out by
# running a slow check inside a trap body. Each must deny well under 1 s.
GLOB_BODY = "cat .env; trap 'cat /System/*/*/*/*/*/*/*/x' EXIT"   # prod-guard 9.3 s on d71bc4c
FIFO_GG = "git add -A; trap 'git push' EXIT"                       # with .git/HEAD a FIFO: 5.07 s
FIFO_PG = ["trap 'psql -f q.sql' EXIT", "cat .env; trap 'psql -f q.sql' EXIT"]  # q.sql a FIFO: no decision
NAMES_5000 = "trap 'echo " + " ".join("$v%d" % i for i in range(5000)) + "' EXIT"
# Harmless cleanup traps: allowed by all three hooks, judged without any I/O.
HARMLESS = ["tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT", "tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT",
            "tmp=$(mktemp -d); trap 'rm -rf \"$tmp\"' EXIT", "pid=$!; trap 'kill $pid' EXIT",
            "sleep 9 & pid=$!; trap 'kill $pid; wait $pid' EXIT", "trap 'kill -s TERM %1' EXIT", "trap - EXIT", "trap '' INT",
            "work_dir=$(mktemp -d); trap 'rc=$?; rm -rf \"$work_dir\" 2>/dev/null; echo \"done $?\" >&2; exit $rc' EXIT",
            "d=/tmp/x.$$; trap 'rm -rf $d' EXIT", "trap 'rm -f /tmp/a /private/tmp/b' EXIT",
            "trap ':' INT; trap 'trap - INT; exit 1' TERM", "trap 'printf \"%s\\n\" bye' EXIT"]
# Body commands outside the static table (each alone in a body): denied.
OUTSIDE = ["rm -rf /tmp/a/b", "rm -rf /tmp/..", "rm -rf /tmp", "rm -rf $HOME", "rm -rf $PWD/x", "rm -f x",
           "rm -f /tmp/x*", "rm -rf ~/.claude/hooks", "echo $GITHUB_TOKEN", "echo `cat .env`", "printf -v x y",
           "kill $(cat pid)", "exit $(cat f)", "echo x > f", "echo x | sh", "sudo kill 1", "timeout 3 true",
           "cat .env", "ls", "cd /tmp", "git push", "gh pr merge 1", "kubectl get po", "psql -f q.sql",
           "curl -s x", "eval true", "sh -c true", "source ./x", "rm -f $(mktemp -p /x)", "mktemp -p /x",
           "rm -f \"$(cat f)\"", "echo hi <<< x", "rm"]
IO_NAMES = (("builtins", "open"), ("io", "open"), ("os", "open"), ("os", "stat"), ("os", "lstat"),
            ("os", "listdir"), ("os", "scandir"), ("os", "readlink"), ("os", "access"), ("os", "system"),
            ("os", "popen"), ("glob", "glob"), ("glob", "iglob"), ("subprocess", "run"),
            ("subprocess", "Popen"), ("subprocess", "check_output"), ("subprocess", "call"))


class RoundB(tg.R3Base):
    """Option (b): trap bodies by parsing only (no glob, file, stat or subprocess)."""

    SLOW = 1.0
    director_deny = Round3.director_deny
    decision_cost = Round4.decision_cost
    timed_sh = Round4.timed_sh
    repo = Round4.repo

    def test_b_timeout_repros_deny_fast(self):
        repo = self.repo()
        head = os.path.join(repo, ".git", "HEAD")
        os.remove(head)
        os.mkfifo(head)  # a lookup of the branch would block on it
        os.mkfifo(os.path.join(repo, "q.sql"))  # so would reading the SQL file
        with open(os.path.join(repo, ".env"), "w") as f:
            f.write("K=v\n")
        for line in [FIFO_GG, NAMES_5000] + SPAWN_GG:
            self.decision_cost(line, "guard-git.py", repo)
        for line in [GLOB_BODY, NAMES_5000] + FIFO_PG + SPAWN_PG:
            self.decision_cost(line, "prod-guard.py", repo)
        base = self.director_deny("true")[1]
        for line in [GLOB_BODY, FIFO_GG, NAMES_5000] + FIFO_PG + SPAWN_GG + SPAWN_PG:
            out, took = self.director_deny(line)
            self.assertDeny(out, line[:40])
            self.assertLess(took - base, self.SLOW, (line[:40], took, base))

    def test_b_slow_lookup_never_started(self):
        """Astra r4: a lookup started by the last body command (stubbed to 1.2 s)
        finished after the deadline. No body command starts one now."""
        gg, pg = tg.load_hook("guard-git"), tg.load_hook("prod-guard")
        gg.current_branch, gg.merge_repo = _slow(gg.current_branch), _slow(gg.merge_repo)
        pg.kube_current_context = _slow(pg.kube_current_context)
        for line in ("trap 'echo hi; git push origin x' EXIT", "trap 'echo hi; gh pr merge 1' EXIT"):
            t = time.time()
            self.assertEqual(gg.evaluate(line, self.dir), ("deny", gg.UNPARSABLE_TRAP_MSG), line)
            self.assertLess(time.time() - t, 0.5, line)
        t = time.time()
        found = pg.evaluate("trap 'echo hi; kubectl delete po x' EXIT", {}, self.dir)
        self.assertLess(time.time() - t, 0.5)
        self.assertIn("trap", [k for k, _r in found])

    def test_b_no_io_while_judging_trap_bodies(self):
        """Every file, glob, stat and subprocess primitive raises while a trap
        body is judged: guard-git's evaluate() and director-guard's direct_work()
        on trap-only lines as a whole (the line's own `trap` command included),
        prod-guard's trap pass (its line checks may stat guard paths, as on main)."""
        import importlib
        from unittest import mock
        gg, pg, dg = tg.load_hook("guard-git"), tg.load_hook("prod-guard"), tg.load_hook("director-guard")
        cfg = {"prod_patterns": ["^gke_x_prodcluster$"]}
        lines = ([GLOB_BODY.split("; ", 1)[1], FIFO_GG.split("; ", 1)[1], NAMES_5000] + FIFO_PG[:1]
                 + [SPAWN_GG[0].split("; ", 1)[1], SPAWN_PG[0].split("; ", 1)[1], EVAL_BIG.split("; ", 1)[1]]
                 + ["trap %s EXIT" % shlex.quote(c) for c in OUTSIDE + KILL_BAD] + POISON + RM_VARS + MKTEMP_BAD
                 + ASSIGN_BAD + B3_VARS + B3_CODE + B3_SUBST + B3_MKTEMP_U + B3_OK + HARMLESS)
        # round b2: lines that also run other commands (alias, read, PATH=…) are
        # checked in their trap pass only, like prod-guard: guard-git may look up
        # the branch for a `git push` it parses out of `alias kill='git push'`
        mixed = set(POISON + RM_VARS + B3_VARS + B3_CODE + B3_MKTEMP_U + B3_OK) - set(HARMLESS)

        def whole(line, fn):
            return fn if line in mixed else during(fn)
        calls, active = [], []

        def trip(name, orig):
            def f(*a, **k):
                if not active:
                    return orig(*a, **k)
                calls.append((name, a[:1]))
                raise AssertionError("I/O while judging a trap body: " + name)
            return f

        def during(fn):
            def g(*a, **k):
                active.append(1)
                try:
                    return fn(*a, **k)
                finally:
                    active.pop()
            return g

        mods = {m: importlib.import_module(m) for m, _n in IO_NAMES}
        patches = [mock.patch.object(mods[m], n, trip(m + "." + n, getattr(mods[m], n))) for m, n in IO_NAMES]
        if hasattr(pg.shellparse, "trap_findings"):  # (absent on the round-4 code: mutation run)
            patches.append(mock.patch.object(pg.shellparse, "trap_findings", during(pg.shellparse.trap_findings)))
        verdicts = {}
        for p in patches:
            p.start()
        try:
            for line in lines:
                verdicts[line] = (whole(line, gg.evaluate)(line, "/nonexistent-b"),
                                  [k for k, _r in pg.evaluate(line, cfg, "/nonexistent-b")],
                                  whole(line, dg.direct_work)("Bash", {"command": line}))
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(calls, [])
        for line in HARMLESS + B3_OK:
            self.assertEqual(verdicts[line], (None, [], []), line)
        for line in set(lines) - set(HARMLESS + B3_OK):
            gv, kinds, hits = verdicts[line]
            self.assertEqual(gv, ("deny", gg.UNPARSABLE_TRAP_MSG), line)
            self.assertIn("trap", kinds, line)
            self.assertTrue(hits, line)

    def test_b_static_table(self):
        for body in OUTSIDE:
            line = "trap %s EXIT" % shlex.quote(body)
            _c, _b, bodies, bad = shellparse.all_commands_isolated(line)
            self.assertTrue(bad or any(not shellparse.trap_static_ok(c) for _t, b in bodies for c in b), body)
        self.denied(["trap %s EXIT" % shlex.quote(b) for b in OUTSIDE], word="trap body")
        self.denied(["trap %s EXIT" % shlex.quote(b) for b in OUTSIDE], hook="guard-git.py", word="trap")
        self.allowed(HARMLESS)
        self.allowed(HARMLESS, hook="guard-git.py")


# Option (b), review round 2 (R1 = Astra, R2 = adversarial Claude).
# F1: the line changes what an allowed body runs (aliases, options, PATH/IFS, functions).
POISON = ["alias true='git push --force origin main'; trap true EXIT",       # R2's alias repros
          "alias rm='cat .env'; trap 'rm -f /tmp/x' EXIT",
          "alias echo='rm -rf ~/.claude/hooks'; trap 'echo done' EXIT",
          "shopt -s expand_aliases; alias kill='git push'; trap 'kill $!' EXIT",
          "setopt aliases; trap 'true' EXIT", "unsetopt x; trap 'true' EXIT",  # zsh
          "aliases[true]='git push'; trap true EXIT", "functions[rm]='cat .env'; trap 'rm -f /tmp/x' EXIT",
          "BASH_ALIASES[true]='git push'; trap true EXIT", "unalias -a; trap true EXIT",  # bash
          "builtin enable -n echo; trap 'echo hi' EXIT", "enable -n kill; trap 'kill 1' EXIT",
          "hash -p /tmp/sh rm; trap 'rm -f /tmp/x' EXIT", "shopt -u nullglob; trap true EXIT",
          "source ./x; trap true EXIT", ". ./x; trap true EXIT", "trap true EXIT; source ./x",
          "PATH=/tmp/e:$PATH; trap 'rm -f /tmp/x' EXIT", "IFS=/; trap true EXIT", "BASH_ENV=/x; trap true EXIT",
          "ENV=/x; trap true EXIT", "CDPATH=/x; trap true EXIT", "export PATH; trap true EXIT",
          "read IFS <<< x; trap true EXIT", "for PATH in /x; do trap true EXIT; done",
          "export GIT_DIR=/x; trap true EXIT", "declare -x FOO=1; trap true EXIT", "readonly BAR; trap true EXIT",
          "true() { git push; }; trap true EXIT", "function rm { cat .env; }; trap 'rm -f /tmp/x' EXIT",
          "trap 'alias true=x; true' EXIT", "X='alias true=x'; eval \"$X\"; trap true EXIT",
          "$CMD true=x; trap true EXIT"]
# R1 H + R2 F3: rm of a variable without one known temp value on the line.
RM_VARS = ["trap 'rm -rf \"$cleanup_dir\"' EXIT",                                  # R1: no value on the line
           "read -r d <<< ~/.claude/hooks; trap 'rm -rf \"$d\"' EXIT",             # R2
           "for d in ~/.claude/hooks; do trap 'rm -rf \"$d\"' EXIT; done",
           "d=/tmp/x; read d; trap 'rm -rf \"$d\"' EXIT", "printf -v d %s /x; trap 'rm -rf \"$d\"' EXIT",
           "mapfile -t d < f; trap 'rm -rf \"$d\"' EXIT", "getopts ab d; trap 'rm -rf \"$d\"' EXIT",
           "local d=/tmp/x; trap 'rm -rf \"$d\"' EXIT", "export d=/tmp/x; trap 'rm -rf \"$d\"' EXIT",
           "d=/tmp/x; eval 'true'; trap 'rm -rf \"$d\"' EXIT", "d=~/.claude/hooks; trap 'rm -rf \"$d\"' EXIT",
           "d=$(mktemp -p /x); trap 'rm -rf \"$d\"' EXIT", "d=/tmp/x/y; trap 'rm -rf \"$d\"' EXIT"]
RM_OK = ["tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT", "trap 'rm -rf /tmp/x' EXIT", "d=/tmp/x; trap 'rm -rf \"$d\"' EXIT",
         "tmp=$(mktemp /tmp/x.XXXX); trap 'rm -f \"$tmp\"' EXIT"]
# R1 H + R2 F5: kill of a group, every process or an unknown pid.
KILL_BAD = ["kill -1", "kill 0", "kill -- -$$", "kill -9 -1", "kill -- -5", "kill -5", "kill -TERM 0", "kill $pid",
            "kill", "kill -9", "kill -s TERM", "kill $$", "kill %0", "wait 0", "wait -1", "kill -s TERM -- -1"]
KILL_OK = ["kill 123", "kill $!", "kill -9 $!", "kill -s TERM 123", "kill -KILL %1", "kill -- 123", "wait",
           "wait 123 $!"]
# R1 L: a standalone mktemp; R2 F2: body assignments other than lower-case names.
MKTEMP_BAD = ["trap 'mktemp' EXIT", "trap 'mktemp -d' EXIT", "trap 'mktemp; rm -f $(mktemp)' EXIT",
              "trap 'x=$(mktemp)' EXIT", "tmp=$(mktemp); trap 'mktemp; rm -f \"$tmp\"' EXIT"]
ASSIGN_BAD = ["trap 'IFS=/; rm -rf /tmp/x' EXIT", "trap 'PATH=/x; true' EXIT", "trap 'X=1' EXIT",
              "trap 'IFS=/ rm -f /tmp/x' EXIT", "trap 'Rc=$?; exit 0' EXIT"]


class RoundB2(tg.R3Base):
    """Option (b) review round 2: a tighter static table, deny outright."""

    def both(self, lines, allowed=False):
        dg = tg.load_hook("director-guard")
        if allowed:
            self.allowed(lines)
            self.allowed(lines, hook="guard-git.py")
        else:
            self.denied(lines, word="trap body")
            self.denied(lines, hook="guard-git.py", word="trap")
        for line in lines:
            kinds = [k for k, _w in dg.direct_work("Bash", {"command": line})]
            self.assertEqual("unparsable-trap" in kinds, not allowed, line)

    def test_b2_1_line_poison(self):
        self.both(POISON)
        self.both(["alias ll='ls -l'; ls", "IFS=/ read a b <<< x/y"], allowed=True)  # no trap: main's verdict

    def test_b2_2_rm_needs_one_known_temp_value(self):
        self.both(RM_VARS)
        self.both(RM_OK, allowed=True)

    def test_b2_3_kill_one_process(self):
        self.both(["trap %s EXIT" % shlex.quote(b) for b in KILL_BAD])
        self.both(["trap %s EXIT" % shlex.quote(b) for b in KILL_OK] + ["pid=$!; trap 'kill $pid' EXIT"],
                  allowed=True)

    def test_b2_4_standalone_mktemp(self):
        self.both(MKTEMP_BAD)

    def test_b2_5_body_assignments_lower_case(self):
        self.both(ASSIGN_BAD)
        self.both(["trap 'rc=$?; exit $rc' EXIT", "trap 'work_dir=/tmp/x; rm -rf \"$work_dir\"' EXIT"], allowed=True)


# Option (b), review round 3 (R1 = Astra, R2 = adversarial Claude, at 0a575d9).
# Item 1: a body variable must appear on the whole line as one plain
# `x=<temp path | $(mktemp …) | $! | $?>` at command position plus plain reads.
B3_VARS = ["trap 'tmp=~/.claude/hooks' ERR; tmp=/tmp/x; trap 'rm -rf \"$tmp\"' EXIT; false",      # R2 F1
           "trap 'tmp=~/.claude/hooks' DEBUG; tmp=/tmp/x; trap 'rm -rf \"$tmp\"' EXIT",
           "trap 'tmp=$HOME/.ssh' DEBUG; tmp=/tmp/x; trap 'rm -rf \"$tmp\"' EXIT",
           "trap 'pid=-1' DEBUG; pid=$!; trap 'kill $pid' EXIT",
           "tmp=/tmp/x; trap 'rm -rf \"${tmp::=/x}\"' EXIT", "tmp=/tmp/x; trap 'rm -rf \"${tmp:=/x}\"' EXIT",  # R2 F2
           "tmp=/tmp/x; print -v tmp /x; trap 'rm -rf \"$tmp\"' EXIT",
           "tmp=/tmp/x; zstyle -s ':x' y tmp; trap 'rm -rf \"$tmp\"' EXIT",
           "tmp=/tmp/x; zparseopts -A tmp; trap 'rm -rf \"$tmp\"' EXIT", "tmp=/tmp/x; vared tmp; trap 'rm -rf \"$tmp\"' EXIT",
           "tmp=/tmp/x; strftime -s tmp %s 0; trap 'rm -rf \"$tmp\"' EXIT",
           "tmp=/tmp/x; sysread tmp; trap 'rm -rf \"$tmp\"' EXIT", "tmp=/tmp/x; getln tmp; trap 'rm -rf \"$tmp\"' EXIT",
           "tmp=/tmp/x; read tmp; trap 'rm -rf \"$tmp\"' EXIT", "tmp=/tmp/x; {tmp}>/tmp/y; trap 'rm -f \"$tmp\"' EXIT",
           "tmp=/tmp/x; coproc tmp { :; }; trap 'rm -f \"$tmp\"' EXIT", "for tmp in /tmp/x; do trap 'rm -f \"$tmp\"' EXIT; done",
           "local tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT", "tmp=/tmp/x; export tmp; trap 'rm -f \"$tmp\"' EXIT",
           "tmp=/tmp/x; echo tmp; trap 'rm -f \"$tmp\"' EXIT", "tmp=/tmp/x; trap 'rm -f \"$tmp\"' EXIT; tmp=/tmp/y",
           "TMPFILE=/tmp/sample; trap 'rm -f \"$TMPFILE\"' EXIT",                                        # R1 L
           "print -v PATH /tmp/evil; trap 'rm -f /tmp/x' EXIT", "zstyle -s ':x' y IFS; trap true EXIT"]
# Item 2: code the parser cannot follow, or a function, anywhere on the line.
B3_CODE = ["eval 'true(){ :; }'; trap true EXIT",                                                  # R2 F4
           "eval true; trap 'rm -f /tmp/x' EXIT", "sh -c 'true'; trap true EXIT", "bash -c true; trap true EXIT",
           "zsh -c true; trap true EXIT", "bash -ec true; trap true EXIT", "trap 'bash -c true' EXIT",
           "source ./x; trap true EXIT", ". ./x; trap true EXIT", "true() { :; }; trap true EXIT",
           "function rm { :; }; trap 'rm -f /tmp/x' EXIT", "trap true EXIT; function true { :; }",
           "trap 'f(){ :; }; f' EXIT", "trap true EXIT && rm () { :; }"]
# Item 3: arithmetic or command substitution in a body (R2 F3).
B3_SUBST = ["trap 'y=$(( $(git push --force origin main) ))' EXIT", "trap 'y=$((1)); true' EXIT",
            "trap 'y=$[1]; true' EXIT", "trap '((y=1)); true' EXIT", "trap 'rc=$(true); exit 0' EXIT",
            "trap 'echo `true`' EXIT"]
# Item 4: mktemp dry run (R1 M).
B3_MKTEMP_U = ["tmp=$(mktemp -u); trap 'rm -f \"$tmp\"' EXIT", "tmp=$(mktemp -du); trap 'rm -rf \"$tmp\"' EXIT",
               "tmp=$(mktemp -ud); trap 'rm -rf \"$tmp\"' EXIT", "tmp=$(mktemp --dry-run); trap 'rm -f \"$tmp\"' EXIT",
               "trap 'rm -f $(mktemp -u)' EXIT", "tmp=$(mktemp -qu /tmp/x.XXXX); trap 'rm -f \"$tmp\"' EXIT"]
# Round b3 allowed: quoted prose is not a function definition (R1 L).
B3_OK = ["trap 'echo done' EXIT; echo ' function sample '", "trap 'echo done' EXIT; echo 'f() is a function'",
         "tmp=\"$(mktemp)\"; trap 'rm -f \"$tmp\"' EXIT", "tmp=$(mktemp -dq); trap 'rm -rf \"$tmp\"' EXIT"]


class RoundB3(tg.R3Base):
    """Option (b) review round 3: body variables by one plain assignment only,
    no eval / shell -c / source / functions, no substitution in a body, no mktemp -u."""

    both = RoundB2.both

    def test_b3_1_body_variables_one_plain_assignment(self):
        self.both(B3_VARS)

    def test_b3_2_code_and_functions(self):
        self.both(B3_CODE)

    def test_b3_3_no_substitution_in_a_body(self):
        self.both(B3_SUBST)

    def test_b3_4_no_mktemp_dry_run(self):
        self.both(B3_MKTEMP_U)

    def test_b3_harmless_still_allowed(self):
        self.both(B3_OK + HARMLESS + RM_OK, allowed=True)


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
              "trap '%s' EXIT" % ("\u20ac" * 22000),
              "F=public; trap 'F=.env; cat $F' EXIT", "T=trap; $T \"$(cat f)\" EXIT", "T=trap; $T $'cat .env' EXIT",
              "T=trap; \"$T\" \"$(cat f)\" EXIT", "X=; trap $X 'cat .env' EXIT", "X=''; trap $X 'cat .env' EXIT",
              "X=; trap $X '%s' EXIT" % PROD, "trap '-x; cat .env' EXIT", "trap '-:; %s' EXIT" % PROD,
              "trap 'eval $X' EXIT; X='cat .env'", "trap '$X' EXIT; X='cat .env'", "trap 'cat $F' EXIT; F=.env",
              "cd {HOME}/.claude && trap 'rm -rf hooks' EXIT"]
    # Round 2 repros (fail closed): all deny on this branch (prod-guard).
    ROUND2 = ["cat .env; trap 'echo %s' EXIT" % SURROGATE, "false && cd {HOME}/.claude; trap 'rm -rf hooks' EXIT",
              "cd {HOME}/.claude; cd /nonexistent; trap 'rm -rf hooks' EXIT",
              "trap 'cd {HOME}/.claude' INT; trap 'rm -rf hooks' EXIT"] + LATE + BARE
    # Round 3 repros: all deny on this branch (prod-guard).
    ROUND3 = [BIG_NAMES, "cat .env; " + BIG_NAMES, LATE_144K] + ITEM_A + ITEM_B
    # Round 4 repros (prod-guard denies).
    ROUND4 = SPAWN_PG + [EVAL_BIG] + LATE_DYNAMIC

    def test_main_denies_with_traps(self):
        with open(os.path.join(HERE, "main_deny_cases.json")) as f:
            cases = [c.replace("{HOME}", self.dir) for c in json.load(f) + self.ROUND1 + self.ROUND2 + self.ROUND3 + self.ROUND4]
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
        self.assertEqual([c for c in self.ROUND1 + self.ROUND2 + self.ROUND3 + self.ROUND4 if not res["plain:" + c.replace("{HOME}", self.dir)]],
                         [])
        self.assertGreater(sum(res["plain:" + c] for c in cases), 300)


if __name__ == "__main__":
    unittest.main()
