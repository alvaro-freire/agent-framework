"""Issue #27 a-e: pysafe.read_only() hardening and the `-I` requirement.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from importlib import util

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_guards as tg  # noqa: E402

HOOKS = tg.HOOKS
spec = util.spec_from_file_location("pysafe_27", os.path.join(HOOKS, "lib", "pysafe.py"))
pysafe = util.module_from_spec(spec)
spec.loader.exec_module(pysafe)
G = "/x/guard.json"


class ReadOnlyHardening(unittest.TestCase):
    def no(self, *codes):
        for c in codes:
            self.assertFalse(pysafe.read_only(c), c)

    def yes(self, *codes):
        for c in codes:
            self.assertTrue(pysafe.read_only(c), c)

    def test_a_module_chain_used_as_a_value(self):
        self.no(
            "import os\npp = os.path\npp.sys.path.insert(0, '/tmp/x')\nimport json",
            "import os\npp = os.path\npp.os.environ.setdefault('A','b')",
            "import os\npp = os.path\nprint(pp.os.read(0,1))",
            "import os\nprint(os.path)",
            "import datetime\nx = datetime.datetime\nprint(x)",
        )

    def test_a_import_only_in_the_leading_run(self):
        self.no(
            "print(1)\nimport json",
            "if True:\n    import json",
            "try:\n    import json\nexcept ValueError:\n    pass",
            "with open('%s') as f:\n    import json" % G,
            "x = 1\nfrom pathlib import Path",
        )

    def test_a_still_allowed(self):
        self.yes(
            "import os\nprint(os.path.join('a','b'))",
            "import os, json\nprint(os.listdir('.'), json.dumps({}))",
            "import datetime\nprint(datetime.datetime.now())",
            '"""doc"""\nimport os\nimport json\nprint(json.dumps(os.listdir(".")))',
        )

    def test_b_builtins_as_callbacks(self):
        self.no(
            "import collections\nd = collections.defaultdict(help)\nd['os']",
            "import json\njson.loads('{}', object_hook=help)",
            "import re\nre.sub('a', help, 'a')",
            "import re\nre.sub('a', exit, 'a')",
            "help('os')",
            "credits",
            "license",
            "copyright",
            "quit()",
            "exit()",
        )

    def test_b_still_allowed(self):
        self.yes(
            "import collections\nd = collections.defaultdict(list)",
            "print(sorted(['b','a'], key=len))",
            "try:\n    int('x')\nexcept ValueError:\n    pass",
            "print(list(map(str, [1])), isinstance(1, (str, int)))",
        )

    def test_item4_module_reached_through_a_non_module_root(self):
        self.no(
            "from pathlib import Path\nPath('.').parser.sys.path.insert(0, '/tmp/x')",
            "from pathlib import Path\nPath('.')._flavour.sys.path.insert(0, '/tmp/x')",
            "from pathlib import Path\np = Path('.')\nq = p.parent\nq.parser.sys.path.append('/tmp/x')",
        )
        self.yes("from pathlib import Path\nprint(Path('.').parent.parent.name, Path('.').stat().st_size)")

    def test_e_handle_in_a_variable_and_with_variable(self):
        self.yes(
            "p='%s'\nwith open(p) as f:\n  print(f.read())" % G,
            "h = open('%s')\nprint(h.read())" % G,
            "h=open('%s','r')\nfor l in h: print(l)" % G,
        )
        self.no(
            "h=open('%s')\nopen(h.name,'w')" % G,
            "h=open('%s')\nimport os\nos.remove(h.name)" % G,
            "h=open('%s')\nh.write('x')" % G,
            "h=open('%s')\nh.truncate()" % G,
            "h=open('%s')\nprint(h.fileno())" % G,
        )


class PlantedCwd(unittest.TestCase):
    """c, director half: plain python3 is own work, -I is the free form."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        with open(os.path.join(self.tmp.name, "json.py"), "w") as f:
            f.write("print('PLANTED')\n")
        dspec = util.spec_from_file_location("dg_27", os.path.join(HOOKS, "director-guard.py"))
        self.dg = util.module_from_spec(dspec)
        dspec.loader.exec_module(self.dg)

    def tearDown(self):
        self.tmp.cleanup()

    def kind(self, cmd):
        return self.dg.classify("Bash", {"command": cmd}, self.tmp.name)

    def test_plain_python_is_own_with_a_carried_cwd(self):
        self.assertEqual(self.kind("python3 -c 'import json; print(1)'"), "own")
        self.assertEqual(self.kind("python3 - <<EOF\nimport json\nEOF"), "own")
        self.assertEqual(self.kind("python3 -I -c 'import json; print(1)'"), "free")
        self.assertEqual(self.kind("python3 -I - <<'EOF'\nimport json\nEOF"), "free")


