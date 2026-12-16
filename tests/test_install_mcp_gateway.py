"""install.sh --mcp-gateway copies the gateway templates, renders the plist, loads nothing."""
import json
import os
import plistlib
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TPL = os.path.join(ROOT, "templates", "mcp-gateway")


class InstallMcpGateway(unittest.TestCase):
    def run_install(self, home, *args):
        agents = os.path.join(home, "agents")
        env = dict(os.environ, HOME=home, LAUNCHD_DIR=agents, MCP_GATEWAY_LABEL="com.example.gw-test")
        env.pop("CLAUDE_HOME", None)
        r = subprocess.run(["bash", os.path.join(ROOT, "install.sh"), "--from-worktree", *args], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r, agents

    def test_renders_templates_and_loads_nothing(self):
        with tempfile.TemporaryDirectory(prefix="gw-test-") as home:
            r, agents = self.run_install(home, "--mcp-gateway")
            gw = os.path.join(home, ".mcp-gateway")
            self.assertIn("to load it, run: launchctl bootstrap", r.stdout)
            self.assertNotIn("loaded ", r.stdout)
            for name in ("run.sh", "register.sh", "new-claude-seat.sh"):
                self.assertTrue(os.stat(os.path.join(gw, name)).st_mode & stat.S_IXUSR, name)
            servers = json.load(open(os.path.join(gw, "servers.json")))["mcpServers"]
            self.assertEqual(set(servers), {"holded", "hubspot", "slack"})
            raw = open(os.path.join(gw, "servers.json")).read()
            self.assertNotIn("__", raw)
            self.assertIn(home + "/.mcp-gateway/auth", raw)
            tok = os.path.join(gw, "token")
            self.assertEqual(stat.S_IMODE(os.stat(tok).st_mode), 0o600)
            self.assertRegex(open(tok).read().strip(), r"^[0-9a-f]{64}$")
            self.assertNotIn(open(tok).read().strip(), r.stdout + r.stderr)
            with open(os.path.join(agents, "com.example.gw-test.plist"), "rb") as f:
                pl = plistlib.loads(f.read())
            self.assertEqual(pl["Label"], "com.example.gw-test")
            self.assertEqual(pl["ProgramArguments"], [gw + "/run.sh"])
            self.assertTrue(pl["KeepAlive"])

    def test_rerun_keeps_existing_files_and_token(self):
        with tempfile.TemporaryDirectory(prefix="gw-test-") as home:
            self.run_install(home, "--mcp-gateway")
            gw = os.path.join(home, ".mcp-gateway")
            tok = open(os.path.join(gw, "token")).read()
            with open(os.path.join(gw, "servers.json"), "w") as f:
                f.write('{"mcpServers": {}}')
            r, _ = self.run_install(home, "--mcp-gateway")
            self.assertEqual(open(os.path.join(gw, "token")).read(), tok)
            self.assertEqual(open(os.path.join(gw, "servers.json")).read(), '{"mcpServers": {}}')
            self.assertIn("keep   " + gw + "/servers.json", r.stdout)

    def test_default_install_does_not_touch_gateway(self):
        with tempfile.TemporaryDirectory(prefix="gw-test-") as home:
            self.run_install(home)
            self.assertFalse(os.path.exists(os.path.join(home, ".mcp-gateway")))

    def test_templates_carry_no_personal_or_secret_values(self):
        pat = re.compile(r"/Users/|@[a-z0-9-]+\.[a-z]{2,}|A0[A-Z0-9]{8,}|client_id\"\s*:\s*\"|xox[bpae]-|Bearer [A-Za-z0-9]{8,}")
        paths = [os.path.join(TPL, n) for n in os.listdir(TPL)]
        paths.append(os.path.join(ROOT, "templates", "launchd", "com.innogando.mcp-gateway.plist.example"))
        for p in paths:
            self.assertIsNone(pat.search(open(p).read()), p)


if __name__ == "__main__":
    unittest.main()
