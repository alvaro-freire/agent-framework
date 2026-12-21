#!/usr/bin/env python3
"""Director guard: a director session delegates instead of doing the work.

Register on UserPromptSubmit, on PreToolUse with matcher "*", and on
PostToolUse with matcher "Agent|Task|SendMessage|mcp__t3-code__.*".

A session becomes a director when the user types /direct or /resume-project
as the prompt itself (UserPromptSubmit; relayed T3 messages and injected
prompts don't count, as for /hands-on) or the model calls the Skill tool with
one of them (PreToolUse). The marker is ~/.claude/state/director/<session_id>
with no extension (JSON inside); limits.py reads that exact path
(AGENT_FRAMEWORK_STATE overrides ~/.claude/state when it points inside
~/.claude). prod-guard denies any agent
write to that directory (Never tier).

Top-level T3 role launches are checked before the director marker and
subagent exemptions. The check uses enforce_from and checks for the child
marker, role labels and brief openings on calls delivered to PreToolUse.

For the director budget only the main thread is checked: hook input that carries `agent_id` (present
only inside a subagent) is skipped. Children started through T3
`delegate_task` are separate sessions with no marker.

Every tool call in a director session is one of three kinds:

    delegate  Agent/Task, SendMessage, T3 delegate_task / thread send/launch /
              create_threads (if allowed by the separate top-level check).
              Free; resets the own-work counter on PostToolUse,
              that is, only once the delegation succeeded.
    free      bookkeeping: gh pr|issue|run view/list/checks/status, gh search,
              git status/log/branch/fetch, ls, wc, date; Read/Write/Edit under
              ~/.claude/{inbox,spend,research,reports} or a project memory
              dir (not ~/.claude/state); Slack and Artifact reads; other T3 tools
              except preview/device; ToolSearch, Skill, TodoWrite,
              AskUserQuestion, waits. Every tool with a `command` (Bash,
              Monitor, PowerShell) gets the shell checks. Only Bash gets the
              standalone forms in docs/allocation.md for claude-inflight, pm-health,
              PM allocation, lease release and role-checked PM sampling.
              The only other free ~/.claude/bin script is slack-wait.sh.
              `python3 -I -` / `python3 -I -c`
              is free only when lib/pysafe.py proves the script safe (stdlib allowlist, no exec/eval/
              subprocess/os.system/removal, every open()/Path() path a literal that is a free path;
              sys.argv and relative paths are unresolvable, so own; plain `python3 -`/`-c` is own work: only `-I` ignores a planted cwd module). A Bash line is free only when every
              command in it is: the cwd never makes a command free, and a pipe
              filter must be on an allowlist (never awk with system/|/getline,
              sed with e/w, or xargs).
    own work  everything else (repo Read/Grep/Edit, kubectl, gh pr diff/merge,
              preview tools, ...).

The budget is `budget` own-work calls since the last delegation (default 3).
The next one would be denied with a pointer to delegate. Typing /hands-on
grants `hands_on_calls` (default 15) more, logged.

PM-only check (observe only): the model is director -> PM -> workers, and a
director's only children are PMs started through T3 `delegate_task`. In a
director session (marker present, main thread) these are logged as
`director-direct-work` to the observe log, with `kind` and a truncated `what`,
and never denied by this observation step: any Agent/Task call (kind `agent`); a T3 `delegate_task` /
`t3_thread_launch` / `create_threads` whose brief does not start with "Act as
the PM" (`non-pm-launch`); `gh pr merge` or a `gh api` merge route
(`gh-merge`); other gh writes (`gh-write`); `git commit|push` (`git-write`);
any `kubectl`; any `curl`. Shell lines go through shellparse, so quoted
strings and heredoc bodies are data. The own-work budget is unchanged. The
gate is `guards.director_guard.pm_only_enforce_from`, with no default: records
carry `enforced: false` whatever it says, and `date_reached` tells whether it
has passed (a malformed date logs `config-warning`). Flipping to deny is a
separate change.

Rollout: until `guards.director_guard.enforce_from` (a date in
~/.claude/agent-framework.local.json) it only logs would-deny events to
~/.claude/hook-observe.jsonl. A malformed date observes and logs a warning.
The counter is updated under fcntl.flock, so parallel calls can't overrun it.
Fails open: any error allows the call.
"""

import datetime
import fcntl
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
try:
    import shellparse
except Exception:
    shellparse = None  # on_tool then denies every shell command in a director session
try:
    import pysafe
except Exception:
    pysafe = None  # an interpreter is then never free
try:
    import deadline  # issue #81: deny when the guard runs out of time
except Exception:
    deadline = None

HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")


def _env_path(var, default):
    """Env overrides are honoured only inside ~/.claude (a project's settings
    `env` must not point the guard at an agent-owned file)."""
    v = os.environ.get(var)
    if not v:
        return default
    try:
        rp = os.path.realpath(os.path.expanduser(v)).lower()
        ok = rp.startswith(os.path.realpath(CLAUDE).lower() + os.sep)
    except (OSError, ValueError):
        ok = False
    return v if ok else default


CONFIG = _env_path("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
STATE = os.path.join(_env_path("AGENT_FRAMEWORK_STATE", os.path.join(CLAUDE, "state")), "director")
OBSERVE_LOG = os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))
DEFAULT_ENFORCE_FROM = "2026-12-06"
DIRECTOR_SKILLS = {"direct", "resume-project"}
MARKER_MAX_AGE = 7 * 86400

