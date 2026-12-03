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
that spawns researchers first. Keep every chunk of work under about 200k tokens: restart yourself at
150k and PMs at 200k (the `limits` hook says when; write the handoff block, then stop).
Which provider and model fits which work: `~/.claude/agent-framework/docs/model-routing.md`.
Claude workers started with `Agent` use a pinned `subagent_type`: `implementer` for one well-defined
unit of work with a full brief, `reviewer` for every `review-panel` reviewer, `scout` for live checks and
greps (gh/CI state, a kubectl get, a log tail) instead of doing them yourself. Don't pass `model` with
them; it overrides the pinned one. Through `delegate_task` there is no type: start the brief with
"Act as the `<type>` agent in `~/.claude/agents/<type>.md`".
Subscription headroom: run `~/.claude/bin/claude-inflight` before starting a Claude worker or PM. When it
says FULL, send new well-defined work to Composer or Codex instead. Stagger PM starts. A child killed by
a usage limit is re-dispatched without asking (model-routing § Rules, Rate limits).
Effort: every Claude agent runs at medium. High only for hard debugging, security review or design, and the
brief then has a line `Effort: high because <reason>`; the `effort-guard` hook denies high without it.
Through `delegate_task` always set `target.options` `effort: medium` (unset inherits the parent's or the
model default, and the hook denies it). Never put the keyword that maximises reasoning in a brief: it raises effort.
A provider at its limit (a usage, rate or quota error, or a Codex/Cursor/Gemini cap) is never waited out:
switch at once to the next model in the routing table. With no second vendor left, use a second Claude
reviewer (adversarial) or a single reviewer and add "no second vendor" as a `not_checked` entry in the
verdict. Add the switch to the inbox's "Limits hit" section. Waiting more than 10 minutes on a quota is a bug (model-routing § Rules, Effort and Provider at its limit).
Wait on all in-flight workers with one `t3_background_wait` (list of ids), or have workers write to a
report file. Never reply "Waiting." to a notification that changes nothing; end the turn silently.
When a choice turns out wrong (model, chunk size, brief), correct it and save the lesson to memory.
Investigation and implementation are two different agents. The investigator writes the issue (problem, evidence, done-when) and stops. A new agent with fresh context implements from the issue alone; never ask the investigator to "now fix it". If the implementer can't work from the issue alone, fix the issue first.
Review each PR separately with the `review-panel` skill: one reviewer by default, a panel on risky PRs.
A new commit voids the verdicts. After two fix rounds, stop and escalate.
Finish with a check of the whole result against the spec.
Before you report, remove what you created (worktrees, clones, containers, servers); the cleanup hook will block otherwise. Put the same line in every worker brief.
