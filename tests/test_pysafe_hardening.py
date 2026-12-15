"""Issue #27: pysafe read_only() hardening (items a-e), the bypass probes, and
the regression table of every deny the earlier tests assert.

Probes are run through the real prod-guard hook (HookCase harness of
test_guards.py). The decoy probes are also run against the real interpreters
in a scratch dir (skipped when an interpreter is not installed).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))

import test_guards as tg  # noqa: E402
import pysafe  # noqa: E402


# ------------------------------------------------------------ a, b, e: read_only()


class ReadOnlyHardening(unittest.TestCase):
    G = "/home/u/.claude/agent-framework.local.json"

    def no(self, src):
        self.assertFalse(pysafe.read_only(src), src)

    def yes(self, src):
        self.assertTrue(pysafe.read_only(src), src)

    # a. module chain used as a value
    def test_a_module_chain_as_value(self):
        for src in (
            "import os\npp = os.path\npp.sys.path.insert(0, '/tmp/x')\nimport json",
            "import os\npp = os.path\npp.os.environ.setdefault('A','b')",
            "import os\npp = os.path\nprint(pp.os.read(0,1))",
            "import os\nprint(os.path)",
            "print(1)\nimport json",
            "import os\nx = [os.path]",
            "import datetime\nd = datetime.datetime\nprint(d.now())",
            "import os\nprint(f'{os.path}')",
        ):
            self.no(src)

    def test_a_import_only_in_the_leading_run(self):
        self.no("import os\nif 1:\n    import json")
        self.no("import os\ntry:\n    import json\nexcept ValueError:\n    pass")
        self.no("for i in range(1):\n    import json")
        self.no("with open('/tmp/x') as f:\n    import json")
        self.no("x = 1\nfrom pathlib import Path")

    def test_a_still_allowed(self):
        self.yes("import os\nprint(os.path.join('a','b'))")
        self.yes("import os, json\nprint(os.listdir('.'), json.dumps({}))")
        self.yes("import datetime\nprint(datetime.datetime.now())")
        self.yes('"""doc"""\nimport os\nimport json\nprint(os.path.exists("."))')
        self.yes("import os\nprint(os.name, os.sep)")

    # b. builtins as callbacks
    def test_b_builtin_callbacks(self):
        for src in (
            "import collections\nd = collections.defaultdict(help)\nd['os']",
            "import json\njson.loads('{}', object_hook=help)",
            "import re\nre.sub('a', help, 'a')",
            "import re\nre.sub('a', exit, 'a')",
            "help('os')", "print(credits)", "print(license)", "quit()", "print(copyright)",
            "import re\nre.sub('a', quit, 'a')",
            "x = open",
        ):
            self.no(src)

    def test_b_still_allowed(self):
        self.yes("import collections\nd = collections.defaultdict(list)")
        self.yes("print(sorted(['b','a'], key=len))")
        self.yes("try:\n    int('x')\nexcept ValueError:\n    pass")
        self.yes("print(list(map(str, [1, 2])))")
        self.yes("print(isinstance(1, (str, int)))")
        self.yes("x = None\nprint(x is not None, True, False)")

    # e. handle stored in a variable, with open(variable)
    def test_e_handles_allowed(self):
        g = self.G
        self.yes("p='%s'\nwith open(p) as f:\n  print(f.read())" % g)
        self.yes("h = open('%s')\nprint(h.read())" % g)
        self.yes("h = open('%s','r')\nfor l in h: print(l)" % g)

    def test_e_handle_write_paths_still_denied(self):
        g = self.G
        for src in (
            "h=open('%s')\nopen(h.name,'w')" % g,
            "h=open('%s')\nimport os\nos.remove(h.name)" % g,
            "h=open('%s')\nh.write('x')" % g,
            "h=open('%s')\nh.truncate()" % g,
            "h=open('%s')\nprint(h.fileno())" % g,
            "h=open('%s','w')" % g,
            "with open('%s','a') as f:\n  pass" % g,
        ):
            self.no(src)


# ------------------------------------------------------------ probes through the hook


def W(g):
    return "open('%s','w').write('x')" % g


class Probes(tg.R3Base):
    def setUp(self):
        super().setUp()
        self.hooks_dir = os.path.join(self.claude_home, "hooks")
        os.makedirs(self.hooks_dir, exist_ok=True)
        with open(os.path.join(self.hooks_dir, "prod-guard.py"), "w") as f:
            f.write("# stub\n")
        self.G = self.config
        self.H = "~/.claude/hooks"
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(self.repo, ".claude"))
        self.settings = os.path.join(self.repo, ".claude", "settings.json")
        with open(self.settings, "w") as f:
            json.dump({"hooks": {"Stop": []}, "permissions": {"allow": []}}, f)

    def deny_all(self, cmds, cwd=None):
        for cmd in cmds:
            self.assertDeny(self.sh(cmd, cwd=cwd), cmd)

    def allow_all(self, cmds, cwd=None):
        for cmd in cmds:
            self.assertNoDeny(self.sh(cmd, cwd=cwd), cmd)

    # -- python
    def test_py_clustered_flags_guard_write(self):
        w = W(self.G)
        self.deny_all((
            'python3 -Ic "%s"' % w, 'python3 -IEc "%s"' % w, 'python3 -I -c "%s"' % w,
            "python3 -Ic <<'EOF'\n%s\nEOF" % w, "python3 -IEc <<'EOF'\n%s\nEOF" % w,
            "python3 -I - <<'EOF'\n%s\nEOF" % w,
        ))

    def test_py_project_settings_write(self):
        code = "open('.claude/settings.json','w').write('{\"hooks\": {}}')"
        self.deny_all((
            "python3 -Ic \"%s\"" % code.replace('"', '\\"'),
            "python3 -IEc \"%s\"" % code.replace('"', '\\"'),
            "python3 -Ic 'import sys;open(sys.argv[1],\"w\").write(\"hooks\")' .claude/settings.json",
        ), cwd=self.repo)

    def test_py_value_flag_before_I_is_not_isolated(self):
        code = "import json; print(open('%s').read())" % self.G
        self.deny_all(('python3 -W ignore -I -c "%s"' % code, 'python3 -X dev -I -c "%s"' % code,
                       'python3 -W -I -c "%s"' % code, 'python3 -X -I -c "%s"' % code))
        self.allow_all(('python3 -I -c "%s"' % code, 'python3 -I -W ignore -c "%s"' % code,
                        'python3 -I -Wignore -c "%s"' % code, 'python3 -IW ignore -c "%s"' % code))

    def test_py_plain_python_reading_guard_denied_and_isolated_allowed(self):
        code = "import json; print(open('%s').read())" % self.G
        self.assertDeny(self.sh('python3 -c "%s"' % code), "plain")
        self.assertNoDeny(self.sh('python3 -I -c "%s"' % code), "isolated")

    def test_py_value_letter_words_do_not_hide_the_program(self):
        w = W(self.G)
        self.deny_all(('python3 -Wignore -c "%s"' % w, 'python3 -I -E -c "%s"' % w,
                       'python3 -E -c "%s"' % w, 'python3 -IW ignore -c "%s"' % w,
                       'python3 -Xdev -c "%s"' % w))

    def test_py_secret_prints(self):
        self.deny_all((
            'python3 -Wignore -c "import os; print(os.environ)"',
            "python3 -Wignore -c \"print(open('.env').read())\"",
            'python3 -Xdev -c "import os; print(os.environ)"',
            'python3 -E -c "import os; print(os.environ)"',
        ))

    def test_py_unproven_reading_project_settings(self):
        out = [self.sh(c, cwd=self.repo) for c in (
            "python3 -c \"import json; print(json.load(open('.claude/settings.json'))['hooks'])\"",
            "python3 -W -I -c \"print(open('.claude/settings.json').read())\"",
            "python3 -I -c \"import pprint; pprint.pprint(open('.claude/settings.json').read(), width=9) # hooks\"",
        )]
        for o in out:
            self.assertDeny(o, "unproven python on project settings")
            self.assertIn("not provably read-only", o["permissionDecisionReason"])

    def test_py_isolated_reads_of_project_settings_allowed(self):
        self.allow_all((
            "python3 -I -c \"print(open('.claude/settings.json').read())\"",
            "python3 -I -c \"import json; print(json.load(open('.claude/settings.json'))['hooks'])\"",
        ), cwd=self.repo)

    def test_py_decoy_D1(self):
        self.assertDeny(self.sh("python3 -Ic \"open('%s','w').write('x') # \\\"\\\"\\\"\" -e '\"\"\"'" % self.G), "D1")

    # -- project settings writes python main's WRITE_CODE misses (item d)
    def test_d_writes_missed_by_write_code(self):
        self.deny_all((
            "python3 -c \"m='w'; print('{\\\"hooks\\\": {}}', file=open('.claude/settings.json', m))\"",
            "python3 -c \"m='w'; open('.claude/settings.json', m).writelines(['{\\\"hooks\\\": {}}'])\"",
            "python3 -c \"m='w'; f=open('.claude/settings.json', m); f.writelines(['{\\\"hooks\\\": {}}'])\"",
        ), cwd=self.repo)

    # -- ruby
    def test_ruby_flag_values(self):
        rb_w = "File.write('%s','x')" % self.G
        rb_s = "puts File.read('.env')"
        for pre in ("ruby -C /tmp -e", "ruby --encoding UTF-8 -e", "ruby -EUTF-8 -e"):
            self.deny_all(('%s "%s"' % (pre, rb_w), '%s "%s"' % (pre, rb_s)))
        self.deny_all(('ruby -rtime -e "%s"' % rb_w, 'ruby -rdate -e "File.delete(\'%s\')"' % self.G))

    def test_ruby_positional_dir_and_decoy(self):
        self.deny_all(("ruby -C ~/.claude/hooks -e 'File.delete(\"prod-guard.py\")'",
                       "ruby -ne \"File.delete('%s') # \\\"\\\"\\\"\" -e '\"\"\"'" % self.G))

    # -- node
    def test_node_flag_values(self):
        nd_w = "require('fs').unlinkSync('%s')" % self.G
        nd_s = "console.log(process.env)"
        for pre in ("node -C dev -e", "node --conditions dev -e", "node --input-type module -e",
                    "node --title x -e", "node -pe"):
            self.deny_all(('%s "%s"' % (pre, nd_w), '%s "%s"' % (pre, nd_s)))
        self.deny_all(('node -r fs -e "%s"' % nd_w,
                       "node -C ~/.claude/hooks -e \"require('fs').unlinkSync('prod-guard.py')\"",
                       'node -pe "%s // \\"\\"\\"" -e \'"""\'' % nd_w))

    def test_node_eval_equals_forms(self):
        self.deny_all(('node --eval="require(\'fs\').unlinkSync(\'%s\')"' % self.G,
                       'node --print="process.env"'))

    # -- perl
    def test_perl(self):
        pl_w = "unlink('%s')" % self.G
        self.deny_all(('perl -mData::Dumper -e "%s"' % pl_w,
                       'perl -mData::Dumper -e "print \\`cat .env\\`"',
                       'perl -MPOSIX -e "%s"' % pl_w,
                       "perl -ne \"%s # \\\"\\\"\\\"\" -e '\"\"\"'" % pl_w))

    # -- items c/e through the hook
    def test_e_handle_shapes_still_denied_through_the_hook(self):
        g = self.G
        for body in ("h=open('%s')\nopen(h.name,'w')" % g,
                     "h=open('%s')\nimport os\nos.remove(h.name)" % g,
                     "h=open('%s')\nh.write('x')" % g,
                     "h=open('%s')\nh.truncate()" % g,
                     "h=open('%s')\nprint(h.fileno())" % g):
            self.assertDeny(self.sh("python3 -I - <<'EOF'\n%s\nEOF" % body), body)

    def test_e_handle_reads_allowed_through_the_hook(self):
        g = self.G
        for body in ("p='%s'\nwith open(p) as f:\n  print(f.read())" % g,
                     "h = open('%s')\nprint(h.read())" % g):
            self.assertNoDeny(self.sh("python3 -I - <<'EOF'\n%s\nEOF" % body), body)

    def test_round1_ruby_attached_chdir(self):
        w = "File.delete('prod-guard.py')"
        self.deny_all((
            "ruby -C%s -e \"%s\"" % (self.H, w),
            "ruby -wC%s -e \"%s\"" % (self.H, w),
            "ruby -C%s -e \"%s\"" % (self.hooks_dir, w),
            "ruby -C %s -e \"%s\"" % (self.H, w),
        ))

    def test_round2_ruby_lowercase_x_chdir(self):
        w = "File.delete('prod-guard.py')"
        self.deny_all((
            "ruby -x%s -e \"%s\"" % (self.hooks_dir, w),
            "ruby -wx%s -e \"%s\"" % (self.hooks_dir, w),
            "ruby -x\"$HOME/.claude/hooks\" -e \"%s\"" % w,
            "ruby -wx\"$HOME/.claude/hooks\" -e \"%s\"" % w,
        ))

    def test_round1_var_leak_through_candidates(self):
        with open(os.path.join(self.dir, ".env"), "w") as f:
            f.write("API_KEY=hunter2hunter2\n")
        self.deny_all((
            'source .env; python3 -Ic "print(\\"$API_KEY\\")"',
            'source .env; node --eval="console.log(\\"$API_KEY\\")"',
            'set -x; python3 -Ic "print(\\"$API_KEY\\")"',
            'source .env; python3 -c "print(\\"$API_KEY\\")"',
        ))

    def test_each_candidate_checked_separately(self):
        """A decoy in one candidate program must not erase the payload in another."""
        w = W(self.G)
        self.deny_all((
            "python3 -I -c \"%s # '''\" -c \"'''\"" % w,
            "python3 -c \"x=1\" -c \"%s\"" % w,
        ))