# Only the prompt itself: `/direct …` as its first line, or the slash-command
# tags Claude Code writes for it. A line further down (a brief, a quote) is not.
def _command(names):
    return re.compile(
        r"^\s*(?:/(?:%s)\b|(?:<command-message>[^<]*</command-message>\s*)?"
        r"<command-name>/?(?:%s)</command-name>)" % (names, names)
    )


START = _command("direct|resume-project")
HANDS_ON = _command("hands-on")
MENTION_START = re.compile(r"(^|\n)\s*/(direct|resume-project)\b|<command-name>/?(direct|resume-project)<")
MENTION_HANDS_ON = re.compile(r"(^|\n)\s*/hands-on\b|<command-name>/?hands-on<")
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")  # the same as limits.py
INJECTED = {"system", "loop_wakeup", "schedule_wakeup", "poll_event"}
RELAYED = re.compile(r"^\s*\[T3 Code: the agent", re.I)

DELEGATE_TOOLS = {"Agent", "Task", "SendMessage"}
DELEGATE_T3 = re.compile(r"^mcp__t3-code__(delegate_task|t3_thread_send|t3_thread_launch|create_threads)$")
OWN_T3 = re.compile(r"^mcp__t3-code__(preview_|device_)")
FREE_TOOLS = {
    "ToolSearch", "Skill", "TodoWrite", "AskUserQuestion", "ListAgents", "TaskOutput",
    "TaskStop", "ScheduleWakeup", "CronCreate", "CronList", "CronDelete",
    "EnterPlanMode", "ExitPlanMode", "ArtifactComments",
}
FREE_MCP = re.compile(
    r"^mcp__.*[Ss]lack.*__slack_(read|search|send|schedule|add_reaction|get)"
)
FILE_TOOLS = {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep"}
FREE_DIRS = [os.path.join(CLAUDE, d) for d in ("inbox", "spend", "research", "reports")]
# The session's own scratchpad and background-task output: briefs, worker reports.
SCRATCH_DIR = re.compile(r"^/(private/)?tmp/claude-\d+/[^/]+/[^/]+/(scratchpad|tasks)(/|$)")
MEMORY_DIR = re.compile(re.escape(os.path.join(CLAUDE, "projects")) + r"/[^/]+/memory(/|$)")
FREE_BASH = re.compile(
    r"^(gh (pr|issue|run) (view|list|checks|status)\b"
    r"|gh search\b"
    r"|git (-C \S+ )?(status|log|branch|fetch|worktree list)\b"
    r"|(ls|wc|date|pwd|echo|printf|true|sleep|mkdir -p)\b"
    r"|grep -n '\^## '"
    r"|(~|\$HOME|" + re.escape(HOME) + r")/\.claude/bin/slack-wait\.sh(\s|$)"
    r")"
)
# Commands that are free when every file they touch is in a free dir.
FREE_FILE_CMDS = {
    "cat", "head", "tail", "sed", "grep", "egrep", "awk", "jq", "tee", "cp", "mv", "rm",
    "sort", "uniq", "cut", "tr", "column", "wc", "nl", "touch", "mkdir",
}
# Pure filters, free on the output of a free command.
FREE_FILTERS = {
    "head", "tail", "grep", "egrep", "fgrep", "wc", "sort", "uniq", "cut", "tr", "column",
    "nl", "jq", "sed", "awk", "cat", "tee", "rev", "fold", "base64",
}
# The first argument is a pattern or program, not a file.
PATTERN_FIRST = {"grep", "egrep", "fgrep", "sed", "awk", "jq"}
# Flags that take a value, per command (number of values).
VALUE_FLAGS = {
    "grep": {"-A": 1, "-B": 1, "-C": 1, "-m": 1, "-e": 1, "-f": 1, "--max-count": 1},
    "egrep": {"-A": 1, "-B": 1, "-C": 1, "-m": 1, "-e": 1, "-f": 1},
    "sed": {"-e": 1, "-f": 1},
    "awk": {"-F": 1, "-v": 1, "-f": 1},
    "jq": {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2, "-f": 1, "--indent": 1},
    "head": {"-n": 1, "-c": 1},
    "tail": {"-n": 1, "-c": 1},
    "cut": {"-d": 1, "-f": 1, "-c": 1, "-b": 1},
    "sort": {"-k": 1, "-t": 1, "-o": 1},
    "column": {"-t": 0, "-s": 1, "-c": 1},
    "tr": {},
    "nl": {"-w": 1, "-s": 1},
    "cp": {"-t": 1},
    "mv": {"-t": 1},
}

# PM-only check (observe only). A PM brief starts with this marker.
PM_BRIEF = re.compile(r"^(?:\s*#[^\n]*\n|\s*\n)*\s*Act as the PM\b", re.I)
PM_LAUNCH_T3 = re.compile(r"^mcp__t3-code__(delegate_task|t3_thread_launch|create_threads)$")
# Only the brief itself (description/title/goal are labels), keyed per tool's real schema.
BRIEF_KEYS = {
    "mcp__t3-code__delegate_task": ("task",),
    "mcp__t3-code__t3_thread_launch": ("message",),
}
THREAD_BRIEF_KEYS = ("message", "prompt", "task", "initialMessage")

TOP_LEVEL_T3 = re.compile(r"mcp__t3[-_]code(?:[-_]direct)?__(t3_thread_launch|create_threads|schedule_task)")
CHILD_MARKER = "[af:child]"
NUMBERED_PR = r"(?:PR|pull request)\s*#?\d+\b"
# T3 prefixes the task with its role, e.g. "implementation sub-agent".
CHILD_ROLE = r"(?:PM|project manager|worker|implementer|reviewer|scout|explorer|(?:[\w-]+\s+)?sub[- ]?agent)"
QUALIFIER = (r"(?:(?:new|fresh|replacement|successor|next|first|second|primary|adversarial|"
             r"Claude|Codex|\d+(?:st|nd|rd|th))\s+){0,2}")
# Reserve explicit role labels. A year or an ordinal followed by a project
# description ("Reviewer 2 onboarding plan") is not a standalone label.
LABEL_END = r"(?=\s*(?:$|[·#|()\[\]/]|\d{1,3}(?:\s*(?:$|[·#|()\[\]/:–—])|\s+-)))"
# Scout and Explorer also name ordinary projects. Require a stronger
# delimiter for those two bare names than for explicit sub-agent labels.
ROLE_TITLE = re.compile(
    rf"^\s*\[?{QUALIFIER}(?:{CHILD_ROLE}{LABEL_END}|"
    rf"reviewer[- ]\d{{1,3}}\s+{NUMBERED_PR}|"
    rf"(?!(?:scout|explorer)\s*[:–—-]){CHILD_ROLE}\s*(?:[:–—]|-\s)|"
    rf"(?:PM-\w+(?:[.-]\w+)*|{CHILD_ROLE}-\d{{1,3}})"
    r"(?=\s*(?:$|[·#|()\[\]/:–—])|\s+-))", re.I)
# Match the object immediately after a legacy role assignment. Later
# references to issues or rotations in ordinary prose are unrelated.
REVIEW_OBJECT = (rf"(?:{NUMBERED_PR}|this (?:PR|pull request)\b|"
                 r"https?://[^\s]+/pull/\d+\b|(?:[\w.-]+/)?[\w.-]+#\d+\b|"
                 r"~/\.claude/agents/)")
ROLE_BRIEF = re.compile(
    rf"^\s*(?:[-*>]\s+)?(?:Please\s+)?(?:Act as|You are|Take over as)\s+"
    rf"(?:the\s+{QUALIFIER}PM\s+of\s+\S|(?:the\s+|an?\s+)?{QUALIFIER}"
    rf"(?:{CHILD_ROLE}(?=\s*(?:$|[·:#|–—/()\[\]!?.,;-]|\d+\b)|"
    rf"\s+(?:for|on|to|(?:sub[- ]?)?agent|assigned|responsible|taking|handling|rotation)\b)"
    rf"|{CHILD_ROLE}\s+(?:of|in)\s+{REVIEW_OBJECT}"
    r"|(?:PM|project manager)\s+in\s+(?:the [\w.-]+ )?rotation\b))", re.I)

GH_WRITE_SUB = {
    "pr": {"create", "edit", "comment", "close", "reopen", "review", "ready",
           "update-branch", "lock", "unlock", "revert"},
    "issue": {"create", "edit", "comment", "close", "reopen", "delete", "transfer", "develop",
              "pin", "unpin", "lock", "unlock"},
    "workflow": {"run", "enable", "disable"},
    "run": {"rerun", "cancel", "delete"},
    "release": {"create", "edit", "delete", "upload", "delete-asset"},
    "label": {"create", "edit", "delete", "clone"},
    "repo": {"create", "delete", "edit", "rename", "archive", "unarchive", "sync", "fork"},
    "cache": {"delete"},
    "gist": {"create", "edit", "delete"},
    "secret": {"set", "delete"},
    "variable": {"set", "delete"},
}
GIT_WRITE_SUB = {"commit", "push", "merge", "rebase", "reset", "tag", "cherry-pick", "revert"}
# `git tag` lists unless it names a tag or deletes/creates one.
TAG_LIST_LONG = {"--list", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged",
                 "--sort", "--format", "--column", "--no-column"}
TAG_WRITE_LONG = {"--delete", "--annotate", "--sign", "--force", "--local-user", "--message", "--file"}
TAG_VALUE_FLAGS = {"-m", "-F", "-u", "--message", "--file", "--local-user", "--sort", "--format",
                   "--contains", "--no-contains", "--points-at", "--merged", "--no-merged", "--cleanup"}
GRAPHQL_MUTATION = re.compile(r"^\s*mutation\b", re.M)
GQL_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field")
GRAPHQL_MERGE = re.compile(r"mergePullRequest|enablePullRequestAutoMerge")
GH_VALUE_FLAGS = {"-R", "--repo", "--hostname"}
GH_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
GH_BODY_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
GH_MERGE_ROUTE = re.compile(r"pulls/\d+/merge|/merge(\s|$|\?)|mergePullRequest")

DENY_MSG = (
    "Director: ask your PM (a PM brief or status request) instead of "
    "doing it here. Free: inbox, memory, research files "
    "(use Edit/Write for inbox and memory edits; python3 -I is the free form of a safe script). "
    "The user can type /hands-on for {n} more calls."
)


# ---------------------------------------------------------------- config/state


def load_config():
    try:
        with open(CONFIG) as f:
            cfg = (json.load(f).get("guards") or {}).get("director_guard") or {}
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def enforcing(cfg, today=None, data=None):
    today = today or datetime.date.today()
    raw = str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM)
    try:
        return today >= datetime.date.fromisoformat(raw)
    except ValueError:  # not Never tier: an unreadable date keeps observing
        log(data or {}, "config-warning", key="enforce_from", value=raw[:40],
            effect="observe (malformed date)")
        return False


