# Evaluating Jev against local dispatch

## Today — measure observed work

Run from the checkout. The evaluator reads the existing private database
(`--db` overrides it) in read-only mode. No provider, spend or launch is involved.

```sh
python3 -B tools/dispatch/evaluate | python3 -m json.tool

# Optional private annotations and a single measured window
(
  set -eu
  umask 077
  dir="$HOME/.claude/dispatch"
  report=$(mktemp "$dir/window.XXXXXX")
  trap 'rm -f "$report"' EXIT
  python3 -B tools/dispatch/t3-token-report --details \
    --shadow-db "$dir/decisions.sqlite3" \
    --since 2026-12-10T00:00:00Z --until 2026-12-17T00:00:00Z > "$report"
  python3 -B tools/dispatch/evaluate --tokens "$report" --evidence "$dir/evidence.jsonl"
)
```

Choose the window explicitly. The denominator is **all non-synthetic trials**
in the database at read time, even those outside the token window, including
external requests. A trial is a sampled request, potentially a retry. See
[`shadow coverage`](dispatch.md#compare-decisions) for unsampled reservations.
Record snapshot time, checkout revision and window locally to reproduce a run
against the same inputs. Live records can change.

Within each role/risk group, `all` is partitioned into `agree`, `tier` only,
`effort` only, `tier_effort` (both differ), `missing` (no Jev row) and
`unresolved` (row without choice). Prediction coverage is the first four
trial counts divided by all trials. Each bucket reports observed first_pass,
rework, failed and pending. Report pending separately and use completed trials
as the denominator for outcome rates. Disagreement measures proposal differences
only. Neither a recorded baseline nor a suggestion proves what ran or how
another action would perform. Missingness and difficulty can differ by bucket.

### Optional private evidence

Maintain one current JSON object per line, outside Git, file mode 0600 under
the private dispatch directory. Replace the row when follow-up arrives. Use
`trial` equal to the first 32 lowercase hex characters of SHA-256 of the exact
UTF-8 request ID. For example, compute this locally without shell history.

```sh
python3 -c 'import getpass, hashlib; print(hashlib.sha256(getpass.getpass("Request ID ").encode()).hexdigest()[:32])'
```

Replace the example digest and values with observed evidence.

```json
{"trial":"0123456789abcdef0123456789abcdef","tests":"pass","ci":"fail","review":"fail","fix_rounds":2,"tokens":8200,"opened_at":1780000000,"merged_at":1780003600,"checked_at":1780608400,"reopened_7d":false,"regression_7d":true}
```

Alternatively use `--evidence -` with JSONL on stdin, which also accepts
`request_id` instead of `trial` and hashes it in memory. Supply at least one
observation. Omit unknowns. Duplicate keys, repeated trials, unknown or synthetic
IDs and conflicting totals fail the run. Keep identifiers, links and logs private.
No free text, PR URLs, account data or credentials in annotations.

- For the first submitted revision record independent reproduction of required
  tests, required CI and independent review separately as `pass` or `fail`.
  Only a complete successful check earns pass. Record confirmed failures,
  omit incomplete or inapplicable checks. A reviewer's own task outcome is
  separate from the verdict on the implementation.
- Count submitted correction rounds after initial delivery. A first_pass has
  zero, a rework at least one. Supply nonnegative integer child tokens through
  fixes once known, excluding unrelated work or separately counted requests.
  Equal totals from shadow and annotations count once. Counts and durations
  expose sums with `_known` denominators. Missing counters mean zero observations,
  an absent sum has no estimate.
- Use UTC Unix seconds for PR opening, merge and last verified follow-up.
  Merge duration requires both endpoints. Check reopening and attributable
  regression in the first seven days after merge independently. Report false
  only after checking the whole interval. Both labels remain unknown until
  at least 604800 seconds have elapsed and `checked_at` reaches that boundary.
  Count one owning implementation per PR for PR-level evidence.
- `window_*` is a separate, possibly partial view from
  [T3 details](t3-token-report.md). Only unique linked children qualify.
  Repeat attempts and follow-up runs have unknown causes. Never add window
  tokens to confirmed totals or infer fix rounds from these counts. Check
  report diagnostics for missing sessions. Do not combine overlapping windows.

## Staged experiment — separate authorization required

1. Freeze eligibility and metrics first. Start with homogeneous, unpinned,
   small-risk single-scope routine implementation tasks with comparable tests
   and allowed actions. Exclude sensitive or risky work, review, PM, director,
   design, debug and other roles. Keep all guards, budgets, human pins,
   capacity constraints and independent review. Historical trials alone
   cannot establish eligibility, randomized exposure or causal gains.
2. First replay a representative frozen set, pairing both proposals on the
   same base commit, brief, environment, budgets and unseen acceptance tests
   in isolated disposable checkouts. Randomize order, prevent shared context,
   blind independent graders to assignment, record paired outcomes and costs.
   No live writes or merges. Replay cannot establish production regression rates.
3. For a separately approved [feasibility pilot](pilot.md), obtain proposals **before** launch.
   Randomize by stable opaque task key with a frozen seeded hash into 100
   buckets, 0–69 local, 70–89 the best qualifying [replay](replay.md) challenger
   and 90–99 constrained exploration among
   predeclared safe alternatives. Persist assignment through retries and fixes.
   Before execution record eligibility, policy versions, proposals, candidate
   set, assignment, arm probability and action propensity (sum over arms that
   can select the same action, including exploration probabilities). Log
   actual tier and effort, fallback reason and linked attempts separately.
   Preserve unavailable, blocked and fallback cases under original assignment
   for intention-to-treat analysis. Report adherence separately.
4. Precommit a sample size, horizon, acceptable quality loss, cost and latency
   limits and stopping boundaries. Compare first-pass rates with task-level
   uncertainty, failures, independent checks, fixes, total tokens, merge time
   and mature seven-day events. Include missingness by arm. Stop for guard
   violations, serious regressions, budget breaches or loss of assignment
   integrity. Retain local policy on insufficient evidence, degraded quality
   or incomplete follow-up. Defer adaptive bandits until stable labels,
   reliable propensities and adequate randomized coverage exist.

Default allocation remains local. Only explicitly enrolled, authorized tasks
using the pilot flag can select a screened alternative.
