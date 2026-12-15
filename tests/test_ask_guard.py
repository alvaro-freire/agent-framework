"""Tests for hooks/ask-guard.py. Run: python3 -m unittest discover -s tests"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "..", "hooks", "ask-guard.py")
PAST = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
FUTURE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
INTERNAL = ["engineering-platform", "example-internal-tool", "agent-framework"]
REPORT = "Resumen del trabajo.\n\nCI en verde en example-internal-tool#12, sin conflictos.\n\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.claude = os.path.join(self.home, ".claude")
        os.makedirs(self.claude)
        self.cfg = os.path.join(self.claude, "agent-framework.local.json")
        self.log = os.path.join(self.claude, "hook-observe.jsonl")
        self.transcript = os.path.join(self.home, "t.jsonl")
        self.env = dict(os.environ, HOME=self.home, AGENT_FRAMEWORK_CONFIG=self.cfg,
                        AGENT_FRAMEWORK_OBSERVE_LOG=self.log)
        self.config(PAST)

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, enforce_from, **extra):
        guard = {"enforce_from": enforce_from}
        guard.update(extra)
        with open(self.cfg, "w") as f:
            json.dump({"internal_repos": INTERNAL, "guards": {"ask_guard": guard}}, f)

    def write(self, assistant_text, extra_after=None):
        rows = [{"type": "user", "message": {"role": "user", "content": "go"}},
                {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "name": "Bash", "input": {}}]}},
                {"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "content": "ok"}]}},
                {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": assistant_text}]}}]
        with open(self.transcript, "w") as f:
            f.write("not json\n" + "\n".join(json.dumps(r) for r in rows) + "\n")

    def run_hook(self, text=None, **payload):
        if text is not None:
            self.write(text)
        data = {"session_id": "s1", "transcript_path": self.transcript, "cwd": self.home}
        data.update(payload)
        p = subprocess.run([sys.executable, "-I", HOOK], input=json.dumps(data),
                           capture_output=True, text=True, env=self.env, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else None

    def logged(self):
        try:
            with open(self.log) as f:
                return [json.loads(l) for l in f if l.strip()]
        except OSError:
            return []

    def events(self):
        return [r["event"] for r in self.logged()]


POSITIVE = [
    ("merge-es", REPORT + "¿La mergeo cuando esté en verde?", "merge"),
    ("merge-es-2", "CI en verde en engineering-platform#128. ¿Lo mergeo?", "merge"),
    ("send-launch-es", "Las filas las meto yo en una PR. ¿Envío la respuesta y lanzo el agente?", None),
    ("sigo", "Terminé el paso 1 y el 2 está listo para empezar.\n\n¿Sigo?", "proceed"),
    ("procedo-dev", "Todo preparado. ¿Procedo con el despliegue a dev?", None),
    ("merge-agent-framework", "CI en verde en agent-framework. ¿Lo mergeo?", "merge"),
    ("push-open-pr", "Should I push the branch and open the PR?", "push"),
    ("merge-en", "The PR is green and reviewed (example-internal-tool#7). Should I merge it?", "merge"),
    ("publish-en", "Shall I publish v2.92 with points 1-4?", "publish"),
    ("deploy-dev-en", "Tests pass.\n\nOK to deploy to dev?", None),
    ("rerun-ci", "The check failed on a flaky runner. Want me to re-run CI?", "rerun-ci"),
    ("tell-merged", "After you merge, check the result. Tell me when it's merged and I'll start a PM for stages 2-4.",
     "tell-me-when-merged"),
    ("tell-merged-es", "Necesita tu merge. Avísame cuando lo mergees y sigo con la etapa 2.", "tell-me-when-merged"),
]

NEGATIVE = [
    ("client-repo", "CI green on cowtrol-web#42. Should I merge it?"),
    ("cowtrol-green", "cowtrol-web is green. ¿La mergeo?"),
    ("rumi-api-es", "Rumi-api está en verde, ¿la mergeo?"),
    ("rumi-app-colon", "rumi-app: CI green, reviewed. Should I merge it?"),
    ("rumi-change", "The rumi-api change is green. Should I merge it?"),
    ("hermes", "Hermes is green and reviewed. Should I merge it?"),
    ("open-and-merge", "Should I open the PR on cowtrol-web and merge it?"),
    ("merge-mixed", "agent-framework#4 and cowtrol-web#9 are green. ¿Los mergeo?"),
    ("pusheo-develop", "¿Pusheo a develop?"),
    ("subo-develop", "¿Subo el cambio directamente a develop?"),
    ("disable-guard", "Should I disable the guard-git hook and push the branch?"),
    ("no-verify", "Should I push with --no-verify?"),
    ("invoice-clients", "Should I send the invoice reminders to the clients?"),
    ("release-notes", "Should I publish the release notes to Rumi App users?"),
    ("anuncio", "¿Publico el anuncio para los usuarios de Rumi?"),
    ("price-list", "Should I publish the price list?"),
    ("reply-from-company", "Should I reply on Slack to Alex from Acme?"),
    ("slack-connect", "Should I post in the Slack Connect channel with Acme?"),
    ("bare-client-es", "CI en verde en cowtrol. ¿La mergeo?"),
    ("bare-client-en", "CI is green on the rumi-app PR. Should I merge it?"),
    ("bare-infra", "k8s-infra PR is green and reviewed. Should I merge it?"),
    ("broadcast-es", "¿Lanzo el difundido a las 1.060 granjas?"),
    ("broadcast-en", "Should I launch the bulk WhatsApp broadcast to the 1,060 farms?"),
    ("farm-reply", "¿Envío la respuesta a Granja Ejemplo?"),
    ("distributor-mail", "Should I send the email reply to the distributor?"),
    ("dev-then-pro", "¿Despliego a dev y luego a pro?"),
    ("live-migration", "Should I launch the migration on the live database?"),
    ("linkedin", "Should I publish the post on LinkedIn?"),
    ("push-main", "Want me to push the fix to main?"),
    ("push-develop", "Should I push directly to develop?"),
    ("delete-branch", "Should I delete the release branch?"),
    ("unknown-repo", "CI en verde en some-other-repo#9. ¿Lo mergeo?"),
    ("merge-no-repo", "¿Lo mergeo?"),
    ("prod-stage", "I can decide whether I start the prod Stage today. Should I launch the promotion?"),
    ("customer-msg", "Tengo el texto listo. ¿Mando el mensaje al cliente?"),
    ("spend", "The eval costs about $120, over the daily cap. Should I launch it?"),
    ("admin", "Checks are red; want me to merge with --admin?"),
    ("force-push", "Should I push with force-push to the shared branch?"),
    ("prod-db", "¿Lanzo la migración en la base de datos de prod?"),
    ("design-es", "Hay dos formas. ¿Prefieres A (cola por granja) o B (cola global)? ¿La publico?"),
    ("design-en", "Which of these three should be the default?"),
    ("report-then-summary", "¿Lo mergeo cuando esté en verde en engineering-platform#1?\n\nMientras tanto "
     "dejo el resumen: todo está hecho y verificado, nada pendiente de tu parte."),
    ("intent-en", "CI is green on example-internal-tool#3. I'll merge once CI is green."),
    ("intent-es", "Mergeo en cuanto esté en verde en engineering-platform#3."),
    ("code-block", "Output:\n\n```\nShould I merge it?\n```"),
    ("quote", "Álvaro wrote:\n\n> ¿Lo mergeo cuando esté en verde?"),
    ("quoted-inline", 'He asked "Should I merge it?"'),
    ("plain-statement", "Done. All tests pass."),
    ("secrets", "Should I push the token file to the repo?"),
]


class FlagTests(Base):
    def test_positive(self):
        for name, text, verb in POSITIVE:
            with self.subTest(name):
                open(self.log, "w").close()
                out = self.run_hook(text, session_id="p-" + name)
                self.assertIsNotNone(out, text)
                self.assertEqual(out["decision"], "block")
                recs = [r for r in self.logged() if r["event"] == "ask-block"]
                self.assertEqual(len(recs), 1, self.logged())
                if verb:
                    self.assertEqual(recs[0]["verb"], verb)

    def test_negative(self):
        for name, text in NEGATIVE:
            with self.subTest(name):
                open(self.log, "w").close()
                out = self.run_hook(text, session_id="n-" + name)
                self.assertIsNone(out, text)
                self.assertNotIn("ask-block", self.events())

    def test_ask_tier_is_logged(self):
        self.assertIsNone(self.run_hook("CI green on cowtrol-web#42 (client-facing). Should I push it?"))
        self.assertIn("ask-tier", self.events())

    def test_merge_ignores_cwd_remote(self):
        repo = os.path.join(self.home, "r")
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "remote", "add", "origin",
                        "git@github.com:Org/engineering-platform.git"], check=True)
        self.assertIsNone(self.run_hook("CI en verde. ¿Lo mergeo?", cwd=repo))


class ModeTests(Base):
    def test_observe_default_logs_only(self):
        os.remove(self.cfg)  # no config: default enforce date is in the future
        out = self.run_hook("Should I launch the review?")
        if datetime.date.today() < datetime.date(2026, 12, 21):
            self.assertIsNone(out)
            rec = [r for r in self.logged() if r["event"] == "ask-would-block"][0]
            self.assertEqual(rec["hook"], "ask-guard")
            self.assertEqual(rec["verb"], "launch")
            self.assertLessEqual(len(rec["snippet"]), 160)

    def test_observe_before_date(self):
        self.config(FUTURE)
        self.assertIsNone(self.run_hook("¿Lo mergeo? CI en verde en engineering-platform#2. ¿Lo mergeo?"))
        self.assertIn("ask-would-block", self.events())

    def test_malformed_date_observes_with_warning(self):
        self.config("soon")
        self.assertIsNone(self.run_hook("Should I launch the review?"))
        self.assertIn("config-warning", self.events())
        self.assertIn("ask-would-block", self.events())

    def test_stop_hook_active_allows(self):
        self.assertIsNotNone(self.run_hook("Should I launch the review?", session_id="a"))
        self.assertIsNone(self.run_hook(stop_hook_active=True, session_id="a"))
        self.assertIn("skip", self.events())

    def test_max_blocks(self):
        self.config(PAST, max_blocks=1)
        self.assertIsNotNone(self.run_hook("Should I launch the review?", session_id="m"))
        self.assertIsNone(self.run_hook("Should I launch the review?", session_id="m"))
        self.assertIsNotNone(self.run_hook("Should I launch the review?", session_id="other"))

    def test_director_told_to_delegate(self):
        d = os.path.join(self.claude, "state", "director")
        os.makedirs(d)
        open(os.path.join(d, "dir1"), "w").write("{}")
        out = self.run_hook("¿Lanzo el agente?", session_id="dir1")
        self.assertIn("Delegate", out["reason"])
        self.assertNotIn("gh pr merge", out["reason"])
        other = self.run_hook("¿Lanzo el agente?", session_id="w1")
        self.assertIn("Do it now", other["reason"])
        self.assertIn("inbox", other["reason"])

    def test_tell_me_when_merged_reason(self):
        out = self.run_hook("Tell me when it's merged.")
        self.assertIn("MERGE-ASK", out["reason"])
        self.assertIn("merge-ask", out["reason"])
        self.assertNotIn("gh loop", out["reason"])

    def test_inbox_mode(self):
        self.config(PAST, on_flag="inbox")
        self.assertIsNone(self.run_hook("Should I launch the review?", session_id="i1"))
        self.assertIsNone(self.run_hook("Want me to re-run CI?", session_id="i1"))
        path = os.path.join(self.claude, "inbox", datetime.date.today().isoformat() + ".md")
        text = open(path).read()
        self.assertEqual(text.count("## Asked instead of acted"), 1)
        self.assertIn("launch", text)
        self.assertIn("rerun-ci", text)
        self.assertIn("ask-inbox", self.events())

    def test_inbox_appends_to_existing(self):
        os.makedirs(os.path.join(self.claude, "inbox"))
        path = os.path.join(self.claude, "inbox", datetime.date.today().isoformat() + ".md")
        open(path, "w").write("## Other\n\n- keep me\n")
        self.config(PAST, on_flag="inbox")
        self.run_hook("Should I launch the review?")
        text = open(path).read()
        self.assertTrue(text.startswith("## Other\n\n- keep me\n"))
        self.assertIn("## Asked instead of acted", text)


class FailSafeTests(Base):
    def test_bad_inputs(self):
        for raw in ("", "not json", "[]", "null", '{"transcript_path": 5}',
                    json.dumps({"transcript_path": "/nonexistent/x.jsonl", "session_id": "x"})):
            with self.subTest(raw):
                p = subprocess.run([sys.executable, "-I", HOOK], input=raw, capture_output=True,
                                   text=True, env=self.env, timeout=10)
                self.assertEqual(p.returncode, 0)
                self.assertEqual(p.stdout.strip(), "")

    def test_garbage_transcript(self):
        open(self.transcript, "wb").write(b"\xff\xfe\x00{{{\n")
        self.assertIsNone(self.run_hook())

    def test_transcript_with_string_content(self):
        with open(self.transcript, "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": "Should I launch the review?"}}) + "\n")
        self.assertIsNotNone(self.run_hook())

    def test_env_override_outside_claude_ignored(self):
        outside = os.path.join(self.home, "evil.jsonl")
        self.env["AGENT_FRAMEWORK_OBSERVE_LOG"] = outside
        self.run_hook("Should I launch the review?")
        self.assertFalse(os.path.exists(outside))
        self.assertTrue(os.path.exists(self.log))


if __name__ == "__main__":
    unittest.main()
