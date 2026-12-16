"""Bash PostToolUse fixtures with isolated inbox, config and watcher stubs."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

from test_merge_watch import ASK, Base, FALLBACK, PR, PR2, THREAD, ask_line

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "auto-merge-ask.py"
URL = "https://github.com/Innogando/k8s-infra/pull/1181"


class AutoMergeAskTests(Base):
    def env(self):
        env = super().env()
        env.update(HOME=self.tmp, T3CODE_THREAD_ID=THREAD)
        env.pop("AGENT_FRAMEWORK_CONFIG", None)
        return env

    def hook(self, command="gh pr create", stdout=URL, tool="Bash", event="PostToolUse", **response):
        payload = dict(tool_name=tool, hook_event_name=event, tool_input=dict(command=command),
                       tool_response=dict(stdout=stdout, **response))
        result = subprocess.run([sys.executable, "-I", HOOK], env=self.env(), input=json.dumps(payload),
                                text=True, capture_output=True, timeout=15, check=True)
        self.assertEqual(result.stdout, "")
        return result.stderr

    def manual(self, *args, error=None):
        result = subprocess.run([sys.executable, "-I", ASK, URL, "--after", "verify sync", "--fallback", FALLBACK,
                        "--thread", "pm", *args], env=self.env(), capture_output=True, text=True, timeout=15)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_create_once_and_wake_even_before_ready(self):
        self.assertEqual(self.hook("cd app && gh -R Innogando/k8s-infra pr create --draft",
                                   stdout=PR + "\n" + URL + "\n", exitCode=0), "")
        text = self.read_inbox()
        self.assertEqual(text.count("MERGE-ASK"), 1)
        self.assertIn(f'pr={URL} thread={THREAD} state=open after="PR merged: run its post-merge steps (see report)"', text)
        self.assertIn('readiness="not ready yet"', text)
        self.hook()
        self.assertEqual(text, self.read_inbox())
        self.set_pr(URL)
        self.run_watch()
        self.assertIn("state=merged", self.read_inbox())
        self.assertTrue(self.calls("sent.log")[0].startswith(THREAD + "\t"))

        history = self.read_inbox()
        self.manual(error="already merged. Run post-merge steps now")
        self.assertEqual(self.hook(), "")
        self.assertEqual(self.read_inbox(), history)

    def test_successful_chain(self):
        self.assertEqual(self.hook("gh pr create --title 'check || text' && gh pr view"), "")
        self.assertIn("pr=" + URL, self.read_inbox())

    def test_multiline_chain_after_independent_statements(self):
        for command in ('S=/tmp/foo\ncd app && gh pr create -R Innogando/k8s-infra --base main '
                        '--head fix/wif --title "fix(rumi-app): drop WIF" --body-file $S/k-body.md --assignee @me',
                        "cd app && gh pr create &&\n gh pr view",
                        "set -eu\ncd app || exit 1\ngh pr create --body-file note.md &&\n gh pr view",
                        "git status || true; gh pr create --body-file - <<EOF\nbody\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(self.hook(command), "")
                self.assertIn("pr=" + URL, self.read_inbox())
                Path(self.inbox_file()).unlink()

    def test_static_body_path_after_push(self):
        command = """S=/tmp/work
