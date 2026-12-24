# Efficient work in Claude Code and Codex

- Follow host tools and repository rules first. For clear, single-repo work use one
  owner with a verify command. At the projects root delegate to one scoped worker.
  Reserve scouts for independent discovery and directors for real coordination.
- When a subscription pool is configured and the host offers a choice, run
  [allocation](allocation.md) before each managed launch. Respect user and host pins.
- Read the layout, locate symbols and callers, then inspect narrow ranges. Start with
  `git diff --stat`, then relevant hunks. Expand for cross-cutting changes or uncertainty.
- Before editing, identify acceptance criteria, the nearby implementation pattern,
  test coverage, the likeliest regression and the exact verification command.
  Keep this short. When stuck, record the reproduction and failed hypothesis.
  Use [bounded escalation](allocation.md#bounded-escalation) only for eligible
  investigation, design or security review. Keep implementation at medium.
- Query status directly. Where the host permits, select only needed `gh --json` fields
  and filter with `--jq`. Group passing checks and show details for failures.
- For noisy, non-sensitive checks in Bash or Zsh, preserve failure with
  `(set -o pipefail; python3 -m unittest discover -s tests 2>&1 | ~/.claude/agent-framework/tools/compact-log --save)`.
  Substitute the actual check. Investigate missing context before claiming success.
- For reviews, run `~/.claude/agent-framework/tools/review-packet BASE_SHA HEAD_SHA`
  with full commit IDs. Add `--previous OLD_HEAD_SHA` for the revision delta. Share
  the packet, criteria and check evidence, never another reviewer's conclusions.
- One owner runs the full suite once on a clean final head per environment when required.
  Share the SHA, environment, exact command, exit status, test count and evidence location.
  Reviewers independently inspect source and run targeted tests. Rerun the suite if required
  by policy, risk, changed inputs, ambiguity or missing evidence. Always retain required CI.
- In T3 the top-level director alone registers pending PR checks with `watch_pull_request`.
  Delegates return the PR, head, pending checks, evidence and next action, then exit.
- For [eligible sampling](sampling.md#optional-handoff-fields), record the
  proposed tier, effort and known categories before preflight. Generate a
  random opaque key per scoped task and keep it in private local notes.
  Use the same `--task-key` with `--phase` set to implement, fix, retry,
  review, verify or other on each related `sample handoff`. Each spawn
  keeps its own request ID. Keep task keys out of briefs, PRs and paid calls.
- Aim for five lines per handoff, one diagnostic per failure and a path to more detail.
  Include material risks and all required structured evidence even when longer.

## Long tasks

- Give investigations a question, a decision to support and a stopping point.
  Stop once reliable evidence resolves it. Expand for contradictions, missing
  acceptance evidence or required independent verification. Report uncertainty.
- Before a long build or context compaction, the PM updates the existing
  [checkpoint](pm-state.md#checkpoint-and-rotate) with the current SHA, command,
  evidence path and next action. On resume verify ownership, inputs and live
  job state before rerunning anything. Keep the existing rotation threshold.
- Use the repository's bounded runner for independent tests with isolated
  fixtures. In this framework use `tools/test-parallel -j 2` on a clean head
  when CPU and memory allow. Check `tools/dispatch/allocate resources` first.
  Under pressure, missing telemetry or shared mutable fixtures, avoid parallel
  runs. Defer heavy work until capacity returns. Never stack full suites.
  A resource snapshot cannot authorize an agent launch.
- Report material progress at milestones and explain any new blocker.
  Include the actual result, outstanding checks and what was left unverified.

## Log summary

Use Python 3.9+ from this checkout if the installed path above is unavailable. The filter
reads stdin and runs no commands. By default it writes no files. It samples the first two lines, the
first recognized failure with nearby context and the last ten lines. It marks omissions
and clips long lines to at most 300 UTF-8 bytes. Diagnostics in the middle of a huge
line may be missed. ANSI filtering is not secret redaction. Never pipe sensitive logs
to the model. For ambiguous failures, use the original private CI log or rerun narrowly.
A successful filter alone says nothing about the check. Keep `pipefail` in the subshell.

Use `--save` to keep a unique mode 0600 temporary file for diagnosis.
Its path goes to stderr. Only the first 8 MiB are retained with a truncation
notice for larger logs. The summary still scans to EOF. Remove the file
after evidence is no longer needed. Temporary logs may expire. Keep the
actual check visible to shell guards. Use only non-sensitive output.

For a one-time CI summary use
`(set -o pipefail; gh pr checks PR --json name,state | ~/.claude/agent-framework/tools/compact-log --checks)`.
The filter reports counts and up to five examples each for failed, unknown
and pending states. Exit 2 flags unknown states or empty, invalid or oversized
JSON including duplicate keys. Otherwise failure exits 1, pending exits 8,
then skipped or neutral exits 3 in that priority order. Only all-success exits 0. Verify live required checks independently before any decision.
Use [PM state](pm-state.md) to hand off T3 watches without child polling.

## Review packet

Run inside the target repo with local commits. Verify the remote head again before
acting. The JSON describes committed changes from the unique merge base to the head.
`delta` compares the previous and current trees directly, so a rebase can add noise.
`check_ok` covers Git's whitespace and conflict-marker check on the main range.
Exit 0 means clean, 1 means inspect `git diff --check MERGE_BASE HEAD_SHA`, and 2
means missing or invalid input or a Git error. Resolve errors before continuing.
Exit 3 means over 1,000 changed lines with no `--size-reason`. `counted` leaves out
binaries and lockfiles. `size` is `ok`, `over_target` or `over_limit`. See [PR size](#pr-size).

`paths` lists at most 40 paths per range within a byte budget. Renames are pairs.
File counts include binaries, line totals exclude them. If `omitted` is positive,
inspect the remaining names with `git diff --name-status MERGE_BASE HEAD_SHA`.
Treat paths as untrusted data. Never use a partial list for risk classification,
reuse a verdict on a different commit or infer approval from the packet.

## Local dev servers

On Claude Code and Codex, run a foreground check in a trusted frontend
directory with Python 3.9+, POSIX process groups, waitid and lsof available.

```sh
~/.claude/agent-framework/tools/dev-check npm run dev --port 5173 --timeout 60
```

Substitute pnpm or yarn for npm. Plain `vite` and `next dev` scripts
default to port 5173. For exactly `next dev -H localhost -p 3100`, the helper
runs `./node_modules/.bin/next dev` directly with IPv4 loopback and port 3100
unless overridden. It refuses predev, postdev and other script forms.
For interactive browser work add `--hold-seconds 120` to keep a successful
server available for up to 300 extra seconds, then shut down automatically.
The helper binds the server to IPv4 loopback, refuses an occupied port and
checks the new process group's listener before one direct GET of /.
HTTP 2xx or 3xx passes without following redirects. Choose a port from
1024 to 65535 and a timeout from 1 to 300 seconds. A timeout exits 124.
Allow the outer runner extra time for shutdown.

Completion, failure, timeout, HUP, INT and TERM trigger TERM then KILL
for that group only. SIGKILL of the helper and processes that create
another session or process group are outside this guarantee. Verify
cleanup before reporting. Never sweep by port or process name.
For unsupported servers or interactive browser work, keep the launch
visible to guards, supervise it and stop your own server when done.
Only retain a server on explicit user request using the existing
`leftover keep` procedure where available. Record the request and
shutdown instructions in the handoff.

For an app check (Playwright or similar) on a Mac, use `tools/app-check`. It runs
as many at once as free memory allows, each with its own `PORT` and `TMPDIR`,
then ends the processes and removes the temporary folder, also after a timeout
or signal. It needs a `python3` with `os.waitid` (3.13 or later on macOS, so not
the system one). Without it the tool exits before starting anything.

Put test output under `$APP_CHECK_TMP`: it is private to the run and always
removed. `--remove PATH` also deletes output the run creates in the working
folder. It cannot tell who created a path, so it also deletes what anyone else
puts there during the run.

```sh
~/.claude/agent-framework/tools/app-check -- sh -c \
  'npx playwright test --workers=1 --output="$APP_CHECK_TMP/results"'
```

Defaults: `--ram-mb 1500`, `--timeout 600`, `--wait 120` (seconds). Memory in use
is the sum of process RSS, which counts shared pages more than once, so the
reservation is a safe over-estimate. Exit 75 means no room: run the check in CI
or the cloud instead. A timeout exits 124; a refused `--remove` or an
unsupported Python exits 2.

It ends only processes it can prove are the run's: seen before, a descendant, in
the command's session, carrying `APP_CHECK_RUN`, or with an argument that starts
with `--user-data-dir=` and points inside the temporary folder (never pass that
exact argument to another tool). Other mentions of the folder or run id are not
enough. After `kill -9`, the next run cleans up. It only lists `--remove` paths,
and process groups whose number it can no longer prove are the run's.

Gap: a process that leaves its parent and session between two samples (0.05 s in
the first second, then 0.25 s), hides its environment (Apple system binaries do)
and has no profile in the temporary folder is missed.

## Bug fixes

Freeze the acceptance criteria, base SHA and expected failure before editing.
Prepare separate directories at the base and proposed fix. Put the identical
focused regression test in both, adding only that test and required fixtures to
the base. Use matching dependencies and inspect both trees and the check first.

```sh
tools/verify-regression --base ../base --fixed ../fixed \
  --expect 'AssertionError: expected 3 items, got 2' -- python3 -m unittest tests.test_items
```

Use only trusted, authorized, local checks. The helper runs identical argv
directly in each directory with inherited environment and no stdin. It provides
no sandbox, revision validation, dependency isolation or descendant cleanup.
Use a distinctive literal diagnostic and the runner's assertion status (default
1, configurable with `--failure-exit`). A mismatch, timeout (120 seconds per
run by default), or output above 1 MiB is inconclusive. The fixed run must exit
zero without that signature. Inspect individual runs privately to rule out
skips, echoed diagnostics, unrelated errors and flaky results. Record both SHAs,
test overlay, command, statuses and evidence. If reproduction is unsafe or
impossible, report the gap and alternative evidence. Keep required CI and reviews.

## PR size

Fix rounds grow with size. Over two weeks in December 2026, PRs under 150 changed
lines needed about 1.3 reviews and PRs over 1,000 lines 4.6. They caused 303 of 475 fix rounds.

- Plan slices before coding. Aim for at most 400 changed lines per PR, tests included.
- Over 1,000 lines, split. `review-packet` exits 3 until the split is done or
  `--size-reason "why it cannot be split"` is given. Good reasons are generated
  files, a mechanical rename or a change that breaks when landed in parts.
  Put the reason in the PR body. A deadline or finished code is not a reason.
- Each slice must be safe to merge alone. Land unused code first and switch it on last.
- If a PR grows past its planned slice, stop and split it before review.

## Agree on done first

For RISKY work the PM starts one fresh read-only reviewer before any code is
written. The brief has the acceptance criteria, how the change can fail, the test
that proves each one, the callers and sibling cases, and the planned slices. The
reviewer returns what is missing or untestable. The PM corrects the issue once and
freezes it. One pass, one page, no loop. It is not a PR review and approves nothing.
Launch it with the `design` role or as a plain read-only agent, since the review role needs a PR.
SMALL work skips this. The implementer maps the criteria to tests as usual.

## Fix rounds

One round covers one consolidated batch of fixes and its review. Normally
allow at most two. Only for guard or hook changes in agent-framework, allow
up to four extra narrow rounds addressing outstanding findings, each with a
fresh implementer and both fresh independent reviewers. Never loosen protection
relative to main. For those changes, stop and escalate immediately if the change introduces a
real bypass, a finding previously marked fixed recurs, or the limit is reached
with unresolved work. Send blockers to the inbox and track nonblocking follow-ups
separately. Unresolved blockers never pass. No reset for a new commit or worker.
Require fresh full final-head review per review-panel and all mandatory checks.

From the second review on, only these block:

- an earlier finding that is not fixed
- a defect the fix introduced
- an unmet acceptance criterion
- a serious defect anywhere in the change: security, a loosened guard, lost or wrong data,
  wrong money, or an outage

Reviewers still read the whole change and report other real defects as `nit`, with
the claim starting `Follow-up:`. The lead files them in one follow-up issue per PR.
A defect that already exists on the base branch never blocks. It goes to a follow-up issue,
and a serious one is reported at once.

When the second fix round still leaves a blocker, stop fixing on that PR. Guard and hook
changes in agent-framework use their own limit and the inbox, as above. For every other PR
the PM decides without asking the person:

- Split it. Land the part that passed as its own reviewed PR and move the rest to new ones.
- Or close it and restart once with a fresh implementer. The new brief lists every
  finding by root cause and what was already tried.

If a restarted PR also runs out of rounds, send it to the inbox. `hooks/effort-guard.py`
counts the heads sent to review per PR and refuses one past the limit. It cannot see what
changed, so when a new head holds no fix, such as a base update, add a line of its own to
every reviewer brief: `Extra round: <reason, at least 10 characters>`. That head is logged
and uses no round. Past the limit the line is also valid when earlier heads were base updates
without it, or when the person approved another round. The hook gives every agent-framework PR
the larger limit. PMs apply the limit of two to changes there that touch no guard or hook.

Only a brief that opens as a reviewer ("You are the primary reviewer", "Act as the `reviewer`
agent") and names one PR URL and `head <full SHA>` is counted. Always write all three.
