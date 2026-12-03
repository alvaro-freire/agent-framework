"""Tests for hooks/cleanup.py and bin/leftover.

The fixtures replay leftovers agents really left on 03/12/2026: a worker's
scratch worktree, a `git worktree add .worktrees/<name>` left in a repo, a
detached `docker run` container and a background dev server.
Run: python3 -m unittest discover -s tests -v
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


def read(path):
    with open(path) as f:
        return f.read()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "cleanup.py")
HELPER = os.path.join(ROOT, "bin", "leftover")

FAKE_DOCKER = """#!/bin/sh
# Fake docker: containers are files in $FAKE_DOCKER_DIR.
d="$FAKE_DOCKER_DIR"
case "$1" in
  run) id=4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a
       for a in "$@"; do [ "$prev" = "--name" ] && id="$a"; prev="$a"; done
       touch "$d/$(printf %s "$id" | cut -c1-12)"; echo "$id";;
  inspect) ref="$4"; [ -f "$d/$ref" ] && echo true && exit 0; echo "Error: No such object" >&2; exit 1;;
  rm) rm -f "$d/$3";;
  ps) for f in "$d"/compose-*; do [ -f "$f" ] && echo "$f" | grep -q "$(echo "$4" | cut -d= -f2)" && echo abc123; done; exit 0;;
esac
"""

FAKE_LSOF = """#!/bin/sh
# Fake lsof: listening ports are files $FAKE_LSOF_DIR/<port> holding a pid.
for a in "$@"; do case "$a" in -iTCP:*) port="${a#-iTCP:}";; esac; done
[ -f "$FAKE_LSOF_DIR/$port" ] && cat "$FAKE_LSOF_DIR/$port" && exit 0
exit 1
"""


def load_module(claude_home):
    """Import hooks/cleanup.py with every path pointed at a temp dir, so
    in-process tests never write to the real ~/.claude."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("cleanup_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.CLAUDE = claude_home
    mod.STATE = os.path.join(claude_home, "state", "leftovers")
    mod.CONFIG = os.path.join(claude_home, "agent-framework.local.json")
    mod.OBSERVE_LOG = os.path.join(claude_home, "hook-observe.jsonl")
    mod.INBOX = os.path.join(claude_home, "inbox")
    return mod


