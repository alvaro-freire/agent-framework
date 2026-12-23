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


class NoRare:
    """Option (b): `RareConstruct` now denies most of the shapes below before the
    modelling sees them. Parser-level tests of that modelling run with the
    rare-construct check off, so they keep testing it as a second layer; the
    hook tests and the `Rare*` tests run with the check on."""

    def setUp(self):
        super().setUp()
        saved = sp._rare
        sp._rare = lambda why: None
        self.addCleanup(setattr, sp, "_rare", saved)


# Bypass shapes from #66: the hidden command is `{}`; bash runs it.
SHAPES = [
    "echo $'\\'' ; {} # '",
    "echo ${{x:-'}}'}} ; {} #'",
    "echo $((1<<EOF))\n{}\nEOF",
    "echo \\<<EOF\n{}\nEOF",
    "echo $'\\'' $'\\\\' ; {} # '",
]


class ParserShapes(NoRare, unittest.TestCase):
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
class Differential(NoRare, unittest.TestCase):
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
        self.assertTrue(sp.all_commands_partial(self.nest(sp.MAX_DEPTH + 2))[1])
        with self.assertRaises(sp.TooLarge):  # the quoting grows 3x per level: 39 KB of shell text
            sp.all_commands_partial(self.nest(sp.MAX_DEPTH + 3))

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
    """A copy of `hook` in a temp dir whose lib/ holds only deadline.py (the
    deadline wiring of #83 must load), so the shellparse import fails."""
    d = os.path.join(self.dir, "noparser")
    os.makedirs(os.path.join(d, "lib"), exist_ok=True)
    shutil.copy(os.path.join(HOOKS, "lib", "deadline.py"), os.path.join(d, "lib", "deadline.py"))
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

# ---------------------------------------------------------------- fix round 1 (PR #74 review)

# Hidden command shapes from the round-1 review; `{}` is the command bash runs.
R1_SHAPES = [
    "echo ${{unset_var:-'}}'$({})}}",                        # 1: $(…) inside ${…}
    "echo ${{unset_var:-'}}'`{}`}}",                         # 1: backtick inside ${…}
    "echo ${{unset_var:-$({})}}",                            # 1: no quote at all
    "cat <<E\\\nOF\nEOF\n{}\nE",                             # 4: delimiter split by backslash-newline
    "cat <<E\"O\"F\nEOF\n{}\nE",                             # 5: partly quoted delimiter
    "cat <<E'OF'\nEOF\n{}\nE",                               # 5
    "cat <<E\\OF\nEOF\n{}\nE",                               # 5
    "cat <<\"E\"OF\nEOF\n{}\nE",                             # 5
]


def r1_cmds(hidden):
    """Every round-1 shape for `hidden` (a command with a program and one argument)."""
    prog, _, arg = hidden.partition(" ")
    out = [s.format(hidden) for s in R1_SHAPES]
    out += [
        "$'%s\\0' %s" % (prog, arg),                         # 3: NUL ends the command word
        "$'%s\\x00x' %s" % (prog, arg),
        "$'%s\\000' %s" % (prog, arg),
        "$\\\n'%s' %s" % (prog, arg),                       # 4: `$\⏎'…'`
        "$\\\n\"%s\" %s" % (prog, arg),
        "x==%s; $x %s" % (prog, arg),                        # 6: zsh `=` kept by the assignment
        "export X==%s; $X %s" % (prog, arg),
        "a==%s b==env; $a %s" % (prog, arg),
    ]
    return out


class RoundOneParser(NoRare, unittest.TestCase):
    def test_brace_substitutions_run(self):  # mutation: _match_brace `subs` collection
        for cmd in ("echo ${unset_var:-'}'$(cat .env)}", "echo ${unset_var:-'}'`cat .env`}",
                    "echo ${x:-${y:-$(cat .env)}}", "echo ${x:-$(cat .env)}", 'echo "${x:-$(cat .env)}"'):
            self.assertIn("cat", names(cmd), cmd)
        self.assertEqual(names("echo ${x:-$((1+2))}"), ["echo"])

    def test_nul_ends_the_string(self):  # mutation: _ansic NUL cut
        for lit in ("$'.env\\0x'", "$'.env\\x00'", "$'.env\\000y'", "$'.env\\x00\\x41'", "$'.env\\0'"):
            self.assertEqual(sp.walk("cat " + lit)[0].argv, ["cat", ".env"], lit)
        self.assertEqual(sp.walk("$'cat\\0' .env")[0].argv, ["cat", ".env"])
        self.assertEqual(sp.walk("printf $'a\\0b' c")[0].argv, ["printf", "a", "c"])

    def test_backslash_newline_before_quoting(self):  # mutation: cut_heredocs join / _in_continuation
        self.assertEqual(sp.walk("printf '[%s]' $\\\n'abc'")[0].argv, ["printf", "[%s]", "abc"])
        self.assertEqual(sp.walk("printf '[%s]' $\\\n\"abc\"")[0].argv, ["printf", "[%s]", "abc"])
        self.assertEqual(names("cat <<E\\\nOF\nEOF\ncat .env\nE"), ["cat", "cat", "E"])
        # a comment does not continue: the next line is a command
        self.assertEqual(names("# note \\\ncat .env"), ["cat"])
        # inside quotes next to a heredoc operator: fail closed
        with self.assertRaises(sp.ParseError):
            sp.walk("cat <<EOF; echo 'a\\\nb'\nx\nEOF")

    def test_heredoc_delimiter_is_the_whole_word(self):  # mutation: _hd_word
        for cmd in ('cat <<E"O"F\nEOF\ncat .env\nE', "cat <<E'OF'\nEOF\ncat .env\nE",
                    "cat <<E\\OF\nEOF\ncat .env\nE", 'cat <<"E"OF\nEOF\ncat .env\nE'):
            self.assertEqual(names(cmd), ["cat", "cat", "E"], cmd)
        for cmd in ("cat <<E$x\nEOF", "cat <<E`x`\nEOF", "cat <<E$'F'\nEOF", 'cat <<"E$x"\nEOF'):
            with self.assertRaises(sp.ParseError, msg=cmd):
                sp.walk(cmd)
        # a delimiter starting with `$` is not cut: its body is read as commands (never hidden)
        self.assertEqual(names("cat <<$x\nrm y\n$x"), ["cat", "rm", "$x"])
        for cmd in ("cat <<EOF\nrm x\nEOF\nls", "cat <<'EOF'\nrm x\nEOF\nls", 'cat <<"EOF"\nrm x\nEOF\nls',
                    "cat <<-EOF\n\trm x\n\tEOF\nls", "cat << EOF\nrm x\nEOF\nls", "cat <<\\EOF\nrm x\nEOF\nls",
                    "cat <<'E O F'\nrm x\nE O F\nls"):
            self.assertEqual(names(cmd), ["cat", "ls"], cmd)

    def test_equals_through_assignments(self):  # mutation: _unwrap/_walk `=` from a variable
        for cmd in ("x==cat; $x .env", "export X==cat; $X .env", "a==cat b==env; $a .env", 'x==cat; "$x" .env'):
            self.assertIn("cat", names(cmd), cmd)
        self.assertEqual(sp.walk("echo =x")[0].argv, ["echo", "=x"])
        self.assertEqual(sp.walk("x=cat; echo $x")[-1].argv, ["echo", "cat"])
        self.assertEqual(sp.walk("'=x' y")[0].argv, ["=x", "y"])


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class RoundOneDifferential(NoRare, unittest.TestCase):
    """What bash runs or passes, on harmless stand-ins."""

    def bash(self, cmd):
        out = subprocess.run(["bash", "-c", "cat(){ echo RAN-CAT; }; E(){ :; }\n" + cmd],
                             capture_output=True, text=True, timeout=10)
        return out.stdout

    def test_hidden_shapes_run_in_bash(self):
        for shape in R1_SHAPES:
            cmd = shape.format("cat .env")
            self.assertIn("RAN-CAT", self.bash(cmd), cmd)
            self.assertIn("cat", names(cmd), cmd)

    def test_nul_and_continuation_argv_match_bash(self):  # mutation: _ansic NUL cut / join
        for a in ("$'.env\\0x'", "$'.env\\x00'", "$'a\\000b'", "$\\\n'abc'", "$\\\n\"abc\"", "$'x\\0'$'y'"):
            argv = sp.walk('printf "[%s]" ' + a)[0].argv[2:]
            want = subprocess.run(["bash", "-c", 'printf "[%s]" ' + a], capture_output=True, text=True).stdout
            self.assertEqual("".join("[%s]" % x for x in argv), want, a)
        want = subprocess.run(["bash", "-c", "$'printf\\0' '[%s]' x"], capture_output=True, text=True).stdout
        self.assertEqual(want, "[x]")

    def test_heredoc_end_matches_bash(self):  # mutation: _hd_word
        for cmd in ('cat <<E"O"F\nEOF\ncat .env\nE', "cat <<E'OF'\nEOF\ncat .env\nE",
                    "cat <<E\\OF\nEOF\ncat .env\nE", "cat <<E\\\nOF\nEOF\ncat .env\nE"):
            self.assertEqual(self.bash(cmd).count("RAN-CAT"), 2, cmd)  # the heredoc `cat` and `cat .env`
            self.assertEqual(names(cmd), ["cat", "cat", "E"], cmd)


class RoundOneProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_cat_env_denies(self):  # mutation: each fix 1-6
        for cmd in r1_cmds("cat .env"):
            self.assertDeny(self.sh(cmd), cmd)

    def test_plain_heredocs_stay_allowed(self):
        for cmd in ("cat <<EOF\nhello\nEOF", "cat <<'EOF'\nhello\nEOF", 'cat <<"EOF"\nhello\nEOF',
                    "cat <<-EOF\n\thello\n\tEOF", "printf $'it\\'s\\n'", "echo ${x:-\"}\"}"):
            self.assertNoDeny(self.sh(cmd), cmd)


class RoundOneGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):  # mutation: each fix 1-6
        for hidden in ("git add -A", "git push --force origin main", "gh pr merge 1 --admin"):
            for cmd in r1_cmds(hidden):
                self.assertBlocked(self.sh(cmd), cmd)

    def test_unparsable_line_fails_closed(self):  # mutation: guard-git `except ValueError` deny
        for cmd in ("echo $'\\u00e9'; git add -A", 'echo "bad `quote"; git add -A',
                    "echo $'\\u00e9'; git push --force origin main",
                    "echo " + "${x:-\"" * 3000 + "a" + "}" * 3000 + "; git add -A",
                    'echo "bad `quote"; ls'):
            out = self.sh(cmd)
            self.assertDeny(out, cmd[:60])
            self.assertIn("can't parse", out["permissionDecisionReason"])

    def test_deep_nesting_repro_as_written(self):
        cmd = "echo " + '${x:-"' * 3000 + "a" + "}" * 3000 + "; git add -A"
        self.assertBlocked(self.sh(cmd), "nested")

    def test_plain_heredocs_stay_allowed(self):
        for cmd in ("cat <<EOF\nhello\nEOF", "cat <<'EOF'\nhello\nEOF", 'cat <<"EOF"\nhello\nEOF',
                    "cat <<-EOF\n\thello\n\tEOF", "printf $'it\\'s\\n'", "echo ${x:-\"}\"}"):
            self.assertNoDeny(self.sh(cmd), cmd)


class ProdExecEnforced(R2Base):
    """#71 with the exec rule enforced: `=kubectl … exec … rm` is denied like the plain form."""
    hook = "prod-guard.py"

    def setUp(self):
        super().setUp()
        self.write_config({"prod_guard": {"enforce_from": PAST, "exec_enforce_from": PAST,
                                          "prod_patterns": ["^gke_x_prodcluster$"]}})

    def test_equals_exec_denied(self):  # mutation: _unwrap `=` strip hunk
        plain = "kubectl --context %s exec p -- rm -rf /data" % PROD
        self.assertDeny(self.sh(plain), plain)
        self.assertDeny(self.sh("=" + plain), "=" + plain)
        self.assertDeny(self.sh("x==kubectl; $x --context %s exec p -- rm -rf /data" % PROD), "via var")


# ---------------------------------------------------------------- fix round 2 (PR #74 review)


class RoundTwoParser(NoRare, unittest.TestCase):
    def test_continuation_inside_expansions_is_complete(self):  # mutation: item 1 (scanner joins before parsing)
        self.assertEqual(sp.walk('git diff "${base:-\\\nHEAD}"')[0].argv, ["git", "diff", "${base:-HEAD}"])
        self.assertEqual(sp.walk("git log -n $((1 + \\\n2))")[0].argv, ["git", "log", "-n", "$((1 + 2))"])
        self.assertEqual(sp.walk("git log $(echo \\\nHEAD)")[-1].argv, ["git", "log", "$(echo HEAD)"])

    def test_continuation_is_linear(self):  # mutation: item 2 (per-line rescan)
        import time
        many = "git add " + " \\\n".join("f%d.txt" % i for i in range(1400))
        t = time.time()
        cmds = sp.all_commands_partial(many)[0]
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual(len(cmds[0].argv), 1402)
        hidden = "echo a \\\n" * 3000 + "b\ncat .env"
        t = time.time()
        cmds = sp.all_commands_partial(hidden)[0]
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual(cmds[-1].argv, ["cat", ".env"])

    def test_assignment_keeps_quoted_equals(self):  # mutation: item 3 (assign_eq)
        self.assertEqual(sp.walk("x='=git'; $x status")[-1].argv, ["=git", "status"])
        self.assertEqual(sp.walk('x="=git"; $x status')[-1].argv, ["=git", "status"])
        self.assertEqual(sp.walk("x=\\=git; $x status")[-1].argv, ["=git", "status"])
        self.assertEqual(sp.walk("export X='=git'; $X status")[-1].argv, ["=git", "status"])
        self.assertEqual(sp.walk("x==git; $x status")[-1].argv, ["git", "status"])
        self.assertEqual(sp.walk("export X==git; $X status")[-1].argv, ["git", "status"])
        self.assertEqual(sp.walk("a=(=cat .env)")[-1].argv, ["cat", ".env"])

    def test_heredoc_delimiter_compared_exactly(self):  # mutation: item 4 (exact compare)
        for cmd in ("cat <<EOF\r\nx\r\nEOF\r\ncat .env;\r\n", "cat <<'EOF '\nx\nEOF \ncat .env\n",
                    "cat <<'EOF\t'\nx\nEOF\t\ncat .env\n"):
            self.assertEqual([c.argv for c in sp.walk(cmd)][-1], ["cat", ".env"], repr(cmd))
        # `<<-` strips leading tabs only
        self.assertEqual(names("cat <<-EOF\n\tx\n\t\tEOF\ncat .env"), ["cat", "cat"])

    def test_deep_nesting_is_a_parse_error(self):  # mutation: item 5 (_fail_closed)
        cmd = "echo " + "${x:-" * 3000 + "}" * 3000 + "; git add -A"
        for fn in (sp.walk, sp.all_commands, sp.all_commands_partial):
            with self.assertRaises(sp.ParseError, msg=fn.__name__):
                fn(cmd)
        with self.assertRaises(sp.ParseError, msg="cut_heredocs"):  # `<<` after the deep text
            sp.cut_heredocs("echo " + "${x:-" * 3000 + "}" * 3000 + " <<EOF\nx\nEOF")

    def test_dquote_substitution_inside_brace(self):  # mutation: item 6 (_match_brace dquote subs)
        for cmd in ('echo ${x:-"$(cat .env)"}', 'echo ${x:-"`cat .env`"}', 'echo ${x:-a"$(cat .env)"b}'):
            self.assertIn("cat", names(cmd), cmd)
        self.assertEqual(names('echo ${x:-"}"}'), ["echo"])
        self.assertEqual(names('echo ${x:-"a $((1+2))"}'), ["echo"])

    def test_arithmetic_shift_is_not_a_heredoc(self):  # mutation: item 7 (_in_quotes `$[` and `((`)
        for cmd in ("echo $[1<<EOF]\ncat .env\nEOF", "((1<<EOF))\ncat .env\nEOF",
                    "for ((i=1<<EOF;i<0;)); do :; done\ncat .env\nEOF",
                    "echo $[a[1]<<EOF]\ncat .env\nEOF"):
            self.assertIn("cat", names(cmd), cmd)
        self.assertEqual(names("echo $((1<<3)); cat <<EOF\nrm x\nEOF\nls"), ["echo", "cat", "ls"])
        self.assertEqual(names("((x=1)); cat <<EOF\nrm x\nEOF\nls"), ["cat", "ls"])

    def test_unquoted_body_backslash_newline_joins(self):  # mutation: item 8 (body join)
        self.assertEqual(names("cat <<EOF\nEO\\\nF\ncat .env\nEOF"), ["cat", "cat", "EOF"])
        # a quoted delimiter keeps the backslash literal: `foo\` then the real end
        self.assertEqual(names("cat <<'EOF'\nfoo\\\nEOF\ncat .env"), ["cat", "cat"])
        self.assertEqual(names("cat <<EOF\nfoo\\\\\nEOF\ncat .env"), ["cat", "cat"])  # even run: no join


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class RoundTwoDifferential(NoRare, unittest.TestCase):
    def bash(self, cmd):
        out = subprocess.run(["bash", "-c", "cat(){ echo RAN-CAT; }; EOF(){ :; }\n" + cmd],
                             capture_output=True, text=True, timeout=10)
        return out.stdout

    def test_hidden_cat_runs_in_bash(self):
        for cmd in ("cat <<'EOF '\nx\nEOF \ncat .env\n", "cat <<'EOF\t'\nx\nEOF\t\ncat .env\n",
                    "echo $[1<<2]\ncat .env", "((1<<2))\ncat .env", "cat <<EOF\nEO\\\nF\ncat .env\nEOF",
                    'echo ${x:-"$(cat .env)"}'):
            self.assertIn("RAN-CAT", self.bash(cmd), cmd)
            self.assertIn("cat", names(cmd), cmd)

    def test_continuation_argv_matches_bash(self):
        for a, ours in (('"${base:-\\\nHEAD}"', "${base:-HEAD}"), ("a\\\nb", "ab")):
            argv = sp.walk('printf "[%s]" ' + a)[0].argv[2:]
            self.assertEqual(argv, [ours], a)
        want = subprocess.run(["bash", "-c", 'printf "[%s]" "${base:-\\\nHEAD}"'], capture_output=True, text=True)
        self.assertEqual(want.stdout, "[HEAD]")


R2_ALLOWED = ['git diff "${base:-\\\nHEAD}"', "git log -n $((1 + \\\n2))",
              "x='=git'; $x status", "echo $((1+3)); ((1+2))",  # option (b): `<<` in arithmetic, `$[` and body joins deny (RARE_NEW_DENIES)
              "git commit -m \"it's \\\"ok\\\"\"", "cat <<'EOF'\nit's `x` ${y}\nEOF",
              "git commit -m \"$(cat <<'EOF'\nfix: it's `a` ${b}\nEOF\n)\""]
LONG_ADD = "git add " + " \\\n".join("f%d.txt" % i for i in range(1400))


class RoundTwoProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_cat_env_denies(self):
        for cmd in ("cat <<EOF\r\nx\r\nEOF\r\ncat .env;\r\n", "cat <<'EOF '\nx\nEOF \ncat .env\n",
                    "cat <<'EOF\t'\nx\nEOF\t\ncat .env\n", 'echo ${x:-"$(cat .env)"}', 'echo ${x:-"`cat .env`"}',
                    "echo $[1<<EOF]\ncat .env\nEOF", "((1<<EOF))\ncat .env\nEOF",
                    "for ((i=1<<EOF;i<0;)); do :; done\ncat .env\nEOF", "cat <<EOF\nEO\\\nF\ncat .env\nEOF",
                    "echo a \\\n" * 3000 + "b\ncat .env",
                    "echo " + "${x:-" * 3000 + "}" * 3000 + "; cat .env"):
            self.assertDeny(self.sh(cmd), cmd[:50])

    def test_continued_expansions_allowed(self):  # mutation: item 1
        for cmd in R2_ALLOWED:
            self.assertNoDeny(self.sh(cmd), cmd)

    def test_timing(self):  # mutation: item 2
        import time
        t = time.time()
        self.assertNoDeny(self.sh(LONG_ADD), "add")
        self.assertLess(time.time() - t, 3.0)  # includes one hook process start


class RoundTwoGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):
        for hidden in ("git add -A", "git push --force origin main"):
            for shape in ("echo ${{x:-\"$({})\"}}", "echo $[1<<EOF]\n{}\nEOF", "((1<<EOF))\n{}\nEOF",
                          "cat <<EOF\nEO\\\nF\n{}\nEOF", "cat <<'EOF '\nx\nEOF \n{}\n",
                          "cat <<EOF\r\nx\r\nEOF\r\n{};\r\n",
                          "echo " + "${{x:-" * 3000 + "}}" * 3000 + "; {}"):
                cmd = shape.format(hidden)
                self.assertBlocked(self.sh(cmd), cmd[:50])
            cmd = "x==git; $x " + hidden[4:]
            self.assertBlocked(self.sh(cmd), cmd)

    def test_deep_nesting_with_variable(self):  # mutation: item 5
        cmd = "x=git; $x add -A; echo " + "${y:-" * 3000 + "}" * 3000
        self.assertBlocked(self.sh(cmd), "deep")

    def test_quoted_equals_is_not_a_git(self):  # mutation: item 3
        self.assertNoDeny(self.sh("x='=git'; $x add -A"), "quoted")
        self.assertBlocked(self.sh("x==git; $x add -A"), "unquoted")

    def test_continued_expansions_allowed(self):  # mutation: item 1
        for cmd in R2_ALLOWED:
            self.assertNoDeny(self.sh(cmd), cmd)

    def test_timing(self):  # mutation: item 2
        import time
        t = time.time()
        self.assertNoDeny(self.sh(LONG_ADD), "add")
        self.assertLess(time.time() - t, 3.0)
        self.assertBlocked(self.sh("echo a \\\n" * 3000 + "b\ngit add -A"), "hidden")

    def test_parser_crash_fails_closed(self):  # mutation: guard-git `except Exception`
        copy = self.copy_without_parser("guard-git.py")
        lib = os.path.join(os.path.dirname(copy), "lib")
        os.makedirs(lib, exist_ok=True)
        with open(os.path.join(lib, "shellparse.py"), "w") as f:
            f.write("def all_commands_partial(c):\n    raise RuntimeError('boom')\n"
                    "def strip_data_heredocs(c):\n    return c\n"
                    "def mentions_coproc(c):\n    return False\n")  # #77: evaluate() asks first
        self.assertDeny(self.sh("git add -A", hook=copy), "crash")
        self.assertDeny(self.sh("ls", hook=copy), "crash on any line")

# ---------------------------------------------------------------- fix round 3 (PR #74 review)

# `{}` is the hidden command bash runs on the last line.
R3_BRACE = 'echo "${{x:- #}}"\necho }} # \\\n{}'       # 1: `#` inside `${…}` is no comment
R3_TABDELIM = "cat <<-'\tEOF'\nb\n\tEOF\n{}"            # 2: `<<-` with a tab-led delimiter
R3_PAREN = "(true)#c \\\n{}"                             # 3: `#` right after `)` is a comment
R3_REDIR = "echo hi >#c \\\n{}"                          # 3: same after `>`
R3_SHAPES = {"brace": [R3_BRACE], "tabdelim": [R3_TABDELIM], "paren": [R3_PAREN, R3_REDIR]}


class RoundThreeParser(NoRare, unittest.TestCase):
    def test_hash_inside_brace_is_not_a_comment(self):  # mutation: _LineScanner `fr[0] != "brace"`
        self.assertEqual(sp.walk(R3_BRACE.format("cat .env"))[-1].argv, ["cat", ".env"])
        self.assertEqual(sp.walk("echo ${x:- #} \\\nb")[0].argv, ["echo", "${x:- #}", "b"])

    def test_tab_led_delimiter_ends_on_the_raw_line(self):  # mutation: cut_heredocs `ln == delim or`
        self.assertEqual(sp.walk(R3_TABDELIM.format("cat .env"))[-1].argv, ["cat", ".env"])
        self.assertEqual(names("cat <<-'\t\tEOF'\nb\n\t\tEOF\ncat .env"), ["cat", "cat"])
        self.assertEqual(names("cat <<-EOF\n\tb\n\t\tEOF\ncat .env"), ["cat", "cat"])

    def test_hash_after_operator_is_a_comment(self):  # mutation: _LineScanner `()<>` prev set
        for shape in R3_SHAPES["paren"]:
            self.assertEqual(sp.walk(shape.format("cat .env"))[-1].argv, ["cat", ".env"], shape)
        # after a `$(…)` or `<(…)` the `#` is part of the word for `lex` (and bash), while
        # the scanner reads a comment: round 5 fails closed on the disagreement
        for line in ("echo $(true)#c \\\nb", "echo <(true)#c \\\nb"):
            with self.assertRaises(sp.ParseDisagreement, msg=line):
                sp.walk(line)
        self.assertEqual(sp.walk("echo `true`#c \\\nb")[-1].argv, ["echo", "`true`#c", "b"])


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class RoundThreeDifferential(NoRare, unittest.TestCase):
    def bash(self, cmd):
        out = subprocess.run(["bash", "-c", "cat(){ echo RAN-CAT; }; EOF(){ :; }\n" + cmd],
                             capture_output=True, text=True, timeout=10)
        return out.stdout

    def test_hidden_cat_runs_in_bash(self):  # (`>#c` is a syntax error in bash: denied, not run)
        for shape in (R3_BRACE, R3_TABDELIM, R3_PAREN):
            # `hid` is the hidden last line only, so RAN-HID proves bash runs that line
            self.assertIn("RAN-HID", self.bash("hid(){ echo RAN-HID; }\n" + shape.format("hid .env")), shape)
            self.assertNotIn("RAN-HID", self.bash("hid(){ echo RAN-HID; }\n" + shape.format(":")), shape)
            self.assertEqual(sp.walk(shape.format("cat .env"))[-1].argv, ["cat", ".env"], shape)

    def test_continued_word_matches_bash(self):
        for a in ("$(echo a)#c \\\nb", "${x:- #} \\\nb", "<(:)#c \\\nb"):
            want = subprocess.run(["bash", "-c", 'printf "[%s]" ' + a], capture_output=True, text=True).stdout
            try:
                got = sp.walk('printf "[%s]" ' + a)[-1].argv[2:]
            except sp.ParseDisagreement:
                continue  # round 5: scanner and lex differ here, so the line fails closed
            self.assertEqual(len(got), want.count("["), a)  # same words: the line continues in both


class RoundThreeProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_cat_env_denies(self):  # mutation: each round-3 fix
        for shapes in R3_SHAPES.values():
            for shape in shapes:
                cmd = shape.format("cat .env")
                self.assertDeny(self.sh(cmd), cmd)


class RoundThreeGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):  # mutation: each round-3 fix
        for shapes in R3_SHAPES.values():
            for shape in shapes:
                cmd = shape.format("git add -A")
                self.assertBlocked(self.sh(cmd), cmd)

    def test_plain_lines_stay_allowed(self):
        for cmd in ("(true) # note \\\nls",  # option (b): `"${x:- #}"`, a tab-led delimiter deny
                    "cat <<-EOF\n\tb\n\tEOF"):
            self.assertNoDeny(self.sh(cmd), cmd)

# ---------------------------------------------------------------- fix round 4 (PR #74 review)

# `>(` at a token start is a redirect and a `(` for `lex`, so its `#` is a comment
# and the backslash continues nothing; `{}` is on the next line.
R4_PROCSUB = [
    "echo >(true)#c \\\n{}",
    "echo 2>(true)#c \\\n{}",
    "echo 1>(true)#c \\\n{}",
    "echo >(>(true))#c \\\n{}",
    "echo >(echo $(true))#c \\\n{}",
    "echo $(echo >(true)#c \\\n{})",
    "echo >(true)#c \\\n; {}",
]


def _flat(s):
    """`lex` tokens, entering the substitution that holds the MARK word."""
    for t in sp.lex(s):
        if t[0] == "w" and any("MARK" in x for x in t[1].subs):
            yield from _flat(next(x for x in t[1].subs if "MARK" in x))
        else:
            yield t


def lex_continues(line):
    """True when `lex` reads the trailing backslash of `line` as a continuation,
    False when a comment (or anything else) ends the line first."""
    toks = list(_flat(line + "\nMARK" + ")" * line.count("$(")))
    k = next(i for i, t in enumerate(toks) if t[0] == "w" and t[1].value.startswith("MARK"))
    return toks[k - 1] != ("nl",)


# Lines ending in `\`: the scanner's continuation must be the one `lex` reads.
R4_AGREE = [
    "(true)#c \\", "echo hi >#c \\", "echo hi <#c \\",
    "echo >(true)#c \\", "echo 2>(true)#c \\", "echo 1>(true)#c \\", "echo >>(true)#c \\",
    "echo &>(true)#c \\", "echo >|(true)#c \\", "echo >&(true)#c \\", "echo <&(true)#c \\",
    "cat <<<(true)#c \\", "cat <>(true)#c \\",
    "echo <(true)#c \\", "echo 2<(true)#c \\", "echo $(true)#c \\", "echo `true`#c \\", "echo $((1))#c \\",
    "echo >(>(true))#c \\", "echo >(echo $(true))#c \\", "echo <(<(true))#c \\",
    "echo $(echo >(true)#c \\", "echo $(echo <(true)#c \\", "echo $(echo $(true)#c \\",
    "echo $(echo >(true)) #c \\", "echo ${x:- #} \\", "echo x #c \\", "echo x#c \\",
]


class RoundFourParser(NoRare, unittest.TestCase):
    def test_scanner_agrees_with_lex(self):  # mutation: restoring the `>(` frame push in _LineScanner
        # Round 5: where they differ (`$(…)#c \`, `<(…)#c \`), the cross-check denies the line.
        for line in R4_AGREE:
            if sp._LineScanner().feed(line) != lex_continues(line):
                with self.assertRaises(sp.ParseDisagreement, msg=line):
                    sp.walk(line + "\nb" + ")" * line.count("$("))

    def test_scanner_never_joins_a_line_lex_ends(self):
        # `a>(…)#c` (mid-word): `lex` continues, the scanner does not; that only
        # leaves the backslash-newline for `lex`, never hides the next line.
        for line in R4_AGREE + ["echo a>(true)#c \\", "echo x2>(true)#c \\"]:
            if sp._LineScanner().feed(line):
                self.assertTrue(lex_continues(line), line)

    def test_hidden_line_is_seen(self):  # mutation: restoring the `>(` frame push in _LineScanner
        for shape in R4_PROCSUB:
            self.assertIn("cat", names(shape.format("cat .env")), shape)


class RoundFourProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_cat_env_denies(self):  # mutation: restoring the `>(` frame push
        for shape in R4_PROCSUB + [s for v in R3_SHAPES.values() for s in v]:
            cmd = shape.format("cat .env")
            self.assertDeny(self.sh(cmd), cmd)


class RoundFourGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):  # mutation: restoring the `>(` frame push
        for shape in R4_PROCSUB + [s for v in R3_SHAPES.values() for s in v]:
            cmd = shape.format("git add -A")
            self.assertBlocked(self.sh(cmd), cmd)


# ---------------------------------------------------------------- fix round 5 (PR #74 review)

# A comment plus a backslash-newline hid the next line: the scanner joined it,
# `lex` read the joined text as a comment. Main denies these; bash runs `{}`.
R5_CR = [                                   # `\r` is a blank for `lex`, a word character for bash
    "echo x\r#c \\\n; {}",
    "echo x\r#c $(\\\n); {}",
    "echo x\r#c ${{x:-\\\n}}; {}",
    "echo x\r#c `\\\n`; {}",
    'echo x\r#c "\\\n"; {}',
    "echo $(echo x\r#c \\\n; {})",
]
R5_SUBCOMMENT = [                           # `# )` inside `$(`/`<(` spanning two lines
    "echo $(: # )\n)#c \\\n; {}",
    "echo <(: # )\n)#c \\\n; {}",
]
R5_HEREDOC = "(true)#c <<EOF\n{}\nEOF"     # `<<` the parser reads in a comment (main allows it)
R5_SHAPES = R5_CR + R5_SUBCOMMENT + [R5_HEREDOC]


class RoundFiveParser(NoRare, unittest.TestCase):
    def test_disagreement_fails_closed(self):  # mutation: _check_scanner removed
        for shape in R5_CR + [R5_HEREDOC]:
            cmd = shape.format("cat .env")
            with self.assertRaises(sp.ParseDisagreement, msg=repr(cmd)):
                sp.walk(cmd)

    def test_comment_inside_substitution_hides_nothing(self):  # mutation: `c = "x"` on `)` restored
        for shape in R5_SUBCOMMENT:
            cmd = shape.format("cat .env")
            try:
                self.assertIn("cat", names(cmd), repr(cmd))
            except sp.ParseError:
                pass  # failing closed is fine too

    def test_every_scanner_choice_is_checked(self):
        # joined into a comment, kept as a comment that lex reads as code, heredoc
        # cut inside a comment, kept as a comment inside `<(…)` (no frame pushed)
        bad = ["echo x\r#c \\\nls", "echo $(true)#c \\\nls", "(true)#c <<EOF\nls\nEOF",
               "echo <(: #b) \\\nls"]
        for cmd in bad:
            with self.assertRaises(sp.ParseDisagreement, msg=repr(cmd)):
                sp.walk(cmd)

    def test_agreeing_lines_still_parse(self):
        ok = {
            "git add \\\n a b": [["git", "add", "a", "b"]],
            "echo 'a\\\nb'": [["echo", "a\\\nb"]],
            'echo "a\\\nb"': [["echo", "ab"]],
            "echo a #c \\\nls": [["echo", "a"], ["ls"]],
            "echo ${x:- #} \\\nb": [["echo", "${x:- #}", "b"]],
            "diff <(a) <(b) \\\n| cat": [["a"], ["b"], ["diff", "<(a)", "<(b)"], ["cat"]],
            "x=$(foo \\\n --bar)": [["foo", "--bar"]],
            "echo `true`#c \\\nb": [["true"], ["echo", "`true`#c", "b"]],
            "cat <<'EOF'\nhi \\\nEOF\nls": [["cat"], ["ls"]],
            "git commit -m \"$(cat <<'EOF'\nmsg # it's\nEOF\n)\"": None,
        }
        for cmd, want in ok.items():
            got = [c.argv for c in sp.walk(cmd) if c.argv]
            if want is not None:
                self.assertEqual(got, want, repr(cmd))

    def test_check_is_linear(self):
        import time
        for cmd in ("echo a \\\n" * 5000 + "b", "echo $(a \\\n" * 300 + ")" * 300,
                    "echo 'a\\\n" + "b\\\n" * 5000 + "'", "echo a #c \\\n" * 5000 + "b"):
            t = time.time()
            try:
                sp.walk(cmd)
            except sp.ParseError:
                pass
            self.assertLess(time.time() - t, 1.0, cmd[:30])


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class RoundFiveDifferential(NoRare, unittest.TestCase):
    def test_bash_runs_the_hidden_line(self):
        for shape in R5_CR[:5] + R5_SUBCOMMENT + [R5_HEREDOC]:
            out = subprocess.run(["bash", "-c", "hid(){ echo RAN-HID; }; EOF(){ :; }\n" + shape.format("hid")],
                                 capture_output=True, text=True, timeout=10).stdout
            self.assertIn("RAN-HID", out, repr(shape))


class RoundFiveProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_cat_env_denies(self):  # mutation: _check_scanner removed
        for shape in R5_SHAPES:
            for hidden in ("cat .env", "kubectl get secret db -o yaml"):
                cmd = shape.format(hidden)
                self.assertDeny(self.sh(cmd), repr(cmd))

    def test_disagreement_is_named(self):
        out = self.sh("echo $(: #b) \\\ncat .env")  # option (b): the CR forms are RareConstruct now
        self.assertDeny(out, "comment in $(…)")
        self.assertIn("disagreement", out["permissionDecisionReason"])


class RoundFiveGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):  # mutation: _check_scanner removed
        for shape in R5_SHAPES:
            for hidden in ("git add -A", "git push --force origin main"):
                cmd = shape.format(hidden)
                self.assertBlocked(self.sh(cmd), repr(cmd))

    def test_disagreement_is_named(self):
        out = self.sh("echo $(: #b) \\\ngit add -A")  # option (b): the CR forms are RareConstruct now
        self.assertDeny(out, "comment in $(…)")
        self.assertIn("disagreement", out["permissionDecisionReason"])

    def test_plain_lines_stay_allowed(self):
        for cmd in ("git status \\\n  --short", "echo 'a\\\nb'", "echo a #c \\\nls",
                    "git commit -m \"$(cat <<'EOF'\nfix: x\n\nit's done\nEOF\n)\""):
            self.assertNoDeny(self.sh(cmd), repr(cmd))



# Round 6. A join that turns `(\⏎(` into `((` or `$(\⏎(` into `$((`: bash and zsh
# read `((` as arithmetic only when the `)` matching the second `(` is followed
# at once by `)`, so `(( cmd ) )` and `$((cmd) )` run cmd. `{}` is the command.
R6_PAREN = [
    "(\\\n( {} ) )",
    "echo $(\\\n({}) )",
    "echo $\\\n(\\\n( {} ) )",
    "echo `(\\\n( {} ) )`",
    "eval '(\\\n( {} ) )'",
    "x=1; (\\\n({}) )",
    "echo $( (\\\n( {} ) ) )",
    "(( {} ) )",
    "echo $(({}) )",
    "echo \"$(({}) )\"",
    "echo ${{x:-$(({}) )}}",
]
# `(\⏎(… ))`: bash joins and reads arithmetic, zsh runs subshells.
R6_JOIN_ARITH = ["(\\\n( {} ))", "echo $(\\\n({}))", "x=1; (\\\n({}))"]
R6_DQ_HEREDOC = "echo $[\"] <<EOF \"\n{}\nEOF"
R6_CR_COMMENT = "echo x\r#c ; {}"
R6_SHAPES = R6_PAREN + R6_JOIN_ARITH + [R6_DQ_HEREDOC, R6_CR_COMMENT]


class RoundSixParser(NoRare, unittest.TestCase):
    def test_paren_pair_is_not_arithmetic(self):  # mutation: lex/_read_word `_arith_end`
        for shape in R6_PAREN:
            cmd = shape.format("cat .env")
            try:
                self.assertIn("cat", names(cmd), repr(cmd))
            except sp.ParseDisagreement:
                self.assertIn("\\\n(", cmd)  # a `(\⏎(` join fails closed instead

    def test_join_between_parens_fails_closed(self):  # mutation: `text[q - 1 : q + 1] == "(("`
        for shape in R6_JOIN_ARITH:
            with self.assertRaises(sp.ParseDisagreement, msg=repr(shape)):
                sp.walk(shape.format("cat .env"))
        self.assertEqual(names("( \\\n( ls ) )"), ["ls"])
        self.assertEqual(names("echo $((1 +\\\n 2))"), ["echo"])

    def test_arithmetic_still_parses(self):
        ok = {
            "(( i++ ))": [],
            "echo $((1+2))": [["echo", "$((1+2))"]],
            "echo $(( (1+2)*3 ))": [["echo", "$(( (1+2)*3 ))"]],
            "(( (a) ))": [],
            "for ((i=0;i<3;i++)); do echo; done": [["echo"]],
            "(( 1 +\\\n 2 ))": [],
            "echo $((1<<EOF))": [["echo", "$((1<<EOF))"]],
            "x=$((2*(3+4)))": [],
        }
        for cmd, want in ok.items():
            self.assertEqual([c.argv for c in sp.walk(cmd) if c.argv], want, repr(cmd))

    def test_nested_paren_rescans_are_bounded(self):  # mutation: `_arith_end` budget
        import time
        self.assertEqual(names("(" * 300 + " ls " + ") " * 300), ["ls"])
        t = time.time()
        with self.assertRaises(sp.ParseError):
            sp.walk("(" * 3000 + " ls " + ") " * 3000)
        self.assertLess(time.time() - t, 1.5)

    def test_heredoc_cut_must_be_an_operator(self):  # mutation: `p not in heredoc_ops`
        t = 'echo "<<LABEL"'
        with self.assertRaises(sp.ParseDisagreement):
            sp._check_scanner(t, [], [], [t.index("<<")])
        with self.assertRaises(sp.ParseDisagreement):
            sp.walk(R6_DQ_HEREDOC.format("cat .env"))
        for cmd in ("cat <<EOF\nhi\nEOF", "cat 2<<EOF\nhi\nEOF", "x=`cat <<EOF\nhi\nEOF\n`",
                    "echo \"$(cat <<EOF\nhi\nEOF\n)\"", "diff <(cat <<A\nx\nA\n) f",
                    "cat <<-EOF\n\thi\n\tEOF", "(( 1 )) && cat <<EOF\nhi\nEOF",
                    "( (cat <<EOF\nhi\nEOF\n) )"):
            self.assertEqual(names(cmd)[0], "cat", repr(cmd))

    def test_comment_after_cr_fails_closed(self):  # mutation: lex `\r#` check
        for cmd in ("printf x\r#c ; printf marker", R6_CR_COMMENT.format("cat .env")):
            with self.assertRaises(sp.ParseDisagreement, msg=repr(cmd)):
                sp.walk(cmd)
        self.assertEqual(names("echo a\r\n# c\r\nls"), ["echo", "ls"])


