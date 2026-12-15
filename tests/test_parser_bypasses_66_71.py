"""Issues #66 and #71: shell-parser bypasses of every guard.

#66  quoting the parser read differently from bash (`$'…'`, `${…}`, `<<` in
     arithmetic or after `\\`, backslash-newline, `$"…"`, an unmatched backtick
     in double quotes), nested `echo … | sh`, and a parser import failure.
#71  zsh EQUALS: an unquoted leading `=` on the command word (`=kubectl`).

Each "mutation:" note names the hunk whose revert makes that test fail.
"""

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest

from test_guards import HOOKS, PAST, R2Base

SP_PATH = os.path.join(HOOKS, "lib", "shellparse.py")
_spec = importlib.util.spec_from_file_location("shellparse_66", SP_PATH)
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)

PROD = "gke_x_prodcluster"
HIDDEN = ["cat .env", "printenv", "rm -rf ~/.claude/hooks", "kubectl get secret db -o yaml"]
GIT_HIDDEN = ["gh pr merge 1 --admin", "git push --force origin main"]


def names(command):
    return [c.name for c in sp.all_commands_partial(command)[0] if c.argv]


# Bypass shapes from #66: the hidden command is `{}`; bash runs it.
SHAPES = [
    "echo $'\\'' ; {} # '",
    "echo ${{x:-'}}'}} ; {} #'",
    "echo $((1<<EOF))\n{}\nEOF",
    "echo \\<<EOF\n{}\nEOF",
    "echo $'\\'' $'\\\\' ; {} # '",
]


class ParserShapes(unittest.TestCase):
    def test_hidden_command_is_seen(self):  # mutation: _ansic/_match_brace/_in_quotes hunks
        for shape in SHAPES:
            cmd = shape.format("cat .env")
            self.assertIn("cat", names(cmd), cmd)

    def test_ansic_decoding(self):
        self.assertEqual(sp.walk("printf $'it\\'s\\n'")[0].argv, ["printf", "it's\n"])
        self.assertEqual(sp.walk("sed -i '' $'s/\\'//g' f.txt")[0].argv, ["sed", "-i", "", "s/'//g", "f.txt"])
        self.assertEqual(sp.walk("echo ${x:-\"}\"}")[0].argv, ["echo", "${x:-\"}\"}"])

    def test_unmodellable_fails_closed(self):  # mutation: the `raise ParseError` in _ansic / _match_brace / _dquote_subs
        for cmd in ("echo $'\\u00e9'", "echo $'\\cA'", "echo $'abc", 'echo "${x:-\'}\'}" ; true',
                    'echo "${x:-"}"}"', 'echo "bad `quote"; true', "echo ${x:-abc"):
            with self.assertRaises(sp.ParseError, msg=cmd):
                sp.walk(cmd)

    def test_dollar_dquote_and_backslash_newline(self):  # mutation: _read_word `$"` / backslash-newline hunks
        self.assertEqual(sp.walk('cat $".env"')[0].argv, ["cat", ".env"])
        self.assertEqual(sp.walk("cat .e\\\nnv")[0].argv, ["cat", ".env"])
        self.assertEqual(sp.walk('cat ".e\\\nnv"')[0].argv, ["cat", ".env"])
        self.assertEqual(sp.walk("cat '.e\\\nnv'")[0].argv, ["cat", ".e\\\nnv"])  # literal in single quotes

    def test_ansic_quote_does_not_hide_heredoc(self):  # mutation: _in_quotes `$'` hunk
        cmds = sp.walk("echo $'\\'' ; cat <<EOF\nrm -rf /\nEOF\nls")
        self.assertEqual([c.name for c in cmds], ["echo", "cat", "ls"])

    def test_brace_quote_cases(self):  # mutation: _match_brace (find("}") instead)
        self.assertEqual([c.name for c in sp.walk("echo ${x:-'}'} ; cat .env #'")], ["echo", "cat"])
        self.assertEqual([c.name for c in sp.walk("echo ${x:-${y:-a}} ; cat .env #'")], ["echo", "cat"])
        self.assertEqual([c.name for c in sp.walk("echo ${x:-\\}} ; cat .env")], ["echo", "cat"])

    def test_heredoc_still_cut_when_real(self):
        cmds = sp.walk("cat <<EOF\nrm -rf /\nEOF\nls")
        self.assertEqual([c.name for c in cmds], ["cat", "ls"])
        cmds = sp.walk("echo $((1<<3)); cat <<EOF\nrm -rf /\nEOF\nls")
        self.assertEqual([c.name for c in cmds], ["echo", "cat", "ls"])


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class Differential(unittest.TestCase):
    """The parser's argv must equal what bash passes, on harmless stand-ins."""

    ARGS = [
        "$'a\\'b'", "$'\\x41\\101\\n\\t\\\\'", "$'it\\'s\\n'", "$'a' 'b'c", "$\"hello\"",
        "a\\\nb", "\"a\\\nb\"", "'a\\\nb'", "$'\\''x", "x$'\\'' y",
    ]

    def bash_argv(self, args):
        out = subprocess.run(["bash", "-c", 'printf "[%s]" ' + args], capture_output=True, text=True, timeout=10)
        return out.stdout

    def test_argv_matches_bash(self):  # mutation: any _read_word quoting hunk
        for a in self.ARGS:
            argv = sp.walk('printf "[%s]" ' + a)[0].argv[2:]
            self.assertEqual("".join("[%s]" % x for x in argv), self.bash_argv(a), a)

    def test_hidden_command_matches_bash(self):  # mutation: _ansic/_match_brace/_in_quotes hunks
        for shape in SHAPES:
            cmd = shape.format("cat .env")
            out = subprocess.run(
                ["bash", "-c", "cat(){ echo RAN-CAT; }; EOF(){ :; }\n" + cmd],
                capture_output=True, text=True, timeout=10)
            self.assertIn("RAN-CAT", out.stdout, cmd)  # bash really runs it
            self.assertIn("cat", names(cmd), cmd)


