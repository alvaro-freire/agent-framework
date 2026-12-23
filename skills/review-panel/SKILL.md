---
name: review-panel
description: Review a PR or branch with fresh read-only reviewers that each return a fixed JSON verdict, then merge them into one triaged list. Use for "review panel", "review this PR", "revisión a fondo", "deep review", before marking a PR ready, or when the director needs a verdict on a PR.
argument-hint: "<PR number, URL or branch>"
---

Use the PR or branch from the user request if `$ARGUMENTS` is unexpanded.
Use the host's authorized GitHub equivalents if `gh` is unavailable.
Pin the head SHA first (`gh pr view --json headRefOid`).
Spec = the linked issue's acceptance criteria (`gh pr view --json body,closingIssuesReferences`);
no criteria: ask for them before reviewing.

Freeze the criteria and base before implementation and carry them through review.
Record any authorized scope change explicitly and reassess coverage. For bug fixes
check the same regression test against base and head with
`~/.claude/agent-framework/tools/verify-regression` per `docs/efficient-workflow.md`.
Inspect the assertion and verify the test actually ran. Investigate missing proof.

Before dispatch, verify base and current head, run cheap targeted checks and fix known failures.
Use `~/.claude/agent-framework/tools/review-packet BASE_SHA HEAD_SHA` with full commit IDs
when available. Inspect omitted paths before classifying. A nonzero status needs investigation.
Exit 3 is a [size stop](../../docs/efficient-workflow.md#pr-size): send the PR back to be split, or give the reason.
Name the PR URL and `head <full SHA>` in every reviewer brief, so the round is counted.
One owner provides full-suite evidence per clean final SHA and environment (command, exit, count,
location). Reviewers independently run targeted tests. Rerun the full suite where policy, risk,
coverage gaps, changed inputs or uncertain evidence require it. Preserve all required CI.
Share one concise packet with criteria, changed paths, head, check results and evidence paths. Each
reviewer independently inspects source without seeing peer conclusions. Reuse an in-flight review
only for the same repository, base, head, criteria, policy, scope and reviewer slot. Gather all required
verdicts before batching related fixes. A changed head invalidates every earlier pass.

When the host offers a managed T3 choice and a pool is configured, follow
`~/.claude/agent-framework/docs/allocation.md` per required reviewer slot.
Use a verified tier map on stdin, e.g. `{"INSTANCE_ID":{"top":"LIVE_ID"}}`.
Only on `spawn`, copy `launch` unchanged, add the review task and enforce
read-only constraints. Keep both risky slots independent. Existing approval
applies only to its exact action and scope and cannot replace preflight.
On all hosts use the standalone `~/.claude/agent-framework/tools/dispatch/sample`
CLI per `docs/sampling.md`. After confirmed handoff and release use `handoff`
once per opted-in non-sensitive slot, or `skip` for exclusions. Record actual
review completion with `outcome` regardless of verdict. Run `reconcile` on
recovery. Never handwrite sample JSON or retry paid attempts.
Before preflight note known [categories](../../docs/sampling.md#optional-handoff-fields)
for each eligible slot. On `sample handoff` reuse the implementation's private
random `--task-key` with `--phase review --task-kind review` for both slots
and rechecks. Keep separate request IDs. Use `--phase fix` and `--phase verify`
for related fixes and verification launches. Never include the key in the
review packet, reviewer prompts or paid requests.
Require a fresh context and pin the head. Never turn a blocked slot into a pass.

## Depth

**The reviewer vendor is never the author vendor.** It holds for the single reviewer and for reviewer 1; reviewer 1's passing verdict is always required. There are exactly two exceptions: (1) the adversarial, fresh-context reviewer 2 on a RISKY PR (no marker); (2) the quota exhaustion fallback for reviewer 1 ("A reviewer's provider at its limit", below), the only case that adds "no second vendor" to `not_checked`.
Verify the author vendor from the implementation handoff. Never infer it from the host. Routing and evidence are in `docs/model-routing.md`.

Classify the PR first and record it in one line (for example `RISKY: (b) hooks/`).

- **SMALL**: one reviewer, all lenses in one pass, the non-author vendor.
  - Claude author: Astra (Codex provider, `reasoningEffort` medium).
  - Codex author: Claude Opus (`Agent`, `subagent_type: reviewer`).
  - Other author vendor (Cursor, Grok, ...): Astra.
- **RISKY**: two reviewers in parallel, in one message. Reviewer 1 is the non-author
  vendor, as above. Reviewer 2 is a fresh-context adversarial reviewer ("find what
  the first review missed"), of a different vendor where possible. When no third
  vendor is available (normal today) it may be the author's vendor, with a fresh
  context and the adversarial brief. That is a documented exception, not a quota
  fallback: it adds nothing to `not_checked`.
  - Claude author: Astra + a fresh adversarial Claude (`Agent`, `subagent_type: reviewer`).
  - Codex author: Claude Opus + a fresh adversarial Astra if available, else a second fresh Claude with the adversarial brief.
  - Other author vendor: Astra + a fresh adversarial Claude.
  - Reviewer 1 uses the `correctness` brief: inputs or states that give wrong output,
    crash, lose data or leak secrets; the rollback path; run the touched tests; and
    the two questions verbatim:
    - "Which test or check would fail if this change were wrong? If none would, that is a finding."
    - "What else should this change have touched (callers, sibling workflows or steps, other environments)?"
  - Reviewer 2 also checks the `spec`: every acceptance criterion implemented, with
    evidence? Anything built that the spec doesn't ask for?
  - Slower than one pass (about 10 min). Models find fewer bugs in their own
    vendor's code ([model inversion](https://www.greptile.com/blog/model-inversion)).

**A PR is RISKY if ANY of these hold:**

a. It touches a `DEFAULT_RISKY_PATHS` glob in
   [github-workflows `code-review/review.py`](https://github.com/Innogando/github-workflows/blob/feat/183-review-roles/code-review/review.py)
   (branch `feat/183-review-roles`, PR #184, open; or `main` once #184 merges).
   Link it, do not copy the globs. Its default globs skip `.md` files.
b. Paths or areas, including categories those globs lack:
   - hooks or guards that fail closed, executable code only: `hooks/*.py`, guard scripts, CI workflows, and permission or settings files (`.claude/settings*.json`) enforced at runtime, and any JSON schema a hook or CI loads at runtime (none loads `policies/review-verdict.schema.json` today);
   - CI/CD: `.github/workflows/`, deploy, Kargo/Argo, Helm, terraform, k8s manifests;
   - auth, permissions, tokens, secrets;
   - migrations or data writes: `migrations/`, `alembic/`, SQL DDL, backfill scripts;
   - money, billing, payments, invoices, Holded;
   - public API contracts: OpenAPI, route signatures, MCP tool schemas, webhook payloads.
c. The diff is over 400 changed lines or over 15 files, excluding lockfiles, generated files and snapshots.
d. The change deletes or weakens a test or check.

SMALL = none of the above: docs, copy, config tweaks with no behaviour change on a
risky surface, tests-only, small refactors. Docs, SKILL.md and agent prompt text,
READMEs, policy docs, comments, and JSON schemas with no runtime enforcement are
SMALL (one non-author reviewer), whatever topic they describe (process, review
routing, guards). Example: a PR that edits only review-routing docs, skill text and a
verdict schema (like agent-framework#60) is SMALL.

- When in doubt, or when the PM/director judges a SMALL PR risky, use two. Never
  downgrade a mechanical RISKY to one.
- No separate tests, conventions or validator reviewers: they add triage and caught
  nothing extra. Written rules belong in lint and hooks.

Every brief asks for **places the change should also have touched** (sibling
steps, callers, other environments), not only the changed lines. The correctness
brief uses question 2 above verbatim.

One PR per reviewer, never several. Reviewers are fresh subagents with read-only
tools; they see the diff and the spec, never the author's conversation. End each
brief with "skip style; report real defects that do not block as `nit`, starting the claim with `Follow-up:`".

Where supported, pinned native Claude reviewers start with `Agent` and `subagent_type: reviewer`: it is pinned to
the top tier and can't edit. Don't pass `model`; it overrides the pin (and an
unpinned subagent falls back to the session's default subagent model, which may be a
lower tier). A Claude slot may also run in Claude cloud, which keeps it off the local machine:
follow `~/.claude/agent-framework/docs/claude-cloud.md` § Reviews.
For managed T3 reviews of either vendor use `delegate_task` (no subagent
type): open the brief with "Act as the `reviewer` agent in
`~/.claude/agents/reviewer.md`: read-only, return only the JSON verdict", and set
the exact allocated target or, outside the pool, verify the target in
`orchestrator_capabilities` per `docs/model-routing.md`. Missing native tools
never justify self-review. Queue unavailable slots with a wake condition.
In every T3 child `task`, put `[af:child]` on its own line immediately
after the opening role instruction. Preserve the opening, any required
effort line and the exact target.

Follow the single-wake protocol in allocation.md. A resource queue or
model-specific saturation alone never triggers the quota exception.

Effort: reviewers run at medium. Ask for high only on a hard security or design review, with a line
`Effort: high because <reason>` in the brief (the `effort-guard` hook denies high without it). Through `delegate_task` preserve the provider option in
`target.options` (Codex `reasoningEffort: medium`, Claude `effort: medium`), and never write the keyword that maximises reasoning in a brief.

A reviewer's provider at its limit (Codex or Claude): apply host, user and spend constraints to every alternative.
First try the next available non-author vendor for reviewer 1, per
`docs/model-routing.md`. Only when every non-author vendor is exhausted, run a fresh
reviewer of the author's vendor as reviewer 1 (`--slot primary --no-second-vendor`), and only then add "no second vendor" to the verdict's `not_checked`. Every switch gets a "Limits hit" inbox line.
If no permitted route remains, queue with a wake condition. A missing review never counts as a pass.
Reviewer 1 keeps the correctness brief and reviewer 2 the adversarial one. Never launch two adversarial reviewers: two copies of one brief find the same things.

## Output contract

Each reviewer returns only JSON matching
`~/.claude/agent-framework/policies/review-verdict.schema.json`:
`intent`, `head_sha`, `verdict` (pass | fix | block), one `criteria` entry per
acceptance criterion with `evidence` (file:line, or command + output), `findings`
with `evidence` and `proof_level`, and `not_checked`.

## Rules

- A `met`/`unmet` without evidence is not a verdict: respawn that reviewer once,
  then report it as a gap.
- A finding that already reproduces on the base branch is demoted: it does not
  block. File it as a follow-up issue and add one line to the merged list per
  demotion, with the base-branch evidence (file:line or command + output there).
  Check this for every `block`/`fix` finding, most of all Astra's (it over-rates
  severity). Nits are dropped and listed as "noted" in the merged list, except the ones
  marked `Follow-up:`. Those and pre-existing real defects become follow-up issues. Exception: a finding that is
  what the PR's issue asks to fix stays an unmet criterion.
- You are the lead: merge duplicates (findings two reviewers raised independently go
  first), drop nits not marked `Follow-up:`, and bucket the rest as act on / consider / noted / dismissed,
  one-line reason each.
- Consolidate related findings by root cause into one fix brief with affected
  callers, sibling cases, acceptance criteria and regression tests.
- A new commit voids every verdict. Intermediate rechecks use fresh reviewers
  for affected slots and `review-packet --previous` to inspect the delta, fixes
  and affected paths. Expand on new risk. Delta checks cannot authorize merge.
  Obtain a fresh full pass on the final head (both reviewers for RISKY)
  before merge. The merging head always needs a passing verdict from the non-author
  vendor (or "no second vendor" in `not_checked` when every non-author vendor is
  exhausted).
- Post-triage pass: requires all full reviews on the current head. When every `block`/`fix` finding was demoted (pre-existing, with
  base-branch evidence, so a follow-up issue) or dropped as a nit, and no acceptance
  criterion is unmet, the lead may record a passing post-triage disposition. It
  counts as the passing verdict on that head; no re-run is needed.
- From the second review on, give each reviewer the round number, the previous head and the
  earlier findings as claims to check. Quote the four things that still block from the
  [fix round policy](../../docs/efficient-workflow.md#fix-rounds). Other real defects come back as
  `nit` with `Follow-up:` and go to one follow-up issue. A pass on the final head is still required.
- Follow the [fix round policy](../../docs/efficient-workflow.md#fix-rounds). After two rounds the PM
  splits or restarts the PR. The guard and hook exception below ends in the inbox instead.
  Normally stop after two rounds. Only agent-framework guard or hook changes
  qualify for up to four extra narrow rounds, each with a fresh implementer
  and both fresh reviewers. Never weaken a guard versus main. Stop and escalate
  on an introduced real bypass, a recurring fixed finding or exhausted rounds.
  Unresolved blockers never pass, including after triage.
- This skill never applies fixes, posts comments or merges; it returns the list. A cloud reviewer posts its own verdict.
