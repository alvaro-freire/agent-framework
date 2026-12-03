#!/usr/bin/env python3
"""Director guard: a director session delegates instead of doing the work.

Register on UserPromptSubmit and on PreToolUse with matcher "*".

A session becomes a director when the user types /direct or /resume-project
(UserPromptSubmit) or the model calls the Skill tool with one of them
(PreToolUse). The marker is ~/.claude/state/director/<session_id>.json
(AGENT_FRAMEWORK_STATE overrides ~/.claude/state).

Only the main thread is checked: hook input that carries `agent_id` (present
only inside a subagent) is skipped. Children started through T3
`delegate_task` are separate sessions with no marker.

Every tool call in a director session is one of three kinds:

    delegate  Agent/Task, SendMessage, T3 delegate_task / thread send/launch /
              create_threads. Free, and resets the own-work counter.
    free      bookkeeping: gh pr|issue|run view/list/checks/status, gh search,
              git status/log/branch/fetch, ls, wc, date; Read/Write/Edit under
              ~/.claude/{inbox,spend,state,research,reports} or a project memory
              dir; Slack and Artifact reads; other T3 tools except preview/device;
              ToolSearch, Skill, TodoWrite, AskUserQuestion, waits.
    own work  everything else (repo Read/Grep/Edit, kubectl, gh pr diff/merge,
              preview tools, ...).

The budget is `budget` own-work calls since the last delegation (default 3).
The next one would be denied with a pointer to delegate. Typing /hands-on
grants `hands_on_calls` (default 15) more, logged.

Rollout: until `guards.director_guard.enforce_from` (a date in
~/.claude/agent-framework.local.json) it only logs would-deny events to
~/.claude/hook-observe.jsonl. Fails open: any error allows the call.
"""

import datetime
import json
import os
import re
import shlex
import sys
import time

HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
CONFIG = os.environ.get("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
STATE = os.path.join(os.environ.get("AGENT_FRAMEWORK_STATE", os.path.join(CLAUDE, "state")), "director")
OBSERVE_LOG = os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))
DEFAULT_ENFORCE_FROM = "2026-12-06"
DIRECTOR_SKILLS = {"direct", "resume-project"}
MARKER_MAX_AGE = 7 * 86400

START = re.compile(
    r"(^|\n)\s*/(direct|resume-project)\b|<command-name>/?(direct|resume-project)</command-name>"
)
HANDS_ON = re.compile(r"(^|\n)\s*/hands-on\b|<command-name>/?hands-on</command-name>")
INJECTED = {"system", "loop_wakeup", "schedule_wakeup", "poll_event"}
RELAYED = re.compile(r"^\s*\[T3 Code: the agent", re.I)

