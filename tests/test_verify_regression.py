from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/verify-regression"


class Verify(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "base tree"
        self.fixed = self.base.with_name("fixed")
        for path in (self.base, self.fixed):
            path.mkdir()
            (path / "test.py").write_text("""
import sys
from pathlib import Path
assert sys.argv[1:] == ["one two", "$(false)"]
if Path("failure").exists():
    print(Path("failure").read_text(), file=sys.stderr)
    sys.exit(1)
""")
        (self.base / "failure").write_text("assertion failed")

    def check(self, success=False, fixed=None, executable=sys.executable):
        p = subprocess.run([TOOL, "--base", self.base, "--fixed", fixed or self.fixed,
                            "--expect", "assertion failed", "--", executable, "test.py",
                            "one two", "$(false)"], capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, success, p)
        self.assertNotIn("assertion failed", p.stdout + p.stderr)

    def test_literal_arguments(self):
        self.check(success=True)

    def test_base_must_reproduce(self):
        self.check(fixed=self.base)
        self.check(executable="./missing")
        (self.base / "failure").write_text("import error")
        self.check()
        (self.base / "failure").unlink()
        self.check()

    def test_fixed_must_pass(self):
        (self.fixed / "failure").write_text("assertion failed")
        self.check()
