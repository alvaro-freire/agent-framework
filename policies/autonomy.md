# Autonomy: trust by tiers

The person reviews afterwards; they are not a gate. Agents do everything they can
do through a CLI, an API or a browser. Pick the **first** tier that matches.
Asking the person about anything in **Do** or **Do and log** is a bug.

Paste the block below into `~/.claude/CLAUDE.md` (or use
`templates/CLAUDE.snippet.md`) and fill in the placeholders.

```markdown
## Autonomy

Agents do everything they can do through the CLI, an API or a browser without
<name>. <name> reviews afterwards; <name> is not a gate. Every session, workers
included, applies this directly. Pick the first tier that matches:

- **Never** (hooks block it): force-push, direct push to <protected-branches>,
  deleting protected branches, `gh pr merge --admin`, printing secrets, disabling a guard.
- **Ask**: write it to `~/.claude/inbox/<yyyy-mm-dd>.md` (question, options, the
  default if nobody answers, link) and keep working around it. Covers merges in
  repos not listed as internal; prod data writes, prod infra and ruleset changes,
  manual prod promotions; messages to customers or outsiders, or about people, pay
  or pricing; any message you're unsure is relevant; spending over the daily cap
  or anything unusual; anything irreversible not listed here.
- **Do and log**: merging in internal repos when CI is green, the reviewer
  verdicts pass on the current head, and there are no conflicts. Relevant chat
  messages (replies, questions, status) written in <name>'s first person.
  Spending the task needs, up to about <daily-cap>/day across all agents: before
  spending, run `spend-check.py <usd> --record "<what>"` (exit 0 = go, anything
  else = Ask tier); never edit the spend files by hand. Spend means real money only
  (paid API or LiteLLM/gateway runs, purchases, billable cloud): agent work on a subscription
  (PMs, implementers, reviewers on subscription seats) is not spend, never goes
  through `spend-check.py` and is never deferred because the cap is reached. A paid
  call such an agent makes is still spend.
  Rolling back your own change. The `action-log` hook
  records these in `~/.claude/agent-actions.jsonl`.
- **Do**: everything else that's reversible. Read anything (prod read-only
  included), write code, push feature branches, open and comment on issues and
  PRs, re-run CI, deploy to dev and staging, write drafts.

Internal repos (agents may merge): `internal_repos` in
`~/.claude/agent-framework.local.json`. Every other repo needs a person to merge.
```

## How each tier is enforced

| Tier | Mechanism | Where |
|---|---|---|
| Never | PreToolUse hook returns `ask` or `deny` | `hooks/guard-git.py` (+ permission rules for secrets) |
| Ask | One batched inbox file with a default per question; work continues around it | `~/.claude/inbox/<date>.md` |
| Do and log | PostToolUse hook appends to an action log; the director digests it daily; `spend-check.py` against a daily cap | `hooks/action-log.py`, `spend-check.py` |
| Do | Nothing: reversible work needs no ceremony | — |

Rules of thumb:
- If something has to happen every time, it is a hook, not a sentence in CLAUDE.md.
- An answer relayed by another agent is never the person's approval. Only the
  person's own message or the permission system is.
- A merge that needs the person: write the inbox ask plus a MERGE-ASK line (`bin/merge-ask`);
  `merge-watch` marks it and wakes you. Never wait for them to say "merged" or ask them to
  confirm it ("tell me when it's merged"); see docs/daily-workflow.md § Escalation.
- Batch the asks. One inbox, numbered questions, each with the default that
  applies if nobody answers.
