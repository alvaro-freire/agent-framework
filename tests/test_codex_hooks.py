"""End-to-end hook fixtures. Never read or edit live user configuration."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools/codex-hooks"
BRIDGE = ROOT / "hooks/codex-bridge.py"
DELEGATE = "mcp__t3_code_direct__delegate_task"
URL = "https://github.com/Innogando/k8s-infra/pull/1181"


def copied_installer(folder):
    repo = folder / "framework"
    for src in (CLI, BRIDGE):
        dst = repo / src.relative_to(ROOT)
        dst.parent.mkdir(parents=True)
        shutil.copy2(src, dst)
    return repo / CLI.relative_to(ROOT)


class CodexHooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.installer = copied_installer(self.home)
        self.env = {"HOME": tmp.name, "PATH": os.environ["PATH"], "T3CODE_THREAD_ID": "thread"}
        self.config = self.home / ".codex/hooks.json"
        self.state = self.home / ".claude/state/director/codex-test"
        self.state.parent.mkdir(parents=True)
        config = {name: {"enforce_from": "2020-01-01"} for name in
                  ("effort_guard", "prod_guard", "director_guard")}
        (self.home / ".claude/agent-framework.local.json").write_text(json.dumps({"guards": config}))

    def cli(self, option, expected=0):
        result = subprocess.run([self.installer, option], env=self.env, cwd=self.home, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, expected, result.stderr)

    def test_install_refuses_linked_worktree_before_writing(self):
        (self.installer.parents[1] / ".git").write_text("gitdir: /example/worktrees/linked\n")
        alias = self.home / "codex-hooks"
        alias.symlink_to(self.installer)
        self.installer = alias
        self.cli("--install", 2)
        self.assertFalse(self.config.parent.exists())
        self.config.parent.mkdir()
        self.config.write_text("{}")
        self.cli("--install", 2)
        self.assertEqual(self.config.read_text(), "{}")
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_append_and_check(self):
        self.cli("--check", 1)
        self.assertFalse(self.config.parent.exists())
        self.config.parent.mkdir()
        orca = {"matcher": "Bash", "hooks": [{"type": "command", "command": "orca"}]}
        self.config.write_text(json.dumps({"description": "local", "hooks": {"PreToolUse": [orca]}}))
        self.cli("--install")
        original = self.config.read_bytes()
        data = json.loads(original)
        self.assertEqual(data["description"], "local")
        self.assertEqual(data["hooks"]["PreToolUse"][0], orca)
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)
        self.cli("--check")
        self.cli("--install")
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_refuse_conflicts_and_symlinks(self):
        self.cli("--install")
        conflict = self.config.read_text().replace("codex-bridge.py", "other/codex-bridge.py")
        for invalid in [conflict, "invalid", '{"hooks":[]}', '{"hooks":{},"hooks":{}}']:
            self.config.write_text(invalid)
            self.cli("--install", 2)
            self.assertEqual(self.config.read_text(), invalid)
        self.config.unlink()
        self.config.symlink_to(self.home / "missing")
        self.cli("--install", 2)
        self.assertFalse((self.home / "missing").exists())

    def hook(self, event="PreToolUse", tool="Bash", inp=None, **extra):
        payload = dict(hook_event_name=event, session_id="test", tool_name=tool,
                       tool_input=inp or {}, cwd=str(extra.pop("cwd", self.home)), **extra)
        result = subprocess.run([sys.executable, "-I", BRIDGE, event], env=self.env, cwd=self.home,
                                input=json.dumps(payload), text=True, capture_output=True,
                                check=True, timeout=25)
        self.assertEqual(result.stderr, "")
        if result.stdout:
            decision = json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "deny")
            return decision["permissionDecisionReason"]

    def test_bash_and_mcp(self):
        self.assertIsNone(self.hook(inp={"command": "pwd"}))
        for command in ("git push origin main", "git push --force origin feature"):
            reason = self.hook(inp={"command": command})
            self.assertIn("approval required only for Ask-tier actions", reason)
            self.assertIn("Never-tier actions remain forbidden", reason)
            self.assertNotIn(command, reason)
        self.assertIn("guard-git", self.hook(tool="mcp__github__merge_pull_request"))
        self.assertIn("prod-guard", self.hook(inp={"command": "cat ~/.env # private-text"}))
        self.assertIn("effort-guard", self.hook(tool=DELEGATE, inp={
            "task": "test", "target": {"options": {"reasoning_effort": "high"}}}))
        self.assertTrue(self.hook(inp={"cmd": "pwd"}))
        self.hook("PostToolUse", "mcp__slack__send", {"text": "private-text"}, tool_response={})
        for name in ("hook-observe", "agent-actions"):
            self.assertNotIn("private-text", (self.home / (".claude/" + name + ".jsonl")).read_text())

    def test_round_limit_tells_codex_what_to_do(self):
        def review(n):
            return self.hook(tool=DELEGATE, inp={
                "task": f"You are the primary reviewer. private-text https://github.com/o/r/pull/7 head {n:040x}",
                "target": {"options": {"effort": "medium"}}})
        for n in (1, 2, 3):
            self.assertIsNone(review(n))
        reason = review(4)
        self.assertIn("Split it", reason)
        self.assertIn("'Extra round: <reason", reason)
        self.assertNotIn("private-text", reason)
        log = (self.home / ".claude/hook-observe.jsonl").read_text()
        self.assertIn('"pr": "o/r#7"', log)
        self.assertNotIn("private-text", log)

    def test_top_level_child_launch(self):
        self.assertIn("director-guard", self.hook(tool="mcp__t3_code__t3_thread_launch",
                                                inp={"message": "Act as the PM, taking over X"}))
        self.assertIn("director-guard", self.hook(tool="mcp__t3_code__create_threads",
                                                inp={"threads": [{"title": "X"}, {"title": "PM #12"}]}))
        self.assertIsNone(self.hook(tool=DELEGATE, inp={
            "task": "Act as the PM for X", "target": {"options": {"effort": "medium"}}}))

    def test_patch(self):
        patch = "*** Begin Patch\n*** Update File: app.py\n*** Move to: {}\n@@\n-a\n+b\n*** End Patch"
        for name in ("app2.py", ".codex/hooks.json", str(self.home / ".claude/hooks/guard-git.py")):
            reason = self.hook(tool="apply_patch", inp={"command": patch.format(name)})
            self.assertEqual(bool(reason), name != "app2.py")

    def test_patch_settings_relative_and_symlink_paths(self):
        project = self.home / "project"
        for folder, name in ((".claude", "settings.json"), (".codex", "hooks.json")):
            directory = project / folder
            directory.mkdir(parents=True)
            target = directory / name
            target.write_text("{}")
            alias = project / name
            alias.symlink_to(target)
            command = f"*** Begin Patch\n*** Update File: {name}\n@@\n-{{}}\n+{{ }}\n*** End Patch"
            for cwd in (directory, project):
                with self.subTest(cwd=cwd, name=name):
                    reason = self.hook(tool="apply_patch", cwd=cwd, inp={"command": command})
                    self.assertEqual(reason, "Cannot verify hook settings from a patch.")
            target.unlink()
            target.symlink_to(project / "ordinary.json")
            with self.subTest(cwd=directory, name=name, outward=True):
                reason = self.hook(tool="apply_patch", cwd=directory, inp={"command": command})
                self.assertEqual(reason, "Cannot verify hook settings from a patch.")

    def test_prompt_and_success_only_reset(self):
        self.hook("UserPromptSubmit", prompt="/direct task", source="system")
        self.hook("UserPromptSubmit", prompt="Quote\n/direct task")
        self.hook("UserPromptSubmit", prompt="$direct task", agent_id="child")
        self.assertFalse(self.state.exists())
        self.hook("UserPromptSubmit", prompt="$direct task")
        self.hook("UserPromptSubmit", prompt="/hands-on")
        self.hook(inp={"command": "touch app.py"})
        state = json.loads(self.state.read_text())
        self.assertEqual(state["own"], 1)
        self.assertEqual(state["hands_on"], 0)
        for response in ({}, {"isError": True, "taskId": "id"}, {"status": "failed", "taskId": "id"},
                         {"content": [{"type": "text", "text": '{"error":"failed"}'}]}):
            self.hook("PostToolUse", DELEGATE, tool_response=response)
            self.assertEqual(json.loads(self.state.read_text()), state)
        self.hook("PostToolUse", DELEGATE,
                  tool_response={"isError": False, "structuredContent": {"taskId": "id", "status": "starting"}})
        self.assertEqual(json.loads(self.state.read_text())["own"], 0)
        self.hook("UserPromptSubmit", prompt="/hands-on", source="user")
        self.assertGreater(json.loads(self.state.read_text())["hands_on"], 0)

    def test_merge_ask(self):
        inbox = self.home / ".claude/inbox"
        for response in (URL, {"stdout": URL}, {"exit_code": 1, "stdout": URL},
                         {"exit_code": 0, "stdout": URL + "\n" + URL},
                         {"exit_code": 0, "stdout": URL, "isError": True}):
            self.hook("PostToolUse", inp={"command": "gh pr create"}, tool_response=response)
            self.assertFalse(list(inbox.glob("*.md")))
        self.hook("PostToolUse", inp={"command": "gh pr create --draft"},
                  tool_response={"exit_code": 0, "stdout": URL})
        self.assertIn(URL, next(inbox.glob("*.md")).read_text())