class RoundSixDifferential(NoRare, unittest.TestCase):
    def test_zsh_runs_the_joined_subshell(self):
        if not shutil.which("zsh"):
            self.skipTest("no zsh")
        out = subprocess.run(["zsh", "-c", "hid(){ echo RAN-HID; }\n" + R6_JOIN_ARITH[0].format("hid")],
                             capture_output=True, text=True, timeout=10).stdout
        self.assertIn("RAN-HID", out)

    def test_shells_run_the_hidden_line(self):
        for shell in ("bash", "zsh"):
            if not shutil.which(shell):
                continue
            for shape in R6_PAREN + [R6_CR_COMMENT]:  # R6_DQ_HEREDOC is a syntax error there
                out = subprocess.run([shell, "-c", "hid(){ echo RAN-HID; }\n" + shape.format("hid")],
                                     capture_output=True, text=True, timeout=10).stdout
                self.assertIn("RAN-HID", out, "%s %r" % (shell, shape))


class RoundSixProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_commands_deny(self):
        for shape in R6_SHAPES:
            for hidden in ("cat .env", "kubectl get secret db -o yaml", "rm -rf ~/.claude/hooks"):
                cmd = shape.format(hidden)
                self.assertDeny(self.sh(cmd), repr(cmd))

    def test_arithmetic_stays_allowed(self):
        for cmd in ("(( i++ ))", "echo $((1+2))", "echo $(( (1+2)*3 ))"):
            self.assertNoDeny(self.sh(cmd), repr(cmd))


class RoundSixGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):
        for shape in R6_SHAPES:
            for hidden in ("git add -A", "git push --force origin main"):
                cmd = shape.format(hidden)
                self.assertBlocked(self.sh(cmd), repr(cmd))
            cmd = shape.format("git add -A")
            self.assertDeny(self.sh(cmd), repr(cmd))

    def test_arithmetic_stays_allowed(self):
        for cmd in ("(( i++ ))", "echo $((1+2))", "echo $(( (1+2)*3 ))", "git status"):
            self.assertNoDeny(self.sh(cmd), repr(cmd))


class RoundSixDirectorGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("director_guard_r6", os.path.join(HOOKS, "director-guard.py"))
        cls.dg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.dg)

    def test_hidden_commands_are_own_work(self):  # mutation: lex/_read_word `_arith_end`
        for shape in R6_SHAPES:
            for hidden in ("gh pr merge 1 --admin", "git add -A", "cat .env"):
                cmd = shape.format(hidden)
                self.assertFalse(self.dg.free_bash(cmd), repr(cmd))

    def test_equals_variable_writes_stay_own_work(self):
        for cmd in ("export X==git; $X push", "X=git; $X push origin main", "export X==gh; $X pr merge 1",
                    "X==git; $X push", "export X==gh; $X pr merge 1 --admin"):
            self.assertFalse(self.dg.free_bash(cmd), cmd)
        self.assertTrue(self.dg.free_bash("export X==git; $X status"))


# Round 7. `{}` is the hidden command.
# A `#` starting a word inside `((…))`: bash 3.2 and zsh may read `$(( #x))` as
# `$( ( #x…`, a subshell whose comment hides the `<<E`, and run the next line.
R7_HASH = [
    "echo $(( #$[))<<'E'\n{};))",
    "echo $(( #x)) <<E\n{}\n))",
    "cat $(( #x)) <<E\n{}\n))",
    "echo $(( 1 #x)) <<E\n{}\n))",
    "x=$(( #$[\r))<<'E'\n{};))",
    "(( #$[))<<'E'\n{};))",
    "(( #x)) <<E\n{}\n))",
    "(( 1 #x)) <<E\n{}\n))",
]
# A join at `))`: lex reads arithmetic, bash 5 and zsh run the command.
R7_JOIN = ["(({})\\\n)", "echo $(({})\\\n)"]
# zsh looks for `))` without regard to quotes or backslashes.
R7_QUOTE = ["(({}; echo ')'))", "echo $(({}; echo \")\"))", "(({}; echo \\( ))"]
R7_SHAPES = R7_HASH + R7_JOIN + R7_QUOTE
R7_ARITH_OK = ["(( i++ ))", "echo $((1+2))", "echo $(( (1+2)*3 ))", "for ((i=0;i<3;i++)); do echo; done",
               "echo $((16#ff))", "echo $(( ${#x} + $# ))", "x=$((2*(3+4)))", "(( a )) # c"]
# Hook timeout shapes: many rescans of deeply nested `((` (a 4 KB line and 120
# heredocs; 70 substitutions), each lex / `_in_quotes` call once had its own budget.
R7_SLOW = [
    "(" * 700 + " ls " + ") " * 700 + "\n" + "cat <<E\nx\nE\n" * 120,
    " ".join("$( %s)" % ("(" * 700 + " ls " + ") " * 700) for _ in range(70)),
]
R7_SHELLS = [("bash", "/opt/homebrew/bin/bash"), ("bash", "/usr/local/bin/bash"), ("bash3.2", "/bin/bash"),
             ("zsh", "/bin/zsh")]


class RoundSevenParser(NoRare, unittest.TestCase):
    def test_hash_in_arithmetic_fails_closed(self):  # mutation: `_arith_end` `#` check
        for shape in R7_HASH:
            with self.assertRaises(sp.ParseDisagreement, msg=repr(shape)):
                sp.walk(shape.format("cat .env"))
        for cmd in ("echo $(( #x))", "(( 1 #x))", "echo $((1+(#x)))"):  # no heredoc: the `_arith_end` check alone
            with self.assertRaises(sp.ParseDisagreement, msg=repr(cmd)):
                sp.walk(cmd)
        for cmd in R7_ARITH_OK:
            sp.walk(cmd)

    def test_heredoc_cut_in_a_scanner_comment_fails_closed(self):  # mutation: cut_heredocs `scom` check
        saved = sp._ARITH_TOKEN_START
        sp._ARITH_TOKEN_START = ""  # the `#` check in `_arith_end` off: the cut check alone
        try:
            for shape in R7_HASH[1:4]:
                with self.assertRaises(sp.ParseDisagreement, msg=repr(shape)):
                    sp.cut_heredocs(shape.format("cat .env"))
        finally:
            sp._ARITH_TOKEN_START = saved
        self.assertEqual(names("echo hi # see <<EOF\nls"), ["echo", "ls"])
        self.assertEqual(names("cat <<EOF # c\nhi\nEOF"), ["cat"])

    def test_join_at_close_parens_fails_closed(self):  # mutation: `"))"` join check
        for shape in R7_JOIN:
            with self.assertRaises(sp.ParseDisagreement, msg=repr(shape)):
                sp.walk(shape.format("cat .env"))
        self.assertEqual(names("( ( ls ) \\\n)"), ["ls"])

    def test_quote_in_arithmetic_fails_closed(self):  # mutation: `_arith_end` quote/backslash check
        for shape in R7_QUOTE:
            with self.assertRaises(sp.ParseDisagreement, msg=repr(shape)):
                sp.walk(shape.format("cat .env"))
        self.assertEqual(names("echo $(( (1+2)*3 ))"), ["echo"])
        self.assertEqual(names("echo \"$((1+2))\" '))'"), ["echo"])

    def test_budget_is_shared_by_the_whole_parse(self):  # mutation: per-call budget
        import time
        for cmd in R7_SLOW:
            t = time.time()
            with self.assertRaises(sp.ParseError):
                sp.all_commands(cmd)
            self.assertLess(time.time() - t, 1.0)
        self.assertIsNone(sp._BUDGET)  # reset after each parse
        self.assertEqual(names("(" * 300 + " ls " + ") " * 300), ["ls"])


class RoundSevenDifferential(NoRare, unittest.TestCase):
    def test_some_shell_runs_each_hidden_line(self):
        shells = [(n, p) for n, p in R7_SHELLS if os.path.exists(p)]
        if not shells:
            self.skipTest("no shells")
        for shape in R7_SHAPES:
            if shape.startswith(("cat ", "x=", "(( #x", "(( 1 #")):
                continue  # deny rows that no shell here runs; kept for safety
            ran = []
            for name, path in shells:
                out = subprocess.run([path, "-c", "hid(){ echo RAN-HID; }; E(){ :; }\n" + shape.format("hid")],
                                     capture_output=True, text=True, timeout=10).stdout
                if "RAN-HID" in out:
                    ran.append(name)
            self.assertTrue(ran, repr(shape))


class RoundSevenProdGuard(R2Base):
    hook = "prod-guard.py"

    def test_hidden_commands_deny(self):
        for shape in R7_SHAPES:
            for hidden in ("cat .env", "kubectl get secret db -o yaml"):
                cmd = shape.format(hidden)
                self.assertDeny(self.sh(cmd), repr(cmd))

    def test_arithmetic_stays_allowed(self):
        for cmd in R7_ARITH_OK:
            self.assertNoDeny(self.sh(cmd), repr(cmd))


class RoundSevenGuardGit(R2Base):
    hook = "guard-git.py"

    def test_hidden_git_is_blocked(self):
        for shape in R7_SHAPES:
            cmd = shape.format("git add -A")
            self.assertDeny(self.sh(cmd), repr(cmd))

    def test_arithmetic_stays_allowed(self):
        for cmd in R7_ARITH_OK:
            self.assertNoDeny(self.sh(cmd), repr(cmd))


