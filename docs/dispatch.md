# Shadow dispatch

For live managed launches use [subscription allocation](allocation.md). The commands below remain observational.

Start with the [T3 activity report](t3-dispatch-report.md) for retrospective
coverage of Claude and Codex. The local Python policy proposes one action
without launching agents, invoking an API, changing permissions or reserving
capacity. Existing [routing rules](model-routing.md) and host constraints win.
Use the same approved LiteLLM aliases for API work. A suggested alias never
selects a native subscription, vendor or account.

## Try a decision

From the checkout, send one JSON object per command. Use a disposable HOME
for examples so they stay out of real measurements.

```sh
(
  export HOME="$(mktemp -d)"
  d=tools/dispatch/agent-dispatch
  echo '{"request_id":"a","instance":"example","role":"implement","effort":"medium"}' | "$d" decide
  echo '{"request_id":"a","result":"accepted","fresh_tokens":1024,"elapsed_ms":5000}' | "$d" outcome
  echo '{"instance":"example","state":"throttled"}' | "$d" capacity
  echo '{"request_id":"b","instance":"example","role":"implement"}' | "$d" decide
  "$d" summary
)
```

- `decide` takes a unique `request_id`. Replays return the original decision
  even after a reset. Use a new ID for a new attempt. Reserve `attempt:`,
  `t3:` and `native:` prefixes for hook attempts and T3 history respectively.
  Optional metadata includes `parent_id`, `instance`, `surface` (cli/root/t3/native),
  `effort`, `vendor` and `risky`. Use opaque IDs without task content.
- Roles are status (tool), extract (fast), implement (default), design
  (architect), debug (reasoning), review (code-review) and unknown (manual).
  A caller may assert `duplicate` only for matching pending work,
  `warm` only for a still-eligible owner and `verified_failure` only after
  reproducing an implementation failure. Risky non-review actions need manual
  policy evaluation. No automated fallback is granted.
- A review needs `fresh:true`, `vendor` and `author_vendor` (claude/codex/cursor).
  `lens` defaults to primary. Adversarial requires `risky:true`. A same-vendor
  primary, unknown vendor or exception requires separate panel verification.
  Reviewers never join another slot. Validate head, policy, evidence and
  independence separately before merging.
- `capacity` accepts explicit per-instance signals only. Use `throttled`
  with `until` as Unix seconds from retry guidance (60 seconds by default),
  or `exhausted` for a hard limit. Both recommend queueing. At expiry
  `probe-due` still queues while one designated owner checks recovery. Record
  `available` only after confirmation. The latest signal replaces the prior
  one. Earlier history has unknown capacity. Never infer account ownership
  from transcript paths. The caller owns wake-ups, reconciliation and retries.
- `outcome` records each of started, blocked, failed, cancelled, accepted and
  reopened once per request. Supply optional nonnegative `fresh_tokens` and
  `elapsed_ms` once at completion. An accepted change can later reopen.
  `summary` groups decisions by source and outcomes by result. Keep hook
  attempts, historical launches and CLI experiments separate in totals.

## Optional Claude observation

The installer leaves settings unchanged. For a trusted reviewed checkout,
the operator can append this entry to the existing Claude
[`PreToolUse` array](https://code.claude.com/docs/en/hooks#pretooluse).
Preserve all guards. Remove just this entry to stop collection.

```json
{
  "matcher": "^(Agent|Task|mcp__t3-code__delegate_task|mcp__t3_code__delegate_task|mcp__t3_code_direct__delegate_task)$",
  "hooks": [{
    "type": "command",
    "command": "\"$HOME/.claude/agent-framework/tools/dispatch/agent-dispatch\" observer",
    "timeout": 2
  }]
}
```

Verify the checkout path, then check `summary` after a benign launch.
This observer always exits silently, including on malformed input and storage
contention. It records attempted launches by session and tool-use ID. A guard
may still deny them. Pinned effort, effective route and native account stay
unknown when absent. Never infer actual launches from these rows. Inspect
each host independently for missing coverage.

## Evaluate

SQLite state lives under `~/.claude/dispatch/` in a private directory. It holds
timestamps, hashed identifiers, categorical options and counters, without
briefs, raw models, paths or tool responses. Hashes are linkable pseudonyms.
Keep the database private. Archive or remove it between trials with collection
stopped, then restore confirmed capacity signals.

Compare a week of the current workflow to compact handoffs in comparable work.
Record blocked minutes, fresh input per accepted change, allowance movement by
window, p90 time to green and seven-day reopens. Include failed attempts.
Test preflight separately from low-risk routing. Consider expanding only after
15% lower median fresh input, improved allowance or blocked time, at most
10% worse p90 and no observed quality loss. Stop on any gate bypass. Keep the
baseline when the sample is inconclusive.
