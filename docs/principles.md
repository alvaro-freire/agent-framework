# Principles

Four ideas hold this framework together. Each one exists because the opposite
was tried and cost more.

## 1. Skills are pointers

A skill holds three things: where things are, the rules the model would not
guess, and the shape of the output. Nothing the model already does well by
default. A skill that narrates a workflow the model knows gets followed
literally, ages badly, and costs context on every run.

- The `description` says **when** to trigger, with the phrases a user actually
  types. It never summarises the workflow: an agent that reads a summary follows
  the summary instead of the body.
- Keep the body short (aim for ≤60 lines; `direct` is about ten). Put long
  references in files one level deep and point at them.
- If a rule must hold every time, it is a hook, not a sentence. See `harden`.
- Write down the gotchas. They are the highest-signal lines in any skill.

## 2. The director doesn't do the work

A director session owns a goal, not the code. It starts sessions, gets each one
to completion or escalates its blocker, and checks the result against the spec at
the end.

- It keeps its context light: it reads verdicts and status lines, never diffs or
  full worker reports.
- Every workstream gets a PM between the director and the workers: a director's
  only children are PMs, started through `delegate_task` (own session, own
  context, survives the director). The PM does the rest: scouts, workers,
  reviews, merges, CI. A PM whose context nears about 200k tokens refreshes its
  handoff block and keeps working; after a compaction it re-reads the block. The `director-guard` hook
  logs direct work (observe mode).
- Workers are disposable: one issue, one worktree, one report file, on the
  tier the work needs: the PM picks it, and ill-defined work gets the top tier.

## 3. Reviews are checkable

A review is only useful if someone can check that the reviewer actually looked.

- One fresh, read-only reviewer per PR by default. Never several PRs in one reviewer.
- Review depth scales with risk. SMALL PRs get one reviewer. RISKY PRs (hooks and
  guards, CI/CD, auth and secrets, migrations, billing, public API contracts, big
  diffs, weakened tests; see `review-panel` § Depth) get two in parallel: the
  non-author vendor plus a fresh adversarial reviewer. Docs, skill text and schemas
  with no runtime enforcement are SMALL.
- The reviewer vendor is never the author vendor (Álvaro, 14/12/2026). This holds for
  the single reviewer and reviewer 1, whose passing verdict is required; the
  adversarial reviewer 2 may be the author's vendor when no third vendor is
  available, with a fresh context. Models find
  fewer bugs in their own vendor's code, and most code here is written by Claude
  agents. On a Claude-authored change reviewer 1 is Astra (Codex), which found 5 of
  12 known blockers in a blind bake-off on 14/12/2026 against 3 for Opus. Routing
  lives in `docs/model-routing.md`. A small blind study (9 PRs, 8 known
  defects, 02/12/2026) found one top-tier pass as good as three lenses at half the
  cost, while spec plus cross-vendor correctness gave the arm with the most defects
  found (4 of 8, a one-defect lead). Separate tests, conventions and validator passes
  added triage without catching more.
- Every reviewer returns the same JSON (`policies/review-verdict.schema.json`):
  a verdict with evidence for each acceptance criterion and a proof level for
  each finding. A pass without evidence is not a pass.
- A new commit voids every verdict.
- Normally at most two [fix rounds](efficient-workflow.md#fix-rounds). What is left after that goes to the person or to a
  follow-up issue. A reviewer asked to find problems will always find something;
  "skip style" and the round limit keep that from becoming a loop.

## 4. Trust by tiers, not approvals

Approving every action trains the person to type "ok" without reading. Sort
actions into tiers once instead (`policies/autonomy.md`):

- **Never**: blocked by hooks (force-push, push to protected branches, admin
  merges, printing secrets).
- **Ask**: one batched inbox file, each question with the default that applies if
  nobody answers. Work continues around it.
- **Do and log**: an action log every write lands in, a daily digest, and a spend
  cap for real money only (subscription agent work is not spend).
- **Do**: everything reversible, without ceremony.

## Credits

Built on ideas from public work by:

- Santiago Saavedra, [sskills](https://github.com/ssaavedra/sskills): orchestration
  playbooks, briefs, lead-judgment buckets for review findings.
- Lauren Tan, pstack ([Claude Code port](https://github.com/michael-denyer/pstack-claude)): the program-level agent workflow sskills grew from.
- Anthropic, [Claude Code best practices](https://code.claude.com/docs/en/best-practices)
  and the [skill authoring guide](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices).
- Every, [compound engineering](https://every.to/p/compound-engineering-the-definitive-guide):
  most effort in plan and review, and a "compound" step that makes each fix permanent.
- Mitchell Hashimoto, [My AI adoption journey](https://mitchellh.com/writing/my-ai-adoption-journey):
  every agent mistake becomes a permanent fix in the harness.