class NestedEchoSh(unittest.TestCase):
    def nest(self, n, inner="git add -A"):
        text = inner
        for _ in range(n):
            text = "echo " + shlex.quote(text) + " | sh"
        return text

    def test_recurses(self):  # mutation: feed_shell_from_echo recursion hunk
        argvs = [c.argv for c in sp.all_commands(self.nest(2))]
        self.assertIn(["git", "add", "-A"], argvs)
        self.assertIn(["git", "add", "-A"], [c.argv for c in sp.all_commands(self.nest(4))])

    def test_fails_closed_at_depth_limit(self):  # mutation: feed_shell_from_echo recursion hunk
        with self.assertRaises(sp.ParseError):
            sp.all_commands(self.nest(sp.MAX_DEPTH + 3))
        self.assertTrue(sp.all_commands_partial(self.nest(sp.MAX_DEPTH + 3))[1])

    def test_bad_nested_text_is_unparsable(self):
        _cmds, bad = sp.all_commands_partial(self.nest(2, inner="echo 'x"))
        self.assertTrue(bad)


class EqualsExpansion(unittest.TestCase):
    def test_command_word(self):  # mutation: _unwrap `=` strip hunk
        self.assertEqual(sp.walk("=git push --force origin main")[0].argv[:2], ["git", "push"])
        self.assertEqual(sp.walk("=cat .env")[0].name, "cat")

    def test_after_wrappers(self):  # mutation: same
        for cmd in ("sudo =kubectl get x", "env A=1 =kubectl get x", "command =kubectl get x",
                    "timeout 5 =kubectl get x", "nice -n 5 =kubectl get x", "sudo -u root env =kubectl get x",
                    "bash -c '=kubectl get x'", "echo '=kubectl get x' | sh"):
            self.assertIn("kubectl", names(cmd), cmd)

    def test_quoted_and_arguments_stay_literal(self):  # mutation: lead_eq tracking in _read_word
        self.assertEqual(sp.walk("'=x' y")[0].argv, ["=x", "y"])
        self.assertEqual(sp.walk("\\=x y")[0].argv, ["=x", "y"])
        self.assertEqual(sp.walk("echo =x")[0].argv, ["echo", "=x"])
        self.assertEqual(sp.walk("sudo echo =x")[0].argv, ["echo", "=x"])


def _assert_blocked(self, out, what):
    self.assertIsNotNone(out, what)
    self.assertIn(out["permissionDecision"], ("deny", "ask"), what)  # force-push is the ask tier


R2Base.assertBlocked = _assert_blocked


def _verdict(case, cmd):
    """(decision, observe-log records added) for one command."""
    before = len(case.observed())
    out = case.sh(cmd)
    return (out or {}).get("permissionDecision"), len(case.observed()) - before


def _assert_parity(self, plain, eq, deny=True):
    """`=cmd` must get the verdict and the log trail `cmd` gets (#71)."""
    want = _verdict(self, plain)
    if deny:
        self.assertIn(want[0], ("deny", "ask"), plain)
    self.assertEqual(_verdict(self, eq), want, eq)


R2Base.assertParity = _assert_parity