class Env:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="cleanup-test-")
        self.home = os.path.join(self.tmp, "home")
        self.claude = os.path.join(self.home, ".claude")
        self.t3 = os.path.join(self.home, ".t3")
        self.bin = os.path.join(self.tmp, "bin")
        self.docker_dir = os.path.join(self.tmp, "docker")
        self.lsof_dir = os.path.join(self.tmp, "lsof")
        for d in (self.claude, self.t3, self.bin, self.docker_dir, self.lsof_dir):
            os.makedirs(d)
        for name, body in (("docker", FAKE_DOCKER), ("lsof", FAKE_LSOF)):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        gitcfg = os.path.join(self.tmp, "gitconfig")
        with open(gitcfg, "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.com\n[commit]\n\tgpgsign = false\n"
                    "[init]\n\tdefaultBranch = main\n")
        self.env = dict(os.environ, HOME=self.home, CLAUDE_HOME=self.claude, T3_HOME=self.t3,
                        PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                        FAKE_DOCKER_DIR=self.docker_dir, FAKE_LSOF_DIR=self.lsof_dir,
                        GIT_CONFIG_GLOBAL=gitcfg, GIT_CONFIG_NOSYSTEM="1")
        self.env.pop("COMPOSE_PROJECT_NAME", None)
        self.enforce("2000-01-01")

    def enforce(self, date, **extra):
        cfg = {"guards": {"cleanup": dict({"enforce_from": date}, **extra)}}
        with open(os.path.join(self.claude, "agent-framework.local.json"), "w") as f:
            json.dump(cfg, f)

    def sh(self, cmd, cwd=None):
        return subprocess.run(cmd, shell=True, cwd=cwd or self.tmp, env=self.env,
                              capture_output=True, text=True, check=True).stdout

    def hook(self, payload):
        p = subprocess.run([sys.executable, "-I", HOOK], input=json.dumps(payload), env=self.env,
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout) if p.stdout.strip() else None

    def bash(self, command, cwd, session="s1", agent=None, response=None, background=False):
        """Run the command for real (unless response is given), then feed PostToolUse."""
        if response is None:
            response = {"stdout": self.sh(command, cwd), "stderr": "", "interrupted": False}
        payload = {"session_id": session, "cwd": cwd, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command, "run_in_background": background} if background
                   else {"command": command}, "tool_response": response, "tool_use_id": "toolu_x"}
        if agent:
            payload["agent_id"] = agent
        return self.hook(payload)

    def stop(self, session="s1", agent=None, active=False, tasks=None):
        payload = {"session_id": session, "cwd": self.tmp, "stop_hook_active": active,
                   "hook_event_name": "SubagentStop" if agent else "Stop"}
        if agent:
            payload["agent_id"] = agent
        if tasks is not None:
            payload["background_tasks"] = tasks
        return self.hook(payload)

    def ids(self, session="s1", agent=None):
        name = session + ("." + agent if agent else "") + ".jsonl"
        path = os.path.join(self.claude, "state", "leftovers", name)
        if not os.path.exists(path):
            return []
        return [json.loads(l)["id"] for l in read(path).splitlines() if l.startswith('{"') and '"t": "item"' in l]

    def keep(self, iid, reason):
        return subprocess.run([sys.executable, "-I", HELPER, "keep", iid, reason], env=self.env,
                              capture_output=True, text=True)

    def repo(self, name):
        """A repo with an origin remote and one pushed commit on main."""
        bare = os.path.join(self.tmp, "remotes", name + ".git")
        path = os.path.join(self.tmp, "src", name)
        os.makedirs(os.path.dirname(bare), exist_ok=True)
        os.makedirs(path)
        self.sh("git init -q --bare %s" % bare)
        self.sh("git init -q && echo a > a && git add a && git commit -qm init && "
                "git remote add origin %s && git push -q origin main" % bare, cwd=path)
        return path

    def observe_lines(self):
        p = os.path.join(self.claude, "hook-observe.jsonl")
        return [json.loads(l) for l in read(p).splitlines()] if os.path.exists(p) else []

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()


