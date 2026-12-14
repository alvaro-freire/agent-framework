---
name: review-panel
description: Review a PR or branch with fresh read-only reviewers that each return a fixed JSON verdict, then merge them into one triaged list. Use for "review panel", "review this PR", "revisión a fondo", "deep review", before marking a PR ready, or when the director needs a verdict on a PR.
argument-hint: "<PR number, URL or branch>"
---

Target: $ARGUMENTS. Pin the head SHA first (`gh pr view --json headRefOid`).
Spec = the linked issue's acceptance criteria (`gh pr view --json body,closingIssuesReferences`);
no criteria: ask for them before reviewing.

## Depth

**The reviewer vendor is never the author vendor.** It holds for the single pass and
for every panel reviewer. Find the author first (the PR's agent or branch; most
changes are written by Claude agents). Routing and evidence are in `docs/model-routing.md`.

- **One reviewer**, all lenses in one pass: the default. It catches as much as a
  three-lens panel for about half the tokens and half the triage.
  - Change written by Claude: GPT-6.3 Astra (Codex, `reasoningEffort` medium).
  - Change written by another vendor (Codex, Cursor, Gemini, ...): Claude
    (`Agent`, `subagent_type: reviewer`).
- **Panel**, started in parallel in one message, when the diff touches a risky path:
  the `DEFAULT_RISKY_PATHS` globs in
  [Innogando/github-workflows `code-review/review.py`](https://github.com/Innogando/github-workflows/blob/main/code-review/review.py)
  (infra/deploy, CI secrets and workflows, auth, migrations, money/billing). As of
  14/12 the constant is not on `main` yet — use the [Risky detection section in
  github-workflows#183](https://github.com/Innogando/github-workflows/pull/183)
  until that PR merges, then switch the link to the file above (one source of truth;
  do not copy the globs here).
  - Reviewer 1 = `correctness`: inputs or states that give wrong output, crash, lose
    data or leak secrets; the rollback path; run the touched tests; and the two
    questions verbatim:
    - "Which test or check would fail if this change were wrong? If none would, that is a finding."
    - "What else should this change have touched (callers, sibling workflows or steps, other environments)?"
    On a Claude-authored change it is GPT-6.3 Astra. On a change written by another
    vendor it is Claude.
  - Reviewer 2 = `spec`: every acceptance criterion implemented, with evidence?
    Anything built that the spec doesn't ask for? On a Claude-authored change it is
    Gemini 4 Neon (Antigravity, Gemini Enterprise) when it has quota; otherwise a
    fresh-context Claude reviewer with an adversarial brief ("find what the first
    review missed"). On a change written by another vendor it is a third vendor,
    neither the author's nor Claude (Neon on a Codex-authored change, Astra on a
    Gemini-authored one); with no third vendor, a second fresh-context Claude
    reviewer with an adversarial brief.
  - Slower than a single pass (about 10 min). Models find fewer bugs in their own
    vendor's code ([model inversion](https://www.greptile.com/blog/model-inversion));
    the D4 metric in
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

Claude reviewers start with `Agent` and `subagent_type: reviewer`: it is pinned to
the top tier and can't edit. Don't pass `model`; it overrides the pin (and an
unpinned subagent falls back to the session's default subagent model, which may be a
lower tier). Non-Claude reviewers always start with `delegate_task` (no subagent
type): open the brief with "Act as the `reviewer` agent in
`~/.claude/agents/reviewer.md`: read-only, return only the JSON verdict", and set
the target per `docs/model-routing.md`:
- Astra: Codex provider, model `gpt-6.3-astra`, `reasoningEffort: medium`.
- Neon: Antigravity provider, model `gemini-4-neon`.

Effort: reviewers run at medium. Ask for high only on a hard security or design review, with a line
`Effort: high because <reason>` in the brief (the `effort-guard` hook denies high without it). Through `delegate_task` set `effort: medium` in
`target.options`, and never write the keyword that maximises reasoning in a brief.

A reviewer's provider at its limit (Codex, Antigravity or Claude): never wait for a reset.
Move at once to the next reviewer that is not the author's vendor, per
`docs/model-routing.md`. If only the author's vendor is left (for example Claude on a
Claude-authored change), run an adversarial fresh-context reviewer ("find what the
first review missed") and keep "no second vendor" in the verdict's `not_checked`.
Every switch gets a "Limits hit" inbox line. Without Astra on a Claude-authored panel,
Neon takes reviewer 1 and an adversarial Claude takes reviewer 2. Never wait more than 10 minutes on a quota.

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
  Check this for every `block`/`fix` finding, most of all Astra's. Exception: a
  finding that is what the PR's issue asks to fix stays an unmet criterion.
- You are the lead: merge duplicates (findings two reviewers raised independently go
  first), drop nits, and bucket the rest as act on / consider / noted / dismissed,
  one-line reason each.
- A new commit voids every verdict. Re-run only the reviewers whose area the fix touched,
  but the current head must always have a passing verdict from a reviewer that is not the
  author's vendor: if the re-run left only author-vendor verdicts, re-run that reviewer too
  (or record "no second vendor" in `not_checked` when none is available).
- At most two fix rounds. What is left after that goes to the inbox (blockers) or
  a follow-up issue (the rest). Never a third loop.
- This skill never applies fixes, posts comments or merges; it returns the list.