# agent-framework

A small personal framework for working with Claude Code agents: a handful of
skills, two hooks, a Slack wait script and a trust policy. It is a reference I
keep improving, not a product. Take what is useful.

## Principles

1. **Skills are pointers.** Where things are, the non-obvious rules, an output
   contract. Nothing the model does by default. The description says when to
   trigger, not the workflow.
2. **The director doesn't do the work.** It gets every session to completion or
   escalates, keeps its context light, and replaces a PM whose context has bloated.
3. **Reviews are checkable.** One reviewer per PR; on risky PRs a panel
   (spec / correctness / correctness on a second vendor); a fixed JSON verdict with evidence
   per acceptance criterion; a new commit voids verdicts; at most two fix rounds.
4. **Trust by tiers, not approvals.** Never (hook-blocked) / Ask (one batched
   inbox with defaults) / Do and log (action log, daily digest, spend cap) / Do
   (everything reversible).

Details and credits: [docs/principles.md](docs/principles.md). How a day runs:
[docs/daily-workflow.md](docs/daily-workflow.md).

## What's inside

| Path | What |
|---|---|
| `skills/direct` | `/direct <goal>`: this session directs, it doesn't do |
| `skills/resume-project` | `/resume-project <name>`: resume a long-running project as its director |
| `skills/review-panel` | one or three read-only reviewers, JSON verdicts, one triaged list |
| `skills/harden` | turn a repeated correction into the cheapest durable fix |
| `skills/agent-usage-review` | 14-day review of your own transcripts against a baseline |
| `hooks/guard-git.py` | PreToolUse: asks before force-push, protected-branch push, `--admin`, merges outside internal repos; denies `git add -A` |
| `hooks/action-log.py` | PostToolUse: logs every outward or write action to `~/.claude/agent-actions.jsonl` |
| `hooks/limits.py` | tells a session past its context limit (150k directors, 200k others) to hand off and stop; marks live Claude runs; writes usage-limit deaths to the inbox under "Limits hit". Never blocks |
| `hooks/effort-guard.py` | PreToolUse on `Agent` and `delegate_task`: denies the top effort level or `high`/`xhigh`/`max` effort (also the keyword in a brief, and an unset effort on a Claude `delegate_task`) without an `Effort: high because <reason>` line in the brief; logs every grant. Observe-only until its date |
| `agents/` | pinned subagent definitions: `reviewer` (top, read-only), `implementer` (normal), `scout` (small, read-only) |
| `bin/slack-wait.sh` | blocks until someone else posts in a Slack channel or thread (`SLACK_WAIT_FROM`, `SLACK_WAIT_MATCH` narrow it) |
| `bin/claude-inflight` | counts live Claude runs against the cap; exits 1 when full |
| `policies/autonomy.md` | the trust tiers, ready to paste into `CLAUDE.md` |
| `policies/review-verdict.schema.json` | the reviewer output contract |
| `templates/` | examples of the private `*.local.*` files and a `CLAUDE.md` snippet |

## Install

```bash
git clone https://github.com/alvaro-freire/agent-framework ~/dev/agent-framework
cd ~/dev/agent-framework
./install.sh --dry-run   # see what it would link and back up
./install.sh
```

`install.sh` symlinks `skills/*`, `hooks/*`, `bin/*` and `agents/*.md` into `~/.claude`, and the
repo itself to `~/.claude/agent-framework`. Anything it replaces goes to
`~/.claude/backup-<date>/`. It never touches `*.local.*` files and is idempotent.

Then register the hooks in `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/guard-git.py\"", "timeout": 5 }] }
    ],
    "PostToolUse": [
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/action-log.py\"", "timeout": 5 },
                  { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }
    ],
    "SessionStart":     [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "Stop":             [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "StopFailure":      [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SessionEnd":       [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SubagentStart":    [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SubagentStop":     [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }]
  }
}
```

`limits.py` reads the context size from the transcript (hook input carries no
token count) and keeps its state in `~/.claude/state/`. Tests: `python3 -m unittest discover -s tests`.

`effort-guard.py` is one more PreToolUse entry. Claude agents run at medium; a higher
effort needs the brief to say why (`Effort: high because <15+ characters>` on its own line).
It only logs until `guards.effort_guard.enforce_from` (default 2026-12-06), then denies:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Agent|mcp__t3-code__delegate_task",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/effort-guard.py\"", "timeout": 5 }] }
    ]
  }
}
```

(Add the entry to the existing `PreToolUse` array; drop the `mcp__t3-code__delegate_task`
alternative if you don't use T3 Code.)

## Customise

Private values live outside the repo, in files `.gitignore` already excludes:

- `~/.claude/agent-framework.local.json`: `internal_repos` (repos whose PRs agents
  may merge; anything else asks) and `slack_wait.keychain_service`. Start from
  `templates/agent-framework.local.example.json`.
- `~/.claude/projects.local.md`: the project table `/resume-project` reads. Start
  from `templates/projects.local.example.md`.
- `~/.claude/CLAUDE.md`: paste `policies/autonomy.md` and
  `templates/CLAUDE.snippet.md`, then fill in the placeholders.

Model choices use tier words (top / normal / small). In Claude Code they map to
the `opus` / `sonnet` / `haiku` aliases; map them to your own gateway aliases if you use one.

Check a hook by feeding it the JSON Claude Code would send:

```bash
echo '{"tool_name":"Bash","tool_input":{"command":"git add -A"},"cwd":"'"$PWD"'"}' \
  | python3 hooks/guard-git.py
```

## License

[MIT](LICENSE)
