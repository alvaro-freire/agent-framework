"""Tests for hooks/cleanup.py and bin/leftover.

The fixtures replay leftovers agents really left on 03/12/2026: a worker's
scratch worktree, a `git worktree add .worktrees/<name>` left in a repo, a
detached `docker run` container and a background dev server. Process tests
start real (fake-npm) processes tagged with a per-test CLAUDE_CODE_SESSION_ID,
the way the Bash tool tags them, and kill them in tearDown.
Run: python3 -m unittest discover -s tests -v
"""
import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text=""):
    with open(path, "w") as f:
        f.write(text)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "hooks", "cleanup.py")
HELPER = os.path.join(ROOT, "bin", "leftover")

FAKE_DOCKER = """#!/bin/sh
# Fake docker. A container is a file $FAKE_DOCKER_DIR/c-<name or id12> holding
# its full id; composedir-<basename of project dir> and composeproj-<project>
# hold the ids of a compose project's containers.
d="$FAKE_DOCKER_DIR"
[ -n "$FAKE_DOCKER_SLOW" ] && sleep 6   # not exec: a grandchild holds the pipe
last=""; prev=""; pd=""; filt=""
for a in "$@"; do
  [ "$prev" = "--project-directory" ] && pd="$a"
  [ "$prev" = "--filter" ] && filt="$a"
  prev="$a"; last="$a"
done
case "$1" in
  run) id="${FAKE_DOCKER_ID:-4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a9c0d1e3b4f2a}"; name=""; prev=""
       for a in "$@"; do [ "$prev" = "--name" ] && name="$a"; prev="$a"; done
       [ -n "$name" ] && [ -z "$FAKE_DOCKER_ID" ] && id=$(printf %s "$name" | shasum -a 256 | cut -c1-64)
       ref="${name:-$(printf %s "$id" | cut -c1-12)}"
       echo "$id" > "$d/c-$ref"; echo "$id";;
  inspect) f="$d/c-$last"
       if [ ! -f "$f" ]; then f=$(grep -l "^$last" "$d"/c-* 2>/dev/null | head -1); fi
       [ -n "$f" ] && [ -f "$f" ] || { echo "Error: No such object" >&2; exit 1; }
       case "$3" in *Id*) cat "$f";; *) echo true;; esac;;
  rm) rm -f "$d/c-$3";;
  ps) case "$filt" in
        label=com.docker.compose.project=*) p="${filt#label=com.docker.compose.project=}"
            [ -f "$d/composeproj-$p" ] && cat "$d/composeproj-$p";;
        *) for f in "$d"/c-*; do [ -f "$f" ] && cat "$f"; done;;
      esac; exit 0;;
  compose) case " $* " in *" ps "*) f="$d/composedir-$(basename "$pd")"; [ -f "$f" ] && cat "$f"; exit 0;; esac;;
esac
"""

FAKE_MINIKUBE = """#!/bin/sh
# Fake minikube: a profile is a file $FAKE_K8S_DIR/minikube-<name>.
d="$FAKE_K8S_DIR"; name=minikube; prev=""
for a in "$@"; do { [ "$prev" = "-p" ] || [ "$prev" = "--profile" ]; } && name="$a"; prev="$a"; done
case "$1" in
  start) [ -f "$d/minikube-$name" ] && echo "Updating the running docker \\"$name\\" container ..."
         touch "$d/minikube-$name";;
  status) [ -f "$d/minikube-$name" ];;
  profile) printf '{"invalid":[],"valid":['; sep=""
           for f in "$d"/minikube-*; do [ -f "$f" ] && printf '%s{"Name":"%s"}' "$sep" "${f##*/minikube-}" && sep=,; done
           echo ']}';;
esac
"""

FAKE_KIND = """#!/bin/sh
# Fake kind: a cluster is a file $FAKE_K8S_DIR/kind-<name>.
d="$FAKE_K8S_DIR"
case "$1 $2" in
  "get clusters") for f in "$d"/kind-*; do [ -f "$f" ] && echo "${f##*/kind-}"; done; exit 0;;
  "create cluster") name=kind; prev=""; for a in "$@"; do [ "$prev" = "--name" ] && name="$a"; prev="$a"; done
                    touch "$d/kind-$name";;
esac
"""

FAKE_GH = """#!/bin/sh
# Fake gh: `gh pr list --head B ...` prints $FAKE_GH_DIR/<B with / as _>, else [].
[ -n "$FAKE_GH_FAIL" ] && exit 1
b=""; prev=""
for a in "$@"; do [ "$prev" = "--head" ] && b="$a"; prev="$a"; done
f="$FAKE_GH_DIR/$(printf %s "$b" | tr / _)"
if [ -f "$f" ]; then cat "$f"; else echo "[]"; fi
"""

FAKE_NPM = """#!/bin/sh
# Fake npm: a long-running process whose argv ends in `npm <args>`.
[ -n "$FAKE_NPM_EXIT" ] && exit 1
exec python3 -c 'import time; time.sleep(120)' npm "$@"
"""

