# Model routing

Pick the model by the work, not by price. The director picks the PMs' models (it starts nothing else), and PMs pick their workers' models.
This file applies to sessions that can start agents on several providers (for example T3 Code's `delegate_task`).
Check what is available with `orchestrator_capabilities` before delegating.

With a configured pool, run [subscription allocation](allocation.md) before each
managed T3 launch where host policy permits a choice. On eligible small work
the allocator replaces the table's preference order. Hard constraints win.
Use the live catalog for the selected tier. Do not switch after a failure
without explicit authorization. Never pass an alias as a native model ID.

## Model updates

Check each seat in the launching host. A CLI upgrade alone does not update
T3's catalog. Use only listed choices that meet the task's data retention
and access requirements. If eligibility is unclear, hold sensitive work.
Opus and Sonnet 5.6 start at medium. Keep effort explicit for managed calls.

When the allocator selects Claude for normal implementation, use the
eligible Sonnet tier. Include routine diagnosis in that same brief when
it serves the fix. Keep standalone lookups on extract and hard debugging
on debug. Never relabel a task to obtain another tier.

Before changing preferences, compare Sonnet with the prior Opus baseline
using the [blind grading procedure](replay.md) on identical eligible tasks, pinned
bases, medium effort and identical checks. Blind the grader. Report verified
first passes, regressions, rework, elapsed time and measured tokens through
fixes with coverage. Keep missing or unavailable runs separate. If the
baseline cannot run, report that gap. Predictions cannot stand in for runs.
Use only approved offline fixtures and normal launch and review gates.

## Action eligibility

Claude and Codex can perform the same authorized operations when the executing
environment supports them. This supersedes provider exclusions remembered from
old sessions, examples or handoffs. The table describes role preferences only.
Keep explicit pins, host restrictions, role boundaries and reviewer independence.
A catalog lists models, not credentials. Before excluding an instance, verify
the specific missing capability. Have the executing PM or worker check locally
when the director cannot. A parent's result does not transfer to a child.

- GitHub — check the target account and repository with
  `gh api repos/OWNER/REPO --jq .permissions`. Check the relevant branch rules,
  PR state and required checks separately. A connector may use another identity.
- Git — use `git ls-remote SSH_URL HEAD` on a trusted remote. For an SSH transport
  problem try `git ls-remote HTTPS_URL HEAD` with the approved credential helper
  and a credential-free URL. Use that URL for the authorized operation without
  changing global settings. Neither probe proves push access.
- Kubernetes — verify the intended cluster and namespace, then use
  `kubectl --context CONTEXT auth can-i VERB RESOURCE -n NAMESPACE` with the
  actual verb, resource and any applicable name or subresource. Omit the
  namespace for cluster-scoped resources. Check each required permission.
  RBAC never replaces approval. Keep production on its approved read-only
  path and route production writes through the applicable Ask policy.

Use equivalent read-only checks for other tools. Never test with a write, print
credentials, change identities to evade a denial or downgrade a safety gate.
Record a failure against the environment, target and action. Leave unverified
access unknown. Recheck when circumstances change. Follow the allocation guide
for blocked launches and retries.

## Role preferences

For managed work, use the allocator's exact target for PMs, implementation,
design and debugging too. Apply the preferences below only outside allocation.

| Work | First choice | Alternatives | Evidence |
|---|---|---|---|
| Director, PM, planning, ill-defined design | Claude Opus (top tier) | Codex (top tier) | house default |
| Well-defined, mechanical implementation (clear brief, verify command): the normal tier | Cursor Composer | Codex, Claude Sonnet | vendor-recommended; untested here |
| Hard debugging, ill-defined implementation | Claude Opus | Codex | house default |
| Broad reading: research sweeps, large logs, many files at once | Grok (Cursor, 500k context) | Claude Opus | vendor-recommended; untested here |
| Review, SMALL PR (one reviewer), change written by Claude (most changes) | Astra (Codex provider, `reasoningEffort` medium) | Next non-author vendor | bake-off 14/12/2026: Astra 5/12 known blockers, Opus 3/12, Grok 1.5/12 |
| Review, SMALL PR (one reviewer), change written by Codex | Claude Opus (`Agent`, `subagent_type: reviewer`) | Another non-author vendor | house default; Opus 3/12 in the bake-off |
| Review, RISKY PR (two reviewers in parallel), change written by Claude | Reviewer 1: Astra (Codex, medium). Reviewer 2: fresh adversarial Claude (`Agent`, `subagent_type: reviewer`) | Reviewer 1 without Astra: the next non-author vendor. Only when none is left does a fresh Claude take reviewer 1, with the correctness brief, with "no second vendor" in `not_checked`. Reviewer 2 as Claude is the documented exception, not a fallback | bake-off 14/12/2026; rule of 14/12/2026 |
| Review, RISKY PR (two reviewers in parallel), change written by Codex | Reviewer 1: Claude Opus (`Agent`, `subagent_type: reviewer`). Reviewer 2: fresh adversarial Astra if available | A second fresh Claude with the adversarial brief (documented exception, no `not_checked` entry) | rule of 14/12/2026; untested |
| Review, change written by another vendor (Cursor, Grok, ...) | Reviewer 1: Astra. RISKY adds a fresh adversarial Claude | Next non-author vendor for reviewer 1 | rule of 14/12/2026; untested |

Rules:
- **Reviewer vendor ≠ author vendor** (Álvaro, 14/12/2026): the vendor that wrote the change never reviews it. This holds for the single reviewer on a SMALL PR and for reviewer 1 on a RISKY PR; reviewer 1's passing verdict is always required. There are exactly two exceptions. (1) The adversarial, fresh-context reviewer 2 on a RISKY PR (no marker): of a different vendor where possible, but when no third vendor is available (normal today) it may be the author's vendor, with a fresh context and the adversarial brief. That is not a quota fallback and adds nothing to `not_checked`. (2) The quota exhaustion fallback for reviewer 1 (see "Provider at its limit" below), the only case that adds "no second vendor" to `not_checked`. Cursor is optional and never a fixed review lane. Gemini/Antigravity is not a review lane.
- **Reviewer count scales with risk:** SMALL = one reviewer, RISKY = two in parallel. `review-panel` § Depth has the classification (mechanical; never downgrade a RISKY PR). "Guards/hooks that fail closed" means executable code only: `hooks/*.py`, guard scripts, CI workflows, and permission or settings files (`.claude/settings*.json`) enforced at runtime. Docs, SKILL.md and agent prompt text, READMEs, policy docs, comments, and JSON schemas with no runtime enforcement are SMALL, whatever topic they describe (process, review routing, guards). Example: a PR that edits only review-routing docs, skill text and a verdict schema (like agent-framework#60) is SMALL. No hook or test loads `policies/review-verdict.schema.json` today; a schema a hook or CI loads at runtime is RISKY.
- **Untested** rows: log each run (task, model, verdict, fix rounds) in the session's memory notes. After about 5 runs, keep the row if its work passed review as often as the house default did; otherwise drop it.
- **Rate limits:** user constraints, host capability rules, approved data boundaries, spend controls and review independence override every alternative here. Never use another member's allowance or silently move subscription work to paid API calls. Two instances do not imply two budgets or two vendors.
  - Reconcile writes and the latest head before retrying. An empty result alone is not exhaustion. Back off transient throttles per provider timing, then allow one recovery probe. Queue exhausted work until its recorded reset time, or until verified recovery when none is known, unless an authorized alternative exists. Prioritize checks and reviews on work in progress. Persist pending work and the wake condition in the handoff; avoid sleeping agents.
  - For confirmed model-specific saturation omit that model only. Keep pins and tiers. Neither local pressure nor a model-specific failure proves vendor exhaustion or activates review exceptions.
  - `claude-inflight` counts local concurrency only. It is advisory for all managed roles with [resource admission](allocation.md#resource-admission-on-macos) and for PMs with `pm_advisory_concurrency`. Otherwise stagger launches at the cap. A missing headroom signal stays unknown. Record confirmed limit failures and authorized switches in the inbox under "Limits hit". See [shadow dispatch](dispatch.md) for offline observations.
- **Effort:** start Claude agents at medium. The three pinned agent types set `effort: medium`, so `Agent` may leave effort unset. `delegate_task` has no pin: an omitted option can inherit a parent or model default, so set the allocated effort explicitly in `target.options`. High, xhigh, max or the top effort level only for hard debugging, security review or design, with a line `Effort: high because <reason of 15+ characters>` in the brief. Never write the Claude Code keyword that maximises reasoning in a brief: it raises effort on its own, and the hook treats it anywhere in the text as a request for the top level. The `effort-guard` hook (PreToolUse on `Agent` and `delegate_task`) denies a higher effort without that line, denies an unset effort on `delegate_task` to a Claude model or with no target, applies the same rule to Codex `reasoningEffort` and Cursor/Grok `effort`, and logs each grant with its reason to `hook-observe.jsonl`. Observe-only until its `enforce_from` date.
- **Provider at its limit:** consider only authorized alternatives under the constraints above. For a review, when reviewer 1's provider is at its limit, first try the next available non-author vendor. Only when every non-author vendor is exhausted does a fresh reviewer of the author's vendor take reviewer 1, with the correctness brief and `allocate review … --slot primary --no-second-vendor`, and only then does "no second vendor" go in `not_checked`. This last-resort fallback is the second of the two exceptions to the author-vendor rule (see the first Rules entry). Add every switch, not only the last-resort one, to the inbox's "Limits hit" section. If no permitted route remains, queue the review and keep the merge blocked.
- **Claude subagents:** `~/.claude/agents/` pins the model per role: `reviewer` (top), `implementer` (normal), `scout` (small). A pinned `model:` wins over `CLAUDE_CODE_SUBAGENT_MODEL`, which only sets the default for agents without one (`general-purpose`, `Explore`, ad hoc). An explicit `model` argument on the `Agent` call wins over both, so don't pass one with a pinned type. `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` would override the pins; don't set it.
- **No provider available** for a row: queue with an explicit wake condition. Review rows may use the authorized fallback above (the next non-author vendor; only when none is left, a fresh reviewer of the author's vendor as reviewer 1) and add "no second vendor" to the verdict's `not_checked` only in that last case. A quota hit is never a wait on a person.
- **House default:** what we ran before this table existed (Claude Opus for everything). It is the baseline the untested rows are compared against.
- **Merge step for Astra:** Astra's false blockers were all findings that already exist on the base branch or known nits rated `block`. The `review-panel` merge step demotes a finding that reproduces on the base branch to a follow-up issue, and drops nits not marked `Follow-up:` (listed as "noted"), so neither costs a fix round, unless the finding is what the PR's issue asks to fix (then it stays an unmet criterion).
- **Post-triage pass:** If every `block`/`fix` finding was demoted with base-branch evidence or dropped as a nit, and no acceptance criterion is unmet, the lead may record a passing verdict on that head without rerunning the review.
