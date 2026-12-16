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


PATH_CHARS = r"[a-zA-Z0-9_./+-]+"


def static_words(text, tokens):
    # Check before quote removal can hide a non-assignment or special syntax.
    # Only an unconditional literal path assignment makes $S/file one word.
    assigned = re.match(r"\s*S=/" + PATH_CHARS + r"[ \t]*[;\n]", text)
    if any(c in text for c in ("\r", "((", "$'", '$"', "`")):
        return False
    for token in tokens:
        if token[0] != "w":
            continue
        word = token[1]
        if word.subs or any(c in word.value for c in "*?[]{}~"):
            return False
        if "$" in word.value and not (assigned and re.fullmatch(r"\$S/" + PATH_CHARS, word.value)):
            return False
    return True


def setup_only(prefix):
    # Earlier arbitrary commands can print a PR URL, change shell semantics,
    # or exit successfully before create. Recognize only known setup steps.
    for i, (words, redirs, sep) in enumerate(prefix):
        argv = [w.value for w in words]
        previous = prefix[i - 1][2] if i else None
        if sep not in (";", "&&", "||", "|"):
            return False
        if sep == "|":
            if not (argv[:5] == ["git", "push", "-q", "-u", "origin"] and len(argv) == 6
                    and re.fullmatch(PATH_CHARS, argv[5]) and not argv[5].startswith("-")
                    and [(op, fd, w.value) for op, fd, w in redirs] == [(">&", "2", "1")]):
                return False
        elif previous == "|":
            if argv != ["grep", "-v", "^remote:"] or redirs or sep != ";":
                return False
        elif previous == "||":
            if argv not in (["true"], ["exit", "1"]) or redirs or sep != ";":
                return False
        elif argv == ["cat"]:
            if ([(op, fd) for op, fd, _ in redirs] != [(">", ""), ("<<", "")]
                    or not re.fullmatch(r"(?:\$S/)?" + PATH_CHARS, redirs[0][2].value)):
                return False
        elif redirs:
            return False
        elif i == 0 and len(argv) == 1 and re.fullmatch("S=/" + PATH_CHARS, argv[0]):
            continue
        elif len(argv) == 2 and argv[0] == "cd" and re.fullmatch(r"(?:\$S/)?" + PATH_CHARS, argv[1]):
            continue
        elif argv not in (["git", "status"], ["git", "rev-parse", "HEAD"], ["set", "-eu"]):
            return False
    return True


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
    if not static_words(text, tokens) or any(t[0] == "op" and t[1] in ("(", ")") for t in tokens):
        return False
    segments = parser._raw_segments(tokens, bodies)
    if any(words and not words[0].quoted and words[0].value in parser.KEYWORDS_LEAD
           for words, _, _ in segments):
        return False
    if len(segments) != len(commands) or segments[-1][2] not in (None, ";"):
        return False
    start = len(segments) - 1
    while start and segments[start - 1][2] == "&&":
        start -= 1
    if start and segments[start - 1][2] != ";":
        return False
    # Only trust the last command's output. A plain follow-up view is
    # supported when there is exactly one candidate across both commands.
    index = len(segments) - 1
    argv = direct_gh(segments[index])
    if argv == ["gh", "pr", "view"] and start < len(segments) - 1 and len(urls) == 1:
        index -= 1
        argv = direct_gh(segments[index])
    return direct_create(argv) and setup_only(segments[:index])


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
