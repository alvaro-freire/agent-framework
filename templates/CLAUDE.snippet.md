<!-- Paste into ~/.claude/CLAUDE.md and replace the <placeholders>. -->

## Autonomy

(Paste the block from `policies/autonomy.md` here.)

## Waiting for replies

When waiting for a Slack reply, run
`~/.claude/bin/slack-wait.sh <channel_id> <oldest_ts> [thread_ts]` in the
background (read-only token; checks every 10 s; exits on a message from anyone
but you). Stay silent until it exits; relaunch on `timeout`. Never use cron,
`/loop` or watcher agents for this. For PRs waiting on a person's merge, write a
MERGE-ASK line (`bin/merge-ask <pr-url> --after "<next step>"`); the watcher wakes you.
Checks and reviews: T3 `watch_pull_request` in a top-level thread; elsewhere a background `gh` loop that exits on a change. Never ask them to tell you "merged".

## Repo hygiene

- Add files by name; a hook blocks `git add -A|--all|.`.
- Never commit secrets (`.env`, `*.key`, `*.pem`, `*-credentials.json`, state files).
- Conventional commits.
- Workers: one repo per session, in a worktree. Directors may run from a
  parent folder but never edit repos there; they delegate.
