"""Tests for bin/merge-watch and bin/merge-ask with gh and t3 stubbed by scripts in a temp dir
and a temp CLAUDE_HOME. Run: python3 -m unittest discover -s tests"""

import datetime
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin")
WATCH = os.path.join(BIN, "merge-watch")
ASK = os.path.join(BIN, "merge-ask")

GH = r'''#!/bin/sh
# gh pr view <url> --json ... : answers $STUB/prs/<url, / and : -> _>.json, else fails.
echo "$*" >> "$STUB/gh.calls"
[ -f "$STUB/gh_down" ] && { echo "gh: network down" >&2; exit 1; }
f="$STUB/prs/$(echo "$3" | tr '/:' '__').json"
[ -f "$f" ] || { echo "no such PR" >&2; exit 1; }
cat "$f"
'''

T3 = r'''#!/bin/sh
# thread show --json --messages 1 <id> | thread send <id> <msg>
if [ "$2" = show ]; then
  id="$6"
  [ -f "$STUB/down" ] && { echo "No running T3 Code server uses x. Start T3 Code, then retry." >&2; exit 1; }
  [ -f "$STUB/dead/$id" ] && { echo "Thread $id is no longer available." >&2; exit 1; }
  [ -f "$STUB/archived/$id" ] && { echo '{"thread":{"archived":true}}'; exit 0; }
  echo '{"thread":{"archived":false}}'; exit 0
fi
if [ "$2" = send ]; then
  [ -f "$STUB/sendfail" ] && { echo "send failed" >&2; exit 1; }
  printf '%s\t%s\n' "$3" "$4" >> "$STUB/sent.log"; exit 0
fi
exit 2
'''

PR = "https://github.com/acme/repo/pull/7"
PR2 = "https://github.com/acme/repo/pull/8"
SHA = "6ea7dff1c0de4a1f93b2f5d7a8e9b0c1d2e3f405"
THREAD = "thread:delegated-task:command%3Amcp%3Adb1275b3%3Adelegate-task%3A848391cb"
FALLBACK = "cf0960df-f27c-4a81-b31e-3fb8ff75fb92"


def asked(days=0):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%MZ")


def ask_line(pr=PR, thread=THREAD, fallback=None, state="open", after="verify Argo, then stage 2", days=0):
    fb = " fallback=%s" % fallback if fallback else ""
    return '   MERGE-ASK pr=%s thread=%s%s state=%s after="%s" asked=%s' % (pr, thread, fb, state, after, asked(days))