class ReplayLeftovers(Base):
    def test_worker_scratch_worktree_for_rumi_api(self):
        """A worker (subagent) adds a scratch worktree, pushes its branch, leaves it."""
        repo = self.e.repo("rumi-api")
        scratch = os.path.join(self.e.tmp, "scratchpad", "rollout", "rumi-api")
        cmd = "git worktree add %s -b chore/1237-platform-v1.4.0 origin/main" % scratch
        self.e.bash(cmd, repo, agent="a1")
        self.e.sh("git push -q -u origin chore/1237-platform-v1.4.0", cwd=scratch)
        self.assertEqual(len(self.e.ids(agent="a1")), 1)
        self.assertIsNone(self.e.stop(), "the main thread must not inherit a subagent's items")
        out = self.e.stop(agent="a1")
        self.assertEqual(out["decision"], "block")
        self.assertIn("Clean up before you finish", out["reason"])
        self.assertIn("worktree remove", out["reason"])
        self.assertIn(scratch, out["reason"])
        self.assertIn("clean and pushed", out["reason"])
        self.e.sh("git worktree remove %s" % scratch, cwd=repo)
        self.assertIsNone(self.e.stop(agent="a1", active=True))

    def test_engineering_platform_dot_worktrees_left_behind(self):
        repo = self.e.repo("engineering-platform")
        self.e.bash("git worktree add .worktrees/spend-keys-race -b fix/spend-keys-race", repo)
        wt = os.path.join(repo, ".worktrees", "spend-keys-race")
        self.e.sh("echo b > b && git add b && git commit -qm wip", cwd=wt)
        out = self.e.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("unpushed", out["reason"])
        self.assertIn("leftover keep", out["reason"])
        (iid,) = self.e.ids()
        r = self.e.keep(iid, "PR #140 still in review")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(self.e.stop(active=True))

    def test_dot_worktrees_removed_passes(self):
        repo = self.e.repo("engineering-platform")
        self.e.bash("cd %s && git worktree add .worktrees/spend-keys-race origin/main" % repo, self.e.tmp)
        self.assertEqual(self.e.stop()["decision"], "block")
        self.e.sh("git worktree remove .worktrees/spend-keys-race", cwd=repo)
        self.assertIsNone(self.e.stop(active=True))

    def test_docker_run_container_left_running(self):
        self.e.bash("docker run -d --rm -p 5432:5432 postgres:16", self.e.tmp)
        out = self.e.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("docker rm -f 4f2a9c0d1e3b", out["reason"])
        self.e.sh("docker rm -f 4f2a9c0d1e3b")
        self.assertIsNone(self.e.stop(active=True))

    def test_named_container_keep_note(self):
        self.e.bash("docker run --name pg-test -d postgres:16", self.e.tmp)
        out = self.e.stop()
        self.assertIn("docker rm -f pg-test", out["reason"])
        (iid,) = self.e.ids()
        self.assertEqual(self.e.keep(iid, "shared fixture for the next worker").returncode, 0)
        self.assertIsNone(self.e.stop(active=True))

    def test_background_dev_server(self):
        resp = {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "b1bp3m7tr"}
        self.e.bash("npm run dev -- --port 5173", self.e.tmp, response=resp, background=True)
        running = [{"id": "b1bp3m7tr", "type": "shell", "status": "running", "command": "npm run dev"}]
        out = self.e.stop(tasks=running)
        self.assertEqual(out["decision"], "block")
        self.assertIn("TaskStop", out["reason"])
        self.assertIn("b1bp3m7tr", out["reason"])
        self.assertIsNone(self.e.stop(active=True, tasks=[]))

    def test_detached_dev_server_by_port(self):
        self.e.bash("nohup python3 -m http.server 8765 >/dev/null 2>&1 &", self.e.tmp,
                    response={"stdout": "", "stderr": "", "interrupted": False})
        with open(os.path.join(self.e.lsof_dir, "8765"), "w") as f:
            f.write("4242\n")
        out = self.e.stop()
        self.assertIn("kill 4242", out["reason"])
        os.remove(os.path.join(self.e.lsof_dir, "8765"))
        self.assertIsNone(self.e.stop(active=True))