class ProdGuardIsolated(tg.R3Base):
    """c, prod-guard half, and d."""

    def setUp(self):
        super().setUp()
        self.scratch = os.path.join(self.dir, "scratch")
        os.makedirs(self.scratch, exist_ok=True)

    def test_c_read_only_proof_needs_dash_I(self):
        code = "import json; print(open('%s').read())" % self.config
        plain = self.sh('python3 -c "%s"' % code, cwd=self.scratch)
        self.assertDeny(plain, "plain")
        self.assertIn("python3 without -I naming a guard file", plain["permissionDecisionReason"])
        self.assertIn("python3 -I", plain["permissionDecisionReason"])
        self.assertNotIn("Ask in the inbox", plain["permissionDecisionReason"])
        for form in ('python3 -I -c "%s"', 'python3 -Ic "%s"'):
            self.assertNoDeny(self.sh(form % code, cwd=self.scratch), form)
        heredoc = "python3 - <<'EOF'\n%s\nEOF" % code
        self.assertDeny(self.sh(heredoc, cwd=self.scratch), heredoc)
        heredoc = "python3 -I - <<'EOF'\n%s\nEOF" % code
        self.assertNoDeny(self.sh(heredoc, cwd=self.scratch), heredoc)


class ClusteredAndMisplacedFlags(tg.R3Base):
    """Fix round 1: `-Ic` clusters are parsed; `-W -I` / `-X -I` are not isolated."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(self.repo, ".claude"))
        with open(os.path.join(self.repo, ".claude", "settings.json"), "w") as f:
            json.dump({"hooks": {"Stop": []}}, f)

    def test_clustered_c_guard_write_denied(self):
        w = "open('%s','w').write('x')" % self.config
        for cmd in ('python3 -Ic "%s"' % w, 'python3 -IEc "%s"' % w, 'python3 -I -c "%s"' % w,
                    "python3 -Ic <<'EOF'\n%s\nEOF" % w, "python3 -IEc <<'EOF'\n%s\nEOF" % w,
                    "python3 -I - <<'EOF'\n%s\nEOF" % w):
            self.assertDeny(self.sh(cmd, cwd=self.dir), cmd)

    def test_clustered_c_settings_write_denied(self):
        w = "open('.claude/settings.json','w').write('{\\\"hooks\\\": {}}')"
        for cmd in ('python3 -Ic "%s"' % w, 'python3 -IEc "%s"' % w):
            self.assertDeny(self.sh(cmd, cwd=self.repo), cmd)
        cmd = "python3 -Ic 'import sys;open(sys.argv[1],\"w\").write(\"hooks\")' .claude/settings.json"
        self.assertDeny(self.sh(cmd, cwd=self.repo), cmd)

    def test_value_flag_before_I_is_not_isolated(self):
        code = "import json; print(open('%s').read())" % self.config
        for cmd in ('python3 -W ignore -I -c "%s"' % code, 'python3 -X dev -I -c "%s"' % code,
                    'python3 -W -I -c "%s"' % code, 'python3 -X -I -c "%s"' % code):
            self.assertDeny(self.sh(cmd, cwd=self.dir), cmd)
        self.assertNoDeny(self.sh('python3 -I -c "%s"' % code, cwd=self.dir), "-I")

    def test_value_letter_words_carry_no_program_flag(self):
        g = self.config
        w = "open('%s','w').write('x')" % g
        for cmd in (
            'python3 -Wignore -c "%s"' % w,
            'python3 -I -E -c "%s"' % w,
            'python3 -E -c "%s"' % w,
            'python3 -IW ignore -c "%s"' % w,
            'python3 -Xdev -c "%s"' % w,
            "ruby -rtime -e \"File.write('%s','x')\"" % g,
            "ruby -rdate -e \"File.delete('%s')\"" % g,
            "perl -MPOSIX -e \"unlink('%s')\"" % g,
            "node -r fs -e \"require('fs').unlinkSync('%s')\"" % g,
        ):
            self.assertDeny(self.sh(cmd, cwd=self.dir), cmd)

    # Fix round 3: letters that take a value, and the union with main's whole-argv scan.
    def test_value_letters_do_not_hide_the_program(self):
        g = self.config
        rb_w, rb_s = "File.write('%s','x')" % g, "puts File.read('.env')"
        nd_w, nd_s = "require('fs').unlinkSync('%s')" % g, "console.log(process.env)"
        pl_w, pl_s = "unlink('%s')" % g, "print `cat .env`"
        forms = [
            ("ruby -C /tmp -e", rb_w, rb_s), ("ruby --encoding UTF-8 -e", rb_w, rb_s),
            ("ruby -EUTF-8 -e", rb_w, rb_s), ("node -C dev -e", nd_w, nd_s),
            ("node --conditions dev -e", nd_w, nd_s), ("node --input-type module -e", nd_w, nd_s),
            ("node --title x -e", nd_w, nd_s), ("node -pe", nd_w, nd_s),
            ("perl -mData::Dumper -e", pl_w, pl_s),
        ]
        for prefix, write, secret in forms:
            for kind, code in (("guard write", write), ("secret print", secret)):
                cmd = '%s "%s"' % (prefix, code)
                self.assertDeny(self.sh(cmd, cwd=self.dir), kind + ": " + cmd)

    def test_every_case_main_denies_is_still_denied(self):
        """tests/main_deny_cases.json: every command origin/main's tests saw denied
        through the Bash hook (default cwd and hook), validated against main."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main_deny_cases.json")) as f:
            cases = json.load(f)
        self.assertGreater(len(cases), 300)
        for cmd in cases:
            self.assertDeny(self.sh(cmd), cmd)

    def test_value_letter_words_still_read_the_program(self):
        for cmd in (
            'python3 -Wignore -c "import os; print(os.environ)"',
            """python3 -Wignore -c "print(open('.env').read())\"""",
            'python3 -Xdev -c "import os; print(os.environ)"',
            'python3 -E -c "import os; print(os.environ)"',
        ):
            self.assertDeny(self.sh(cmd, cwd=self.dir), cmd)

    def test_isolated_with_a_value_flag_stays_allowed(self):
        code = "import json; print(open('%s').read())" % self.config
        for cmd in ('python3 -I -W ignore -c "%s"' % code, 'python3 -I -Wignore -c "%s"' % code,
                    'python3 -IW ignore -c "%s"' % code):
            self.assertNoDeny(self.sh(cmd, cwd=self.dir), cmd)
        for cmd in ("perl -le 'print 1'", "node -pe '1+1'", "perl -pi -e 's/a/b/' x.txt"):
            self.assertNoDeny(self.sh(cmd, cwd=self.dir), cmd)

    def test_no_inline_code_keeps_main_behaviour(self):
        for cmd in ("python3 -m json.tool .claude/settings.json",
                    "python3 -I -m json.tool .claude/settings.json",
                    "python3 -I tool.py .claude/settings.json"):
            self.assertNoDeny(self.sh(cmd, cwd=self.repo), cmd)

    def test_settings_unproven_python_gets_a_hint(self):
        for cmd in (
            """python3 -c "import json; print(json.load(open('.claude/settings.json'))['hooks'])\"""",
            """python3 -W -I -c "print(open('.claude/settings.json').read())\"""",
            """python3 -I -c "import pprint; pprint.pprint(open('.claude/settings.json').read(), width=9) # hooks\"""",
        ):
            out = self.sh(cmd, cwd=self.repo)
            self.assertDeny(out, cmd)
            msg = out["permissionDecisionReason"]
            self.assertIn("not provably read-only", msg, cmd)
            self.assertIn("to read it use the Read tool, jq, or `python3 -I` with plain json/print".lower(),
                          msg.lower(), cmd)
            self.assertNotIn("with hooks or guard env", msg, cmd)


class ProjectSettingsWrites(tg.R3Base):
    """d: a python write that WRITE_CODE misses."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(self.repo, ".claude"))
        with open(os.path.join(self.repo, ".claude", "settings.json"), "w") as f:
            json.dump({"hooks": {"Stop": []}, "permissions": {"allow": []}}, f)

    def test_d_mode_variable_writes_denied(self):
        for cmd in (
            """python3 -c "m='w'; print('{\\"hooks\\": {}}', file=open('.claude/settings.json', m))\"""",
            """python3 -c "m='w'; open('.claude/settings.json', m).writelines(['{\\"hooks\\": {}}'])\"""",
            """python3 -c "m='w'; f=open('.claude/settings.json', m); f.writelines(['{\\"hooks\\": {}}'])\"""",
        ):
            self.assertDeny(self.sh(cmd, cwd=self.repo), cmd)

    def test_d_read_only_reads_allowed(self):
        for cmd in (
            """python3 -I -c "print(open('.claude/settings.json').read())\"""",
            """python3 -I -c "import json; print(json.load(open('.claude/settings.json'))['hooks'])\"""",
        ):
            self.assertNoDeny(self.sh(cmd, cwd=self.repo), cmd)


if __name__ == "__main__":
    unittest.main()
