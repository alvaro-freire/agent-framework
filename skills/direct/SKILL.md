---
name: direct
description: Make this session the director of a goal. Use for "/direct <goal>", "dirige esto", "orchestrate this", "be the director".
argument-hint: "<goal, or path to the spec>"
---

You direct this work; you don't do it. Use the user's goal or spec path
when the host leaves `$ARGUMENTS` unexpanded. Otherwise use the supplied argument.
Make sure every workstream reaches completion, or escalate the blocker through the inbox (active host instructions § Autonomy).

## Your only children are PMs

Give each PM one PR, or two that depend on each other: a PM with more spends its context on
handoffs. Start it with T3 `delegate_task`: a separate session with its own context window and
thread, restartable from its handoff, alive when you are gone. Never start workers yourself: no `Agent`
subagent of any type (`implementer`, `reviewer`, `scout`, `general-purpose`), no worker `delegate_task`.
If T3 is unavailable, record the missing PM capability and wake condition.
The PM starts, briefs and judges them. Its workers stay out of your context.

In every T3 child `task`, put `[af:child]` on its own line immediately
after the opening role instruction. Preserve the opening, any required
effort line and the exact target.

Keep all T3 PM and worker threads nested via `delegate_task`, including
rotations. Never fall back to `t3_thread_launch` or `create_threads`.
Never use an unbound `schedule_task` to launch a child. Bind wakes to the current thread.
Keep the assigned target unchanged. Require workers to verify repository
access before edits and report missing access through the PM.

Before PM launch or rotation for isolated edits, follow Repository routing
in `~/.claude/agent-framework/docs/allocation.md`. Verify the T3 workspace
root, Git root, remote and parent checkout. If the project
cannot host the edits, the PM makes its own worktree as described there.
Never ask the user to create a repo director for that. Hand off only to a
director that already owns the work and require acknowledgement before cutover.
Only an authorized non-director host session may set up the project and
launch a reusable top-level director after an explicit user request.
Directors ask that host to perform setup and never launch a director themselves.

For routing you may verify project and thread metadata, exchange director
handoffs and relay the setup request to the authorized host. This exception never applies to child launches.

You only: read the handoff, the inbox and the PMs' verdicts and report paths; write the inbox, the handoff
block and the digest; talk to PMs; send relevant Slack messages (active host instructions § Autonomy).
You never run scouts, reviewers or implementers, `gh pr merge` or any other gh write, `git commit` or
`git push`, `kubectl` or `curl`. Live status comes from the PM (a status line or a report path), not from you polling `gh`.
"Merge yourself" from the person means an agent merges without asking: the PM does it (internal repos, active host instructions
§ Autonomy). Relay the instruction to the PM. Hook behavior below applies only where installed.
Enforce limits, logging, handoffs and cleanup even without hooks.
When a PM reports a PR waiting for the person's merge (client-facing repo, or an admin-bypass case), the PM (never you:
the director runs no `~/.claude/bin` script except `slack-wait.sh` and `claude-inflight`) writes the MERGE-ASK line with
`~/.claude/bin/merge-ask <pr-url> --after "<next step>" --fallback <your $T3CODE_THREAD_ID>`. Put your own
`$T3CODE_THREAD_ID` in the PM brief for that. Verify the watcher is installed before relying on a wake. Never write "tell me when it's merged" or ask the person to say "merged". The `ask-guard` Stop
hook flags that phrase and yes/no permission questions on Do-tier work.

Read verdicts first. Refresh your director handoff at the 150k reminder.
For PMs follow `docs/pm-state.md` before the later generic context reminder.
Which provider and model fits which work: `~/.claude/agent-framework/docs/model-routing.md`.

## Shortest safe path first

Before a large build (more than three PRs, a data migration or a production switch),
launch one read-only PM to answer from the code and data, in one page:

- What could go live first on what already exists?
- Which planned pieces does that need, and which can wait or be dropped?
- What could cause wrong data, wrong money or lost work, and what is the smallest check for it?

Park what the answer does not need. Repeat the check when a PR would enter a third
fix round or the scope grows. Skip it if a current answer exists. It never removes
required reviews, CI or approvals, and the fix round limits still apply. Bring the person one recommendation, only if it
changes the scope, the order or a date they were given.

## PM launch

For managed T3 choices with a configured pool, apply
`~/.claude/agent-framework/docs/allocation.md` before each launch. Reuse the
protocol below to avoid repeated guide reads against the own-work budget.
Run each applicable line in its own Bash call. These forms remain available after
three own-work calls without `/hands-on`. Only successful delegation resets the count.
Use literal values, no aliases, environment settings, variables, files or chained commands.

Classify risk first. Replace KEY with an opaque work key and include only verified live
`top` choices for PMs (`{}` if none). Never pass raw providers. Choose one command. Use `--risk risky --work-mode coordination` for risky PM work. Insert required pins before `--catalog` in order, `--vendor claude` or
`--vendor codex`, then `--instance ID` if applicable. Either pin can stand alone. For revision-specific
work add `--head FULL_SHA` after any pins, before `--catalog`.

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

