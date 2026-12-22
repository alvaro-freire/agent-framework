#!/usr/bin/env python3
"""Context and subscription-headroom signals for Claude Code sessions.

One hook, registered on several events. It never blocks anything: it only adds
context for the model, keeps a small state directory and appends to the inbox.

    UserPromptSubmit, PostToolUse
        Reads the last main-thread `usage` from `transcript_path` (hook input
        carries no token count) and, past the limit, tells the model once to
        refresh its handoff on disk and keep working (auto-compaction handles
        the context; the session never stops for it). Directors (a marker file per session, written
        by the director guard) get a lower limit than everyone else. It repeats
        every `context_repeat_k` above the limit (each repeat means "refresh the
        handoff"), and re-arms when the context
        drops below the band it last announced (after a compaction). Only usage
        after the latest compact boundary counts. Skipped inside subagents,
        whose hook input carries the parent's transcript.
    UserPromptSubmit in a director's main session
        When an automated wake (another agent, a watched PR, a background task, a
        schedule) started the turn, reminds the director to write to the person
        only for a result, a problem or a decision. A prompt it does not
        recognise counts as typed by the person and adds nothing.
    SessionStart with source "compact" (main session only)
        Tells the model the context was compacted and to re-read its handoff
        block or report file before the next step. Other sources add nothing.
    SessionStart, UserPromptSubmit, PostToolUse, SubagentStart
        Marks this session (or subagent) as a live Claude run in
        ~/.claude/state/claude-inflight/. `claude-inflight` counts them.
    Stop, SubagentStop, SessionEnd
        Removes the mark.
    StopFailure (the turn ended on an API error; output is ignored)
        Removes the mark and, for a usage-limit error, appends one line under
        "## Limits hit" in today's inbox, so the person sees it without a question.

CLI: `limits.py --inflight [--list]` prints the live count and exits 1 when it
is at or over the cap.

Settings (all optional) live under "limits" in ~/.claude/agent-framework.local.json
(override the path with AGENT_FRAMEWORK_CONFIG). CLAUDE_HOME overrides ~/.claude.
Fails open: any error is swallowed and the hook prints nothing.
"""

import fcntl
import json
import os
import re
import sys
import time

DEFAULTS = {
    "context_k": {"director": 150, "default": 200},
    "context_repeat_k": 50,
    "inflight_max": 6,
    "inflight_stale_min": 30,
    "limit_errors": ["rate_limit", "billing_error"],
    "director_marker_dir": "state/director",
}
TAIL_BYTES = (256 << 10, 4 << 20)  # read this much of the transcript's end, then more
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")


def home():
    return os.environ.get("CLAUDE_HOME") or os.path.expanduser("~/.claude")


def settings():
    path = os.environ.get("AGENT_FRAMEWORK_CONFIG") or os.path.join(
        home(), "agent-framework.local.json"
    )
    cfg = dict(DEFAULTS)
    try:
        with open(path) as f:
            local = json.load(f).get("limits") or {}
        if isinstance(local, dict):
            cfg.update(local)
    except (OSError, ValueError, AttributeError):
        pass
    return cfg


def safe(s):
    return SAFE_ID.sub("_", str(s))[:120]


# ---------------------------------------------------------------- context


def context_tokens(transcript_path):
    """Tokens the next request re-sends: the last main-thread response's
    input + cache_read + cache_creation + output, as Claude Code counts it.
    Only usage after the latest compact boundary counts; None if there is none."""
    if not transcript_path:
        return None
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None
    for want in TAIL_BYTES:
        with open(transcript_path, "rb") as f:
            f.seek(max(0, size - want))
            lines = f.read().splitlines()
        if size > want:
            lines = lines[1:]  # first line is probably cut
        for raw in reversed(lines):
            if b'"compact_boundary"' in raw:
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("subtype") == "compact_boundary" and not d.get("isSidechain"):
                    return None  # compacted, no new usage yet: size unknown
                continue
            if b'"assistant"' not in raw or b'"usage"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") != "assistant" or d.get("isSidechain"):
                continue
            msg = d.get("message") or {}
            u = msg.get("usage") or {}
            total = sum(
                int(u.get(k) or 0)
                for k in (
                    "input_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                    "output_tokens",
                )
            )
            if total > 0:
                return total
        if size <= want:
            break
    return None


