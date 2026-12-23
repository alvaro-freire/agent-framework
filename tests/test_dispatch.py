"""Integration and policy tests against isolated homes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools" / "dispatch"
sys.path.insert(0, str(TOOLS))
import dispatch


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.db = dispatch.open_db()
        self.addCleanup(self.db.close)

    def cli(self, mode, request=None):
        return subprocess.run([sys.executable, TOOLS / "agent-dispatch", mode],
                              input=json.dumps(request), capture_output=True, text=True, check=True)

    def test_decisions(self):
        for i, (role, extra, action, alias) in enumerate([
            ("status", {}, "tool", None), ("unknown", {}, "manual", None),
            ("extract", {}, "spawn", "fast"), ("implement", {}, "spawn", "default"),
            ("implement", {"warm": True}, "inline", None),
            ("implement", {"duplicate": True}, "join", None),
            ("implement", {"risky": True, "warm": True}, "manual", None),
            ("implement", {"verified_failure": True}, "escalate", "reasoning"),
            ("design", {}, "spawn", "architect"), ("debug", {}, "spawn", "reasoning"),
            ("review", {"warm": True}, "manual", None),
            ("review", dict(vendor="claude", author_vendor="claude", fresh=True), "manual", None),
            ("review", dict(vendor="claude", author_vendor="codex", fresh=True,
                            duplicate=True), "spawn", "code-review"),
            ("review", dict(vendor="claude", author_vendor="claude", fresh=True,
                            lens="adversarial", risky=True), "spawn", "code-review")
        ]):
            with self.subTest(role=role, options=extra):
                res = dispatch.decide(self.db, dict(request_id=str(i), role=role, **extra))
                self.assertEqual((res["action"], res["alias"]), (action, alias))
                self.assertTrue(res["shadow"])

    def test_capacity_isolation_recovery_and_retry(self):
        def route(now, instance="a", key=None):
            return dispatch.decide(self.db, dict(request_id=key or str(now), role="implement",
                                                instance=instance), now)
        dispatch.capacity(self.db, dict(instance="a", state="throttled"), 100)
        self.assertEqual(route(90)["capacity"], "unknown")
        self.assertEqual(route(101)["action"], "queue")
        self.assertEqual(route(102, "b")["action"], "spawn")
        self.assertEqual(route(160)["capacity"], "probe-due")
        dispatch.capacity(self.db, dict(instance="a", state="exhausted"), 200)
        dispatch.capacity(self.db, dict(instance="a", state="available"), 199)
        self.assertEqual(route(3000)["action"], "queue")
        dispatch.capacity(self.db, dict(instance="a", state="available"), 3001)
        self.assertEqual(route(3002)["action"], "spawn")
        self.assertEqual(route(3002, key="101")["action"], "queue")

    def test_throttle_cannot_downgrade_exhaustion_or_replay_stale_recovery(self):
        def signal(state, ts):
            return dispatch.capacity(self.db, dict(instance="a", state=state), ts)["updated"]

        self.assertTrue(signal("exhausted", 100))
        self.assertTrue(signal("throttled", 120))
        self.assertFalse(signal("available", 110))
        self.assertEqual(self.db.execute("SELECT state,ts,until_ts FROM limits").fetchone(),
                         ("exhausted", 120, None))
        self.assertTrue(signal("available", 120))
        self.assertTrue(signal("throttled", 121))
        self.assertEqual(self.db.execute("SELECT state,ts,until_ts FROM limits").fetchone(),
                         ("throttled", 121, 181))

    def test_delayed_exhaustion_tracks_explicit_signals_across_throttles(self):
        def signal(state, ts):
            return dispatch.capacity(self.db, dict(instance="a", state=state), ts)["updated"]

        def current():
            return self.db.execute("SELECT state,ts,until_ts FROM limits").fetchone()

        self.assertTrue(signal("available", 110))
        self.assertTrue(signal("throttled", 120))
        self.assertFalse(signal("exhausted", 100))
        self.assertEqual(current(), ("throttled", 120, 180))
        self.assertTrue(signal("exhausted", 115))
        self.assertFalse(signal("exhausted", 113))
        self.assertFalse(signal("available", 114))
        self.assertEqual(current(), ("exhausted", 120, None))
        self.assertTrue(signal("available", 120))
        self.assertTrue(signal("throttled", 140))
        self.assertFalse(signal("available", 135))
        self.assertFalse(signal("exhausted", 130))
        self.assertEqual(current(), ("throttled", 140, 200))

    def test_delayed_throttle_behind_an_exhaustion_is_kept(self):
        def play(name, *signals):
            got = [dispatch.capacity(self.db, dict(instance=name, state=s, until=u), t)["updated"]
                   for s, t, u in signals]
            key = (dispatch._id(name),)
            return (got, self.db.execute("SELECT state,until_ts FROM limits WHERE instance=?", key).fetchone(),
                    self.db.execute("SELECT ts,until_ts FROM throttles WHERE instance=?", key).fetchall())
        quota, wait = ("exhausted", 110, 500), ("throttled", 100, 2000)
        end = (("exhausted", 500), [(100, 2000)])
        self.assertEqual(play("a", quota, wait), ([True, True], *end))
        self.assertEqual(play("b", wait, quota), ([True, True], *end))
        # An older throttle never replaces a newer one, nor comes back after a newer release.
        self.assertEqual(play("c", ("throttled", 120, 3000), quota, wait),
                         ([True, True, False], ("exhausted", 500), [(120, 3000)]))
        self.assertEqual(play("d", ("available", 105, None), quota, wait),
                         ([True, True, False], ("exhausted", 500), []))
        self.assertEqual(play("e", quota, wait, ("available", 130, None)), ([True] * 3, ("available", None), []))

    def test_legacy_capacity_without_explicit_history(self):
        for state in ("available", "throttled", "exhausted"):
            key = dispatch._id(state)
            with self.db:
                self.db.execute("INSERT INTO limits VALUES(?,120,?,180)", (key, state))
            dispatch.capacity(self.db, dict(instance=state, state="exhausted", until=160), 100)
            row = self.db.execute("SELECT state,ts,until_ts FROM limits WHERE instance=?", (key,))
            self.assertEqual(row.fetchone(), ("exhausted", 120, 180 if state == "exhausted" else 160))

    def test_concurrent_replays(self):
        def replay(_):
            db = dispatch.open_db()
            try:
                return dispatch.decide(db, {"request_id": "once"})
            finally:
                db.close()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(replay, range(16)))
        self.assertEqual(dispatch.summary(self.db)["routes"][0]["count"], 1)

    def test_unknown_launch_with_hard_limit_queues(self):
        self.cli("capacity", {"state": "exhausted", "instance": "a"})
        request = {"instance": "a", "request_id": "t3:1"}
        response = json.loads(self.cli("decide", request).stdout)
        self.assertEqual(response["source"], "history")
        self.assertEqual(response["action"], "queue")

    def test_outcome_and_summary(self):
        self.cli("decide", {"request_id": "one", "role": "implement", "effort": "high"})
        for _ in range(2):
            self.cli("outcome", {"request_id": "one", "result": "accepted", "fresh_tokens": 9})
        info = json.loads(self.cli("summary").stdout)
        self.assertEqual(info["routes"][0]["requested_effort"], "high")
        self.assertEqual(info["routes"][0]["effort"], "medium")
        self.assertEqual(info["outcomes"][0]["fresh_tokens"], 9)
        with self.assertRaises(ValueError):
            dispatch.outcome(self.db, dict(request_id="other", result="started"))
        with self.assertRaises(ValueError):
            dispatch.decide(self.db, dict(request_id="bad", warm="yes"))

    def test_observer_privacy_and_fail_open(self):
        secret = "sample-private-value"
        event = dict(tool_name="mcp__t3_code_direct__delegate_task", session_id=secret,
                     tool_use_id="one", tool_input=dict(role="implementation", task=secret,
                     target=dict(providerInstanceId=secret, options=[dict(id="effort", value="low")])))
        native = dict(event, tool_name="Agent", tool_use_id="two",
                      tool_input=dict(prompt=secret, subagent_type="reviewer", effort=secret))
        for payload in [event, event, native, None, {}, dict(event, tool_name="Bash")]:
            result = self.cli("observer", payload)
            self.assertEqual((result.stdout, result.stderr), ("", ""))
        rows = dispatch.summary(self.db)["routes"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["requested_effort"] for r in rows}, {"unknown", "low"})
        self.assertNotIn(secret, "\n".join(self.db.iterdump()))

    def test_event_window_and_shared_transcript(self):
        project = self.home / ".claude" / "projects" / "project"
        project.mkdir(parents=True)
        path = project / "one.jsonl"
        now = datetime.now(timezone.utc)
        def event(days):
            return json.dumps(dict(type="assistant", timestamp=(now + timedelta(days=days)).isoformat(),
                                   message=dict(id=str(days), usage=dict(input_tokens=42))))
        old = json.dumps(dict(type="user", timestamp=(now - timedelta(days=30)).isoformat(),
                              message=dict(content="Delegated task old private brief")))
        path.write_text("\n".join([old, event(-18), event(-1), event(-1), event(1), "{}"]))
        os.utime(path, (1, 1))
        (project / "two.jsonl").symlink_to(path)
        subprocess.run([sys.executable, ROOT / "skills/agent-usage-review/extract.py", self.home],
                       check=True, capture_output=True)
        sessions = json.loads((self.home / "sessions.json").read_text())
        self.assertEqual(len(sessions), 1)
        self.assertTrue(sessions[0]["child"])
        self.assertEqual(sessions[0]["tok"]["input_tokens"], 42)
        self.assertEqual((self.home / "prompts.txt").read_text(), "")

    def test_untimed_metadata_only_describes_eligible_sessions(self):
        project = self.home / ".claude" / "projects" / "project"
        project.mkdir(parents=True)
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(days=1)).isoformat()
        old = (now - timedelta(days=20)).isoformat()
        cost = dict(type="cost-state", startTime=123, totalCostUSD=0.1,
                    modelUsage={"default": {"inputTokens": 999}})
        metadata = [
            dict(type="permission-mode", permissionMode="default"),
            dict(type="user", message={"content": "private untimed"}),
            dict(type="assistant", message={"id": "untimed", "usage": {"input_tokens": 88}}),
            dict(type="ai-title", aiTitle="AI summary"), cost,
            dict(type="ai-title", timestamp=old, aiTitle="private previous"),
            dict(type="permission-mode", timestamp="invalid", permissionMode="private bad"),
            dict(type="cost-state", timestamp=old, totalCostUSD=80),
        ]
        for name, when in (("current", recent), ("custom", recent), ("old", old), ("none", None)):
            rows = metadata.copy()
            if when:
                rows.insert(1, dict(type="user", timestamp=when, message={"content": "recent"}))
            if name == "custom":
                rows.insert(0, dict(type="custom-title", customTitle="Manual title"))
            (project / (name + ".jsonl")).write_text("\n".join(map(json.dumps, rows)))
        result = subprocess.run([sys.executable, ROOT / "skills/agent-usage-review/extract.py", self.home],
                                check=True, capture_output=True, text=True)
        sessions = json.loads((self.home / "sessions.json").read_text())
        self.assertEqual(len(sessions), 2)
        self.assertEqual({s["title"] for s in sessions}, {"AI summary", "Manual title"})
        for session in sessions:
            self.assertEqual(session["first"], recent)
            self.assertEqual(session["last"], recent)
            self.assertEqual(session["mode"], {"default": 1})
            self.assertEqual(session["cost"], cost)
            self.assertEqual(session["tok"], {})
            self.assertEqual(session["prompts"], 1)
        for name in ("sessions.json", "prompts.txt", "dropped.txt"):
            self.assertNotIn("private", (self.home / name).read_text().replace(str(self.home), ""))
        self.assertNotIn("private untimed", result.stdout)
        self.assertNotIn("Manual title", result.stdout)
