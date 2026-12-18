# Optional feasibility pilot

Off by default. No pilot data or authorization ships here. Use only after
separate authorization, [paired replay](replay.md) and a frozen eligibility
and sampling plan. No command here buys proposals, contacts a service, launches
a worker, promotes a policy or replaces host approval, spend, allocation,
release, review or [sampling](sampling.md) rules.

## Precommit

Use `tools/dispatch/pilot.py init PRIVATE_REPLAY_DIRECTORY` once. The existing
`~/.claude/dispatch` parent must be private. Init requires a complete replay
passing the replay screen, with local normal/medium throughout. It considers
only qualifying challengers whose disagreement actions are all small or
normal tier and low or medium effort. It ranks by highest total quality, then
lowest tokens, lowest elapsed time and finally policy name. It freezes a
private copy of the replay and the winner under `~/.claude/dispatch/pilot`.
Keep the returned receipt independently. No overwrite or restart command
exists. The study digest identifies the pilot configuration, including its
random seed, start and replay evidence.

Enroll consecutive eligible tasks until 30 tasks or 14 days from init.
At capacity only existing assignments remain selectable. At expiry no
pilot launches are allowed. Keep reporting all enrolled tasks through
terminal outcomes. Record exclusions independently. Never search for keys
yielding preferred assignments or substitute another key after a refusal.

## Before allocation

Use a stable opaque KEY, shared through retries and fixes. The trusted
coordinator must establish feasibility with comparable automated checks and
obtain real proposals using the frozen policy versions **before launch**.
Do not use post-handoff suggestions. Exclude risky, pinned, sensitive,
security, production, infrastructure, multi-scope or nonroutine work and
all roles except implementation. Never enroll when evidence is unavailable.

Pipe one JSON object into `tools/dispatch/pilot.py enroll KEY`. Include only
these fields.

- `versions` exactly as returned by init, covering all three replay policies.
- `local` equal to `{"tier":"normal","effort":"medium"}` and one key named
  for the selected policy (`clef` or `jev`) with its actual proposal in that
  format. The alternative must match a screened action from init or local.
- `eligibility` exactly matching the following attestations.

```json
{"role":"implement","risk":"small","scope":"single","complexity":"routine","pinned":false,"comparable_checks":true,"automated_checks":true,"sensitive":false,"security":false,"production":false,"infrastructure":false,"prelaunch":true}
```

The seeded hash of the task digest assigns buckets 0–69 to local, 70–89 to
the winner, 90–94 to exploration using local, 95–99 to exploration using the
winner. Arm probabilities are 70%, 20%, 10%. The combined probability of
the selected action is 75% or 25% for disagreements and 100% on agreement.
Enrollment persists both proposals, candidates, arm, action and probabilities
before returning. Repeat identical enrollment returns the same assignment.
Conflicting proposals stop the pilot.

Only for a valid enrolled task use the verified live tier map with
`tools/dispatch/allocate implement KEY --pilot --risk small --catalog`.
Follow [allocation](allocation.md) exactly. Use only an authorized spawn.
Never override a denial or substitute an unverified target. Record blocks,
unavailable actions and any independently authorized local fallback against
the original assignment. Keep all retries on that assignment. Verify stop
state again before handoff. The local ledger cannot revoke an issued launch.

## Observe and stop

Immediately stop on a serious quality incident, budget or guard violation,
or loss of assignment integrity. Run `tools/dispatch/pilot.py stop REASON`
with `quality`, `budget`, `guard`, `integrity` or `manual`. Do not wait for
final labels. Preserve any incomplete observations. Continue recording work
already performed after a stop.

- Pipe one object per attempt to `tools/dispatch/pilot.py attempt KEY`.
  Include `actual` (tier and effort), `request` (first 32 lowercase hex
  characters of SHA-256 of the UTF-8 allocation request ID) and `fallback`
  (null for adherence, otherwise unavailable, blocked, capacity, stopped
  or failed). With no launch set both actual and request to null and give
  a reason. Only the assigned action or explained local fallback is accepted.
- Pipe one object to `tools/dispatch/pilot.py outcome KEY` after all attempts.
  Include `result` (first_pass, rework, failed or blocked), `incident` (null
  or a stop reason), `tokens` and `elapsed_ms` through acceptance or failure
  (positive integers, null when unknown). Blocked means no launch and null
  metrics. Failure or any incident stops further selection. A terminal result
  closes the key. Invalid attempt or outcome transitions stop the pilot.
- `tools/dispatch/pilot.py report` counts all enrollments by original arm,
  separating pending outcomes, task-level adherence, any fallback, unobserved
  attempts and known metric denominators. Absent counters within an arm are
  zero observations. Preserve report head receipts independently. The pilot
  is for feasibility only. Uneven small samples and missing follow-up cannot
  establish quality, regressions or cost superiority. Keep local routing.

Selection rechecks the replay snapshot, configuration and serialized event
chain against a separate head receipt. Missing trailing events and interrupted
appends block selection. Invalid evidence refuses selection. On any error suspend pilot use and
reconcile receipts before further work. Local checksums detect accidental
changes and gaps. They cannot detect a trusted owner's rewrite or rollback
of both the ledger and receipt, false attestations, unreported attempts or clock changes
between observations. Protect the directory, study seed and reports.
