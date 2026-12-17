# Local token usage for T3 children

Run from the framework checkout with Python 3.9+.

```sh
tools/dispatch/t3-token-report --since 2026-12-16T18:08:00Z --until 2026-12-16T20:56:56.841Z
```

The default JSON summary has fixed categories. Add `--details` for one row per
child thread and `--shadow-db PATH` to join linked trial IDs from
`child_links`. The join uses the same 32 hex characters of SHA-256 as dispatch.
For `reused_thread` (multiple lifetime delegations, even outside the window),
the report withholds trials, head and slot. Thread identity alone cannot
attribute usage to a specific assignment. Child and immediate parent hashes
are stable and linkable. Keep reports private.

The tool opens local SQLite databases read-only and scans matching JSONL files
under `~/.claude/projects`, `~/.codex/sessions` and `~/.codex/archived_sessions`.
To include other authorized local homes, append repeatable flags such as
`--claude-dir "$HOME/.claude-second" --codex-dir "$HOME/.codex-second"`.
Use the home containing `projects` or `sessions`. The report deduplicates
resolved paths and counts distinct linked sessions lacking matching files
for active children in `diagnostics.sessions_without_files`. This excludes
children without a known session link. `missing_extra_homes` counts
explicitly requested home directories missing per provider.

It makes no network requests. Times require offsets. The window includes the
start and excludes the end, which defaults to now. Event time determines
usage, even for an older delegation. SQLite and live logs can change between
reads.

## Accounting

- T3 subagents identify children. Provider threads and native task references
  link them to sessions. The report counts overlapping delegations and runs,
  including open ones. Work completed exactly at the start is excluded.
  A null start skips interval counting and increments `unstarted_intervals`.
  Malformed projection timestamps skip the affected interval or attempt
  and increment `invalid_timestamps`. Independently timed usage still counts.
  Follow-up runs have ordinal greater than one. Repeat attempts have
  attempt ordinal greater than one and start in the window.
  Neither count identifies the reason, provider-internal retries or rework
  launched on a new thread. All observed usage contributes, including follow-ups.
- Review delegations use the anchored T3 prompt prefix
  `Act as the review sub-agent for `. Review usage is a subset of usage for
  children whose entire delegation history matches. Other phrasing and mixed
  threads are excluded from this subset. Follow-up work can change purpose.
  With a shadow database, a single-delegation review child with one linked trial and
  a known primary or adversarial slot contributes to `linked_review_heads`.
  `review_rounds` counts distinct commit heads only when all active review
  children have one overlapping review delegation and one such link and
  no other review delegations overlap. Otherwise it is unknown. This groups
  both slots together and cannot distinguish repeated panels on the same
  commit. Links describe the recorded assignment, not a verified verdict.
- Each session contributes once across matching files. The earliest event per
  Claude message ID or Codex cumulative token total wins, including records
  before the window. Codex uses the last request's counters. Resets that
  reuse cumulative totals, changed streaming records and copied history under
  different session IDs can affect estimates.
- Context sums input across calls, including repeated context. Claude reports
  uncached input, cache reads and writes separately. Codex input includes
  cache reads. Its remainder counts as uncached and any writes are unknown.
  `known_cache_write` sums reported writes only. Check
  `events_without_write_metric` before interpreting a zero. Total equals
  context plus output. Reasoning already included in output is counted once.
- Null usage means no attributable measurements. Sessions shared across
  threads contribute once to `unattributed_shared` outside the attributed
  total and may include root activity. Missing logs, unresolved references,
  unsupported providers, incomplete events and absent attempts limit coverage.
  Diagnostics count unreadable files and malformed candidate records across
  scanned sessions, including history. They cannot detect all missing events.
  Measured children have at least one observation. Their totals can be partial.

## Vendor totals

`by_vendor` groups active children once by lifetime provider evidence from
delegations, provider threads and runs. Conflicting evidence goes to `mixed`,
missing or unsupported evidence to `unknown`. Each bucket includes the same
measured usage fields as the overall total. Shared usage remains outside.
Native children without runs can still contribute measurements.

Fresh and continued runs have ordinal one and above one respectively. Missing
or invalid ordinals count separately. Completed and failed are observed run
statuses for overlapping runs at read time. Other statuses, including open
runs and missing status fields, count as `other_runs`.

Outcomes count children once, independently of run count or status. They use
the current recorded `first_pass`, `rework` or `failed` result for a single
linked non-synthetic trial on a single-delegation child. Without that evidence
(including when omitting `--shadow-db`) the outcome is unknown. A continuation
alone says nothing about rework. Overlapping windows can include the same
child and trial.
