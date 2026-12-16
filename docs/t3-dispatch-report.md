# T3 dispatch coverage

Run with Python 3.9+ and SQLite 3.35+ from a checkout with the [dispatch tools](dispatch.md).
The source defaults to `~/.t3/userdata/statev2.sqlite`, opened read-only. Use `--db`
for another local T3 v2 snapshot. This tool sends nothing over the network.

```sh
~/.claude/agent-framework/tools/dispatch/t3-dispatch-report \
  --since 2026-12-09T23:00:00Z --until 2026-12-16T13:36:59.236Z
```

Pass timestamps with offsets, at most milliseconds. The start is included, the
end excluded (default now). JSON totals group local Claude and Codex activity
by vendor and stable hashed provider instance. An instance need not correspond
to one seat, user or allowance. Missing counter keys mean zero.

- `launches` counts T3 request events by `requested_at`, including retries, queued
  work and continuations. Delegated threads use the T3 thread prefix or linked
  child ID. Native children count separately by `started_at`. App-owned child
  records supply metadata only. These counts do not measure unique conversations.
- `effort` reflects requested options. `roles` matches only standard T3 review,
  implementation and design prefixes in the first 48 characters of the
  delegation prompt, linked by child thread and one matching start within
  one second. This heuristic does not establish risk, author identity or review
  eligibility. Other roles and absent effort stay unknown.
- `errors` counts distinct runs with failed error items updated in the interval,
  even for runs requested earlier. A message containing “out of credits” takes
  precedence over “rate limit”, then other errors. A match cannot identify
  the plan or prove that a shared allowance is exhausted.
- `elapsed_ms` sums elapsed time for the `finished` subset that ended inside the
  window. It includes queue and wait time. Concurrent work overlaps.

For the live pilot add `--shadow` with `--since` set to the pilot start.
This records observations in the local dispatch store under
`~/.claude/dispatch/` using the request timestamp. IDs use `t3:<run_id>` or
`native:<subagent_id>` before hashing. Repeating an overlapping window reuses
the first recorded decision. A partial ingestion can be retried. No capacity
updates, provider switches, spawns or checks are triggered. Historical data
cannot reconstruct past quota states. Keep historical comparisons read-only.
Claude hook attempts and observed T3 requests use different identifiers and
can overlap. Compare the sources separately, never add their totals.
