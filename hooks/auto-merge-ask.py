#!/usr/bin/env python3
"""Advisory PostToolUse hook for Bash. Never evaluate command text or log payloads."""
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
AFTER = "PR merged: run its post-merge steps (see report)"


def created_pr(guard, command):
    parser = guard["shellparse"]
    commands = [c for c in parser.walk(command) if not c.depth and not c.captured]
    if not commands:
        return False
    # Success covers the final && chain, including continuation newlines.
    # An OR in that chain may have skipped create. Earlier statements are
    # independent. Skip ambiguous control flow and expanded shell wrappers.
    text, bodies = parser.cut_heredocs(command)
    segments = parser._raw_segments(parser.lex(text), bodies)
    if len(segments) != len(commands) or segments[-1][2] not in (None, ";"):
        return False
    start = len(segments) - 1
    while start and segments[start - 1][2] == "&&":
        start -= 1
    if start and segments[start - 1][2] != ";":
        return False
    for cmd in commands[start:]:
        if cmd.name != "gh" or cmd.stdout_to() or cmd.pipe_next:
            continue
        args, _ = guard["gh_args"](cmd.argv)
        skip = ("--dry-run", "--help", "-h", "--web", "-w")
        if args[:2] == ["pr", "create"] and not any(a.split("=")[0] in skip for a in args):
            return True
    return False


def main(event):
    if event.get("hook_event_name", "PostToolUse") != "PostToolUse" or event.get("tool_name") != "Bash":
        return
    response = event.get("tool_response") or {}
    if (response.get("interrupted") or response.get("backgroundTaskId") or response.get("is_error") or response.get("isError")
            or response.get("error") or response.get("success") is False
            or any(response.get(k, 0) not in (0, "0") for k in ("exitCode", "exit_code", "returncode"))):
        return
    command = event["tool_input"]["command"]
    stdout = response.get("stdout", "")
    if "gh" not in command or "https://github.com/" not in stdout:
        return

    # Load definitions only. Reuse the guard's parser and exact config path policy.
    guard = runpy.run_path(str(ROOT / "hooks" / "guard-git.py"))
    if not created_pr(guard, command):
        return
    # Match a whole output token, never a URL embedded in another link or path.
    urls = re.findall(r"(?<!\S)https://github\.com/[\w.-]+/[\w.-]+/pull/[0-9]+(?!\S)", stdout, re.ASCII)
    if not urls:
        return
    url = urls[-1]
    if url.split("/")[-3].lower() in {r.lower() for r in guard["internal_repos"]()}:
        return
    subprocess.run([sys.executable, "-I", str(ROOT / "bin" / "merge-ask"), url,
                    "--auto", "--after", AFTER], check=True, timeout=5,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main(json.load(sys.stdin))
    except Exception:
        print("auto-merge-ask: could not record PR, check inbox manually", file=sys.stderr)