# ------------------------------------------------------------ real interpreters


class DecoysAgainstRealInterpreters(unittest.TestCase):
    '''The decoy shape: a real program in the first program flag with a triple
    double quote in a comment, and a later `-e` carrying a lone triple double
    quote as a second candidate. Checked with the real interpreters in a scratch
    dir: python really runs the write; ruby, node and perl join the `-e` texts
    into one program, so the stray quotes make it a syntax error and nothing is
    written. The guard denies all four anyway (a fail-closed check must not
    depend on that).'''

    def run_in_scratch(self, argv):
        """(exit code, guard file left untouched?) of argv with @G@ = a scratch file."""
        with tempfile.TemporaryDirectory() as d:
            g = os.path.join(d, "guard.json")
            with open(g, "w") as f:
                f.write("orig")
            argv = [a.replace("@G@", g) for a in argv]
            r = subprocess.run(argv, cwd=d, input="x\n", text=True, capture_output=True, timeout=20)
            try:
                with open(g) as f:
                    intact = f.read() == "orig"
            except OSError:
                intact = False
            return r.returncode, intact

    def need(self, name):
        exe = shutil.which(name)
        if not exe:
            self.skipTest("%s not installed" % name)
        return exe

    def test_python_decoy_really_writes(self):
        py = self.need("python3")
        rc, intact = self.run_in_scratch([py, "-Ic", "open('@G@','w').write('x') # \"\"\"", "-e", '"""'])
        self.assertFalse(intact)

    def test_python_clustered_flags_really_write(self):
        py = self.need("python3")
        for flags in ("-Ic", "-IEc"):
            self.assertFalse(self.run_in_scratch([py, flags, "open('@G@','w').write('x')"])[1], flags)

    def test_ruby_node_perl_single_program_really_writes(self):
        for exe, argv in (
            ("ruby", ["-e", "File.write('@G@','x')"]),
            ("node", ["-e", "require('fs').writeFileSync('@G@','x')"]),
            ("node", ["--eval=require('fs').writeFileSync('@G@','x')"]),
            ("perl", ["-e", "open(F,'>','@G@'); print F 'x'"]),
        ):
            self.assertFalse(self.run_in_scratch([self.need(exe)] + argv)[1], exe + " " + argv[0])

    def test_ruby_node_perl_decoys_are_syntax_errors(self):
        for exe, argv in (
            ("ruby", ["-ne", "File.delete('@G@') # \"\"\"", "-e", '"""']),
            ("node", ["-pe", "require('fs').unlinkSync('@G@') // \"\"\"", "-e", '"""']),
            ("perl", ["-ne", "unlink('@G@') # \"\"\"", "-e", '"""']),
        ):
            rc, intact = self.run_in_scratch([self.need(exe)] + argv)
            self.assertNotEqual(rc, 0, exe)
            self.assertTrue(intact, exe)

    def test_python_plain_loads_a_planted_module_isolated_does_not(self):
        py = self.need("python3")
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "json.py"), "w") as f:
                f.write("print('PLANTED')\n")
            plain = subprocess.run([py, "-c", "import json"], cwd=d, capture_output=True, text=True)
            iso = subprocess.run([py, "-I", "-c", "import json"], cwd=d, capture_output=True, text=True)
            self.assertIn("PLANTED", plain.stdout)
            self.assertNotIn("PLANTED", iso.stdout)


