---
name: review-panel
description: Review a PR or branch with fresh read-only reviewers that each return a fixed JSON verdict, then merge them into one triaged list. Use for "review panel", "review this PR", "revisión a fondo", "deep review", before marking a PR ready, or when the director needs a verdict on a PR.
argument-hint: "<PR number, URL or branch>"
---

Target: $ARGUMENTS. Pin the head SHA first (`gh pr view --json headRefOid`).
Spec = the linked issue's acceptance criteria (`gh pr view --json body,closingIssuesReferences`);
no criteria: ask for them before reviewing.

## Depth

- **One reviewer** (normal tier), all lenses in one pass: the default.
- **Three lenses in parallel**, one message: the diff touches prod config, infra,
  auth, credentials, migrations or billing, or has 200+ changed lines.
  - `spec` (normal tier): every criterion implemented and tested? Anything built that the spec doesn't ask for?
  - `correctness` (top tier): inputs or states that give wrong output, crash, lose data or leak
    secrets; rollback path. Run the touched tests.
  - `tests` (normal tier): would the tests fail without the change? Weak assertions? Logs, docs, alerts.
- Docs-only, lockfile and config-value diffs never get three lenses.

One PR per reviewer, never several. Reviewers are fresh subagents with read-only
tools; they see the diff and the spec, never the author's conversation. End each
brief with "skip style; nits only if they change behaviour".

## Output contract

Each reviewer returns only JSON matching
`~/.claude/agent-framework/policies/review-verdict.schema.json`:
`intent`, `head_sha`, `verdict` (pass | fix | block), one `criteria` entry per
acceptance criterion with `evidence` (file:line, or command + output), `findings`
with `evidence` and `proof_level`, and `not_checked`.

## Rules

- A `met`/`unmet` without evidence is not a verdict: respawn that reviewer once,
  then report it as a gap.
- You are the lead: merge duplicates (findings two lenses raised independently go
  first), drop nits, and bucket the rest as act on / consider / noted / dismissed,
  one-line reason each.
- A new commit voids every verdict. Re-run only the lenses the fix touched.
- At most two fix rounds. What is left after that goes to the inbox (blockers) or
  a follow-up issue (the rest). Never a third loop.
- This skill never applies fixes, posts comments or merges; it returns the list.
