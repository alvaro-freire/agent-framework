#!/usr/bin/env python3
"""Make agents clean up what they create before they finish.

PostToolUse (Bash), only after the command succeeded (failures go to
PostToolUseFailure, which this hook is not registered for): record what the
command created in ~/.claude/state/leftovers/<session_id>.jsonl, or
<session_id>.<agent_id>.jsonl for a subagent. Item records are also copied to
~/.claude/state/leftovers-index/, so deleting the state file is noticed.

    git worktree add <path>                    worktree
    git clone <url> [<dir>]                    clone
    gh repo clone <repo> [<dir>]               clone
    docker run -d / --detach                   container (id from stdout, or --name)
    docker run --rm --name n ... &             container
    docker compose up -d                       compose project (by -p / COMPOSE_PROJECT_NAME
                                               in the command, else by compose file + dir)
    kind create cluster / k3d cluster create /
    minikube start                             cluster
    run_in_background with a long-running
    command (dev server, compose up, ...)      background task (Claude Code task id)
    a dev server or docker run detached with
    & / nohup                                  process (pids this session started)

Processes: only processes this session started are ever flagged. A detached
process outlives the Bash tool's shell and is re-parented to launchd/init, but
it keeps the session's CLAUDE_CODE_SESSION_ID in its environment and the tool
shell's process group. At PostToolUse the hook takes the processes that carry
this session id, started during the tool call and run the recorded command (or
the pid the command printed with `echo $!`), and records their pids, start
times and process groups. It never searches by command line or by port across
the machine. When no pid can be tied to the session, the server is logged as
"unverified" and never blocks.

Stop / SubagentStop: Stop fires at the end of every turn, not only when the
agent finishes, so the checks allow for resources still in use:

    worktree   a branch with an open PR is in use: not flagged. Flagged when its
               PR is merged or closed, or with no PR when it is clean and pushed
               (remove it) or dirty/unpushed (commit and push, or keep it).
    clone, container, compose, cluster, process, task: must be gone or stopped.

Keep notes: `~/.claude/bin/leftover keep <id> <reason>` (reason >= 15 chars).
The helper signs each keep line with an HMAC keyed by ~/.claude/state/
leftover.key, logs it to ~/.claude/hook-observe.jsonl and appends it under
"## Leftovers kept" in ~/.claude/inbox/<date>.md. The hook ignores unsigned or
short keep lines.

Blocking: at most `max_blocks` (2) blocks per set of unresolved items; the count
resets when the set changes. Past the cap the stop is allowed and each new
unresolved item gets one line under "## Leftovers" in the inbox. Inbox writes
are appends (O_APPEND) under fcntl.flock; the file is never rewritten.

Never touched or required: T3-managed worktrees (under T3's worktrees
directory, ~/.t3/worktrees unless `worktreesDirectory` is set in
~/.t3/userdata/settings.json, or on a t3/<hex8> or t3code/... branch), main
checkouts, and anything this hook did not record. The hook never deletes
anything; it only reports.

Rollout: until `guards.cleanup.enforce_from` (a date in
~/.claude/agent-framework.local.json, default 2026-12-06) it only appends
`would-block` lines to ~/.claude/hook-observe.jsonl. `guards.cleanup.enabled:
false` turns it off.

Fail-safe: any internal error is logged and the hook exits 0 without output,
so it never blocks or hangs a session because of its own bug. Every external
command has a short timeout, Stop stops checking after a time budget, and the
whole run has an alarm.
"""
import datetime
import fcntl
import hashlib
import hmac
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
INDEX = os.path.join(CLAUDE, "state", "leftovers-index")
KEY = os.path.join(CLAUDE, "state", "leftover.key")
CONFIG = os.path.join(CLAUDE, "agent-framework.local.json")
OBSERVE_LOG = os.path.join(CLAUDE, "hook-observe.jsonl")
INBOX = os.path.join(CLAUDE, "inbox")
T3_HOME = os.environ.get("T3_HOME") or os.path.join(HOME, ".t3")
HELPER = "~/.claude/bin/leftover"