FAKE_LSOF = """#!/bin/sh
# Fake lsof: listening ports are files $FAKE_LSOF_DIR/<port> holding a pid.
# Anything else (the cwd lookup) goes to the real lsof.
port=""
for a in "$@"; do case "$a" in -iTCP:*) port="${a#-iTCP:}";; esac; done
[ -z "$port" ] && exec /usr/sbin/lsof "$@"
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
    mod.INDEX = os.path.join(claude_home, "state", "leftovers-index")
    mod.KEY = os.path.join(claude_home, "state", "leftover.key")
    mod.CONFIG = os.path.join(claude_home, "agent-framework.local.json")
    mod.OBSERVE_LOG = os.path.join(claude_home, "hook-observe.jsonl")
    mod.INBOX = os.path.join(claude_home, "inbox")
    return mod


CREATED_DIRS = []  # every temp dir the tests make; tearDownModule checks they are gone


def tearDownModule():
    left = [d for d in CREATED_DIRS if os.path.exists(d)]
    if left:
        raise AssertionError("temp dirs left behind after the run: %s" % left)


def remove_tree(path):
    """rmtree that does not give up silently: make read-only dirs writable and
    retry, then fail loudly if anything is left."""
    def onerror(func, p, exc):
        try:
            os.chmod(os.path.dirname(p), 0o700)
            if os.path.isdir(p) and not os.path.islink(p):
                os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    for _ in range(5):
        if not os.path.lexists(path):
            return
        for root, dirs, _files in os.walk(path):
            for d in dirs:
                try:
                    os.chmod(os.path.join(root, d), 0o700)
                except OSError:
                    pass
        shutil.rmtree(path, onerror=onerror)
        time.sleep(0.2)
    if os.path.lexists(path):
        raise AssertionError("could not remove %s" % path)


class Env:
    def __init__(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cleanup-test-"))
        CREATED_DIRS.append(self.tmp)
        self.home = os.path.join(self.tmp, "home")
        self.claude = os.path.join(self.home, ".claude")
        self.t3 = os.path.join(self.home, ".t3")
        self.bin = os.path.join(self.tmp, "bin")
        self.docker_dir = os.path.join(self.tmp, "docker")
        self.lsof_dir = os.path.join(self.tmp, "lsof")
        self.gh_dir = os.path.join(self.tmp, "gh")
        self.k8s_dir = os.path.join(self.tmp, "k8s")
        for d in (self.claude, self.t3, self.bin, self.docker_dir, self.lsof_dir, self.gh_dir, self.k8s_dir):
            os.makedirs(d)
        for name, body in (("docker", FAKE_DOCKER), ("lsof", FAKE_LSOF), ("gh", FAKE_GH), ("npm", FAKE_NPM),
                           ("minikube", FAKE_MINIKUBE), ("kind", FAKE_KIND)):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        gitcfg = os.path.join(self.tmp, "gitconfig")
        with open(gitcfg, "w") as f:
            f.write("[user]\n\tname = t\n\temail = t@example.com\n[commit]\n\tgpgsign = false\n"
                    "[init]\n\tdefaultBranch = main\n")
        # Unique session ids, so processes from other tests never match.
        self.sid = "s1-" + os.urandom(4).hex()
        self.sids = {self.sid}
        self.env = dict(os.environ, HOME=self.home, CLAUDE_HOME=self.claude, T3_HOME=self.t3,
                        PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                        FAKE_DOCKER_DIR=self.docker_dir, FAKE_LSOF_DIR=self.lsof_dir, FAKE_GH_DIR=self.gh_dir,
                        FAKE_K8S_DIR=self.k8s_dir,
                        GIT_CONFIG_GLOBAL=gitcfg, GIT_CONFIG_NOSYSTEM="1")
        for k in ("COMPOSE_PROJECT_NAME", "CLAUDE_CODE_SESSION_ID", "FAKE_GH_FAIL", "FAKE_NPM_EXIT"):
            self.env.pop(k, None)
        self.enforce("2000-01-01")

    def enforce(self, date, **extra):
        cfg = {"guards": {"cleanup": dict({"enforce_from": date, "pr_cache_s": 0}, **extra)}}
        with open(os.path.join(self.claude, "agent-framework.local.json"), "w") as f:
            json.dump(cfg, f)

    def sh(self, cmd, cwd=None, session=None, **env):
        """Run like the Bash tool: own process group, the session id in the env."""
        e = dict(self.env, CLAUDE_CODE_SESSION_ID=session or self.sid, **env)
        return subprocess.run(cmd, shell=True, cwd=cwd or self.tmp, env=e, start_new_session=True,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True).stdout

    def hook(self, payload):
        p = subprocess.run([sys.executable, "-I", HOOK], input=json.dumps(payload), env=self.env,
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout) if p.stdout.strip() else None

    def bash(self, command, cwd, session=None, agent=None, response=None, background=False, pre=True,
             during=None, **env):
        """Feed PreToolUse (unless pre=False), run the command for real (unless
        response is given; `during` runs in its place too), then PostToolUse."""
        session = session or self.sid
        tool_input = {"command": command, "run_in_background": background} if background else {"command": command}
        base = {"session_id": session, "cwd": cwd, "tool_name": "Bash", "tool_input": tool_input,
                "tool_use_id": "toolu_" + os.urandom(6).hex()}
        if agent:
            base["agent_id"] = agent
        if pre:
            self.hook(dict(base, hook_event_name="PreToolUse"))
        t0 = time.time()
        if during:
            during()
        if response is None:
            response = {"stdout": self.sh(command, cwd, session=session, **env), "stderr": "", "interrupted": False}
        return self.hook(dict(base, hook_event_name="PostToolUse", tool_response=response,
                              duration_ms=int((time.time() - t0) * 1000) + 1))

    def stop(self, session=None, agent=None, active=False, tasks=None):
        payload = {"session_id": session or self.sid, "cwd": self.tmp, "stop_hook_active": active,
                   "hook_event_name": "SubagentStop" if agent else "Stop"}
        if agent:
            payload["agent_id"] = agent
        if tasks is not None:
            payload["background_tasks"] = tasks
        return self.hook(payload)

    def state_file(self, session=None, agent=None):
        name = (session or self.sid) + ("." + agent if agent else "") + ".jsonl"
        return os.path.join(self.claude, "state", "leftovers", name)

    def items(self, session=None, agent=None):
        path = self.state_file(session, agent)
        if not os.path.exists(path):
            return []
        return [json.loads(l) for l in read(path).splitlines() if l.startswith('{"') and '"t": "item"' in l]

    def ids(self, session=None, agent=None):
        return [i["id"] for i in self.items(session, agent)]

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

    def pr(self, branch, state, number=12):
        with open(os.path.join(self.gh_dir, branch.replace("/", "_")), "w") as f:
            json.dump([{"number": number, "state": state}], f)

    def observe_lines(self):
        p = os.path.join(self.claude, "hook-observe.jsonl")
        return [json.loads(l) for l in read(p).splitlines()] if os.path.exists(p) else []

    def inbox(self):
        p = os.path.join(self.claude, "inbox", datetime.date.today().isoformat() + ".md")
        return read(p) if os.path.exists(p) else ""

    def session_pids(self):
        c = load_module(self.claude)
        return [p for p, r in c.proc_table().items() if r["sid"] in self.sids]

    def close(self):
        """Kill this test's processes, wait until they are gone (a live one can
        still write into the temp dir), then remove the temp dir or fail."""
        deadline = time.time() + 10
        pids = self.session_pids()
        while pids and time.time() < deadline:
            for p in pids:
                try:
                    os.kill(int(p), signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.1)
            pids = self.session_pids()
        remove_tree(self.tmp)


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
        (iid,) = self.e.ids(agent="a1")
        self.assertIn("leftover keep %s <reason>" % iid, out["reason"], "a clean pushed worktree also offers the keep")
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

    def test_detached_dev_server_pid_captured(self):
        """`PORT=4000 npm run dev > log 2>&1 &`: the pid this session started is recorded."""
        self.e.bash("PORT=4000 npm run dev > dev.log 2>&1 &", self.e.tmp)
        (it,) = self.e.items()
        self.assertEqual(it["kind"], "process")
        self.assertEqual(it["port"], 4000, "the port survives the env prefix")
        self.assertEqual(it["match"], "npm run dev", "redirections are not part of the match")
        self.assertEqual(len(it["pids"]), 1, it)
        out = self.e.stop()
        self.assertIn("kill %s" % it["pids"][0], out["reason"])
        os.kill(int(it["pids"][0]), signal.SIGKILL)
        time.sleep(0.3)
        self.assertIsNone(self.e.stop(active=True))


class Processes(Base):
    def test_nohup_server_with_redirect(self):
        self.e.bash("nohup npm start > log 2>&1 &", self.e.tmp)
        (it,) = self.e.items()
        self.assertEqual(len(it["pids"]), 1)
        self.assertEqual(self.e.stop()["decision"], "block")

    def test_other_sessions_process_is_never_flagged(self):
        """Another session (or Álvaro) runs the same `npm run dev`: not ours."""
        other = "other-" + os.urandom(4).hex()
        self.e.sids.add(other)
        self.e.sh("npm run dev > /dev/null 2>&1 &", session=other)
        self.e.bash("npm run dev > dev.log 2>&1 &", self.e.tmp, FAKE_NPM_EXIT="1")  # ours fails to start
        (it,) = self.e.items()
        self.assertEqual(it["pids"], [], "the other session's process must not be captured")
        self.assertIsNone(self.e.stop())
        self.assertIn("unverified", [l["event"] for l in self.e.observe_lines()])

    def test_echo_bang_pid_is_used(self):
        self.e.bash("npm run dev > dev.log 2>&1 & echo $!", self.e.tmp)
        (it,) = self.e.items()
        self.assertEqual(len(it["pids"]), 1)

    def test_processes_started_before_the_call_are_not_captured(self):
        self.e.sh("npm run dev > /dev/null 2>&1 &")
        c = load_module(self.e.claude)
        item = {"tail": "run dev"}
        self.assertEqual(c.capture_pids(item, self.e.sid, "npm run dev &", "", time.time() + 60, set())[0], [])
        self.assertEqual(len(c.capture_pids(item, self.e.sid, "npm run dev &", "", time.time() - 60, set())[0]), 1)

    def test_no_port_or_command_search(self):
        """A process item without pids never looks at ports or command lines."""
        with open(os.path.join(self.e.lsof_dir, "8765"), "w") as f:
            f.write("4242\n")
        self.e.bash("python3 -m http.server 8765 >/dev/null 2>&1 &", self.e.tmp,
                    response={"stdout": "", "stderr": "", "interrupted": False})
        self.assertEqual(self.e.items()[0]["pids"], [])
        self.assertIsNone(self.e.stop())

    def test_backgrounded_docker_run_rm(self):
        self.e.bash("docker run --rm --name pg -p 5432:5432 postgres:16 > /dev/null 2>&1 &", self.e.tmp,
                    response={"stdout": "", "interrupted": False})
        self.assertEqual([i["kind"] for i in self.e.items()], ["container"])
        with open(os.path.join(self.e.docker_dir, "c-pg"), "w") as f:
            f.write("9" * 64 + "\n")
        self.assertIn("docker rm -f pg", self.e.stop()["reason"])


class Rules(Base):
    def test_block_counter_stops_at_two_then_inbox(self):
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertEqual(self.e.stop(active=True)["decision"], "block")
        self.assertIsNone(self.e.stop(active=True))
        self.assertIsNone(self.e.stop())
        text = self.e.inbox()
        self.assertIn("## Leftovers", text)
        self.assertEqual(text.count("docker rm -f 4f2a9c0d1e3b"), 1, "one inbox line per item")
        events = [l["event"] for l in self.e.observe_lines()]
        self.assertEqual(events.count("block(enforced)"), 2)

    def test_counter_resets_when_the_set_changes_and_inbox_per_new_item(self):
        self.e.bash("docker run -d --name a postgres:16", self.e.tmp)
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertIsNone(self.e.stop())  # cap for {a}: inbox line for a
        self.e.bash("docker run -d --name b redis", self.e.tmp)
        self.assertEqual(self.e.stop()["decision"], "block", "a new item set blocks again")
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertIsNone(self.e.stop())
        self.assertIsNone(self.e.stop())
        text = self.e.inbox()
        self.assertEqual(text.count("docker rm -f a"), 1, "a is not repeated")
        self.assertEqual(text.count("docker rm -f b"), 1)

    def test_inbox_is_append_only(self):
        os.makedirs(os.path.join(self.e.claude, "inbox"))
        path = os.path.join(self.e.claude, "inbox", datetime.date.today().isoformat() + ".md")
        before = "# Inbox\n\n## Leftovers\n\n- older line\n\n## Questions\n\n- q"
        with open(path, "w") as f:
            f.write(before)
        self.e.enforce("2000-01-01", max_blocks=0, pr_cache_s=0)
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        self.assertIsNone(self.e.stop())
        text = read(path)
        self.assertTrue(text.startswith(before), "earlier content is never rewritten")
        tail = text[len(before):]
        self.assertIn("## Leftovers", tail)
        self.assertIn("docker rm -f", tail)
        self.e.bash("docker run -d --name second redis", self.e.tmp)
        self.e.stop()
        self.assertEqual(read(path).count("## Leftovers"), 2, "no new heading under the last one")

    def test_inbox_write_waits_for_the_lock(self):
        """Another writer holding flock on the inbox delays the hook; both lines survive."""
        import fcntl
        import threading
        os.makedirs(os.path.join(self.e.claude, "inbox"))
        path = os.path.join(self.e.claude, "inbox", datetime.date.today().isoformat() + ".md")
        self.e.enforce("2000-01-01", max_blocks=0, pr_cache_s=0)
        self.e.bash("docker run -d postgres:16", self.e.tmp)
        f = open(path, "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        t = threading.Thread(target=self.e.stop)
        t.start()
        time.sleep(1.0)
        self.assertTrue(t.is_alive(), "the hook must wait for the lock")
        f.write("- written by another agent\n")
        f.flush()
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()
        t.join(30)
        text = read(path)
        self.assertLess(text.index("written by another agent"), text.index("docker rm -f"))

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

    def test_main_checkout_is_ignored(self):
        """A recorded worktree path that is a main checkout is never required."""
        repo = self.e.repo("finance")
        os.makedirs(os.path.dirname(self.e.state_file()))
        with open(self.e.state_file(), "w") as f:
            f.write(json.dumps({"t": "item", "id": "wt-main0001", "kind": "worktree", "path": repo}) + "\n")
        self.assertIsNone(self.e.stop())

    def test_only_running_background_tasks_count(self):
        resp = {"stdout": "", "interrupted": False, "backgroundTaskId": "bdone"}
        self.e.bash("npm run dev", self.e.tmp, response=resp, background=True)
        done = [{"id": "bdone", "type": "shell", "status": "completed", "command": "npm run dev"}]
        self.assertIsNone(self.e.stop(tasks=done))
        self.assertIsNone(self.e.stop(tasks=[{"id": "bdone", "status": "failed"}]))
        self.assertEqual(self.e.stop(tasks=[{"id": "bdone", "status": "running"}])["decision"], "block")

    def test_clone_that_became_a_worktree_is_skipped(self):
        src = self.e.repo("ayudas")
        self.e.bash("git clone -q %s spot" % src, self.e.tmp)
        spot = os.path.join(self.e.tmp, "spot")
        shutil.rmtree(spot)
        self.e.sh("git worktree add %s origin/main" % spot, cwd=src)  # not recorded: done by hand
        self.assertIsNone(self.e.stop())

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

    def test_background_docker_run_rm_is_a_task(self):
        resp = {"stdout": "", "interrupted": False, "backgroundTaskId": "bpg"}
        self.e.bash("docker run --rm -p 5432:5432 postgres:16", self.e.tmp, response=resp, background=True)
        self.assertEqual([i["kind"] for i in self.e.items()], ["task"])

    def test_clone_must_go(self):
        src = self.e.repo("design-system")
        self.e.bash("git clone -q %s ds-copy" % src, self.e.tmp)
        out = self.e.stop()
        self.assertIn("rm -rf", out["reason"])
        self.assertIn("ds-copy", out["reason"])
        shutil.rmtree(os.path.join(self.e.tmp, "ds-copy"))
        self.assertIsNone(self.e.stop(active=True))

    def test_gh_repo_clone_recorded(self):
        self.e.bash("gh repo clone owner/repo", self.e.tmp, response={"stdout": "", "interrupted": False},
                    during=lambda: os.makedirs(os.path.join(self.e.tmp, "repo")))
        self.assertIn("rm -rf %s" % os.path.join(self.e.tmp, "repo"), self.e.stop()["reason"])

    def test_compose_by_file_when_name_unknown(self):
        proj = os.path.join(self.e.tmp, "svc")
        os.makedirs(proj)
        with open(os.path.join(proj, "compose.yaml"), "w") as f:
            f.write("name: custom-name\nservices: {}\n")
        self.e.bash("docker compose up -d", proj, response={"stdout": "", "interrupted": False})
        (it,) = self.e.items()
        self.assertEqual(it["files"], [os.path.join(proj, "compose.yaml")])
        self.assertIsNone(self.e.stop(), "nothing running yet")
        with open(os.path.join(self.e.docker_dir, "composedir-svc"), "w") as f:
            f.write("abc123\n")
        out = self.e.stop()
        self.assertIn("--project-directory %s down" % proj, out["reason"])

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
        with open(self.e.state_file(), "w") as f:
            f.write('{"t": "item", "id": "wt-x", "kind": "worktree"}\nnot json\n')
        self.assertIsNone(self.e.stop())


class Worktrees(Base):
    """Stop fires every turn: a worktree whose PR is open is still in use."""

    def setUp(self):
        super().setUp()
        self.repo = self.e.repo("cowtrol")
        self.wt = os.path.join(self.e.tmp, "wt")
        self.e.bash("git worktree add %s -b feat/x origin/main" % self.wt, self.repo)
        self.e.sh("echo c > c && git add c && git commit -qm c && git push -q -u origin feat/x", cwd=self.wt)

    def test_open_pr_is_not_flagged(self):
        self.e.pr("feat/x", "OPEN")
        self.assertIsNone(self.e.stop())
        self.e.sh("echo d > d", cwd=self.wt)  # dirty but in use
        self.assertIsNone(self.e.stop())

    def test_merged_or_closed_pr_is_flagged(self):
        self.e.pr("feat/x", "MERGED", 7)
        out = self.e.stop()
        self.assertIn("PR #7 merged", out["reason"])
        self.assertIn("worktree remove", out["reason"])
        self.e.pr("feat/x", "CLOSED", 8)
        self.assertIn("PR #8 closed", self.e.stop()["reason"])

    def test_no_pr_clean_pushed_is_flagged(self):
        self.assertIn("clean and pushed, no PR", self.e.stop()["reason"])

    def test_unknown_pr_state_does_not_block_a_clean_pushed_worktree(self):
        self.e.env["FAKE_GH_FAIL"] = "1"
        self.assertIsNone(self.e.stop())
        self.assertIn("unverified", [l["event"] for l in self.e.observe_lines()])


class Keeps(Base):
    def setUp(self):
        super().setUp()
        self.e.bash("docker run -d --name pg postgres:16", self.e.tmp)
        (self.iid,) = self.e.ids()

    def test_short_reason_rejected(self):
        r = self.e.keep(self.iid, "wip")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("15", r.stderr)
        self.assertEqual(self.e.stop()["decision"], "block")

    def test_unknown_id_rejected(self):
        self.assertNotEqual(self.e.keep("wt-nope", "a perfectly long reason").returncode, 0)

    def test_hand_written_keep_is_ignored(self):
        with open(self.e.state_file(), "a") as f:
            f.write("keep %s because I said so, long enough\n" % self.iid)
            f.write(json.dumps({"t": "keep", "id": self.iid, "reason": "forged without the key", "ts": "x",
                                "sig": "0" * 64}) + "\n")
        self.assertEqual(self.e.stop()["decision"], "block")
        self.assertIn("keep-ignored", [l["event"] for l in self.e.observe_lines()])

    def test_signed_keep_with_short_reason_is_ignored(self):
        """Even a correctly signed line needs a 15+ character reason."""
        c = load_module(self.e.claude)
        fname = os.path.basename(self.e.state_file())
        rec = {"t": "keep", "id": self.iid, "reason": "short", "ts": "t"}
        rec["sig"] = c.keep_sig(c.load_key(), fname, self.iid, "short", "t")
        with open(self.e.state_file(), "a") as f:
            f.write(json.dumps(rec) + "\n")
        self.assertEqual(self.e.stop()["decision"], "block")
        good = dict(rec, reason="a reason that is long enough")
        good["sig"] = c.keep_sig(c.load_key(), fname, self.iid, good["reason"], "t")
        with open(self.e.state_file(), "a") as f:
            f.write(json.dumps(good) + "\n")
        self.assertIsNone(self.e.stop(), "a valid signed keep is honoured")

    def test_signed_line_copied_to_another_session_is_ignored(self):
        self.assertEqual(self.e.keep(self.iid, "shared fixture for the next worker").returncode, 0)
        line = [l for l in read(self.e.state_file()).splitlines() if '"keep"' in l][0]
        other = self.e.sid + "-b"
        self.e.bash("docker run -d --name pg2 postgres:16", self.e.tmp, session=other)
        (oid,) = self.e.ids(other)
        rec = json.loads(line)
        rec["id"] = oid
        with open(self.e.state_file(other), "a") as f:
            f.write(json.dumps(rec) + "\n")
        self.assertEqual(self.e.stop(session=other)["decision"], "block")

    def test_keep_is_logged_to_inbox_and_observe(self):
        self.assertEqual(self.e.keep(self.iid, "shared fixture for the next worker").returncode, 0)
        self.assertIsNone(self.e.stop())
        text = self.e.inbox()
        self.assertIn("## Leftovers kept", text)
        self.assertIn(self.iid, text)
        self.assertIn("shared fixture for the next worker", text)
        keeps = [l for l in self.e.observe_lines() if l["event"] == "keep"]
        self.assertEqual(keeps[0]["id"], self.iid)
        self.assertEqual(keeps[0]["kind"], "container")

    def test_deleted_state_file_is_noticed(self):
        self.assertEqual(self.e.keep(self.iid, "shared fixture for the next worker").returncode, 0)
        os.remove(self.e.state_file())
        out = self.e.stop()
        self.assertEqual(out["decision"], "block", "a deleted state file loses its keeps, not its items")
        self.assertIn("state-missing", [l["event"] for l in self.e.observe_lines()])

    def test_item_line_removed_from_state_is_still_checked(self):
        path = self.e.state_file()
        lines = [l for l in read(path).splitlines() if '"t": "item"' not in l]
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        self.assertEqual(self.e.stop()["decision"], "block")


class PRCacheTests(Base):
    """Round 2, finding 1: a cached "no PR" answer outlived the PR being opened."""

    def setUp(self):
        super().setUp()
        raw = json.loads(read(os.path.join(ROOT, "templates", "agent-framework.local.example.json")))
        self.shipped = raw["guards"]["cleanup"]["pr_cache_s"]
        self.assertEqual(self.shipped, load_module(self.e.claude).DEFAULT_PR_CACHE_S)
        self.assertGreater(self.shipped, 0)
        self.e.enforce("2000-01-01", pr_cache_s=self.shipped)
        self.repo = self.e.repo("cowtrol")
        self.wt = os.path.join(self.e.tmp, "wt")
        self.e.bash("git worktree add %s -b feat/x origin/main" % self.wt, self.repo)
        self.e.sh("echo c > c && git add c && git commit -qm c && git push -q -u origin feat/x", cwd=self.wt)

    def test_pr_opened_after_a_block_is_seen_at_the_next_stop(self):
        self.assertIn("clean and pushed, no PR", self.e.stop()["reason"])
        self.e.pr("feat/x", "OPEN")  # the agent opens the PR, as told
        self.assertIsNone(self.e.stop(active=True), "a 'no PR' answer must not be cached")
        self.assertIsNone(self.e.stop())
        self.assertNotIn("Leftovers", self.e.inbox())

    def test_open_answer_is_cached(self):
        self.e.pr("feat/x", "OPEN")
        self.assertIsNone(self.e.stop())
        os.remove(os.path.join(self.e.gh_dir, "feat_x"))  # gh would now say "none"
        self.assertIsNone(self.e.stop(), "an open PR is cached for pr_cache_s")

    def test_old_cached_none_is_ignored(self):
        """A cache file from an earlier version may hold 'none' answers."""
        os.makedirs(os.path.dirname(self.e.state_file()), exist_ok=True)
        key = "%s\0%s" % (os.path.realpath(self.wt), "feat/x")
        with open(self.e.state_file() + ".prcache.json", "w") as f:
            json.dump({key: ["none", None, time.time()]}, f)
        self.e.pr("feat/x", "OPEN")
        self.assertIsNone(self.e.stop())


class Siblings(Base):
    """Round 2, finding 2: subagents share the session id; one must not capture
    (and be told to kill) a sibling's server."""

    def dirs(self, *names):
        out = []
        for n in names:
            d = os.path.join(self.e.tmp, n)
            os.makedirs(d, exist_ok=True)
            out.append(d)
        return out

    def test_sibling_in_another_dir_is_not_captured(self):
        a, b = self.dirs("a", "b")
        self.e.sh("npm run dev > /dev/null 2>&1 &", cwd=b)  # subagent B, before its PostToolUse
        self.e.bash("npm run dev > /dev/null 2>&1 &", a, agent="A")
        (it,) = self.e.items(agent="A")
        self.assertEqual(len(it["pids"]), 1, it)
        c = load_module(self.e.claude)
        self.assertEqual(c.proc_cwds(it["pids"]), {it["pids"][0]: a})
        self.assertEqual(len(it["pgids"]), 1)
        out = self.e.stop(agent="A")
        self.assertIn("kill %s\n" % it["pids"][0], out["reason"] + "\n")

    def test_sibling_in_the_same_dir_is_unverified(self):
        (a,) = self.dirs("a")
        self.e.sh("npm run dev > /dev/null 2>&1 &", cwd=a)
        self.e.bash("npm run dev > /dev/null 2>&1 &", a, agent="A")
        (it,) = self.e.items(agent="A")
        self.assertEqual(it["pids"], [])
        unv = [l for l in self.e.observe_lines() if l["event"] == "unverified"]
        self.assertIn("process groups", unv[-1]["why"])
        self.assertIsNone(self.e.stop(agent="A"))

    def test_pids_another_agent_recorded_are_not_taken(self):
        (a,) = self.dirs("a")
        self.e.bash("npm run dev > /dev/null 2>&1 &", a, agent="B")
        (b_it,) = self.e.items(agent="B")
        self.assertEqual(len(b_it["pids"]), 1)
        self.e.bash("npm run dev > /dev/null 2>&1 &", a, agent="A")
        (a_it,) = self.e.items(agent="A")
        self.assertEqual(len(a_it["pids"]), 1, a_it)
        self.assertNotEqual(a_it["pids"], b_it["pids"])


