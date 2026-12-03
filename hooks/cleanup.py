#!/usr/bin/env python3
"""Make agents clean up what they create before they finish.

PostToolUse (Bash), only after the command succeeded (failures go to
PostToolUseFailure, which this hook is not registered for): record what the
command created in ~/.claude/state/leftovers/<session_id>.jsonl, or
<session_id>.<agent_id>.jsonl for a subagent.

    git worktree add <path>                    worktree
    git clone <url> [<dir>]                    clone
    docker run -d / --detach                   container (id from stdout, or --name)
    docker compose up -d                       compose project
    kind create cluster / k3d cluster create /
    minikube start                             cluster
    run_in_background with a long-running
    command (dev server, compose up, ...)      background task (Claude Code task id)
    a dev server detached with & / nohup       process (port, else command match)

Stop / SubagentStop: for each recorded item that still exists and has no keep
note, block with the exact removal command. A clean, pushed worktree must be
removed; a dirty or unpushed one may stay with a keep note:

    ~/.claude/bin/leftover keep <id> <reason>

At most `max_blocks` (2) blocks per session or subagent; after that the stop is
allowed and the leftovers go under "## Leftovers" in ~/.claude/inbox/<date>.md.

Never touched or required: T3-managed worktrees (under T3's worktrees
directory, ~/.t3/worktrees unless `worktreesDirectory` is set in
~/.t3/userdata/settings.json, or on a t3/<hex8> or t3code/... branch), main
checkouts, and anything this hook did not record. The hook never deletes
anything; it only reports.

Rollout: until `guards.cleanup.enforce_from` (a date in
~/.claude/agent-framework.local.json, default 2026-12-06) it only appends
`would: "block"` lines to ~/.claude/hook-observe.jsonl. `guards.cleanup.enabled:
false` turns it off.

Fail-safe: any internal error is logged and the hook exits 0 without output,
so it never blocks or hangs a session because of its own bug. Every external
command has a short timeout and the whole run has an alarm.
"""
import datetime
import fcntl
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
CLAUDE = os.environ.get("CLAUDE_HOME") or os.path.join(HOME, ".claude")
STATE = os.path.join(CLAUDE, "state", "leftovers")
CONFIG = os.path.join(CLAUDE, "agent-framework.local.json")
OBSERVE_LOG = os.path.join(CLAUDE, "hook-observe.jsonl")
INBOX = os.path.join(CLAUDE, "inbox")
T3_HOME = os.environ.get("T3_HOME") or os.path.join(HOME, ".t3")
HELPER = "~/.claude/bin/leftover"

DEFAULT_ENFORCE_FROM = "2026-12-06"
DEFAULT_MAX_BLOCKS = 2
CMD_TIMEOUT = 4
RUN_ALARM = 25
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")
T3_BRANCH = re.compile(
    r"^(?:t3[-/][0-9a-f]{8}|t3code(?:[-/][0-9a-f]{8}"
    r"|/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}))$")

# Commands that run until stopped. A background task that matches one of these
# is a leftover; any other background task finishes and wakes the session.
DEV_SERVER = re.compile(
    r"(?:^|\s)(?:(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:dev|start|serve|preview)\b"
    r"|npx\s+(?:next|vite)\b|next\s+(?:dev|start)\b|vite(?:\s|$)|uvicorn\s|gunicorn\s"
    r"|flask\s+run\b|(?:bin/)?rails\s+(?:s|server)\b|python3?\s+-m\s+http\.server\b"
    r"|python3?\s+manage\.py\s+runserver\b|hugo\s+server\b|jekyll\s+serve\b)")
LONG_RUNNING = re.compile(
    DEV_SERVER.pattern +
    r"|(?:^|\s)(?:docker\s+compose|docker-compose)\s+(?:\S+\s+)*up\b(?!.*\s(?:-d|--detach)\b)"
    r"|(?:^|\s)docker\s+run\b(?!.*\s(?:-d|--detach)\b)(?!.*\s--rm\b)"
    r"|(?:^|\s)kubectl\s+(?:\S+\s+)*port-forward\b|(?:^|\s)tail\s+-[fF]\b"
    r"|(?:^|\s)sleep\s+infinity\b|(?:^|[;&|(]\s*|\n\s*)watch\s")
