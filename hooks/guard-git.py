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
          gh alias set | import    (an alias can hide a merge; agents never need one)
          --admin anywhere in a command that also runs gh, through any
          variable, pipe, xargs or wrapper (Never tier; the person types it)
          gh api / curl merges: pulls/<n>/merge, GraphQL mergePullRequest,
          repos/<o>/<r>/merges, and writes to git/refs/heads/main|master|develop
          (Never tier; use gh pr merge, which this hook routes)

Runs on every tool whose input has a `command` string: Bash, Monitor and
PowerShell in Claude Code 2.1.335, and any later shell-running tool. It also
denies PR-merge MCP tools (a name containing `merge_pull_request`, `merge_pr`
or `pull_request_merge`, e.g. mcp__github__merge_pull_request): they are a
REST merge, the API path that skips the rulesets for org admins (Never tier).
Any other MCP tool whose input has a `command` string gets the command checks.
Pushes through MCP file tools (push_files, create_or_update_file) to a
protected branch ask, like `git push` to it.

PR and issue text is data: the values of --body/--title/--subject/--notes and
data heredocs are dropped before the Never-tier check, and only `gh pr merge`
and `gh api` lines are checked for --admin.

Threat model: this stops mistakes by well-meaning agents, the commands an
agent plausibly types. It is not a sandbox against a model that deliberately
obfuscates (`--admi$'n'`, `${X:-i}`, `g[h]`, flags or GraphQL queries read
from files). The floor for those is server-side: a ruleset with no admin
bypass. README § Known limits lists them.

Every simple command is checked (wrappers like bash -c, eval, timeout and
xargs are unwrapped); deny wins over ask. gh's -R/--repo is read anywhere.

Internal repos (agents may merge their PRs) are listed under "internal_repos" in
~/.claude/agent-framework.local.json (override the path with
AGENT_FRAMEWORK_CONFIG). A missing or unreadable file means no repo is internal,
so every merge asks.

Reads the hook JSON on stdin. Fails open: anything it cannot parse is allowed,
except the Never-tier checks, which run on the raw text first.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HOOK_START = time.monotonic()  # #70 round 4: the trap deadline counts from here
_STARTS = [HOOK_START]


def hook_start():
    """When this run started: module load for the first run of the process
    (a real hook run), the call itself for later in-process runs (tests)."""
    return _STARTS.pop() if _STARTS else time.monotonic()


sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
try:
    import shellparse
except Exception:  # never let a missing helper disable the Never-tier checks
    shellparse = None

GIT = shutil.which("git") or "git"
PROTECTED = {"main", "master", "develop"}
FORCE_FLAGS = ("--force", "--force-with-lease", "--force-if-includes")
OWNERSHIP = "needs the person's explicit OK (policies/autonomy.md, Never tier)."

REAL_CLAUDE = os.path.expanduser("~/.claude")


def _inside_claude(path):
    try:
        rp = os.path.realpath(os.path.expanduser(path)).lower()
        return rp.startswith(os.path.realpath(REAL_CLAUDE).lower() + os.sep)
    except (OSError, ValueError):
        return False


# The env override is honoured only inside ~/.claude, so a project's settings
# `env` can't point the guard at an agent-owned config.
_ENV_CONFIG = os.environ.get("AGENT_FRAMEWORK_CONFIG")
CONFIG = _ENV_CONFIG if _ENV_CONFIG and _inside_claude(_ENV_CONFIG) else os.path.join(
    REAL_CLAUDE, "agent-framework.local.json")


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
    if cwd not in _ORIGIN:  # #70 round 4: one lookup per cwd and run
        _ORIGIN[cwd] = _origin_repo(cwd)
    return _ORIGIN[cwd]


_ORIGIN = {}  # cwd -> origin repo name, for one evaluate() run


