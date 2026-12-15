"""director-guard: `python3 -I -` / `python3 -I -c` is free only when pysafe proves it safe."""

import os
import sys
import unittest
from importlib import util

HOOKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
spec = util.spec_from_file_location("dg_py", os.path.join(HOOKS, "director-guard.py"))
dg = util.module_from_spec(spec)
spec.loader.exec_module(dg)

INBOX = os.path.join(dg.CLAUDE, "inbox", "2026-12-11.md")
MEM = os.path.join(dg.CLAUDE, "projects", "p", "memory", "MEMORY.md")


def heredoc(code):
    return "python3 -I - <<'EOF'\n%s\nEOF" % code


def kind(cmd, cwd="/repo"):
    return dg.classify("Bash", {"command": cmd}, cwd)


class FreePython(unittest.TestCase):
    def free(self, cmd):
        self.assertEqual(kind(cmd), "free", cmd)

    def own(self, cmd):
        self.assertEqual(kind(cmd), "own", cmd)

    def test_literal_inbox_read_replace_write(self):
        self.free(heredoc(
            "p = %r\ns = open(p).read()\ns = s.replace('a', 'b')\nopen(p, 'w').write(s)" % INBOX))

    def test_expanduser_and_constants(self):
        self.free(heredoc(
            "import os\nd = '~/.claude/inbox'\np = os.path.join(os.path.expanduser(d), 'x.md')\n"
            "with open(p, 'a') as f:\n    f.write('hi')"))
        self.free(heredoc("import os, re\nprint(re.sub('a', 'b', open(os.path.expanduser('~/.claude/inbox/x')).read()))"))

    def test_pathlib_forms(self):
        self.free(heredoc(
            "from pathlib import Path\np = Path.home() / '.claude' / 'inbox' / 'x.md'\n"
            "p.write_text(p.read_text() + 'x')"))
        self.free(heredoc("import pathlib\nprint(pathlib.Path(%r).read_text())" % MEM))
        self.free(heredoc("from pathlib import Path\nPath('~/.claude/inbox/x.md').expanduser().write_text('x')"))

    def test_dash_c(self):
        self.free("python3 -I -c \"print(open('%s').read())\"" % INBOX)
        self.free("python -I -c 'import json; print(json.dumps({}))'")

    def test_json_datetime(self):
        self.free(heredoc(
            "import json, datetime, sys\nd = json.loads(open(%r).read())\n"
            "d['t'] = datetime.datetime.now().isoformat()\nsys.stdout.write(json.dumps(d))" % INBOX))

    def test_path_outside_free_dirs(self):
        self.own(heredoc("open('/repo/src/app.py').read()"))
        self.own(heredoc("open('%s/.ssh/config').read()" % dg.HOME))
        self.own(heredoc("open('%s/../settings.json').read()" % os.path.dirname(INBOX)))
        self.own(heredoc("from pathlib import Path\nPath.home().joinpath('.claude', 'settings.json').write_text('x')"))
        self.own(heredoc("from pathlib import Path\nPath('~/.claude/inbox/x').write_text('x')"))  # literal `~`

    def test_subprocess_and_system(self):
        self.own(heredoc("import subprocess\nsubprocess.run(['ls'])"))
        self.own(heredoc("import os\nos.system('ls')"))
        self.own(heredoc("import os\nos.popen('ls')"))
        self.own(heredoc("import os\nos.execv('/bin/ls', ['ls'])"))
        self.own(heredoc("import os\nos.spawnl(0, '/bin/ls')"))
        self.own(heredoc("import shutil\nshutil.rmtree('%s')" % os.path.dirname(INBOX)))
        self.own(heredoc("import os\nos.remove(%r)" % INBOX))
        self.own(heredoc("import os\nos.unlink(%r)" % INBOX))
        self.own(heredoc("import os\nos.rename(%r, %r)" % (INBOX, INBOX + "2")))
        self.own(heredoc("import os\nos.makedirs('/etc/x')"))
        self.own(heredoc("import os\nos.path.os.makedirs('/etc/x')"))

    def test_dynamic_code(self):
        for code in ("exec('1')", "eval('1')", "compile('1', 'x', 'exec')", "__import__('os')",
                     "getattr(__builtins__, 'open')('/etc/x')", "import re\nre.compile('x')",
                     "f = open\nf('/etc/x')", "g = print.__self__", "globals()"):
            self.own(heredoc(code))

    def test_argv_and_unresolvable(self):
        self.own(heredoc("import sys\nopen(sys.argv[1]).read()"))
        self.own("python3 -I -c \"import sys; open(sys.argv[1])\" %s" % INBOX)
        self.own(heredoc("open('x.md').read()"))                       # relative
        self.own(heredoc("import os\nopen(os.environ['P']).read()"))
        self.own(heredoc("p = input()\nopen(p).read()"))
        self.own(heredoc("for p in ['%s']:\n    open(p)" % INBOX))      # loop variable
        self.own(heredoc("p = %r\np = '/etc/x'\nopen(p)" % INBOX))       # assigned twice
        self.own(heredoc("from pathlib import Path\nfor p in Path.home().iterdir():\n    p.read_text()"))
        self.own(heredoc("import os\nos.chdir('%s')\nopen('a')" % os.path.dirname(INBOX)))

    def test_imports_outside_list(self):
        for code in ("import socket", "import urllib.request", "from os import system",
                     "import os as o", "from pathlib import *", "import pickle", "import importlib",
                     "import shutil", "import ctypes"):
            self.own(heredoc(code))

    def test_parse_error_and_constructs(self):
        self.own(heredoc("def ("))
        self.own(heredoc("def f():\n    pass"))
        self.own(heredoc("f = lambda: 1"))
        self.own(heredoc("class A: pass"))

    def test_other_invocations_stay_own(self):
        self.own("python3 script.py")
        self.own("python3 -m json.tool %s" % INBOX)
        self.own("python3 -I - %s <<'EOF'\nprint(1)\nEOF" % INBOX)
        self.own("python3 -I -c 'print(1)' arg")
        self.own("echo 'print(1)' | python3 -I -")
        self.own("env python3 -I -c 'print(1)'")
        self.own("/tmp/x/python3 -I -c 'print(1)'")
        self.own("python3 -I -")                                         # no script

    def test_shell_expansion_stays_own(self):
        self.own("python3 -I - <<EOF\nopen('%s/$X').read()\nEOF" % os.path.dirname(INBOX))
        self.own("python3 -I - <<EOF\nprint('`id`')\nEOF")
        self.own("python3 -I -c \"print('$(id)')\"")

    def test_redirects_and_chains_still_checked(self):
        self.own(heredoc("print(1)") .replace("python3 -I -", "python3 -I - > /repo/out.txt"))
        self.own(heredoc("print(1)") + "\nkubectl get pods")
        self.free(heredoc("print(1)") + "\nls")

    def test_bound_methods_stay_own(self):
        for code in (
            "from pathlib import Path\np = Path('/etc/x')\nw = p.write_text\nw('x')",
            "from pathlib import Path\np = Path('%s')\nlist(map(p.write_text, ['x']))" % INBOX,
            "from pathlib import Path\nsorted(['a'], key=Path('%s').read_text)" % INBOX,
            "import re\nfrom pathlib import Path\np = Path('%s')\nre.sub('.', p.read_text, 'a')" % INBOX,
            "from pathlib import Path\no = Path('/repo/a.py').open\no('w')",
            "f = open\nf('%s', 'w')" % INBOX,
        ):
            self.own(heredoc(code))

    def test_rebinding_stays_own(self):
        for code in (
            "p = %r\nmatch '~/.bashrc':\n    case p:\n        pass\nopen(p, 'w')" % INBOX,
            "p = %r\nif (p := '/etc/x'):\n    open(p, 'w')" % INBOX,
            "p = %r\nfor p in ['/etc/x']:\n    pass\nopen(p, 'w')" % INBOX,
            "p = %r\nwith open(%r) as p:\n    pass\nopen(p, 'w')" % (INBOX, INBOX),
            "p = %r\ntry:\n    pass\nexcept Exception as p:\n    pass\nopen(p, 'w')" % INBOX,
            "p = %r\nq = [p for p in ['/etc/x']]\nopen(p, 'w')" % INBOX,
            "p = %r\ndel p\nopen(p, 'w')" % INBOX,
            "p = %r\nglobal p\nopen(p, 'w')" % INBOX,
        ):
            self.own(heredoc(code))

    def test_cwd_and_env_prefixes(self):
        # plain python3 loads a module planted in a cwd the hook cannot see
        # (carried over from an earlier call): `-I` is the only free form
        self.own("cd /repo && python3 -c 'import json'")
        self.own("pushd /repo; python3 -c 'import json'")
        self.own("PYTHONPATH=/x python3 -c 'import json'")
        self.own("export PYTHONPATH=/x; python3 -c 'import json'")
        self.own("PYTHONPATH=/x python3 -I -c 'import json'")
        self.free("cd /repo && python3 -I -c 'import json'")
        self.free("python3 -I -c 'import json'")
        self.free("python3 -I - <<'EOF'\nimport json\nEOF")
        self.own("python3 -c 'import json'")
        self.own("python3 - <<'EOF'\nimport json\nEOF")
        self.own("python3 -c 'import json; print(1)'")

    def test_deny_message_points_to_edit_write(self):
        self.assertIn("Edit/Write", dg.DENY_MSG)


if __name__ == "__main__":
    unittest.main()