class Rules(Base):
    def test_block_counter_stops_at_two_then_inbox(self):
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertEqual(self.e.stop(active=True)["decision"], "block")
        self.assertIsNone(self.e.stop(active=True))
        self.assertIsNone(self.e.stop())
        day = datetime.date.today().isoformat()
        text = read(os.path.join(self.e.claude, "inbox", day + ".md"))
        self.assertIn("## Leftovers", text)
        self.assertEqual(text.count("docker rm -f 4f2a9c0d1e3b"), 1, "one inbox line per session")
        events = [l["event"] for l in self.e.observe_lines()]
        self.assertEqual(events.count("block(enforced)"), 2)

    def test_inbox_line_goes_under_existing_leftovers_heading(self):
        day = datetime.date.today().isoformat()
        os.makedirs(os.path.join(self.e.claude, "inbox"))
        path = os.path.join(self.e.claude, "inbox", day + ".md")
        with open(path, "w") as f:
            f.write("# Inbox\n\n## Leftovers\n\n- older line\n\n## Questions\n\n- q\n")
        self.e.enforce("2000-01-01", max_blocks=0)
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertIsNone(self.e.stop())
        lines = read(path).splitlines()
        i = lines.index("- older line")
        self.assertIn("docker rm -f", lines[i + 1])
        self.assertLess(i + 1, lines.index("## Questions"))

    def test_t3_worktree_ignored_by_path(self):
        repo = self.e.repo("rumi-app")
        t3wt = os.path.join(self.e.t3, "worktrees", "rumi-app", "t3-1a2b3c4d-0011223344556677")
        os.makedirs(os.path.dirname(t3wt))
        self.e.bash("git worktree add %s -b t3/1a2b3c4d" % t3wt, repo)
        self.assertEqual(self.e.ids(), [])
        self.assertIsNone(self.e.stop())

    def test_t3_worktree_ignored_by_configured_dir_and_branch(self):
        custom = os.path.join(self.e.tmp, "t3wt")
        os.makedirs(os.path.join(self.e.t3, "userdata"))
        with open(os.path.join(self.e.t3, "userdata", "settings.json"), "w") as f:
            json.dump({"worktreesDirectory": custom}, f)
        repo = self.e.repo("cowtrol-api")
        self.e.bash("git worktree add %s/x origin/main" % custom, repo)
        self.assertEqual(self.e.ids(), [])
        self.e.bash("git worktree add ../elsewhere -b t3code/9f8e7d6c", repo)
        self.assertEqual(len(self.e.ids()), 1)
        self.assertIsNone(self.e.stop(), "a t3code/<hex8> branch is T3's")

    def test_unrecorded_things_are_not_required(self):
        repo = self.e.repo("budget")
        self.e.sh("git worktree add ../manual origin/main", cwd=repo)
        self.e.sh("docker run -d redis")
        self.assertIsNone(self.e.stop())

    def test_failed_or_interrupted_command_not_recorded(self):
        self.e.bash("docker run -d postgres:16", self.e.tmp,
                    response={"stdout": "4f2a9c0d1e3b", "interrupted": True})
        self.assertEqual(self.e.ids(), [])

    def test_finite_background_task_not_a_leftover(self):
        resp = {"stdout": "", "interrupted": False, "backgroundTaskId": "bx"}
        self.e.bash("~/.claude/bin/slack-wait.sh C123 1700000000.0", self.e.tmp, response=resp, background=True)
        self.e.bash("pytest -q", self.e.tmp, response=resp, background=True)
        self.assertEqual(self.e.ids(), [])

    def test_clone_must_go(self):
        src = self.e.repo("design-system")
        self.e.bash("git clone -q %s ds-copy" % src, self.e.tmp)
        out = self.e.stop()
        self.assertIn("rm -rf", out["reason"])
        self.assertIn("ds-copy", out["reason"])
        shutil.rmtree(os.path.join(self.e.tmp, "ds-copy"))
        self.assertIsNone(self.e.stop(active=True))

    def test_observe_mode_logs_and_allows(self):
        self.e.enforce("2999-01-01")
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertIsNone(self.e.stop())
        would = [l for l in self.e.observe_lines() if l["event"] == "would-block"]
        self.assertEqual(len(would), 1)
        self.assertIn("docker rm -f", would[0]["reason"])

    def test_default_date_observes_until_2026_12_06(self):
        os.remove(os.path.join(self.e.claude, "agent-framework.local.json"))
        cleanup = load_module(self.e.claude)
        self.assertFalse(cleanup.enforcing({}, {}, today=datetime.date(2026, 12, 5)))
        self.assertTrue(cleanup.enforcing({}, {}, today=datetime.date(2026, 12, 6)))
        self.assertFalse(cleanup.enforcing({"enforce_from": "soon"}, {}, today=datetime.date(2027, 1, 1)))

    def test_disabled(self):
        self.e.enforce("2000-01-01", enabled=False)
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertEqual(self.e.ids(), [])

    def test_fail_safe_on_garbage(self):
        p = subprocess.run([sys.executable, "-I", HOOK], input="{not json", env=self.e.env,
                           capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout), (0, ""))
        self.assertEqual(self.e.observe_lines()[-1]["event"], "error")

    def test_fail_safe_on_corrupt_state(self):
        d = os.path.join(self.e.claude, "state", "leftovers")
        os.makedirs(d)
        with open(os.path.join(d, "s1.jsonl"), "w") as f:
            f.write('{"t": "item", "id": "wt-x", "kind": "worktree"}\nnot json\n')
        self.assertIsNone(self.e.stop())

    def test_helper_rejects_unknown_id_and_empty_reason(self):
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        (iid,) = self.e.ids()
        self.assertNotEqual(self.e.keep("wt-nope", "x").returncode, 0)
        self.assertNotEqual(self.e.keep(iid, "  ").returncode, 0)


