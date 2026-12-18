"""Exercise the actual CLIs with a private offline wrapper and empty T3."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools/dispatch"


class ManagedHandoff(unittest.TestCase):
    def test_scoped_lifecycle(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        root = home / ".claude/dispatch"
        root.mkdir(mode=0o700, parents=True)
        pool = root / "pool.json"
        pool.write_text(json.dumps(dict(instances=[dict(id="codex_test", vendor="codex", slots=3)])))
        pool.chmod(0o600)
        path = home / ".t3/userdata/statev2.sqlite"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_runs(provider_instance_id,status,
                thread_id,ordinal,completed_at);
            CREATE TABLE orchestration_v2_projection_subagents(provider_instance_id,status,
                origin,thread_id,child_thread_id,completed_at);
        """)
        wrapper = root / "clef-shadow"
        wrapper.write_text(f"""#!{sys.executable}
import os, sys
os.execv(sys.executable, [sys.executable, "-IB", {str(TOOLS / "shadow")!r}, "request"])
""")
        wrapper.chmod(0o700)

        def call(tool, *args):
            catalog = {"codex_test": {"top": "t", "normal": "n"}}
            run = subprocess.run([sys.executable, "-IB", TOOLS / tool, *args], env={"HOME": tmp.name},
                                 input=json.dumps(catalog) if "--catalog" in args else "",
                                 text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)

        for role, mode in (("pm", "coordination"), ("implement", "isolated"), ("debug", "read-only")):
            key = "test-" + role
            opts = (role, key, "--risk", "risky", "--work-mode", mode, "--catalog")
            spawn = call("allocate", *opts)
            self.assertEqual(spawn["action"], "spawn")
            self.assertEqual(spawn["launch"]["target"], spawn["target"])
            self.assertNotIn("projectId", spawn["target"])
            self.assertEqual(spawn["launch"]["isolation"], "worktree" if role == "implement" else "shared")
            self.assertEqual(spawn["constraints"]["required_reviews"], 2)
            self.assertFalse(spawn["constraints"]["grants_permissions"])
            self.assertEqual(call("allocate", *opts)["action"], "join")
            self.assertEqual(call("allocate", role, key, "--risk", "small", "--catalog")["action"], "manual")
            self.assertTrue(call("allocate", "release", spawn["lease"])["released"])
            request = spawn["request_id"]
            if role == "debug":
                self.assertTrue(call("sample", "skip", request, "abandoned")["recorded"])
                continue
            child = "thread:delegated-task:command%3Amcp%3A123%3Adelegate-task%3A" + role
            self.assertTrue(call("sample", "handoff", request, "--released", "--non-sensitive",
                                 "--scope", "single", "--complexity", "complex", "--parent-tier", "top",
                                 "--parent-effort", "medium", "--child-thread-id", child)["sampled"])
            if role == "pm":
                self.assertTrue(call("sample", "outcome", request, "first_pass")["recorded"])
        pending = call("sample", "reconcile", "--apply")
        self.assertEqual(len(pending["pending"]), 1)
        self.assertEqual(pending["unsampled"], [])
        self.assertEqual(pending["recorded"], 0)
        self.assertNotIn("warning", pending)