DELEGATE_TOOLS = {"Agent", "Task", "SendMessage"}
DELEGATE_T3 = re.compile(r"^mcp__t3-code__(delegate_task|t3_thread_send|t3_thread_launch|create_threads)$")
OWN_T3 = re.compile(r"^mcp__t3-code__(preview_|device_)")
FREE_TOOLS = {
    "ToolSearch", "Skill", "TodoWrite", "AskUserQuestion", "ListAgents", "TaskOutput",
    "TaskStop", "Monitor", "ScheduleWakeup", "CronCreate", "CronList", "CronDelete",
    "EnterPlanMode", "ExitPlanMode", "ArtifactComments",
}
FREE_MCP = re.compile(
    r"^mcp__.*[Ss]lack.*__slack_(read|search|send|schedule|add_reaction|get)"
)
FILE_TOOLS = {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep"}
FREE_DIRS = [os.path.join(CLAUDE, d) for d in ("inbox", "spend", "state", "research", "reports")]
# The session's own scratchpad and background-task output: briefs, worker reports.
SCRATCH_DIR = re.compile(r"^/(private/)?tmp/claude-\d+/[^/]+/[^/]+/(scratchpad|tasks)(/|$)")
MEMORY_DIR = re.compile(re.escape(os.path.join(CLAUDE, "projects")) + r"/[^/]+/memory(/|$)")
FREE_BASH = re.compile(
    r"^(gh (pr|issue|run) (view|list|checks|status)\b"
    r"|gh search\b"
    r"|git (-C \S+ )?(status|log|branch|fetch|worktree list)\b"
    r"|(ls|wc|date|pwd|echo|printf|true|sleep|mkdir -p)\b"
    r"|grep -n '\^## '"
    r"|(~|\$HOME|" + re.escape(HOME) + r")/\.claude/bin/\S+"
    r")"
)
FREE_READ_CMDS = {
    "cat", "head", "tail", "sed", "grep", "awk", "jq", "tee", "cp", "mv", "rm", "sort",
    "uniq", "cut", "tr", "column", "wc", "nl",
}

DENY_MSG = (
    "Director: put this in a worker brief (small tier for live checks) instead of "
    "doing it here. Free: gh view/checks, inbox, memory, research files. "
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


def enforcing(cfg, today=None):
    today = today or datetime.date.today()
    try:
        return today >= datetime.date.fromisoformat(str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM))
    except ValueError:
        return False  # not a Never-tier rule: an unreadable date keeps observing


def marker_path(session_id):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(session_id))
    return os.path.join(STATE, safe + ".json")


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
    tmp = path + ".%d.tmp" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, path)


def prune_markers(now=None):
    now = now or time.time()
    try:
        for name in os.listdir(STATE):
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


HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
KEYWORD = re.compile(r"^(do|then|else|elif|if|while|until|!|\{|\})\s+")
STRUCTURAL = re.compile(r"^(done|fi|else|\{|\}|for\s+\w+\s+in\b.*|\w+=\S*)$")
REDIRECT = re.compile(r"(?:\d|&)?>>?\s*(&\d|\S+)")


def strip_heredocs(command):
    """Drop heredoc bodies: they are the data a free command writes."""
    out, end = [], None
    for line in command.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        m = HEREDOC.search(line)
        if m:
            end = m.group(2)
    return "\n".join(out)


def bash_segments(command):
    """(simple command, piped_into) pairs of a shell line, split on ; && || | and newlines."""
    out, piped = [], False
    for part in re.split(r"(\|\||&&|[;|\n])", command):
        if part in ("||", "&&", ";", "\n"):
            piped = False
        elif part == "|":
            piped = True
        elif part.strip():
            out.append((part.strip(), piped))
            piped = False
    return out


def free_path_word(word, cwd):
    if word in ("/dev/null", "/dev/stdout", "/dev/stderr") or word.startswith("&"):
        return True
    return free_path(os.path.join(cwd, os.path.expanduser(word)))


def free_bash(command, cwd=None, depth=0):
    """True when every simple command in the line is bookkeeping."""
    if depth > 3:
        return False
    cwd = cwd or "/"
    command = strip_heredocs(command)
    for inner in re.findall(r"\$\(([^()]*)\)", command):
        if not free_bash(inner, cwd, depth + 1):
            return False
    command = re.sub(r"\$\([^()]*\)", "SUBST", command)
    if "`" in command or "$(" in command:
        return False
    shell_vars = {"HOME": HOME}
    for seg, piped in bash_segments(command):
        while KEYWORD.match(seg):
            seg = KEYWORD.sub("", seg, count=1)
        seg = re.sub(
            r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?",
            lambda m: shell_vars.get(m.group(1), m.group(0)), seg,
        )
        if seg.startswith("export "):
            seg = seg[len("export "):]
        while True:  # leading VAR=value assignments
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=('[^']*'|\"[^\"]*\"|\S*)\s*", seg)
            if not m:
                break
            shell_vars[m.group(1)] = m.group(2).strip("'\"")
            seg = seg[m.end():]
        if not seg or STRUCTURAL.match(seg) or re.match(r"^\[\[?\s", seg):
            continue
        targets = REDIRECT.findall(seg)
        if any(not free_path_word(t, cwd) for t in targets):
            return False
        seg = REDIRECT.sub("", seg)
        seg = re.sub(r"<<-?\s*(['\"]?)\w+\1|<<<\s*\S+", "", seg).strip()
        if re.match(r"^cd(\s|$)", seg):
            cwd = os.path.join(cwd, os.path.expanduser(seg[2:].strip() or "~"))
            continue
        if not seg or FREE_BASH.match(seg):
            continue
        if free_path(cwd) and not re.match(r"^(git|gh|kubectl|gcloud|curl|terraform|helm)\b", seg):
            continue  # editing files inside ~/.claude/inbox, memory, research
        try:
            words = shlex.split(seg)
        except ValueError:
            return False
        if words and os.path.basename(words[0]) in FREE_READ_CMDS:
            args = [w for w in words[1:] if not w.startswith("-")]
            paths = [w for w in args if "/" in w or w.startswith("~")]
            if not piped:  # first command: bare words may be files (`grep x app.py`)
                paths += [w for w in args[1:] if "." in w and w not in paths]
            if paths and all(free_path_word(w, cwd) for w in paths):
                continue
            if piped and not paths:
                continue  # a filter on the output of a free command
            if not args and targets:
                continue  # `cat >> ~/.claude/inbox/x.md <<EOF`
        return False
    return True


