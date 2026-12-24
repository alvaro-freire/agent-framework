"""install.sh --launchd renders the merge-watch plist from CLAUDE_HOME. Nothing is loaded."""
import os
import plistlib
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class InstallLaunchd(unittest.TestCase):
    def render(self, claude_rel, flag="--launchd", label="MERGE_WATCH_LABEL"):
        tmp = tempfile.mkdtemp(prefix="il-test-")
        self.addCleanup(subprocess.run, ["rm", "-rf", tmp])
        home = os.path.join(tmp, "home")
        agents = os.path.join(tmp, "agents")
        claude = os.path.join(home, claude_rel)
        os.makedirs(home)
        env = dict(os.environ, HOME=home, LAUNCHD_DIR=agents, **{label: "com.example.mw-test"})
        env.pop("CLAUDE_HOME", None)
        if claude_rel != ".claude":
            env["CLAUDE_HOME"] = claude
        r = subprocess.run(["bash", os.path.join(ROOT, "install.sh"), flag, "--from-worktree"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("to load it, run: launchctl bootstrap", r.stdout)
        with open(os.path.join(agents, "com.example.mw-test.plist"), "rb") as f:
            raw = f.read()
        self.assertNotIn(b"__", raw)
        return home, claude, plistlib.loads(raw)

    def test_default_home_has_no_claude_home_env(self):
        home, claude, pl = self.render(".claude")
        self.assertEqual(pl["Label"], "com.example.mw-test")
        self.assertEqual(pl["ProgramArguments"][-1], claude + "/bin/merge-watch")
        self.assertEqual(pl["StandardOutPath"], claude + "/merge-watch.launchd.log")
        self.assertNotIn("CLAUDE_HOME", pl["EnvironmentVariables"])
        self.assertIn(home + "/.t3/bin", pl["EnvironmentVariables"]["PATH"])

    def test_slack_inbox_plist(self):
        home, claude, pl = self.render(".claude", "--slack-inbox", "SLACK_INBOX_LABEL")
        self.assertEqual(pl["ProgramArguments"][-2:], [claude + "/agent-framework/tools/slack-inbox", "tick"])
        self.assertEqual((pl["StartInterval"], pl["Umask"]), (60, 0o077))

    def test_custom_claude_home_is_used_and_passed_through(self):
        home, claude, pl = self.render("alt-claude")
        self.assertEqual(pl["ProgramArguments"][-1], claude + "/bin/merge-watch")
        self.assertEqual(pl["StandardErrorPath"], claude + "/merge-watch.launchd.log")
        self.assertEqual(pl["EnvironmentVariables"]["CLAUDE_HOME"], claude)
        self.assertNotIn("/.claude/", pl["ProgramArguments"][-1])


if __name__ == "__main__":
    unittest.main()
