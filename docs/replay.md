# Blind offline replay

Use this alongside [observed evaluation](evaluation.md). No cases or outcomes
ship with the tool. A trusted coordinator owns the private directory outside
Git. The tool handles scheduling and accounting only. It never runs a task,
executes a command from a case, calls a provider or enables a launch.

## Freeze before execution

Preselect 20–30 distinct completed reproducible tasks, or a larger fixed
cohort if needed for disagreement coverage. Sample representative routine,
single-scope, small-risk implementations with comparable checks, no pins,
sensitive data or production access. Exclude prior solutions from context.
Precommit selection, a fixed horizon, grading rubric, isolation procedure,
actions allowed by existing guards and budgets. Include these constraints in
the environment and budget inputs. Keep all selected cases, including failures.
Insufficient cases leave the policy unchanged. Do not repeatedly peek and extend.

Keep private, content-addressed originals. All digests are lowercase SHA-256
of the exact bytes except the 40-character lowercase Git base commit. Prepare
a JSON object with exactly these keys.

- `versions` maps each of `local`, `jev`, `clef` to the digest of its frozen
  policy and configuration. Fix candidate availability and runtime mappings.
- `cases` is a nonempty array. Each object contains `base`, `brief` (unique),
  `hidden_tests`, `environment`, `budget` and the three policy names. Each
  policy value is an object containing `tier` (small, normal, top) and
  `effort` (low, medium, high). All three proposals must be available before
  starting. Record exclusions separately. Do not guess missing proposals.

Run from the checkout with an existing private parent and a fresh study path.
All stdin files contain one JSON object. Preserve receipts independently.

```sh
set -eu
umask 077
study="$HOME/.claude/dispatch/replay-01"
tools/dispatch/replay freeze "$study" < manifest.json
tools/dispatch/replay plan "$study" > plan.json
# Coordinator gathers complete execution records
tools/dispatch/replay record "$study" < results.json
tools/dispatch/replay packets "$study" > packets.json
# Independent grading
tools/dispatch/replay grade "$study" < grades.json
tools/dispatch/replay summary "$study"
```

## Execution and blinding

The coordinator alone receives the plan. It contains `study` and shuffled
`runs`, each with an opaque `run`, five `inputs` and one `action`. Identical
tier and effort within a case run once. For each run verify bytes, use a
fresh disposable checkout, fresh context and identical tools, budgets and
limits. Never expose tests, other runs or policy labels to workers. Prohibit
network writes, external publication and merges. Preserve host authorization,
allocation and spend rules. Stop on drift, guard violation, broken isolation
or unavailable measurements. Keep an aborted study incomplete.

Submit `study` and `results` keyed by run ID. Each result contains actual
`inputs` and `action` matching the plan, `artifact` (digest of the sanitized
first submission), positive integer `tokens` and `elapsed_ms` from start through fixes to acceptance or terminal failure,
and nonnegative integer `fix_rounds`. Include all attempts. Supply nonnegative
integer token components following [T3 conventions](t3-token-report.md).
Fresh input (`uncached`), `cache_read` and `known_cache_write` sum to total
input (`context`). Include writes only when separately measured, otherwise
count them within uncached input and set known writes to zero. Input plus
`output` must equal `tokens`. Freeze first
submissions before any corrections. Use a sanitized failure artifact for a
measured unsuccessful run. Never substitute zero for unknown usage.

Distribute individual packets only to independent graders with fresh context,
in packet order. Random packet IDs are independent of run IDs and execution
order. Resolve only the packet's base, brief and artifact, stripping authorship,
metadata, timing and model hints before hashing. Provide isolated acceptance
checks through a separate trusted test runner. Never grant graders access to
the directory, run plan, cost records, policy mapping or siblings.

Submit a map keyed by packet ID with `artifact` copied from the packet,
`tests` and `review` each pass or fail on first submission, a nonnegative integer
`material_findings` count from independent review, boolean `regression`
(true if a regression was reproduced against the frozen baseline) and integer
`quality` from 1 (unusable) through 2 (major gaps), 3 (needs changes),
4 (acceptable) to 5 (excellent). Include a complete independent verdict for
every submission. A missing verdict leaves the study incomplete.

The CLI publishes each validated batch once via a hard link. Private files
have checksums against accidental corruption. A trusted owner can still
replace files or misreport measurements. Compare the study and final evidence
digests with independent receipts. The tool cannot attest to isolation,
representativeness, identity, test execution or grader independence.

## Interpret the summary

`summary` emits JSON schema `replay-v1`. Until complete it withholds scores
and sets `ready` false. Invalid data exits nonzero. Totals count one outcome
per policy per case, including shared runs. First pass requires both checks,
no reproduced regression and zero fixes. Each challenger independently needs at least 20 distinct
disagreements with local, all tests and reviews passing, all quality scores
at least 4, no reproduced regressions, no per-case increase in material
findings, zero paired drops in tests, review, first pass or quality, no
increase in total tokens, time or fixes, and a strict saving in tokens or
time. `eligible_actions` lists only disagreement actions for qualifying
policies. Overall readiness means at least one challenger passed. Inspect
the specific policy and version. This is a cohort screen for further study,
not proof for any action or permission to launch.

With zero paired regressions the one-sided 95% binomial upper limit is
`1 - 0.05 ** (1 / disagreements)`, about 13.9% at 20. Otherwise or without
disagreements this zero-event statistic is null. It assumes independent
representative cases, applies per comparison without multiplicity adjustment
and says nothing about production regressions. Retain the local baseline
pending separately authorized randomized evidence.
