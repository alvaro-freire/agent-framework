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

### Optional handoff fields

Use one random opaque `--task-key` across a task's original launch, fixes,
retries, reviews and verification. Generate a fresh key for unrelated work.
Use 1–256 ASCII letters, digits, underscores, dots, colons, percent signs
or hyphens, starting with a letter, digit or underscore. With a key, supply
`--phase implement|fix|retry|review|verify|other`. The default matches implement
and review roles and is other otherwise. Without a key the launch stays
unlinked. Only the key hash and phase are saved alongside the request hash,
in local `task_links`. Both stay out of wrapper input and provider state.

For director bookkeeping put the key and phase after any child ID, then
the following optional flags in table order before the final `--pm-only`.
Choose only what is known before handoff. These categories **are sent to
providers** on paid predictions. Omit unknowns. Never classify sensitive
work, even as elevated. Use the local sensitive skip below.

| Flag | Allowed values | Meaning |
| --- | --- | --- |
| `--task-kind` | feature, bugfix, refactor, docs, test, review, research, design, coordination, other | Main activity |
| `--file-band` | none, one, few, many | Expected files touched, few means 2–5 |
| `--spec-clarity` | clear, partial, unclear | Acceptance criteria |
| `--tests` | present, absent, unknown | Existing relevant coverage |
| `--familiarity` | low, medium, high | Prior familiarity with this area |
| `--dependencies` | none, few, many | External dependencies, few means 1–3 |
| `--prior-attempts` | none, one, multiple | Earlier attempts on this task |
| `--sensitivity` | ordinary, elevated | Consequences of errors for eligible work |
| `--reasoning` | low, medium, high | Expected reasoning depth |
| `--verification` | none, manual, automated, both | Planned checks |

### Recording and recovery

The private executable `~/.claude/dispatch/clef-shadow` opts into
[paid comparisons](dispatch.md#paid-prediction-opt-in). The helper claims the
hashed ID before invoking it, suppresses wrapper output and records unavailable
when no trial was created. Shadow rejects inputs above 4096 bytes and
provider requests above 2048 bytes before spending. For a size rejection,
check local coverage and missing predictions, then continue without retrying. Wrapper completion does not guarantee a prediction.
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
