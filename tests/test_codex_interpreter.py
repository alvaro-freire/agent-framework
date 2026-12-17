"""Interpreter selection and upgrades for Codex hook registrations."""
import json
from pathlib import Path
import runpy
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_codex_hooks import copied_installer


class CodexInterpreter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hooks = runpy.run_path(str(copied_installer(Path(tmp.name))))

    def test_prefers_matching_stable_path(self):
        for stable in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"):
            with self.subTest(path=stable), patch.object(sys, "executable", "/old/python3.13"), \
                    patch.object(Path, "samefile", side_effect=lambda path: path == stable):
                self.assertEqual(self.hooks["interpreter"](), stable)
        with patch.object(sys, "executable", "/other/python3"), \
                patch.object(Path, "samefile", side_effect=FileNotFoundError):
            self.assertEqual(self.hooks["interpreter"](), "/other/python3")

    def test_stale_python_replaced_in_place_only_on_install(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            config = home / "hooks.json"
            with patch.object(sys, "executable", "/older version/bin/python3.12"):
                self.assertEqual(self.hooks["update"](home, True), 0)
            data = json.loads(config.read_bytes())
            other = {"hooks": [{"type": "command", "command": "custom"}]}
            for groups in data["hooks"].values():
                groups.insert(0, other)
                groups.append(other)
            original = json.dumps(data)
            config.write_text(original)
            with patch.object(sys, "executable", "/new/python3"):
                self.assertEqual(self.hooks["update"](home, False), 1)
                self.assertEqual(config.read_text(), original)
                self.assertEqual(self.hooks["update"](home, True), 0)
                self.assertEqual(self.hooks["update"](home, False), 0)
            for event, groups in json.loads(config.read_bytes())["hooks"].items():
                self.assertEqual(groups, [other, self.hooks["registration"](event, "/new/python3"), other])

    def test_conflicts_cannot_be_migrated(self):
        event = "PreToolUse"
        for path in ("python3", "/tmp/other", "/tmp/python3-malicious", "/tmp/python2"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.hooks["merge"]({"hooks": {event: [self.hooks["registration"](event, path)]}})
        for change in ("timeout", "matcher", "suffix", "duplicate", "other_bridge"):
            groups = [self.hooks["registration"](event, "/old/python3")]
            handler = groups[0]["hooks"][0]
            if change == "timeout":
                handler["timeout"] += 1
            elif change == "matcher":
                groups[0]["matcher"] = "Bash"
            elif change == "suffix":
                handler["command"] += " && other"
            elif change == "duplicate":
                groups.append(groups[0])
            else:
                handler["command"] = shlex.join(["/old/python3", "-I", "/other/codex-bridge.py", event])
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.hooks["merge"]({"hooks": {event: groups}})