def _origin_repo(cwd):
    try:
        out = subprocess.run(  # noqa: S603 — list argv, no shell
            [GIT, "-C", cwd, "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"[:/]([^/:]+?)(?:\.git)?$", out.stdout.strip())
    return m.group(1) if m else None


_BRANCH = {}  # cwd -> branch, for one evaluate() run (#70: bodies x cwds)


def current_branch(cwd):
    if cwd not in _BRANCH:
        _BRANCH[cwd] = _current_branch(cwd)
    return _BRANCH[cwd]


def _current_branch(cwd):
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


GH_GLOBAL_VALUE = {"-R", "--repo", "--hostname"}


def gh_args(argv):
    """`gh` argv without global flags, so `gh -R o/r pr merge` reads as `pr merge`.
    Returns (subcommand args, repo flag value or None)."""
    out, repo, i = [], None, 1
    while i < len(argv):
        a = argv[i]
        if a in GH_GLOBAL_VALUE and i + 1 < len(argv):
            if a != "--hostname":
                repo = argv[i + 1]
            i += 2
            continue
        if a.startswith("--repo="):
            repo = a.split("=", 1)[1]
        else:
            out.append(a)
        i += 1
    return out, repo


def check_segment(argv, cwd):
    """('ask'|'deny', reason) for one simple command, or None."""
    name = os.path.basename(argv[0])
    if name == "git":
        j, here = 1, cwd
        while j < len(argv) and argv[j] in ("-C", "-c"):
            if argv[j] == "-C" and j + 1 < len(argv):
                here = os.path.join(cwd, os.path.expanduser(argv[j + 1]))
            j += 2
        if j >= len(argv):
            return None
        sub, rest = argv[j], argv[j + 1 :]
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
    elif name == "gh":
        args, repo_flag = gh_args(argv)
        if args[:2] in (["alias", "set"], ["alias", "import"]):
            return "deny", ALIAS_MSG
        if args[:2] == ["pr", "merge"]:
            rest = args[2:] + (["-R", repo_flag] if repo_flag else [])
            repo = merge_repo(rest, cwd)
            if repo is None or repo not in internal_repos():
                return "ask", (
                    "Merging in " + (repo or "an unidentified repo")
                    + ", which is not in internal_repos: a person merges it "
                    "(policies/autonomy.md)."
                )
    return None


UNPARSABLE_PIPED_MSG = (
    "Text piped to a shell (`echo '...' | sh`) has quoting this guard cannot "
    "parse, so it cannot tell what that shell would run. Write the commands "
    "out directly instead of piping them to a shell."
)


UNPARSABLE_TRAP_MSG = (
    "guard-git: a `trap` body on this line cannot be checked (it is built when "
    "the trap is set, does not parse, nests too deep, is over the cap of 32 KB, "
    "64 variable names or 32 commands, or reads a variable that may change "
    "before it runs). Write the trap body out literally in single quotes, short, "
    "or run its commands directly."
)
# Round 4: trap work stops this many seconds after the hook started (not after
# the trap pass started) and becomes a deny. Claude Code kills a hook at 5 s; a
# real trap body is judged in milliseconds, and the line's own commands and the
# interpreter start-up (0.1-0.3 s, more on a loaded host) need the rest. With
# the command caps (shellparse.TRAP_MAX_*_COMMANDS, TRAP_MAX_SPAWNS) the deadline
# is a backstop: a trap never adds more than ~1 s, nor pushes a hook past 5 s.
TRAP_DEADLINE = 1.0


def may_spawn(argv):
    """Round 4: check_segment may start a subprocess for this command
    (`git push` reads the branch, `gh pr merge` the origin remote)."""
    name = os.path.basename(argv[0])
    return (name == "git" and "push" in argv) or (name == "gh" and "merge" in argv)


def judge_line(cmds, cwd, verdicts, deadline=None):
    """Append the verdict of each simple command; `cd` moves only this line.
    Round 4: with a `deadline` (trap bodies), checked before each command."""
    for c in cmds:
        if not c.argv:
            continue
        shellparse.trap_time_check(deadline)
        if c.name == "cd" and len(c.argv) > 1:
            cwd = os.path.join(cwd, c.argv[1])
            continue
        v = check_segment(c.argv, cwd)
        if v:
            verdicts.append(v)
    return cwd


def judge_traps(cmds, bodies, cwd, verdicts, deadline=None):
    """#70: each trap body is its own line, judged from every directory the
    line may `cd` to; a `cd` inside it does not move the commands around it.
    False (fail closed) when the directories are unknown, the budget or the
    deadline is exceeded, or anything raises. Round 4: also over
    shellparse.TRAP_MAX_SPAWNS commands that may start a subprocess, and the
    deadline is checked before each command."""
    try:
        if deadline is None:
            deadline = time.monotonic() + TRAP_DEADLINE
        plan = shellparse.trap_plan(cmds, bodies, cwd)
        if plan is None:
            return False
        if sum(1 for _t, body, _at in plan for c in body if c.argv and may_spawn(c.argv)) \
                > shellparse.TRAP_MAX_SPAWNS:
            return False
        for _text, body, at in plan:
            judge_line(body, at, verdicts, deadline)
        return True
    except Exception:
        return False


def evaluate(command, cwd, start=None):
    """The strongest verdict over every simple command: deny beats ask.
    `start`: when the hook started (round 4: the trap deadline counts from it)."""
    deadline = (time.monotonic() if start is None else start) + TRAP_DEADLINE
    cwd = cwd or os.getcwd()
    hit = never_tier(command)
    if hit:
        return hit
    if shellparse is None:
        return None
    _BRANCH.clear()
    _ORIGIN.clear()
    try:
        cmds, unparsable, bodies, trap_bad = shellparse.all_commands_isolated(command, deadline)
    except ValueError:
        return None
    verdicts = []
    if unparsable:
        # Fail closed for the piped-to-shell text alone: the commands parsed
        # from the rest of the line are still judged below.
        verdicts.append(("deny", UNPARSABLE_PIPED_MSG))
    judge_line(cmds, cwd, verdicts)
    # #70: the line's own verdicts come first; a trap that cannot be checked
    # (or any error while judging the bodies) adds a deny, never an allow.
    if trap_bad or (bodies and not judge_traps(cmds, bodies, cwd, verdicts, deadline)):
        verdicts.append(("deny", UNPARSABLE_TRAP_MSG))
    for want in ("deny", "ask"):
        for v in verdicts:
            if v[0] == want:
                return v
    return None


# ---------------------------------------------------------------- Never tier
# Checked on the raw text, before and independent of parsing, so no quoting,
# variable, pipe or wrapper can hide them. A false deny is cheap here: the
# person runs the command themselves.

GH_WORD = re.compile(r"(?<![\w.-])gh(?![\w.-])")
ADMIN_FLAG = re.compile(r"--admin\b")
ADMIN_WORD = re.compile(r"(?<![=\w])admin\b")
# The values of text flags (PR/issue/release bodies, titles, merge subjects)
# are data: `gh pr comment --body "don't use --admin"` merges nothing.
TEXT_VALUE = re.compile(
    r"""(?<!\S)(--body|--title|--subject|--notes|--message|-[btm])(=|\s+)"""
    r"""("(?:\\.|[^"\\])*"|'[^']*'|\$'(?:\\.|[^'\\])*')"""
)
MERGE_LINE = re.compile(r"\bpr\b.*\bmerge\b|\bapi\b", re.S)
INDIRECT = re.compile(r"[$`]|\bxargs\b|\beval\b")
ALIAS = re.compile(r"\balias\s+(set|import)\b")
MERGE_WORD = re.compile(r"merge", re.I)
API_MERGE = re.compile(r"pulls/[^\s/]+/merge\b|\bmergePullRequest\b")
# `POST repos/<o>/<r>/merges` merges a branch into another with no PR, and a
# write to `git/refs/heads/<protected>` moves the branch: both skip PR rules.
API_BRANCH_MERGE = re.compile(r"repos/[^\s/]+/[^\s/]+/merges\b")
API_PROTECTED_REF = re.compile(r"git/refs/heads/(main|master|develop)\b")
# A write: an explicit method, or gh api fields (which make it a POST).
API_WRITE_METHOD = re.compile(
    r"(-X\s*|--method[=\s]+|--request[=\s]+)(PATCH|PUT|POST|DELETE)\b|\s(-[fF]|--field|--raw-field|--input)[\s=]"
    r"|\s-d\s|--data\b", re.I)
API_CREATE_PROTECTED_REF = re.compile(r"git/refs\b.*\bref=refs/heads/(main|master|develop)\b", re.S)
ADMIN_MSG = (
    "`gh pr merge --admin` bypasses required checks and review. Never tier: the "
    "person runs it themselves. Fix the checks or ask in the inbox. (A `gh pr merge` "
    "or `gh api` line that mentions --admin is denied; PR text in --body/--title is fine.)"
)
ALIAS_MSG = (
    "`gh alias set|import` can turn a short name into a merge this hook doesn't "
    "recognise. Agents never need one: run the gh command itself."
)
API_MSG = (
    "Merging through the API (`pulls/<n>/merge`, GraphQL mergePullRequest) skips the "
    "merge rules this hook applies. Never tier: use `gh pr merge` instead."
)

API_REF_MSG = (
    "Merging branches (`repos/<o>/<r>/merges`) or moving main/master/develop "
    "(`git/refs/heads/<branch>`) through the API skips the PR rules. Never tier: "
    "open a PR and use `gh pr merge`, which this hook routes."
)


def _expand_assignments(text):
    names = dict(re.findall(r"(?<![\w$])([A-Za-z_][A-Za-z0-9_]*)=(\S*)", text))
    for _ in range(3):
        text = re.sub(
            r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?",
            lambda m: names.get(m.group(1), m.group(0)), text,
        )
    return text


def never_tier(command):
    """('deny', reason) for --admin next to gh or an API merge, else None."""
    text = command
    if shellparse is not None:
        try:
            text = shellparse.strip_data_heredocs(command)
        except Exception:
            text = command
    norm = re.sub(r"\\\n", " ", text)
    norm = TEXT_VALUE.sub(r"\1 TEXT", norm)
    norm = re.sub(r"[\"'\\]", "", norm)
    norm = _expand_assignments(norm)
    gh = GH_WORD.search(norm)
    if gh and ALIAS.search(norm):
        return "deny", ALIAS_MSG
    # `--admin` spelled out, or the word admin built through an expansion in a
    # merge (`--$(echo admin)`). `role=admin` in a gh api query is not a merge.
    # Only `gh pr merge` and `gh api` lines can merge; issue/PR text can't.
    if gh and MERGE_LINE.search(norm) and (ADMIN_FLAG.search(norm) or (
            ADMIN_WORD.search(norm) and INDIRECT.search(norm) and MERGE_WORD.search(norm))):
        return "deny", ADMIN_MSG
    api = (gh and re.search(r"\bapi\b", norm)) or "api.github.com" in norm
    if API_MERGE.search(norm) and api:
        return "deny", API_MSG
    if api and (API_BRANCH_MERGE.search(norm) or (
            API_PROTECTED_REF.search(norm) and API_WRITE_METHOD.search(norm))
            or API_CREATE_PROTECTED_REF.search(norm)):
        return "deny", API_REF_MSG
    return None


MCP_MERGE = re.compile(r"merge_pull_request|merge_pr(?![a-z])|pull_request_merge|mergepullrequest", re.I)
MCP_PUSH = re.compile(r"(^|__)(push_files|create_or_update_file|delete_file)$", re.I)
MCP_MSG = (
    "Merging through an MCP tool is a REST merge (`PUT pulls/<n>/merge`): it skips "
    "the merge rules this hook applies, and org admins bypass the rulesets that way. "
    "Never tier: use `gh pr merge`, which this hook routes (internal repos merge; "
    "others ask)."
)


def mcp_verdict(tool, inp):
    """('deny'|'ask', reason) for MCP tools that merge or push to a protected branch."""
    if MCP_MERGE.search(tool):
        repo = "/".join(str(inp.get(k)) for k in ("owner", "repo") if inp.get(k))
        return "deny", MCP_MSG + (" (" + repo + ")" if repo else "")
    if MCP_PUSH.search(tool):
        branch = branch_name(str(inp.get("branch") or ""))
        if branch in PROTECTED:
            repo = "/".join(str(inp.get(k)) for k in ("owner", "repo") if inp.get(k))
            return "ask", "Push to protected branch " + branch + (" of " + repo if repo else "") + " " + OWNERSHIP
    return None


def emit(decision, reason):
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


def main():
    start = hook_start()
    try:
        data = json.load(sys.stdin)
        tool = str(data.get("tool_name") or "")
        inp = data.get("tool_input") or {}
        if tool.startswith("mcp__") or MCP_MERGE.search(tool):
            try:
                v = mcp_verdict(tool, inp if isinstance(inp, dict) else {})
            except Exception:  # fail closed on the Never-tier merge only
                v = ("deny", MCP_MSG) if MCP_MERGE.search(tool) else None
            if v:
                emit(*v)
                return
            # An MCP tool that runs shell ({command: …}) gets the command checks.
            if not (isinstance(inp, dict) and isinstance(inp.get("command"), str)):
                return
        # Bash, Monitor, PowerShell, and any other tool that carries a command.
        command = inp.get("command") if isinstance(inp, dict) else None
        if not isinstance(command, str) or not command:
            return
    except Exception:
        return
    try:
        verdict = evaluate(command, data.get("cwd"), start)
    except Exception:
        verdict = None
    if verdict is None or verdict[0] != "deny":
        try:
            verdict = never_tier(command) or verdict
        except Exception:  # last resort: the plainest spelling
            if "gh" in command and "--admin" in command:
                verdict = "deny", ADMIN_MSG
    if verdict:
        emit(*verdict)


if __name__ == "__main__":
    main()
