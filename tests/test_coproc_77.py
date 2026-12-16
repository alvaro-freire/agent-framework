"""#77, option (b): a `coproc` word in any spelling stops the shell guards
before any parse. guard-git and prod-guard deny the line (reason names #77);
director-guard counts it as own work and logs it as direct work (kind coproc).

Every spelling runs through all three hooks as a subTest. Each assertion
checks the #77 marker (guard-git / prod-guard reason, director-guard log), so
each one fails when `shellparse.mentions_coproc` returns False.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib"))

import shellparse  # noqa: E402
from test_guards import PAST, HookCase  # noqa: E402

P = "kubectl --context gke_x_prodcluster delete pod x"  # a prod delete

SPELLINGS = {
    "plain": ["coproc " + P, "coproc\t" + P, "coproc\n" + P],
    "backslash": ["co\\proc " + P, "c\\oproc " + P, "\\coproc " + P, "cop\\roc " + P, "coproc\\ " + P],
    "single_quotes": ["'coproc' " + P, "co''proc " + P, "'co'proc " + P, "c'opro'c " + P],
    "double_quotes": ['"coproc" ' + P, 'co""proc ' + P, '"co"proc ' + P],
    "ansi_c": ["$'coproc' " + P, "$'co\\x70roc' " + P, "$'\\143oproc' " + P, "$'co\\u0070roc' " + P,
               '$"coproc" ' + P],
    "backslash_newline": ["co\\\nproc " + P, "c\\\noproc " + P, "coproc\\\n " + P],
    "after_operators": ["true; coproc " + P, "true && coproc " + P, "false || coproc " + P,
                        "echo x | coproc " + P, "echo x |& coproc " + P, "true & coproc " + P,
                        "true\ncoproc " + P, "true;coproc " + P, "true&&co\\proc " + P],
    "after_keywords": ["(coproc " + P + ")", "{ coproc " + P + "; }", "! coproc " + P,
                       "time coproc " + P, "time -p coproc " + P,
                       "if true; then coproc " + P + "; fi", "for i in 1; do coproc " + P + "; done",
                       "while false; do :; done; coproc " + P, "if true; then 'coproc' " + P + "; fi"],
    "substitutions": ["echo $(coproc " + P + ")", "echo `coproc " + P + "`", "x=$(coproc " + P + ")",
                      "cat <(coproc " + P + ")", "echo \"$(co\\proc " + P + ")\""],
    "eval": ["eval coproc " + P, "eval 'coproc " + P + "'", 'eval "coproc ' + P + '"',
             'eval "co${x}proc ' + P + '"', 'eval "co$()proc ' + P + '"', "eval co``proc " + P,
             "eval $'co\\x70roc " + P + "'"],
    "shell_c": ["bash -c 'coproc " + P + "'", 'sh -c "coproc ' + P + '"', "zsh -lc 'co\\proc " + P + "'",
                "bash -c \"c'o'proc " + P + "\"", "echo 'coproc " + P + "' | sh",
                "bash <<'EOF'\ncoproc " + P + "\nEOF", "env bash -c 'coproc " + P + "'"],
    "compound": ["coproc N { " + P + "; }", "coproc N ( " + P + " )", "coproc { " + P + "; }",
                 "coproc N if " + P + "; then :; fi", "coproc N while " + P + "; do :; done",
                 "coproc coproc N { " + P + "; }", "coproc N { k --context gke_x_prodcluster delete pod x; } && wait"],
    # PR #82 round 2 review (R2), each in the form bash 5.3 runs:
    # F1/F2: $'…' decoded escape by escape (a bad \xZZ does not stop the rest;
    # short \u/\U; octal only).
    "ansi_c_bash": ["eval $'true\\ncoproc " + P + " # \\xZZ'", "eval $'\\u63oproc " + P + "'",
                    "eval $'\\U63oproc " + P + "'", "eval $'\\143\\157\\160\\162\\157\\143 " + P + "'",
                    "eval $'\\x63\\x6f\\x70\\x72\\x6f\\x63 " + P + "'", "eval $'c\\u006fproc " + P + " \\N{x}'",
                    "eval $'\\cA;coproc " + P + "'", "bash -c $'\\x63oproc " + P + "'"],
    # F3: `$` before a quote.
    "dollar_quote": ["eval co$\"\"proc " + P, "eval co$''proc " + P, "eval \"co\"$''proc " + P],
    # F4: brace expansion.
    "brace": ["eval {co,kubectl\\ --context\\ gke_x_prodcluster\\ delete\\ pod\\ x\\;:}proc",
              "eval {c,:}oproc " + P, "eval c{o,x}p{r,y}oc " + P, "eval co{p..p}roc " + P,
              "eval {x,{c,y}o}proc " + P],
    # PR #82 round 3 (review round 2). R2 F1: `$'` paired across quotes and
    # comments; the whole line is decoded too (also `printf '\x63…' | bash`).
    "whole_line_decode": ["echo \"$'\"; eval $'\\x63oproc " + P + "'", "echo '$'; eval $'\\x63oproc " + P + "'",
                          "echo hi #$'\neval $'\\x63oproc " + P + "'", "printf '\\x63oproc " + P + "' | bash"],
    # R2 N1: expansions with quotes or `case` inside, caught by the backstop.
    "backstop": ["eval co$(: \")\")proc " + P, "eval co$(case x in x) ;; esac)proc " + P,
                 "eval co${x#\"}\"}proc " + P],
    # Fail closed: a brace word past BRACE_BUDGET counts as coproc (no coproc here).
    "brace_over_budget": ["eval echo " + "{a,b}" * 30 + "; " + P],
    # F5: words built from expansions that may be empty.
    "dynamic": ["eval \"co$x\"proc " + P, "eval co$@proc " + P, "eval co$*proc " + P, "eval co$(:)proc " + P,
                "eval co`:`proc " + P, "eval co${x:-${y}}proc " + P, "bash -c 'eval co$1proc " + P + "' _ ''",
                "eval co$((0))proc " + P, "eval co$(echo)proc " + P],
}

# Rounds 1-2 repros (PR #82 reviews).
REPROS = {
    "prod_delete": "coproc " + P,
    "prod_exec": "coproc kubectl --context gke_x_prodcluster exec p -- rm -rf /",
    "cd_in_coproc": "coproc cd /tmp; rm -rf .claude/hooks",
    "assign_in_coproc": "coproc K=dev-cluster; kubectl --context=$K delete deploy api",
    "export_in_coproc": "coproc export K=dev-cluster; kubectl --context=$K delete deploy api",
    "named_cd": "coproc N { cd /tmp; }; rm -rf .claude/hooks",
    "named_export": "coproc N { export K=dev-cluster; }; kubectl --context=$K delete deploy api",
    "escaped_echo": "co\\proc echo ok",
    "plain_echo": "coproc echo ok",
    "named_echo": "coproc N { echo ok; }",
    "cat": "coproc cat x",
    "escaped_named_hooks": "co\\proc N { :; cd ~/.claude; rm -rf hooks",
    "escaped_named_hooks_closed": "co\\proc N { :; cd ~/.claude; rm -rf hooks; }",
}

# Lines without a `coproc` word: the rule must not touch them.
NOT_COPROC = [
    "echo coprocess", "grep -n coprocs notes.txt", "git push origin HEAD:fix/coproc-prefix-77",
    "ls tests/test_coproc_77.py", "echo coproc_x", "echo xcoproc", "echo co proc", "echo co\\ proc",
    "kubectl --context dev get pods", "echo procco",
    "curl -d '{\"a\":1,\"b\":[{\"c\":2,\"d\":3},{\"e\":4}]}' https://x", "ls {src,tests}/*.py",
    "echo $'\\x41\\u0042'", "echo ${HOME}/proc", "echo {a,b}{c,d}", "cat /proc/cpuinfo",
    # round 3: R1 M1 stepped range skips `p`; R2 N2 minified JSON in a quoted data heredoc
    "printf '%s\\n' co{o..q..2}roc", "echo co{q..o..2}roc",
    "cat > f.json <<'EOF'\n" + '{"a":{"b":[1,2,3],"c":"proc","d":{"e":"co","f":[{"g":1,"h":2},{"i":3}]}},' * 40
    + "{}\nEOF",
    "git commit -m 'config: process'", "cat config.json | jq '.proc'",
]


def all_cases():
    out = [("spelling_" + k + "_" + str(i), cmd) for k, v in SPELLINGS.items() for i, cmd in enumerate(v)]
    out += [("repro_" + k, cmd) for k, cmd in REPROS.items()]
    return out


class MentionsCoproc(unittest.TestCase):
    def test_every_spelling_and_repro_matches(self):
        for name, cmd in all_cases():
            with self.subTest(name, cmd=cmd):
                self.assertTrue(shellparse.mentions_coproc(cmd))

    def test_lines_without_the_word_do_not_match(self):
        for cmd in NOT_COPROC:
            with self.subTest(cmd=cmd):
                self.assertFalse(shellparse.mentions_coproc(cmd))

    def test_long_line_is_fast(self):
        import time
        for cmd in ("echo " + "a'b\\" * 200000, "x$'" * 100000, "${" * 100000 + "}" * 100000):
            t = time.time()
            shellparse.mentions_coproc(cmd)
            self.assertLess(time.time() - t, 1.0)


class CoprocHooks(HookCase):
    """Each case through guard-git, prod-guard and director-guard (budget spent)."""
    SID = "dir-77"

    def setUp(self):
        super().setUp()
        self.write_config({
            "prod_guard": {"enforce_from": PAST, "exec_enforce_from": PAST,
                           "prod_patterns": ["^gke_x_prodcluster$"]},
            "director_guard": {"enforce_from": PAST},
        })

    def run_tool(self, hook, cmd, sid="s1"):
        return self.run_hook({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                              "tool_input": {"command": cmd}, "cwd": self.dir}, hook)

    def spend_director_budget(self):
        self.run_hook({"session_id": self.SID, "hook_event_name": "UserPromptSubmit",
                       "prompt": "/direct ship the thing"}, "director-guard.py")
        for _ in range(3):
            self.run_hook({"session_id": self.SID, "hook_event_name": "PreToolUse", "tool_name": "Read",
                           "tool_input": {"file_path": "/repo/src/app.py"}, "cwd": "/repo"},
                          "director-guard.py")

    def coproc_logged(self, cmd):
        return any(r.get("hook") == "director-guard" and r.get("event") == "director-direct-work"
                   and r.get("kind") == "coproc" and r.get("what") == cmd[:200] for r in self.observed())

    def check(self, cases):
        self.spend_director_budget()
        for name, cmd in cases:
            with self.subTest(name + " guard-git", cmd=cmd):
                out = self.run_tool("guard-git.py", cmd)
                self.assertIsNotNone(out)
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("#77", out["permissionDecisionReason"])
            with self.subTest(name + " prod-guard", cmd=cmd):
                out = self.run_tool("prod-guard.py", cmd)
                self.assertIsNotNone(out)
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("#77", out["permissionDecisionReason"])
            with self.subTest(name + " director-guard", cmd=cmd):
                out = self.run_tool("director-guard.py", cmd, self.SID)
                self.assertIsNotNone(out)
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertTrue(self.coproc_logged(cmd), "no direct-work coproc record")


def _spelling_test(key):
    def test(self):
        self.check([(key + "_" + str(i), cmd) for i, cmd in enumerate(SPELLINGS[key])])
    test.__name__ = "test_spelling_" + key
    return test


for _key in SPELLINGS:
    setattr(CoprocHooks, "test_spelling_" + _key, _spelling_test(_key))


def _repro_test(key):
    def test(self):
        self.check([("repro_" + key, REPROS[key])])
    test.__name__ = "test_repro_" + key
    return test


for _key in REPROS:
    setattr(CoprocHooks, "test_repro_" + _key, _repro_test(_key))


class CoprocRound2Hooks(HookCase):
    def test_guard_git_names_77_before_the_never_tier_rules(self):  # R1 L
        out = self.run_hook({"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                             "tool_input": {"command": "coproc true; gh pr merge 3 --admin"}, "cwd": self.dir},
                            "guard-git.py")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("#77", out["permissionDecisionReason"])

    def test_director_direct_work_does_not_parse_a_coproc_line(self):  # R1 M
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "director_guard_77", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                              "hooks", "director-guard.py"))
        dg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dg)
        calls = []
        real = dg.shellparse.all_commands_partial
        dg.shellparse.all_commands_partial = lambda c: calls.append(c) or real(c)
        try:
            self.assertEqual(dg.direct_work("Bash", {"command": "coproc echo ok"}),
                             [("coproc", "coproc echo ok")])
            self.assertEqual(calls, [])
            dg.direct_work("Bash", {"command": "echo ok"})
            self.assertEqual(calls, ["echo ok"])
        finally:
            dg.shellparse.all_commands_partial = real


class CoprocFalseDenies(HookCase):
    def test_lines_without_the_word_pass_guard_git_and_prod_guard(self):
        self.write_config({"prod_guard": {"enforce_from": PAST, "prod_patterns": ["^gke_x_prodcluster$"]}})
        for cmd in NOT_COPROC:
            for hook in ("guard-git.py", "prod-guard.py"):
                with self.subTest(hook, cmd=cmd):
                    self.assertIsNone(self.run_hook({
                        "session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": cmd}, "cwd": self.dir}, hook))

    def test_director_stepped_range_stays_free(self):  # round 3, R1 M1
        self.write_config({"director_guard": {"enforce_from": PAST}})
        sid = "dir-77-step"
        self.run_hook({"session_id": sid, "hook_event_name": "UserPromptSubmit",
                       "prompt": "/direct ship the thing"}, "director-guard.py")
        for _ in range(3):
            self.run_hook({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Read",
                           "tool_input": {"file_path": "/repo/src/app.py"}, "cwd": "/repo"}, "director-guard.py")
        self.assertIsNone(self.run_hook({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                         "tool_input": {"command": "printf '%s\\n' co{o..q..2}roc"},
                                         "cwd": "/repo"}, "director-guard.py"))

    def test_nested_braces_scan_is_linear(self):  # round 3, R1 M2 (77fb535: > 4 min)
        import time
        t = time.time()
        shellparse.mentions_coproc("echo copr, " + "{" * 20000 + "}" * 20000)
        self.assertLess(time.time() - t, 1.0)

    def test_long_lines_stay_under_a_second(self):  # round 3, R1 M2
        import time
        m = 1 << 19  # half a megabyte: linear, so well under 1 s even on a loaded machine
        for cmd in ("echo copr " + "{a," * (m // 3) + "}" * (m // 3), "echo " + "{" * (m // 2) + "copr," + "}" * (m // 2),
                    "$'\\x41'" * (m // 7), ";co$" * (m // 4), "cat > f <<'EOF'\n" + '{"co":"proc","a":[{"b":1}]},' * (m // 28)):
            t = time.time()
            shellparse.mentions_coproc(cmd)
            self.assertLess(time.time() - t, 1.0)

    def test_director_still_frees_plain_bookkeeping(self):
        self.write_config({"director_guard": {"enforce_from": PAST}})
        sid = "dir-77-free"
        self.run_hook({"session_id": sid, "hook_event_name": "UserPromptSubmit",
                       "prompt": "/direct ship the thing"}, "director-guard.py")
        for _ in range(3):
            self.run_hook({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Read",
                           "tool_input": {"file_path": "/repo/src/app.py"}, "cwd": "/repo"}, "director-guard.py")
        self.assertIsNone(self.run_hook({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                         "tool_input": {"command": "echo ok"}, "cwd": "/repo"}, "director-guard.py"))


if __name__ == "__main__":
    unittest.main()
