"""Tests for hooks/limits.py. Run: python3 -m unittest discover -s tests"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "limits.py")


def run_hook(env, payload, *args):
    p = subprocess.run(
        [sys.executable, "-I", HOOK, *args],
        input=json.dumps(payload) if payload is not None else "",
        capture_output=True, text=True, env=env, timeout=10,
    )
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.env = dict(os.environ, CLAUDE_HOME=self.home,
                        AGENT_FRAMEWORK_CONFIG=os.path.join(self.home, "cfg.json"))
        self.transcript = os.path.join(self.home, "t.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def write_transcript(self, *usages, sidechain_last=None, pad=0):
        with open(self.transcript, "w") as f:
            if pad:
                f.write(json.dumps({"type": "user", "message": {"content": "x" * pad}}) + "\n")
            for u in usages:
                f.write(json.dumps({"type": "assistant", "isSidechain": False,
                                    "message": {"usage": {"input_tokens": 2,
                                                          "cache_read_input_tokens": u,
                                                          "cache_creation_input_tokens": 0,
                                                          "output_tokens": 0}}}) + "\n")
                f.write(json.dumps({"type": "user", "message": {"content": "ok"}}) + "\n")
            if sidechain_last:
                f.write(json.dumps({"type": "assistant", "isSidechain": True,
                                    "message": {"usage": {"input_tokens": sidechain_last}}}) + "\n")

    def post(self, sid="s1", **extra):
        payload = {"hook_event_name": "PostToolUse", "session_id": sid,
                   "transcript_path": self.transcript, "cwd": "/x/repo", "tool_name": "Bash"}
        payload.update(extra)
        return run_hook(self.env, payload)

    def director(self, sid):
        d = os.path.join(self.home, "state", "director")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, sid), "w").close()


class WakeNoteTests(Base):
    WAKES = (
        '[T3 Code: the agent in T3 thread "thread:x" sent this message, not the user.]\n\nDone.',
        '[T3 Code: scheduled task "scheduled-task:1" sent this prompt, not the user typing.]\n\nWake.',
        "Update on pull request #12 (https://github.com/o/r/pull/12), which T3 Code is watching:",
        "Pull request #12 (https://github.com/o/r/pull/12) was merged into main by x-y as 9c68732, "
        "so T3 Code stopped watching it.",
        "Delegated task node:delegated-task:command%3Amcp (PM) in child thread thread:x finished.",
        "Delegated tasks node:delegated-task:a, node:delegated-task:b reached terminal states.",
        "Pull request #12 (https://github.com/o/r/pull/12) was closed without merging, so T3 Code "
        "stopped watching it.",
        "T3 Code stopped watching pull request #12 (https://github.com/o/r/pull/12) because",
        "<task-notification>\n<task-id>b1</task-id>",
        # merge-watch as T3 delivers it, then bare
        "[T3 Code: this message came through T3 Code's tools, not from the user typing in this "
        "chat.]\n\n[merge-watch] PR https://github.com/o/r/pull/12 was MERGED at 10:00",
        "[merge-watch] PR https://github.com/o/r/pull/12 was MERGED at 10:00",
    )
    TYPED = (
        "yes, go", "", "what is left?",
        "Update on pull request 12 please",
        "Pull request #12 looks wrong, check it",
        "Delegated task or not, do it",
        "Pull request #12 (https://github.com/o/r/pull/12) is red, why?",
        "Update on pull request #12 (https://github.com/o/r/pull/12)?",
        "Pull request #12 (https://github.com/o/r/pull/12) was merged into main, is it live yet?",
        "Pull request #12 (https://github.com/o/r/pull/12) was closed, why?",
        "T3 Code stopped watching pull request #12 (https://github.com/o/r/pull/12), why?",
        "Delegated task node: why did it fail?",
        "[merge-watch] what is this message?",
        "<task-notification> what is this?",
        "[T3 Code: scheduled task did not run, why?",
        "see this:\n[T3 Code: the agent in T3 thread \"x\" sent this message, not the user.]",
        "why did I get <task-notification> in the chat?",
    )

    def submit(self, prompt, sid="d1", event="UserPromptSubmit", **extra):
        p = run_hook(self.env, {"hook_event_name": event, "session_id": sid, "cwd": "/x/repo",
                                "transcript_path": self.transcript, "prompt": prompt, **extra})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout else ""

    def test_director_gets_note_on_every_wake(self):
        self.director("d1")
        for prompt in self.WAKES * 2:  # not once: on every wake
            with self.subTest(prompt=prompt[:40]):
                note = self.submit(prompt)
                self.assertIn("`No news.`", note)
                for word in ("finished result (merged, live, or something they asked for)",
                             "a problem they would want to know about (such as a failed production deploy)",
                             "a decision only they can make and have not been asked yet",
                             "If the person writes during this turn or still waits for an "
                             "answer from you, answer them normally"):
                    self.assertIn(word, note)

    def test_typed_prompt_is_silent(self):
        self.director("d1")
        for prompt in self.TYPED:
            with self.subTest(prompt=prompt[:40]):
                self.assertEqual(self.submit(prompt), "")

    def test_missing_prompt_is_silent(self):
        self.director("d1")
        p = run_hook(self.env, {"hook_event_name": "UserPromptSubmit", "session_id": "d1"})
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_only_a_directors_main_session(self):
        self.director("d1")
        for prompt in self.WAKES:
            self.assertEqual(self.submit(prompt, sid="other"), "")
            self.assertEqual(self.submit(prompt, agent_id="a1"), "")
            self.assertEqual(self.submit(prompt, event="PostToolUse"), "")

    def test_keeps_the_context_note(self):
        self.director("d1")
        self.write_transcript(160_000)
        both = self.submit(self.WAKES[0])
        self.assertIn("director limit of 150k", both)
        self.assertIn("`No news.`", both)
        self.assertNotIn("director limit", self.submit(self.WAKES[0]))  # announced once

    def test_context_note_alone_on_typed_prompt(self):
        self.director("d1")
        self.write_transcript(160_000)
        note = self.submit("yes, go")
        self.assertIn("director limit of 150k", note)
        self.assertNotIn("No news", note)


class CompactNoteTests(Base):
    def start(self, source, **extra):
        return run_hook(self.env, {"hook_event_name": "SessionStart", "session_id": "s1",
                                   "source": source, **extra})

    def test_compact_returns_note(self):
        out = json.loads(self.start("compact").stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SessionStart")
        self.assertIn("re-read your handoff", out["additionalContext"])
        for word in ("stop", "fresh session", "new session", "resume", "restart"):
            self.assertNotIn(word, out["additionalContext"].lower())

    def test_other_sources_silent(self):
        for source in ("startup", "resume", "clear"):
            self.assertEqual(self.start(source).stdout, "", source)

    def test_subagent_silent(self):
        self.assertEqual(self.start("compact", agent_id="a1").stdout, "")


class ContextTests(Base):
    def test_below_limit_is_silent(self):
        self.write_transcript(120_000)
        p = self.post()
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")

    def test_default_limit_200k_once(self):
        self.write_transcript(150_000, 201_000)
        out = json.loads(self.post().stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn("Context 201k, past the 200k limit", out["additionalContext"])
        self.assertIn("keep working", out["additionalContext"])
        self.assertEqual(self.post().stdout, "")  # once per band

    def test_notes_never_tell_to_stop(self):
        self.director("d1")
        self.write_transcript(260_000)
        notes = [
            json.loads(self.post(sid=s).stdout)["hookSpecificOutput"]["additionalContext"]
            for s in ("d1", "plain")
        ]
        for note in notes:
            for word in ("stop", "fresh session", "new session", "resume", "restart"):
                self.assertNotIn(word, note.lower())

    def test_repeats_every_50k(self):
        self.write_transcript(205_000)
        self.assertTrue(self.post().stdout)
        self.write_transcript(240_000)
        self.assertEqual(self.post().stdout, "")
        self.write_transcript(252_000)
        self.assertIn("252k", self.post().stdout)

    def test_director_limit_150k(self):
        self.director("d1")
        self.write_transcript(160_000)
        out = json.loads(self.post(sid="d1").stdout)["hookSpecificOutput"]
        self.assertIn("director limit of 150k", out["additionalContext"])
        self.assertIn("handoff block", out["additionalContext"])
        self.assertIn("keep working", out["additionalContext"])
        self.assertEqual(self.post(sid="other").stdout, "")  # 160k < 200k for others

    def test_user_prompt_submit(self):
        self.write_transcript(210_000)
        p = run_hook(self.env, {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                                "transcript_path": self.transcript, "prompt": "hi"})
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")

    def test_subagent_skipped(self):
        self.write_transcript(300_000)
        self.assertEqual(self.post(agent_id="a1").stdout, "")

    def test_sidechain_usage_ignored(self):
        self.write_transcript(100_000, sidechain_last=500_000)
        self.assertEqual(self.post().stdout, "")

    def test_large_tail_still_found(self):
        self.write_transcript(220_000)
        with open(self.transcript, "a") as f:  # >256 KB after the last assistant line
            f.write(json.dumps({"type": "user", "message": {"content": "y" * 400_000}}) + "\n")
        self.assertIn("220k", self.post().stdout)

    def test_config_override(self):
        with open(self.env["AGENT_FRAMEWORK_CONFIG"], "w") as f:
            json.dump({"limits": {"context_k": {"default": 100}}}, f)
        self.write_transcript(110_000)
        self.assertIn("past the 100k limit", self.post().stdout)

    def compact(self, *usages):
        """Append a compact boundary, then optional post-compaction usages."""
        with open(self.transcript, "a") as f:
            f.write(json.dumps({"type": "system", "subtype": "compact_boundary",
                                "isSidechain": False, "content": "Conversation compacted"}) + "\n")
            f.write(json.dumps({"type": "user", "message": {"content": "summary"}}) + "\n")
            for u in usages:
                f.write(json.dumps({"type": "assistant", "isSidechain": False,
                                    "message": {"usage": {"input_tokens": 2,
                                                          "cache_read_input_tokens": u}}}) + "\n")

    def test_rearms_after_compaction(self):
        self.write_transcript(210_000)
        self.assertIn("210k", self.post().stdout)
        self.compact(70_000)
        self.assertEqual(self.post().stdout, "")  # under the limit: silent, mark reset
        with open(self.transcript, "a") as f:
            f.write(json.dumps({"type": "assistant", "isSidechain": False,
                                "message": {"usage": {"cache_read_input_tokens": 215_000}}}) + "\n")
        self.assertIn("215k", self.post().stdout)  # same session, past the limit again

    def test_rearms_when_context_drops_below_band(self):
        self.write_transcript(260_000)  # band 250
        self.assertIn("260k", self.post().stdout)
        self.write_transcript(230_000)  # dropped below 250 (still over 200): re-arm
        self.assertIn("230k", self.post().stdout)

    def test_no_stale_note_right_after_compact(self):
        self.write_transcript(210_000)
        self.compact()  # no assistant usage since the boundary yet
        self.assertEqual(self.post().stdout, "")
        self.compact(205_000)
        self.assertIn("205k", self.post().stdout)

    def test_fails_open(self):
        for payload in ("not json", ""):
            p = subprocess.run([sys.executable, "-I", HOOK], input=payload,
                               capture_output=True, text=True, env=self.env, timeout=10)
            self.assertEqual((p.returncode, p.stdout), (0, ""))
        p = self.post(transcript_path="/nonexistent")
        self.assertEqual((p.returncode, p.stdout), (0, ""))


class InflightTests(Base):
    def count(self, *args):
        p = run_hook(self.env, None, "--inflight", *args)
        return p.returncode, p.stdout

    def ev(self, event, sid, **extra):
        payload = {"hook_event_name": event, "session_id": sid, "cwd": "/x/repo"}
        payload.update(extra)
        return run_hook(self.env, payload)

    def test_lifecycle(self):
        self.ev("SessionStart", "s1")
        self.ev("SubagentStart", "s1", agent_id="a1", agent_type="reviewer")
        self.ev("SessionStart", "s2")
        rc, out = self.count()
        self.assertEqual(rc, 0)
        self.assertIn("3 live Claude runs (2 sessions, 1 subagents", out)
        self.ev("SubagentStop", "s1", agent_id="a1")
        self.ev("Stop", "s2")
        self.assertIn("1 live", self.count()[1])

    def test_directors_not_counted(self):
        self.director("d1")
        self.ev("SessionStart", "d1")
        self.ev("SubagentStart", "d1", agent_id="w1", agent_type="implementer")
        rc, out = self.count("--list")
        self.assertIn("1 live", out)
        self.assertIn("implementer", out)

    def test_cap_exit_code(self):
        with open(self.env["AGENT_FRAMEWORK_CONFIG"], "w") as f:
            json.dump({"limits": {"inflight_max": 2}}, f)
        self.ev("SessionStart", "s1")
        self.ev("SessionStart", "s2")
        rc, out = self.count()
        self.assertEqual(rc, 1)
        self.assertIn("FULL", out)

    def test_stale_runs_dropped(self):
        self.ev("SessionStart", "s1")
        path = os.path.join(self.home, "state", "claude-inflight", "s1")
        old = time.time() - 31 * 60
        os.utime(path, (old, old))
        self.assertIn("0 live", self.count()[1])
        self.assertFalse(os.path.exists(path))


class StopFailureTests(Base):
    def inbox(self):
        p = os.path.join(self.home, "inbox", time.strftime("%Y-%m-%d") + ".md")
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return f.read()

    def fail(self, error, sid="abcdef123456", msg="You've hit your limit · resets 6pm"):
        return run_hook(self.env, {"hook_event_name": "StopFailure", "session_id": sid,
                                   "cwd": "/x/my-repo/", "error": error,
                                   "last_assistant_message": msg})

    def test_rate_limit_appends_section(self):
        self.fail("rate_limit")
        text = self.inbox()
        self.assertIn("## Limits hit\n\n- ", text)
        self.assertIn("`rate_limit` · my-repo · session abcdef12 · You've hit your limit", text)

    def test_existing_inbox_kept_and_lines_grouped(self):
        os.makedirs(os.path.join(self.home, "inbox"))
        with open(os.path.join(self.home, "inbox", time.strftime("%Y-%m-%d") + ".md"), "w") as f:
            f.write("# Inbox\n\n1. Question? Default: yes.\n")
        self.fail("rate_limit", sid="one")
        with open(os.path.join(self.home, "inbox", time.strftime("%Y-%m-%d") + ".md"), "a") as f:
            f.write("\n## Later section\n\nkeep me\n")
        self.fail("billing_error", sid="two")
        text = self.inbox()
        self.assertTrue(text.startswith("# Inbox\n\n1. Question? Default: yes.\n\n## Limits hit\n"))
        sect = text.split("## Limits hit")[1].split("## Later section")[0]
        self.assertIn("session one", sect)
        self.assertIn("session two", sect)
        self.assertIn("keep me", text)
        self.assertEqual(text.count("## Limits hit"), 1)

    def test_other_errors_ignored(self):
        self.fail("overloaded")
        self.fail("server_error")
        self.assertIsNone(self.inbox())

    def test_removes_inflight_mark(self):
        run_hook(self.env, {"hook_event_name": "SessionStart", "session_id": "s9"})
        self.fail("rate_limit", sid="s9")
        self.assertFalse(os.path.exists(os.path.join(self.home, "state", "claude-inflight", "s9")))


if __name__ == "__main__":
    unittest.main()
