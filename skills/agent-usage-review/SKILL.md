---
name: agent-usage-review
description: Review how you have worked with agents over the last 14 days of local Claude Code transcripts and compare it with your saved baseline (approvals, "what's left for me", relays, admin bypass, context per turn, subagent models, skill usage). Use for "agent usage review", "revisa cómo trabajo con agentes", "re-análisis", or on the scheduled check-in.
allowed-tools: Read, Grep, Glob, Bash, Agent
---

# Agent usage review

Measures whether the last changes to your agent setup worked.
Baseline and targets: `~/.claude/agent-usage-baseline.local.md` (private). If it
doesn't exist, this run creates it.

## 1. Metrics (local, one command)

```bash
OUT=<scratchpad>/review; mkdir -p "$OUT"
python3 ~/.claude/skills/agent-usage-review/extract.py "$OUT" | sed -n '/KEY METRICS/,$p'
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
holds only filtered human prompts; `dropped.txt` lists the rest with the rule that dropped them). Give each chunk
to a subagent on the small tier. Ask for: repeated workflows, corrections, relay
toil, cost smells and quality smells, each with short quotes and session prefixes,
in at most ~600 words.

## 4. Output

In the user's language, in the terminal: the comparison table, the two biggest
gaps, and one concrete change for each (skill, hook, setting or habit). Append a
dated line with the new numbers to the baseline file.