def marker_path(session_id):
    safe = SAFE_ID.sub("_", str(session_id))[:120]
    if safe in ("", ".", ".."):
        safe = "_" + safe
    return os.path.join(STATE, safe)


class locked:
    """Serialise read-modify-write of markers across parallel hook processes."""

    def __enter__(self):
        os.makedirs(STATE, exist_ok=True)
        self.f = open(os.path.join(STATE, ".lock"), "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def load_state(session_id):
    try:
        with open(marker_path(session_id)) as f:
            st = json.load(f)
            return st if isinstance(st, dict) else None
    except (OSError, ValueError):
        return None


def save_state(session_id, st):
    os.makedirs(STATE, exist_ok=True)
    path = marker_path(session_id)
    tmp = os.path.join(STATE, ".tmp.%d" % os.getpid())
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, path)


def prune_markers(now=None):
    now = now or time.time()
    try:
        for name in os.listdir(STATE):
            if name.startswith("."):
                continue
            p = os.path.join(STATE, name)
            if now - os.path.getmtime(p) > MARKER_MAX_AGE:
                os.remove(p)
    except OSError:
        pass


def start_director(session_id, how):
    st = load_state(session_id) or {
        "since": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "own": 0,
        "hands_on": 0,
        "started_by": how,
    }
    save_state(session_id, st)
    prune_markers()
    return st