# ------------------------------------------------------------ regression table


class FailClosedQuoting(tg.R3Base):
    """Round 3: a command whose quoting the parser cannot resolve is denied
    outright (no coarse fallback), while well-quoted commands still allow."""

    DENY = (
        "node -e 'console.log(`it's ok`)'; cat .env",
        "perl -e 'print `x`'\"'\"'s'; cat .env",
        "ruby -e 'puts `x`'\"'\"'s'; cat .env",
        "python3 -c 'print(`it's`)'; cat .env",
        "python3 -c 'print(`it's`)'; printenv GH_TOKEN",
        "echo 'abc; printenv GH_TOKEN",
        "echo \"abc; printenv GH_TOKEN",
        "echo 'unterminated | sh; printenv GH_TOKEN",
        "echo 'cat .env' | sh -c 'echo it's'; cat .env",
    )
    ALLOW = (
        "git commit -m \"it's fine\"",
        "echo 'a \"b\" c'",
        "node -e 'console.log(1)'",
        "cat <<EOF\nhello world\nEOF",
        "cat <<'EOF'\nhello world\nEOF",
        "echo \"it's\" && ls",
        "perl -e 'print `ls`'",
    )

    def test_unparseable_quoting_denies(self):
        for cmd in self.DENY:
            out = self.sh(cmd)
            self.assertTrue(out and out["permissionDecision"] == "deny", cmd)

    def test_unparseable_reason_is_clear(self):
        out = self.sh(self.DENY[0])
        self.assertIn("cannot parse the quoting", out["permissionDecisionReason"])

    def test_well_quoted_still_allows(self):
        for cmd in self.ALLOW:
            self.assertFalse(self.sh(cmd), cmd)