DEFAULT_PORTS = [
    (re.compile(r"python3?\s+-m\s+http\.server\b"), 8000),
    (re.compile(r"manage\.py\s+runserver\b"), 8000),
    (re.compile(r"uvicorn\s"), 8000),
    (re.compile(r"gunicorn\s"), 8000),
    (re.compile(r"flask\s+run\b"), 5000),
    (re.compile(r"rails\s+(?:s|server)\b"), 3000),
    (re.compile(r"next\s+(?:dev|start)\b"), 3000),
    (re.compile(r"vite(?:\s|$)"), 5173),
]
PORT_FLAG = re.compile(r"(?:--port[= ]|-p\s+|PORT=|--bind[= ]\S*:|http\.server\s+|runserver\s+\S*:?)(\d{2,5})\b")


# --------------------------------------------------------------------------- utils

def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def log(data, event, **extra):
    rec = {"ts": now(), "hook": "cleanup", "event": event,
           "session": (data or {}).get("session_id"), "agent": (data or {}).get("agent_id")}
    rec.update(extra)
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_config():
    try:
        with open(CONFIG) as f:
            cfg = (json.load(f).get("guards") or {}).get("cleanup") or {}
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def enforcing(cfg, data, today=None):
    today = today or datetime.date.today()
    raw = str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM)
    try:
        return today >= datetime.date.fromisoformat(raw)
    except ValueError:
        log(data, "config-warning", key="enforce_from", value=raw[:40], effect="observe (malformed date)")
        return False


def run(args, cwd=None):
    """(returncode, stdout) or (None, "") when the tool is missing or slow."""
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=CMD_TIMEOUT)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return None, ""


def state_path(session_id, agent_id=None):
    name = SAFE_ID.sub("_", str(session_id or "unknown"))[:120] or "unknown"
    if agent_id:
        name += "." + SAFE_ID.sub("_", str(agent_id))[:64]
    if name.startswith("."):
        name = "_" + name
    return os.path.join(STATE, name + ".jsonl")


class locked:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path + ".lock", "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def read_state(path):
    """Items by id (insertion order), keep notes by id, block count, inboxed."""
    items, keeps, blocks, inboxed = {}, {}, 0, False
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return items, keeps, blocks, inboxed
    for line in lines:
        line = line.strip()
        if line.startswith("keep "):
            parts = line.split(None, 2)
            if len(parts) >= 2:
                keeps[parts[1]] = parts[2] if len(parts) > 2 else ""
            continue
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        t = rec.get("t")
        if t == "item" and rec.get("id"):
            items[rec["id"]] = rec
        elif t == "block":
            blocks += 1
        elif t == "inboxed":
            inboxed = True
    return items, keeps, blocks, inboxed


def append(path, rec):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write((rec if isinstance(rec, str) else json.dumps(rec, ensure_ascii=False)) + "\n")


def new_id(kind):
    return {"worktree": "wt", "clone": "cl", "container": "ct", "compose": "cp",
            "cluster": "k8", "task": "bg", "process": "ps"}[kind] + "-" + secrets.token_hex(4)


# --------------------------------------------------------------------- T3 / paths

def t3_worktrees_dir():
    try:
        with open(os.path.join(T3_HOME, "userdata", "settings.json")) as f:
            d = (json.load(f) or {}).get("worktreesDirectory")
            if isinstance(d, str) and d.strip():
                return os.path.realpath(os.path.expanduser(d.strip()))
    except (OSError, ValueError, AttributeError):
        pass
    return os.path.realpath(os.path.join(T3_HOME, "worktrees"))


