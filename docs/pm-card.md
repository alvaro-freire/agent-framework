# PM card

What a PM needs for normal work, on one page. Read this instead of the long
guides. Open a long guide only for the case named next to its link, and only
that section. The long guides win when they disagree with this page.

Paths below are relative to `~/.claude/agent-framework/`.

## Your scope

- One PR, or two that depend on each other. Hand anything else back to the
  director.
- You coordinate. Workers write code, reviewers review. You never do both.
- Read your brief and your checkpoint, then only the files they name.

## Start

- New assignment: there is no checkpoint yet and `show` fails. Start from the
  brief, and make the first save without `--revision`.
- Taking over: `tools/pm-state show KEY`, confirm you are the PM it names, check
  the live head of the PR (the checkpoint can be old), then do its `next` step.
- Risky work: agree on what done means before anyone codes.
  [How](efficient-workflow.md#agree-on-done-first).

## Launch a worker

Take the live model IDs from the brief. Call `orchestrator_capabilities` only
if the brief has none: the answer is long. Then run one preflight per child:

```sh
echo '{"INSTANCE_ID":{"normal":"LIVE_ID"}}' | ~/.claude/agent-framework/tools/dispatch/allocate implement KEY --risk small --catalog
```

| Child | Role and tier | Extra flags |
| --- | --- | --- |
| Implementer, small | `implement`, `normal` | `--risk small` |
| Implementer, risky | `implement`, `normal` | `--risk risky --work-mode isolated` |
| Search or live check | `extract`, `small` | `--risk small` |
| Risky investigation | `extract`, `debug` or `design` | `--risk risky --work-mode read-only` |
| Reviewer | `review`, `top` | `--risk small\|risky --author VENDOR --head FULL_SHA --slot primary\|adversarial --fresh` |

`--catalog` always goes last. What the answer means:

- `spawn`: launch once with `delegate_task`, copying `launch` unchanged. Put
  `[af:child]` on its own line after the opening role instruction. Then run
  `allocate release LEASE`. Release also when the launch fails. To retry a
  failed launch, confirm it is over and add `--instance ORIGINAL_ID`.
- `queue`: save the reason, set one wake and end the turn. Retry once on the
  wake. Never poll. For a `resource-*` reason, see [Cloud](#cloud).
- `join`: the work is already running. Find it.
- `manual`: read the reason in [allocation.md](allocation.md#caller-protocol).

After the release, record it once with `tools/dispatch/sample handoff`, or
`sample skip` for sensitive work, and `sample outcome` when the work ends:
[sampling.md](sampling.md).

If the project cannot host the edits, make your own worktree:
[allocation.md, Own worktree](allocation.md#own-worktree).

## Reviews

- SMALL: one reviewer. RISKY: two in parallel, the correctness one and the
  adversarial one. Neither sees the other's conclusions.
- A PR is RISKY if any of these holds. In doubt, use two. Full list: "Depth" in
  the [review-panel skill](../skills/review-panel/SKILL.md).
  - It touches executable guards or hooks, permission settings, CI, deploy or
    infrastructure, auth, tokens, secrets, migrations, data writes, money, or a
    public API contract.
  - It has over 400 changed lines or over 15 files.
  - It deletes or weakens a test or check.
- Open every reviewer brief like this, or the round is not counted: "Act as the
  `reviewer` agent in `~/.claude/agents/reviewer.md`.", then `[af:child]` on its
  own line, then the PR URL and `head FULL_SHA`. Add the criteria, the round
  number and the earlier findings. The reviewer is read-only and returns only
  the JSON verdict.
- Reviewer 1 is not of the author's vendor. If that vendor is out of quota,
  see "A reviewer's provider at its limit" in the same skill.
- A new commit voids the verdicts. A missing, cut or `fix` verdict is not a
  pass.
- At most two fix rounds. Then, without asking, split the PR or close it and
  restart once with a fresh implementer. Guard and hook changes in
  agent-framework have [their own limit](efficient-workflow.md#fix-rounds).
- Aim for 400 changed lines per PR. Split anything over 1,000.

## Cloud

Claude review slots may run in the Claude cloud, and so may SMALL implementation in an
internal repo when only local resources block it. Read
[claude-cloud.md](claude-cloud.md) before your first cloud launch, not before.
Each `RemoteTrigger` answer is long, so call it only to launch or to check a
run that is late.

## PRs and waiting

- Queue a watch with `tools/pm-state watch KEY PM URL FULL_SHA`, give the
  director its ID, then end the turn. Only the director watches PRs.
- After a PR wake, record the progress, then `tools/pm-state ack KEY PM ID`.
- Merge only what your brief and the host's rules allow, pinned to the
  reviewed head.

## Keep your context small

- Filter command output. Ask for the fields you need, not whole files or logs.
- For a noisy check use `tools/compact-log --save`.
- Load a tool by its exact name, and only when you need it.
- Don't read other PMs' notes or PRs.

## Hand back

At 180000 active tokens, or when only a wait is left:

1. `tools/pm-state save KEY DIRECTOR PM --revision N` with five fields as JSON on
   stdin: objective, ownership, decisions, evidence, next. Format:
   [pm-state.md](pm-state.md#checkpoint-and-rotate).
2. Release leases. Name every worker, wake and worktree that is still alive.
3. Reply in a few lines: what changed, the next step, and
   `PR <full URL>, head <full SHA>, checks and reviews <state>`.

When all the work is done and every watch is acknowledged, save, then close it with
`tools/pm-state finish KEY DIRECTOR PM REVISION`.