def log(data, event, **extra):
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hook": "director-guard",
        "event": event,
        "session": data.get("session_id"),
        "cwd": data.get("cwd"),
    }
    rec.update(extra)
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- classifier


def free_path(path):
    if not path:
        return False
    p = os.path.realpath(os.path.expanduser(str(path)))
    for d in FREE_DIRS:
        d = os.path.realpath(d)
        if p == d or p.startswith(d + os.sep):
            return True
    return bool(MEMORY_DIR.search(p) or SCRATCH_DIR.search(p))


def free_path_word(word, cwd, op=None):
    """`op` is the redirection operator when `word` is its target. A number
    (or `-`, `N-`) is a descriptor only after `>&` / `<&`; after `>`, `>>`,
    `>|`, `&>` or `<` it is a file named by that number."""
    if word in ("/dev/null", "/dev/stdout", "/dev/stderr") or word.startswith("&"):
        return True
    if op in (">&", "<&") and re.fullmatch(r"\d+-?|-", word):
        return True
    return free_path(shellparse.resolve(word, cwd))


def awk_unsafe(prog):
    return bool(re.search(r"\bsystem\s*\(|\bgetline\b|(?<!\|)\|(?!\|)", prog or ""))


def sed_unsafe(script):
    if re.search(r"(?:^|[;\n{}])\s*(?:\d+|\$|/[^/]*/)?\s*[ewWrR](?:\s|$)", script):
        return True
    for m in re.finditer(r"s(.)(?:\\.|(?!\1).)*\1(?:\\.|(?!\1).)*\1([A-Za-z0-9]*)", script):
        if set(m.group(2)) & set("ewW"):
            return True
    return False


def file_args(c):
    """(pattern/program, files) for a FREE_FILE_CMDS command."""
    args, files, program, i = c.argv[1:], [], None, 0
    explicit = any(a in ("-e", "-f", "--regexp", "--file") for a in args)
    while i < len(args):
        a = args[i]
        if a == "--":
            files.extend(args[i + 1 :])
            break
        if a == "-i" and c.name == "sed" and i + 1 < len(args) and args[i + 1] == "":
            i += 2  # BSD `sed -i ''`: the empty suffix is not the script
            continue
        if a.startswith("-") and len(a) > 1:
            n = VALUE_FLAGS.get(c.name, {}).get(a)
            if n:
                if a in ("-e", "-f") and c.name in ("sed", "awk", "grep", "egrep"):
                    if a == "-e":
                        program = (program or "") + "\n" + (args[i + 1] if i + 1 < len(args) else "")
                if a == "-f" and c.name in ("sed", "awk", "jq", "grep", "egrep"):
                    files.append(args[i + 1] if i + 1 < len(args) else "")
                if a == "-o" and c.name == "sort":
                    files.append(args[i + 1] if i + 1 < len(args) else "")
                i += 1 + n
                continue
            i += 1
            continue
        if c.name in PATTERN_FIRST and program is None and not explicit:
            program = a
        else:
            files.append(a)
        i += 1
    return program or "", files


LOOP_CONTROL = {":", "break", "continue"}