def under(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def is_t3_worktree(path, branch=None):
    if under(path, t3_worktrees_dir()):
        return True
    return bool(branch and T3_BRANCH.match(branch.strip().lower()))


# ------------------------------------------------------------------ command parse

SEP = {"&&", "||", ";", "|", "&", "\n"}


def segments(command):
    """Split a shell command into simple commands, keeping whether each one was
    sent to the background with '&'. Falls back to one segment on bad quoting."""
    # Redirections like 2>&1, >&2 and &> are not '&' backgrounding.
    command = re.sub(r"\d*>&(?:\d+|-)", " ", command)
    command = re.sub(r"&>>?", ">", command)
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    out, cur = [], []
    for t in toks:
        if t in SEP or set(t) <= set(";&|"):
            if cur:
                out.append((cur, t == "&"))
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append((cur, False))
    return out


def strip_prefix(argv):
    """Drop env assignments and wrappers like nohup/sudo/time/setsid."""
    i = 0
    while i < len(argv):
        a = argv[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a) or a in ("nohup", "setsid", "time", "command", "exec", "env"):
            i += 1
            continue
        break
    return argv[i:]


def git_parts(argv):
    """('worktree', [...]) etc. for a git argv, resolving -C <dir>."""
    i, cdir = 1, None
    while i < len(argv):
        a = argv[i]
        if a == "-C" and i + 1 < len(argv):
            cdir = argv[i + 1] if cdir is None else os.path.join(cdir, argv[i + 1])
            i += 2
        elif a in ("-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(argv):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return a, argv[i + 1:], cdir
    return None, [], cdir


def positionals(args, with_value):
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i + 1:])
            break
        if a.startswith("-"):
            if a in with_value:
                i += 1
            i += 1
            continue
        out.append(a)
        i += 1
    return out


VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)


def expand(s, env):
    """Expand $VAR / ${VAR} from assignments earlier in the command, then the
    hook's own environment (HOME, ...). Unknown variables stay as they are."""
    def rep(m):
        name = m.group(1) or m.group(2)
        v = env.get(name, os.environ.get(name))
        return v if v is not None else m.group(0)
    return VAR.sub(rep, s)


def absdir(p, cwd):
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(p)))


def opt_value(args, *names):
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                return args[i + 1]
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None


def has_flag(args, *names):
    return any(a in names or any(a.startswith(n + "=") for n in names if n.startswith("--")) for a in args)


def compose_project(args, cwd):
    name = opt_value(args, "-p", "--project-name") or os.environ.get("COMPOSE_PROJECT_NAME")
    if not name:
        f = opt_value(args, "-f", "--file")
        base = os.path.dirname(absdir(f, cwd)) if f else cwd
        name = os.path.basename(base.rstrip(os.sep))
    return re.sub(r"[^a-z0-9_-]", "", name.lower()) or None


def port_of(cmd):
    m = PORT_FLAG.search(cmd)
    if m:
        return int(m.group(1))
    for rx, port in DEFAULT_PORTS:
        if rx.search(cmd):
            return port
    return None


