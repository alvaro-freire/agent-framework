"""Tests for hooks/guard-git.py, hooks/prod-guard.py and hooks/director-guard.py.

Run from the repo root:  python3 -m unittest discover -s tests -v
Each hook runs as a subprocess, the way Claude Code calls it, with config,
state, inbox and observe-log paths pointed at a temp dir.
"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, "hooks")
TODAY = datetime.date.today()
PAST = (TODAY - datetime.timedelta(days=1)).isoformat()
FUTURE = (TODAY + datetime.timedelta(days=3)).isoformat()


class HookCase(unittest.TestCase):
    hook = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.config = os.path.join(self.dir, "config.json")
        self.observe = os.path.join(self.dir, "observe.jsonl")
        self.inbox = os.path.join(self.dir, "inbox")
        os.makedirs(self.inbox)
        self.write_config({})

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, guards):
        with open(self.config, "w") as f:
            json.dump({"internal_repos": ["tools"], "guards": guards}, f)

    def run_hook(self, payload, hook=None, raw=None):
        env = dict(os.environ)
        env.update({
            "AGENT_FRAMEWORK_CONFIG": self.config,
            "AGENT_FRAMEWORK_OBSERVE_LOG": self.observe,
            "AGENT_FRAMEWORK_INBOX": self.inbox,
            "AGENT_FRAMEWORK_STATE": os.path.join(self.dir, "state"),
            "KUBECONFIG": os.path.join(self.dir, "no-kubeconfig"),
        })
        out = subprocess.run(
            [sys.executable, "-I", os.path.join(HOOKS, hook or self.hook)],
            input=raw if raw is not None else json.dumps(payload),
            capture_output=True, text=True, env=env, timeout=20, check=False,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stderr, "")
        return json.loads(out.stdout)["hookSpecificOutput"] if out.stdout.strip() else None

    def bash(self, command, **extra):
        payload = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}, "cwd": self.dir}
        payload.update(extra)
        return self.run_hook(payload)

    def observed(self):
        try:
            with open(self.observe) as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []


# ------------------------------------------------------------------ guard-git


class GuardGitAdmin(HookCase):
    hook = "guard-git.py"

    def test_admin_merge_is_denied(self):
        for cmd in ("gh pr merge 927 --admin",
                    "gh pr merge 927 --squash --admin -R org/tools",
                    "cd /x && gh pr merge 1 --admin"):
            out = self.bash(cmd)
            self.assertEqual(out["permissionDecision"], "deny", cmd)
            self.assertIn("Never tier", out["permissionDecisionReason"])

    def test_admin_denied_even_when_unparseable(self):
        out = self.bash("gh pr merge 1 --admin 'unbalanced")
        self.assertEqual(out["permissionDecision"], "deny")

    def test_normal_internal_merge_still_allowed(self):
        self.assertIsNone(self.bash("gh pr merge 3 --squash -R org/tools"))

    def test_client_merge_still_asks(self):
        self.assertEqual(self.bash("gh pr merge 3 -R org/client-app")["permissionDecision"], "ask")


# ------------------------------------------------------------------ prod-guard


class ProdGuard(HookCase):
    hook = "prod-guard.py"

    def setUp(self):
        super().setUp()
        self.enforce()

    def enforce(self, date=PAST, **extra):
        cfg = {"enforce_from": date, "prod_hosts": ["api.client.example"]}
        cfg.update(extra)
        self.write_config({"prod_guard": cfg})

    def assertDenied(self, cmd, kind=None):
        out = self.bash(cmd)
        self.assertIsNotNone(out, cmd)
        self.assertEqual(out["permissionDecision"], "deny", cmd)
        if kind == "secret":
            self.assertIn("Never tier", out["permissionDecisionReason"], cmd)
        if kind == "prod":
            self.assertIn("PROD_WRITE_OK", out["permissionDecisionReason"], cmd)

    def assertAllowed(self, cmd):
        self.assertIsNone(self.bash(cmd), cmd)

    # prod writes
    def test_kubectl_writes_in_prod(self):
        for cmd in ("kubectl apply -f x.yaml -n shop-prod",
                    "kubectl --context gke_acme_europe_prod-1 delete pod p",
                    "kubectl -n production scale deploy/api --replicas=0",
                    "kubectl rollout restart deploy/api --namespace=api-prod",
                    "kubectl exec -it db-0 -n data-prod -- psql -c 'select 1'",
                    "helm upgrade api ./chart --kube-context prod-cluster",
                    "kubectl --context=staging patch deploy x -n app-prod -p '{}'"):
            self.assertDenied(cmd, "prod")

    def test_kubectl_reads_and_non_prod_writes_allowed(self):
        for cmd in ("kubectl get pods -n shop-prod",
                    "kubectl logs deploy/api -n shop-prod --tail 50",
                    "kubectl rollout status deploy/api -n shop-prod",
                    "kubectl apply -f x.yaml -n shop-staging",
                    "kubectl --context dev delete pod p",
                    "kubectl describe secret db -n shop-prod",
                    "prod-ro.sh psql 'select count(*) from t'",
                    "~/.claude/bin/prod-ro.sh --check",
                    "echo 'kubectl apply -n x-prod' > notes.md",
                    "grep -r 'kubectl delete' docs/"):
            self.assertAllowed(cmd)

    def test_iam_terraform_curl(self):
        self.assertDenied("gcloud projects add-iam-policy-binding acme --member=x --role=y", "prod")
        self.assertDenied("gcloud run services set-iam-policy svc p.json", "prod")
        self.assertDenied("cd infra && terraform apply -auto-approve", "prod")
        self.assertDenied("tofu destroy", "prod")
        self.assertDenied("curl -X POST https://api.prod.acme.io/v1/jobs", "prod")
        self.assertDenied("curl -sS --data '{}' https://api.client.example/x", "prod")
        self.assertAllowed("terraform plan")
        self.assertAllowed("gcloud projects get-iam-policy acme")
        self.assertAllowed("curl -s https://api.prod.acme.io/health")
        self.assertAllowed("curl -X POST https://staging.acme.io/x")

    def test_anchor_allows_approved_item(self):
        day = TODAY.isoformat()
        with open(os.path.join(self.inbox, day + ".md"), "w") as f:
            f.write("## Rotate keys\n1. Rotate?\n   - approved: 10:42 in session #rotate-keys\n"
                    "2. Other #pending-thing (no approval)\n")
        self.assertAllowed("PROD_WRITE_OK=inbox/%s.md#rotate-keys kubectl apply -f k.yaml -n x-prod" % day)
        self.assertAllowed("export PROD_WRITE_OK=inbox/%s.md#rotate-keys; kubectl delete pod p -n x-prod" % day)
        self.assertDenied("PROD_WRITE_OK=inbox/%s.md#pending-thing kubectl apply -n x-prod" % day, "prod")
        self.assertDenied("PROD_WRITE_OK=inbox/%s.md#rotate kubectl apply -n x-prod" % day, "prod")
        self.assertDenied("PROD_WRITE_OK=inbox/2020-01-01.md#rotate-keys kubectl apply -n x-prod", "prod")
        self.assertDenied("PROD_WRITE_OK=../../etc/passwd kubectl apply -n x-prod", "prod")

    def test_anchor_never_unlocks_secrets(self):
        day = TODAY.isoformat()
        with open(os.path.join(self.inbox, day + ".md"), "w") as f:
            f.write("approved: now #k\n")
        self.assertDenied("PROD_WRITE_OK=inbox/%s.md#k kubectl get secret s -n x-prod -o yaml" % day, "secret")

    # secrets
    def test_secret_printing_denied(self):
        for cmd in ("kubectl get secret db -n x -o yaml",
                    "kubectl get secrets -o json",
                    "kubectl get secret/db -ojsonpath='{.data.pw}' | base64 -d",
                    "kubectl get secret db -o=yaml 2>/dev/null",
                    "kubectl exec -n x-prod api-0 -- env",
                    "kubectl exec api-0 -- printenv DATABASE_URL",
                    "kubectl exec api-0 -- python -c 'import os; print(os.environ)'",
                    "kubectl exec api-0 -- sh -c 'env | grep KEY'",
                    "kubectl exec api-0 -- cat /proc/1/environ",
                    "gcloud secrets versions access latest --secret=db-pw",
                    "gcloud secrets versions access latest --secret=sa | jq -r .private_key",
                    "kubectl get secret s -o json | jq -r '.data.TOKEN'",
                    "kubectl exec d -- node -e 'console.log(process.env)'",
                    "kubectl exec d -- sh -c 'env > /tmp/e; cat /tmp/e'",
                    "kubectl exec d -- sh -c 'env | grep DB_'",
                    # the 02/12 leak: multi-line JSON key values survive cut
                    "kubectl --context $C -n api exec $P -- sh -c 'python3 -V; env | cut -d= -f1 | grep -i -E \"DB|PG\"'",
                    "kubectl exec d -- python3 -c 'import os; print(dict(os.environ))'",
                    "security find-generic-password -s slack -w",
                    "cat ~/keys/sa-credentials.json",
                    "head -c 200 deploy/tls.key",
                    "cat server.pem",
                    "cat .env",
                    "tail .env.production"):
            self.assertDenied(cmd, "secret")

    def test_secret_safe_forms_allowed(self):
        for cmd in ("kubectl get secret db -n x -o json | jq '.data | keys'",
                    "kubectl get secret db -o yaml | wc -c",
                    "kubectl get secrets -n x",
                    "kubectl get secret db -o yaml > /tmp/db.yaml",
                    "kubectl exec api-0 -- /usr/bin/env python manage.py check",
                    "kubectl exec d -- python3 -c 't=[v for k,v in os.environ.items() if k.endswith(\"X\")]'",
                    "kubectl -n n8n exec $P -- env N8N_PORT=5690 n8n execute --id 3",
                    "kubectl exec d -- python -c 'import os; u=os.environ[\"API_URL\"]; print(u)'",
                    "kubectl get secret s -o json | jq -r '.data|has(\"TOKEN\")'",
                    "gcloud secrets versions access latest --secret=sa | python3 -I -c 'import sys'",
                    "security find-generic-password -s x -w | jq -c 'keys'",
                    "sed -i '' -e '/^<<<<<<< HEAD$/d' -e '/^=======$/d' f.md",
                    "PW=$(gcloud secrets versions access latest --secret=db-pw)",
                    "gcloud secrets versions access latest --secret=x > /tmp/x",
                    "gcloud secrets versions access latest --secret=x | wc -c",
                    "TOKEN=$(security find-generic-password -s slack -w)",
                    "cat .env.example",
                    "ls ~/keys/*.pem",
                    "cat README.md"):
            self.assertAllowed(cmd)

    # rollout and fail-safe
    def test_observe_mode_logs_without_denying(self):
        self.enforce(date=FUTURE)
        self.assertAllowed("kubectl get secret db -o yaml")
        self.assertAllowed("kubectl delete pod p -n x-prod")
        log = self.observed()
        self.assertEqual([r["would"] for r in log], ["deny", "deny"])
        self.assertEqual([r["kind"] for r in log], ["secret", "prod"])

    def test_enforced_denials_are_logged(self):
        self.assertDenied("kubectl delete pod p -n x-prod")
        self.assertEqual(self.observed()[0]["would"], "deny(enforced)")

    def test_missing_config_uses_defaults(self):
        os.remove(self.config)
        out = self.bash("kubectl get secret db -o yaml")
        expected_enforced = TODAY >= datetime.date(2026, 12, 6)
        self.assertEqual(out is not None, expected_enforced)
        self.assertEqual(len(self.observed()), 1)

    def test_garbage_input_is_allowed(self):
        self.assertIsNone(self.run_hook(None, raw="not json"))
        self.assertIsNone(self.run_hook({"tool_name": "Read", "tool_input": {"file_path": "/x.pem"}}))
        self.assertIsNone(self.bash(""))

    def test_prod_context_from_local_patterns(self):
        self.enforce(prod_patterns=["^gke_acme_region-a_cluster-main$"])
        self.assertDenied("kubectl --context gke_acme_region-a_cluster-main -n api exec p -- ls", "prod")
        self.assertAllowed("kubectl --context gke_acme_europe-west1_dev-cluster -n api exec p -- ls")
        self.assertDenied("C=gke_acme_region-a_cluster-main; P=api-0; "
                          "kubectl --context $C -n api exec $P -- ls", "prod")
        self.assertDenied("export NS=shop-prod && kubectl delete pod p -n ${NS}", "prod")
        ctx = "--context gke_acme_region-a_cluster-main "
        self.assertAllowed("kubectl " + ctx + "delete job -n api-dev -l purpose=t")
        self.assertAllowed("kubectl " + ctx + "apply --dry-run=server -f x.yaml")
        self.assertAllowed("kubectl " + ctx + "create --dry-run=client -f - -o json")
        self.assertDenied("kubectl " + ctx + "apply --dry-run=none -f x.yaml", "prod")
        self.assertDenied("kubectl " + ctx + "-n api rollout restart deploy/api", "prod")

    def test_heredoc_body_is_not_shell(self):
        self.assertAllowed("python3 - <<'EOF'\nprint('it's kubectl delete -n x-prod')\nEOF\necho done")
        self.assertDenied("cat <<EOF > /tmp/x\nhi\nEOF\nkubectl delete pod p -n x-prod", "prod")

    def test_unbalanced_quotes_still_catch_secrets(self):
        self.assertDenied("kubectl get secret db -o yaml 'oops", "secret")
        self.assertAllowed("echo 'unbalanced")


# ------------------------------------------------------------------ director-guard


class DirectorGuard(HookCase):
    hook = "director-guard.py"
    SID = "sess-1"

    def setUp(self):
        super().setUp()
        self.write_config({"director_guard": {"enforce_from": PAST}})

    def prompt(self, text, **extra):
        p = {"session_id": self.SID, "hook_event_name": "UserPromptSubmit", "prompt": text}
        p.update(extra)
        return self.run_hook(p)

    def tool(self, name, inp, **extra):
        p = {"session_id": self.SID, "hook_event_name": "PreToolUse", "tool_name": name,
             "tool_input": inp, "cwd": "/repo"}
        p.update(extra)
        return self.run_hook(p)

    def own(self):
        return self.tool("Read", {"file_path": "/repo/src/app.py"})

    def test_no_marker_means_no_checks(self):
        for _ in range(6):
            self.assertIsNone(self.own())

    def test_budget_then_deny_then_reset_on_delegation(self):
        self.prompt("/direct ship the thing")
        for _ in range(3):
            self.assertIsNone(self.own())
        out = self.own()
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("worker brief", out["permissionDecisionReason"])
        self.assertIsNone(self.tool("Agent", {"prompt": "do it", "description": "x"}))
        self.assertIsNone(self.own())

    def test_t3_delegate_resets(self):
        self.prompt("<command-name>/resume-project</command-name> myproject")
        for _ in range(3):
            self.own()
        self.assertIsNotNone(self.own())
        self.assertIsNone(self.tool("mcp__t3-code__delegate_task", {}))
        self.assertIsNone(self.own())

    def test_skill_tool_starts_director(self):
        self.assertIsNone(self.tool("Skill", {"skill": "resume-project", "args": "x"}))
        for _ in range(3):
            self.own()
        self.assertIsNotNone(self.own())

    def test_free_calls_do_not_count(self):
        self.prompt("/direct x")
        home = os.path.expanduser("~")
        free = [
            ("Bash", {"command": "gh pr checks 12 -R org/repo"}),
            ("Bash", {"command": "gh pr view 12 --json state && git status"}),
            ("Bash", {"command": "cd /repo && git log --oneline -5 | head"}),
            ("Bash", {"command": "ls ~/.claude/inbox | wc -l"}),
            ("Bash", {"command": "cat %s/.claude/inbox/2026-12-03.md" % home}),
            ("Bash", {"command": "~/.claude/bin/slack-wait.sh C1 123"}),
            ("Read", {"file_path": home + "/.claude/inbox/2026-12-03.md"}),
            ("Write", {"file_path": home + "/.claude/spend/2026-12-03.tsv", "content": ""}),
            ("Edit", {"file_path": home + "/.claude/projects/p/memory/MEMORY.md"}),
            ("Read", {"file_path": home + "/.claude/research/x/impl-guards.md"}),
            ("mcp__claude_ai_Slack__slack_read_thread", {}),
            ("mcp__t3-code__task_status", {}),
            ("Artifact", {"action": "read", "url": "u"}),
            ("ToolSearch", {"query": "x"}),
            ("SendMessage", {"to": "a", "message": "m"}),
            ("Bash", {"command": "cat >> ~/.claude/inbox/2026-12-03.md <<'EOF'\n## x\n- y\nEOF"}),
            ("Bash", {"command": "cd ~/.claude/projects/p/memory && python3 - <<'EOF'\nopen('a').read()\nEOF"}),
            ("Bash", {"command": "for n in 1 2; do gh pr view $n -R o/r --json state -q .state; done"}),
            ("Bash", {"command": "cd /tmp; gh pr checks 9 -R o/r | grep -vE pass | tail -3"}),
            ("Bash", {"command": "S=/private/tmp/claude-501/proj/sess/scratchpad; cat $S/report.md"}),
            ("Bash", {"command": "tail -5 /private/tmp/claude-501/proj/sess/tasks/b1.output; date"}),
            ("Bash", {"command": "until gh pr view 9 --json state -q .state | grep -q MERGED; do sleep 20; done"}),
            ("Bash", {"command": "echo \"$(date +%H:%M)\t0\tx\" >> ~/.claude/spend/2026-12-03.tsv"}),
        ]
        for _ in range(2):
            for name, inp in free:
                self.assertIsNone(self.tool(name, inp), name)
        for _ in range(3):
            self.assertIsNone(self.own())
        self.assertIsNotNone(self.own())

    def test_own_work_examples_count(self):
        self.prompt("/direct x")
        own = [
            ("Bash", {"command": "kubectl get pods -n x"}),
            ("Bash", {"command": "gh pr diff 12"}),
            ("Bash", {"command": "cat $(ls ~/.claude/inbox/*.md)"}),
            ("Grep", {"pattern": "x", "path": "/repo"}),
        ]
        maybe_free_but_own = [
            "cd /repo && grep -n foo app.py",
            "gh pr merge 3 --squash",
            "cat >> /repo/notes.md <<'EOF'\nx\nEOF",
            "cd ~/.claude/inbox && kubectl get pods -n x",
            "echo $(kubectl get pods)",
        ]
        from importlib import util
        spec = util.spec_from_file_location("dg", os.path.join(HOOKS, "director-guard.py"))
        dg = util.module_from_spec(spec)
        spec.loader.exec_module(dg)
        for cmd in maybe_free_but_own:
            self.assertEqual(dg.classify("Bash", {"command": cmd}, "/repo"), "own", cmd)
        self.assertEqual(dg.classify("Bash", {"command": "cat a.md"}, os.path.expanduser("~/.claude/inbox")), "free")
        for name, inp in own[:3]:
            self.assertIsNone(self.tool(name, inp), name)
        self.assertIsNotNone(self.tool(*own[3]))
        self.assertIsNotNone(self.tool("mcp__t3-code__preview_open", {}))
        self.assertIsNotNone(self.tool("Artifact", {"action": "publish", "file_path": "/x.html"}))

    def test_subagent_calls_are_skipped(self):
        self.prompt("/direct x")
        for _ in range(6):
            self.assertIsNone(self.tool("Read", {"file_path": "/repo/a"}, agent_id="ag-1"))
        for _ in range(3):
            self.assertIsNone(self.own())

    def test_hands_on_grants_calls(self):
        self.write_config({"director_guard": {"enforce_from": PAST, "hands_on_calls": 5}})
        self.prompt("/direct x")
        for _ in range(3):
            self.own()
        self.assertIsNotNone(self.own())
        self.prompt("/hands-on")
        for _ in range(5):
            self.assertIsNone(self.own())
        self.assertIsNotNone(self.own())
        self.assertIn("hands-on", [r["event"] for r in self.observed()])

    def test_relayed_or_injected_hands_on_refused(self):
        self.prompt("/direct x")
        for _ in range(3):
            self.own()
        self.prompt("[T3 Code: the agent in T3 thread x sent this message, not the user.]\n/hands-on")
        self.prompt("/hands-on", source="loop_wakeup")
        self.assertIsNotNone(self.own())
        self.assertEqual(
            [r["event"] for r in self.observed()].count("hands-on-refused"), 2)

    def test_observe_mode_logs_only(self):
        self.write_config({"director_guard": {"enforce_from": FUTURE}})
        self.prompt("/direct x")
        for _ in range(6):
            self.assertIsNone(self.own())
        events = [r for r in self.observed() if r["event"] == "would-deny"]
        self.assertEqual(len(events), 3)
        self.assertFalse(events[0]["enforced"])

    def test_disabled(self):
        self.write_config({"director_guard": {"enforce_from": PAST, "enabled": False}})
        self.prompt("/direct x")
        for _ in range(5):
            self.assertIsNone(self.own())

    def test_garbage_and_state_errors_fail_open(self):
        self.assertIsNone(self.run_hook(None, raw="{"))
        self.prompt("/direct x")
        state = os.path.join(self.dir, "state", "director", self.SID + ".json")
        with open(state, "w") as f:
            f.write("not json")
        for _ in range(5):
            self.assertIsNone(self.own())


if __name__ == "__main__":
    unittest.main()
