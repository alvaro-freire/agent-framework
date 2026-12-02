# Model routing

Pick the model by the work, not by price. The director picks the PMs' models, and PMs pick their workers' models.
This file applies to sessions that can start agents on several providers (for example T3 Code's `delegate_task`).
Check what is available with `orchestrator_capabilities` before delegating.

| Work | First choice | Alternatives | Evidence |
|---|---|---|---|
| Director, PM, planning, ill-defined design | Claude Opus | — | default |
| Well-defined, mechanical implementation (clear brief, verify command) | Cursor Composer | Codex | vendor-recommended; untested here |
| Hard debugging, ill-defined implementation | Claude Opus | Codex | default |
| Broad reading: research sweeps, large logs, many files at once | Grok (Cursor, 500k context) | Claude Opus | vendor-recommended; untested here |
| Review, default single pass | Claude Opus | — | study 02/12/2026 |
| Review, second-vendor correctness on risky PRs | Gemini (Cursor) | Gemini (Antigravity), Grok | study 02/12/2026 (Gemini through Cursor); the others are untested |

Rules:
- **Untested** means: use it where the vendor recommends it, log the outcome (task, model, verdict, rework) in memory, and move the row to tested or drop it after about 5 runs.
- **Rate limits:** when one Claude account hits its limit, use the next Claude provider instance, or Claude through Cursor. Don't stop the work.
- **Raw model IDs** belong only in the call that starts the agent, never in repo files of projects that route through an alias layer.
