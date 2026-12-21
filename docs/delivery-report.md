# Daily implementation outcomes

Run `tools/dispatch/delivery-report` locally for one finished UTC day. It reads
private files only, never contacts providers and has no routing authority.
Use owner-only regular files in a private directory. Keep hashes and source
exports private. Only the daily summary is aggregate.

## Closure ledger

Maintain one JSON object per line for each explicitly closed implementation,
including rejected work. The example uses illustrative hashes and UTC timestamps.

```json
{"task":"abcdef0123456789abcdef0123456789","scope":"implementation","closed_at":"2026-12-10T12:00:00Z","accepted":true,"fully_linked":true,"first_pass":false,"issue_at":"2026-12-09T12:00:00Z","pr":"0123456789abcdef0123456789abcdef","merged_at":"2026-12-10T11:00:00Z","review_rounds":2,"regression_7d":null,"checked_at":null,"human_interventions":1}
```

- Use a single task per implementation and at most one distinct PR per task.
  Use the task hash from [measure](measurement.md) or the first 32 lowercase
  SHA-256 hex digits of the original opaque task key. Hash the canonical PR
  URL the same way. No URLs, issue text, identities or extra fields.
- `closed_at` is final acceptance or rejection. Require explicit evidence for
  both `accepted` and `fully_linked`. Set the latter true only after reconciling
  all managed launches, including fixes, retries, reviews and verification.
  Unlinked work can still contribute delivery evidence. Reopen by removing
  the closure until confirmed again. Identical repeats collapse. Conflicting
  duplicates, shared PRs or invalid data stop the report.
- Use null for unknown optional evidence. Record `first_pass` for accepted
  tasks completed without corrections. A recovered failure may be accepted
  but cannot be first pass. Count distinct review rounds per PR (parallel
  slots on one round count once) and human interventions per closed task.
  Zero means checked. Use null for absent PR, review or merge evidence.
  Record creation time of the originating issue in `issue_at`.
- After seven full days from merge, update the row in place with a boolean
  for a confirmed regression during that window and UTC `checked_at`.
  Leave both null until evidence covers the whole window. Rerun past days
  as follow-up matures. Do not infer success from silence.

## Two-pass accounting

From the checkout use a fresh private directory for each snapshot. Set the
cutoff after the latest closure and follow-up. Supply the same full observation
window to both measure passes, including all earlier implementation work.

```sh
set -eu
umask 077
snapshot=$(mktemp -d)
ledger="$HOME/.claude/dispatch/closures.jsonl"
asof=$(date -u +%Y-%m-%dT%H:%M:%SZ)
tools/dispatch/measure --until "$asof" > "$snapshot/index.json"
tools/dispatch/delivery-report --measure "$snapshot/index.json" --closures "$ledger" \
  --as-of "$asof" --closed-tasks > "$snapshot/closed.json"
tools/dispatch/measure --until "$asof" --closed-tasks "$snapshot/closed.json" > "$snapshot/measure.json"
tools/dispatch/t3-dispatch-report --since 2026-12-10T00:00:00Z --until 2026-12-11T00:00:00Z > "$snapshot/events.json"
tools/dispatch/delivery-report --measure "$snapshot/measure.json" --closures "$ledger" \
  --as-of "$asof" --day 2026-12-10 --dispatch "$snapshot/events.json"
```

`--closed-tasks` emits a **private** JSON array of fully linked confirmed
hashes present in the first export. Never publish this intermediate result.
After use remove the snapshot according to local retention policy.
Omit the events command and `--dispatch` if provider data is unavailable.

## Reading the summary

The cohort uses closure day. Each metric shows eligible, known and missing
counts. Totals and arithmetic means use known values only, with null for no
observations. The boolean means are rates. First pass uses accepted tasks,
review rounds use recorded PRs, issue-to-merge hours use recorded merges,
and regressions use mature merges only. Immature merges are counted separately.
Human interventions cover all closures.

Implementation token means include only complete accepted groups, summing
implementation, fixes and retries once. Delivery tokens use the same complete
cohort and include all linked phases, including review and verification.
Never add the two totals. Both exclude unlinked parent costs. [Measurement limitations](measurement.md#scope) apply.
`accepted_without_measure` counts absent groups. Snapshot counts for unlinked
trials and groups without closure span the export and cannot be assigned to
a day. A ledger cannot establish coverage of work missing from both inputs.

Optional [exhaustion counts](t3-dispatch-report.md) cover all recorded runs
by provider in the exact UTC day, independently of the closure cohort.
No file gives null. An absent provider has no observed bucket.

## Task outcomes

Run `tools/dispatch/task-outcomes` for all recorded history in the local
decisions.sqlite3 database. Use `--db PATH` for a different snapshot. Optional
`--closures PATH` joins the private ledger above. The command opens SQLite
read-only and returns only aggregate counts. Keep them private.

- Each linked implementation group has one initial assignment, lacks one,
  or is ambiguous (multiple initials, inconsistent candidate role, skipped
  link or phase mismatch). Synthetic trials and review-only work are excluded.
  Fix, retry and pending counts overlap these groups and count tasks once.
  A task is pending if any unskipped implementation link lacks a trial or
  result. A terminal skip (unavailable, abandoned or sensitive) makes the
  group ambiguous. Other unresolved links can still keep that group pending.
  Coverage counts individual trials or candidates and can overlap pending tasks.
- Initial assignment results use only unique initials. The narrower
  `first_pass_without_followup` excludes observed fixes and retries. Missing
  links can hide work. Neither count establishes delivery.
- Delivery is null without a ledger. For unique initials only, count accepted
  and rejected fully linked closures, separating absent, incompletely linked
  and conflicting evidence. An explicit first pass contradicting a recorded
  failure, rework, fix or retry is counted as conflicting. Pending assignment
  outcomes alone cannot invalidate explicit closure evidence. First pass and
  unknown first pass are subsets of accepted. The report cannot infer outcomes
  for work outside the snapshot or establish that a ledger is complete.
