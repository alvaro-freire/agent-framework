#!/usr/bin/env python3
"""PreToolUse: Claude agents run at medium effort unless the brief says why not.

Register on PreToolUse with matcher "Agent|mcp__t3-code__delegate_task". It reads the
effort the call asks for:

    Agent                          tool_input.effort
    mcp__t3-code__delegate_task    tool_input.target.options.effort. `options` may be
                                   an object ({"effort": "high"}, or {"effort":
                                   {"value": "high"}}) or a list of {id, value}.

Medium and low pass untouched. The top effort level (the Claude Code keyword that
maximises reasoning, one word) counts wherever it appears in the brief, case-insensitive:
the keyword alone raises the child's effort, so it needs the same justification as an
effort option. `high`, `xhigh`, `max` and that top level pass only when the prompt
(Agent) or task (delegate_task) has a line

    Effort: high because <reason of at least 15 characters>

Codex `reasoningEffort` / `reasoning_effort` and Cursor/Grok `effort` follow the same rule.
An unset effort on `delegate_task` to a Claude model (providerInstanceId claudeAgent*,
or a model id starting with `claude-`) or with no target (it inherits the parent) is
denied too: the child would inherit the parent's effort or the model default (high for
Sonnet). `Agent` may leave effort unset: the pinned agent types carry `effort: medium`.

Anything else is denied with a message that says how to fix the brief. Every
high-or-above grant that goes through, with its reason, is logged to
~/.claude/hook-observe.jsonl so the director can audit who asked for it and why.

Rollout: until `guards.effort_guard.enforce_from` (a date in
~/.claude/agent-framework.local.json, default 2026-12-06) a missing reason is only
logged as "effort-would-deny". A malformed date keeps observing and logs a warning.

It also stops a review round past the limit (lib/review_rounds.py, issue #117). That
check has no observe period and needs no config.

Fail-safe: any internal error, a malformed payload or an unknown tool exits 0 and
prints nothing. The guard never blocks other work.
"""

import datetime
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
try:
    import deadline  # issue #81: deny when the guard runs out of time
except Exception:
    deadline = None

HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
DEFAULT_ENFORCE_FROM = "2026-12-06"
TOP = "ultra" + "think"  # built so this file never contains the literal keyword
HIGH = {"high", "xhigh", "max", "ultra", TOP}  # "ultra" is Codex's top reasoningEffort
EFFORT_KEYS = ("effort", "reasoningEffort", "reasoning_effort")
UNSET_MSG = (
    "Effort is unset, so this child inherits the parent's effort or the model default "
    "(high for Sonnet): set target.options effort: medium (or justify higher)."
)
TOOLS = {"Agent", "Task", "mcp__t3-code__delegate_task"}
CLOUD_TOOL = "RemoteTrigger"  # only its reviews are counted; the effort rule has nothing to read
# Where the brief lives: Agent's `prompt`, delegate_task's `task`.
BRIEF_FIELDS = ("prompt", "task", "brief", "message")
REASON = re.compile(r"^Effort: (high|xhigh|max|ultra|" + TOP + r") because .{15,}", re.M)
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


def _pick(levels):
    """The highest-risk named level among those found, else the first named one."""
    levels = [x for x in levels if x]
    for x in levels:
        if x in HIGH:
            return x
    return levels[0] if levels else None


def delegate_options(tool_input):
    """(options, ok). ok is False when target/options have a malformed shape."""
    target = tool_input.get("target")
    if target is not None and not isinstance(target, dict):
        return None, False
    opts = target.get("options") if target else None
    if opts is not None and not isinstance(opts, (dict, list)):
        return None, False
    return opts, True


def requested_effort(tool_name, tool_input):
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "mcp__t3-code__delegate_task":
        opts, _ = delegate_options(tool_input)
        if isinstance(opts, dict):
            return _pick([_level(opts.get(k)) for k in EFFORT_KEYS])
        if isinstance(opts, list):
            return _pick([_level(i.get("value")) for i in opts if isinstance(i, dict)
                          and str(i.get("id") or i.get("name") or "") in EFFORT_KEYS])
        return None
    return _level(tool_input.get("effort"))


def targets_claude(tool_input):
    """True when a delegate_task child runs a Claude model, or inherits the parent's
    (no target, or a target that names no provider or model)."""
    target = tool_input.get("target")
    if not isinstance(target, dict):
        return True
    ids = [str(target.get(k)).lower() for k in
           ("providerInstanceId", "provider", "providerId", "instanceId", "driverKind") if target.get(k)]
    models = [str(target.get(k)).lower() for k in ("model", "modelId", "model_id") if target.get(k)]
    if any(x.startswith("claudeagent") for x in ids) or any(x.startswith("claude-") for x in models):
        return True
    return not ids and not models


def brief_text(tool_input):
    return "\n".join(tool_input[k] for k in BRIEF_FIELDS if isinstance(tool_input.get(k), str))


def decide(data, cfg):
    """Return the deny message, or None to allow."""
    tool = data.get("tool_name")
    tool_input = data.get("tool_input")
    if tool not in TOOLS or not isinstance(tool_input, dict):
        return None
    requested = requested_effort(tool, tool_input)
    brief = brief_text(tool_input)
    effort = TOP if TOP in brief.lower() else requested  # the keyword raises effort by itself
    if effort not in HIGH:
        if (tool == "mcp__t3-code__delegate_task" and requested is None
                and delegate_options(tool_input)[1] and targets_claude(tool_input)):
            meta = {"tool": tool}
            if enforcing(cfg, data):
                log(data, "effort-unset-deny", **meta)
                return UNSET_MSG
            log(data, "effort-unset-would-deny", **meta)
        return None
    m = REASON.search(brief)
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


def check_rounds(data):
    """Deny message when a review launch is past the fix-round limit, else None."""
    tool, tool_input = data.get("tool_name"), data.get("tool_input")
    if tool not in TOOLS | {CLOUD_TOOL} or not isinstance(tool_input, dict):
        return None
    import review_rounds
    brief = review_rounds.cloud_brief(tool_input) if tool == CLOUD_TOOL else brief_text(tool_input)
    message, facts = review_rounds.check(tool_input, brief, os.path.join(CLAUDE, "state", "review-rounds"),
                                         lambda event, **extra: log(data, event, **extra))
    if facts:
        log(data, "review-round-deny" if message else "review-round-extra", **facts)
    return message


def main():
    try:
        deadline.start("effort-guard", OBSERVE_LOG)
    except Exception:  # no helper, or it failed: deny without the slow work (#81)
        sys.stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "effort-guard: guard deadline unavailable; command denied to fail closed. Reinstall the agent-framework hooks.",
        }}) + "\n")
        return
    try:
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict):
            return
        reason = decide(data, load_config()) or check_rounds(data)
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