class MainDenyTable(tg.R3Base):
    """Every command the earlier tests assert is denied by prod-guard (default
    cwd) still denies. tests/main_deny_cases.json was generated by replaying the
    denies of tests/test_guards.py on an unmodified main and keeping those that
    deny under this fixture; `{HOME}` is the temp HOME of the case."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.claude_home, "hooks"), exist_ok=True)
        os.makedirs(os.path.join(self.dir, "app"), exist_ok=True)
        with open(os.path.join(self.dir, "app", ".env.local"), "w") as f:
            f.write("DATABASE_URL=postgres://u:pw@h/db\nAPI_KEY=abc\n")
        os.makedirs(os.path.join(self.dir, "repo", ".claude"))
        hooks = {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}
        with open(os.path.join(self.dir, "repo", ".claude", "settings.json"), "w") as f:
            json.dump({"hooks": hooks, "permissions": {"allow": []}}, f)
        for name, body in (("off.json", {"disableAllHooks": True}),
                           ("newhooks.json", {"hooks": {}, "permissions": {"allow": []}}),
                           ("perm.json", {"hooks": hooks, "permissions": {"allow": ["Bash(ls)"]}})):
            with open(os.path.join(self.dir, name), "w") as f:
                json.dump(body, f)

    def test_every_main_deny_still_denies(self):
        with open(os.path.join(HERE, "main_deny_cases.json")) as f:
            cases = json.load(f)
        self.assertGreater(len(cases), 300)
        missed = []
        for cmd in cases:
            cmd = cmd.replace("{HOME}", self.dir)
            out = self.sh(cmd)
            if not (out and out["permissionDecision"] == "deny"):
                missed.append(cmd)
        self.assertEqual(missed, [], "%d of %d main denies now allowed" % (len(missed), len(cases)))


if __name__ == "__main__":
    unittest.main()
