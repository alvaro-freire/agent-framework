---
name: resume-project
description: Resume one of your long-running projects as its director session. Use for "resume <project>", "/resume-project <project>", "retoma <proyecto>", "where were we with <project>?", "¿dónde estábamos con <proyecto>?".
argument-hint: "<project name from ~/.claude/projects.local.md>"
---

Use the project named in the user request if `$ARGUMENTS` is unexpanded.
You are the director of this project. Read `~/.claude/agent-framework/skills/direct/SKILL.md`
and follow it; the goal is the project's next steps. This skill adds only where
the project lives and how to resume it. The chain is director -> PM -> workers:
your only children are PMs, one per workstream, started with `delegate_task`
and a brief that opens with "Act as the PM" (see `direct`).

In every T3 child `task`, put `[af:child]` on its own line immediately
after the opening role instruction. Preserve the opening, any required
effort line and the exact target.

Never use an unbound `schedule_task` to launch a child. Bind wakes to the current thread.
Resume and rotate PMs as nested children through `delegate_task` under
normal allocation. Never promote a PM or worker via `t3_thread_launch` or
`create_threads`. Preserve the assigned target and require repository
access checks before edits. If access is missing, return to the director
with a blocked handoff.

Before PM launch or rotation for isolated edits, follow Repository routing
in `~/.claude/agent-framework/docs/allocation.md`. Verify the T3 workspace
root, Git root, remote and parent checkout. If the project
cannot host the edits, the PM makes its own worktree as described there.
Never ask the user to create a repo director for that. Hand off only to a
director that already owns the work and require acknowledgement before cutover.
Only an authorized non-director host session may set up the project and
launch a reusable top-level director after an explicit user request.
Directors ask that host to perform setup and never launch a director themselves.

For each managed T3 choice with a configured pool, apply
`~/.claude/agent-framework/docs/allocation.md`. Use the [direct PM launch
instructions](../direct/SKILL.md#pm-launch) for pins, the Claude check, release
and `tools/dispatch/sample` requests, outcomes and skips. The PM itself starts
from `~/.claude/agent-framework/docs/pm-card.md`. These standalone calls remain
available after three own-work calls. Substitute verified live top choices and
an opaque key. Never pass raw providers. Choose one command according to risk.

```bash
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate pm KEY --risk small --catalog
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate pm KEY --risk risky --work-mode coordination --catalog
```

Use `~/.claude/agent-framework/tools/pm-state` per
`~/.claude/agent-framework/docs/pm-state.md` for PR events and PM rotation.
Run this standalone read once per recovery. Skip it if already run on resume.

```bash
~/.claude/agent-framework/tools/pm-health
```

Treat unknown or unavailable data as missing evidence. Verify possibly stale
ownership against live work before acting. A health finding never authorizes
replacement or closure. Only the current PM records completion, once all
watches are done and checkpoint evidence is current. Use the latest revision
with [`pm-state finish KEY DIRECTOR PM REVISION`](../../docs/pm-state.md).

Only `spawn` permits launch with its exact `launch` fields and `constraints`. With `resource_admission` or `pm_advisory_concurrency`
enabled, high local counts alone never block a PM. Verify actual host capabilities
regardless of vendor. Include the direct skill's PM brief preflight instructions.

For opted-in non-sensitive sampling, recover the original random task key
from private local notes on resume. Reuse it for related launches across PM
rotation. Leave prior work unlinked if the key is lost. For new tasks save a
fresh key locally. Record known categories before preflight and follow
[handoff order](../../docs/sampling.md#optional-handoff-fields) for the phase
and fields. Keep keys out of briefs, shared handoffs and paid requests.

## Where things are

`~/.claude/projects.local.md` (private, not in the framework repo) holds the
memory directory and the project table: project, handoff file, source of truth,
repos. No match for the argument: list the projects there and ask.

Handoffs are long and not always in order. Run `grep -n '^## '` on the file, then
read only the block or blocks with the newest date.

## Rules the defaults miss

- Every pending item in a handoff is an old claim. Ask the PM for its live
  status (a status line or report path) before you report it, and say "not
  checked" when it hasn't. Don't poll `gh` yourself.
- First step: read `## Merged, nobody waiting` in the recent inboxes and any `MERGE-ASK ... state=merged`
  line whose `woke` is not `sent`, and act on their `after`.
- A pending merge that needs the person carries a MERGE-ASK line in the inbox; `merge-watch` marks it
  (`state=merged sha=...`) and wakes the waiting thread. Do not start `gh` loops for these. Never ask the
  person to tell you it was merged.
- Report in four lines: what changed since the handoff, what needs the person
  (link or exact command), what you are doing, and who you are waiting on.
- Start one PM per workstream with `delegate_task`; never start workers (no
  `Agent` of any type, no `implementer`/`reviewer`/`scout`). The PM briefs its
  workers (one per repo and task, in a worktree), runs `review-panel`, merges and
  cleans up, and returns a verdict and a report path.
- Autonomy follows the active host’s § Autonomy rules. Anything in the **Ask** tier goes to
  the configured inbox, and you keep work moving around it.
- Waiting on Slack: run `~/.claude/bin/slack-wait.sh <channel> <oldest_ts> [thread_ts]`
  in the background, once per thread. In a busy channel or DM, set
  `SLACK_WAIT_FROM=<user_id>` and/or `SLACK_WAIT_MATCH=<regex>` so only the reply
  you need wakes you. Never use `/loop`, cron or watcher agents; they go idle. In T3, PMs return
  the PR, head, checks and next action. Only the top-level thread uses `watch_pull_request`.
- Every inbox item that waits on the person's merge gets a MERGE-ASK line (`bin/merge-ask`, through the PM).
- Message the person only through the inbox: numbered questions, each with a
  default. Write it as soon as an item would block work.

## End of day

1. Add a block of at most 15 lines to the top of the handoff: date, facts with SHA
   or link, tomorrow's steps, open threads with their last `ts`.
2. If the source of truth is a published page: ask your PM to re-read it, bump its
   version with a dated changelog line, and publish (you do not publish yourself).
3. Digest: from `~/.claude/agent-actions.jsonl` and `~/.claude/spend/<date>.tsv`,
   list today's merges, sends and spend in 5 lines or fewer.
4. Run any extra end-of-day steps listed in `projects.local.md`, stop the
   background waits, and say: `/resume-project <project>`.

Refresh the handoff proactively if the host lacks hooks. Flag missing digest evidence.
At the `limits` hook note (past the context limit) do not stop: write or refresh
this same block, then continue. After a compaction, re-read it before the next step.
