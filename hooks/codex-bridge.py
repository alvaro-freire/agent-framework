#!/usr/bin/env python3
"""Translate local Codex events. Guard scripts keep their own policy and state."""
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
LIMIT = 4 * 1024 * 1024
DEADLINE = time.monotonic() + 18
T3 = "mcp__t3-code__"
SUCCESS = {"success", "succeeded", "completed", "running", "started", "queued", "accepted"}


def audit(filename, record):
    try:
        folder = Path.home() / ".claude"
        folder.mkdir(exist_ok=True, mode=0o700)
        with (folder / filename).open("a") as out:
            out.write(json.dumps(record) + "\n")
    except OSError:
        pass


def guard(name, data):
    # Existing observation records can include command text or excerpts of a
    # brief. Filter in memory before persisting any of the child's output.
    result = subprocess.run(
        [sys.executable, "-I", str(HERE / (name + ".py"))],
        input=json.dumps(data).encode(), capture_output=True, check=True,
        env=dict(os.environ, AGENT_FRAMEWORK_OBSERVE_LOG="/dev/stderr"),
        timeout=min(6, DEADLINE - time.monotonic()))
    round_limit = False
    for line in result.stderr.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("hook") == name:
            round_limit = round_limit or row.get("event") == "review-round-deny"
            audit("hook-observe.jsonl", {k: row[k] for k in (
                "ts", "hook", "session", "event", "kind", "enforced", "effort", "pr", "head", "round")
                if k in row})
    if result.stdout.strip():
        output = json.loads(result.stdout)["hookSpecificOutput"]
        decision = output["permissionDecision"]
        if decision == "deny" and round_limit:
            # Fixed text plus the PR name. It holds the next step, and nothing else from the brief.
            return output["permissionDecisionReason"]
        if decision == "ask":
            return (name + ": approval required only for Ask-tier actions. "
                    "Never-tier actions remain forbidden.")
        if decision == "deny":
            return name + ": blocked by framework policy."
        raise ValueError
    return None


def normalize(tool, inp):
    if tool == "spawn_agent":
        return "Agent", dict(inp, effort=inp.get("reasoning_effort") or inp.get("effort"))
    return re.sub(r"^mcp__t3[_-]code(?:[_-]direct)?__", T3, tool), inp


def patch_paths(command):
    # Include delete and rename sources and destinations. Never pass the diff
    # as a shell command, or charge a separate director call for each file.
    paths = []
    for line in command.splitlines():
        if line.startswith("*** "):
            match = re.fullmatch(r"\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)", line)
            if match:
                paths.append(match[1].strip())
            elif line.strip() not in ("*** Begin Patch", "*** End Patch", "*** End of File"):
                raise ValueError
    if not paths or not all(paths):
        raise ValueError
    return dict.fromkeys(paths)


def pre(data):
    tool, inp = data["tool_name"], data["tool_input"]
    if tool in ("Bash", "apply_patch") and not isinstance(inp.get("command"), str):
        raise ValueError
    if tool == "apply_patch":
        for path in patch_paths(inp["command"]):
            if time.monotonic() > DEADLINE:
                raise TimeoutError
            # A diff is not the final contents needed by project_settings_file.
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            joined = Path(data["cwd"]) / Path(path).expanduser()
            absolute = os.path.abspath(joined)
            resolved = joined.resolve()
            settings = r"(^|/)(?:\.claude/settings[^/]*|\.codex/hooks)\.json$"
            if (any(re.search(settings, p, re.I) for p in (os.path.normpath(path), absolute, str(resolved)))
                    or resolved == (home / "hooks.json").resolve()):
                return "Cannot verify hook settings from a patch."
            for destination in dict.fromkeys((absolute, str(resolved))):
                reason = guard("prod-guard", dict(data, tool_name="Write",
                                                  tool_input={"file_path": destination}))
                if reason:
                    return reason
        data = dict(data, tool_input={})
    elif tool == "Bash" or tool.startswith("mcp__") or "command" in inp:
        for name in ("guard-git", "prod-guard"):
            reason = guard(name, data)
            if reason:
                return reason
    if tool in ("Agent", T3 + "delegate_task"):
        reason = guard("effort-guard", data)
        if reason:
            return reason
    return guard("director-guard", data)


