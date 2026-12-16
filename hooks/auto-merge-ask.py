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


def may_end_shell(parser, words):
    # Inspect before walk strips wrappers such as "exec" and "builtin".
    # Dynamic commands and code evaluated in this shell may also exit early.
    for i, word in enumerate(words):
        name = word.value
        if parser.ASSIGN.match(name):
            continue
        if name == "exit":
            # "cd app || exit 1" cannot explain success. Larger codes can wrap.
            return not (i + 2 == len(words) and re.fullmatch(r"[1-9][0-9]{0,2}", words[i + 1].value)
                        and int(words[i + 1].value) <= 255)
        return (not re.fullmatch(r"[a-zA-Z0-9_./+-]+", name)
                or name in ("exec", "return", "logout", "builtin", "command", "eval", "source", ".", "trap"))
    return False


REPO_FLAGS = {"-R", "--repo"}
CREATE_VALUES = REPO_FLAGS | {
    "-a", "--assignee", "--attach", "-B", "--base", "-b", "--body", "-F", "--body-file",
    "-H", "--head", "-l", "--label", "-m", "--milestone", "-p", "--project", "--recover",
    "-r", "--reviewer", "-T", "--template", "-t", "--title",
}
CREATE_SWITCHES = {"-d", "--draft", "-e", "--editor", "-f", "--fill", "--fill-first",
                   "--fill-verbose", "--no-maintainer-edit"}


def direct_gh(segment):
    words, redirs, _ = segment
    # The guard unwraps commands and treats stderr as a terminal. Here only
    # literal invocations with stdout intact can account for a URL in stdout.
    if any(fd not in ("", "0") or op not in ("<", "<<", "<<-", "<<<") for op, fd, _ in redirs):
        return []
    return [word.value for word in words]


def direct_create(argv):
    # Consume values in place. Stripping global options anywhere can hide
    # --help, e.g. when -R itself is the title. Skip clusters and unknown flags.
    if not argv or argv[0] != "gh":
        return False
    args = iter(argv[1:])
    creating = False
    for arg in args:
        if not creating and arg == "pr":
            if next(args, None) != "create":
                return False
            creating = True
            continue
        flag, equals, value = arg.partition("=")
        if flag in (CREATE_VALUES if creating else REPO_FLAGS):
            if not equals and next(args, None) is None:
                return False
        elif not creating or flag not in CREATE_SWITCHES or (equals and value not in ("true", "false")):
            return False
    return creating


def created_pr(guard, command, urls):
    parser = guard["shellparse"]
    commands = [c for c in parser.walk(command) if not c.depth and not c.captured]
    if not commands:
        return False
    # Success covers the final && chain, including continuation newlines.
    # An OR in that chain may have skipped create. Earlier statements are
    # independent. Skip ambiguous control flow and expanded shell wrappers.
    text, bodies = parser.cut_heredocs(command)
    # walk strips ! and other leading keywords, and _raw_segments turns
    # parentheses into statement boundaries. Neither preserves group status.
    tokens = parser.lex(text)
    if any(t[0] == "op" and t[1] in ("(", ")") for t in tokens):
        return False
    segments = parser._raw_segments(tokens, bodies)
    if any(words and not words[0].quoted and words[0].value in parser.KEYWORDS_LEAD
           for words, _, _ in segments):
        return False
    if len(segments) != len(commands) or segments[-1][2] not in (None, ";"):
        return False
    if any(may_end_shell(parser, words) for words, _, _ in segments[:-1]):
        return False
    start = len(segments) - 1
    while start and segments[start - 1][2] == "&&":
        start -= 1
    if start and segments[start - 1][2] != ";":
        return False
    # Only trust the last command's output. A plain follow-up view is
    # supported when there is exactly one candidate across both commands.
    argv = direct_gh(segments[-1])
    if argv == ["gh", "pr", "view"] and start < len(segments) - 1 and len(urls) == 1:
        argv = direct_gh(segments[-2])
    return direct_create(argv)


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
    urls = re.findall(r"^[ \t]*(https://github\.com/[\w.-]+/[\w.-]+/pull/[0-9]+)[ \t]*\r?$",
                      stdout, re.ASCII | re.MULTILINE)
    if not urls or not created_pr(guard, command, urls):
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