DEFAULT_ENFORCE_FROM = "2026-12-06"
DEFAULT_MAX_BLOCKS = 2
DEFAULT_PR_CACHE_S = 300
MIN_REASON = 15
CMD_TIMEOUT = 4
STOP_BUDGET = 18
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
DOCKER_RUN = re.compile(r"(?:^|\s)(?:docker|podman)\s+(?:container\s+)?run\b")
LONG_RUNNING = re.compile(
    DEV_SERVER.pattern +
    r"|(?:^|\s)(?:docker\s+compose|docker-compose)\s+(?:\S+\s+)*up\b(?!.*\s(?:-d|--detach)\b)"
    r"|(?:^|\s)docker\s+run\b(?!.*\s(?:-d|--detach)\b)"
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
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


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


def cfg_int(cfg, key, default):
    try:
        return max(0, int(cfg.get(key, default)))
    except (TypeError, ValueError):
        return default


def run(args, cwd=None, env=None):
    """(returncode, stdout) or (None, "") when the tool is missing or slow."""
    try:
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=CMD_TIMEOUT,
                           env=dict(os.environ, **env) if env else None)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return None, ""


def file_name(session_id, agent_id=None):
    name = SAFE_ID.sub("_", str(session_id or "unknown"))[:120] or "unknown"
    if agent_id:
        name += "." + SAFE_ID.sub("_", str(agent_id))[:64]
    if name.startswith("."):
        name = "_" + name
    return name + ".jsonl"


def state_path(session_id, agent_id=None):
    return os.path.join(STATE, file_name(session_id, agent_id))


def index_path(state):
    return os.path.join(INDEX, os.path.basename(state))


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


def append(path, rec):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write((rec if isinstance(rec, str) else json.dumps(rec, ensure_ascii=False)) + "\n")


def new_id(kind):
    return {"worktree": "wt", "clone": "cl", "container": "ct", "compose": "cp",
            "cluster": "k8", "task": "bg", "process": "ps"}[kind] + "-" + secrets.token_hex(4)


# ------------------------------------------------------------------- keep notes

def load_key(create=True):
    """The per-install HMAC key (hex), created 0600 on first use."""
    try:
        with open(KEY) as f:
            k = f.read().strip()
            if len(k) >= 32:
                return k.encode()
    except OSError:
        pass
    if not create:
        return None
    os.makedirs(os.path.dirname(KEY), exist_ok=True)
    try:
        fd = os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32) + "\n")
    except FileExistsError:
        pass
    return load_key(create=False)


def keep_sig(key, fname, iid, reason, ts):
    msg = "\0".join(("keep", fname, iid, reason, ts)).encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def norm_reason(reason):
    return " ".join(str(reason or "").split())


def keep_record(fname, iid, reason):
    reason, ts = norm_reason(reason), now()
    return {"t": "keep", "id": iid, "reason": reason, "ts": ts,
            "sig": keep_sig(load_key(), fname, iid, reason, ts)}


def valid_keep(rec, fname, key):
    if not key or not isinstance(rec.get("id"), str):
        return False
    reason = rec.get("reason")
    if not isinstance(reason, str) or len(reason) < MIN_REASON or reason != norm_reason(reason):
        return False
    want = keep_sig(key, fname, rec["id"], reason, str(rec.get("ts")))
    return hmac.compare_digest(want, str(rec.get("sig") or ""))


def read_records(path):
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    out = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue  # hand-written "keep <id> ..." lines are ignored
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def read_state(path, data=None):
    """dict(items, keeps, blocks, inboxed, missing). Items come from the state
    file and its index copy; a missing state file loses every keep note."""
    fname = os.path.basename(path)
    recs = read_records(path)
    idx = read_records(index_path(path)) or []
    st = {"items": {}, "keeps": {}, "blocks": [], "inboxed": set(), "missing": recs is None}
    for rec in idx + (recs or []):
        if rec.get("t") == "item" and rec.get("id"):
            st["items"].setdefault(rec["id"], rec)
    if recs is None:
        if st["items"]:
            log(data, "state-missing", file=fname, items=list(st["items"]))
        return st
    key = load_key(create=False)
    for rec in recs:
        t = rec.get("t")
        if t == "keep":
            if valid_keep(rec, fname, key):
                st["keeps"][rec["id"]] = rec["reason"]
            else:
                log(data, "keep-ignored", file=fname, id=str(rec.get("id"))[:40])
        elif t == "block":
            st["blocks"].append(sorted(rec.get("items") or []))
        elif t == "inboxed":
            st["inboxed"].update(rec.get("items") or [])
    return st