def is_director(cfg, session_id):
    d = cfg["director_marker_dir"]
    d = d if os.path.isabs(d) else os.path.join(home(), d)
    return os.path.exists(os.path.join(d, safe(session_id)))


def context_note(data, cfg):
    """additionalContext to add, or None."""
    sid = data.get("session_id")
    if not sid or data.get("agent_id"):
        return None
    tokens = context_tokens(data.get("transcript_path"))
    if not tokens:
        return None
    director = is_director(cfg, sid)
    limits = cfg["context_k"] if isinstance(cfg["context_k"], dict) else {}
    limit = int(limits.get("director" if director else "default") or 0) or (
        150 if director else 200
    )
    k = tokens // 1000
    mark = os.path.join(home(), "state", "context", safe(sid))
    try:
        with open(mark) as f:
            done = int(f.read().strip() or 0)
    except (OSError, ValueError):
        done = 0
    if done and k < done:
        # Context fell below the band already announced (a compaction keeps the
        # session id): re-arm, so the next climb past the limit warns again.
        try:
            os.remove(mark)
        except OSError:
            pass
        done = 0
    if k < limit:
        return None
    step = max(1, int(cfg["context_repeat_k"] or 0) or 10**6)
    band = limit + ((k - limit) // step) * step  # 150, 200, 250… for a 150 limit
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    if done >= band:
        return None
    with open(mark, "w") as f:
        f.write(str(band))
    if director:
        return (
            "Context %dk, past the director limit of %dk: write or refresh your handoff "
            "block (the End of day block) on disk now, then keep working. "
            "Auto-compaction summarises the context when it is needed." % (k, limit)
        )
    return (
        "Context %dk, past the %dk limit: write or refresh your state and next steps "
        "in your report or handoff file on disk now, then keep working. "
        "Auto-compaction summarises the context when it is needed." % (k, limit)
    )


# How automated wakes open. T3 Code sends them as ordinary prompts, so the text is
# the only signal the hook gets. Each pattern runs into words only a machine writes, so a
# typed "Pull request #12 (link) is red, why?" does not match. Anything else is treated
# as the person typing. A wake pasted whole, with a question under it, still matches.
WAKE = re.compile(
    r"\s*(?:"
    r"\[T3 Code: (?:(?:the agent in T3 thread|scheduled task) \""
    r"|this message came through T3 Code's tools, not from the user)"
    r"|Update on pull request #\d+ \(https://[^\s)]+\), which T3 Code is watching"
    r"|Pull request #\d+ \(https://[^\s)]+\) was (?:merged into \S+ by \S+ as "
    r"[0-9a-f]+|closed without merging), so T3 Code stopped watching"
    r"|T3 Code stopped watching pull request #\d+ \(https://[^\s)]+\) because"
    r"|Delegated tasks? node:delegated-task:"
    r"|<task-notification>\s*<task-id>"
    r"|\[merge-watch\] PR https://"
    r")"
)
WAKE_NOTE = (
    "An automated event started this turn, not the person. Do the work it needs. "
    "Write to the person only for a finished result (merged, live, or something they "
    "asked for), a problem they would want to know about (such as a failed production "
    "deploy), or a decision only they can make and have not been asked yet. Routine "
    "checks, reviews, launches, rotations, queues, "
    "restarted watchers and messages between agents are not news: save what matters in "
    "your handoff and finish with exactly `No news.`, with no text before it. If the "
    "person writes during this turn or still waits for an answer from you, answer them "
    "normally."
)


def wake_note(data, cfg):
    """additionalContext when an automated wake starts a director's turn, or None."""
    sid = data.get("session_id")
    if not sid or data.get("agent_id") or not is_director(cfg, sid):
        return None
    return WAKE_NOTE if WAKE.match(str(data.get("prompt") or "")) else None


def compact_note(data):
    """additionalContext after a compaction of a main session, or None."""
    if data.get("source") != "compact" or data.get("agent_id"):
        return None
    return (
        "Context was compacted: re-read your handoff block (director) or your "
        "report or handoff file before your next step."
    )


# ---------------------------------------------------------------- in flight


def inflight_dir():
    return os.path.join(home(), "state", "claude-inflight")


def run_name(data):
    sid = safe(data.get("session_id") or "")
    if not sid:
        return None
    aid = data.get("agent_id")
    return sid + ("--" + safe(aid) if aid else "")


def mark_live(data):
    name = run_name(data)
    if not name:
        return
    d = inflight_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name)
    if not os.path.exists(path):
        info = {
            "session_id": data.get("session_id"),
            "agent_id": data.get("agent_id"),
            "agent_type": data.get("agent_type"),
            "cwd": data.get("cwd"),
            "since": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with open(path, "w") as f:
            json.dump(info, f)
    else:
        os.utime(path, None)


def mark_done(data):
    name = run_name(data)
    if not name:
        return
    try:
        os.remove(os.path.join(inflight_dir(), name))
    except OSError:
        pass


def live_runs(cfg, now=None):
    """[(name, info)] for runs touched within inflight_stale_min, directors excluded."""
    now = now or time.time()
    stale = float(cfg["inflight_stale_min"]) * 60
    out = []
    try:
        names = sorted(os.listdir(inflight_dir()))
    except OSError:
        return out
    for name in names:
        path = os.path.join(inflight_dir(), name)
        try:
            if now - os.path.getmtime(path) > stale:
                os.remove(path)
                continue
            with open(path) as f:
                info = json.load(f)
        except (OSError, ValueError):
            continue
        sid = info.get("session_id") or name.split("--")[0]
        if not info.get("agent_id") and is_director(cfg, sid):
            continue
        out.append((name, info))
    return out


def inflight_cli(argv):
    cfg = settings()
    runs = live_runs(cfg)
    cap = int(cfg["inflight_max"])
    subs = sum(1 for _, i in runs if i.get("agent_id"))
    line = "claude-inflight: %d live Claude runs (%d sessions, %d subagents; directors not counted), cap %d" % (
        len(runs), len(runs) - subs, subs, cap
    )
    full = len(runs) >= cap
    print(line + (": FULL, send new well-defined work to Composer or Codex" if full else ""))
    if "--list" in argv:
        for name, i in runs:
            print("  %s  %s  %s  since %s" % (
                name[:40], i.get("agent_type") or "session",
                os.path.basename(i.get("cwd") or ""), i.get("since", "?")))
    return 1 if full else 0


# ---------------------------------------------------------------- limits hit


def inbox_limit_line(data, cfg, now=None):
    err = str(data.get("error") or "unknown")
    if err not in (cfg["limit_errors"] or []):
        return None
    now = now or time.localtime()
    msg = " ".join(str(data.get("last_assistant_message") or "").split())[:140]
    line = "- %s `%s` · %s · session %s%s" % (
        time.strftime("%H:%M", now),
        err,
        os.path.basename((data.get("cwd") or "").rstrip("/")) or "?",
        str(data.get("session_id") or "?")[:8],
        (" · " + msg) if msg else "",
    )
    path = os.path.join(home(), "inbox", time.strftime("%Y-%m-%d", now) + ".md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        lines = f.read().split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        try:
            start = lines.index("## Limits hit")
        except ValueError:
            if lines and lines[-1].strip():
                lines.append("")
            lines += ["## Limits hit", "", line]
        else:
            end = start + 1
            while end < len(lines) and not lines[end].startswith("## "):
                end += 1
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            lines.insert(end, line)
        f.seek(0)
        f.truncate()
        f.write("\n".join(lines) + "\n")
    return line


# ---------------------------------------------------------------- main


def handle(data):
    """Hook output dict, or None."""
    cfg = settings()
    event = data.get("hook_event_name")
    note = None
    if event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "SubagentStart"):
        mark_live(data)
    if event in ("Stop", "SubagentStop", "SessionEnd", "StopFailure"):
        mark_done(data)
    if event == "StopFailure":
        inbox_limit_line(data, cfg)
    if event in ("UserPromptSubmit", "PostToolUse"):
        note = context_note(data, cfg)
    if event == "UserPromptSubmit":
        note = "\n\n".join(n for n in (note, wake_note(data, cfg)) if n)
    if event == "SessionStart":
        note = compact_note(data)
    if note:
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": note}}
    return None


def main():
    if "--inflight" in sys.argv[1:]:
        sys.exit(inflight_cli(sys.argv[1:]))
    try:
        out = handle(json.load(sys.stdin))
    except Exception:
        return
    if out:
        sys.stdout.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
