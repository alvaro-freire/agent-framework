# Model routing

Pick the model by the work, not by price. The director picks the PMs' models, and PMs pick their workers' models.
This file applies to sessions that can start agents on several providers (for example T3 Code's `delegate_task`).
Check what is available with `orchestrator_capabilities` before delegating.

| Work | First choice | Alternatives | Evidence |
|---|---|---|---|
| Director, PM, planning, ill-defined design | Claude Opus (top tier) | — | house default |
| Well-defined, mechanical implementation (clear brief, verify command): the normal tier | Cursor Composer | Codex, Claude Sonnet | vendor-recommended; untested here |
| Hard debugging, ill-defined implementation | Claude Opus | Codex | house default |
| Broad reading: research sweeps, large logs, many files at once | Grok (Cursor, 500k context) | Claude Opus | vendor-recommended; untested here |
| Review, default single pass | Claude Opus | — | study 02/12/2026 |
| Review, second-vendor correctness on risky PRs | Gemini (Cursor) | Gemini (Antigravity), Grok | study 02/12/2026 (Gemini through Cursor); the others are untested |

Rules:
- **Untested** rows: log each run (task, model, verdict, fix rounds) in the session's memory notes. After about 5 runs, keep the row if its work passed review as often as the house default did; otherwise drop it.
- **Rate limits:** when a provider hits its limit, move to the next entry in that row's Alternatives column, keeping the row's intent. A second-vendor reviewer must stay on a vendor other than the first reviewer's. For Claude, another Claude provider instance or Claude through Cursor also works. Don't stop the work.
- **No provider available** for a row: use Claude Opus, except for the second-vendor review row. There, skip that reviewer, write "no second vendor" in the verdict summary, and treat the PR as needing a person's review before merge.
- **House default:** what we ran before this table existed (Claude Opus for everything). It is the baseline the untested rows are compared against.
