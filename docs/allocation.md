# Subscription allocation

For managed T3 launches with a choice of provider or model, run this local
preflight once per intended child. This is a host instruction, not a hook.
It cannot intercept unrelated clients, change a running model, enable a
subscription or grant permission. Native calls with fixed roles and direct
user choices keep their pins. Never spend another member's allowance.

In every T3 child `task`, put `[af:child]` on its own line immediately
after the opening role instruction. Preserve the opening, any required
effort line and the exact target.

Use `delegate_task` for children, including rotations. The guard reserves
the marker line (ignoring surrounding whitespace) anywhere in a launch message or prompt and the same
prefix in a title. This includes batch entries and unbound schedules, including marked prompts supplied while paused.
Bind wakes to the current thread. For example, a PM task starts with

```text
Act as the PM for billing.
[af:child]
```

Use the same protocol from Claude and Codex. Apply
[action eligibility](model-routing.md#action-eligibility) to the executing
environment. Never turn a remembered GitHub, SSH, cluster or production
limitation into a vendor pin. Keep both eligible vendors in the live catalog
when permitted. A confirmed missing capability excludes only the affected
instance for that operation. Preserve host and user pins and review separation.

## Repository routing

Before PM launch or rotation for isolated edits, and again before worker
allocation, verify the local T3 environment, project ID and workspace root
with `t3_project_list` and the parent thread details. Compare canonical paths
against the intended repo's `git rev-parse --show-toplevel`, verify the remote
owner/repo without exposing credentials and confirm the parent checkout and
base commit. Use permitted read-only evidence or request it from the owning
session. A matching name, a nested repo under a non-Git projects folder or
a shell `cd` cannot establish that T3 will isolate the right checkout.
Local `delegate_task` rejects a different `target.projectId`. Never add it,
weaken isolation or bypass guards. On an unknown or wrong remote or base,
stop that launch and report the mismatch through the PM to the director.

If verified, proceed with normal nested allocation. When the current project
cannot host the edits (for example its root is not a Git repo), the PM makes
its own worktree. This is the default. It needs no repo director and no
question to the user.

### Own worktree

The user authorizes this as an explicit exception to T3's advice against
checkouts made in the shell or named in `task`, and to copying `launch`
unchanged. Only `isolation` changes. It covers no other launch setting.

1. Check for a live director or PM that already owns this work in the target
   repo (`t3_thread_search`, `t3_thread_list`). If one does, hand off as below.
2. Verify the main clone's remote owner/repo and `git fetch` it. Never switch,
   edit or commit in the main clone. Another session may be using it.
3. The PM runs `git -C CLONE worktree add ~/dev/worktrees/REPO/TASK`, with
   `--no-track -b BRANCH origin/BASE` for new work or the existing PR branch. Keep it out
   of `~/.t3/worktrees`, which the cleanup hook skips. Never use `--force`. If
   the branch is checked out elsewhere, find its owner first.
4. Launch the worker with `isolation: "shared"` instead of `worktree` and give
   the absolute path, remote, branch and base commit in `task`. Without a
   prepared and verified path, never launch an implementer as shared.
5. The worker verifies path, remote and base before writing, works only inside
   that path (`git -C PATH`) and reads the repo's own `AGENTS.md` or
   `CLAUDE.md`. Those and the repo's own hooks do not load by themselves, so
   follow their rules and run the repo's checks by hand. The global guards still
   apply. Use one writer per worktree.
6. Record the path in the PM checkpoint. It is in use while its worker is live
   or its PR is open. Never remove it then. If the cleanup hook asks sooner, run
   `~/.claude/bin/leftover keep ID "in use by THREAD until the PR merges"`. A
   keep silences the hook for good, so the checkpoint is the removal reminder.
   After the merge the PM removes it with `git worktree remove`. On rotation the
   next PM inherits the worktree and this duty.

### Existing or requested repo director

A director in the target repo is optional, for a long workstream the user wants
to follow separately. Never ask the user to create one because a project cannot
host edits. Route to one only if it already owns the work or the user asked for it.

1. Find the exact repo project. Use `t3_thread_search`, `t3_thread_list` and
   `t3_thread_read` to verify top-level director authority and reconcile
   active PMs, branches, PR heads and watches across both projects. Reuse
   existing ownership. Resolve ambiguous owners before assigning work.
2. If no authorized director exists and creation was not requested, use your
   own worktree as above. Only an authorized non-director host session may set
   up the project and launch a reusable top-level director after an explicit
   user request.
   Directors ask that host to perform setup and never launch a director themselves.
   For example, the original general T3 coordinating session can handle
   setup automatically if authorized. It rechecks for an existing director
   and runs normal director preflight before launch. Children cannot do this.
   Never ask the user to paste a brief or create PMs. If blocked, record the
   missing capability. Never promote a child or use a context fork.
3. Send the verified director a handoff via `t3_thread_send` with scope,
   acceptance criteria, pins, risk, ownership, checkpoint keys, original
   director IDs, PR URLs, full heads, watches and next action. Require
   acknowledgement of scope and ownership before cutover. Until then keep
   the current owner and watches, with no duplicate launch or cutover.
   For inherited assignments follow [director recovery](pm-state.md#new-director-session).
   Checkpoint first, quiesce the old consumer and keep one watch owner per
   queue. Reconcile live state before resuming.
4. The repo director delegates only nested PMs. PMs delegate nested workers.
   Run fresh preflight for each managed launch and preserve the exact target.
   Before editing, workers verify their assigned checkout root (the prepared
   worktree for isolated edits), remote and expected base. Stop and report
   any mismatch before writing.

## Operator setup

Opt in with a private `~/.claude/dispatch/pool.json` (0600, directory 0700).
Use only verified, authorized subscription instances from the live T3 catalog.
Replace both placeholders. Omit a disabled or unverified instance entirely.

```json
{"instances":[
  {"id":"codex_EXAMPLE","vendor":"codex","slots":6},
  {"id":"claudeAgent_EXAMPLE","vendor":"claude","slots":4}
]}
```

Use the actual T3 instance IDs, not account names. Each instance has 1–16
slots. Disable by moving the pool file aside. The original host rules and
[shadow tools](dispatch.md) still work. No changes to hooks or credentials.

An optional top-level `"pm_advisory_concurrency": true` in `pool.json` (default
`false`) lets the allocator prefer spare seats and then overcommit local slots
for PMs only. High local counts alone no longer require a PM to queue. All
other roles retain their limits. Check actual host capabilities for GitHub
and cluster access regardless of vendor. Provider blocks, eligibility, pins,
risk checks, spending limits and the requirement for `spawn` still apply.

### Resource admission on macOS

Set the top-level boolean `"resource_admission": true` alongside `instances`
in the private pool to opt in. It defaults to `false`. Restore `false` or
remove just this key to return to slot limits and the configured PM policy.
Before reverting to an older allocator remove this key entirely. Older
versions reject unknown keys even when set to `false`.

With it enabled, every managed role uses the same machine-wide resource
check before a new launch. Slot counts still guide placement. Neither those
counts nor `claude-inflight` set a fixed concurrency ceiling. This takes
precedence over `pm_advisory_concurrency`. Host and role limits, provider
blocks, pins, risk, spending and independent review requirements still apply.

Operators can inspect local measurements without requesting a launch.

```sh
~/.claude/agent-framework/tools/dispatch/allocate resources
```

This diagnostic grants no permission and adds no director guard exemption.
The snapshot reports current `cpu_pct`, `ram_pct`, `pressure` and `band`
separately from `reservations`, `reserved_cpu_pct`, `reserved_ram_pct` and
per-role `estimates`. Even a normal band can lead to a projected queue.
The allocator samples busy CPU across all cores over 150 ms. If the counters
stay unchanged, it waits up to three more 150 ms intervals (600 ms total).
Unchanged counters after the last interval or any decrease invalidate the sample.
Effective RAM is wired, anonymous and physical compressor pages as a percentage of
physical memory. macOS memory pressure is checked separately. Missing or
invalid telemetry requires manual resolution (`resource-telemetry`). Check
the host and measurement availability before trying again.

- Warning or critical pressure queues work (`resource-pressure`). CPU or
  effective RAM at or above 90% blocks starts (`resource-limit`). The
  projection also has to stay below 90% on **both** measures
  (`resource-projected`). At 80% load including reservations, the soft
  band adds one percentage point of margin.
- The projection includes outstanding startup reservations and an estimate
  for the incoming role. Estimates start at 4 CPU and 3 RAM percentage
  points for implementation, 2 and 2 for extraction, 5 and 4 otherwise.
  A subsequent admission check 3–20 seconds after an isolated start can
  adjust these estimates using a weighted average of observed changes.
  An unreleased reservation expires with the lease. The first release
  before expiry sets a new deadline 20 seconds from release, even if the
  lease had less time left. This grace period lets concurrent callers
  account for load that may take time to appear. Release promptly as usual.
- Samples reflect the entire machine. Unrelated workloads can affect estimates,
  and a child can grow after startup. Admission cannot guarantee future load,
  stop running work or enforce a ceiling on unmanaged clients.

### Queued work

Persist the work key, constraints, reason and wake condition. Use one wake
on capacity change or child completion, or one bounded host wake if supported.
Respect provider timing and any `retry_after_s` (15 seconds for resource
queues). With resource admission, `provider-blocked` without `retry_after_s`
calls for verified recovery and `no-eligible-instance` calls for a change in eligible choices.
On wake reconcile existing work, refresh eligibility and retry preflight
once. The next eligible attempt
automatically reassesses resources. If still blocked or no wake is available,
hand off with the pending condition. Never run `waitalloc`, polling or sleep
loops, launch a waiter or bypass the allocator. A queue creates no scheduler.
This supersedes older local instructions allowing direct launch after a wait.

When only local resources block a SMALL implementation, a Claude Code PM may
use [Claude cloud](claude-cloud.md#when-a-launch-is-allowed) instead of
waiting. No other queue reason allows it. Claude review slots may use the
cloud [with or without a resource queue](claude-cloud.md#reviews).

### Model-specific saturation

When provider evidence identifies saturation of one model, omit that model
on the affected instance. Preserve other verified choices, required tiers,
pins and longer provider backoffs. Never infer model saturation from an
empty result, a local resource queue or an ambiguous provider error.

With resource admission enabled, a PM records the confirmed failure once.
Use the actual configured instance ID in both places and exactly one tier
with the affected live model ID. Directors pass the evidence to an existing
PM or leave it in the handoff. This command is outside the director's
standalone coordination forms.

```sh
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate model-throttle INSTANCE_ID --catalog
```

A `recorded` response starts a 60-second cooldown for that instance and
model. It grants no launch. A matching choice can queue as `model-throttled`.
A different verified model on that instance remains eligible under the
usual rules. Without a catalog the allocator cannot distinguish the models
and excludes the instance during the cooldown. Follow the [queue protocol](#queued-work).
Expiry permits reassessment. It never clears subscription limits or
qualifies a reviewer for a quota exception.

## Caller protocol

For a configured pool and managed T3 choice use
`~/.claude/agent-framework/tools/dispatch/allocate ROLE KEY --risk small --catalog`
with a verified tier map on stdin
`{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}`.
Substitute actual eligible IDs and omit unavailable tiers. Never pipe the
raw provider list, a capabilities response or a models array. The allocator
does not infer tiers or effort support from names. Classify risk first. Substitute `--risk risky`
when required, even when that means manual handling. Missing risk blocks the
launch. Use `pm` for a PM and `director` only when an authorized host starts
a director. Directors launch only PMs. If a guard or budget prevents preflight,
save the blocker and wake condition. Never bypass it by launching directly.

1. Obey user, host, review and spending rules first. Check live capabilities
   as the host directs. Exclude unsupported models, unavailable instances,
   paid API routes and any instance outside the requested scope. Pass an empty map `{}` if none
   are eligible. For legacy callers `--available ID` filters instances without
   binding a model. Use `--catalog` for managed choices. Pin `--vendor` or `--instance` when
   required. Use a stable opaque work key covering repo, task, base, scope,
   criteria and policy version. Do not send briefs, tokens or secrets.
2. Run the preflight. Pass the head on revision-specific work. For a known
   failed launch confirm it is terminal, reconcile partial writes and release
   the original lease before retry. Never cancel or expire a running lease to
   bypass a conflicting pin. The host alone owns retry history. Once a lease
   is released or expires the CLI cannot identify a previous attempt. On
   retry the host must pin `--instance ORIGINAL_ID`. Obtain explicit user
   direction before switching providers or instances. If the original
   instance is unknown, stop automatic routing and reconcile the handoff.
   The following examples reserve real slots. Substitute verified IDs.
   A minimal catalog can contain only the required tier.

| Role | Example stdin |
| --- | --- |
| extract | `{"INSTANCE_ID":{"small":"LIVE_ID"}}` |
| implement (also implementer) | `{"INSTANCE_ID":{"normal":"LIVE_ID"}}` |
| design, debug, pm, director, review | `{"INSTANCE_ID":{"top":"LIVE_ID"}}` |

### Scoped risky work

Keep `--risk risky` throughout. Without an applicable mode risky non-review
work stays manual. Use a verified catalog and a new context for scoped work.

| Work mode | Eligible roles | Required boundary |
| --- | --- | --- |
| `--work-mode coordination` | pm | Coordinate only. Delegate implementation separately. |
| `--work-mode isolated` | implement, implementer | Use a separate worktree. |
| `--work-mode read-only` | debug, design, extract | Investigate without writes. |

For a catalog-backed spawn, copy `launch` directly into the T3 delegate arguments
and add the brief as `task`. It includes the exact `target`, native `role` and
`isolation`. Never add a local `projectId`. Even small implementations use a
worktree. If T3 cannot create it, follow [Own worktree](#own-worktree). Apply `constraints` in the host and brief. Release and stop if a
required boundary cannot be maintained. T3 roles alone do not enforce it.
A spawn admits a task and grants no operation permissions. Check each action
under [host policy](model-routing.md#action-eligibility). Keep production
read-only on approved paths, client merge approval, secrets rules and all
guards. Risky PRs still need both independent reviews on the current head.
A conflicting risk or mode on a live lease returns `manual`.

### Director coordination

Choose one PM preflight according to risk. Run each step as a separate Bash call with literal substitutions.
These forms stay available after three own-work calls without `/hands-on`.
Only successful delegation resets the count. Avoid aliases, environment
settings, variables, files and chained commands. Use top only. Before
`--catalog` insert any required flags in order (`--vendor claude` or
`--vendor codex`, `--instance ID`, `--head FULL_SHA`).

```bash
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate pm KEY --risk small --catalog
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate pm KEY --risk risky --work-mode coordination --catalog
```

Only after `spawn`, check local concurrency before launching a Claude PM.
With `resource_admission` or `pm_advisory_concurrency` enabled, this check is advisory.

```bash
~/.claude/bin/claude-inflight
```

On handoff, abandonment or failure, substitute the bare 32-digit hex lease.
See [sampling rules](#optional-shadow-sample-after-handoff) for follow-up calls.

```bash
~/.claude/agent-framework/tools/dispatch/allocate release LEASE
```

### Other roles

For non-director callers, substitute verified tiers and a full review head.

```sh
echo '{"INSTANCE_ID":{"normal":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate implement repo42-unit7-v1 --risk small --catalog
echo '{"INSTANCE_ID":{"small":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate extract repo42-map-v1 --risk small --vendor claude --catalog
echo '{"INSTANCE_ID":{"top":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate review repo42-pr8-v1 --risk risky --head HEAD_SHA --author codex --slot primary --fresh --catalog
```

### Launch and release for all roles

3. Only `spawn` authorizes proceeding to the host's normal launch checks,
   except as [Claude cloud](claude-cloud.md#when-a-launch-is-allowed) allows.
   With `--catalog` supply JSON
   `{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}`
   using only choices verified for the requested effort, omitting unavailable tiers.
   The host validates this input. The CLI copies the matching ID into
   `target.model` without storing it. Otherwise fill that field at launch. For Claude
   map small/normal/top to Haiku/Sonnet/Opus respectively. On Codex use the
   approved lightweight family for small and standard Astra for normal/top.
   Never inject the returned LiteLLM alias into a native model field. Use the
   returned effort option (medium by default) without a speed boost. Keep native pins. If
   no exact approved mapping exists, release and queue. Never guess a model.
4. Launch once before `expires` (Unix seconds), release with the returned
   lease when T3 records the launch or it is abandoned. Release also on error.
   Never retry an exhausted seat before its recorded reset time. For confirmed model-specific
   saturation, [record the affected model](#model-specific-saturation)
   and omit it from the live map. Keep any required pin
   and tier. Such a failure alone cannot justify blocking a subscription or
   using a review exception. Log confirmed instance limits with [capacity](dispatch.md).
   Send `{"instance":"INSTANCE_ID","state":"exhausted","until":UNIX_SECONDS}` on
   stdin to `~/.claude/agent-framework/tools/dispatch/agent-dispatch capacity`,
   replacing the ID. Take `until` from the reset time in the notice: the seat
   takes work again at that time without another step. Leave `until` out only
   when the notice gives no time. Then the seat stays blocked until someone sends
   state `available` after verified recovery.
   A launch lease expires in 120 seconds. It covers concurrent dispatch, not
   the whole task. Check existing work before allocating again. For `join`,
   locate the in-flight task, verify scope and follow host wait instructions.
   A conflicting pin, filter or catalog on the same live lease gives
   `manual` with `existing-lease`. Reconcile that launch before doing more work.
   When the other vendor is out of quota, reviewer 1 of a PR still uses
   `--slot primary`, with `--no-second-vendor`. The allocator accepts it only
   while every pool seat of that vendor has a recorded `exhausted` limit. Try
   any other authorized vendor first. For an author of a third vendor the
   returned seat is still a non-author one, so `not_checked` needs no entry. Never ask for the adversarial slot twice.
   `manual` with `pin-conflict` means a pin contradicts the panel, another
   pin or the configured pool. Resolve that conflict without relaxing the
   constraint. For `queue`, save a handoff and wake condition. For `manual` or an error,
   check the constraints under [routing policy](model-routing.md). No
   automatic launch on any of these results.

Status uses a tool. For a still-eligible warm owner, `--warm --instance ID`
allows inline work within scope. When the host permits, reuse a suitable
same-task worker or PM on either vendor. Respect limits on contacting active
delegates. Sending to a finished T3 child starts a new task. Every managed
relaunch requires normal preflight and a fresh `spawn` matching the exact
target, even on the same thread. Always start fresh for review and rechecks.

Extract uses small, implement normal,
debug/design/pm/director top. Both coordination roles use architect at
medium effort. `implementer` is accepted as `implement` with the same lease
identity. Use `extract` for scoped scout work and `review` for reviewers. Unknown work stays manual. Review
requires a full head, known author, fresh context and a named slot. Primary
always crosses vendors. Adversarial requires risky and uses the other vendor
from primary. Run both required slots independently. The only quota exception
is `--no-second-vendor` on the primary slot, described in the caller protocol. An allocation is never a review verdict.

The allocator prefers spare capacity, then the lowest occupied fraction of
slots. For a PM tie, the lowest hash of the stable opaque work key paired
with the instance ID wins. This gives repeatable choices across pool order
without a vendor preference. Keep the same work key on replay. Other roles
break ties in favor of Codex for implementation and Claude otherwise.
With resource admission, the same stable PM tie rule applies to other
non-review roles except implementation. Only eligible seats contribute to
shared Claude pressure. At five or more Claude jobs including reservations,
unpinned implementation compares occupied fractions directly, discounting
one job on Codex seats with at least two slots free. The discount ends at
the last advisory slot. Equal implementation scores favor Codex.

The allocator reads local T3 running/queued runs
and native subagents only, plus outstanding reservations. Under slot limits one slot per
multi-slot instance and the sixth shared Claude slot are reserved for reviews.
Repeated flags (except `--available`) and duplicate JSON keys are rejected.
A missing active instance ID makes accounting unreliable and returns manual.
Queued jobs count until reconciled. This snapshot cannot account for
external clients or measure quota. Unknown
headroom remains unknown. An exhausted instance recorded with `until` takes
work again at that time, with or without resource admission, unless a throttle on it
ends later. Then it is a throttled instance from the reset on. Other blocked
instances normally require a confirmed `available` signal. With resource admission enabled, the allocator can also
clear an elapsed throttle after verifying a completed T3 run on the same
instance that started after the throttle deadline and any newer failure.
Cancelled and rolled-back runs supply no evidence either way. Missing or
ambiguous terminal evidence keeps the throttle in place. Time alone never
clears a throttle. Exhaustion recorded without `until` remains in effect
through later throttles and successful runs until confirmed `available`. The private
shadow database holds temporary hashed lease,
model, instance and work IDs, vendor and expiry. Expired records clear on allocation.

## Troubleshooting preflight

A `manual` response blocks launch. Fix the cause before trying again.
`raw-provider-catalog` and `invalid-tier-map` require rebuilding the verified
map above. For `unknown-catalog-instance`, intersect live choices with the
configured pool and verify each ID. Even a single unknown key blocks the
whole map. For `empty-catalog` or `invalid-catalog-json`, check stdin,
file contents and duplicate keys. Use `{}` only for confirmed lack of eligible
choices. For `invalid-arguments` or `duplicate-flag`, check `allocate --help`.
Check pool file access and schema for `pool-unavailable` or `invalid-pool`,
private local database access for `dispatch-state-unavailable`, and the T3
snapshot for `t3-state-unavailable` or `missing-active-instance`. Never delete
leases, weaken permissions or guess missing values to proceed.

## Optional shadow sample after handoff

The executable private `~/.claude/dispatch/clef-shadow` opts into paid
[advisory comparisons](dispatch.md#compare-decisions) within existing limits.
When upgrading, update the private wrapper to accept the optional typed
fields and re-pin its `shadow` and `dispatch.py` digests to the reviewed
versions before sampling. Test locally without live credentials. Before preflight note your own proposed
tier and effort. For **every non-sensitive managed launch** including routine
tasks, pins, retries with a new launch, PMs, directors and each review slot,
after confirmed handoff and lease release use [sample handoff](sampling.md) once.
If local tracking fails the spawn has no `request_id`. Skip sampling in
that case, never invent a replacement, and release the lease as usual.
Use the random `request_id` from that spawn. The helper loads its canonical role and risk locally. Keep the ID with the private handoff
until completion. Reuse an opaque task key across related launches and include
known [handoff categories](sampling.md#optional-handoff-fields) in order.
For every sampled handoff include the known child ID and record the actual outcome at completion.
The local tool hashes it and excludes it from both predictions. Never pass
leases, briefs, account names, provider IDs, model IDs or credentials.
For non-sensitive trials retain the hashed trial key locally at handoff.
Keep observed checks, fixes, totals and later PR follow-up in the separate
[private evidence file](evaluation.md#optional-private-evidence) when known.
Never send this evidence to prediction providers.

These PM examples use a final `--pm-only` for director bookkeeping. It verifies
the stored candidate role. Omit it for all other roles. Reconciliation counts
as own work, as do raw JSON sampling commands.

```sh
# Substitute the spawn request ID and actual values. Omit --child-thread-id if unknown.
~/.claude/agent-framework/tools/dispatch/sample handoff REQUEST_ID --released --non-sensitive --scope single --complexity moderate --parent-tier top --parent-effort medium --child-thread-id CHILD_THREAD --task-key TASK_KEY --phase other --task-kind coordination --pm-only
~/.claude/agent-framework/tools/dispatch/sample outcome REQUEST_ID first_pass --tokens 8200 --pm-only
```

Record first_pass, rework or failed as defined in the guide, omitting
unknown token totals. A reviewer's completion is independent of the PR
verdict. Never use a prediction to change a target, authorize work, retry,
alter effort or revise a verdict. Do not sample joins, queues or inline work.

A manual result **never** permits
a launch. For an independently authorized, already handed-off external task
without an allocator ID, generate a fresh random ID locally
(`python3 -c 'import secrets; print(secrets.token_hex(16))'`) and use the same
shadow protocol with the real role and risk. For a local-only comparison
send the JSON to `tools/dispatch/shadow request` and later `shadow outcome`.
Neither command launches work, reserves a seat or contacts a provider.

Skip sensitive launches and failed handoffs. If the wrapper is unavailable
or fails, continue normal work without retrying paid attempts. For a known
unsampled spawn record one local skip using `sensitive`, `abandoned` or
`unavailable`. Requests and skips are mutually exclusive. If a request was
recorded before a wrapper failure, still record the actual outcome locally.

```sh
~/.claude/agent-framework/tools/dispatch/sample skip REQUEST_ID unavailable --pm-only
~/.claude/agent-framework/tools/dispatch/shadow report
```

Local counts are best effort after each decision, including parser errors.
They never authorize launches or block release. Use an isolated HOME for
simulations. See [report fields](dispatch.md#compare-decisions).

## Bounded escalation

Default to medium. Implementation always stays medium. A failed implementation
can justify a separate hard debugging assignment if the reproduction and
failed hypothesis identify an unresolved problem. Preserve the original role,
risk, isolation and review requirements for every launch. Never relabel work
to raise effort. Pins still apply. Pass an explicit effort pin with
`--effort-pin medium` or `--effort-pin high`. A pin alone cannot raise effort.
Keep unsupported pins manual.

Only hard debugging (`debug`), design (`design`) or security review (`review`
with explicit `--security-review` confirmation) may request high. Verify live
high support for every eligible tier in a fresh `--catalog` map first. Keep
the review author, head, slot and freshness flags. Use one `--escalate` reason
grounded in observed evidence. Choose `previous-failure`, `repeated-defect`,
`architecture`, `concurrency`, `reliability` or `cross-service`. Explain the
specific failed attempt, reproduced defect or relevant design risk in the brief.
Complexity labels, provider preference and predictions alone are insufficient.

Use fresh context, never warm reuse. Leases bind effort and escalation reason.
A join grants no permission to launch. Copy a spawn's launch unchanged.
Enforce its required brief prefix and minimum reason length on a separate line
at column one, for example

```text
Effort: high because two concurrent writers reproduced the same lost update
```

Supply real evidence of at least 15 characters after the prefix. The existing
effort guard still applies. If the constraints cannot be met, release and stop.
The allocator records only the bounded escalation reason in local launch choices.
Use [measurement](measurement.md) to compare the requested and observed effort.

## Explicit pilot allocation

Only after a separately authorized pilot has enrolled a task, use
`allocate implement KEY --risk small --pilot --catalog` with that exact
opaque key and the verified tier map on stdin. The pilot requires fresh
unpinned work in isolation. No warm reuse, availability filter, escalation,
effort pin, vendor pin, instance pin or role-specific overrides are accepted.
Keep other work on the ordinary path. The default remains normal at medium.

Verify the baseline normal tier at medium and the assigned tier and effort
on each candidate instance. Omit unsupported choices. The fixed local
pilot directory under ~/.claude/dispatch supplies a frozen assignment
restricted to small or normal at low or medium. The allocator checks it
again before granting a lease. Existing provider, model cooldown, capacity,
risk, isolation and review rules hold for the assignment and its baseline.
A missing assignment or changed study never authorizes a fallback launch.

Lease scope binds study, tier and effort. Reconcile and release as usual.
For enrolled retries retain the original key and pilot flag. Instead of the
ordinary explicit retry pin, the allocator binds the original instance and model hashes
in the local store for that study and work key even after release. Stop if
that record is lost. Never switch instances or drop the pilot flag to force
a launch. Record the actual attempt and outcome separately. Local launch
choices retain the study digest for [measurement](measurement.md).
