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
| `hooks/cleanup.py` | PreToolUse + PostToolUse + Stop + SubagentStop: records worktrees, clones, containers, clusters and servers an agent creates; blocks the stop until they're removed or kept with `leftover keep` |
| `bin/leftover` | `leftover keep <id> <reason>`: keep a recorded item on purpose (signed, logged to the inbox); `leftover list` |
| `hooks/action-log.py` | PostToolUse: logs every outward or write action to `~/.claude/agent-actions.jsonl` |
| `bin/slack-wait.sh` | blocks until someone else posts in a Slack channel or thread |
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

`install.sh` symlinks `skills/*`, `hooks/*` and `bin/*` into `~/.claude`, and the
repo itself to `~/.claude/agent-framework`. Anything it replaces goes to
`~/.claude/backup-<date>/`. It never touches `*.local.*` files and is idempotent.

Then register the hooks in `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/guard-git.py\"", "timeout": 5 },
                  { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 5 }] }
    ],
    "PostToolUse": [
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/action-log.py\"", "timeout": 5 }] },
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 10 }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 30 }] }
    ],
    "SubagentStop": [
      { "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 30 }] }
    ]
  }
}
```

## Customise

Private values live outside the repo, in files `.gitignore` already excludes:

- `~/.claude/agent-framework.local.json`: `internal_repos` (repos whose PRs agents
  may merge; anything else asks) and `slack_wait.keychain_service`. Start from
  `templates/agent-framework.local.example.json`.
- `~/.claude/projects.local.md`: the project table `/resume-project` reads. Start
  from `templates/projects.local.example.md`.
- `~/.claude/CLAUDE.md`: paste `policies/autonomy.md` and
  `templates/CLAUDE.snippet.md`, then fill in the placeholders.

`cleanup.py` starts in observe mode too: until `guards.cleanup.enforce_from`
(default 2026-12-06) it only logs the stops it would block to
`~/.claude/hook-observe.jsonl`. Stop fires at the end of every turn, so:

- A worktree whose branch has an open PR is in use and isn't flagged. It's
  flagged once the PR is merged or closed, or, with no PR, when it's clean and
  pushed (remove it) or dirty/unpushed (push it, or keep it). PR state comes
  from `gh pr list`. Only an "open" answer is cached, for
  `guards.cleanup.pr_cache_s` (300) seconds; "no PR", merged and closed are
  asked again at every stop, so a PR opened after a block counts at once.
- Only what the tool call created is recorded. PreToolUse snapshots what exists
  (container ids, `docker compose ps -aq`, kind/k3d/minikube clusters, whether
  a worktree or clone path exists) with a 2 s budget, skipping what times out.
  A resource that was already there is logged `pre-existing` and never
  recorded; a compose project or cluster with no snapshot is logged
  `unverified` and not recorded.
- Processes: only the ones this session started (the pid from `echo $!`, or
  this session's `CLAUDE_CODE_SESSION_ID` in the process environment plus a start
  time inside the tool call). Subagents share the session id, so it takes one
  process group, the tool shell's: the `echo $!` pid's group, or the only group
  that matches, or, when siblings started the same command, the group whose cwd
  is the command's. Pids another agent of the session recorded are never taken.
  It never searches by command line or port. A server it can't tie to the call
  is logged as `unverified` and never blocks.
- It blocks at most `guards.cleanup.max_blocks` (2) times per set of unresolved
  items; the count resets when the set changes. Past the cap the stop goes
  through and each new unresolved item gets one line under "## Leftovers" in
  `~/.claude/inbox/<date>.md`.
- `leftover keep <id> <reason>` needs a reason of 15+ characters. Each keep is
  signed with a per-install key (`~/.claude/state/leftover.key`), logged to
  `hook-observe.jsonl` and added under "## Leftovers kept" in the inbox. The hook
  ignores keep lines it can't verify. Items are also copied to
  `~/.claude/state/leftovers-index/`, so a deleted state file loses its keeps,
  not its items.
- Inbox writes are appends under `flock`; the file is never rewritten.

It only checks what it recorded, never deletes anything, and ignores T3 Code
worktrees and main checkouts.

Model choices use tier words (top / normal / small). In Claude Code they map to
the `opus` / `sonnet` / `haiku` aliases; map them to your own gateway aliases if you use one.

Check a hook by feeding it the JSON Claude Code would send:

```bash
echo '{"tool_name":"Bash","tool_input":{"command":"git add -A"},"cwd":"'"$PWD"'"}' \
  | python3 hooks/guard-git.py
```

## License

[MIT](LICENSE)
