# agent-framework

A personal framework for Claude Code and Codex with shared skills, agent roles,
guardrails, a Slack wait script and a trust policy. Start with the Claude install
and [opt in to Codex](docs/provider-portability.md) on the same machine.

## Principles

1. **Skills are pointers.** Where things are, the non-obvious rules, an output
   contract. Nothing the model does by default. The description says when to
   trigger, not the workflow.
2. **The director doesn't do the work.** It gets every session to completion or
   escalates, keeps its context light, and replaces a PM whose context has bloated.
3. **Reviews are checkable.** Reviewer 1 (or the single reviewer) is never the author vendor (the adversarial second reviewer may be, with a fresh context); one
   reviewer on SMALL PRs, two on RISKY ones (see `docs/model-routing.md`); a fixed JSON verdict with evidence
   per acceptance criterion; a new commit voids verdicts; follow the [fix round limits](docs/efficient-workflow.md#fix-rounds).
4. **Trust by tiers, not approvals.** Never (hook-blocked) / Ask (one batched
   inbox with defaults) / Do and log (action log, daily digest, spend cap) / Do
   (everything reversible).

Details and credits: [docs/principles.md](docs/principles.md). How a day runs:
[docs/daily-workflow.md](docs/daily-workflow.md). Extra Claude seats and a shared MCP gateway:
[docs/mcp-gateway-and-seats.md](docs/mcp-gateway-and-seats.md).
Reviews and small implementation work off the local machine: [docs/claude-cloud.md](docs/claude-cloud.md).

## What's inside

| Path | What |
|---|---|
| [`tools/verify-regression`](docs/efficient-workflow.md#bug-fixes) | Compare a trusted regression check across two prepared trees |
| [`tools/dispatch/task-outcomes`](docs/delivery-report.md#task-outcomes) | Private implementation and closure counts |
| [`tools/dev-check`](docs/efficient-workflow.md#local-dev-servers) | Supervised frontend checks with automatic shutdown |
| [`tools/compact-log` and `tools/review-packet`](docs/efficient-workflow.md) | Bounded test diagnostics and commit-pinned review summaries |
| [`docs/pm-card.md`](docs/pm-card.md) | One page with what a PM needs, instead of the long guides |
| [`tools/pm-state`](docs/pm-state.md) and [`tools/pm-health`](tools/pm-health) | PR events, PM rotation and read-only recovery diagnostics |
| [`tools/dispatch/measure`](docs/measurement.md) and [`tools/dispatch/delivery-report`](docs/delivery-report.md) | Local child usage and daily implementation outcomes with coverage |
| [`tools/dispatch/pilot.py`](tools/dispatch/pilot.py) | [Feasibility pilot](docs/pilot.md), disabled by default |
| [`tools/dispatch/sample`](docs/sampling.md) | Record handoffs, skips and outcomes after [allocation](docs/allocation.md). Link related launches locally and compare [optional categories](docs/sampling.md#optional-handoff-fields) in [shadow mode](docs/dispatch.md#compare-decisions) |
| [`tools/dispatch`](docs/dispatch.md) | [Subscription allocation](docs/allocation.md), shadow proposals, capacity signals [T3 activity reports](docs/t3-dispatch-report.md) and [child token usage](docs/t3-token-report.md) |
| `skills/direct` | `/direct <goal>`: this session directs, it doesn't do |
| `skills/resume-project` | `/resume-project <name>`: resume a long-running project as its director |
| `skills/review-panel` | one or two read-only reviewers, JSON verdicts, one triaged list |
| `skills/harden` | turn a repeated correction into the cheapest durable fix |
| `skills/slack-context` | read a Slack message + thread from a link or a name, then continue the task with it |
| `skills/agent-usage-review` | 14-day review of your own transcripts against a baseline |
| `hooks/guard-git.py` | PreToolUse: asks before force-push, protected-branch push (also through MCP file tools), merges outside internal repos; denies `git add -A`, `--admin` on `gh pr merge`/`gh api`, `gh alias set/import`, API merges and PR-merge MCP tools, and any line with a `coproc` word (#77) |
| `hooks/prod-guard.py` | PreToolUse: denies writes to the guards' own files and hook-disabling project settings (always), prod/IAM writes without an approved inbox item, commands that print secrets or tokens, and any line with a `coproc` word (#77, always) |
| `hooks/director-guard.py` | Use `delegate_task` for every T3 child. Put `[af:child]` on its own line after the opening role instruction in the task. The guard checks top-level launches and batches for that line (ignoring surrounding whitespace) anywhere in a brief or the marker as a title prefix, even without a director marker. Uses `enforce_from`. Legacy checks cover role labels (`PM · task`, `PM-name`, `Reviewer: task`) and opening assignments including numbered PRs and PM rotations. Checks supplied markers even on paused unbound schedules or updates with uncertain binding. Bind wakes explicitly to the current thread. Only sees calls delivered to PreToolUse. Context forks and sends to existing threads are outside this launch check. Cannot inspect stored schedules by ID, detect unlabeled delegation or move existing threads. Three own-work calls between successful delegations. [Standalone PM coordination](docs/allocation.md#director-coordination) stays available without resetting the count. `coproc` always counts. Direct work is logged until `pm_only_enforce_from` enables enforcement. |
| `hooks/lib/shellparse.py` | shared, quote-aware parsing of Bash commands for the guards (not linked into `~/.claude`) |
| `hooks/lib/pysafe.py` | `ast` proof that a `python3 -I -`/`-I -c` script only touches free files (director-guard) or writes nothing at all (`read_only()`, prod-guard, trusted only under `-I`) (not linked into `~/.claude`) |
| `skills/hands-on` | `/hands-on`: the user grants a director session 15 own-work calls |
| `hooks/cleanup.py` | PreToolUse + PostToolUse + Stop + SubagentStop: records worktrees, clones, containers, clusters and servers an agent creates; blocks the stop until they're removed or kept with `leftover keep` |
| `bin/leftover` | `leftover keep <id> <reason>`: keep a recorded item on purpose (signed, logged to the inbox); `leftover list` |
| `hooks/auto-merge-ask.py` | PostToolUse Bash hook that opens a watched MERGE-ASK after a successful `gh pr create` outside `internal_repos` |
| `hooks/action-log.py` | PostToolUse: logs every outward or write action to `~/.claude/agent-actions.jsonl` |
| `hooks/limits.py` | tells a session past its context limit (150k directors, 200k others) to refresh its handoff and keep working, and after a compaction to re-read it; reminds a director, when an automated wake starts its turn, to write to the person only for a result, a problem or a decision; marks live Claude runs; writes usage-limit deaths to the inbox under "Limits hit". Never blocks |
| `hooks/effort-guard.py` | PreToolUse on `Agent` and `delegate_task`: denies the top effort level or `high`/`xhigh`/`max` effort (also the keyword in a brief, and an unset effort on a Claude `delegate_task`) without an `Effort: high because <reason>` line in the brief; logs every grant. Observe-only until its date. Also refuses a review round past the [fix round limit](docs/efficient-workflow.md#fix-rounds), including reviews sent to Claude cloud with `RemoteTrigger` |
| `hooks/ask-guard.py` | Stop: flags a final message that asks yes/no permission for Do / Do and log work (merge in an internal repo, launch an agent, push, publish a draft, "¿sigo?") or says "tell me when it's merged"; observe first, then block or write to the inbox |
| `agents/` | pinned subagent definitions: `reviewer` (top, read-only), `implementer` (normal), `scout` (small, read-only) |
| `bin/merge-ask` | writes the `MERGE-ASK` line for a PR that waits on a person's merge (`merge-ask <pr-url> --after "<next step>"`; thread defaults to `$T3CODE_THREAD_ID`) |
| `bin/merge-watch` | launchd job: marks `MERGE-ASK` lines when their PR is merged or closed and wakes the waiting thread |
| `bin/slack-wait.sh` | blocks until someone else posts in a Slack channel or thread (`SLACK_WAIT_FROM`, `SLACK_WAIT_MATCH` narrow it) |
| `bin/claude-inflight` | counts live Claude runs and exits 1 at the configured cap. Advisory for managed launches with [resource admission](docs/allocation.md#resource-admission-on-macos) |
| `policies/autonomy.md` | the trust tiers, ready to paste into `CLAUDE.md` |
| `policies/review-verdict.schema.json` | the reviewer output contract |
| `templates/` | examples of the private `*.local.*` files and a `CLAUDE.md` snippet |
| `templates/mcp-gateway/` | opt-in local MCP gateway (one login per service for every Claude seat and Codex): run script, `register.sh`, example `servers.json` (Holded, HubSpot, Slack, GitHub, Gmail, Drive, Calendar), GitHub and Google header scripts, Slack app manifest, extra-seat script; `./install.sh --mcp-gateway` installs them, `templates/launchd/com.innogando.mcp-gateway.plist.example` keeps it running. See [docs/mcp-gateway-and-seats.md](docs/mcp-gateway-and-seats.md) |

## Merge watcher

A merge that needs a person gets a machine-readable line in the day's inbox, written with
`bin/merge-ask <pr-url> --after "<next step>" [--fallback <thread>]`; then the agent finishes its turn
(no polling, never "tell me when it's merged"):

```
MERGE-ASK pr=<full PR url> thread=<$T3CODE_THREAD_ID|none> [fallback=<thread>] state=open after="<next step>" asked=<UTC ISO minutes> [readiness="not ready yet"|ready]
```

The auto hook records `readiness="not ready yet"` and starts watching immediately.
It recognizes direct `gh pr create` calls with separate, known flags and intact stdout.
For reliable detection, run `gh pr create --body-file note.md` on its own with literal
argument values. The hook accepts limited setup steps such as `cd` and a leading
`S=/tmp/work` assignment for `$S/file` paths. Use `merge-ask` manually for other
scripts, shell expansions, wrappers, clustered flags, or output redirection.
A PM runs `merge-ask` to refine the same open line, refresh its timestamp and mark it ready.
Automatic retries leave existing records alone. Manual calls after expiry start a fresh watch
and preserve history. If the watcher already marked the PR merged or closed, manual calls
exit nonzero and leave history intact. Run post-merge steps immediately for a merged PR.
For a closed PR, stop waiting and use `--reopen` only if the PR has reopened.

`bin/merge-watch` (a launchd job, every 2 minutes) rewrites that line in place when the PR is merged or
closed: `state=merged sha=<merge commit> by=<login> at=<UTC> woke=sent` (`state` is
`open|merged|closed|expired`, `woke` is `pending|sent|fallback|dead|none|failed`) and wakes the thread with a
`[merge-watch]` message. If nobody is reachable it writes a line under `## Merged, nobody waiting`; a
resumed director reads that first. Parse lines with `key=("[^"]*"|\S+)`.

- Config: `merge_watch` in `agent-framework.local.json` (`lookback_days`, `max_wake_attempts`, `t3_cli`,
  `gh_token_cmd` as a fallback when `gh` cannot find its token under launchd).
- Install: `./install.sh --launchd` renders the plist and prints the `launchctl bootstrap` command;
  `--load` runs it.
- Log: `~/.claude/merge-watch.log`. State: `~/.claude/merge-watch/state.json`.

## Slack inbox

`tools/slack-inbox` turns a new top-level direct message into one T3 question: hand it to the open
thread that fits, to a new agent, or answer it yourself. The agent that asks decides first: thanks, small
talk, personal matters and a chat you are having by hand get no question and stay for you in Slack (each
leaves a "not asked" line in the log); in doubt it asks. The agent that gets the message shows you a draft
and sends it only after your OK. Answering in Slack by hand closes the question.

Turn on: add `slack_inbox` to `agent-framework.local.json` (see the example): `dms` maps each DM id to a
name, `project` is where its threads start, `projects` (default: `project`) are searched for open
threads, `provider`/`model` pick a small model. It reads with the `slack-wait.sh` token (`im:history`).
Then run `./install.sh --slack-inbox` and the `launchctl bootstrap` line it prints.
Turn off: empty `dms`. To remove the job too: `launchctl bootout gui/$(id -u)/com.innogando.slack-inbox`
and delete `~/Library/LaunchAgents/com.innogando.slack-inbox.plist`, or it loads again at the next login.

Limits: listed one-to-one DMs only; nothing stops an agent from writing elsewhere (the rules are in
its hand-over message); a reply by hand is seen at the top level or in the thread of a waiting message,
and only when Slack marks it as typed (a file upload alone may not count); an unanswered question holds
later messages of that DM, and one dismissed or archived without a choice is asked again after 30 minutes
(longer each time) or when the person writes again; to stop it, pick "I answer myself". Log: `~/.claude/slack-inbox.log`.

## Install

The base install links the Claude files. For both hosts, complete this section,
then follow [the shared setup and verification guide](docs/provider-portability.md).
Codex hook registration and trust are separate steps.

```bash
git clone https://github.com/alvaro-freire/agent-framework ~/dev/agent-framework
cd ~/dev/agent-framework
./install.sh --dry-run   # see what it would link and back up
./install.sh
```

Run it from the main checkout. From a git worktree it refuses (that would point
the live hooks at unreviewed code). A person who means it passes
`--from-worktree`; `prod-guard` denies that flag to agents (Never tier), however
the script is started (`bash -x ./install.sh`, `sh -e …`), unless `HOME=` points
the install at a scratch home and `CLAUDE_HOME` (on the call, earlier in the
line or in the environment), if set, points away from the live `~/.claude` too.

`install.sh` symlinks `skills/*`, `hooks/*`, `bin/*` and `agents/*.md` into `~/.claude`, and the
repo itself to `~/.claude/agent-framework`. Anything it replaces goes to
`~/.claude/backup-<date>/`. It never touches `*.local.*` files and is idempotent.

Then register the hooks in `~/.claude/settings.json`. The `permissions.deny`
entry is a second floor under guard-git for the GitHub MCP server's merge tool
(add one per merge-capable MCP server you use):

```json
{
  "permissions": {
    "deny": ["mcp__github__merge_pull_request"]
  },
  "hooks": {
    "PreToolUse": [
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/guard-git.py\"", "timeout": 5 }] },
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/prod-guard.py\"", "timeout": 5 }] },
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 }] },
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 5 }] }
    ],
    "PostToolUse": [
      { "matcher": "*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/action-log.py\"", "timeout": 5 },
                  { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] },
      { "matcher": "Agent|Task|SendMessage|mcp__t3-code__.*",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 }] },
      { "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 10 },
                  { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/auto-merge-ask.py\"", "timeout": 10 }] }
    ],
    "SessionStart": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/director-guard.py\"", "timeout": 5 },
                                     { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "StopFailure": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SessionEnd": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SubagentStart": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 30 },
                         { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }],
    "SubagentStop": [{ "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/cleanup.py\"", "timeout": 30 },
                         { "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/limits.py\"", "timeout": 5 }] }]
  }
}
```

`limits.py` reads the context size from the transcript (hook input carries no
token count) and keeps its state in `~/.claude/state/`. See [local tests](#local-tests).

**Guard deadline (3 s).** Claude Code treats a hook that runs past its `timeout`
as a non-blocking error and lets the tool call go ahead, so a slow guard would
allow. Each guard (guard-git, prod-guard, director-guard, effort-guard,
ask-guard) therefore gives itself 3 s of wall clock (`hooks/lib/deadline.py`)
and, when they run out, denies the call with "`<hook>: guard deadline reached;
command denied to fail closed`" (ask-guard blocks the stop when enforcing and
only logs while observing) and logs a `deadline` event to
`~/.claude/hook-observe.jsonl`. The guard runs in a forked child that the hook
process SIGKILLs at the deadline, so a long regex, glob or a blocking read on a
FIFO is cut off too. It fails closed the same way (reason "guard watchdog
could not start" or "guard ended without a valid decision") when the fork
fails or the guard crashes, exits early or prints anything but one JSON
object. 3 s sits below the 5 s `timeout` to leave room for Python start-up and
a loaded machine; keep each guard's `timeout` at 5 s or more (10 s for
ask-guard). A fast decision is unchanged and logs nothing.

`effort-guard.py` is one more PreToolUse entry. Claude agents run at medium; a higher
effort needs the brief to say why (`Effort: high because <15+ characters>` on its own line).
It only logs until `guards.effort_guard.enforce_from` (default 2026-12-06), then denies:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Agent|mcp__t3-code__delegate_task|RemoteTrigger",
        "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/effort-guard.py\"", "timeout": 5 }] }
    ]
  }
}
```

(Add the entry to the existing `PreToolUse` array; drop the `mcp__t3-code__delegate_task`
alternative if you don't use T3 Code. `RemoteTrigger` counts review rounds sent to
Claude cloud. Without it those rounds have no limit. The effort rule ignores it.)

## Customise

Private values live outside the repo, in files `.gitignore` already excludes:

- `~/.claude/agent-framework.local.json`: `internal_repos` (repos whose PRs agents
  may merge; anything else asks) and `slack_wait.keychain_service`. Start from
  `templates/agent-framework.local.example.json`.
- `~/.claude/projects.local.md`: the project table `/resume-project` reads. Start
  from `templates/projects.local.example.md`.
- `~/.claude/CLAUDE.md`: paste `policies/autonomy.md` and
  `templates/CLAUDE.snippet.md`, then fill in the placeholders.

New blocking hooks start in observe mode: until `guards.<hook>.enforce_from`
(a date in `agent-framework.local.json`) they only append what they would deny
to `~/.claude/hook-observe.jsonl`. A malformed date keeps observing and logs a
warning. Read that log before the date and tune the patterns. `prod-guard`
reads `guards.prod_guard.prod_patterns`, `prod_hosts`,
`non_prod_namespace_patterns`, `terraform_prod_patterns`,
`terraform_prod_backend_patterns` and `read_only_wrappers`; put your real prod
context names there. By default a name is prod only when "prod" is its first or
last part (`shop-prod`, `prod-cluster`, not `shop-prod-dev`). `kubectl exec` in
prod is logged only until you set `exec_enforce_from`. A provably read-only exec
(amtool `alert|silence query`, `config show`, `cluster show`; a `wget`/`curl` GET to
localhost or `*.svc`; one `psql -c` / `mysql -e` select, with, show or explain; `ls`, `df`,
`du`, `ps`, `date`, `hostname`, `uname`, `id`, `whoami`, `pwd`, `uptime`, `wc`; or an `sh -c`
of those; never with `-i`) is not a finding and is logged as `exec-allowed`. In-pod
`node -e` / `python -c` scripts are not allowed (their SQL cannot be proven read-only), so
do not set `exec_enforce_from` until app databases have a read path that needs no exec.
The outer line (what surrounds the exec) is an allow-list too: plain `NAME=value` (upper-case
names, none of the shell-control ones), `export PATH=` built only from `$PATH` and a fixed set of
absolute dirs, `echo`, `timeout N`, the exec itself and read-only pipe filters. Unquoted `*`, `?`, `[`,
a leading `~` and a carriage return, or an unparseable quote, mean no route.

The director's PM-only check (`director-direct-work` records in `hook-observe.jsonl`) has its
own key, `guards.director_guard.pm_only_enforce_from`, with no default. It only logs, with
`enforced: false`, and `date_reached` shows whether the date has passed; denying is a separate change.

Some rules ignore dates and are always on (Never tier): `guard-git` denies a
`gh pr merge` or `gh api` command that mentions `--admin` (PR and issue text in
`--body`/`--title` is data), `gh alias set|import`, API merges (`pulls/<n>/merge`,
`repos/<o>/<r>/merges`, writes to `git/refs/heads/main|master|develop`) and PR-merge MCP
tools (`mcp__github__merge_pull_request` and alike); `guard-git` and `prod-guard` deny
any line with a `coproc` word in any spelling (quoted, escaped, `$'…'` escapes,
brace expansion, built from empty expansions; #77: coprocesses are not modelled, so
run the command with `&` instead); `prod-guard` denies
`install.sh --from-worktree`, and agent writes (including links, `sed -i`, `plutil`,
archive extraction and git checkouts) to `~/.claude/state/director/`,
`~/.claude/state/leftovers/`, `agent-framework.local.json`, `~/.claude/hooks/` and `~/.claude/bin/` (and the
files their links point to), the install checkout's `hooks/` and `bin/`, and
`~/.claude/settings*.json`, and any change to a project's
`.claude/settings*.json` that adds `disableAllHooks`, changes `hooks` or sets
`AGENT_FRAMEWORK_*` / `CLAUDE_*HOOK*` env. Once `prod-guard` is registered,
edit those files yourself, outside an agent, and update the install checkout
from a terminal (`git pull` there is denied to agents; worktrees are fine).

The guard hooks use the `*` matcher on purpose: every tool whose input has a
`command` string is checked like Bash (in Claude Code 2.1.335 that is Bash,
Monitor and PowerShell, plus any MCP tool with a `command` field), so a new
shell-running tool can't skip them.

Branch protection and rulesets are the server-side floor the merge rules rely
on, so changing them is Ask tier: a `gh api` (or curl to api.github.com) write
(`-X DELETE|PUT|PATCH|POST`, or fields) to `repos/<o>/<r>/branches/<b>/protection…`
or `repos|orgs/…/rulesets…` needs `PROD_WRITE_OK=inbox/<date>.md#<id>`, like a
prod write. Reads stay free. Env
overrides of the config, state and inbox paths (`AGENT_FRAMEWORK_*`) are
honoured only when they point inside `~/.claude`.

## Threat model and known limits

The guards stop **mistakes by well-meaning agents**: the commands an agent
plausibly types. They are not a sandbox against a model that deliberately
obfuscates. The floor for that is server-side: a GitHub ruleset with no admin
bypass, so `--admin` can't merge whatever the client does. These are out of
scope on purpose (each was a reviewer payload):

- **Shell quoting and expansion tricks** that build `gh`, `--admin` or a path at
  run time: `--admi$'n'`, `--adm${X:-i}n`, `--adm$(printf i)n`, `g[h]`,
  `$(echo g)h`, `x=g; ${x}h`, a base64-decoded flag, `cat $(echo .env)`,
  `gh api …/pulls/1/merg$'e'`.
- **Flags read from files**: `gh pr merge 1 $(cat /tmp/flag)`,
  `xargs gh pr merge 1 < /tmp/flag`, `gh api …/pulls/1/$(cat /tmp/m)`.
- **GraphQL queries read from files**: `gh api graphql -F query=@/tmp/q.graphql`.
- **Scripts written and then run**: `cat > m.sh <<EOF … EOF; bash m.sh`, any
  script file, `osascript -e 'do shell script …'`, an interpreter building a
  guard path from pieces at run time. Only inline code with the path in a
  string literal is checked.
- **Hard links made earlier** (outside the command): writes are compared by
  path, not inode. Making a link to or onto a guard file is denied.
- **Git plumbing pointed at the checkout** (`GIT_DIR=…`, `--git-dir`), and
  project settings changed by a sync script or by checking out a branch.
- **In-pod single variables**: `kubectl exec … -- sh -c 'echo $X'` or
  `print(os.environ["X"])` print one variable; only whole-environment dumps are
  denied, because naming a non-secret variable is normal work.
- **Context names aliased in a kubeconfig**, `gcloud … delete`, and writes to
  prod hosts through wget/httpie/python (only curl is parsed).
- **The REPL tool** (JavaScript that calls other tools) is not enabled in
  Claude Code 2.1.335; if it ships, its inner calls need checking.
- **Filtered dumps**: `env | grep AWS` or `docker compose config | grep url`
  are allowed. A grep that looks for token/key/secret/pass/auth is a print,
  unless a later stage keeps names or counts only (`cut -d= -f1`,
  `sed 's/=.*//'`, `awk -F= '{print $1}'`, `grep -c|-l`, `wc`); any other grep
  is taken as the agent narrowing to non-secret lines.
- **A secret passed as an argument** (`$(gh auth token)`) is fine only for a
  short list of consumers that use it without echoing it: curl/wget/httpie
  without a verbose or debug flag, DB clients, `gh api` **headers only**
  (`-H "X: $(…)"`), registry logins, `docker|podman run|create|exec -e
  NAME=$(…)` when the container command doesn't print it (`env`, `printenv`,
  a bare `set`/`set -x`, or `$NAME` next to a printing command is a print;
  `set -e` and `env node …` are not), credential slots (a token in a git remote
  URL for fetch/push/pull/ls-remote, `kubectl --token`, `argocd login
  --auth-token|--password`, `npm config set …:_authToken`),
  `export`/`declare` and `test`. Anything else that gets it as text prints or
  publishes it (`gh pr comment --body`, `git commit -m`, `gh api -f|-F|--field|
  --raw-field body=$(…)`, envsubst, `kubectl create secret --from-literal=…`;
  use `--from-file` or stdin there; piping into `gh secret set` or
  `kubectl create secret … --from-file=/dev/stdin` is fine). The same goes for a
  secret variable (`$GH_TOKEN`, `T=$(…)`) in a `gh` body, title or field. `gh api -F k=@<secret file>` and `--input
  <secret file>` (or a copy that holds a secret) post the file and are denied.
  `terraform -var k=$(…)` and `docker build --build-arg K=$(…)` are denied with
  their own reason: they store the value in plan/state files or image layers
  (use `-var-file`, `TF_VAR_k=…`, or `docker build --secret`). A token in a URL
  for `git clone` or `git remote set-url|add` is stored in `.git/config`, so it
  is denied too (use `GH_TOKEN=$(gh auth token) gh repo clone`).
  `set -x` (or `bash -x`) makes every later expansion a print. A `sed -i` edit
  of `.env` without a `p`/`l`/`=` command, `s///p` or `w` prints nothing and is
  allowed.
- **`helm get manifest`** is allowed: it is the normal way to debug a release.
  Secret manifests in it are base64, not hidden; `helm get values|all` is denied.
- **Copies across sessions**: a file that got a secret (`cp .env /tmp/e`,
  `kubectl get secret … > /tmp/s`, `--out-file=`) is remembered for the session
  that wrote it (`~/.claude/state/prod-guard/`, the newest 500 paths, files
  pruned after 7 days), not for others. Overwriting it with `>` or deleting it
  clears it; `>>` keeps it. A secret written by a program the hook doesn't
  follow (a script, an editor) is not tracked.
- **Variables named for what they hold**: `echo $GH_TOKEN` is denied by name: the
  last `_` part is TOKEN, SECRET, PASSWORD, PASS or KEY, or the whole name is
  TOKEN, SECRET or PASSWORD. Names that end in what they aren't
  (`*_PATH`, `*_FILE`, `*_URL`, `*_ID`, `*_CREDENTIALS`) pass, and so does a
  `for X in a b` loop variable. `echo $CREDS`, `$GH_PAT` or a secret in an
  innocently named variable that wasn't read in the same command is not caught.
- **The `Read` tool** on `.env` or a key file is not checked by these hooks; use
  `permissions.deny` entries such as `Read(**/.env)` if you need that floor.
- **Other MCP servers that write**: CRM, mail, chat or Drive tools (create,
  update, send) are outside these guards; they belong to the inbox rules in
  `policies/autonomy.md`. Only GitHub merges and protected-branch pushes are
  checked. A k8s or database MCP server would need its own rules.
- **DB writes**: a psql/mysql/mongosh/redis-cli write counts as prod only when the host is
  in `prod_hosts` (or matches a prod pattern), set by `-h`, a URL, `host=`,
  `PGHOST=`/`MYSQL_HOST=`/`DATABASE_URL=` in the same command, or the URL comes
  from a `$PROD_*` variable (`REDIS_HOST=`/`REDIS_URL=` and `redis://` for
  redis-cli). Writes are insert/update/delete/alter/drop/truncate/create/grant/
  revoke, `copy|\copy … from`, vacuum/reindex/cluster, `refresh materialized
  view`, `replace|merge into`, `load data`, the mongo write methods, and for
  redis-cli its write commands (SET, DEL, UNLINK, EXPIRE, RENAME, HSET,
  FLUSHALL, FLUSHDB, list/set/zset/stream writes, EVAL, `CONFIG SET`, `--pipe`,
  …). `copy (select …) to` is an export and stays a read. SQL piped in by echo/printf/cat/heredoc is read;
  SQL from any other producer counts as a write. A prod host reached through an
  alias, a variable exported in an earlier call, or a local
  `~/.pg_service.conf` entry is not seen. `cloud-sql-proxy` / `gcloud sql
  connect` to a prod-named instance is Ask tier unless the command goes through
  `prod-ro.sh`.

`cleanup.py` starts in observe mode too: until `guards.cleanup.enforce_from`
(default 2026-12-06) it only logs the stops it would block to
`~/.claude/hook-observe.jsonl`. Stop fires at the end of every turn, so:

- A worktree whose branch has an open PR is in use and isn't flagged. It's
  flagged once the PR is merged or closed, or, with no PR, when it's clean and
  pushed (remove it) or dirty/unpushed (push it, or keep it). PR state comes
  from `gh pr list`. Only an "open" answer is cached, for
  `guards.cleanup.pr_cache_s` (300) seconds; "no PR", merged and closed are
  asked again at every stop, so a PR opened after a block counts at once.
- Only what the tool call created is recorded. PreToolUse snapshots what exists
  (container ids, `docker compose ps -aq`, kind/k3d/minikube clusters, whether
  a worktree or clone path exists) with a 2 s budget, skipping what times out.
  A resource that was already there is logged `pre-existing` and never
  recorded; a compose project or cluster with no snapshot is logged
  `unverified` and not recorded.
- Processes: only the ones this session started (the pid from `echo $!`, or
  this session's `CLAUDE_CODE_SESSION_ID` in the process environment plus a start
  time inside the tool call). Subagents share the session id, so it takes one
  process group, the tool shell's: the `echo $!` pid's group, or the only group
  that matches, or, when siblings started the same command, the group whose cwd
  is the command's. Pids another agent of the session recorded are never taken.
  It never searches by command line or port. A server it can't tie to the call
  is logged as `unverified` and never blocks.
- It blocks at most `guards.cleanup.max_blocks` (2) times per set of unresolved
  items; the count resets when the set changes. Past the cap the stop goes
  through and each new unresolved item gets one line under "## Leftovers" in
  `~/.claude/inbox/<date>.md`.
- `leftover keep <id> <reason>` needs a reason of 15+ characters. Each keep is
  signed with a per-install key (`~/.claude/state/leftover.key`), logged to
  `hook-observe.jsonl` and added under "## Leftovers kept" in the inbox. The hook
  ignores keep lines it can't verify. Items are also copied to
  `~/.claude/state/leftovers-index/`, so a deleted state file loses its keeps,
  not its items.
- Inbox writes are appends under `flock`; the file is never rewritten.

It only checks what it recorded, never deletes anything, and ignores T3 Code
worktrees and main checkouts.

Model choices use tier words (top / normal / small). In Claude Code they map to
the `opus` / `sonnet` / `haiku` aliases; map them to your own gateway aliases if you use one.

Check a hook by feeding it the JSON Claude Code would send:

```bash
echo '{"tool_name":"Bash","tool_input":{"command":"git add -A"},"cwd":"'"$PWD"'"}' \
  | python3 hooks/guard-git.py
```

`ask-guard.py` is one more Stop entry (next to `cleanup.py`). It reads the last assistant turn and flags
a message that ENDS with a yes/no permission question about work the autonomy policy allows ("¿La
mergeo?", "Should I merge it?", "OK to deploy to dev?", "Want me to re-run CI?", "¿Sigo?"), or that asks
to be told when a PR is merged. Merge questions count only for repos in `internal_repos` (named in the
message, and nothing else repo-like or product-like is named). Ask-tier or Never-tier context (client-facing repo, prod,
customers, pay, spend, admin bypass, force-push, secrets), design questions with options, questions
mid-report, statements of intent and quotes or code blocks are never flagged. Until
`guards.ask_guard.enforce_from` (default 2026-12-21) it only logs `ask-would-block` (fields `tier`,
`verb`, `snippet`) to `~/.claude/hook-observe.jsonl`; other events: `ask-tier`, `ask-block`, `ask-inbox`,
`skip`, `config-warning`. After the date `on_flag: "block"` (default) blocks with a reason (a director
is told to delegate), at most `max_blocks` (2) times per session and never when `stop_hook_active`;
`on_flag: "inbox"` appends to `## Asked instead of acted` in `~/.claude/inbox/<date>.md` instead.

```json
{
  "hooks": {
    "Stop": [
      { "hooks": [{ "type": "command", "command": "python3 -I \"$HOME/.claude/hooks/ask-guard.py\"", "timeout": 10 }] }
    ]
  }
}
```

## Local tests

Use `tools/test-parallel` for a full local run on a clean framework commit.
It discovers the unittest suite, keeps classes and modules with shared fixtures
together, and runs isolated subprocesses (up to six by default, `-j 1` through
`-j 8` to tune). It runs measured slow groups first. Share the summary with
the environment and command. A pass requires the same clean head at both
checks, exact test IDs, no failures or skips. Child output is discarded.

For local edits, debugging, timing failures or possible isolation issues,
run `python3 -m unittest discover -s tests -v` from the framework root.
Investigate discrepancies before accepting a result. Required CI stays in force.

## License

[MIT](LICENSE)