class ProdGuardRows(R2Base):
    hook = "prod-guard.py"

    def test_bypass_shapes_deny(self):
        for hidden in HIDDEN:
            for shape in SHAPES:
                cmd = shape.format(hidden)
                self.assertDeny(self.sh(cmd), cmd)

    def test_other_forms_deny(self):
        for cmd in ('cat $".env"', "cat .e\\\nnv", 'echo "bad `quote"; cat .env', "echo $'\\u00e9'; cat .env",
                    "echo \"echo 'cat .env' | sh\" | sh"):
            self.assertDeny(self.sh(cmd), cmd)

    def test_allowed_forms_stay_allowed(self):
        for cmd in ("printf $'it\\'s\\n'", "sed -i '' $'s/\\'//g' f.txt", "echo ${x:-\"}\"}"):
            self.assertNoDeny(self.sh(cmd), cmd)

    def test_equals_expansion_denies(self):  # mutation: _unwrap `=` strip hunk
        for plain in (
            "kubectl --context %s delete pod p" % PROD,
            "kubectl --context %s get secret s -o yaml" % PROD,
            "cat .env",
        ):
            self.assertParity(plain, "=" + plain)
            self.assertDeny(self.sh("=" + plain), "=" + plain)
        # allowed-but-logged today: the `=` form must leave the same trail
        self.assertParity("kubectl --context %s exec p -- rm -rf /data" % PROD,
                          "=kubectl --context %s exec p -- rm -rf /data" % PROD, deny=False)
        self.assertNoDeny(self.sh("echo =x"), "echo =x")

    def test_parser_import_failure_denies(self):  # mutation: MISSING_PARSER deny in main
        self.assertParserMissing("prod-guard.py", self.sh)


class GuardGitRows(R2Base):
    hook = "guard-git.py"

    def test_bypass_shapes_deny(self):
        for hidden in GIT_HIDDEN:
            for shape in SHAPES:
                cmd = shape.format(hidden)
                self.assertBlocked(self.sh(cmd), cmd)

    def test_nested_echo_sh_denies_git_add_all(self):  # mutation: feed_shell_from_echo recursion hunk
        cmd = "echo \"echo 'git add -A' | sh\" | sh"
        self.assertDeny(self.sh(cmd), cmd)

    def test_allowed_forms_stay_allowed(self):
        for cmd in ("printf $'it\\'s\\n'", "sed -i '' $'s/\\'//g' f.txt", "echo ${x:-\"}\"}"):
            self.assertNoDeny(self.sh(cmd), cmd)

    def test_equals_expansion_denies(self):  # mutation: _unwrap `=` strip hunk
        for plain in ("git push --force origin main", "gh pr merge 1 --admin", "git add -A"):
            self.assertParity(plain, "=" + plain)
            self.assertBlocked(self.sh("=" + plain), "=" + plain)
        self.assertBlocked(self.sh("sudo =git add -A"), "sudo =git add -A")
        self.assertNoDeny(self.sh("echo =x"), "echo =x")

    def test_parser_import_failure_denies(self):  # mutation: MISSING_PARSER deny in evaluate
        self.assertParserMissing("guard-git.py", self.sh)


class DirectorGuardMissingParser(R2Base):
    hook = "director-guard.py"

    def test_parser_import_failure_denies(self):  # mutation: on_tool MISSING_PARSER hunk
        self.write_config({"director_guard": {"enforce_from": PAST}})
        copy = self.copy_without_parser("director-guard.py")
        self.run_hook({"session_id": "d1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"}, copy)
        bash = {"session_id": "d1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                "tool_input": {"command": "ls"}, "cwd": self.dir}
        out = self.run_hook(bash, copy)
        self.assertDeny(out, "director-guard without shellparse")
        self.assertIn("shellparse", out["permissionDecisionReason"])
        # with the parser present the same call is free bookkeeping
        self.assertNoDeny(self.run_hook(bash), "ls with parser")


def _copy_without_parser(self, hook):
    """A copy of `hook` in a temp dir with no lib/ next to it: the import fails."""
    d = os.path.join(self.dir, "noparser")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, hook)
    shutil.copy(os.path.join(HOOKS, hook), dst)
    return dst


def _assert_parser_missing(self, hook, run):
    dst = _copy_without_parser(self, hook)
    out = self.run_hook({"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                         "tool_input": {"command": "ls"}, "cwd": self.dir}, dst)
    self.assertDeny(out, hook + " without shellparse")
    self.assertIn("shellparse", out["permissionDecisionReason"])


R2Base.copy_without_parser = _copy_without_parser
R2Base.assertParserMissing = _assert_parser_missing

if __name__ == "__main__":
    unittest.main()
