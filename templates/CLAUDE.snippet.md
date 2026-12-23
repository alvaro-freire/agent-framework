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

## Managed T3 launches

With a configured pool and host choice, follow
`~/.claude/agent-framework/docs/allocation.md` before each child. A PM follows
`~/.claude/agent-framework/docs/pm-card.md` instead. Run
`~/.claude/agent-framework/tools/dispatch/allocate ROLE KEY --risk small --catalog`
with a verified tier map on stdin
`{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}`.
Omit unavailable tiers. Never pass raw providers. Use `--risk risky` for risky work.
Use director only for an authorized director launch. Directors launch only pm.
PMs use implement, extract, design, debug or review. Keep host and user pins
and review constraints. Only `spawn` permits launch, except as
`~/.claude/agent-framework/docs/claude-cloud.md` allows. Never bypass `manual` or
`queue`. Release on handoff, abandonment or failure.
Follow allocation.md for each non-sensitive handoff with the opt-in
`clef-shadow` wrapper, including pins and PMs. Keep each request ID for
the actual outcome at completion. Record local skips as directed.

With `resource_admission` enabled, local concurrency counts are advisory for
all managed roles. Keep host limits, provider blocks, pins and review gates.
On queue use one capacity or completion wake, or one bounded host wake if
supported. Retry preflight once on wake, otherwise hand off. Never poll or
run sleep loops for allocation.