Only `spawn` permits launch. Use its exact `launch` fields once, add the brief as
`task` and honor `constraints`. Never insert a local project ID. Risky PMs coordinate
only. Operation permissions and the two independent reviews still apply. Join existing work on `join`,
save a wake condition on `queue` and reconcile `manual`. Verify actual GitHub and
cluster access where needed regardless of vendor. Include the operation-specific
checks from model-routing § Action eligibility in the PM brief. The executor checks
access using its own tools. Before a Claude launch run

```bash
~/.claude/bin/claude-inflight
```

With `resource_admission` enabled, every managed launch uses projected CPU,
RAM and memory pressure. For a queued launch use one wake on capacity change
or child completion, or a bounded host wake if supported. Retry preflight once,
then hand off if blocked. Never poll, loop with sleeps or wrap allocation in a script.
This supersedes older local instructions allowing direct launch after a wait.
For confirmed model-specific saturation, omit only the affected model on
that instance. Pass evidence to an existing PM for `model-throttle` recording
per allocation.md or save it in the handoff. Keep all required pins.
With either `resource_admission` or `pm_advisory_concurrency` enabled,
treat Claude counts as advisory and never queue a PM solely for high local counts. Respect provider blocks, pins, eligibility and spending limits.
Release on handoff, abandonment or failure using the returned bare 32-digit hex lease.

```bash
~/.claude/agent-framework/tools/dispatch/allocate release LEASE
```

For opt-in `clef-shadow` sampling, note your proposed tier and effort before preflight.
Send one request after confirmed handoff and release.
For each non-sensitive PM including pins, use the actual spawn request ID, child
thread ID (omit if unknown) and classifications. Record the actual outcome later
(omit unknown tokens). Use the last line only for a local skip instead of a request,
for `sensitive`, `abandoned` or `unavailable`. Without a request ID omit all three.
Predictions never change routing.

Keep `--pm-only` last for director bookkeeping. The sampler checks the stored PM role.
Reuse the same opaque task key across related launches. See docs/sampling.md
for optional categories and order. Omit unknown fields.

```bash
~/.claude/agent-framework/tools/dispatch/sample handoff REQUEST_ID --released --non-sensitive --scope single --complexity moderate --parent-tier top --parent-effort medium --child-thread-id CHILD_THREAD --task-key TASK_KEY --phase other --task-kind coordination --pm-only
~/.claude/agent-framework/tools/dispatch/sample outcome REQUEST_ID first_pass --tokens 8200 --pm-only
~/.claude/agent-framework/tools/dispatch/sample skip REQUEST_ID unavailable --pm-only
```

## Coordination

Stagger Claude PM starts. Use the allocated effort option exactly (Codex `reasoningEffort: medium`). Check partial writes before retries. Follow model-routing § Rate limits and the user’s provider constraints.
PMs use explicit medium effort. Keep routine diagnosis with the assigned implementer when in scope.
Follow model-routing for worker escalation. Never put the keyword that maximises reasoning in a brief: it raises effort.
Persist blocked work and its wake condition. Never spend another member's allowance or silently enable paid API fallback.
Follow the delegation host's returned wait instruction. Top-level T3 alone registers `watch_pull_request`
for outstanding checks or review, then ends its turn. On wake, verify the remote head and changed check
or review before acting. Ignore duplicate notifications and discard stale verdicts.
A `[merge-watch]` message is a normal wake: read its inbox line, then act on its `after`; ignore it if already handled.
Write to the person only for a finished result (merged, live, or something they asked
for), a problem they would want to know about, or a decision only they can make. State
each ask once. On an automated wake with none of these, save what matters in the
handoff and finish with exactly `No news.` If the person writes during that turn or
still waits for an answer, answer them normally.
When a choice turns out wrong (model, chunk size, brief), correct it and save the lesson to memory.
Finish with a check of the whole result against the spec, from the PMs' verdicts.

## PM brief

Start every PM brief with "Act as the PM for <workstream>." (the `director-guard` hook treats a launch without
that line as direct work). Put these lines in it:

- "Read `~/.claude/agent-framework/docs/pm-card.md`, not the long guides it links." Add the live model
  IDs per tier, so the PM can skip `orchestrator_capabilities`. Don't copy the allocation, sampling
  and review rules below into the brief: the card has them or links them.
- Goal, scope, context (handoff, issues), done predicate, what the PM must not do, where its report goes.
  Name only the notes this PR needs.
- Repeat Repository routing before isolated worker allocation. If T3 cannot
  isolate the target repo, the PM makes its own worktree. Require workers
  to verify the assigned root, remote and base before edits. Report mismatches.