def blocks_for(blocks, pending_ids):
    """Blocks in a row (from the latest) for exactly this set of items."""
    n, want = 0, sorted(pending_ids)
    for b in reversed(blocks):
        if b != want:
            break
        n += 1
    return n


# ------------------------------------------------------------------------ inbox

def inbox_append(heading, lines):
    """Append lines under `## <heading>` at the end of today's inbox file:
    O_APPEND under flock, never a rewrite. A new heading is added unless the
    file's last heading is already this one."""
    os.makedirs(INBOX, exist_ok=True)
    path = os.path.join(INBOX, datetime.date.today().isoformat() + ".md")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    with os.fdopen(fd, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            with open(path) as r:
                text = r.read()
            heads = [l.strip() for l in text.splitlines() if l.startswith("## ")]
            out = ""
            if not heads or heads[-1].lower() != ("## " + heading).lower():
                if text and not text.endswith("\n"):
                    out += "\n"
                if text.strip():
                    out += "\n"
                out += "## %s\n\n" % heading
            elif text and not text.endswith("\n"):
                out += "\n"
            out += "".join(l.rstrip("\n") + "\n" for l in lines)
            f.write(out)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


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
# A minimal parser for what this hook needs. #6 ships hooks/lib/shellparse.py;
# dedupe onto it after #6 merges.

SEP = {"&&", "||", ";", "|", "&", "|&", ";;"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|\Z)", re.S)
REDIR_OP = re.compile(r"^\d*(?:>>|>|<<<|<>|<)$")
REDIR_ATTACHED = re.compile(r"^\d*(?:>>|>|<<<|<>|<)\S")


def segments(command):
    """Split a shell command into a list of ('cmd', argv, backgrounded),
    ('push',) and ('pop',) for subshell parentheses. Heredoc bodies are dropped.
    Returns [] on bad quoting."""
    command = HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0].split("<<")[0] + "\n", command)
    # Redirections like 2>&1, >&2 and &> are not '&' backgrounding; >| is not a pipe.
    command = re.sub(r"\d*>&(?:\d+|-)", " ", command)
    command = re.sub(r"&>>?", ">", command)
    command = command.replace(">|", ">")
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    out, cur, opened, closed = [], [], [], None
    for t in toks:
        if not (t and set(t) <= set(";&|()")):
            cur.append(t)
            closed = None
            continue
        for op in re.findall(r"&&|\|\||;;|\|&|[;&|()]", t):
            if op in ("(", ")"):
                if cur:
                    out.append(("cmd", cur, False))
                if op == "(":
                    opened.append(len(out))
                    closed = None
                else:
                    closed = opened.pop() if opened else None
                out.append(("push",) if op == "(" else ("pop",))
            elif cur:
                out.append(("cmd", cur, op == "&"))
                closed = None
            elif op == "&" and closed is not None:
                # ( ... ) & : everything in the subshell runs in the background
                out[closed:] = [("cmd", e[1], True) if e[0] == "cmd" else e for e in out[closed:]]
                closed = None
            cur = []
    if cur:
        out.append(("cmd", cur, False))
    return out


WRAPPERS = ("nohup", "setsid", "time", "command", "exec", "env", "caffeinate")


def split_prefix(argv):
    """(assignments, argv) without leading NAME=value words and wrappers."""
    assigns, i = {}, 0
    while i < len(argv):
        a = argv[i]
        m = ASSIGN.match(a)
        if m:
            assigns[m.group(1)] = m.group(2)
            i += 1
        elif a in WRAPPERS:
            i += 1
        else:
            break
    return assigns, argv[i:]