def python_source(c, moved=False):
    """The script of `python3 -I - <<EOF` or `python3 -I -c CODE`, or None for
    any other way to run python (plain `python3 -c`/`-`, a file, a module, extra
    args, a pipe, an env assignment). Plain python3 puts the cwd first on
    sys.path (a planted json.py would run) and the hook sees only the cwd of
    this command line, not one carried over from an earlier call: `-I` (ignores
    cwd and PYTHON*) is the only free form. `moved` is no longer needed."""
    if c.via or c.piped_in or c.assigns:
        return None
    argv = c.argv[1:]
    if argv[:1] != ["-I"]:
        return None
    argv = argv[1:]
    if argv == ["-"]:
        body = c.heredoc()
        return body if isinstance(body, str) else None
    if len(argv) == 2 and argv[0] == "-c":
        return argv[1]
    return None


def free_python(c, moved=False):
    """An interpreter is free only when pysafe proves the script touches free
    files alone. `$` or a backtick anywhere could be shell expansion (the
    heredoc may be unquoted), so those stay own work."""
    if pysafe is None:
        return False
    src = python_source(c, moved)
    if src is None or "$" in src or "`" in src:
        return False
    return pysafe.safe(src, free_path)


def free_command(c, cwd, moved=False):
    """True when one simple command is bookkeeping."""
    for op, _fd, t in c.redirects:
        if op in ("<<", "<<-", "<<<"):
            continue
        if not free_path_word(t, cwd, op):
            return False  # writes or reads a non-free file
    if not c.argv:
        return True
    if "xargs" in c.via or c.name == "xargs":
        return False
    line = " ".join(c.argv)
    if FREE_BASH.match(line):
        return True
    if re.match(r"^((sleep|true|false|test)\b|\[\s)", line):
        return True
    if c.name in LOOP_CONTROL and len(c.argv) <= 2:
        return True  # `while :; do ...; break; done`: control flow, runs nothing
    if c.name in ("python", "python3") and c.argv[0] == c.name:
        return free_python(c, moved)
    if c.name not in FREE_FILE_CMDS:
        return False
    program, files = file_args(c)
    if c.name in ("awk",) and awk_unsafe(program):
        return False
    if c.name == "sed" and sed_unsafe(program):
        return False
    if files:
        return all(free_path_word(f, cwd) for f in files)
    if c.piped_in:
        return c.name in FREE_FILTERS
    return any(op in (">", ">>") for op, _fd, _t in c.redirects)  # `cat >> inbox <<EOF`


# Match the entire original Bash line. A parsed argv loses wrappers, assignments,
# substitutions and quoting. Never add these tools to the per-command allowlist.
DISPATCH = "~/.claude/agent-framework/tools/dispatch/"
INSTANCE = r"(?:claudeAgent|codex)(?:_[a-zA-Z0-9_-]+)?"
PM_ALLOCATE = re.compile(
    re.escape(DISPATCH) + r"allocate pm [a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127} --risk (?:small|risky)(?: --work-mode coordination)?"
    r"(?: --vendor (?:claude|codex))?(?: --instance " + INSTANCE + r")?"
    r"(?: --head [a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?)? --catalog"
)
PM_ID = r"[a-zA-Z0-9_][a-zA-Z0-9_.:%-]{0,255}"
PM_STATE = re.compile(
    re.escape("~/.claude/agent-framework/tools/pm-state ") +
    rf"(?:(?:show|pending) {PM_ID}|armed {PM_ID} {PM_ID} [a-f0-9]{{32}}"
    rf"|event {PM_ID} {PM_ID} [a-f0-9]{{32}} [a-f0-9]{{40}}"
    rf"|rotate {PM_ID} {PM_ID} {PM_ID} {PM_ID})"
)
PM_SAMPLE = re.compile(
    re.escape(DISPATCH) + r"sample (?:"
    r"handoff [a-f0-9]{32} --released --non-sensitive --scope (?:single|multi|cross_repo)"
    r" --complexity (?:routine|moderate|novel|simple|complex)"
    r" --parent-tier (?:small|normal|top) --parent-effort (?:low|medium|high)"
    r"(?: --child-thread-id [a-zA-Z0-9][a-zA-Z0-9_.:%-]{0,511})?"
    rf"(?: --task-key {PM_ID}(?: --phase (?:implement|fix|retry|review|verify|other))?)?"
    r"(?: --task-kind (?:feature|bugfix|refactor|docs|test|review|research|design|coordination|other))?"
    r"(?: --file-band (?:none|one|few|many))?"
    r"(?: --spec-clarity (?:clear|partial|unclear))?"
    r"(?: --tests (?:present|absent|unknown))?"
    r"(?: --familiarity (?:low|medium|high))?"
    r"(?: --dependencies (?:none|few|many))?"
    r"(?: --prior-attempts (?:none|one|multiple))?"
    r"(?: --sensitivity (?:ordinary|elevated))?"
    r"(?: --reasoning (?:low|medium|high))?"
    r"(?: --verification (?:none|manual|automated|both))?"
    r"|skip [a-f0-9]{32} (?:sensitive|abandoned|unavailable)"
    r"|outcome [a-f0-9]{32} (?:first_pass|rework|failed)(?: --tokens [0-9]{1,19})?) --pm-only"
)
JSON_PIPE = re.compile(r"(?:echo|printf '%s\\n') '([^'\\\r\n]+)' \| (.+)")


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def valid_pm_catalog(data):
    # The allocator still checks pool membership and selects an eligible seat.
    return all(
        re.fullmatch(INSTANCE, name) and isinstance(tiers, dict)
        and set(tiers) <= {"small", "normal", "top"}
        and all(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", model)
                for model in tiers.values())
        for name, tiers in data.items()
    )


