# Model routing

Pick the model by the work, not by price. The director picks the PMs' models (it starts nothing else), and PMs pick their workers' models.
This file applies to sessions that can start agents on several providers (for example T3 Code's `delegate_task`).
Check what is available with `orchestrator_capabilities` before delegating.

| Work | First choice | Alternatives | Evidence |
|---|---|---|---|
| Director, PM, planning, ill-defined design | Claude Opus (top tier) | — | house default |
| Well-defined, mechanical implementation (clear brief, verify command): the normal tier | Cursor Composer | Codex, Claude Sonnet | vendor-recommended; untested here |
| Hard debugging, ill-defined implementation | Claude Opus | Codex | house default |
| Broad reading: research sweeps, large logs, many files at once | Grok (Cursor, 500k context) | Claude Opus | vendor-recommended; untested here |
| Review, single pass, change written by Claude (most changes) | GPT-6.3 Astra (Codex, `reasoningEffort` medium) | Gemini 4 Neon (Antigravity) | bake-off 14/12/2026: Astra 5/12 known blockers, Opus 3/12; Neon untested |
| Review, single pass, change written by a non-Claude agent (Codex, Cursor, Gemini, ...) | Claude Opus (`Agent`, `subagent_type: reviewer`) | — | house default; Opus 3/12 in the bake-off 14/12/2026 |
| Review, risky-PR panel, change written by Claude | Reviewer 1: GPT-6.3 Astra (Codex, medium). Reviewer 2: Gemini 4 Neon (Antigravity, Gemini Enterprise) | Reviewer 2 without Neon quota: fresh-context Claude with an adversarial brief | Astra 5/12 known blockers vs Opus 3/12 (bake-off 14/12/2026); Neon untested |

Rules:
- **Reviewer vendor ≠ author vendor** (Álvaro, 14/12/2026): the model or vendor that wrote the change never reviews it. This holds for the single pass and for every panel reviewer. Most changes are written by Claude agents, so Claude is the reviewer only for changes written by another vendor, or as the adversarial fallback below. Cursor is optional: its lanes are never a first choice.
- **Untested** rows: log each run (task, model, verdict, fix rounds) in the session's memory notes. After about 5 runs, keep the row if its work passed review as often as the house default did; otherwise drop it.
- **Rate limits:** when a provider hits its limit, move to the next entry in that row's Alternatives column, keeping the row's intent. For Claude, another Claude provider instance also works for work that is not review. A reviewer never falls back to the author's vendor unless nothing else is left (see "Provider at its limit"). Don't stop the work.
  - A child that ends with a 429, "usage limit", "rate limit" or "Child task completed without an assistant result" is re-dispatched with the same brief to the row's next Alternative, without asking. Log it in the spend file as `<time>\t0\tfallback: <task> <from> -> <to>`.
  - Before the limit: `claude-inflight` counts live Claude runs on this machine (the `limits` hook marks them). At its cap (`limits.inflight_max`, default 6: about 2 PMs and 4 workers), new well-defined work goes to Composer or Codex.
  - The `limits` hook writes each run that died on a usage limit to today's inbox under "Limits hit". That line is a signal, not a question.
- **Effort:** every Claude agent runs at medium. The three pinned agent types set `effort: medium`, so `Agent` may leave effort unset. `delegate_task` has no pin: a child with no effort option inherits the parent's effort or the model default (high for Sonnet), so always set `target.options` `effort: medium`. High, xhigh, max or the top effort level only for hard debugging, security review or design, with a line `Effort: high because <reason of 15+ characters>` in the brief. Never write the Claude Code keyword that maximises reasoning in a brief: it raises effort on its own, and the hook treats it anywhere in the text as a request for the top level. The `effort-guard` hook (PreToolUse on `Agent` and `delegate_task`) denies a higher effort without that line, denies an unset effort on `delegate_task` to a Claude model or with no target, applies the same rule to Codex `reasoningEffort` and Cursor/Grok `effort`, and logs each grant with its reason to `hook-observe.jsonl`. Observe-only until its `enforce_from` date.
- **Provider at its limit:** never wait for a reset. Switch at once to the next model in the table, as above. For a review, try the next reviewer that is not the author's vendor. With only the author's vendor left (for example Claude on a Claude-authored change), use a fresh-context reviewer with an adversarial brief ("find what the first review missed") or a single reviewer, and keep "no second vendor" in `not_checked`. Add the switch to the inbox's "Limits hit" section. Waiting more than 10 minutes on a quota is a bug.
- **Claude subagents:** `~/.claude/agents/` pins the model per role: `reviewer` (top), `implementer` (normal), `scout` (small). A pinned `model:` wins over `CLAUDE_CODE_SUBAGENT_MODEL`, which only sets the default for agents without one (`general-purpose`, `Explore`, ad hoc). An explicit `model` argument on the `Agent` call wins over both, so don't pass one with a pinned type. `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` would override the pins; don't set it.
- **No provider available** for a row: use Claude Opus, except for the review rows. There, use the fallback above (adversarial fresh-context reviewer, or a single reviewer) and keep "no second vendor" in the verdict's `not_checked`. A quota hit is never a wait on a person.
- **House default:** what we ran before this table existed (Claude Opus for everything). It is the baseline the untested rows are compared against.
- **Merge step for Astra:** Astra's false blockers were all findings that already exist on the base branch or known nits rated `block`. The `review-panel` merge step demotes a finding that reproduces on the base branch to a follow-up issue, so it does not cost a fix round.

## T3 / Antigravity notes

- Gemini 4 Neon runs through the Antigravity provider (Gemini Enterprise). Its 1-seat pool is exhausted until about 21/12/2026: until then reviewer 2 falls back to an adversarial Claude reviewer.
- T3's Antigravity sign-in has an upstream bug ([pingdotgg/t3code#53349](https://github.com/pingdotgg/t3code/issues/53349), fix in [#53364](https://github.com/pingdotgg/t3code/pull/53364), not merged): with "Gemini Enterprise" selected, T3 sends an auth method `agy` no longer supports.
- Until #53364 ships, keep the sign-in method on "Google account". Never press Sign in or Sign out in T3's Antigravity settings: it wipes the Enterprise keyring login.
