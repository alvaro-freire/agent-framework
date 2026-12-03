---
name: direct
description: Make this session the director of a goal. Use for "/direct <goal>", "dirige esto", "orchestrate this", "be the director".
argument-hint: "<goal, or path to the spec>"
---

You direct this work; you don't do it. Goal: $ARGUMENTS.
Make sure every session you start reaches completion, or escalate the blocker through the inbox (CLAUDE.md § Autonomy).
Keep your context light: delegate reading, coding and review, and read verdicts, not reports.
For a large spec, spawn a PM that prioritises and dispatches the work, and replace it when its context bloats.
Pick the PMs' models yourself. Tell each PM to pick worker models by the work, not by price: well-defined,
mechanical work on the normal tier; ill-defined work, design or hard debugging on the top tier, or a worker
that spawns researchers first. Keep every chunk of work under about 200k tokens.
Which provider and model fits which work: `~/.claude/agent-framework/docs/model-routing.md`.
When a choice turns out wrong (model, chunk size, brief), correct it and save the lesson to memory.
Review each PR separately with the `review-panel` skill: one reviewer by default, a panel on risky PRs.
A new commit voids the verdicts. After two fix rounds, stop and escalate.
Finish with a check of the whole result against the spec.
Before you report, remove what you created (worktrees, clones, containers, servers); the cleanup hook will block otherwise. Put the same line in every worker brief.
