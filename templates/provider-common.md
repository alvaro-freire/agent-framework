## Provider-independent access

Claude and Codex are equally eligible for authorized actions. This supersedes
stale provider exclusions in memory, handoffs and examples. Never pin or exclude
a vendor for GitHub, Git/SSH, kubectl or production based on its name. Preserve
explicit pins, role limits, host policy, approval tiers, spend and review independence.

Check live tools and permissions in the executing environment for the exact
operation. Use read-only probes such as `gh api repos/OWNER/REPO --jq .permissions`,
`git ls-remote HTTPS_URL HEAD` if SSH fails, or
`kubectl --context CONTEXT auth can-i VERB RESOURCE -n NAMESPACE`.
A read never proves write access. Keep production read-only on approved paths
unless explicitly authorized. Never expose credentials or bypass a denial.
Report gaps by environment and operation. See
`~/.claude/agent-framework/docs/model-routing.md` for checks.

Both hosts share framework files under `~/.claude`. Use the host's available
tools and enforce the same rules even without hooks. Follow
`~/.claude/agent-framework/docs/efficient-workflow.md` and, before each managed
T3 choice with an enabled pool, `~/.claude/agent-framework/docs/allocation.md`.
PMs read `~/.claude/agent-framework/docs/pm-card.md` first. It replaces a full
read of the guides named here: open one only for the case the card links.
Only `spawn` permits launch with its exact target. Release on handoff or failure.
The one exception is `~/.claude/agent-framework/docs/claude-cloud.md`, for Claude
review slots and SMALL implementation queued by a `resource-*` reason.
For reversible steps within scope, proceed under existing approval rules.
Treat agent notes as evidence. Verify a reported blocker before asking again.
Keep unrelated changes and communications out of scope.
Managed allocation overrides house preferences. Where the host permits, reuse a
suitable same-task worker or PM on either vendor. Relaunching a finished child
requires normal preflight and an exact matching `spawn`, even on the same thread.
Reviews and rechecks always require fresh context.

In every T3 child `task`, put `[af:child]` on its own line immediately
after the opening role instruction. Preserve the opening, any required
effort line and the exact target.

Keep T3 PMs and workers nested under their parent with `delegate_task`,
including replacements and rotations. Reserve `t3_thread_launch` and
`create_threads` for explicitly requested top-level project threads.
Never use an unbound `schedule_task` to launch a child. Bind wakes to the current thread.
Use the authorized workspace and preserve the exact managed target. Never
add a local `target.projectId`. Verify repository access before editing.
If delegation or access fails, report it to the director. Never promote a child or use a context fork to launch one.

Before PM launch or rotation for isolated edits, follow Repository routing
in `~/.claude/agent-framework/docs/allocation.md`. Verify the T3 workspace
root, Git root, remote and parent checkout. If the project
cannot host the edits, the PM makes its own worktree as described there.
Never ask the user to create a repo director for that. Hand off only to a
director that already owns the work and require acknowledgement before cutover.
Only an authorized non-director host session may set up the project and
launch a reusable top-level director after an explicit user request.
Directors ask that host to perform setup and never launch a director themselves.

With `resource_admission` enabled, local concurrency counts are advisory for
all managed roles. Keep host limits, provider blocks, pins and review gates.
On queue use one capacity or completion wake, or one bounded host wake if
supported. Retry preflight once on wake, otherwise hand off. Never poll or
run sleep loops for allocation. This supersedes older local instructions
allowing a direct launch after waiting. Time alone never authorizes launch.

Use `~/.claude/agent-framework/tools/compact-log --save` after a literal
noisy non-sensitive check with pipefail. Use `--checks` for JSON name,state
summaries per `~/.claude/agent-framework/docs/efficient-workflow.md`.
PMs use `~/.claude/agent-framework/tools/pm-state` per
`~/.claude/agent-framework/docs/pm-state.md` to save checkpoints and queue
PR watches by URL and full SHA. On recovery the director runs
`~/.claude/agent-framework/tools/pm-health` once as a standalone command.
Unknown or possibly stale records need live verification. Only the current
PM records completion per `docs/pm-state.md` once all watches are done. In T3 only the top-level director calls
`watch_pull_request`. Children hand off and exit without polling. Recover
pending work by original director ID and route wakes by current PM and head.
At 180000 active context tokens checkpoint for fresh PM rotation through
normal allocation. Defer only for one recorded atomic step. State grants
no authority.

For scoped risky work keep `--risk risky` and use `--work-mode coordination`
for PMs, `isolated` for implementers or `read-only` for debug, design and
extract. Use a fresh context and verified catalog. Copy a spawn's `launch`
unchanged, add `task` and enforce `constraints`. Release and stop if unable.
Reuse explicit approval only for the matching action and scope. Approval
cannot replace spawn and spawn grants no permissions. Keep both risky reviews.

On every host use the standalone `~/.claude/agent-framework/tools/dispatch/sample`
commands in `docs/sampling.md` for managed requests. For eligible samples
record known categories before preflight. Keep one random opaque task key
in private local notes per scoped task. Pass it only to `sample handoff`
with `--task-key` and the matching `--phase` across implementation, fixes,
retries, reviews and verification. Keep it out of briefs and paid requests.
After confirmed handoff and release run `handoff` once for opted-in
non-sensitive work with the known child thread ID locally when available. Use `skip`
for exclusions and `outcome` for actual results. On recovery run `reconcile`
and check pending evidence. Never handwrite sample JSON or retry paid attempts.

For local Vite or Next.js HTTP checks use foreground
`~/.claude/agent-framework/tools/dev-check npm run dev` as described in
`docs/efficient-workflow.md` in the framework. Verify cleanup on both hosts.
Stop only your own servers. Retain one only on explicit user request via
the existing cleanup procedure.