def parse_created(command, cwd, response):
    """Items a successful Bash call created (without ids)."""
    items = []
    stdout = str((response or {}).get("stdout") or "")
    bg_task = (response or {}).get("backgroundTaskId")
    segs = segments(command)
    env = {}
    for argv, backgrounded in segs:
        if argv and argv[0] == "export":
            argv = argv[1:]
        assigns = [ASSIGN.match(a) for a in argv]
        if argv and all(assigns):  # a bare assignment: remember it
            for m in assigns:
                env[m.group(1)] = expand(m.group(2), env)
            continue
        argv = [expand(a, env) for a in strip_prefix(argv)]
        if not argv:
            continue
        prog = os.path.basename(argv[0])
        if prog == "cd":
            target = argv[1] if len(argv) > 1 else HOME
            if target != "-":
                cwd = absdir(target, cwd)
            continue
        if prog == "pushd" and len(argv) > 1:
            cwd = absdir(argv[1], cwd)
            continue
        if prog == "git":
            sub, rest, cdir = git_parts(argv)
            gcwd = absdir(cdir, cwd) if cdir else cwd
            if sub == "worktree" and rest[:1] == ["add"]:
                pos = positionals(rest[1:], {"-b", "-B", "--reason", "--orphan"})
                if pos:
                    items.append({"kind": "worktree", "path": absdir(pos[0], gcwd), "repo": gcwd})
            elif sub == "clone":
                pos = positionals(rest, {"-b", "--branch", "-o", "--origin", "--depth", "-c", "--config",
                                         "--reference", "--separate-git-dir", "-u", "--upload-pack",
                                         "-j", "--jobs", "--filter", "--shallow-since", "--shallow-exclude",
                                         "--template", "--server-option"})
                if pos:
                    url = pos[0]
                    d = pos[1] if len(pos) > 1 else re.sub(r"\.git$", "", url.rstrip("/").split("/")[-1].split(":")[-1])
                    if d:
                        items.append({"kind": "clone", "path": absdir(d, gcwd)})
            continue
        if prog in ("docker", "podman"):
            rest = argv[1:]
            if rest[:1] == ["run"] or rest[:2] == ["container", "run"]:
                args = rest[1:] if rest[0] == "run" else rest[2:]
                if has_flag(args, "-d", "--detach") or any(re.match(r"^-[a-zA-Z]*d[a-zA-Z]*$", a) and not a.startswith("--") for a in args[:12]):
                    name = opt_value(args, "--name")
                    cid = None
                    for line in reversed(stdout.strip().splitlines()):
                        if re.fullmatch(r"[0-9a-f]{12,64}", line.strip()):
                            cid = line.strip()
                            break
                    ref = name or (cid[:12] if cid else None)
                    if ref:
                        items.append({"kind": "container", "ref": ref, "engine": prog})
            elif "compose" in rest[:1] and "up" in rest:
                args = rest[1:]
                if has_flag(args, "-d", "--detach") or bg_task:
                    p = compose_project(args, cwd)
                    if p:
                        items.append({"kind": "compose", "project": p, "cwd": cwd})
            continue
        if prog == "docker-compose" and "up" in argv:
            if has_flag(argv[1:], "-d", "--detach") or bg_task:
                p = compose_project(argv[1:], cwd)
                if p:
                    items.append({"kind": "compose", "project": p, "cwd": cwd})
            continue
        if prog == "kind" and argv[1:3] == ["create", "cluster"]:
            items.append({"kind": "cluster", "tool": "kind", "name": opt_value(argv, "--name", "-n") or "kind"})
            continue
        if prog == "k3d" and argv[1:3] == ["cluster", "create"]:
            pos = positionals(argv[3:], {"-a", "--agents", "-s", "--servers", "-p", "--port", "--image",
                                         "--config", "-c", "--network", "--api-port"})
            items.append({"kind": "cluster", "tool": "k3d", "name": pos[0] if pos else "k3s-default"})
            continue
        if prog == "minikube" and argv[1:2] == ["start"]:
            items.append({"kind": "cluster", "tool": "minikube",
                          "name": opt_value(argv, "-p", "--profile") or "minikube"})
            continue
        seg_cmd = " ".join(argv)
        if backgrounded and not bg_task and DEV_SERVER.search(" " + seg_cmd):
            items.append({"kind": "process", "match": seg_cmd[:200], "port": port_of(seg_cmd), "cwd": cwd})
    unresolved = [i for i in items if "$" in (i.get("path") or "") + (i.get("ref") or "") + (i.get("project") or "")]
    items = [i for i in items if i not in unresolved]
    if unresolved:
        log({}, "unresolved", command=command[:300], items=[i["kind"] for i in unresolved])
    if bg_task and LONG_RUNNING.search(" " + command):
        items.append({"kind": "task", "task_id": str(bg_task), "command": command[:200],
                      "port": port_of(command)})
    return items


# ------------------------------------------------------------------ existence checks

def git_worktree_state(path):
    """None if gone, else dict(branch, dirty, pushed, main, repo)."""
    if not os.path.isdir(path):
        return None
    rc, top = run(["git", "-C", path, "rev-parse", "--show-toplevel"])
    if rc != 0 or os.path.realpath(top.strip()) != os.path.realpath(path):
        return None
    _, common = run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"])
    _, gitdir = run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-dir"])
    main = os.path.realpath(common.strip()) == os.path.realpath(gitdir.strip())
    _, branch = run(["git", "-C", path, "symbolic-ref", "--short", "-q", "HEAD"])
    _, status = run(["git", "-C", path, "status", "--porcelain"])
    rc, remotes = run(["git", "-C", path, "for-each-ref", "--contains", "HEAD", "--format=%(refname)", "refs/remotes"])
    pushed = rc == 0 and bool(remotes.strip())
    _, headsha = run(["git", "-C", path, "rev-parse", "HEAD"])
    repo = os.path.dirname(os.path.realpath(common.strip())) if common.strip() else None
    return {"branch": branch.strip() or None, "dirty": bool(status.strip()), "pushed": pushed,
            "main": main, "repo": repo, "head": headsha.strip()[:12]}