class Parse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cleanup-parse-")
        cls.c = load_module(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def kinds(self, cmd, cwd="/w", resp=None):
        return [(i["kind"], i.get("path") or i.get("ref") or i.get("project") or i.get("name"))
                for i in self.c.parse_created(cmd, cwd, resp or {})]

    def test_worktree_forms(self):
        self.assertEqual(self.kinds("git worktree add -b x ../wt origin/main"), [("worktree", "/wt")])
        self.assertEqual(self.kinds("git -C /r worktree add .worktrees/a"), [("worktree", "/r/.worktrees/a")])
        self.assertEqual(self.kinds("cd /r && git worktree add ../b x"), [("worktree", "/b")])
        self.assertEqual(self.kinds("git worktree list"), [])

    def test_clone_forms(self):
        self.assertEqual(self.kinds("git clone --depth 1 git@github.com:o/repo.git"), [("clone", "/w/repo")])
        self.assertEqual(self.kinds("git clone https://x/o/r d2"), [("clone", "/w/d2")])

    def test_compose_and_clusters(self):
        self.assertEqual(self.kinds("docker compose -p Demo up -d"), [("compose", "demo")])
        self.assertEqual(self.kinds("docker compose up"), [])
        self.assertEqual(self.kinds("kind create cluster --name t"), [("cluster", "t")])
        self.assertEqual(self.kinds("k3d cluster create"), [("cluster", "k3s-default")])
        self.assertEqual(self.kinds("minikube start -p m2"), [("cluster", "m2")])

    def test_docker_foreground_not_recorded(self):
        self.assertEqual(self.kinds("docker run --rm alpine echo hi"), [])
        self.assertEqual(self.kinds("docker run -dit --name n alpine"), [("container", "n")])

    def test_redirect_is_not_background(self):
        self.assertEqual(self.kinds("npm run dev > log 2>&1"), [])
        self.assertEqual(self.kinds("npm run dev &> log"), [])
        self.assertEqual(self.kinds("npm run dev > log 2>&1 &"), [("process", None)])

    def test_variables_in_paths(self):
        self.assertEqual(self.kinds("S=/tmp/s; git clone https://x/o/r $S/af"), [("clone", "/tmp/s/af")])
        self.assertEqual(self.kinds("export W=/x && git worktree add ${W}/wt"), [("worktree", "/x/wt")])
        self.assertEqual(self.kinds("git clone https://x/o/r $UNSET_VAR_XYZ/af"), [])

    def test_long_running_background_patterns(self):
        bg = {"backgroundTaskId": "b1"}
        self.assertEqual(self.kinds("gh run watch 123", resp=bg), [])
        self.assertEqual(self.kinds("cd /x && watch -n 5 kubectl get pods", resp=bg), [("task", None)])
        self.assertEqual(self.kinds("kubectl -n a port-forward svc/x 8080:80", resp=bg), [("task", None)])
        self.assertEqual(self.kinds("uvicorn app:app --port 8103", resp=bg), [("task", None)])

    def test_bad_quoting_does_not_crash(self):
        self.assertEqual(self.kinds("echo 'unterminated"), [])


if __name__ == "__main__":
    unittest.main()
