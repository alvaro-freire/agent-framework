"""Exercise the actual CLI with private source files and an empty HOME."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ProviderSync(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve() / "framework"
        self.home = self.repo.parent / "private home"
        self.home.mkdir()
        for folder in ("skills", "agents"):
            shutil.copytree(ROOT / folder, self.repo / folder)
        for file in ("install.sh", "tools/provider-sync", "templates/provider-common.md"):
            (self.repo / file).parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(ROOT / file, self.repo / file)
        self.codex = self.home / ".codex"
        self.agents = self.codex / "agents"
        self.rules = self.codex / "AGENTS.md"
        self.claude = self.home / ".claude/CLAUDE.md"
        self.skills = self.home / ".agents/skills"
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.home))

    def sync(self, *args, status=0):
        proc = subprocess.run([self.repo / "tools/provider-sync", *args], env=self.env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, status, proc.stderr + proc.stdout)
        return proc.stdout

    def test_isolated_install_and_check(self):
        self.sync("--check", status=1)
        self.assertEqual(list(self.home.iterdir()), [])
        self.sync("--install")
        self.sync("--check")
        self.sync("--check", "--claude-links", status=1)
        for folder in ("hooks", "bin"):
            (self.repo / folder).mkdir()
            (self.repo / folder / "test").touch()
        subprocess.run([self.repo / "install.sh"], env=self.env, check=True, capture_output=True)
        self.sync("--check", "--claude-links")
        (self.home / ".claude/hooks/test").unlink()
        self.sync("--check", "--claude-links", status=1)
        self.assertEqual(self.sync("--install"), "")
        self.assertEqual(self.claude.read_bytes(), self.rules.read_bytes())
        sources = list((self.repo / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(sources), 7)
        for file in sources:
            self.assertEqual((self.skills / file.parent.name).resolve(), file.parent)
        for name in ("reviewer", "scout", "implementer"):
            data = (self.agents / (name + ".toml")).read_text()
            fields = {k: json.loads(v) for k, v in
                      (line.split(" = ", 1) for line in data.splitlines()[1:])}
            self.assertEqual(fields["name"], name)
            self.assertTrue(fields["description"])
            self.assertTrue(fields["developer_instructions"])
            if name == "implementer":
                instructions = " ".join(fields["developer_instructions"].split())
                for check in ("git rev-parse --show-toplevel", "assigned checkout",
                              "Verify the remote owner/repo",
                              "`git rev-parse HEAD` with the expected base commit",
                              "stop before writing and report to the PM"):
                    self.assertIn(check, instructions)
            self.assertNotIn("CLAUDE.md", data)
            self.assertNotIn("model", fields)
            self.assertEqual(fields.get("sandbox_mode"), None if name == "implementer" else "read-only")

    def test_preserve_private_content_and_update(self):
        self.agents.mkdir(parents=True)
        custom = self.agents / "custom.toml"
        custom.write_text("custom")
        self.rules.write_bytes(b"first\r\nsecond")
        self.rules.chmod(0o640)
        self.sync("--install")
        before = self.rules.read_bytes() + b"last\r\n"
        self.rules.write_bytes(before)
        (self.repo / "templates/provider-common.md").write_text("new policy")
        with (self.repo / "agents/scout.md").open("a") as out:
            out.write('new "instructions"')
        drift = self.sync("--check", status=1)
        self.assertIn("scout.toml", drift)
        self.assertEqual(self.rules.read_bytes(), before)
        self.sync("--install")
        self.sync("--check")
        self.assertEqual(self.rules.read_bytes(), b"first\r\nsecond\n" + self.claude.read_bytes() + b"last\r\n")
        self.assertIn("new policy", self.rules.read_text())
        self.assertEqual(self.rules.stat().st_mode & 0o777, 0o640)
        self.assertEqual(custom.read_text(), "custom")

    def test_malformed_blocks_are_never_rewritten(self):
        self.codex.mkdir()
        begin, end = "<!-- agent-framework:begin -->", "<!-- agent-framework:end -->"
        for text in (begin, end, end + begin, begin + begin + end, "mine " + begin + "\n" + end):
            self.rules.write_text(text)
            self.sync("--install", status=2)
            self.assertEqual(self.rules.read_text(), text)
            self.assertFalse(self.skills.exists())

    def test_foreign_agent_and_links_fail_before_writing(self):
        self.agents.mkdir(parents=True)
        scout = self.agents / "scout.toml"
        scout.write_text("mine")
        self.sync("--install", status=2)
        self.assertFalse(self.skills.exists())
        self.assertFalse(self.rules.exists())
        self.assertEqual(scout.read_text(), "mine")
        scout.unlink()
        self.rules.symlink_to(scout)
        self.sync("--install", status=2)
        self.rules.unlink()
        self.skills.mkdir(parents=True)
        (self.skills / "direct").symlink_to(self.repo)
        self.sync("--install", status=2)
        self.assertFalse(self.claude.exists())

    def test_bad_source_and_worktree(self):
        marker = self.repo / ".git"
        marker.touch()
        self.sync("--install", status=2)
        marker.unlink()
        (self.repo / "agents/scout.md").write_text("invalid")
        self.sync("--install", status=2)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_optional_private_rules(self):
        self.sync("--install")
        local = self.claude.with_name("provider-common.local.md")
        local.write_text("personal rule")
        local.chmod(0o644)
        self.sync("--install", status=2)
        local.chmod(0o600)
        self.rules.chmod(0o644)
        self.sync("--check", status=1)
        self.sync("--install")
        for path in (self.claude, self.rules):
            self.assertIn("personal rule", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        local.write_text("updated rule")
        self.sync("--check", status=1)
        self.sync("--install")
        self.sync("--check")
        self.assertIn("updated rule", self.rules.read_text())
        local.write_text("<!-- agent-framework:begin -->")
        self.sync("--install", status=2)
        local.unlink()
        local.symlink_to(self.claude)
        self.sync("--check", status=2)
        local.unlink()
        self.sync("--install")
        self.assertNotIn("updated rule", self.rules.read_text())