def strip_redirects(argv):
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if REDIR_OP.match(a):
            i += 2
            continue
        if REDIR_ATTACHED.match(a):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def git_parts(argv):
    """('worktree', [...], cdir) for a git argv, resolving -C <dir>."""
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
    hook's own environment (HOME, TMPDIR, ...). Unknown variables stay."""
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


def opt_values(args, *names):
    out = []
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                out.append(args[i + 1])
            elif n.startswith("--") and a.startswith(n + "="):
                out.append(a.split("=", 1)[1])
    return out


def has_flag(args, *names):
    return any(a in names or any(a.startswith(n + "=") for n in names if n.startswith("--")) for a in args)


def compose_item(args, cwd, env):
    """By project name when the command names it; otherwise by compose file(s)
    and project directory, checked with `docker compose -f … ps -q`."""
    name = opt_value(args, "-p", "--project-name") or env.get("COMPOSE_PROJECT_NAME")
    if name:
        name = re.sub(r"[^a-z0-9_-]", "", name.lower())
        return {"kind": "compose", "project": name, "cwd": cwd} if name else None
    files = [absdir(f, cwd) for f in opt_values(args, "-f", "--file")]
    pdir = opt_value(args, "--project-directory")
    pdir = absdir(pdir, cwd) if pdir else (os.path.dirname(files[0]) if files else cwd)
    if not files:
        files = [os.path.join(cwd, n) for n in COMPOSE_FILES if os.path.isfile(os.path.join(cwd, n))][:1]
    return {"kind": "compose", "files": files, "project_dir": pdir, "cwd": cwd}


def port_of(cmd):
    m = PORT_FLAG.search(cmd)
    if m:
        return int(m.group(1))
    for rx, port in DEFAULT_PORTS:
        if rx.search(cmd):
            return port
    return None


def repo_dir_name(repo):
    return re.sub(r"\.git$", "", repo.rstrip("/").split("/")[-1].split(":")[-1])


