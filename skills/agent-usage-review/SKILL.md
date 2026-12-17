---
name: agent-usage-review
description: Review the last 14 days of local Claude and Codex activity in T3 and compare Claude Code transcripts with the separate saved baseline (approvals, "what's left for me", relays, admin bypass, context per turn, subagent models, skill usage). Use for "agent usage review", "revisa cómo trabajo con agentes", "re-análisis", or on the scheduled check-in.
allowed-tools: Read, Grep, Glob, Bash, Agent
---

# Agent usage review

## Cross-provider activity in T3

For reviews covering both hosts, start with these private local summaries.
Use the same 14-day window for both. Keep retrospective runs read-only.
Never use `--shadow` or query provider APIs to fill historical gaps.

```bash
read -r start end < <(python3 -c 'from datetime import datetime, timedelta, timezone
now = datetime.now(timezone.utc).replace(microsecond=0)
print((now - timedelta(days=14)).isoformat(), now.isoformat())')
~/.claude/agent-framework/tools/dispatch/t3-dispatch-report --since "$start" --until "$end"
~/.claude/agent-framework/tools/dispatch/t3-token-report --since "$start" --until "$end"
```

Report launches, requested effort and errors by vendor alongside measured
child tokens and coverage diagnostics. Launches include retries. Child usage
can be partial. Flag missing sources, unlinked sessions and null usage as
unknown. Keep shared unattributed usage separate. Never add overlapping
transcript totals or write T3 metrics into the Claude baseline. If one source
is unavailable, continue with the others.

## Claude Code transcript baseline

Run from either host using the shared Claude Code transcript archive. This
extractor excludes Codex sessions. If the archive or in-window sample is
missing, report the gap, skip steps 1–3 and leave the baseline intact.
Baseline and targets: `~/.claude/agent-usage-baseline.local.md` (private). If it
doesn't exist, this run creates it.

## 1. Metrics (local, one command)

```bash
OUT=$(mktemp -d) || exit 1
set -o pipefail
python3 ~/.claude/agent-framework/skills/agent-usage-review/extract.py "$OUT" | sed -n '/KEY METRICS/,$p'
```

It scans `~/.claude/projects/**/*.jsonl` once per physical file and counts events
timestamped within the last 14 days. Only sessions with an in-window event
retain untimed titles, permission modes and cumulative cost snapshots. Those
snapshots describe the whole session and never contribute to window token totals.
Keep the output directory private. Never print raw transcripts into the conversation.

## 2. Compare with the baseline

Metrics: bare approvals; "what is left for me" questions; "X replied" relays;
"session opened" notices; admin-bypass requests; `!` commands; share of cache
reads from sessions above 200k context per turn; subagents inheriting the top
model; uses of each of your skills.

KEY METRICS prints every line as `raw -> filtered` (old filter -> new human-prompt filter in
`filters.py`) plus how many prompts each rule dropped. Compare the *filtered* value to the baseline.
Report each line as baseline → now with ↑/↓. Then name the two biggest
remaining gaps. Do not re-list what improved.

## 3. Qualitative pass (only if a metric did not move)

Split the human prompts into ~3 chunks (`### ` blocks of `prompts.txt`, which already
holds only filtered human prompts; `dropped.txt` lists the rest with the rule that dropped them). Review locally unless the host permits delegation and sharing these
private prompts. If permitted, follow the allocation guide for managed T3
choices and use a small-tier worker per chunk. Ask for: repeated workflows, corrections, relay
toil, cost smells and quality smells, each with short quotes and session prefixes,
in at most ~600 words.

## 4. Output

In the user's language, in the terminal: the comparison table, the two biggest
gaps, and one concrete change for each (skill, hook, setting or habit). Only with a valid Claude
sample, append dated Claude transcript metrics to the baseline file.
