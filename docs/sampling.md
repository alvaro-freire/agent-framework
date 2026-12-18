# Managed handoff sampling

Use the original random request ID from a [managed spawn](allocation.md).
Before preflight note the tier and effort you would choose. After the host
confirms handoff **and** release succeeds, run this once for a non-sensitive
launch on the allocation host. The flags attest to those two checks. The
allocator tracks no per-candidate release receipt. Include the exact child
thread ID when known, including any percent escapes. Otherwise omit that option.

These PM examples use a final `--pm-only` for director bookkeeping. It verifies
the stored candidate role. Omit it for all other roles. Reconciliation counts
as own work, as do raw JSON sampling commands.

```sh
~/.claude/agent-framework/tools/dispatch/sample handoff REQUEST_ID --released --non-sensitive --scope single --complexity moderate --parent-tier top --parent-effort medium --child-thread-id CHILD_THREAD --pm-only
```

The helper looks up role and risk locally. Scope is single, multi or cross_repo.
Choose routine, moderate or novel for complexity. The aliases simple and
complex map to routine and novel. Choose small, normal or top and low,
medium or high for the parent proposal. Never supply briefs or credentials.
The private executable `~/.claude/dispatch/clef-shadow` opts into
[paid comparisons](dispatch.md#paid-prediction-opt-in). The helper claims the
hashed ID before invoking it, suppresses wrapper output and records unavailable
when no trial was created. Wrapper completion does not guarantee a prediction.
Keep working regardless of the result. Never retry a paid attempt or use
a prediction for routing. Never sample joins, queues or missing IDs.

For sensitive work, abandoned handoffs or an unavailable sampler use one
local skip instead. If a trial exists, record the actual outcome even after
a wrapper failure. Use first_pass, rework or failed per the [guide](dispatch.md).
Omit unknown token counts.

```sh
~/.claude/agent-framework/tools/dispatch/sample skip REQUEST_ID sensitive --pm-only
~/.claude/agent-framework/tools/dispatch/sample outcome REQUEST_ID rework --tokens 8200 --pm-only
~/.claude/agent-framework/tools/dispatch/sample reconcile
~/.claude/agent-framework/tools/dispatch/sample reconcile --apply
```

Reconciliation lists hashed candidate keys with missing trials, pending
dispositions and confirmed failures. It opens the local T3 projection
read-only and never contacts the wrapper. Only `--apply` records failures
for a unique child link with one finished failed delegation and one finished
failed initial run. All other cases need explicit evidence and the original
request ID. A completed run alone says nothing about first-pass quality.
No command backfills predictions. If interrupted after claiming a request,
check coverage and use skip unavailable for a missing trial.