class PreExisting(Base):
    """Round 2, finding 3: only resources the tool call created are recorded."""

    def compose_project(self, running):
        proj = os.path.join(self.e.tmp, "svc")
        os.makedirs(proj)
        with open(os.path.join(proj, "compose.yaml"), "w") as f:
            f.write("services: {}\n")
        if running:
            with open(os.path.join(self.e.docker_dir, "composedir-svc"), "w") as f:
                f.write("abc123\n")
        return proj

    def events(self):
        return [l["event"] for l in self.e.observe_lines()]

    def test_compose_up_on_a_stack_that_was_up_is_not_recorded(self):
        proj = self.compose_project(running=True)
        self.e.bash("docker compose up -d", proj, response={"stdout": "", "interrupted": False})
        self.assertEqual(self.e.items(), [])
        self.assertIn("pre-existing", self.events())
        self.assertIsNone(self.e.stop())

    def test_compose_up_of_a_new_stack_is_recorded(self):
        proj = self.compose_project(running=False)
        self.e.bash("docker compose up -d", proj, response={"stdout": "", "interrupted": False},
                    during=lambda: write(os.path.join(self.e.docker_dir, "composedir-svc"), "new1\n"))
        self.assertEqual([i["kind"] for i in self.e.items()], ["compose"])
        self.assertIn("down", self.e.stop()["reason"])

    def test_compose_without_a_snapshot_is_unverified(self):
        proj = self.compose_project(running=False)
        self.e.bash("docker compose up -d", proj, response={"stdout": "", "interrupted": False}, pre=False)
        self.assertEqual(self.e.items(), [])
        self.assertIn("unverified", self.events())

    def test_minikube_start_on_a_running_profile_is_not_recorded(self):
        open(os.path.join(self.e.k8s_dir, "minikube-minikube"), "w").close()
        self.e.bash("minikube start", self.e.tmp)
        self.assertEqual(self.e.items(), [])
        self.assertIsNone(self.e.stop())
        self.e.bash("minikube start -p fresh", self.e.tmp)
        self.assertEqual([i["name"] for i in self.e.items()], ["fresh"])
        self.assertIn("minikube delete -p fresh", self.e.stop()["reason"])

    def test_kind_cluster_that_existed_is_not_recorded(self):
        open(os.path.join(self.e.k8s_dir, "kind-dev"), "w").close()
        self.e.bash("kind create cluster --name dev", self.e.tmp)
        self.assertEqual(self.e.items(), [])
        self.e.bash("kind create cluster --name t2", self.e.tmp)
        self.assertEqual([i["name"] for i in self.e.items()], ["t2"])

    def test_container_id_in_the_snapshot_is_not_recorded(self):
        old = "7" * 64
        with open(os.path.join(self.e.docker_dir, "c-old"), "w") as f:
            f.write(old + "\n")
        self.e.bash("docker run -d postgres:16", self.e.tmp, response={"stdout": old + "\n", "interrupted": False})
        self.assertEqual(self.e.items(), [])
        self.e.bash("docker run -d postgres:16", self.e.tmp)  # a new id
        self.assertEqual([i["kind"] for i in self.e.items()], ["container"])

    def test_clone_or_worktree_into_a_path_that_existed_is_not_recorded(self):
        src = self.e.repo("ayudas")
        os.makedirs(os.path.join(self.e.tmp, "spot"))
        self.e.bash("git clone -q %s spot" % src, self.e.tmp)  # git accepts an empty dir
        empty = os.path.join(self.e.tmp, "wt-empty")
        os.makedirs(empty)
        self.e.bash("git worktree add %s origin/main" % empty, src)
        self.assertEqual(self.e.items(), [])
        self.e.bash("git clone -q %s fresh" % src, self.e.tmp)
        self.assertEqual([i["kind"] for i in self.e.items()], ["clone"])

    def test_slow_snapshot_is_skipped_within_the_budget(self):
        proj = self.compose_project(running=False)
        payload = {"session_id": self.e.sid, "cwd": proj, "tool_name": "Bash", "hook_event_name": "PreToolUse",
                   "tool_input": {"command": "docker compose up -d"}, "tool_use_id": "toolu_slow"}
        self.e.env["FAKE_DOCKER_SLOW"] = "1"
        t0 = time.time()
        self.assertIsNone(self.e.hook(payload))
        self.assertLess(time.time() - t0, 4.0, "PreToolUse must stay within the 2 s snapshot budget")
        self.assertIn("snapshot-skipped", self.events())


