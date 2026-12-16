# Subscription allocation

For managed T3 launches with a choice of provider or model, run this local
preflight once per intended child. This is a host instruction, not a hook.
It cannot intercept unrelated clients, change a running model, enable a
subscription or grant permission. Native calls with fixed roles and direct
user choices keep their pins. Never spend another member's allowance.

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

## Caller protocol

For a configured pool and managed T3 choice use
`~/.claude/agent-framework/tools/dispatch/allocate ROLE KEY --risk small --catalog`
with verified live JSON on stdin. Classify risk first. Substitute `--risk risky`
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

```sh
a="$HOME/.claude/agent-framework/tools/dispatch/allocate"
"$a" pm repo42-plan-v1 --risk small --catalog < "$LIVE_CATALOG"
"$a" implement repo42-unit7-v1 --risk small --catalog < "$LIVE_CATALOG"
"$a" extract repo42-map-v1 --risk small --vendor claude --catalog < "$LIVE_CATALOG"
"$a" review repo42-pr8-v1 --risk risky --head "$HEAD_SHA" --author codex --slot primary --fresh --catalog < "$LIVE_CATALOG"
"$a" release "$LEASE"
```

3. Only `spawn` authorizes proceeding to the host's normal launch checks.
   With `--catalog` supply JSON
   `{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}`
   using only verified medium-capable choices, omitting unavailable tiers.
   The host validates this input. The CLI copies the matching ID into
   `target.model` without storing it. Otherwise fill that field at launch. For Claude
   map small/normal/top to Haiku/Sonnet/Opus respectively. On Codex use the
   approved lightweight family for small and standard Astra for normal/top.
   Never inject the returned LiteLLM alias into a native model field. Use the
   returned medium effort option without a speed boost. Keep native pins. If
   no exact approved mapping exists, release and queue. Never guess a model.
4. Launch once before `expires` (Unix seconds), release with the returned
   lease when T3 records the launch or it is abandoned. Release also on error.
   Never retry an exhausted seat automatically. Log confirmed limits with [capacity](dispatch.md).
   Send `{"instance":"INSTANCE_ID","state":"exhausted"}` on stdin to
   `~/.claude/agent-framework/tools/dispatch/agent-dispatch capacity`, replacing
   the ID. Send state `available` only after verified recovery.
   A launch lease expires in 120 seconds. It covers concurrent dispatch, not
   the whole task. Check existing work before allocating again. For `join`,
   locate the in-flight task, verify scope and follow host wait instructions.
   A conflicting pin, filter or catalog on the same live lease gives
   `manual` with `existing-lease`. Reconcile that launch before doing more work.
   `manual` with `pin-conflict` means a pin contradicts the panel, another
   pin or the configured pool. Resolve that conflict without relaxing the
   constraint. For `queue`, save a handoff and wake condition. For `manual` or an error,
   check the constraints under [routing policy](model-routing.md). No
   automatic launch on any of these results.

Status uses a tool. For a still-eligible warm owner, `--warm --instance ID`
allows inline work within scope. Extract uses small, implement normal,
debug/design/pm/director top. Both coordination roles use architect at
medium effort. `implementer` is accepted as `implement` with the same lease
identity. Use `extract` for scoped scout work and `review` for reviewers. Risky non-review and unknown work stay manual. Review
requires a full head, known author, fresh context and a named slot. Primary
always crosses vendors. Adversarial requires risky and uses the other vendor
from primary. Run both required slots independently. Quota exceptions need
separate panel adjudication. An allocation is never a review verdict.

The allocator prefers the least occupied eligible instance, then Codex for
implementation and Claude otherwise. It reads local T3 running/queued runs
and native subagents only, plus outstanding reservations. One slot per
multi-slot instance and the sixth shared Claude slot are reserved for reviews.
Repeated flags (except `--available`) and duplicate JSON keys are rejected.
A missing active instance ID makes accounting unreliable and returns manual.
Queued jobs count until reconciled. This snapshot cannot account for
external clients or measure quota. Unknown
headroom remains unknown. Blocked instances stay excluded until a confirmed
`available` signal. The private shadow database holds temporary hashed lease,
model, instance and work IDs, vendor and expiry. Expired records clear on allocation.

## Optional shadow sample after handoff

For a new **small-risk implement or extract** launch where the right tier or
effort is ambiguous, note your own proposal before preflight. If the operator
has installed an executable `~/.claude/dispatch/clef-shadow`, after successful
`spawn`, actual handoff and lease release, send it one JSON line as below.
Only sample launches using the normal role tier and medium effort. Skip pins,
retries, reviews, joins and sensitive work. Replace example7 throughout with
the allocator's random `request_id`. Never send the lease. Only unpinned
implement/extract spawns with working local tracking receive this ID.

```sh
s="$HOME/.claude/dispatch/clef-shadow"
echo '{"request_id":"example7","role":"implement","risk":"small","scope":"single","complexity":"moderate","parent":{"tier":"normal","effort":"low"}}' | "$s"
# At final disposition, using the same ID
echo '{"request_id":"example7","result":"first_pass","tokens":8200}' | "$s" outcome
```

The optional private wrapper runs [shadow request and predict](dispatch.md#compare-decisions)
and forwards outcomes. Its presence enables paid sampling under the limits
below in that guide. Never use its output to change a target, authorize work,
retry, alter effort or revise a verdict. Skip on failure and continue the
normal workflow. For an unsampled candidate with a known reason, record it
locally once. Use only `unambiguous`, `sensitive`, `retry`, `pinned`,
`unavailable` (including missing wrapper) or `abandoned` (handoff failed).
A recorded request and a skip are mutually exclusive.

```sh
d="$HOME/.claude/agent-framework/tools/dispatch/shadow"
echo '{"request_id":"example7","reason":"unambiguous"}' | "$d" skip
"$d" report
```

Local counts are best effort after each decision, including parser errors.
They never authorize launches or block release. Use an isolated HOME for
simulations. See [report fields](dispatch.md#compare-decisions).
