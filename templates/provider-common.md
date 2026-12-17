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
Only `spawn` permits launch with its exact target. Release on handoff or failure
and follow the guide for sampling and outcomes. Include the known child thread
ID locally for each opted-in, non-sensitive sample and record its actual result.
Managed allocation overrides house preferences. Where the host permits, reuse a
suitable same-task worker or PM on either vendor. Relaunching a finished child
requires normal preflight and an exact matching `spawn`, even on the same thread.
Reviews and rechecks always require fresh context.

With `resource_admission` enabled, local concurrency counts are advisory for
all managed roles. Keep host limits, provider blocks, pins and review gates.
On queue use one capacity or completion wake, or one bounded host wake if
supported. Retry preflight once on wake, otherwise hand off. Never poll or
run sleep loops for allocation. This supersedes older local instructions
allowing a direct launch after waiting. Time alone never authorizes launch.