class Teardown(unittest.TestCase):
    """Round 2, finding 4: a full run leaves no temp dirs (tearDownModule checks
    every Env; this checks the hard cases directly)."""

    def test_env_close_removes_everything(self):
        e = Env()
        repo = e.repo("budget")
        e.bash("git worktree add %s/wt -b feat/y origin/main" % e.tmp, repo)
        e.bash("npm run dev > dev.log 2>&1 &", e.tmp)
        pids = [p for i in e.items() for p in i.get("pids") or []]
        self.assertEqual(len(pids), 1)
        ro = os.path.join(e.tmp, "readonly")
        os.makedirs(os.path.join(ro, "sub"))
        open(os.path.join(ro, "sub", "f"), "w").close()
        os.chmod(os.path.join(ro, "sub"), 0o555)
        os.chmod(ro, 0o555)
        e.close()
        self.assertFalse(os.path.exists(e.tmp), "Env.close must remove its temp dir")
        with self.assertRaises(OSError):
            os.kill(int(pids[0]), 0)  # the test's server is gone too


class Template(unittest.TestCase):
    def test_one_combined_guards_object(self):
        raw = read(os.path.join(ROOT, "templates", "agent-framework.local.example.json"))
        self.assertEqual(raw.count('"guards"'), 1)
        guards = json.loads(raw)["guards"]
        self.assertEqual(set(guards), {"director_guard", "prod_guard", "cleanup", "effort_guard", "ask_guard"})
        self.assertIn("limits", json.loads(raw))


