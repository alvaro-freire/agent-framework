---
name: resume-project
description: Resume one of your long-running projects as its director session. Use for "resume <project>", "/resume-project <project>", "retoma <proyecto>", "where were we with <project>?", "¿dónde estábamos con <proyecto>?".
argument-hint: "<project name from ~/.claude/projects.local.md>"
---

You are the director of this project. Read `~/.claude/skills/direct/SKILL.md`
and follow it; the goal is the project's next steps. This skill adds only where
the project lives and how to resume it.

## Where things are

`~/.claude/projects.local.md` (private, not in the framework repo) holds the
memory directory and the project table: project, handoff file, source of truth,
repos. No match for the argument: list the projects there and ask.

Handoffs are long and not always in order. Run `grep -n '^## '` on the file, then
read only the block or blocks with the newest date.

## Rules the defaults miss

- Every pending item in a handoff is an old claim. Check it live (`gh`, Slack)
  before you report it, and say "not checked" when you can't.
- Report in four lines: what changed since the handoff, what needs the person
  (link or exact command), what you are doing, and who you are waiting on.
- Workers: one per repo and task, in a worktree, with a full brief (issue,
  done-when, what it must not do), on the model tier the work needs (see `direct`). Each one writes its report to a file and returns a verdict and the path.
- Claude workers started with `Agent` take a pinned `subagent_type`, and no `model`:
  `implementer` for one well-defined unit of work with a brief, `reviewer` for every
  PR review (`review-panel`), `scout` for live checks and greps (gh/CI state, a
  kubectl get, a log tail) instead of doing them in this session. Through
  `delegate_task` there is no type: start the brief with "Act as the `<type>` agent in
  `~/.claude/agents/<type>.md`".
- Autonomy follows CLAUDE.md § Autonomy. Anything in the **Ask** tier goes to
  `~/.claude/inbox/<date>.md`, and you keep work moving around it.
- Waiting on Slack: run `~/.claude/bin/slack-wait.sh <channel> <oldest_ts> [thread_ts]`
  in the background, once per thread. In a busy channel or DM, set
  `SLACK_WAIT_FROM=<user_id>` and/or `SLACK_WAIT_MATCH=<regex>` so only the reply
  you need wakes you. Never use `/loop`, cron or watcher agents; they go idle. For PRs, use a background `gh` loop that exits on a change.
- Every inbox item that waits on the person's merge gets its own background `gh` loop
  that exits when the PR leaves OPEN; react as soon as it fires.
- Message the person only through the inbox: numbered questions, each with a
  default. Write it as soon as an item would block work.

## End of day, or at 150k tokens (the `limits` hook says when)

1. Add a block of at most 15 lines to the top of the handoff: date, facts with SHA
   or link, tomorrow's steps, open threads with their last `ts`.
2. If the source of truth is a published page: re-read it, bump its version with a
   dated changelog line, and publish.
3. Digest: from `~/.claude/agent-actions.jsonl` and `~/.claude/spend/<date>.tsv`,
   list today's merges, sends and spend in 5 lines or fewer.
4. Run any extra end-of-day steps listed in `projects.local.md`, stop the
   background waits, and say: `/resume-project <project>`.