def parse_created(command, cwd, response):
    """Items a successful Bash call created (without ids). Process items carry
    `tail`, the text their argv must contain, for pid capture."""
    items = []
    stdout = str((response or {}).get("stdout") or "")
    bg_task = (response or {}).get("backgroundTaskId")
    env, stack, oldpwd = {}, [], None
    for seg in segments(command):
        if seg[0] == "push":
            stack.append(cwd)
            continue
        if seg[0] == "pop":
            cwd = stack.pop() if stack else cwd
            continue
        _, argv, backgrounded = seg
        if argv and argv[0] == "export":
            argv = argv[1:]
        if argv and all(ASSIGN.match(a) for a in argv):  # a bare assignment: remember it
            for a in argv:
                m = ASSIGN.match(a)
                env[m.group(1)] = expand(m.group(2), env)
            continue
        assigns, argv = split_prefix(argv)
        seg_env = dict(env, **{k: expand(v, env) for k, v in assigns.items()})
        argv = strip_redirects([expand(a, seg_env) for a in argv])
        if not argv:
            continue
        prog = os.path.basename(argv[0])
        if prog in ("cd", "pushd"):
            target = argv[1] if len(argv) > 1 else HOME
            if target == "-":
                if oldpwd:
                    cwd, oldpwd = oldpwd, cwd
            elif prog == "cd" or len(argv) > 1:
                oldpwd, cwd = cwd, absdir(target, cwd)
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
                    d = pos[1] if len(pos) > 1 else repo_dir_name(pos[0])
                    if d:
                        items.append({"kind": "clone", "path": absdir(d, gcwd)})
            continue
        if prog == "gh" and argv[1:3] == ["repo", "clone"]:
            args = argv[3:]
            if "--" in args:
                args = args[:args.index("--")]
            pos = positionals(args, {"-u", "--upstream-remote-name"})
            if pos:
                d = pos[1] if len(pos) > 1 else repo_dir_name(pos[0])
                if d:
                    items.append({"kind": "clone", "path": absdir(d, cwd)})
            continue
        if prog in ("docker", "podman"):
            rest = argv[1:]
            if rest[:1] == ["run"] or rest[:2] == ["container", "run"]:
                args = rest[1:] if rest[0] == "run" else rest[2:]
                name = opt_value(args, "--name")
                detached = has_flag(args, "-d", "--detach") or any(
                    re.match(r"^-[a-zA-Z]*d[a-zA-Z]*$", a) and not a.startswith("--") for a in args[:12])
                if detached:
                    cid = None
                    for line in reversed(stdout.strip().splitlines()):
                        if re.fullmatch(r"[0-9a-f]{12,64}", line.strip()):
                            cid = line.strip()
                            break
                    ref = name or (cid[:12] if cid else None)
                    if ref:
                        items.append({"kind": "container", "ref": ref, "engine": prog})
                elif backgrounded and not bg_task:
                    if name:
                        items.append({"kind": "container", "ref": name, "engine": prog})
                    else:  # the attached client; stopping it stops a --rm container
                        items.append({"kind": "process", "match": " ".join(argv)[:200], "port": None,
                                      "cwd": cwd, "tail": " ".join(argv[1:])[:200]})
            elif "compose" in rest[:1] and "up" in rest:
                if has_flag(rest[1:], "-d", "--detach") or bg_task or backgrounded:
                    it = compose_item(rest[1:], cwd, seg_env)
                    if it:
                        items.append(it)
            continue
        if prog == "docker-compose" and "up" in argv:
            if has_flag(argv[1:], "-d", "--detach") or bg_task or backgrounded:
                it = compose_item(argv[1:], cwd, seg_env)
                if it:
                    items.append(it)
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
            port_src = " ".join("%s=%s" % kv for kv in assigns.items()) + " " + seg_cmd
            items.append({"kind": "process", "match": seg_cmd[:200], "port": port_of(port_src), "cwd": cwd,
                          "tail": (" ".join(argv[1:]) or prog)[:200]})
    unresolved = [i for i in items if "$" in (i.get("path") or "") + (i.get("ref") or "") + (i.get("project") or "")
                  + "".join(i.get("files") or []) + (i.get("project_dir") or "")]
    items = [i for i in items if i not in unresolved]
    if unresolved:
        log({}, "unresolved", command=command[:300], items=[i["kind"] for i in unresolved])
    if bg_task and LONG_RUNNING.search(" " + command):
        items.append({"kind": "task", "task_id": str(bg_task), "command": command[:200],
                      "port": port_of(command)})
    return items


# ------------------------------------------------------------------ processes

_TABLE = None


