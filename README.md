# agent-framework

A small personal framework for working with Claude Code agents: a handful of
skills, a few hooks, a Slack wait script and a trust policy. It is a reference I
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
| `hooks/guard-git.py` | PreToolUse: asks before force-push, protected-branch push, merges outside internal repos; denies `git add -A`, `--admin` next to `gh`, and API merges |
| `hooks/prod-guard.py` | PreToolUse: denies writes to the guards' own files (always), prod/IAM writes without an approved inbox item, and commands that print secrets |
| `hooks/director-guard.py` | PreToolUse + PostToolUse + UserPromptSubmit: a `/direct` session gets 3 own-work calls between successful delegations |
| `hooks/lib/shellparse.py` | shared, quote-aware parsing of Bash commands for the guards (not linked into `~/.claude`) |
| `skills/hands-on` | `/hands-on`: the user grants a director session 15 own-work calls |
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
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 }] }
    ],
    "PreToolUse": [
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/guard-git.py\"", "timeout": 5 }] },
      { "matcher": "Bash|Write|Edit|MultiEdit|NotebookEdit",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/prod-guard.py\"", "timeout": 5 }] },
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 }] }
    ],
    "PostToolUse": [
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/action-log.py\"", "timeout": 5 }] },
      { "matcher": "Agent|Task|SendMessage|mcp__t3-code__.*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 }] }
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

New blocking hooks start in observe mode: until `guards.<hook>.enforce_from`
(a date in `agent-framework.local.json`) they only append what they would deny
to `~/.claude/hook-observe.jsonl`. A malformed date keeps observing and logs a
warning. Read that log before the date and tune the patterns. `prod-guard`
reads `guards.prod_guard.prod_patterns`, `prod_hosts`,
`non_prod_namespace_patterns`, `terraform_prod_patterns`,
`terraform_prod_backend_patterns` and `read_only_wrappers`; put your real prod
context names there. By default a name is prod only when "prod" is its first or
last part (`shop-prod`, `prod-cluster`, not `shop-prod-dev`). `kubectl exec` in
prod is logged only until you set `exec_enforce_from`.

Two rules ignore dates and are always on (Never tier): `guard-git` denies any
command that mentions both `gh` and `--admin`, and API merges; `prod-guard`
denies agent writes to `~/.claude/state/director/`, `agent-framework.local.json`,
`~/.claude/hooks/` (and the files its links point to) and
`~/.claude/settings*.json`. Once `prod-guard` is registered, edit those files
yourself, outside an agent.

Model choices use tier words (top / normal / small). In Claude Code they map to
the `opus` / `sonnet` / `haiku` aliases; map them to your own gateway aliases if you use one.

Check a hook by feeding it the JSON Claude Code would send:

```bash
echo '{"tool_name":"Bash","tool_input":{"command":"git add -A"},"cwd":"'"$PWD"'"}' \
  | python3 hooks/guard-git.py
```

Run the hook tests with `python3 -m unittest discover -s tests -v`.

## License

[MIT](LICENSE)