def classify(tool, inp, cwd=None):
    """'delegate' | 'free' | 'own'."""
    inp = inp if isinstance(inp, dict) else {}
    if tool in DELEGATE_TOOLS or DELEGATE_T3.match(tool):
        return "delegate"
    if tool.startswith("mcp__t3-code__"):
        return "own" if OWN_T3.match(tool) else "free"
    if tool in FREE_TOOLS or FREE_MCP.match(tool):
        return "free"
    if tool == "Artifact":
        return "free" if inp.get("action") in ("read", "list", "open", "quickstart") else "own"
    if tool in FILE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
        return "free" if free_path(path) else "own"
    if tool == "Bash":
        return "free" if free_bash(inp.get("command") or "", cwd) else "own"
    return "own"


# ---------------------------------------------------------------- events


def on_prompt(data, cfg):
    sid = data.get("session_id")
    prompt = data.get("prompt") or ""
    if START.search(prompt):
        start_director(sid, "prompt")
        log(data, "director-start", how="prompt")
    if HANDS_ON.search(prompt):
        if RELAYED.search(prompt) or data.get("source") in INJECTED:
            log(data, "hands-on-refused", why="not typed by the user")
            return
        st = load_state(sid)
        if st is None:
            return
        st["hands_on"] = int(cfg.get("hands_on_calls", 15))
        save_state(sid, st)
        log(data, "hands-on", calls=st["hands_on"])


def on_tool(data, cfg):
    sid = data.get("session_id")
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    if tool == "Skill" and isinstance(inp, dict) and str(inp.get("skill", "")).split(":")[-1] in DIRECTOR_SKILLS:
        start_director(sid, "skill")
        log(data, "director-start", how="skill")
        return None
    st = load_state(sid)
    if st is None:
        return None
    kind = classify(tool, inp, data.get("cwd"))
    if kind == "free":
        return None
    if kind == "delegate":
        if st.get("own"):
            st["own"] = 0
            save_state(sid, st)
        return None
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
    if enforcing(cfg):
        log(data, "would-deny", tool=tool, what=str(what)[:300], enforced=True)
        return DENY_MSG.format(n=int(cfg.get("hands_on_calls", 15)))
    st["own"] = st.get("own", 0) + 1
    save_state(sid, st)
    log(data, "would-deny", tool=tool, what=str(what)[:300], own=st["own"], enforced=False)
    return None


def main():
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict) or data.get("agent_id") or not data.get("session_id"):
            return
        cfg = load_config()
        if cfg.get("enabled") is False:
            return
        event = data.get("hook_event_name")
        if event == "UserPromptSubmit":
            on_prompt(data, cfg)
            return
        if event != "PreToolUse":
            return
        reason = on_tool(data, cfg)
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
