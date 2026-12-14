---
name: review-panel
description: Review a PR or branch with fresh read-only reviewers that each return a fixed JSON verdict, then merge them into one triaged list. Use for "review panel", "review this PR", "revisión a fondo", "deep review", before marking a PR ready, or when the director needs a verdict on a PR.
argument-hint: "<PR number, URL or branch>"
---

Target: $ARGUMENTS. Pin the head SHA first (`gh pr view --json headRefOid`).
Spec = the linked issue's acceptance criteria (`gh pr view --json body,closingIssuesReferences`);
no criteria: ask for them before reviewing.

## Depth

- **One reviewer** (top tier), all lenses in one pass: the default. It catches as
  much as a three-lens panel for about half the tokens and half the triage.
- **Panel**, started in parallel in one message, when the diff touches a risky path:
  the `DEFAULT_RISKY_PATHS` globs in
  [Innogando/github-workflows `code-review/review.py`](https://github.com/Innogando/github-workflows/blob/main/code-review/review.py)
  (infra/deploy, CI secrets and workflows, auth, migrations, money/billing). As of
  14/12 the constant is not on `main` yet — use the [Risky detection section in
  github-workflows#183](https://github.com/Innogando/github-workflows/pull/183)
  until that PR merges, then switch the link to the file above (one source of truth;
  do not copy the globs here).
  - `spec` — may be Claude (`Agent`, `subagent_type: reviewer`): every acceptance
    criterion implemented, with evidence? Anything built that the spec doesn't ask for?
  - `correctness` — **non-Anthropic**, via `delegate_task` (first choice and
    alternatives from `docs/model-routing.md`: Gemini through Cursor, Gemini through
    Antigravity, Codex/OpenAI). Brief: inputs or states that give wrong output,
    crash, lose data or leak secrets; the rollback path; run the touched tests; and
    the two questions verbatim:
    - "Which test or check would fail if this change were wrong? If none would, that is a finding."
    - "What else should this change have touched (callers, sibling workflows or steps, other environments)?"
    It is slower (about 10 min). Most of our code is written by Claude agents, and
    models find fewer bugs in their own vendor's code ([model
    inversion](https://www.greptile.com/blog/model-inversion)); the D4 metric in
    [github-workflows#183](https://github.com/Innogando/github-workflows/pull/183)
    may revise this.
- No separate tests, conventions or validator reviewers: they add triage and caught
  nothing extra. Written rules belong in lint and hooks.
- Docs-only, lockfile and config-value diffs get one reviewer at most.

Every brief asks for **places the change should also have touched** (sibling
steps, callers, other environments), not only the changed lines. The correctness
brief uses question 2 above verbatim.

One PR per reviewer, never several. Reviewers are fresh subagents with read-only
tools; they see the diff and the spec, never the author's conversation. End each
brief with "skip style; skip nits".

The single pass and `spec` on a risky PR start with `Agent` and
`subagent_type: reviewer`: it is pinned to the top tier and can't edit. Don't
pass `model`; it overrides the pin (and an unpinned subagent falls back to the
session's default subagent model, which may be a lower tier). `correctness` on a
risky PR always starts with `delegate_task` (no subagent type): open its brief
with "Act as the `reviewer` agent in `~/.claude/agents/reviewer.md`: read-only,
return only the JSON verdict", and pick a top-tier non-Anthropic model in its
target per `docs/model-routing.md`.

Effort: reviewers run at medium. Ask for high only on a hard security or design review, with a line
`Effort: high because <reason>` in the brief (the `effort-guard` hook denies high without it). Through `delegate_task` set `effort: medium` in
`target.options`, and never write the keyword that maximises reasoning in a brief.

A reviewer's provider at its limit (Codex, Cursor, Gemini or Claude): never wait for a reset. When the
**correctness** provider is at its limit, move at once to the next **non-Anthropic** alternative in
`model-routing.md`; the correctness vendor must always differ from the spec vendor. If no
non-Anthropic provider is left, run correctness on Claude with the adversarial prompt ("find what the
first review missed") and add "no second vendor" (and "correctness on Anthropic") to the verdict's
`not_checked`, plus the "Limits hit" inbox line. If the **spec** provider (Claude) is at its limit, spec
may move to another vendor as long as it is not the correctness vendor. Never wait more than 10 minutes
on a quota.

## Output contract

Each reviewer returns only JSON matching
`~/.claude/agent-framework/policies/review-verdict.schema.json`:
`intent`, `head_sha`, `verdict` (pass | fix | block), one `criteria` entry per
acceptance criterion with `evidence` (file:line, or command + output), `findings`
with `evidence` and `proof_level`, and `not_checked`.

## Rules

- A `met`/`unmet` without evidence is not a verdict: respawn that reviewer once,
  then report it as a gap.
- You are the lead: merge duplicates (findings two reviewers raised independently go
  first), drop nits, and bucket the rest as act on / consider / noted / dismissed,
  one-line reason each.
- A new commit voids every verdict. Re-run only the reviewers whose area the fix touched.
- At most two fix rounds. What is left after that goes to the inbox (blockers) or
  a follow-up issue (the rest). Never a third loop.
- This skill never applies fixes, posts comments or merges; it returns the list.