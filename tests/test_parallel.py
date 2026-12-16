"""Run the CLI only against tiny isolated projects, never recursively."""
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


class Parallel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tools").mkdir()
        (self.root / "tests").mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / "tools/test-parallel", self.root / "tools")
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "commit.gpgSign=false", "-c", "user.name=Tests",
                                        "-c", "user.email=t@example.org",
                                        *args], cwd=self.root, text=True).strip()

    def fixture(self, source, success=False):
        file = "tests/test_sample.py"
        (self.root / file).write_text("import unittest, os\n" + textwrap.dedent(source))
        self.git("add", "--", file, "tools/test-parallel")
        self.git("commit", "-qm", "test")
        p = subprocess.run([sys.executable, "-B", "tools/test-parallel", "-j", "2"],
                           cwd=self.root, text=True, capture_output=True, timeout=30)
        self.assertNotIn("sensitive", p.stdout + p.stderr)
        self.assertLess(len(p.stdout + p.stderr), 4096)
        self.assertEqual(p.returncode, 0 if success else 1, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_module_and_class_fixtures(self):
        out = self.fixture("""
            print("sensitive" * 10000)
            seen = []
            def setUpModule(): seen.append("start")
            class A(unittest.TestCase):
                @classmethod
                def setUpClass(cls): seen.append("class")
                def test_a(self): seen.append("a")
                def test_b(self): seen.append("b")
            class B(unittest.TestCase):
                def test_c(self): seen.append("c")
            def tearDownModule():
                if seen != ["start", "class", "a", "b", "c"]: raise RuntimeError(seen)
        """, True)
        self.assertIn("tests=3", out)
        self.assertIn("groups=1", out)
        self.assertIn("clean=yes", out)
        self.assertIn(self.git("rev-parse", "HEAD"), out)

    def test_failures_and_skips(self):
        out = self.fixture("""
            class A(unittest.TestCase):
                def test_bad(self): self.fail("sensitive")
            class B(unittest.TestCase):
                def test_skip(self): self.skipTest("sensitive")
        """)
        self.assertIn("test_sample.A.test_bad", out)
        self.assertIn("skips=1", out)

    def test_fixture_skip_is_not_a_pass(self):
        out = self.fixture("""
            class A(unittest.TestCase):
                @classmethod
                def setUpClass(cls): raise unittest.SkipTest("sensitive")
                def test_a(self): pass
        """)
        self.assertIn("skips=1", out)
        self.assertIn("tests=0 expected=1", out)

    def test_incomplete_worker_or_missing_case(self):
        for body in ("def test_a(self): os._exit(0)", "def test_a(self): pass\n    def run(self, result): return result"):
            with self.subTest(body=body):
                self.fixture("class A(unittest.TestCase):\n    " + body)

    def test_duplicate_and_discovery_errors(self):
        self.fixture("""
            class A(unittest.TestCase):
                def test_a(self): pass
            def load_tests(loader, tests, pattern):
                return unittest.TestSuite([tests, tests])
        """)
        self.fixture("raise ImportError('sensitive')")
        self.fixture("# no tests")

    def test_changed_checkout(self):
        self.git("config", "status.showUntrackedFiles", "no")
        self.fixture("""
            class A(unittest.TestCase):
                def test_change(self):
                    with open("drift", "w") as f: f.write("changed")
        """)