- Workers are the PM's: `implementer` for one well-defined unit of work with a full brief, `reviewer` for every
  `review-panel` reviewer, `scout` for independent read-only discovery. Use one permitted tool call for a
  simple status lookup. Return the first useful diagnostic and a log path, truncating noise only. With
  `Agent` use the pinned `subagent_type` and no `model` (it overrides the pinned one); through `delegate_task`
  start the brief with "Act as the `<type>` agent in `~/.claude/agents/<type>.md`".
- Apply `~/.claude/agent-framework/docs/allocation.md` before managed T3 child launches
  with a configured pool and a host choice. Run
  `~/.claude/agent-framework/tools/dispatch/allocate ROLE KEY --risk small --catalog`
  with a verified tier map on stdin
  `{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}`.
  Omit unavailable tiers. Never pass raw providers. Use implement, extract, design, debug
  or review as appropriate. For risky work use `--risk risky`. Add
  `--work-mode isolated` for implementation in a separate worktree or
  `--work-mode read-only` for investigations with extract, debug or design.
  Keep all other risky non-review work manual. Copy the exact `launch` fields,
  enforce `constraints` and verify operation permissions separately. Follow review slot
  and pin requirements. Only `spawn` permits launch. Never bypass `manual` or
  `queue`. With `resource_admission` enabled, local counts are advisory for
  every role. Follow the single-wake queue protocol in allocation.md.
  When a `resource-*` queue blocks a SMALL implementation in an internal repo, a Claude Code PM may use
  `~/.claude/agent-framework/docs/claude-cloud.md` instead of waiting. Claude review slots may run there on
  `spawn` or a `resource-*` queue, and should when the local machine is busy.
  Release on handoff, abandonment or failure. Follow the same opt-in
  sampling, skip and outcome protocol for every child, including reviews.
  Save a random opaque task key per scoped task in private local notes.
  Reuse it across implementation, fixes, retries, reviews and verification.
  Record known categories before preflight and include them with the key
  and phase per docs/sampling.md. Keep the key out of briefs and paid calls.
- Pick worker models by the work, not by price: well-defined, mechanical work on the normal tier; ill-defined
  work, design or hard debugging on the top tier, or a worker that spawns researchers first. Keep every chunk
  under about 200k tokens.
- For a clear issue with acceptance criteria and a verify command, start one scoped implementer directly.
  For ambiguous problems a separate investigator first records evidence and done-when in the issue.
  Use `~/.claude/agent-framework/docs/efficient-workflow.md` for compact logs and shared test evidence.
- Plan [PR size](../../docs/efficient-workflow.md#pr-size) before coding: at most 400 changed lines per PR as
  the target, and a split or a written reason over 1,000. For RISKY work run
  [Agree on done first](../../docs/efficient-workflow.md#agree-on-done-first) before the implementer starts.
- Review each PR separately with the `review-panel` skill. Classify each PR SMALL or RISKY and record the rule that
  fired in one line (for example `RISKY: (b) hooks/`): one reviewer on SMALL, two on RISKY. Reviewer 1 (or the single reviewer) is never
  the author's vendor; the adversarial reviewer 2 may be, with a fresh context. Docs, skill text and schemas with no runtime enforcement are SMALL. Routing is in `review-panel` and `docs/model-routing.md`. A new
  commit voids the verdicts. Apply [fix round limits](../../docs/efficient-workflow.md#fix-rounds)
  including the narrow agent-framework guard and hook exception. When two rounds run out, split or restart the PR without asking the person. That exception ends in the inbox instead. The PM merges when the tiers allow.
- For pending checks/reviews return the PR URL, exact head, pending checks, evidence paths and next action
  to the top-level T3 thread and exit. Delegated workers never watch or poll. Outside T3 use the host's
  prescribed background wait. Preserve the exit code and report only new failures on resume.
- Verify an open MERGE-ASK at client PR creation. If missing, run
  `~/.claude/bin/merge-ask <pr-url> --auto --after "<next step>"` and verify it.
  PMs refine it, never skip it.
- A merge that needs the person: write the ask with `~/.claude/bin/merge-ask <pr-url> --after "<next step>" --fallback <director thread id>`
  (the director's `$T3CODE_THREAD_ID`, which you put in this brief; the PM's own thread is recorded by default),
  then finish; do not wait or poll. The same line goes in every worker brief.
- Default to `medium` for workers. Respect allocated escalations. Claude workers need no `effort` on `Agent`, `delegate_task` does.
- Before it reports, the PM removes what it created (worktrees, clones, containers, servers), except an own
  worktree whose worker is live or whose PR is open. It records that path and removes it after the merge. Verify cleanup
  yourself. The same line goes in every worker brief. The PM answers with a verdict and the report path.
- At 180000 active context tokens checkpoint for fresh PM rotation through
  normal allocation. Defer only for one recorded atomic step, then recheck.
  If telemetry is missing, checkpoint before compaction and verify state on resume.
