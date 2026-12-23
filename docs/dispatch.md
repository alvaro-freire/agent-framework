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
- Roles are status (tool), extract (fast), implement (default), design,
  pm and director (architect), debug (reasoning), review (code-review) and unknown (manual).
  A caller may assert `duplicate` only for matching pending work,
  `warm` only for a still-eligible owner and `verified_failure` only after
  reproducing an implementation failure. Risky non-review actions need manual
  policy evaluation. No automated fallback is granted.
- A review needs `fresh:true`, `vendor` and `author_vendor` (claude/codex/cursor).
  `lens` defaults to primary. Adversarial requires `risky:true`. A same-vendor
  primary, unknown vendor or exception requires separate panel verification.
  Reviewers never join another slot. Validate head, policy, evidence and
  independence separately before merging.
- `capacity` accepts explicit per-instance signals only. Exclude a confirmed
  saturated model from the launch catalog without marking its entire instance
  unavailable. Local CPU and RAM queues also stay out of `capacity`. Use `throttled`
  with `until` as Unix seconds from retry guidance (60 seconds by default),
  or `exhausted` for a hard limit, with `until` when the notice gives a reset
  time. Both recommend queueing. At expiry
  `decide` still answers `probe-due` and queues while one designated owner checks recovery. Record
  `available` only after confirmation. With [resource admission](allocation.md#resource-admission-on-macos),
  the allocator can confirm an elapsed throttle from a newer successful T3
  run on that instance. With or without it, `allocate` frees an exhausted instance once
  its `until` has passed. Without `until` only explicit `available` clears exhaustion. A
  later report without `until` keeps a known reset time. An `until` that is not
  in the future counts as missing. A throttle
  on an exhausted instance is kept apart. If it ends after the quota reset, the
  instance is then throttled and needs the usual recovery. Otherwise it adds nothing.
  A wrapper that pins `dispatch.py` must be re-pinned to the reviewed file
  digest when deploying this change.
  The capacity CLI allows a bounded wait for concurrent allocations at
  database initialization and write time. It timestamps each signal before
  waiting. For each hashed instance the database tracks the latest explicit
  exhaustion and availability separately. Delayed exhaustion still blocks a
  newer throttle, even after passive recovery, unless explicit availability
  superseded that exhaustion. Delayed availability cannot clear a newer signal.
  Explicit signals in the same second follow write order. Legacy exhaustion
  is retained. Legacy availability could reflect passive recovery, so it
  cannot disprove a delayed exhaustion report.
  Earlier history has unknown capacity. Never infer account ownership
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

## Compare decisions

`tools/dispatch/shadow` is separate from launch and review. For a local
experiment with no network or credentials, run the following in a scratch home.

```sh
(
  export HOME="$(mktemp -d)"
  d=tools/dispatch/shadow
  echo '{"request_id":"a","role":"extract","risk":"small","scope":"single","complexity":"routine","parent":{"tier":"small","effort":"low"}}' | "$d" request
  echo '{"request_id":"a","source":"jev","choice":{"tier":"normal","effort":"medium"}}' | "$d" import
  echo '{"request_id":"a","result":"rework","tokens":2100}' | "$d" outcome
  "$d" report
)
```

- `request` records the allocator's role tier at medium effort and the
  parent's independent proposal. Output contains only state and fixed typed
  questions for [decision models](https://developers.cloudflare.com/workers-ai/concepts/decision-models/).
  Use implement, extract, design, debug, pm, director or review,
  risk small or risky, scope
  single/multi/cross_repo, complexity routine/moderate/novel, tier
  small/normal/top and effort low/medium/high. Set `"synthetic":true`
  for a probe excluded from reports. Spend limits still apply.
  Optional [handoff categories](sampling.md#optional-handoff-fields) are
  top-level state fields in snake_case, e.g. `"file_band":"few"`.
  Task keys and phases are accepted only by the local sampler.
  For real launches, optionally include `child_thread_id` on the local
  request to link [measured usage](t3-token-report.md). Only its hash is
  saved in a separate table. Neither the ID nor its hash goes to providers.
  Keep the same fields on replay. Linked allocator IDs must match both
  role and risk. Review reservations also store the slot and a hash of
  the lowercase head locally for grouping usage by revision. Neither
  field goes to providers. Existing candidates migrate as small risk
  with unknown revision and slot. The migration adds columns in place.
  On rollback an old allocator's positional candidate insert fails, so
  coverage and sampling are unavailable until upgraded again. Keep the
  database to preserve spend reservations.
- Before outcome, `import` a normalized choice from clef or jev, or run
  `predict` with just `request_id` and `source` to call the provider.
  One prediction per source per child. Identical records replay, conflicts
  fail. Never send a brief, model, instance, account or credential on stdin.
- `outcome` records first_pass (accepted without changes), rework (accepted
  after fixes) or failed. Optionally supply observed total child tokens
  including fixes, omitting unknown counts. Final outcomes are immutable.
- `report` compares each source against local policy. Either tier or effort
  differing counts as disagreement. Samples include pending outcomes,
  measured counts known token totals. Each source shares the same actual
  launch outcomes. Don't sum across sources or infer how an alternative
  would have performed. Unresolved counts attempts without predictions.
- `allocations` groups allocator calls by UTC day, role, action and reason.
  Unknown role text is discarded. Spawns are reservations, not confirmed
  handoffs. From upgrade, all spawns including pins enter `coverage`
  when local tracking succeeds. It groups candidates by reservation day,
  role and status. External requests have no reservation. A status
  of `requested` records a matching real request, `skip:REASON` records an
  [explicit skip](allocation.md#optional-shadow-sample-after-handoff) and
  `unsampled` means neither has been recorded. Tracking starts on upgrade.
- `missing` counts real requests with no suggestion row per provider, including
  unused providers, failures before reservation and weekly blocks. `failures`
  counts distinct real request/source pairs per reason since upgrade. A
  `weekly-cap` block takes no reservation. A `daily-spend` check failure
  or `provider` failure leaves an unresolved reservation. Crashes can leave
  unresolved rows without a known cause. These counts overlap.
  Keep `~/.claude/dispatch/decisions.sqlite3` private and persistent. It
  contains hashed IDs, categories, counts and the spend reservation history.

For offline Jev comparisons, independent checks and delayed outcomes, see
[Evaluating Jev](evaluation.md).

### Paid prediction opt-in

Only `predict` can contact a provider. Set `SHADOW_LIVE=1` for that process
and provide credentials through the private environment. For Clef Flash
use `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` and `SHADOW_CF_MODEL`
(full Workers AI ID). For Jev use `TYPESAFE_API_KEY` and `SHADOW_JEV_MODEL`
(System One selector). Verify the intended product and pricing before enabling.
Both use fixed HTTPS destinations with no redirects. A private operator
wrapper can run `request` and then `predict` for the same ID after handoff,
with `outcome` passed through unchanged. No wrapper is installed by default.

Use [managed sampling](sampling.md) to derive role and risk from a spawn.
Re-pin the private wrapper to reviewed tool digests after upgrades.

The shared host limit is $3 per rolling seven days. The default reservation
is $0.01 per live attempt. Only a private wrapper with a verified mapping
and current input-only prices should set `SHADOW_TYPED_RATES=1` for
`predict` and `report`. This adds a $1.50 rolling limit per provider.
Clef at $0.038 and Jev at $0.042 per million input tokens reserve $0.000156
and $0.000173 respectively, rounding 4,096 tokens up to whole microdollars.
The serialized request is limited to 2,048 bytes. Revert to the default
if the mapping, rates or free output terms change.

For flexible sharing, set `SHADOW_BORROW=1` alongside `SHADOW_TYPED_RATES=1`
in the private wrapper for both `predict` and `report`. Each provider can then
use up to $2.25 of the same $3 rolling pool, protecting $0.75 for the other.
Without typed rates the borrowing flag has no effect. Removing it restores
the typed $1.50 cap immediately. Existing reservations remain until expiry,
including any made under a less restrictive policy.

The report's `budget_policy` shows whether borrowing is enabled and the
protected share per source. For each provider `above_half_microusd` shows
usage over $1.50, including earlier reservations regardless of policy.
`spendable_microusd` is the smaller of source and shared balances before
the daily check. Neither the daily check nor the shared weekly limit changes.

The report's `budget` gives used, limit and remaining microdollars for
each source and the shared pool. Both limits must cover the attempt.
Old reservations without a stored cost still count at the full cent.
After reserving locally the tool runs the engineering-platform daily
spend check with `--record` for that same amount. Any failure stops the call. A failed check,
timeout or crash can consume a reservation. Never retry a missing prediction
under another ID. Keep the same HOME and database throughout the experiment.