def listening_pids(port):
    rc, out = run(["lsof", "-nP", "-t", "-iTCP:%d" % int(port), "-sTCP:LISTEN"])
    if rc is None:
        return None
    return sorted({p for p in out.split() if p.isdigit()})


def matching_pids(pattern):
    rc, out = run(["pgrep", "-f", "--", re.escape(pattern)])
    if rc is None:
        return None
    me = str(os.getpid())
    return sorted({p for p in out.split() if p.isdigit() and p != me})


def check_item(item, data):
    """None when the item is gone or must be ignored; else (fix, note)."""
    k = item.get("kind")
    q = shlex.quote
    if k == "worktree":
        st = git_worktree_state(item["path"])
        if st is None or st["main"] or is_t3_worktree(item["path"], st["branch"]):
            return None
        repo = st["repo"] or item.get("repo") or "."
        what = "%s (%s)" % (item["path"], st["branch"] or "detached " + st["head"])
        if not st["dirty"] and st["pushed"]:
            return ("git -C %s worktree remove %s" % (q(repo), q(item["path"])), "worktree " + what + ", clean and pushed")
        why = " and ".join(x for x in ("dirty" if st["dirty"] else "", "unpushed" if not st["pushed"] else "") if x)
        return ("commit and push, then git -C %s worktree remove %s; or %s keep %s <reason>"
                % (q(repo), q(item["path"]), HELPER, item["id"]), "worktree " + what + ", " + why)
    if k == "clone":
        p = item["path"]
        if not os.path.isdir(p) or is_t3_worktree(p):
            return None
        st = git_worktree_state(p)
        if st is not None and not st["main"]:
            return None  # replaced by something else; not ours any more
        return ("rm -rf %s" % q(p), "clone " + p)
    if k == "container":
        eng = item.get("engine", "docker")
        rc, out = run([eng, "inspect", "-f", "{{.State.Running}}", item["ref"]])
        if rc != 0 or out.strip() != "true":
            return None
        return ("%s rm -f %s" % (eng, q(item["ref"])), "container " + item["ref"])
    if k == "compose":
        rc, out = run(["docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + item["project"]])
        if rc != 0 or not out.strip():
            return None
        return ("docker compose -p %s down" % q(item["project"]), "compose project " + item["project"])
    if k == "cluster":
        tool, name = item["tool"], item["name"]
        if tool == "kind":
            rc, out = run(["kind", "get", "clusters"])
            if rc != 0 or name not in out.split():
                return None
            return ("kind delete cluster --name %s" % q(name), "kind cluster " + name)
        if tool == "k3d":
            rc, _ = run(["k3d", "cluster", "get", name])
            if rc != 0:
                return None
            return ("k3d cluster delete %s" % q(name), "k3d cluster " + name)
        if tool == "minikube":
            rc, _ = run(["minikube", "status", "-p", name])
            if rc != 0:
                return None
            return ("minikube delete -p %s" % q(name), "minikube profile " + name)
        return None
    if k == "task":
        tasks = data.get("background_tasks")
        if isinstance(tasks, list):
            for t in tasks:
                if isinstance(t, dict) and str(t.get("id")) == item["task_id"] \
                        and str(t.get("status", "")).lower() in ("running", "pending"):
                    return ("the TaskStop tool with task_id=%s" % item["task_id"], "background task %s: %s" % (item["task_id"], item.get("command", "")[:80]))
            return None
        # Older Claude Code without background_tasks: fall back to the port.
        if item.get("port"):
            pids = listening_pids(item["port"])
            if pids:
                return ("the TaskStop tool with task_id=%s (or kill %s)" % (item["task_id"], " ".join(pids)),
                        "background task %s on port %s" % (item["task_id"], item["port"]))
        return None
    if k == "process":
        pids = listening_pids(item["port"]) if item.get("port") else matching_pids(item["match"])
        if not pids:
            return None
        where = "port %s" % item["port"] if item.get("port") else "command %r" % item["match"][:60]
        return ("kill %s" % " ".join(pids), "process on " + where)
    return None


# --------------------------------------------------------------------- handlers

def on_post_tool_use(data):
    if data.get("tool_name") != "Bash":
        return
    inp = data.get("tool_input") or {}
    resp = data.get("tool_response") or {}
    if isinstance(resp, dict) and resp.get("interrupted"):
        return
    command = str(inp.get("command") or "")
    cwd = data.get("cwd") or os.getcwd()
    found = parse_created(command, cwd, resp if isinstance(resp, dict) else {})
    if not found:
        return
    path = state_path(data.get("session_id"), data.get("agent_id"))
    with locked(path):
        for it in found:
            if it["kind"] in ("worktree", "clone") and is_t3_worktree(it["path"]):
                continue
            it.update({"t": "item", "id": new_id(it["kind"]), "ts": now(), "cmd": command[:300]})
            append(path, it)


def add_inbox_line(data, pending):
    day = datetime.date.today().isoformat()
    path = os.path.join(INBOX, day + ".md")
    who = "session %s%s" % (data.get("session_id"), (" agent " + data["agent_id"]) if data.get("agent_id") else "")
    line = "- %s left after 2 cleanup blocks (cwd %s): %s" % (
        who, data.get("cwd"), "; ".join("%s → `%s`" % (note, fix) for _, fix, note in pending))
    os.makedirs(INBOX, exist_ok=True)
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        text = ""
    lines = text.splitlines()
    idx = next((i for i, l in enumerate(lines) if l.strip().lower() == "## leftovers"), None)
    if idx is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += ["## Leftovers", "", line]
    else:
        end = next((j for j in range(idx + 1, len(lines)) if lines[j].startswith("#")), len(lines))
        while end > idx + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, line)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def on_stop(data, cfg):
    path = state_path(data.get("session_id"), data.get("agent_id") if data.get("hook_event_name") == "SubagentStop" else None)
    if not os.path.exists(path):
        return None
    with locked(path):
        items, keeps, blocks, inboxed = read_state(path)
        pending = []
        for iid, it in items.items():
            if iid in keeps:
                continue
            res = check_item(it, data)
            if res:
                pending.append((iid, res[0], res[1]))
        if not pending:
            return None
        reason = "Clean up before you finish:\n" + "\n".join(
            "- [%s] %s: %s" % (iid, note, fix) for iid, fix, note in pending) + (
            "\nTo keep one on purpose: %s keep <id> <reason>" % HELPER)
        if not enforcing(cfg, data):
            log(data, "would-block", event_name=data.get("hook_event_name"),
                stop_hook_active=data.get("stop_hook_active"), items=[p[0] for p in pending], reason=reason[:2000])
            return None
        try:
            max_blocks = max(0, int(cfg.get("max_blocks", DEFAULT_MAX_BLOCKS)))
        except (TypeError, ValueError):
            max_blocks = DEFAULT_MAX_BLOCKS
        if blocks >= max_blocks:
            if not inboxed:
                add_inbox_line(data, pending)
                append(path, {"t": "inboxed", "ts": now()})
            log(data, "allow(cap)", items=[p[0] for p in pending])
            return None
        append(path, {"t": "block", "ts": now(), "items": [p[0] for p in pending]})
        log(data, "block(enforced)", n=blocks + 1, stop_hook_active=data.get("stop_hook_active"),
            items=[p[0] for p in pending])
        return {"decision": "block", "reason": reason}


def main():
    raw = sys.stdin.read()
    data = {}
    try:
        signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError("cleanup hook alarm")))
        signal.alarm(RUN_ALARM)
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return 0
        cfg = load_config()
        if cfg.get("enabled") is False:
            return 0
        ev = data.get("hook_event_name")
        if ev == "PostToolUse":
            on_post_tool_use(data)
        elif ev in ("Stop", "SubagentStop"):
            out = on_stop(data, cfg)
            if out:
                sys.stdout.write(json.dumps(out))
    except BaseException as e:  # noqa: BLE001 - fail open, never break the session
        if isinstance(e, SystemExit):
            raise
        log(data if isinstance(data, dict) else {}, "error", error="%s: %s" % (type(e).__name__, str(e)[:300]))
    finally:
        signal.alarm(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
