# Durable PM handoff

Run `~/.claude/agent-framework/tools/pm-state` on the same host and account.
The private SQLite file under `~/.claude/pm-state/` holds local coordination
data. Use a unique opaque KEY per assignment and actual DIRECTOR and PM thread
IDs. They guard against mistakes by superseded owners. Anyone with account
access can edit state. It grants no permissions and performs no launches,
network calls, watches or approvals. Keep secrets and raw logs out of state.

## Checkpoint and rotate

The PM writes a complete snapshot before returning, changing ownership or
waiting. Supply five nonempty strings, up to 3000 characters each and 16384
total including JSON syntax. Include worker IDs, worktree and branch in
ownership, evidence paths with full SHA and verification result in evidence,
and blockers and the next concrete action in next.

```sh
~/.claude/agent-framework/tools/pm-state save KEY DIRECTOR PM --active-tokens 120000 <<'JSON'
{"objective":"Fix issue 42","ownership":"worker finished, branch fix/42","decisions":"Preserve API","evidence":"See private report for SHA and tests","next":"Check CI"}
JSON
```

The first save creates the assignment and returns its revision. For every
later save, read `show KEY` before preparing the update. Pass that snapshot's
revision with `save KEY DIRECTOR PM --revision N` and the complete JSON on
stdin. Existing unversioned checkpoints start at revision zero. Every save
and every head invalidation advances the revision. Invalidation replaces
both evidence and the next action. On mismatch, read the current checkpoint
and watches, verify the live head and reconcile the content before retrying.
Never attach a newer revision to an unchanged stale snapshot.

Use the current active context from host telemetry. If omitted, save
tries the local host context reader for that PM before locking state.
Unavailable telemetry yields action unknown and clears the old reading.
Never substitute cumulative tokens. At checkpoints run
`context KEY PM ACTIVE_TOKENS` for a fresh recommendation. Below 120000
the action is continue. At or above it the action is rotate. One
`--defer "finish current atomic step"` on context per PM allows that step
only. Recheck immediately afterwards. When telemetry is unavailable,
checkpoint before compaction or earlier if continuity is at risk.

The director reads `show KEY`, quiesces the prior PM, follows normal
allocation for a fresh PM and passes the key and scope. After confirmed
launch run `rotate KEY DIRECTOR OLD_PM NEW_PM`. The new PM reads `show KEY`
and confirms ownership before acting. Rotation preserves queued work and
checkpoint fields, resets context and rejects retired PM writes. Correct
ownership notes on the next save. A failed launch leaves the old PM in place.

## PR wakes in T3

1. The PM runs `watch KEY PM URL HEAD` for each canonical GitHub PR URL
   and full lowercase 40-hex commit, returns the queue IDs and exits.
   The same open request returns the same ID. Replacing the head invalidates
   prior evidence and supersedes old IDs.
2. On handoff or recovery the top-level director reads `pending DIRECTOR`
   once. For action watch, call the host's watch_pull_request and then
   `armed KEY DIRECTOR ID` only after successful registration. Reconcile
   host registrations via `show KEY` on interrupted handoffs. Waiting entries
   stay there until a wake. Never poll.
3. On wake fetch the live PR head independently and run
   `event KEY DIRECTOR ID LIVE_HEAD`. Ignore action ignore. For deliver,
   route the returned ID and PR to the current PM. A changed head invalidates
   evidence and requires fresh checks and independent reviews. Another head
   during delivery generates a fresh ID so a delayed acknowledgment cannot
   drop the update.
4. Unacknowledged deliveries remain visible in pending. Host sends can
   repeat after interruption. Deduplicate by ID, confirm current state via
   show, and verify live head and gates again before acting. After recording
   progress the PM runs `ack KEY PM ID`. Register again if still pending.
   Each CLI transition is serialized. External sends are outside the transaction.

## New director session

Carry the assignment keys and original DIRECTOR IDs in the director handoff.
Each original ID remains the queue identifier for that assignment. Quiesce
the old consumer, then read pending for each inherited queue and show for
each active key. Reconcile waiting entries with live PRs and host watches.
If a watch ended with the old session, process the live result via event
or register a replacement host watch for the same ID when still pending.
Route to the PM recorded by show, using normal fresh allocation and rotation
if the old PM is unavailable. Use the new director ID for new assignments.