def pr_json(state="MERGED", sha=SHA, by="alvaro-freire"):
    return json.dumps({"state": state, "mergedAt": "2026-12-14T09:12:34Z" if state == "MERGED" else None,
                       "closedAt": "2026-12-14T09:12:34Z", "mergedBy": {"login": by} if state == "MERGED" else None,
                       "mergeCommit": {"oid": sha} if state == "MERGED" else None, "baseRefName": "main"})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mw-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "claude")
        self.stub = os.path.join(self.tmp, "stub")
        self.inbox = os.path.join(self.home, "inbox")
        for d in (self.inbox, os.path.join(self.stub, "prs"), os.path.join(self.stub, "dead"), os.path.join(self.stub, "archived")):
            os.makedirs(d)
        for name, body in (("gh", GH), ("t3", T3)):
            with open(os.path.join(self.stub, name), "w") as f:
                f.write(body)
            os.chmod(os.path.join(self.stub, name), 0o755)
        self.today = datetime.date.today().isoformat()
        self.cfg = {"max_wake_attempts": 2, "lookback_days": 14}
        self.write_cfg()

    def write_cfg(self):
        with open(os.path.join(self.home, "agent-framework.local.json"), "w") as f:
            json.dump({"merge_watch": self.cfg}, f)

    def env(self):
        e = dict(os.environ, CLAUDE_HOME=self.home, STUB=self.stub,
                 MERGE_WATCH_GH=os.path.join(self.stub, "gh"), MERGE_WATCH_T3=os.path.join(self.stub, "t3"))
        e.pop("MERGE_WATCH_INBOX", None)
        return e

    def run_watch(self):
        r = subprocess.run(["python3", "-I", WATCH], env=self.env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def inbox_file(self, name=None):
        return os.path.join(self.inbox, (name or self.today) + ".md")

    def write_inbox(self, text, name=None):
        with open(self.inbox_file(name), "w") as f:
            f.write(text)

    def read_inbox(self, name=None):
        with open(self.inbox_file(name)) as f:
            return f.read()

    def set_pr(self, pr, **kw):
        with open(os.path.join(self.stub, "prs", pr.replace("/", "_").replace(":", "_") + ".json"), "w") as f:
            f.write(pr_json(**kw))

    def calls(self, name):
        try:
            with open(os.path.join(self.stub, name)) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def mark(self, kind, name):
        open(os.path.join(self.stub, kind, name), "w").close()

    def log(self):
        try:
            with open(os.path.join(self.home, "merge-watch.log")) as f:
                return f.read()
        except OSError:
            return ""


PROSE = "# Inbox\n\n## Asks\n\n1. Merge the thing? Default: wait.\n%s\n2. Other ask, untouched.\n"


class MergeWatchTests(Base):
    def test_a_open_pr_leaves_line_unchanged(self):
        self.set_pr(PR, state="OPEN")
        text = PROSE % ask_line()
        self.write_inbox(text)
        self.run_watch()
        self.assertEqual(self.read_inbox(), text)
        self.assertEqual(self.calls("sent.log"), [])

    def test_b_merged_rewrites_only_that_line(self):
        self.set_pr(PR)
        line = ask_line()
        self.write_inbox(PROSE % line)
        self.run_watch()
        out = self.read_inbox().split("\n")
        before = (PROSE % line).split("\n")
        changed = [i for i, (a, b) in enumerate(zip(before, out)) if a != b]
        self.assertEqual(len(changed), 1)
        self.assertEqual(len(before), len(out))
        new = out[changed[0]]
        self.assertIn("state=merged sha=%s by=alvaro-freire at=2026-12-14T09:12Z woke=sent" % SHA, new)
        self.assertIn('after="verify Argo, then stage 2"', new)
        self.assertTrue(new.startswith("   MERGE-ASK pr=%s thread=%s " % (PR, THREAD)))

    def test_c_closed_unmerged(self):
        self.set_pr(PR, state="CLOSED")
        self.write_inbox(PROSE % ask_line())
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("state=closed at=2026-12-14T09:12Z woke=sent", out)
        self.assertNotIn("sha=", out)
        sent = self.calls("sent.log")
        self.assertEqual(len(sent), 1)
        self.assertIn("CLOSED without merging", sent[0])
        self.assertNotIn("MERGED", sent[0])

    def test_d_alive_thread_one_send_and_idempotent(self):
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line())
        self.run_watch()
        self.run_watch()
        sent = self.calls("sent.log")
        self.assertEqual(len(sent), 1)
        tid, msg = sent[0].split("\t", 1)
        self.assertEqual(tid, THREAD)
        self.assertIn("[merge-watch] PR %s was MERGED at 2026-12-14T09:12Z by alvaro-freire (sha %s)" % (PR, SHA), msg)
        self.assertIn('Next step you recorded: "verify Argo, then stage 2"', msg)
        self.assertEqual(len(self.calls("gh.calls")), 1)  # second run: nothing open, no gh call

    def test_d2_preseeded_sent_record_prevents_resend(self):
        """A crash after the send but before the line rewrite leaves state.json with the sent key;
        the next tick must only mark the line, never send again."""
        self.set_pr(PR)
        line = ask_line(state="merged") + " sha=%s by=alvaro-freire at=2026-12-14T09:12Z woke=pending" % SHA
        self.write_inbox(PROSE % line)
        os.makedirs(os.path.join(self.home, "merge-watch"))
        with open(os.path.join(self.home, "merge-watch", "state.json"), "w") as f:
            json.dump({"sent": {PR + "|" + THREAD: "sent"}, "attempts": {}}, f)
        self.run_watch()
        self.assertEqual(self.calls("sent.log"), [])
        self.assertIn("woke=sent", self.read_inbox())
        self.assertNotIn("woke=pending", self.read_inbox())

    def test_d3_sent_record_is_persisted_before_the_line_rewrite(self):
        """If marking the line fails after a successful send, state.json already holds the record."""
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line())
        spec = importlib.util.spec_from_loader("mw", importlib.machinery.SourceFileLoader("mw", WATCH))
        mw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mw)
        os.environ["CLAUDE_HOME"] = self.home
        self.addCleanup(os.environ.pop, "CLAUDE_HOME", None)
        os.environ["MERGE_WATCH_GH"] = os.path.join(self.stub, "gh")
        os.environ["MERGE_WATCH_T3"] = os.path.join(self.stub, "t3")
        self.addCleanup(os.environ.pop, "MERGE_WATCH_GH", None)
        self.addCleanup(os.environ.pop, "MERGE_WATCH_T3", None)
        os.environ["STUB"] = self.stub
        self.addCleanup(os.environ.pop, "STUB", None)
        real = mw.rewrite
        def flaky(entry, **new):
            if new.get("woke") == "sent":
                raise RuntimeError("crash before the line is marked")
            return real(entry, **new)
        mw.rewrite = flaky
        with self.assertRaises(RuntimeError):
            mw.tick(self.cfg)
        with open(os.path.join(self.home, "merge-watch", "state.json")) as f:
            self.assertEqual(json.load(f)["sent"], {PR + "|" + THREAD: "sent"})
        mw.rewrite = real
        self.run_watch()
        self.assertEqual(len(self.calls("sent.log")), 1)

    def test_e_dead_thread_uses_fallback(self):
        self.set_pr(PR)
        self.mark("dead", THREAD)
        self.write_inbox(PROSE % ask_line(fallback=FALLBACK))
        self.run_watch()
        self.assertEqual([s.split("\t")[0] for s in self.calls("sent.log")], [FALLBACK])
        self.assertIn("woke=fallback", self.read_inbox())

    def test_e2_archived_thread_counts_as_dead(self):
        self.set_pr(PR)
        self.mark("archived", THREAD)
        self.write_inbox(PROSE % ask_line(fallback=FALLBACK))
        self.run_watch()
        self.assertEqual([s.split("\t")[0] for s in self.calls("sent.log")], [FALLBACK])

    def test_f_both_dead_writes_nobody_waiting_section(self):
        self.set_pr(PR)
        self.mark("dead", THREAD)
        self.mark("dead", FALLBACK)
        self.write_inbox(PROSE % ask_line(fallback=FALLBACK))
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("woke=dead", out)
        self.assertIn("## Merged, nobody waiting", out)
        self.assertIn("- PR %s merged %s at 2026-12-14T09:12Z; after: verify Argo, then stage 2" % (PR, SHA), out)
        self.assertEqual(self.calls("sent.log"), [])
        self.run_watch()
        self.assertEqual(self.read_inbox().count("Merged, nobody waiting"), 1)

    def test_f2_thread_none_without_fallback(self):
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line(thread="none"))
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("woke=none", out)
        self.assertIn("## Merged, nobody waiting", out)

    def test_g_send_failure_retries_then_failed(self):
        self.set_pr(PR)
        open(os.path.join(self.stub, "sendfail"), "w").close()
        self.write_inbox(PROSE % ask_line())
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("state=merged", out)
        self.assertIn("woke=pending", out)  # attempt 1 of 2: retry
        self.assertNotIn("nobody waiting", out)
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("woke=failed", out)
        self.assertIn("## Merged, nobody waiting", out)
        self.assertEqual(self.calls("sent.log"), [])

    def test_g2_send_retry_succeeds_once_server_is_back(self):
        self.set_pr(PR)
        self.cfg["max_wake_attempts"] = 5
        self.write_cfg()
        self.write_inbox(PROSE % ask_line())
        self.mark_file("down")
        self.run_watch()
        self.assertIn("woke=pending", self.read_inbox())
        os.remove(os.path.join(self.stub, "down"))
        self.run_watch()
        self.assertIn("woke=sent", self.read_inbox())
        self.assertEqual(len(self.calls("sent.log")), 1)

    def mark_file(self, name):
        open(os.path.join(self.stub, name), "w").close()

    def test_h_concurrent_append_is_not_lost(self):
        spec = importlib.util.spec_from_loader("merge_watch_h", importlib.machinery.SourceFileLoader("merge_watch_h", WATCH))
        mw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mw)
        os.environ["CLAUDE_HOME"] = self.home
        self.addCleanup(os.environ.pop, "CLAUDE_HOME", None)
        n = 60
        lines = [ask_line(pr="https://github.com/acme/repo/pull/%d" % i) for i in range(n)]
        self.write_inbox("## Asks\n\n" + "\n".join(lines) + "\n")
        mw.C.INBOX = self.inbox
        path = self.inbox_file()
        appended = []

        def appender():
            for i in range(n):
                mw.C.inbox_append("Asks", ["- appended %d" % i])
                appended.append(i)

        t = threading.Thread(target=appender)
        t.start()
        for i in range(n):
            self.assertTrue(mw.replace_line(path, lines[i], lines[i].replace("state=open", "state=merged woke=sent")))
        t.join()
        out = self.read_inbox()
        for i in range(n):
            self.assertIn("- appended %d\n" % i, out)
        self.assertEqual(out.count("state=merged woke=sent"), n)
        self.assertNotIn("state=open", out)

    def test_h2_replace_line_missing_line_is_a_noop(self):
        spec = importlib.util.spec_from_loader("merge_watch_h2", importlib.machinery.SourceFileLoader("merge_watch_h2", WATCH))
        mw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mw)
        self.write_inbox("a\nb\n")
        self.assertFalse(mw.replace_line(self.inbox_file(), "zzz", "y"))
        self.assertEqual(self.read_inbox(), "a\nb\n")

    def test_i_thread_ids_with_percent_and_colon_round_trip(self):
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line())
        self.run_watch()
        self.assertIn("thread=%s " % THREAD, self.read_inbox())
        self.assertEqual(self.calls("sent.log")[0].split("\t")[0], THREAD)

    def test_j_old_lines_expire(self):
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line(days=20))
        self.run_watch()
        out = self.read_inbox()
        self.assertIn("state=expired", out)
        self.assertEqual(self.calls("sent.log"), [])
        self.assertEqual(self.calls("gh.calls"), [])

    def test_k_same_pr_in_two_files_one_gh_call(self):
        self.set_pr(PR)
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        self.write_inbox(PROSE % ask_line(thread="t-one"))
        self.write_inbox(PROSE % ask_line(thread="t-two"), name=yesterday)
        self.run_watch()
        self.assertIn("state=merged", self.read_inbox())
        self.assertIn("state=merged", self.read_inbox(yesterday))
        self.assertEqual(len(self.calls("gh.calls")), 1)
        self.assertEqual(sorted(s.split("\t")[0] for s in self.calls("sent.log")), ["t-one", "t-two"])

    def test_l_gh_failure_leaves_everything_open_and_logs(self):
        self.mark_file("gh_down")
        text = PROSE % ask_line()
        self.write_inbox(text)
        self.run_watch()
        self.assertEqual(self.read_inbox(), text)
        self.assertIn("gh pr view %s failed" % PR, self.log())
        self.assertEqual(self.calls("sent.log"), [])

    def test_gh_failing_ten_ticks_writes_one_inbox_note(self):
        self.mark_file("gh_down")
        self.write_inbox(PROSE % ask_line())
        for _ in range(12):
            self.run_watch()
        self.assertEqual(self.read_inbox().count("## Merge watcher"), 1)

    def test_env_override_outside_allowed_roots_is_ignored(self):
        self.set_pr(PR)
        self.write_inbox(PROSE % ask_line())
        env = self.env()
        env["MERGE_WATCH_INBOX"] = os.path.expanduser("~/Documents")
        env["MERGE_WATCH_GH"] = "/bin/echo"
        subprocess.run(["python3", "-I", WATCH], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("ignored MERGE_WATCH_INBOX", self.log())
        self.assertIn("ignored MERGE_WATCH_GH", self.log())

    def test_inbox_override_is_honoured_in_temp(self):
        alt = os.path.join(self.tmp, "alt-inbox")
        os.makedirs(alt)
        self.set_pr(PR)
        with open(os.path.join(alt, self.today + ".md"), "w") as f:
            f.write(PROSE % ask_line())
        env = self.env()
        env["MERGE_WATCH_INBOX"] = alt
        subprocess.run(["python3", "-I", WATCH], env=env, capture_output=True, text=True, timeout=60)
        with open(os.path.join(alt, self.today + ".md")) as f:
            self.assertIn("woke=sent", f.read())


if __name__ == "__main__":
    unittest.main()
