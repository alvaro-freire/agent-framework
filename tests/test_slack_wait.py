"""Tests for bin/slack-wait.sh filters, with curl stubbed. Run: python3 -m unittest discover -s tests"""

import json
import os
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "bin", "slack-wait.sh")

FAKE_CURL = r'''#!/usr/bin/env bash
# Answers auth.test, then serves poll responses $DIR/poll1.json, poll2.json… in turn.
url="${@: -1}"
case "$url" in
  *auth.test*) echo '{"ok":true,"user_id":"UME"}';;
  *) n=$(( $(cat "$DIR/n" 2>/dev/null || echo 0) + 1 )); echo $n > "$DIR/n"
     f="$DIR/poll$n.json"; [ -f "$f" ] || f="$DIR/poll_last.json"; cat "$f";;
esac
'''


PAGED_CURL = r'''#!/usr/bin/env bash
# Serves page2 when the URL carries cursor=CUR2, page1 otherwise.
url="${@: -1}"
case "$url" in
  *auth.test*) echo '{"ok":true,"user_id":"UME"}';;
  *cursor=CUR2*) cat "$DIR/page2.json";;
  *) cat "$DIR/page1.json";;
esac
'''

def msgs(*items):
    return json.dumps({"ok": True, "messages": [
        {"user": u, "ts": ts, "text": t} for u, ts, t in items]})


class SlackWaitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        curl = os.path.join(d, "curl")
        with open(curl, "w") as f:
            f.write(FAKE_CURL)
        os.chmod(curl, os.stat(curl).st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, PATH=d + ":" + os.environ["PATH"], DIR=d,
                        SLACK_WAIT_TOKEN="xoxp-test")
        self.dir = d

    def tearDown(self):
        self.tmp.cleanup()

    def polls(self, *bodies):
        for i, b in enumerate(bodies, 1):
            with open(os.path.join(self.dir, "poll%d.json" % i), "w") as f:
                f.write(b)
        with open(os.path.join(self.dir, "poll_last.json"), "w") as f:
            f.write(bodies[-1])

    def run_wait(self, **env):
        e = dict(self.env, **env)
        # max_h=1, interval 0: the stub decides when a match shows up
        return subprocess.run(["bash", SCRIPT, "C1", "100.0", "", "1", "0"],
                              capture_output=True, text=True, env=e, timeout=20)

    def test_no_filter_first_other_message(self):
        self.polls(msgs(("UME", "101.0", "mine"), ("UMANU", "102.0", "lunch?")))
        p = self.run_wait()
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "UMANU · 102.0 · lunch?")

    def test_from_filter_keeps_polling(self):
        self.polls(msgs(("UMANU", "102.0", "lunch?")),
                   msgs(("UMANU", "102.0", "lunch?"), ("UBOSS", "103.0", "ok, merge it")))
        p = self.run_wait(SLACK_WAIT_FROM="UBOSS,UOTHER")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "UBOSS · 103.0 · ok, merge it")
        with open(os.path.join(self.dir, "n")) as f:
            self.assertEqual(f.read().strip(), "2")

    def test_match_filter(self):
        self.polls(msgs(("UMANU", "102.0", "lunch?")),
                   msgs(("UMANU", "104.0", "PR #12 looks good")))
        p = self.run_wait(SLACK_WAIT_MATCH=r"pr\s*#?12")
        self.assertEqual(p.stdout.strip(), "UMANU · 104.0 · PR #12 looks good")

    def test_thread_pages_past_50_non_matching_replies(self):
        # The first page holds 50 replies that fail the filter and a next_cursor;
        # the match is on page 2. Without pagination the wait never sees it.
        page1 = json.loads(msgs(*[("UMANU", "%d.0" % (101 + i), "chatter") for i in range(50)]))
        page1["has_more"] = True
        page1["response_metadata"] = {"next_cursor": "CUR2"}
        page2 = {"ok": True, "messages": [{"user": "UBOSS", "ts": "200.0", "text": "ship it"}],
                 "response_metadata": {"next_cursor": ""}}
        curl = os.path.join(self.dir, "curl")
        with open(curl, "w") as f:
            f.write(PAGED_CURL)
        with open(os.path.join(self.dir, "page1.json"), "w") as f:
            json.dump(page1, f)
        with open(os.path.join(self.dir, "page2.json"), "w") as f:
            json.dump(page2, f)
        e = dict(self.env, SLACK_WAIT_FROM="UBOSS")
        try:
            p = subprocess.run(["bash", SCRIPT, "C1", "100.0", "100.0", "1", "0"],
                               capture_output=True, text=True, env=e, timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("never saw the reply on page 2")
        self.assertEqual(p.stdout.strip(), "UBOSS · 200.0 · ship it")
        self.assertEqual(p.returncode, 0)

    def test_token_is_never_an_argument(self):
        # Arguments show up in any process listing; the token goes in on stdin.
        real = os.path.join(self.dir, "curl")
        os.rename(real, os.path.join(self.dir, "curl-stub"))
        with open(real, "w") as f:
            f.write('#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "$DIR/args"\n'
                    '[[ " $* " != *" --config - "* ]] || cat >> "$DIR/stdin"\nexec "$DIR/curl-stub" "$@"\n')
        os.chmod(real, 0o755)
        self.polls(msgs(("UMANU", "102.0", "lunch?")))
        p = self.run_wait()
        self.assertEqual(p.returncode, 0)
        with open(os.path.join(self.dir, "args")) as f:
            args = f.read()
        self.assertIn("auth.test", args)
        self.assertIn("conversations.history", args)
        self.assertNotIn("xoxp-test", args)
        with open(os.path.join(self.dir, "stdin")) as f:
            self.assertEqual(f.read(), 'header = "Authorization: Bearer xoxp-test"\n' * 2)

    def test_malformed_token_is_a_clear_error(self):
        self.polls(msgs(("UMANU", "102.0", "x")))
        for tok in ('xoxp-a"b', "xoxp-a\\tb", "xoxp-a\nb", "xoxp-a b"):
            p = self.run_wait(SLACK_WAIT_TOKEN=tok)
            self.assertEqual(p.returncode, 2)
            self.assertIn("unexpected characters", p.stdout)
            self.assertNotIn(tok, p.stdout + p.stderr)

    def test_bad_regex_is_an_error(self):
        self.polls(msgs(("UMANU", "102.0", "x")))
        p = self.run_wait(SLACK_WAIT_MATCH="(")
        self.assertEqual(p.returncode, 3)
        self.assertIn("bad SLACK_WAIT_MATCH", p.stdout)


if __name__ == "__main__":
    unittest.main()