class Parse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="cleanup-parse-")
        CREATED_DIRS.append(cls.tmp)
        cls.c = load_module(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        remove_tree(cls.tmp)

    def kinds(self, cmd, cwd="/w", resp=None):
        return [(i["kind"], i.get("path") or i.get("ref") or i.get("project") or i.get("name"))
                for i in self.c.parse_created(cmd, cwd, resp or {})]

    def procs(self, cmd):
        return [(i["match"], i["port"], i["tail"]) for i in self.c.parse_created(cmd, "/w", {}) if i["kind"] == "process"]

    def test_worktree_forms(self):
        self.assertEqual(self.kinds("git worktree add -b x ../wt origin/main"), [("worktree", "/wt")])
        self.assertEqual(self.kinds("git -C /r worktree add .worktrees/a"), [("worktree", "/r/.worktrees/a")])
        self.assertEqual(self.kinds("cd /r && git worktree add ../b x"), [("worktree", "/b")])
        self.assertEqual(self.kinds("git worktree list"), [])

    def test_clone_forms(self):
        self.assertEqual(self.kinds("git clone --depth 1 git@github.com:o/repo.git"), [("clone", "/w/repo")])
        self.assertEqual(self.kinds("git clone https://x/o/r d2"), [("clone", "/w/d2")])
        self.assertEqual(self.kinds("gh repo clone owner/repo"), [("clone", "/w/repo")])
        self.assertEqual(self.kinds("gh repo clone owner/repo dd -- --depth 1"), [("clone", "/w/dd")])
        self.assertEqual(self.kinds("gh repo clone https://github.com/o/r.git"), [("clone", "/w/r")])

    def test_subshell_and_cd_dash(self):
        self.assertEqual(self.kinds("(cd /x && git clone https://a/b/r.git) && git clone https://q/w/e"),
                         [("clone", "/x/r"), ("clone", "/w/e")])
        self.assertEqual(self.kinds("cd /a && cd /b && cd - && git clone u/v"), [("clone", "/a/v")])

    def test_heredoc_body_is_data(self):
        self.assertEqual(self.kinds("cat <<EOF > notes\ngit clone x/y\nEOF\necho hi"), [])

    def test_compose_and_clusters(self):
        self.assertEqual(self.kinds("docker compose -p Demo up -d"), [("compose", "demo")])
        self.assertEqual(self.kinds("COMPOSE_PROJECT_NAME=Foo docker compose up -d"), [("compose", "foo")])
        self.assertEqual(self.kinds("docker compose up"), [])
        (it,) = self.c.parse_created("docker compose -f /p/dc.yml up -d", "/w", {})
        self.assertEqual((it["files"], it["project_dir"]), (["/p/dc.yml"], "/p"))
        (it,) = self.c.parse_created("docker compose --project-directory /q up -d", "/w", {})
        self.assertEqual(it["project_dir"], "/q")
        self.assertEqual(self.kinds("kind create cluster --name t"), [("cluster", "t")])
        self.assertEqual(self.kinds("k3d cluster create"), [("cluster", "k3s-default")])
        self.assertEqual(self.kinds("minikube start -p m2"), [("cluster", "m2")])

    def test_compose_name_ignores_the_hooks_own_env(self):
        os.environ["COMPOSE_PROJECT_NAME"] = "from-hook-env"
        try:
            (it,) = self.c.parse_created("docker compose up -d", "/w", {})
        finally:
            del os.environ["COMPOSE_PROJECT_NAME"]
        self.assertNotIn("project", it)

    def test_docker_foreground_not_recorded(self):
        self.assertEqual(self.kinds("docker run --rm alpine echo hi"), [])
        self.assertEqual(self.kinds("docker run -dit --name n alpine"), [("container", "n")])

    def test_docker_run_rm_backgrounded(self):
        self.assertEqual(self.kinds("docker run --rm --name pg postgres:16 > /dev/null 2>&1 &"), [("container", "pg")])
        self.assertEqual(self.procs("docker run --rm -p 5432:5432 postgres:16 &"),
                         [("docker run --rm -p 5432:5432 postgres:16", None, "run --rm -p 5432:5432 postgres:16")])
        self.assertEqual(self.kinds("docker run --rm -p 5432:5432 postgres:16", resp={"backgroundTaskId": "b"}),
                         [("task", None)])

    def test_redirect_is_not_background(self):
        self.assertEqual(self.kinds("npm run dev > log 2>&1"), [])
        self.assertEqual(self.kinds("npm run dev &> log"), [])
        self.assertEqual(self.kinds("npm run dev > log 2>&1 &"), [("process", None)])

    def test_dev_server_match_drops_env_redirects_and_ampersand(self):
        self.assertEqual(self.procs("PORT=4000 npm run dev > log 2>&1 &"), [("npm run dev", 4000, "run dev")])
        self.assertEqual(self.procs("nohup python3 -m http.server 8765 > log 2>&1 &"),
                         [("python3 -m http.server 8765", 8765, "-m http.server 8765")])
        self.assertEqual(self.procs("npm run dev >>log 2>/dev/null &"), [("npm run dev", None, "run dev")])
        self.assertEqual(self.procs("(cd app && npm run dev) &"), [("npm run dev", None, "run dev")])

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