def pm_bookkeeping(command):
    if command in ("~/.claude/bin/claude-inflight", "~/.claude/agent-framework/tools/pm-health"):
        return True
    if re.fullmatch(re.escape(DISPATCH) + r"allocate release [a-f0-9]{32}", command):
        return True
    if PM_SAMPLE.fullmatch(command) or PM_STATE.fullmatch(command):
        return True
    match = JSON_PIPE.fullmatch(command)
    if not match:
        return False
    raw, target = match.groups()
    try:
        data = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    return bool(PM_ALLOCATE.fullmatch(target)) and valid_pm_catalog(data)


def free_bash(command, cwd=None, *, allow_pm=False):
    """True when every simple command in the line is bookkeeping. The cwd
    never makes a command free; it only resolves relative paths. A `coproc`
    word in any spelling is own work, before any parse (#77)."""
    if shellparse is None or shellparse.mentions_coproc(command):
        return False
    cwd = cwd or "/"
    try:
        cmds = shellparse.all_commands(command)
    except Exception:  # unparsable or a parser crash: not free
        return False
    if allow_pm and pm_bookkeeping(command):
        return True
    moved = False  # a cd or an assignment earlier in the line
    for c in cmds:
        if c.argv and c.name == "cd":
            cwd = shellparse.resolve(c.argv[1] if len(c.argv) > 1 else "~", cwd)
            moved = True
            continue
        if c.assigns or (c.argv and c.name in ("pushd", "popd")):
            moved = True
        if not free_command(c, cwd, moved):
            return False
    return True


def _brief(d, keys):
    if isinstance(d, dict):
        for k in keys:
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                return v
    return None


def briefs(tool, inp):
    """One brief (str, or None when the key is absent) per thread the tool launches."""
    if tool.endswith("create_threads"):
        threads = inp.get("threads")
        if isinstance(threads, list) and threads:
            return [_brief(t, THREAD_BRIEF_KEYS) for t in threads]
        return [None]
    return [_brief(inp, BRIEF_KEYS.get(tool, ("task",)))]


def top_level_child(tool, inp):
    if not isinstance(tool, str) or not TOP_LEVEL_T3.fullmatch(tool) or not isinstance(inp, dict):
        return False
    scheduled = tool.endswith("schedule_task")
    if scheduled:
        # Omitted binding defaults to this thread locally. A project override
        # can create a new thread. Updates can retain an unknown old binding.
        binding = inp.get("bindToCurrentThread")
        if binding is True:
            return False
        if binding is None and not any(inp.get(k) for k in (
                "projectId", "environmentId", "scheduledTaskId")):
            return False
    batch = tool.endswith("create_threads")
    threads = inp.get("threads") if batch else [inp]
    if not isinstance(threads, list):
        return False
    for thread in threads:
        title = _brief(thread, ("title",)) or ""
        if title.lstrip().startswith(CHILD_MARKER):
            return True
        if isinstance(thread, dict) and any(
                line.strip() == CHILD_MARKER
                for key in THREAD_BRIEF_KEYS
                if isinstance(value := thread.get(key), str)
                for line in value.splitlines()):
            return True
        # A paused update can store a marked prompt for a later ID-only
        # resume. Only skip legacy guessing after checking supplied markers.
        if scheduled and inp.get("enabled") is False:
            continue
        if ROLE_TITLE.match(title.replace("`", "").replace("**", "")):
            return True
        keys = THREAD_BRIEF_KEYS if batch else ("prompt",) if scheduled else ("message",)
        brief = _brief(thread, keys) or ""
        for line in brief.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if ROLE_BRIEF.match(line.replace("`", "").replace("**", "")):
                return True
            break
    return False


def tag_is_write(args):
    """args after `tag`. Listing (no name, or any list flag) is a read."""
    flags = set()
    for a in args:
        if a == "--":
            break
        if a.startswith("--"):
            flags.add(a.split("=", 1)[0])
        elif a.startswith("-") and len(a) > 1:
            flags.update("-" + ch for ch in a[1:] if ch.isalpha())
    if flags & TAG_LIST_LONG or "-l" in flags or "-n" in flags:
        return False
    if flags & TAG_WRITE_LONG or flags & {"-d", "-a", "-s", "-f", "-m", "-F", "-u"}:
        return True
    return bool(shellparse.positional(args, TAG_VALUE_FLAGS))


def gql_kind(args):
    """gh api graphql: only a mutation writes. A query we cannot read is unknown -> write."""
    if any(a == "--input" or a.startswith("--input=") for a in args):
        return "gh-write"
    queries, i = [], 0
    while i < len(args):
        a, val = args[i], None
        if a in GQL_FIELD_FLAGS and i + 1 < len(args):
            val, i = args[i + 1], i + 1
        elif a.startswith("--field=") or a.startswith("--raw-field="):
            val = a.split("=", 1)[1]
        if val is not None and val.startswith("query="):
            queries.append(val[len("query="):])
        i += 1
    for q in queries:
        if q.startswith("@"):
            return "gh-write"
        q = re.sub(r"#[^\n]*", "", q)
        if GRAPHQL_MUTATION.search(q):
            return "gh-merge" if GRAPHQL_MERGE.search(q) else "gh-write"
    return None


