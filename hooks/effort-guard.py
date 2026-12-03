#!/usr/bin/env python3
"""PreToolUse: Claude agents run at medium effort unless the brief says why not.

Register on PreToolUse with matcher "Agent|mcp__t3-code__delegate_task". It reads the
effort the call asks for:

    Agent                          tool_input.effort
    mcp__t3-code__delegate_task    tool_input.target.options.effort. `options` may be
                                   an object ({"effort": "high"}, or {"effort":
                                   {"value": "high"}}) or a list of {id, value}.

No effort, medium and low pass untouched. `high`, `xhigh`, `max` and `ultrathink`
pass only when the prompt (Agent) or task (delegate_task) has a line

    Effort: high because <reason of at least 15 characters>

Anything else is denied with a message that says how to fix the brief. Every
high-or-above grant that goes through, with its reason, is logged to
~/.claude/hook-observe.jsonl so the director can audit who asked for it and why.

Rollout: until `guards.effort_guard.enforce_from` (a date in
~/.claude/agent-framework.local.json, default 2026-12-06) a missing reason is only
logged as "effort-would-deny". A malformed date keeps observing and logs a warning.

Fail-safe: any internal error, a malformed payload or an unknown tool exits 0 and
prints nothing. The guard never blocks other work.
"""

import datetime
import json
import os
import re
import sys
import time

HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
DEFAULT_ENFORCE_FROM = "2026-12-06"
HIGH = {"high", "xhigh", "max", "ultrathink"}
TOOLS = {"Agent", "Task", "mcp__t3-code__delegate_task"}
# Where the brief lives: Agent's `prompt`, delegate_task's `task`.
BRIEF_FIELDS = ("prompt", "task", "brief", "message")
REASON = re.compile(r"^Effort: (high|xhigh|max|ultrathink) because .{15,}", re.M)
DENY_MSG = (
    "Use medium (the default). Higher effort needs a line "
    "'Effort: high because <reason>' in the brief — hard debugging, security review or design."
)


def _inside_claude(path):
    try:
        rp = os.path.realpath(os.path.expanduser(path)).lower()
        return rp.startswith(os.path.realpath(CLAUDE).lower() + os.sep)
    except (OSError, ValueError):
        return False


def _env_path(var, default):
    """An env override is honoured only inside ~/.claude, so a project's
    settings `env` can't point the guard at an agent-owned config."""
    v = os.environ.get(var)
    return v if v and _inside_claude(v) else default


CONFIG = _env_path("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
OBSERVE_LOG = os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))


def load_config():
    try:
        with open(CONFIG) as f:
            cfg = (json.load(f).get("guards") or {}).get("effort_guard") or {}
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def enforcing(cfg, data=None, today=None):
    today = today or datetime.date.today()
    raw = str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM)
    try:
        return today >= datetime.date.fromisoformat(raw)
    except ValueError:  # an unreadable date keeps observing
        log(data or {}, "config-warning", key="enforce_from", value=raw[:40],
            effect="observe (malformed date)")
        return False


def log(data, event, **extra):
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hook": "effort-guard",
        "event": event,
        "session": data.get("session_id") if isinstance(data, dict) else None,
        "cwd": data.get("cwd") if isinstance(data, dict) else None,
    }
    rec.update(extra)
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _level(v):
    """A named effort level from a string, or from {value|level|id: …}."""
    if isinstance(v, dict):
        for k in ("value", "level", "id", "name"):
            if k in v:
                return _level(v[k])
        return None
    return v.strip().lower() if isinstance(v, str) else None


def requested_effort(tool_name, tool_input):
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "mcp__t3-code__delegate_task":
        target = tool_input.get("target")
        opts = target.get("options") if isinstance(target, dict) else None
        if isinstance(opts, dict):
            return _level(opts.get("effort"))
        if isinstance(opts, list):
            for item in opts:
                if isinstance(item, dict) and str(item.get("id") or item.get("name") or "").lower() == "effort":
                    return _level(item.get("value"))
        return None
    return _level(tool_input.get("effort"))


def brief_text(tool_input):
    return "\n".join(tool_input[k] for k in BRIEF_FIELDS if isinstance(tool_input.get(k), str))


def decide(data, cfg):
    """Return the deny message, or None to allow."""
    tool = data.get("tool_name")
    tool_input = data.get("tool_input")
    if tool not in TOOLS or not isinstance(tool_input, dict):
        return None
    effort = requested_effort(tool, tool_input)
    if effort not in HIGH:
        return None
    m = REASON.search(brief_text(tool_input))
    meta = {"tool": tool, "effort": effort, "subagent_type": tool_input.get("subagent_type")}
    if m:
        reason = m.group(0).strip()[len("Effort: "):]
        log(data, "effort-grant", reason=reason[:300], **meta)
        return None
    if enforcing(cfg, data):
        log(data, "effort-deny", **meta)
        return DENY_MSG
    log(data, "effort-would-deny", **meta)
    return None


def main():
    try:
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict):
            return
        reason = decide(data, load_config())
    except Exception:
        return
    if reason:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
