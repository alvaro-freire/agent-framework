#!/usr/bin/env python3
"""PreToolUse guard for git and gh commands an agent runs through Bash.

Author ownership lets an agent push feature branches and open PRs on its own.
The person still confirms, every time: a push to a protected branch, a force
push and deleting a protected branch. `gh pr merge --admin` is denied outright:
it is in the Never tier, so the person runs it themselves. Org admins bypass
the rulesets, so for them this hook is the only thing between the agent and
`main`.

    ask   push to main/master/develop, force push, delete a protected branch,
          gh pr merge in a repo that is not internal
          (a person merges everything else; see policies/autonomy.md)
    deny  git add -A | --all | .   (add files by name)
          gh pr merge --admin       (Never tier; the person types it themselves)

Internal repos (agents may merge their PRs) are listed under "internal_repos" in
~/.claude/agent-framework.local.json (override the path with
AGENT_FRAMEWORK_CONFIG). A missing or unreadable file means no repo is internal,
so every merge asks.

Reads the hook JSON on stdin. Fails open: anything it cannot parse is allowed,
except `gh pr merge --admin`, which a coarse regex still denies (Never tier).
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys

GIT = shutil.which("git") or "git"
PROTECTED = {"main", "master", "develop"}
SEPARATORS = {";", "&&", "||", "|", "&"}
FORCE_FLAGS = ("--force", "--force-with-lease", "--force-if-includes")
OWNERSHIP = "needs the person's explicit OK (policies/autonomy.md, Never tier)."

CONFIG = os.environ.get(
    "AGENT_FRAMEWORK_CONFIG", os.path.expanduser("~/.claude/agent-framework.local.json")
)


def internal_repos():
    """Repos whose PRs agents may merge (green CI, passing verdicts, no conflicts)."""
    try:
        with open(CONFIG) as f:
            return {str(r) for r in json.load(f).get("internal_repos", [])}
    except (OSError, ValueError, AttributeError):
        return set()


def merge_repo(args, cwd):
    """Repo name a `gh pr merge` acts on, or None when it can't be told."""
    for i, a in enumerate(args):
        if a in ("-R", "--repo") and i + 1 < len(args):
            return args[i + 1].rstrip("/").split("/")[-1]
        if a.startswith("--repo="):
            return a.split("=", 1)[1].rstrip("/").split("/")[-1]
        m = re.search(r"github\.com/[^/]+/([^/]+)/pull/", a)
        if m:
            return m.group(1)
    try:
        out = subprocess.run(  # noqa: S603 — list argv, no shell
            [GIT, "-C", cwd, "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"[:/]([^/:]+?)(?:\.git)?$", out.stdout.strip())
    return m.group(1) if m else None


def tokenize(command):
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|")
    lex.whitespace_split = True
    return list(lex)


def segments(tokens):
    seg = []
    for t in tokens:
        if t in SEPARATORS:
            if seg:
                yield seg
            seg = []
        else:
            seg.append(t)
    if seg:
        yield seg


def current_branch(cwd):
    try:
        out = subprocess.run(  # noqa: S603 — list argv, no shell
            [GIT, "-C", cwd, "symbolic-ref", "--quiet", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError:
        return None
    except subprocess.SubprocessError:
        return None
    return out.stdout.strip() or None


def branch_name(ref):
    ref = ref.lstrip("+")
    if ref.startswith("refs/heads/"):
        ref = ref[len("refs/heads/") :]
    return ref


def check_push(args, cwd):
    """Reason to ask about a `git push`, or None."""
    positional = []
    force = delete = False
    i = 0
    while i < len(args):
        a = args[i]
        if a in FORCE_FLAGS or a.startswith(("--force-with-lease=", "--force=")):
            force = True
        elif a in ("--all", "--branches", "--mirror"):
            return "push of every branch (" + a + ")"
        elif a in ("--delete", "-d"):
            delete = True
        elif a in ("--repo", "--push-option", "-o", "--receive-pack", "--exec"):
            i += 1
        elif re.fullmatch(r"-[a-zA-Z]+", a):
            force = force or "f" in a
            delete = delete or "d" in a
        elif not a.startswith("-"):
            positional.append(a)
        i += 1

    refspecs = positional[1:]
    if any(r.startswith("+") for r in refspecs):
        force = True
    if force:
        return "force push"

    targets = []
    for r in refspecs:
        if ":" in r:
            src, dst = r.split(":", 1)
            targets.append(branch_name(dst))
            if not src:
                delete = True
        else:
            targets.append(branch_name(r))
    if not refspecs or "HEAD" in targets:
        targets = [t for t in targets if t != "HEAD"] + [current_branch(cwd)]

    hit = sorted({t for t in targets if t in PROTECTED})
    if hit and delete:
        return "deleting protected branch " + ", ".join(hit)
    if hit:
        return "push to protected branch " + ", ".join(hit)
    return None


def bulk_add(args):
    for a in args:
        if a in ("--all", ".", "./", "-A") or re.fullmatch(r"-[a-zA-Z]*A[a-zA-Z]*", a):
            return True
    return False


def evaluate(command, cwd):
    """('ask'|'deny', reason) for the first offending segment, or None."""
    cwd = cwd or os.getcwd()
    try:
        tokens = tokenize(command)
    except ValueError:
        return None
    for seg in segments(tokens):
        if seg[0] == "cd" and len(seg) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(seg[1]))
            continue
        while seg and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", seg[0]):
            seg = seg[1:]
        if not seg:
            continue
        if seg[0] == "git":
            j, here = 1, cwd
            while j < len(seg) and seg[j] in ("-C", "-c"):
                if seg[j] == "-C" and j + 1 < len(seg):
                    here = os.path.join(cwd, os.path.expanduser(seg[j + 1]))
                j += 2
            if j >= len(seg):
                continue
            sub, rest = seg[j], seg[j + 1 :]
            if sub == "add" and bulk_add(rest):
                return "deny", (
                    "Blocked `git add -A/--all/.`: add files by name so local "
                    "files (.omc/, .claude/settings.local.json, worktrees) stay "
                    "out of commits."
                )
            if sub == "push":
                reason = check_push(rest, here)
                if reason:
                    return "ask", reason.capitalize() + " " + OWNERSHIP
        elif seg[0] == "gh" and seg[1:3] == ["pr", "merge"]:
            if any(a == "--admin" or a.startswith("--admin=") for a in seg):
                return "deny", (
                    "`gh pr merge --admin` bypasses required checks and review. "
                    "Never tier: the person runs it themselves. Fix the checks or ask in the inbox."
                )
            repo = merge_repo(seg[3:], cwd)
            if repo is None or repo not in internal_repos():
                return "ask", (
                    "Merging in " + (repo or "an unidentified repo")
                    + ", which is not in internal_repos: a person merges it "
                    "(policies/autonomy.md)."
                )
    return None


ADMIN_MERGE = re.compile(r"\bgh\s+pr\s+merge\b[^;&|]*\s--admin\b")


def main():
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name") != "Bash":
            return
        command = (data.get("tool_input") or {}).get("command") or ""
    except Exception:
        return
    try:
        verdict = evaluate(command, data.get("cwd"))
    except Exception:
        verdict = None
    if verdict is None and ADMIN_MERGE.search(command):
        verdict = "deny", "`gh pr merge --admin` (unparsed command): Never tier."
    if verdict:
        decision, reason = verdict
        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": decision,
                        "permissionDecisionReason": reason,
                    }
                }
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
