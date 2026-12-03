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
- **Panel**, in parallel in one message, when the diff touches infra/CD, CI secrets,
  migrations, auth, credentials, prod config or money:
  - `spec` (top tier): every criterion implemented? Anything built the spec doesn't ask for?
  - `correctness` (top tier): inputs or states that give wrong output, crash, lose data
    or leak secrets; the rollback path. Run the touched tests, and check that they
    or the checks would fail if the change were wrong (lower bounds, not only upper ones).
  - `correctness` again on a second vendor (Gemini through Cursor, via `delegate_task`):
    the same brief. It is slower (about 10 min); in the study it had the most defect hits of any single lens.
- No separate tests, conventions or validator reviewers: they add triage and caught
  nothing extra. Written rules belong in lint and hooks.
- Docs-only, lockfile and config-value diffs get one reviewer at most.

Every brief asks for **places the change should also have touched** (sibling
steps, callers, other environments), not only the changed lines.

One PR per reviewer, never several. Reviewers are fresh subagents with read-only
tools; they see the diff and the spec, never the author's conversation. End each
brief with "skip style; skip nits".

Start every Claude reviewer (single pass or a panel lens) with `Agent` and
`subagent_type: reviewer`: it is pinned to the top tier and can't edit. Don't
pass `model`; it overrides the pin (and an unpinned subagent falls back to the
session's default subagent model, which may be a lower tier). A reviewer started
with `delegate_task` (another vendor, or a separate checkout) has no subagent
type: open its brief with "Act as the `reviewer` agent in
`~/.claude/agents/reviewer.md`: read-only, return only the JSON verdict", and pick
a top-tier model in its target.

Effort: reviewers run at medium. Ask for high only on a hard security or design review, with a line
`Effort: high because <reason>` in the brief (the `effort-guard` hook denies high without it). Through `delegate_task` set `effort: medium` in
`target.options`, and never write the keyword that maximises reasoning in a brief.

A reviewer's provider at its limit (Codex, Cursor, Gemini or Claude): never wait for a reset. Start the
next model in `model-routing.md` at once. With no second vendor left, use a second Claude reviewer on
the same brief with an adversarial prompt ("find what the first review missed"), or a single reviewer,
and add "no second vendor" as a `not_checked` entry in the verdict (the schema has no summary field). Add the switch to the inbox's "Limits hit"
section. Waiting more than 10 minutes on a quota is a bug.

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
