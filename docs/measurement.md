# Measuring managed child work

Run locally with Python 3.9+ from the framework checkout. No network, launches,
spend or database migration. Keep the linkable JSON output private.

```sh
tools/dispatch/measure | python3 -c 'import json,sys; print(json.load(sys.stdin)["by_outcome"])'
tools/dispatch/measure --catalog "$HOME/.claude/dispatch/verified-tiers.json" \
  --closed-tasks "$HOME/.claude/dispatch/closed.json" \
  --since 2026-12-10T00:00:00Z --until 2026-12-17T00:00:00Z
```

All flags are optional. The first command measures available history from
1970 UTC through now. The second uses a verified [allocation tier map](allocation.md)
appropriate to that period and a private JSON array of unique task hashes.
Use mode 0600 for both. Supply a task hash from the report only after confirming
the task has finished and all in-scope child assignments were recorded.
Recheck this list for each snapshot, especially after further work.
Unknown closure hashes fail. Use `--db` and `--t3-db` to replace the
decisions.sqlite3 and statev2.sqlite defaults. Extra transcript homes use
repeatable `--claude-dir` and `--codex-dir` as in [token usage](t3-token-report.md).

## Scope

Reuse one opaque `--task-key` in [sample handoffs](sampling.md) across the
initial implementation, corrections, retries, reviews and verification.
Use one primary implement phase. Label correction and implementation retry
assignments fix and retry. Use review or verify for repeated checks. The
implementation subtotal includes implement, fix and retry. Delivery includes
every linked phase, including other. Never add those subtotals together.
Repeated attempts and follow-up runs within a child already contribute through
its events. These counts alone do not identify a correction.

The population includes all non-synthetic trials and gaps for recorded task
links without a successful sample. Historical ungrouped trials appear individually
with null task and partial totals. Unknown links cannot establish task counts.
The half-open window filters events only. Every attributed event must fall
in a run or, if runs are absent, a delegation. A child reused across assignments,
multiple links and sessions shared with another thread cannot supply unique
usage. Mirrors deduplicate as in the token report. Null usage means unavailable.
Context sums uncached input, cache reads and known cache writes. Total adds
output once. Missing write metrics stay counted separately.

Complete requires explicit closure, exactly one primary implementation,
known outcomes, closed spans in range, measured nonoverlapping runs, linked
sessions with usage and no recorded gaps. This describes observed managed
children. Missing transcript events, unrecorded launches, provider-internal
retries, unrelated continuations and copied history across session IDs can
still distort totals. This excludes parent and external CI costs unless linked.
Database snapshots and logs can change during measurement.

The primary outcome is retained. Any failed implementation attempt puts the
group in failed, even after recovery. An initial first_pass with implementation
fixes, retries or rework becomes rework. Reviewer outcomes describe reviewer
work only. Outcome buckets sum observed tokens including partial evidence
and separately sum complete groups. Never add those numbers or combine
overlapping windows. These are descriptive observations, see [evaluation](evaluation.md).

## Attribution

New allocations record the requested instance and model fingerprints, vendor,
explicit vendor and instance pins, balancing or constraint reason, tier and effort
locally alongside the candidate. Missing launch history stays null. Baselines
and suggestions cannot substitute for execution. Fingerprints use the first
32 hex characters of SHA-256. No raw identifiers are needed in the report.

Each started T3 run can provide a selected configuration. The executed field
requires a measured run and consistent in-span transcript evidence. Claude
assistant messages report a model with unknown effort. Codex turn context
reports model and optional effort as seen by the client. Neither establishes
server-side routing. The instance comes from T3. Multiple conflicting observations
leave execution unknown. A tier requires a unique exact instance and model match
in the supplied verified catalog. Missing or ambiguous mappings remain unknown.
Adherence compares known fields to the request and requires all four for
a match. Differences do not establish a fallback cause, which stays unknown.
