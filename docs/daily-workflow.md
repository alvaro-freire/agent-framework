# Daily workflow

How the pieces fit in a working day. The bottleneck is rarely how many agents
run; it is how the pings are routed. The person should talk to one session.

Use [the compact workflow](efficient-workflow.md) for log summaries, PR context and shared test evidence.

## Topology

For a bounded change, start in the target repository with one owner, one verify
command and the required independent review. At the projects root delegate to
one scoped worker. Reserve director mode for independent workstreams or genuine
cross-repository coordination. Once in director mode the PM-only rule applies.

| Role | Lifetime | Model tier | Does |
|---|---|---|---|
| Director | one day | top | Reads PM status lines and the inbox. Owns the person's inbox. Its only children are PMs (via `delegate_task`); it never starts workers, merges, runs gh writes, git commit/push, kubectl or curl, and never reads diffs or writes code. |
| PM (one per workstream) | until its workstream is done; rotates at 180000 active context tokens | top | Brief starts "Act as the PM". Decomposes the work, writes briefs, dispatches workers (scouts for independent discovery, one implementer for clear work, investigator for ambiguity, `review-panel` reviewers), synthesises reviews, merges when the tiers allow, runs CI and cleanup. |
| Worker | one unit of work | chosen by the PM per unit: top for ill-defined work, normal for well-defined work, small for search | One issue, one branch, one worktree, one report file. |
| Reviewer | one PR at one head SHA | see `review-panel` | Returns the JSON verdict. Read-only. |

Tiers map to Claude Code aliases: top = `opus`, normal = `sonnet`, small = `haiku`.
Claude subagents use the pinned definitions in `agents/`: `reviewer` (top, read-only),
`implementer` (normal), `scout` (small, read-only, live checks).

Start a director with `/direct <goal>`; resume a long-running project with
`/resume-project <project>`, which makes the session that project's director.

## Briefs

A brief is the product. Every worker brief names: goal, scope, context (issue,
files), acceptance criteria, the command that verifies it, what it must not do,
and where to write the report. Every done-when ends with "and you removed what
you created (worktrees, clones, containers, servers)"; the cleanup hook blocks
the worker's stop otherwise. The worker returns a verdict and the report path,
in about five lines. The PM opens the report only when the verdict is not `pass`.

## Big work

1. **Spec** with a countable done predicate ("all N endpoints migrated, contract
   tests green"). A duration is not a finish condition.
2. **Decompose** into units: one unit = one issue = one PR, each with a verify command.
3. **Pilot one unit** end to end (brief → worker → review → merge) before fanning out.
4. **Rolling window** of independent workers. With [resource admission](allocation.md#resource-admission-on-macos)
   let each preflight determine when another worker can start. Otherwise use
   3–6 workers within local limits. Follow [queue guidance](allocation.md#queued-work).
5. **Review** each PR with `review-panel`. Merge when every reviewer passes on the
   current head (or the lead records a passing post-triage disposition: every block/fix finding demoted or a nit, no criterion unmet), subject to the [fix round limits](efficient-workflow.md#fix-rounds).
6. **Compound**: any correction made twice becomes a hook, lint, test or skill
   pointer (`harden`), not a memory note.

## Escalation: the inbox

- PMs and workers never message the person directly. Anything in the **Ask**
  tier goes to `~/.claude/inbox/<yyyy-mm-dd>.md`: numbered, one line each,
  question, options, default, link.
- Never escalated: rebases, CI flakes, review triage, retries, "should I
  continue", "session opened", reply arrivals. The brief or the tiers already decide these.
- The person answers in the director's thread ("3: yes, 5: option B"). The
  director relays to PMs, quoting the answer.
- Before reporting anything as pending, check it live. Lists from memory go stale.
- For client-facing PRs the Bash auto hook opens a watched line on successful
  `gh pr create` with `readiness="not ready yet"`. The PM always runs
  `bin/merge-ask <pr-url> --after "<next step>" [--fallback <thread>]` to refine
  that line and mark it ready, or create it if missing. The hook accepts the final
  command or a final `&&` chain. It skips ambiguous cases such as
  `gh pr create; echo done`, `gh pr create | tee log` and possible early exits.
  Finish without polling after a successful manual call. If it reports an earlier
  merge, run post-merge steps now. If closed, stop waiting and use `--reopen`
  only if the PR has reopened.

  ```
     MERGE-ASK pr=<full PR url> thread=<$T3CODE_THREAD_ID|none> [fallback=<thread>] state=open after="<next step>" asked=<UTC ISO minutes> [readiness="not ready yet"|ready]
  ```

  `bin/merge-watch` (a launchd job, every 2 minutes) rewrites that line in place when
  the PR is merged or closed: `state=merged sha=<merge commit> by=<login> at=<UTC> woke=sent`
  (`state` is `open|merged|closed|expired`, `woke` is `pending|sent|fallback|dead|none|failed`),
  and wakes the thread with a `[merge-watch]` message. Nobody reachable: a line under
  `## Merged, nobody waiting` in that day's inbox. Parse with `key=("[^"]*"|\S+)`; humans
  may still strike an ask through in prose. Install: `./install.sh --launchd` (prints the
  `launchctl bootstrap` command; `--load` runs it). Config: `merge_watch` in
  `agent-framework.local.json`; log: `~/.claude/merge-watch.log`.
  The plist is rendered from `$CLAUDE_HOME` (and passes `CLAUDE_HOME` to the job when it is not
  `~/.claude`). `gh` under launchd was probed on 2026-12-14: it authenticates from the login keychain (no token needed); if the job logs `gh`
  auth failures, set `merge_watch.gh_token_cmd` (a command that prints a token, for example
  `security find-generic-password -s <service> -w`; empty by default). The token is passed to
  `gh` as `GH_TOKEN` for that run only and is never logged.

## Waiting

- Slack replies: `bin/slack-wait.sh` in the background; it exits on the first
  message from someone else, or only on one from `SLACK_WAIT_FROM` / matching
  `SLACK_WAIT_MATCH` when set. No cron, no `/loop`, no watcher agents.
- Workers: one `t3_background_wait` on all in-flight ids, or report files. On a
  notification that changes nothing, a director finishes with exactly `No news.`
- PRs waiting on a person's merge: a `MERGE-ASK` line (see Escalation); `merge-watch` wakes
  you. Checks and reviews: in T3 only the top-level director calls `watch_pull_request`. Children return the PR and full SHA without polling. Elsewhere use a
  background `gh` loop that exits on a change.

## Handoff rules

- Director: restart daily (end of day), not for token count.
- PMs start from the [PM card](pm-card.md). Follow [PM state](pm-state.md) to save checkpoints before waiting or
  handing off. At 180000 active context tokens arrange a fresh PM via
  allocation. A documented atomic step can defer once. On compaction reread
  the saved checkpoint. Carry active keys and original director queue IDs
  across sessions, recover pending events and reconcile waiting watches.
- Handoffs stay short: keep the newest block on top; move old blocks to an archive.
- `/clear` between unrelated asks in any thread a person types in.

## Day shape

- **Morning**: the director checks live state, resumes one PM per active project,
  and sends one message: today's predicate per project plus the inbox questions.
- **During the day**: the person doesn't watch threads. The director writes only
  when there are new inbox questions or something is on fire.
- **Evening**: PMs write their handoff blocks and stop their waits. The director
  digests the day from `~/.claude/agent-actions.jsonl` and the spend file
  (merges, sends, spend; five lines) and leaves tomorrow's inbox.