def gh_kind(argv):
    """'gh-merge' | 'gh-write' | None for one `gh` command."""
    args = argv[1:]
    pos = shellparse.positional(args, GH_VALUE_FLAGS)
    if len(pos) >= 2 and pos[0] == "pr" and pos[1] == "merge":
        return "gh-merge"
    if len(pos) >= 2 and pos[1] in GH_WRITE_SUB.get(pos[0], ()):
        return "gh-write"
    if pos and pos[0] == "api":
        method = (shellparse.opt(args, "-X", "--method") or "").upper()
        text = " ".join(args)
        body = any(a in GH_BODY_FLAGS or a.startswith(("--field=", "--raw-field=", "--input=")) for a in args)
        if len(pos) > 1 and (pos[1].strip("/") == "graphql" or pos[1].split("?")[0].endswith("api.github.com/graphql")):
            return gql_kind(args)
        if method in GH_WRITE_METHODS or (body and not method):
            return "gh-merge" if GH_MERGE_ROUTE.search(text) else "gh-write"
    return None


def direct_work(tool, inp, cwd=None):
    """[(kind, what)] of the work a director should have delegated to a PM."""
    inp = inp if isinstance(inp, dict) else {}
    found = []
    if tool in ("Agent", "Task"):
        found.append(("agent", str(inp.get("subagent_type") or "general-purpose (default)")))
    elif PM_LAUNCH_T3.match(tool):
        for b in briefs(tool, inp):
            if b is None:
                found.append(("non-pm-launch", "(no brief key)"))
            elif not PM_BRIEF.match(b):
                found.append(("non-pm-launch", b[:200]))
    cmd = inp.get("command")
    if isinstance(cmd, str) and shellparse is not None and shellparse.mentions_coproc(cmd):
        found.append(("coproc", cmd[:200]))  # #77: a coprocess is not modelled, nor parsed
    elif isinstance(cmd, str) and shellparse is not None:
        try:
            cmds, _ = shellparse.all_commands_partial(cmd)  # keeps commands parsed before a bad `echo … | sh`
        except Exception:
            cmds = []
        for c in cmds:
            if not c.argv:
                continue
            kind = None
            if c.name == "gh":
                kind = gh_kind(c.argv)
            elif c.name == "git":
                pos = shellparse.positional(c.argv[1:], GIT_VALUE_FLAGS)
                kind = "git-write" if pos and pos[0] in GIT_WRITE_SUB else None
                if kind and pos[0] == "tag":
                    rest = c.argv[1:]
                    kind = "git-write" if tag_is_write(rest[rest.index("tag") + 1:]) else None
            elif c.name in ("kubectl", "curl", "wget"):
                kind = "curl" if c.name == "wget" else c.name
            if kind:
                found.append((kind, " ".join(c.argv)[:200]))
    seen, out = set(), []
    for item in found:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def pm_only_date_reached(cfg, data):
    """No default: without `pm_only_enforce_from` the check only observes. A
    malformed date warns. Records stay `enforced: false` either way."""
    raw = cfg.get("pm_only_enforce_from")
    if not raw:
        return False
    try:
        return datetime.date.today() >= datetime.date.fromisoformat(str(raw))
    except ValueError:
        log(data, "config-warning", key="pm_only_enforce_from", value=str(raw)[:40],
            effect="observe (malformed date)")
        return False


def log_direct_work(data, cfg, tool, inp):
    hits = direct_work(tool, inp, data.get("cwd"))
    if not hits:
        return
    reached = pm_only_date_reached(cfg, data)
    for kind, what in hits:
        log(data, "director-direct-work", kind=kind, tool=tool, what=what,
            enforced=False, date_reached=reached)


def classify(tool, inp, cwd=None):
    """'delegate' | 'free' | 'own'."""
    inp = inp if isinstance(inp, dict) else {}
    if tool in DELEGATE_TOOLS or DELEGATE_T3.match(tool):
        return "delegate"
    if tool.startswith("mcp__t3-code__"):
        return "own" if OWN_T3.match(tool) else "free"
    if (tool in FREE_TOOLS and not isinstance(inp.get("command"), str)) or FREE_MCP.match(tool):
        return "free"
    if tool == "Artifact":
        return "free" if inp.get("action") in ("read", "list", "open", "quickstart") else "own"
    if tool in FILE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
        return "free" if free_path(path) else "own"
    if isinstance(inp.get("command"), str):  # Bash, Monitor, PowerShell, any shell runner
        allow_pm = (tool == "Bash" and set(inp) <= {"command", "description", "timeout", "run_in_background"}
                    and inp.get("run_in_background", False) is False
                    and isinstance(inp.get("description", ""), str) and type(inp.get("timeout", 0)) is int)
        return "free" if free_bash(inp["command"], cwd, allow_pm=allow_pm) else "own"
    return "own"


# ---------------------------------------------------------------- events


def typed_by_user(data, prompt):
    return not RELAYED.search(prompt) and data.get("source") not in INJECTED