def _start_epoch(lstart):
    try:
        return time.mktime(time.strptime(" ".join(lstart.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def proc_table(refresh=False):
    """{pid: dict(pgid, start, cmd, sid)} for this user's processes. `sid` is
    the CLAUDE_CODE_SESSION_ID in the process environment, or None."""
    global _TABLE
    if _TABLE is not None and not refresh:
        return _TABLE
    table = {}
    if os.path.isdir("/proc/self"):  # Linux
        try:
            btime = next(float(l.split()[1]) for l in open("/proc/stat") if l.startswith("btime"))
            hz = os.sysconf("SC_CLK_TCK")
        except (OSError, StopIteration, ValueError):
            btime, hz = None, 100
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % d) as f:
                    stat = f.read().rsplit(")", 1)[1].split()
                with open("/proc/%s/cmdline" % d, "rb") as f:
                    cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
                with open("/proc/%s/environ" % d, "rb") as f:
                    envb = f.read().split(b"\0")
            except (OSError, IndexError):
                continue
            sid = next((e.split(b"=", 1)[1].decode("utf-8", "replace") for e in envb
                        if e.startswith(b"CLAUDE_CODE_SESSION_ID=")), None)
            start = (btime + int(stat[19]) / hz) if btime else None
            table[d] = {"pgid": stat[2], "start": start, "cmd": cmd, "sid": sid}
    else:  # macOS / BSD: ps -E appends the environment of the user's own processes
        c = {"LC_ALL": "C"}
        rc, out = run(["ps", "-ww", "-A", "-o", "pid=,pgid=,lstart=,command="], env=c)
        rc2, envout = run(["ps", "-E", "-ww", "-A", "-o", "pid=,command="], env=c)
        sids = {}
        for line in envout.splitlines():
            parts = line.split(None, 1)
            m = re.search(r"(?:^|\s)CLAUDE_CODE_SESSION_ID=(\S+)", parts[1] if len(parts) > 1 else "")
            if parts and m:
                sids[parts[0]] = m.group(1)
        for line in out.splitlines():
            parts = line.split(None, 7)
            if len(parts) < 7 or not parts[0].isdigit():
                continue
            table[parts[0]] = {"pgid": parts[1], "start": _start_epoch(" ".join(parts[2:7])),
                               "cmd": parts[7] if len(parts) > 7 else "", "sid": sids.get(parts[0])}
    _TABLE = table
    return table


def capture_pids(item, sid, command, stdout, since, taken):
    """Pids of this session's processes started since `since` that run the
    item's command; or the pid printed by `echo $!`. Never matches processes
    of other sessions or processes started before the tool call."""
    if not sid:
        return []
    printed = re.findall(r"^\s*(\d+)\s*$", stdout, re.M) if "$!" in command else []
    tail = item.get("tail") or ""
    for attempt in range(2):  # a process may be mid-exec on the first look
        if attempt:
            time.sleep(0.3)
        table = proc_table(refresh=True)
        fresh = {p: r for p, r in table.items() if p not in taken and r["start"] is not None and r["start"] >= since}
        # `echo $!` names the pid; it still has to be this session's (or unreadable) and new.
        hit = [p for p in printed if p in fresh and fresh[p]["sid"] in (sid, None)]
        if not hit:
            hit = [p for p, r in fresh.items() if r["sid"] == sid and tail and tail in r["cmd"]]
        if hit:
            return sorted(hit, key=int)
    return []


def alive_pids(item, sid):
    """Recorded processes (or members of their process groups) still running
    for this session. A reused pid has a different start time or session."""
    table = proc_table()
    starts = item.get("starts") or {}
    out = set()
    for p in item.get("pids") or []:
        r = table.get(p)
        if r and r["sid"] in (sid, None) and (starts.get(p) is None or r["start"] is None
                                      or abs(r["start"] - starts[p]) < 2):
            out.add(p)
    groups = set(item.get("pgids") or [])
    since = item.get("since") or 0
    for p, r in table.items():
        if r["pgid"] in groups and r["sid"] == sid and (r["start"] is None or r["start"] >= since):
            out.add(p)
    return sorted(out, key=int)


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


class PRCache:
    """Per-state-file cache of `gh pr list` answers, so each turn's Stop does
    not call GitHub for every worktree."""

    def __init__(self, state, ttl):
        self.path, self.ttl = state + ".prcache.json", ttl
        try:
            with open(self.path) as f:
                self.d = json.load(f)
        except (OSError, ValueError):
            self.d = {}
        self.dirty = False

    def get(self, key):
        v = self.d.get(key)
        if isinstance(v, list) and len(v) == 3 and time.time() - v[2] < self.ttl:
            return v[0], v[1]
        return None

    def put(self, key, state, num):
        self.d[key] = [state, num, time.time()]
        self.dirty = True

    def save(self):
        if not self.dirty:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)


def pr_state(path, branch, cache):
    """('open'|'merged'|'closed'|'none', number) or (None, None) when unknown."""
    if not branch:
        return "none", None
    key = "%s\0%s" % (os.path.realpath(path), branch)
    if cache is not None:
        hit = cache.get(key)
        if hit:
            return hit
    rc, out = run(["gh", "pr", "list", "--head", branch, "--state", "all",
                   "--json", "number,state", "--limit", "20"], cwd=path)
    if rc != 0:
        return None, None
    try:
        prs = [p for p in json.loads(out or "[]") if isinstance(p, dict)]
    except ValueError:
        return None, None
    res = ("none", None)
    for want in ("OPEN", "MERGED", "CLOSED"):
        hit = [p for p in prs if str(p.get("state")).upper() == want]
        if hit:
            res = (want.lower(), hit[0].get("number"))
            break
    if cache is not None:
        cache.put(key, res[0], res[1])
    return res


def check_item(item, data, cache=None):
    """None when the item is gone or must be ignored; else (fix, note)."""
    k = item.get("kind")
    q = shlex.quote
    keep_hint = "; or %s keep %s <reason>" % (HELPER, item.get("id"))
    if k == "worktree":
        st = git_worktree_state(item["path"])
        if st is None or st["main"] or is_t3_worktree(item["path"], st["branch"]):
            return None
        repo = st["repo"] or item.get("repo") or "."
        what = "%s (%s)" % (item["path"], st["branch"] or "detached " + st["head"])
        remove = "git -C %s worktree remove %s" % (q(repo), q(item["path"]))
        pr, num = pr_state(item["path"], st["branch"], cache)
        if pr == "open":
            return None  # in use: its PR is still open
        if pr in ("merged", "closed"):
            if st["dirty"]:
                return ("commit or discard, then %s%s" % (remove, keep_hint),
                        "worktree %s, PR #%s %s, dirty" % (what, num, pr))
            return (remove + keep_hint, "worktree %s, PR #%s %s" % (what, num, pr))
        if not st["dirty"] and st["pushed"]:
            if pr is None:
                log(data, "unverified", id=item.get("id"), kind="worktree", path=item["path"],
                    why="PR state unknown (gh failed)")
                return None
            return (remove + keep_hint, "worktree " + what + ", clean and pushed, no PR")
        why = " and ".join(x for x in ("dirty" if st["dirty"] else "", "unpushed" if not st["pushed"] else "") if x)
        return ("commit and push, then %s%s" % (remove, keep_hint), "worktree " + what + ", " + why)
    if k == "clone":
        p = item["path"]
        if not os.path.isdir(p) or is_t3_worktree(p):
            return None
        st = git_worktree_state(p)
        if st is not None and not st["main"]:
            return None  # replaced by a linked worktree; not ours any more
        return ("rm -rf %s" % q(p), "clone " + p)
    if k == "container":
        eng = item.get("engine", "docker")
        rc, out = run([eng, "inspect", "-f", "{{.State.Running}}", item["ref"]])
        if rc != 0 or out.strip() != "true":
            return None
        return ("%s rm -f %s" % (eng, q(item["ref"])), "container " + item["ref"])
    if k == "compose":
        if item.get("project"):
            rc, out = run(["docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + item["project"]])
            if rc != 0 or not out.strip():
                return None
            return ("docker compose -p %s down" % q(item["project"]), "compose project " + item["project"])
        d = item.get("project_dir") or item.get("cwd")
        fargs = []
        for f in item.get("files") or []:
            fargs += ["-f", f]
        rc, out = run(["docker", "compose"] + fargs + ["--project-directory", d, "ps", "-q"], cwd=d)
        if rc != 0 or not out.strip():
            return None
        fix = "docker compose %s--project-directory %s down" % ("".join("-f %s " % q(f) for f in item.get("files") or []), q(d))
        return (fix, "compose project in " + d)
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
        if not isinstance(tasks, list):
            return None  # no task list in this Claude Code: can't tell; never guess by port
        for t in tasks:
            if isinstance(t, dict) and str(t.get("id")) == item["task_id"] \
                    and str(t.get("status", "")).lower() in ("running", "pending"):
                return ("the TaskStop tool with task_id=%s" % item["task_id"],
                        "background task %s: %s" % (item["task_id"], item.get("command", "")[:80]))
        return None
    if k == "process":
        if not item.get("pids") and not item.get("pgids"):
            return None  # unverified: logged when recorded
        pids = alive_pids(item, data.get("session_id"))
        if not pids:
            return None
        return ("kill %s" % " ".join(pids),
                "process you started (`%s`, pid %s)" % (item.get("match", "")[:60], " ".join(pids)))
    return None


# --------------------------------------------------------------------- handlers

def on_post_tool_use(data):
    if data.get("tool_name") != "Bash":
        return
    inp = data.get("tool_input") or {}
    resp = data.get("tool_response") or {}
    if not isinstance(inp, dict) or (isinstance(resp, dict) and resp.get("interrupted")):
        return
    resp = resp if isinstance(resp, dict) else {}
    command = str(inp.get("command") or "")
    cwd = data.get("cwd") or os.getcwd()
    found = parse_created(command, cwd, resp)
    if not found:
        return
    path = state_path(data.get("session_id"), data.get("agent_id"))
    try:
        dur = float(data.get("duration_ms") or 0) / 1000.0
    except (TypeError, ValueError):
        dur = 0.0
    since = time.time() - (dur if dur > 0 else 120) - 3
    with locked(path):
        taken = set()
        for it in (read_state(path, data)["items"].values()):
            taken.update(it.get("pids") or [])
        for it in found:
            if it["kind"] in ("worktree", "clone") and is_t3_worktree(it["path"]):
                continue
            it.update({"t": "item", "id": new_id(it["kind"]), "ts": now(), "cmd": command[:300]})
            if it["kind"] == "process":
                pids = capture_pids(it, data.get("session_id"), command, str(resp.get("stdout") or ""),
                                    since, taken)
                table = proc_table()
                it["pids"] = pids
                it["starts"] = {p: table[p]["start"] for p in pids if p in table}
                it["pgids"] = sorted({table[p]["pgid"] for p in pids if p in table})
                it["since"] = since
                taken.update(pids)
                if not pids:
                    log(data, "unverified", id=it["id"], kind="process", match=it.get("match"),
                        why="no process of this session matched; not checked at Stop")
            it.pop("tail", None)
            append(path, it)
            append(index_path(path), it)


def who(data):
    return "session %s%s" % (data.get("session_id"), (" agent " + data["agent_id"]) if data.get("agent_id") else "")


def on_stop(data, cfg):
    sub = data.get("hook_event_name") == "SubagentStop"
    path = state_path(data.get("session_id"), data.get("agent_id") if sub else None)
    if not os.path.exists(path) and not os.path.exists(index_path(path)):
        return None
    deadline = time.time() + STOP_BUDGET
    with locked(path):
        st = read_state(path, data)
        cache = PRCache(path, cfg_int(cfg, "pr_cache_s", DEFAULT_PR_CACHE_S))
        pending, skipped = [], []
        for iid, it in st["items"].items():
            if iid in st["keeps"]:
                continue
            if time.time() > deadline:
                skipped.append(iid)
                continue
            res = check_item(it, data, cache)
            if res:
                pending.append((iid, res[0], res[1]))
        try:
            cache.save()
        except OSError:
            pass
        if skipped:
            log(data, "unchecked(time budget)", items=skipped)
        if st["missing"]:
            # Recreate the state file from the index so later keeps have a home.
            for it in st["items"].values():
                append(path, it)
        if not pending:
            return None
        ids = [p[0] for p in pending]
        reason = "Clean up before you finish:\n" + "\n".join(
            "- [%s] %s: %s" % (iid, note, fix) for iid, fix, note in pending) + (
            "\nTo keep one on purpose: %s keep <id> <reason of %d+ characters>" % (HELPER, MIN_REASON))
        if not enforcing(cfg, data):
            log(data, "would-block", event_name=data.get("hook_event_name"),
                stop_hook_active=data.get("stop_hook_active"), items=ids, reason=reason[:2000])
            return None
        n = blocks_for(st["blocks"], ids)
        if n >= cfg_int(cfg, "max_blocks", DEFAULT_MAX_BLOCKS):
            new = [p for p in pending if p[0] not in st["inboxed"]]
            if new:
                inbox_append("Leftovers", ["- %s (cwd %s) left [%s] %s → `%s`" % (who(data), data.get("cwd"), iid, note, fix)
                                           for iid, fix, note in new])
                append(path, {"t": "inboxed", "ts": now(), "items": [p[0] for p in new]})
            log(data, "allow(cap)", items=ids)
            return None
        append(path, {"t": "block", "ts": now(), "items": sorted(ids)})
        log(data, "block(enforced)", n=n + 1, stop_hook_active=data.get("stop_hook_active"), items=ids)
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