class RoundSevenDirectorGuard(R2Base):
    hook = "director-guard.py"

    def setUp(self):
        super().setUp()
        self.write_config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        self.run_hook({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"})

    def test_hidden_commands_are_own_work(self):
        for shape in R7_SHAPES:
            for hidden in ("git add -A", "gh pr merge 1 --admin"):
                cmd = shape.format(hidden)
                self.assertDeny(self.sh(cmd), repr(cmd))


class RoundSevenTiming(R2Base):
    """The decision on the slow shapes costs < 1 s above the hook's own start-up."""

    def _cost(self, hook, cmd, director=False):
        import time
        if director:
            self.write_config({"director_guard": {"enforce_from": PAST, "budget": 0}})
            self.run_hook({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"},
                          hook)
        t = time.time()
        self.sh("true", hook=hook)
        base = time.time() - t
        t = time.time()
        out = self.sh(cmd, hook=hook)
        return time.time() - t - base, out

    def test_slow_shapes_decide_fast(self):  # mutation: per-call budget
        for hook in ("guard-git.py", "prod-guard.py", "director-guard.py"):
            for cmd in R7_SLOW:
                cost, out = self._cost(hook, cmd, hook == "director-guard.py")
                self.assertLess(cost, 1.0, "%s %r" % (hook, cmd[:20]))
                self.assertDeny(out, hook)


# ---------------------------------------------------------------- option (b): rare constructs fail closed
#
# Rounds 2-7 of the review kept finding places where this parser and bash 3.2,
# bash 5 or zsh disagree about comments, grouping, arithmetic or heredocs. The
# director chose option (b): stop modelling them and deny any line that uses
# one of those constructs (`_rare_shapes`, `_rare_joins` and the heredoc
# checks in `cut_heredocs`, all raising `RareConstruct`).
#
# Every form the review rounds found, as a `{}` template (`{}` is the hidden
# command a shell runs). "r2" is the review of round 1 (fixed in round 2), ...,
# "r8" the review of round 7 (the forms that stopped round 7), plus the base
# forms noted on the way (#75 items 35-37).
RARE_FORMS = {
    # r2 (fixed in cff39a3): heredoc delimiters, arithmetic shifts, body joins, "$(…)" in ${…}
    "r2_delim_blank": "cat <<'EOF '\nx\nEOF \n{}\n",
    "r2_delim_tab": "cat <<'EOF\t'\nx\nEOF\t\n{}\n",
    "r2_delim_cr": "cat <<EOF\r\nx\r\nEOF\r\n{};\r\n",
    "r2_old_arith_shift": "echo $[1<<EOF]\n{}\nEOF",
    "r2_old_arith_index_shift": "echo $[a[1]<<EOF]\n{}\nEOF",
    "r2_arith_shift": "((1<<EOF))\n{}\nEOF",
    "r2_dollar_arith_shift": "echo $((1<<EOF))\n{}\nEOF",
    "r2_for_arith_shift": "for ((i=1<<EOF;i<0;)); do :; done\n{}\nEOF",
    "r2_body_join": "cat <<EOF\nEO\\\nF\n{}\nEOF",
    "r2_dquote_sub_in_brace": 'echo ${{x:-"$({})"}}',
    "r2_dquote_backtick_in_brace": 'echo ${{x:-"`{}`"}}',
    "r2_dquote_sub_mid_brace": 'echo ${{x:-a"$({})"b}}',
    # r3 (fixed in a85dc02)
    "r3_hash_in_brace": R3_BRACE,
    "r3_tab_led_delim": R3_TABDELIM,
    "r3_hash_after_paren": R3_PAREN,
    "r3_hash_after_redirect": R3_REDIR,
}
RARE_FORMS.update(("r4_procsub_hash_%d" % i, s) for i, s in enumerate(R4_PROCSUB))
RARE_FORMS.update(("r5_cr_hash_%d" % i, s) for i, s in enumerate(R5_CR))
RARE_FORMS.update(("r5_comment_in_sub_%d" % i, s) for i, s in enumerate(R5_SUBCOMMENT))
RARE_FORMS["r5_heredoc_after_comment"] = R5_HEREDOC
RARE_FORMS.update(("r6_paren_join_%d" % i, s) for i, s in enumerate(R6_PAREN))
RARE_FORMS.update(("r6_join_arith_%d" % i, s) for i, s in enumerate(R6_JOIN_ARITH))
RARE_FORMS["r6_dquote_heredoc_cut"] = R6_DQ_HEREDOC
RARE_FORMS["r6_cr_comment"] = R6_CR_COMMENT
RARE_FORMS.update(("r7_hash_in_arith_%d" % i, s) for i, s in enumerate(R7_HASH))
RARE_FORMS.update(("r7_join_close_%d" % i, s) for i, s in enumerate(R7_JOIN))
RARE_FORMS.update(("r7_quote_in_arith_%d" % i, s) for i, s in enumerate(R7_QUOTE))
RARE_FORMS.update(("r7_slow_%d" % i, s) for i, s in enumerate(R7_SLOW))  # no `{}`: the timeout shapes
RARE_FORMS.update({
    # r8: the two blockers of round 7 (in the PR since its first commit)
    "r8_brace_paren_in_comsub": "echo $( : ${{x:-) ; {} ; : }} #)",
    "r8_brace_paren_in_arith": "false && echo $(( ${{x:-)); {}; : }} `#))` #`",  # 049eafd allowed it
    "r8_brace_paren_in_arith_open_bt": "false && echo $(( ${{x:-)); {}; : }} `#))` #",
    # r8 base forms (#75 items 35-37)
    "r8_backtick_in_arith": "(( `))` # )) ; {} ; : ` #`",
    "r8_backtick_in_for_arith": "for (( `))` # )) ; {} ; : ` #`;; )); do :; done",  # reconstructed
    "r8_zsh_old_arith_hash": "echo $[ #x ]; {}",
    "r8_sub_in_arith": "echo $(( $({}) ))",
    "r8_sub_in_arith_index": "(( x[$({})] ))",
})

# r9 (review of 3ea5bdb, R2 F1): a run of `$` before `'` or `{`. Bash reads
# `$$` (the PID) and then a plain `'…'` or `{…}`; the parser read `$` + `$'…'`
# (ANSI-C) or `${…}`, so `{}` hid inside what it took for one word.
R9_ANSIC = "echo $$'\\'; {}; echo '\\''x'"
R9_BRACE = "echo $${{x:-\\}}; {}; echo \\}}}}"
RARE_FORMS.update({
    "r9_dollar_run_ansic": R9_ANSIC,
    "r9_dollar_run_brace": R9_BRACE,
    "r9_dollar_run_ansic_multiline": "echo $$'\\'\n{}\necho '\\''x'",
    "r9_dollar_run_brace_multiline": "echo $${{x:-\\}}\n{}\necho \\}}}}",
    "r9_dollar_run_four": "echo $$$$'\\'; {}; echo '\\''x'",
    "r9_dollar_run_in_comsub": "echo $(" + R9_ANSIC + ")",
    "r9_dollar_run_in_dquoted_comsub": 'echo "$(' + R9_ANSIC + ')"',
    "r9_dollar_run_brace_in_comsub": "echo $(" + R9_BRACE + ")",
    "r9_dollar_run_eval": "eval " + shlex.quote(R9_ANSIC),
    "r9_dollar_run_echo_sh": "echo " + shlex.quote(R9_ANSIC) + " | sh",
    "r9_dollar_run_bash_c": "bash -c " + shlex.quote(R9_ANSIC),
    "r9_dollar_run_brace_bash_c": "bash -c " + shlex.quote(R9_BRACE),
})

# r10 (review of 6870314). R2 F1: a backslash-newline inside or after the `$`
# run (bash joins first, then reads `$$'`). R2 F2: quotes inside `${…}` are
# read as quotes there, so the single-quote skip must not hide `$(…)` in
# `${a['…']}` (bash evaluates the subscript). R1 H: `'` in an expanding
# heredoc body is data, so the skip must not apply there.
RARE_FORMS.update({
    "r10_join_in_dollar_run_ansic": "echo $\\\n$'\\'; {}; echo '\\''x'",
    "r10_join_after_dollar_run": "echo $$\\\n'\\'; {}; echo '\\''x'",
    "r10_join_in_dollar_run_brace": "echo $\\\n${{x:-\\}}; {}; echo \\}}}}",
    "r10_two_joins_in_dollar_run": "echo $\\\n\\\n$'\\'; {}; echo '\\''x'",
    "r10_joins_between_dollars": "echo $\\\n$\\\n'\\'; {}; echo '\\''x'",
    "r10_quote_in_brace_subscript": "echo ${{a['b[$({})]']}}",
    "r10_quote_in_brace_offset": "echo ${{x:0:'b[$({})]'}}",
    "r10_quote_in_brace_colon": "echo ${{x:'b[$({})]'}}",
    "r10_quote_in_brace_array": "echo ${{x[@]:'b[$({})]'}}",
    "r10_body_quote_pair": "cat <<EOF\n'((a)' $({})\nEOF",
})

# Lines the check must leave alone (common shapes next to the rare ones).
RARE_OK = [
    "echo ${#x} ${x##*/} ${x%.*} ${x//a/b} ${x:-default}", "echo \"${HOME}/a\" ${arr[@]}",
    "echo $((1+2)) $(( (1+2)*3 )) $((16#ff)) $(( ${#x} + $# ))", "(( i++ ))", "x=$((2*(3+4)))",
    "for ((i=0;i<3;i++)); do echo $i; done", "( (cd /tmp && ls) )", "echo a #c \\\nls",
    "git status \\\n  --short", "gh pr create --title 'fix (#12)' --body \"see #74\"",
    "git commit -m \"$(cat <<'EOF'\nfix: x (#12)\n\nbody ((a)) ${x:-)} $[1]\nEOF\n)\"",
    "python3 - <<'EOF'\nprint((1, 2)); f((a), b)\nEOF", "cat <<EOF\nplain ${HOME} text\nEOF",
    "echo $(date) `date`", "git diff \"${base:-\\\nHEAD}\"", "git log -n $((1 + \\\n2))",
]

# Lines the check now denies that main and round 7 allowed (intended false denies).
RARE_NEW_DENIES = [
    "echo ${x:-$(date)}", "echo $((1<<3))", "echo $[1+2]", "cat <<EOF\nEO\\\nF\nEOF",
    "echo \"${x:- #}\"", "cat <<-'\tEOF'\nb\n\tEOF", "echo $(( $(wc -l < f) + 1 ))",
    "(" * 300 + " ls " + ") " * 300,
]


def _rare_raises(self, cmd, exc=None):
    """`cmd` fails closed with RareConstruct at every parser entry point."""
    for fn in (sp.all_commands, sp.all_commands_partial, sp.walk):
        with self.assertRaises(exc or sp.RareConstruct, msg="%s %r" % (fn.__name__, cmd[:80])):
            fn(cmd)


class RareShapes(unittest.TestCase):
    """Parser level: each form is a RareConstruct. Mutation: `_rare` a no-op."""

    def test_allowed_lines_parse(self):
        for cmd in RARE_OK:
            sp.all_commands(cmd)

    def test_new_denies(self):
        for cmd in RARE_NEW_DENIES:
            _rare_raises(self, cmd)

    def test_unquoted_body_expansions_are_checked(self):
        _rare_raises(self, "cat <<EOF\n$( : ${x:-) ; cat .env ; : } #)\nEOF")
        sp.all_commands("cat <<'EOF'\n$( : ${x:-) ; cat .env ; : } #)\nEOF")  # quoted: data

    def test_check_is_linear(self):
        import time
        for cmd in ("((" * 20000 + "1" + "))" * 20000, "${x:-" * 3000 + "a" + "}" * 3000,
                    "echo $((1+2)) " * 20000, "echo ${x} " * 20000, "(" * 50000, "${" * 50000):
            t = time.time()
            try:
                sp._rare_shapes(cmd)
            except sp.RareConstruct:
                pass
            self.assertLess(time.time() - t, 1.0, cmd[:20])


def _form_test(key, kind):
    template = RARE_FORMS[key]

    def test(self):
        hidden = {"parser": "cat .env", "guard-git.py": "git add -A", "prod-guard.py": "cat .env",
                  "director-guard.py": "gh pr merge 1 --admin"}[kind]
        cmd = template.format(hidden)
        # the timeout shapes (r7_slow) are larger than `_too_large` allows: denied before the rare check
        slow = key.startswith("r7_slow")
        _rare_raises(self, cmd, (sp.RareConstruct, sp.TooLarge) if slow else None)
        if kind == "parser":
            return
        before = len(self.observed())
        out = self.sh(cmd)
        self.assertDeny(out, repr(cmd))
        if kind == "guard-git.py":
            self.assertRegex(out["permissionDecisionReason"],
                             "rare shell construct|hook timeout" if slow else "rare shell construct", repr(cmd))
        elif kind == "prod-guard.py":
            errs = [r.get("reason", "") for r in self.observed()[before:] if r.get("kind") == "error"]
            self.assertTrue(any(e.startswith(("RareConstruct(", "TooLarge(") if slow else "RareConstruct(")
                                for e in errs), repr(cmd))

    test.__name__ = "test_%s" % key
    return test


class RareFormsParser(unittest.TestCase):
    pass


class RareFormsGuardGit(R2Base):
    hook = "guard-git.py"


class RareFormsProdGuard(R2Base):
    hook = "prod-guard.py"


class RareFormsDirectorGuard(R2Base):
    hook = "director-guard.py"

    def setUp(self):
        super().setUp()
        self.write_config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        self.run_hook({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"})


for _key in RARE_FORMS:
    for _cls, _kind in ((RareFormsParser, "parser"), (RareFormsGuardGit, "guard-git.py"),
                        (RareFormsProdGuard, "prod-guard.py"), (RareFormsDirectorGuard, "director-guard.py")):
        setattr(_cls, "test_%s" % _key, _form_test(_key, _kind))
del _key, _cls, _kind  # a module-level TestCase alias would be discovered and run twice


class RareAllowedHooks(R2Base):
    def test_allowed_lines_stay_allowed(self):
        for hook in ("guard-git.py", "prod-guard.py"):
            for cmd in RARE_OK:
                self.assertNoDeny(self.sh(cmd, hook=hook), "%s %r" % (hook, cmd))


# ---------------------------------------------------------------- option (b): lines too large to check in time
#
# A hook that runs past Claude Code's 5 s timeout counts as allow. The heredoc
# cut rescans the text before each `<<` (cost ~ number of `<<` x length), and
# every pass runs per character, so `_too_large` denies (TooLarge, a
# ParseError) before any of it: more than 64 `<<`, more than 128 KiB rescanned
# for heredoc operators, more than 512 KiB in all, or more than 32 KiB of shell
# text outside heredoc bodies. `{}` is the hidden command.
TOO_LARGE_FORMS = {
    "heredocs_1000": "cat <<E\nx\nE\n" * 1000 + "{}",                   # 5.5 s in director-guard before
    "heredocs_65": "cat <<E\nx\nE\n" * 65 + "{}",
    "heredoc_rescan": "echo " + "a " * 15000 + "\n" + "cat <<E\nx\nE\n" * 5 + "{}",  # 30 KB x 5
    "raw_over_512k": "{}\ncat > f <<'EOF'\n" + "line\n" * 110000 + "EOF",           # 550 KB body
    "shell_text_over_32k": "{}\necho " + "a " * 17000,                               # 34 KB, no `<<`
}
# round 2 (review of 3ea5bdb): sizes are UTF-8 bytes, not characters (R1 L);
# a pipeline of more than 256 `|` (R2 F3: `_close_pipelines` is quadratic).
TOO_LARGE_FORMS.update({
    "shell_text_over_32k_bytes": "{}\nprintf '%s' '" + "\u00e9" * 17000 + "'",   # 17,000 chars, 34,000 B
    "raw_over_512k_bytes": "{}\ncat > f <<'EOF'\n" + "\u00e9" * 265000 + "\nEOF",  # 265,000 chars, 530,000 B
    "pipes_257": "x|" * 257 + "x; {}",
    "pipes_4000": "x|" * 4000 + "x; {}",                                      # 2 s in the parser before
})
TOO_LARGE_OK = [
    "cat <<E\nx\nE\n" * 64 + "ls",
    "cat > a <<'EOF'\n" + "x" * 100000 + "\nEOF\ncat > b <<'EOF'\n" + "y" * 100000 + "\nEOF\nls",  # big bodies
    "cat > f <<'EOF'\n" + "line of text\n" * 30000 + "EOF\nls",      # 390 KB body, 13 B of shell
    "git add " + " \\\n".join("f%d.txt" % i for i in range(1400)),
    "printf '%s' '" + "\u00e9" * 16000 + "'",                         # 32,000 B
    "x|" * 256 + "x",                                                   # 256 `|`
    "cat > t.md <<'EOF'\n" + "| a | b |\n" * 300 + "EOF\nls",          # 900 `|` in a body
]


class TooLargeParser(unittest.TestCase):
    """Mutation: `_too_large` a no-op, or the shell-text bound removed."""

    def test_forms_raise_too_large_fast(self):
        import time
        for key, tmpl in TOO_LARGE_FORMS.items():
            cmd = tmpl.format("cat .env")
            for fn in (sp.all_commands, sp.all_commands_partial, sp.walk):
                t = time.time()
                with self.assertRaises(sp.TooLarge, msg="%s %s" % (key, fn.__name__)):
                    fn(cmd)
                self.assertLess(time.time() - t, 0.5, key)

    def test_large_but_cheap_lines_parse(self):
        for cmd in TOO_LARGE_OK:
            sp.all_commands(cmd)


def _too_large_test(key):
    tmpl = TOO_LARGE_FORMS[key]

    def test(self):
        import time
        hidden = {"guard-git.py": "git add -A", "prod-guard.py": "cat .env",
                  "director-guard.py": "gh pr merge 1 --admin"}[self.hook]
        cmd = tmpl.format(hidden)
        t = time.time()
        self.sh("true")
        base = time.time() - t
        before = len(self.observed())
        t = time.time()
        out = self.sh(cmd)
        self.assertLess(time.time() - t - base, 1.0, key)
        self.assertDeny(out, key)
        if self.hook == "guard-git.py":
            self.assertIn("cannot be checked inside the hook timeout", out["permissionDecisionReason"], key)
        elif self.hook == "prod-guard.py":
            errs = [r.get("reason", "") for r in self.observed()[before:] if r.get("kind") == "error"]
            self.assertTrue(any(e.startswith("TooLarge(") for e in errs), key)
        else:
            with self.assertRaises(sp.TooLarge, msg=key):
                sp.all_commands(cmd)

    test.__name__ = "test_%s" % key
    return test


class TooLargeGuardGit(R2Base):
    hook = "guard-git.py"


class TooLargeProdGuard(R2Base):
    hook = "prod-guard.py"


class TooLargeDirectorGuard(R2Base):
    hook = "director-guard.py"

    def setUp(self):
        super().setUp()
        self.write_config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        self.run_hook({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"})


for _key in TOO_LARGE_FORMS:
    for _cls in (TooLargeGuardGit, TooLargeProdGuard, TooLargeDirectorGuard):
        setattr(_cls, "test_%s" % _key, _too_large_test(_key))
del _key, _cls


class TooLargeAllowedHooks(R2Base):
    def test_large_but_cheap_lines_stay_allowed(self):
        for hook in ("guard-git.py", "prod-guard.py"):
            for cmd in TOO_LARGE_OK:
                self.assertNoDeny(self.sh(cmd, hook=hook), "%s %r" % (hook, cmd[:40]))



# ---------------------------------------------------------------- round 2 (review of 3ea5bdb)

class DollarRun(unittest.TestCase):
    """R2 F1. Mutation: the `_DOLLAR_RUN` check in `_rare_joins` removed."""

    def test_runs_of_dollars_before_a_quote_or_brace_are_rare(self):
        for cmd in ("echo $$'x'", "echo $${x}", "echo $$$'x'", "echo a$$$$'x'",
                    "echo $(echo $$'x')", "echo x\necho $${x}"):
            _rare_raises(self, cmd)

    def test_plain_pid_and_single_dollars_parse(self):
        for cmd in ("echo $$", "echo $$ $'x' ${x}", "kill -0 $$", "echo \"$$\"", "echo $$-$$",
                    "echo $'a\\tb'", "echo ${HOME}", 'echo $$"x"', 'f="/tmp/x.$$"; echo "$$$$"'):
            sp.all_commands(cmd)


# R2 F4: with no `$'`, no backslash before a quote, no backtick, no `<<`, no
# `"` and no comment, single-quoted text is data in every shell, so the
# `((`, `)#`, `>#` and `${…(…)}` checks skip it.
QUOTE_OK = [
    "jq '((.a // 0) + 1)'",
    "gh api x --jq 'select((.draft | not))'",
    "python3 -c 'x = ((1, 2), (3, 4))'",
    "sed -E 's/(a)#/\\1/'",
    "echo 'a>#b' '((a)'",
    # double quotes with no substitution are data too, escaped quotes included
    "echo \"x\" '((a)'",
    'grep -rnE "(add|drop)\\((Table|Index)\\b|(x|y)" src',
    "jq '.[]|select((.a//.b)!=\"X\")|\"\\(.n) \\((.c//\"\")+\"z\")\"'",
    'jq ".[]|select((.a//.b)!=\\"X\\" and $n)"',
    'echo "it\'s ((a" \'say "((b"\' "c)#"',
]
# The same shapes outside quotes, or next to a construct that turns the skip
# off, still deny.
QUOTE_STILL_RARE = [
    "jq ((.a // 0) + 1)", "python3 -c x = ((1, 2), (3, 4))", "sed -E s/(a)#/\\1/", "echo ${x:-(}",
    "echo a>#b", "x=((1, 2), (3, 4))",
    "jq '((.a)' ; ((cat .env) )",                      # a quote and an unquoted rare shape
    "echo `x` '((a)'", "echo $'a' '((a)'", "echo \\' '((a)'",
    "echo 'a' # c ((x) )", "echo `date` 'x = ((1, 2), (3, 4))'", "echo $'a' 's/(a)#/'",
    "echo '((a)' 'b", "cat <<E '((a)'\nx\nE",
    'echo "((a" "b', 'echo "$(x) ((a"', 'echo "${x} ((a"', 'echo "$[1] ((a"', 'echo "`x` ((a"',
    'echo "((a" ; ((cat .env) )', 'echo \\" ((cat .env) ) "', 'echo "a\\\\" ((cat .env) ) ""',
    'echo ${x:-"}"} "((a"', 'echo "x" # " ((cat .env) )', 'echo "a" ; (( "b" ) )',
    'echo \\" ; ((cat .env) ) ; echo "a b\\" c"',         # a backslash before a quote, outside quotes
    "echo '\"' ((cat .env) ) '\"'", """echo "'" ((cat .env) ) "'" """,
]


class QuotedRareShapes(unittest.TestCase):
    """Mutation: `_single_quoted` always None (QUOTE_OK denied again), or its
    double-quote reading cut at the first `"` (the escaped-quote lines fail)."""

    def test_single_quoted_shapes_parse(self):
        for cmd in QUOTE_OK:
            sp.all_commands(cmd)

    def test_unquoted_or_mixed_shapes_stay_rare(self):
        for cmd in QUOTE_STILL_RARE:
            _rare_raises(self, cmd, (sp.RareConstruct, sp.ParseError))

    def test_hidden_command_in_nested_quotes_is_still_rare(self):
        # the outer line skips the quotes; the nested parse of the script sees it
        for cmd in ("bash -c 'ls; (( $(cat .env) ))'", "eval 'echo ${x:-(}; cat .env'"):
            _rare_raises(self, cmd)
        piped = "echo 'echo (a)#; cat .env' | sh"
        with self.assertRaises(sp.ParseError):  # the piped text fails closed as unparsable
            sp.all_commands(piped)
        self.assertEqual(sp.all_commands_partial(piped)[1], ["echo (a)#; cat .env"])


class QuotedRareShapesHooks(R2Base):
    def test_allowed_in_hooks(self):
        for hook in ("guard-git.py", "prod-guard.py"):
            for cmd in QUOTE_OK:
                self.assertNoDeny(self.sh(cmd, hook=hook), "%s %r" % (hook, cmd))

    def test_still_denied_in_hooks(self):
        for hook in ("guard-git.py", "prod-guard.py"):
            for cmd in QUOTE_STILL_RARE:
                self.assertDeny(self.sh(cmd, hook=hook), "%s %r" % (hook, cmd))
        for cmd in ("jq '((.a)' ; ((git add -A) )", "echo `x` '((a)'; git add -A"):
            out = self.sh(cmd, hook="guard-git.py")
            self.assertDeny(out, cmd)
        for cmd in ("jq '((.a)' ; ((cat .env) )", "bash -c 'ls; (( $(cat .env) ))'"):
            self.assertDeny(self.sh(cmd, hook="prod-guard.py"), cmd)


def _load_prod_guard():
    spec = importlib.util.spec_from_file_location("prod_guard_r9", os.path.join(HOOKS, "prod-guard.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ProdGuardSizeFirst(unittest.TestCase):
    """R1 H: prod-guard denies an input over the size bounds before it scans
    it (no evaluate, no outer-line tokenising, no coarse rescan).
    Mutations: the `too_large` precheck in main() removed; `outer_line_ok`
    back before the parse in evaluate(); the TooLarge early return in the
    except branch removed."""

    def run_main(self, command, mocks):
        import io
        from unittest import mock
        pg = _load_prod_guard()
        calls = {}

        def rec(name, real=None):
            def f(*a, **k):
                calls.setdefault(name, 0)
                calls[name] += 1
                return real(*a, **k) if real else None
            return f

        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "t"})
        patches = [mock.patch.object(pg, "load_config", lambda: {}),
                   mock.patch.object(pg, "record", rec("record")),
                   mock.patch.object(pg, "deny", rec("deny")),
                   mock.patch.object(pg, "load_tainted", lambda s: type("T", (), {"changed": False})()),
                   mock.patch.object(pg, "prune_tainted", lambda: None),
                   mock.patch("sys.stdin", io.StringIO(payload)),
                   mock.patch.object(pg.deadline, "start", lambda *a, **k: None)]  # in-process: no fork
        patches += [mock.patch.object(pg, name, rec(name, getattr(pg, name))) for name in mocks]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        pg.main()
        return calls

    def test_raw_over_limit_is_denied_before_any_scan(self):
        cmd = "cat .env\ncat > f <<'EOF'\n" + "line\n" * 110000 + "EOF"
        calls = self.run_main(cmd, ["evaluate", "outer_line_ok", "outer_segments", "coarse"])
        self.assertEqual(calls.get("deny"), 1, calls)
        for name in ("evaluate", "outer_line_ok", "outer_segments", "coarse"):
            self.assertNotIn(name, calls, name)

    def test_too_large_in_the_parse_skips_the_rescans(self):
        cmd = "x|" * 4000 + "x; cat .env"  # the pipe bound is checked in the parse
        calls = self.run_main(cmd, ["outer_line_ok", "outer_segments", "coarse"])
        self.assertEqual(calls.get("deny"), 1, calls)
        for name in ("outer_line_ok", "outer_segments", "coarse"):
            self.assertNotIn(name, calls, name)



class JoinAfterDollar(unittest.TestCase):
    """R2 F1 (r10). Mutation: the join-after-`$` check off (alone it fails
    `test_join_after_dollar_is_rare`), and with it the joined-text passes
    (then the r10 forms fail too). A join inside a `$` run always follows a
    `$`, so the joined-text pass is a second floor no input reaches alone."""

    def test_join_after_dollar_is_rare(self):
        for cmd in ("echo $\\\nHOME", "echo a$\\\n", "echo ${x}$\\\n\\\n'a'"):
            _rare_raises(self, cmd)

    def test_joins_elsewhere_still_parse(self):
        for cmd in ("git status \\\n  --short", "echo \"$HOME\" \\\n  x", "git log -n $((1 + \\\n2))"):
            sp.all_commands(cmd)


class QuotesInBraceAndBody(unittest.TestCase):
    """R2 F2 and R1 H (r10). Mutations: brace checks on the quote-blanked
    text again; `skip_quotes=True` for expanding heredoc bodies."""

    def test_quotes_inside_brace_do_not_hide_parens(self):
        for cmd in ("echo ${a['b[$(cat .env)]']}", "echo ${x:0:'b[$(cat .env)]'}",
                    "echo ${x:'(a)'}", "echo ${x[@]:'(1)'}", "echo '${x:-(}'"):
            _rare_raises(self, cmd)

    def test_expanding_body_keeps_quote_blind_checks(self):
        for body in ("'((a)' $(cat .env)", "'(a)#' $(cat .env)", "x '((a)' `cat .env`"):
            _rare_raises(self, "cat <<EOF\n%s\nEOF" % body)
            sp.all_commands("cat <<'EOF'\n%s\nEOF" % body)  # quoted body: data

    def test_shell_source_skip_still_applies(self):
        for cmd in QUOTE_OK:
            sp.all_commands(cmd)


class DirectorNumericRedirect(R2Base):
    """R1 M (r10): a number after `>`, `>>`, `>|`, `&>` or `<` is a file, not
    a descriptor; only `>&N` / `<&N` duplicate one. A spent director doing
    its own file write is denied (main's verdict for the joined row).
    Mutation: `free_path_word` treats every numeric target as free again."""
    hook = "director-guard.py"

    def setUp(self):
        super().setUp()
        self.write_config({"director_guard": {"enforce_from": PAST, "budget": 0}})
        self.run_hook({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "/direct x"})

    def test_numeric_file_targets_are_own_work(self):
        for cmd in (">1\\\n;#'", ">1", "echo x >1", "echo x >>1", "echo x >|1", "echo x &>1", "echo x 2>1"):
            self.assertDeny(self.sh(cmd), repr(cmd))

    def test_descriptor_duplication_stays_free(self):
        for cmd in ("echo x >&2", "echo x 2>&1", "echo x 1>&2", "echo x >&-", "echo x 2>/dev/null"):
            self.assertNoDeny(self.sh(cmd), repr(cmd))


if __name__ == "__main__":
    unittest.main()