def on_prompt(data, cfg):
    sid = data.get("session_id")
    prompt = data.get("prompt") or ""
    user = typed_by_user(data, prompt)
    if START.search(prompt) and user:
        with locked():
            start_director(sid, "prompt")
        log(data, "director-start", how="prompt")
    elif MENTION_START.search(prompt):
        log(data, "director-start-refused", why="not the user's own prompt line")
    if HANDS_ON.search(prompt) and user:
        with locked():
            st = load_state(sid)
            if st is None:
                return
            st["hands_on"] = int(cfg.get("hands_on_calls", 15))
            save_state(sid, st)
        log(data, "hands-on", calls=st["hands_on"])
    elif MENTION_HANDS_ON.search(prompt):
        log(data, "hands-on-refused", why="not typed by the user")


def failed(response):
    """True when a PostToolUse tool_response still reports an error."""
    if isinstance(response, dict):
        if response.get("is_error") or response.get("isError") or response.get("error"):
            return True
        status = str(response.get("status") or "").lower()
        return status in ("error", "failed", "failure")
    if isinstance(response, str):
        return response.lstrip().startswith(("Error", "<tool_use_error>"))
    return False


def on_post(data, cfg):
    """A delegation that succeeded resets the own-work counter."""
    sid = data.get("session_id")
    tool = data.get("tool_name") or ""
    if classify(tool, data.get("tool_input") or {}) != "delegate" or failed(data.get("tool_response")):
        return
    with locked():
        st = load_state(sid)
        if st is not None and st.get("own"):
            st["own"] = 0
            save_state(sid, st)


MISSING_PARSER_MSG = (
    "director-guard: hooks/lib/shellparse.py failed to import, so shell commands cannot be "
    "classified. Reinstall the hooks (./install.sh) so hooks/lib sits next to this file, then retry."
)


def on_tool(data, cfg):
    sid = data.get("session_id")
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    if tool == "Skill" and isinstance(inp, dict) and str(inp.get("skill", "")).split(":")[-1] in DIRECTOR_SKILLS:
        with locked():
            start_director(sid, "skill")
        log(data, "director-start", how="skill")
        return None
    if not os.path.exists(marker_path(sid)):
        return None
    if shellparse is None and isinstance(inp, dict) and isinstance(inp.get("command"), str):
        return MISSING_PARSER_MSG  # a command cannot be classified without the parser
    try:
        log_direct_work(data, cfg, tool, inp)
    except Exception:  # observe only: never affects the call
        pass
    kind = classify(tool, inp, data.get("cwd"))
    if kind in ("free", "delegate"):  # a delegation resets on PostToolUse
        return None
    enforced = enforcing(cfg, data=data)
    with locked():
        st = load_state(sid)
        if st is None:
            return None
        return count_own(data, cfg, st, sid, tool, inp, enforced)


def count_own(data, cfg, st, sid, tool, inp, enforced):
    budget = int(cfg.get("budget", 3))
    if st.get("hands_on", 0) > 0:
        st["hands_on"] -= 1
        save_state(sid, st)
        log(data, "hands-on-call", tool=tool, left=st["hands_on"])
        return None
    if st.get("own", 0) < budget:
        st["own"] = st.get("own", 0) + 1
        save_state(sid, st)
        return None
    what = (inp.get("command") or inp.get("file_path") or "") if isinstance(inp, dict) else ""
    if enforced:
        log(data, "would-deny", tool=tool, what=str(what)[:300], enforced=True)
        return DENY_MSG.format(n=int(cfg.get("hands_on_calls", 15)))
    st["own"] = st.get("own", 0) + 1
    save_state(sid, st)
    log(data, "would-deny", tool=tool, what=str(what)[:300], own=st["own"], enforced=False)
    return None


def deadline_deny(data, why="deadline"):
    """Out of time: deny a PreToolUse call, or a call whose event is unknown
    (stdin never arrived); other events only log."""
    if data.get("hook_event_name") not in (None, "PreToolUse"):
        return None
    return deadline.deny_pretooluse("director-guard")(data, why)


NO_DEADLINE = "director-guard: guard deadline unavailable; command denied to fail closed. Reinstall the agent-framework hooks."


def run(data):
    """The deny reason for one hook call, or None."""
    if not isinstance(data, dict) or not data.get("session_id"):
        return None
    cfg = load_config()
    if cfg.get("enabled") is False:
        return None
    event = data.get("hook_event_name")
    if event == "PreToolUse" and top_level_child(data.get("tool_name") or "", data.get("tool_input")):
        enforced = enforcing(cfg, data=data)
        log(data, "top-level-child", enforced=enforced)
        if enforced:
            return "director-guard: Use T3 delegate_task for nested PMs and workers, including rotations."
    if data.get("agent_id"):
        return None
    if event == "UserPromptSubmit":
        on_prompt(data, cfg)
        return None
    if event == "PostToolUse":
        on_post(data, cfg)
        return None
    if event != "PreToolUse":
        return None
    return on_tool(data, cfg)


def main():
    # Only PreToolUse runs under the deadline: the other events are state-only
    # bookkeeping (the /direct marker), which a kill would lose.
    try:
        deadline.start("director-guard", OBSERVE_LOG, deadline_deny, events={"PreToolUse"})
        no_deadline = False
    except Exception:  # no helper, or it failed: a PreToolUse call is denied
        no_deadline = True
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = None
    if no_deadline and (not isinstance(data, dict) or data.get("hook_event_name") in (None, "PreToolUse")):
        reason = NO_DEADLINE
    else:
        try:
            reason = run(data)
        except Exception:
            return
    if reason:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}) + "\n")


if __name__ == "__main__":
    main()