cd $S/k8s-apply && git push -q -u origin fix/1176-drop-main-rumi2-wif 2>&1 | grep -v '^remote:'
git rev-parse HEAD
cat > $S/k-body.md <<'EOF'
Markdown *text* and `code`
EOF
cd /tmp
gh pr create -R Innogando/k8s-infra --base main --head fix/1176-drop-main-rumi2-wif --title "fix(rumi-app): drop the main-rumi2 WIF clause" --body-file $S/k-body.md --assignee @me"""
        self.assertEqual(self.hook(command), "")
        self.assertIn("pr=" + URL, self.read_inbox())

    def test_unsupported_prefix_or_expansion(self):
        for prefix in ("set -n", "set -en", "set -o noexec", f"echo {URL}",
                       f"printf '%s' {URL}", "gh pr view", "title='foo --help'"):
            for lead in ("", f"echo {URL}; "):
                with self.subTest(prefix=prefix, lead=lead):
                    suffix = " -t $title" if prefix.startswith("title") else ""
                    self.hook(f"{lead}{prefix}; gh pr create{suffix}", exitCode=0)
                    self.assertFalse(os.path.exists(self.inbox_file()))
        for value in ("$title", "$S/body", "${title}", "$(echo title)", "`echo title`",
                      "a*", "a?", "[abc]", "{title,--help}", "<(echo title)"):
            with self.subTest(value=value):
                self.hook(f"gh pr create -t {value}", exitCode=0)
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_negated_or_skipped_create_with_earlier_url(self):
        for suffix in ("! gh pr create", "! (gh pr create)", "! { gh pr create; }",
                       "( ! gh pr create )", "true || (gh pr create)", "gh pr create || true"):
            with self.subTest(suffix=suffix):
                self.hook(f"echo {URL}; {suffix}", exitCode=0)
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_earlier_url_without_direct_create_output(self):
        for suffix in ("command -v gh pr create", "env gh pr create", "gh pr create -dh",
                       "gh pr create -dw", "gh pr create --title -R --help",
                       "gh pr create $opts", "gh pr create >&2", "gh pr create > /dev/stderr",
                       "gh pr create 1>&2-", "gh pr create 1<&2", "gh pr create &> /dev/stderr",
                       "gh pr create >&2 && gh pr view", "gh pr create && env gh pr view"):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.hook(f"echo {URL}; {suffix}", exitCode=0), "")
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_earlier_success_can_skip_create(self):
        for prefix in ("gh pr view --json url -q .url && exit 0",
                       *(f"echo {URL}; {cmd}" for cmd in (
                           "exec true", "exit", "exit 256", "exit $status", "return 0",
                           "command exit 0", "builtin exec true", "X=1 'exit' 0",
                           "eval 'exit 0'", "$action 0", "source script.sh"))):
            with self.subTest(prefix=prefix):
                self.hook(f"{prefix}; gh pr create --fill", exitCode=0)
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_select_last_standalone_url(self):
        self.hook(stdout=f"{PR}\n  {URL}\r\nsee also {PR2}\n")
        self.assertIn("pr=" + URL, self.read_inbox())

    def test_ambiguous_trailing_output(self):
        for suffix in (f"echo {PR}", "gh pr view --json url -q .url", "gh pr view"):
            with self.subTest(suffix=suffix):
                self.hook(f"gh pr create && {suffix}", stdout=f"{URL}\n{PR}\n")
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_internal_skipped(self):
        config = Path(self.tmp) / ".claude" / "agent-framework.local.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"internal_repos": ["K8S-INFRA"]}))
        self.assertEqual(self.hook(stdout=PR + "\n" + URL), "")
        self.assertFalse(os.path.exists(self.inbox_file()))

    def test_ignore_unrelated_failed_or_ambiguous_commands(self):
        for kwargs in (dict(exit_code=1), dict(exitCode=2), dict(interrupted=True), dict(is_error=True),
                       dict(event="PostToolUseFailure"), dict(tool="Read"), dict(stdout=URL + "/files"), dict(stdout="see " + URL),
                       dict(stdout="https://example.org/" + URL), dict(stdout="", stderr=URL),
                       dict(command="gh pr create --dry-run"), dict(command="echo 'gh pr create'"),
                       dict(command="true || gh pr create"), dict(command="gh pr create || echo failed"), dict(command="gh pr create > file"),
                       dict(command="gh pr view --json body"), dict(command="cat <<EOF\ngh pr create\nEOF")):
            with self.subTest(kwargs=kwargs):
                self.hook(**kwargs)
                self.assertFalse(os.path.exists(self.inbox_file()))

    def test_helper_failure_sanitized(self):
        Path(self.inbox, ".merge-ask.lock").mkdir()
        err = self.hook("gh pr create --title confidential", stdout="confidential\n" + URL)
        self.assertIn("auto-merge-ask", err)
        for private in (self.tmp, URL, "confidential", "Traceback"):
            self.assertNotIn(private, err)

    def test_refine_across_dates_and_leave_terminal_records_alone(self):
        self.hook()
        old = Path(self.inbox_file("2020-01-01"))
        Path(self.inbox_file()).rename(old)
        self.manual()
        refined = old.read_text()
        self.assertIn('after="verify sync"', refined)
        self.assertIn('readiness=ready', refined)
        self.assertIn('thread=pm', refined)
        self.assertIn('fallback=' + FALLBACK, refined)
        for state in ("open", "closed", "merged", "expired"):
            text = refined.replace("state=open", "state=" + state)
            old.write_text(text)
            self.assertEqual(self.hook(), "")
            if state == "closed":
                self.manual(error="closed. Do not wait. Use --reopen only if the PR has reopened")
            elif state == "merged":
                self.manual(error="already merged")
            self.assertEqual(old.read_text(), text)
            self.assertFalse(os.path.exists(self.inbox_file()))

    def check_restart(self, state, *flags):
        history = ask_line(pr=URL, state=state) + "\n"
        self.write_inbox(history)
        self.hook()
        self.assertEqual(self.read_inbox(), history)
        self.manual(*flags)
        self.manual(*flags)
        self.hook()
        text = self.read_inbox()
        self.assertTrue(text.startswith(history))
        self.assertEqual(text.count("state=open"), 1)
        self.set_pr(URL)
        self.run_watch()
        self.assertIn("state=merged", self.read_inbox())
        self.assertEqual(len(self.calls("sent.log")), 1)
        self.manual("--reopen", error="already merged")
        self.assertNotIn("state=open", self.read_inbox())

    def test_expired_history(self):
        self.check_restart("expired")

    def test_explicit_reopen(self):
        self.check_restart("closed", "--reopen")

    def test_archived_open_cannot_override_newer_closure(self):
        stale = ask_line(pr=URL, days=365) + "\n"
        self.write_inbox(stale, "2020-01-01")
        now = datetime.datetime.now(datetime.timezone.utc)
        closed = ask_line(pr=URL, state="closed", days=1) + f" at={now.isoformat()}\n"
        self.write_inbox(closed)
        self.assertEqual(self.hook(), "")
        self.manual(error="closed. Do not wait. Use --reopen")
        self.assertEqual(self.read_inbox(), closed)
        self.assertEqual(self.read_inbox("2020-01-01"), stale)
        self.manual("--reopen")
        self.manual()
        self.assertTrue(self.read_inbox().startswith(closed))
        self.assertEqual(self.read_inbox().count("state=open"), 1)
        self.assertEqual(self.read_inbox("2020-01-01"), stale)

    def test_terminal_time_beats_file_order_and_stale_open(self):
        opened = f"MERGE-ASK pr={URL} state=open asked=2025-01-01T10:00Z\n"
        self.write_inbox(opened)
        for state, error in (("closed", "--reopen"), ("merged", "already merged"),
                             ("superseded", "superseded")):
            with self.subTest(state=state):
                terminal = (f"MERGE-ASK pr={URL} state={state} asked=2024-12-01T00:00Z "
                            "at=2025-01-01T09:00:00.001-01:00\n")
                self.write_inbox(terminal, "2020-01-01")
                self.manual(error=error)
                self.assertEqual(self.read_inbox("2020-01-01"), terminal)
                self.assertEqual(self.read_inbox(), opened)

    def test_newer_open_in_older_file_after_closure(self):
        closed = f"MERGE-ASK pr={URL} state=closed asked=2025-01-01T11:00+01:00\n"
        self.write_inbox(closed)
        opened = f"MERGE-ASK pr={URL} state=open asked=2025-01-01T10:00Z\n"
        self.write_inbox(opened, "2020-01-01")
        self.manual(error="--reopen")
        self.write_inbox(opened.replace("10:00Z", "10:01Z"), "2020-01-01")
        self.manual()
        self.assertIn("readiness=ready", self.read_inbox("2020-01-01"))
        self.assertEqual(self.read_inbox(), closed)

    def check_renewal(self, age):
        name = (datetime.date.today() - datetime.timedelta(days=age)).isoformat()
        neighbors = ""
        if age == 365:
            neighbors = (ask_line(pr=PR, state="merged", days=age) + " woke=pending\n"
                         + ask_line(pr=PR2, days=age) + "\n")
        original = ask_line(pr=URL, days=age) + "\n" + neighbors
        self.write_inbox(original, name)
        self.hook()
        self.assertEqual(self.read_inbox(name), original)
        self.manual()
        self.set_pr(URL)
        self.run_watch()
        self.assertIn("state=merged", self.read_inbox(name).splitlines()[0])
        self.assertEqual(Path(self.inbox_file(name)).read_bytes().split(b"\n", 1)[1], neighbors.encode())
        sent = self.calls("sent.log")
        self.assertEqual(len(sent), 1)
        self.assertIn("verify sync", sent[0])

    def test_manual_refinement_before_expiry_tick(self):
        self.check_renewal(15)

    def test_manual_refinement_in_archived_file(self):
        self.check_renewal(365)

    def test_concurrent_manual_and_auto(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = [pool.submit(f) for f in [self.hook, self.manual, self.hook] * 2]
            for job in jobs:
                self.assertFalse(job.result())
        text = self.read_inbox()
        self.assertEqual(text.count("MERGE-ASK"), 1)
        self.assertIn('after="verify sync"', text)
        self.assertIn('readiness=ready', text)
        self.set_pr(URL)
        self.mark("dead", "pm")
        self.run_watch()
        self.assertTrue(self.calls("sent.log")[0].startswith(FALLBACK + "\t"))