def clean(response):
    return (isinstance(response, dict)
            and not any(response.get(key) for key in (
                "isError", "is_error", "error", "interrupted", "backgroundTaskId",
                "session_id", "process_id", "timed_out", "truncated"))
            and response.get("success", True) is True
            and response.get("ok", True) is True
            and (str(response.get("status", "success")).lower() in SUCCESS
                 or (response.get("status") == "starting" and response.get("taskId")))
            and all(str(response.get(k, 0)) == "0" for k in ("exitCode", "exit_code", "returncode")))


def delegated(response):
    if not clean(response):
        return False
    result = response.get("structuredContent", response)
    if "content" in response and result is response:
        items = response["content"]
        if not isinstance(items, list) or len(items) != 1 or items[0].get("type") != "text":
            return False
        result = json.loads(items[0]["text"])
    return clean(result) and (result.get("success") is True or result.get("ok") is True
                              or str(result.get("status")).lower() in SUCCESS
                              or any(isinstance(result.get(k), str) and result[k].strip()
                                     for k in ("taskId", "threadId", "agent_id")))


def post(data, response):
    tool = data["tool_name"]
    command = data["tool_input"].get("command", "")
    if tool == "Bash" or tool.startswith("mcp__"):
        patterns = runpy.run_path(str(HERE / "action-log.py"))
        if (patterns["BASH"].search(command) if tool == "Bash"
                else patterns["MCP_WRITE"].search(tool.split("__")[-1])):
            audit("agent-actions.jsonl", {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                  "session": data["session_id"], "tool": tool, "what": "Codex action (redacted)"})
    if tool == "Bash" and "gh" in command and clean(response):
        metadata = response.get("metadata", response)
        out = response.get("stdout", response.get("output"))
        if (clean(metadata) and any(k in metadata for k in ("exitCode", "exit_code", "returncode"))
                and isinstance(out, str) and out.count("https://github.com/") == 1
                and response.get("status", "completed") in ("completed", "success", "succeeded")):
            guard("auto-merge-ask", dict(data, tool_response={"stdout": out, "exit_code": 0}))
    elif (tool == "Agent" or tool.startswith(T3)) and delegated(response):
        guard("director-guard", dict(data, tool_response={"success": True}))


def handle(event, raw):
    if raw["hook_event_name"] != event or not re.fullmatch(r"[\w.-]{1,112}", raw["session_id"], re.ASCII):
        raise ValueError
    data = {"hook_event_name": event, "session_id": "codex-" + raw["session_id"],
            "cwd": raw.get("cwd") or os.getcwd(), "agent_id": raw.get("agent_id")}
    if event == "UserPromptSubmit":
        match = re.match(r"^[/\$](direct|resume-project|hands-on)(?:\s|$)", raw["prompt"])
        if (match and not data["agent_id"] and raw.get("source", "user") == "user"
                and (match[1] != "hands-on" or raw.get("source") == "user")):
            guard("director-guard", dict(data, prompt="/" + match[1], source="user"))
        return
    tool, inp = normalize(raw["tool_name"], raw["tool_input"])
    if not isinstance(inp, dict):
        raise ValueError
    data.update(tool_name=tool, tool_input=inp)
    if event == "PreToolUse":
        return pre(data)
    if event == "PostToolUse":
        post(data, raw["tool_response"])


def timed_out(signum, frame):
    raise TimeoutError


if __name__ == "__main__":
    event = sys.argv[1]
    try:
        signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(20)
        payload = sys.stdin.buffer.read(LIMIT + 1)
        if len(payload) > LIMIT:
            raise ValueError
        reason = handle(event, json.loads(payload))
    except Exception:
        reason = "Framework hook could not verify this call."
    signal.alarm(0)
    if reason and event == "PreToolUse":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
              "permissionDecision": "deny", "permissionDecisionReason": reason}}))
