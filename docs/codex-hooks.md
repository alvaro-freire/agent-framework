# Local Codex hooks

From a stable, reviewed checkout on macOS or Linux, back up your existing
configuration and run `tools/codex-hooks --install`. This explicitly appends
one command group per event in `$CODEX_HOME/hooks.json` (default
`~/.codex/hooks.json`). Existing groups, including Orca, retain their order
and indexes. The first update rewrites JSON formatting and sets mode 600.
Installation from a linked worktree exits 2 before creating or modifying
the Codex home. Use the reviewed main checkout so registered paths remain stable.
A repeated install leaves matching registrations untouched. Conflicting
bridge entries, duplicate keys and symlinked files require manual review.

**Review and trust the commands in Codex through `/hooks`** in a fresh
session. The installer never edits trust, features or managed policy.
`tools/codex-hooks --check` reads registration only. Exit 0 means registered,
1 means missing or stale and 2 means invalid, conflicting or inaccessible.

The installer prefers `/opt/homebrew/bin/python3`, `/usr/local/bin/python3`
or `/usr/bin/python3` when the path points to the running interpreter.
Otherwise it records the running interpreter's absolute path. After an
upgrade, run `--check` with the intended Python. For an outdated absolute
Python path in an otherwise identical bridge group, `--install` updates
that group in place. Review and trust changed commands again in `/hooks`.
A changed checkout path requires manual review. To remove the
integration, remove just the three bridge groups and review the remaining
registrations in Codex.

See the [Codex hooks contract](https://learn.chatgpt.com/docs/hooks) for local
tool coverage, trust and output semantics. Local command hooks depend on the
host delivering events. They cannot enforce policy in clients that skip these
hooks, including cloud orchestration. Missing executables and host timeouts
can fail open. Keep repository and infrastructure access controls in place.

## Event coverage

- **UserPromptSubmit** recognizes a leading `$direct` or `$resume-project`
  and their slash forms on root user prompts. It ignores embedded instructions,
  child events and explicit non-user sources. An expansion of the hands-on
  budget additionally requires a literal `$hands-on` or `/hands-on` command
  and `source=user`. Codex does not guarantee that field. Without it there
  is no grant.
- **PreToolUse** runs the existing guards in isolated Python processes.
  Bash and MCP commands go through Git and production policy. MCP arguments
  reach the existing Git tool checks. Native `spawn_agent` and T3 delegation
  use effort policy. T3 server names are normalized for the existing guards.
  Director accounting runs once per permitted tool request. Codex does not
  enforce `ask`, so the adapter denies it. Only Ask-tier actions go to the
  inbox for approval. Never-tier actions such as force pushes remain forbidden
  even if a shared guard returns `ask`.
  Invalid input, a child failure or the adapter deadline also denies a
  preflight. Events are capped at 4 MiB and the bridge has a 20-second
  deadline inside a 25-second registration timeout.
- **apply_patch** checks each distinct add, update, delete and move path
  with the production guard as a file write. It checks both the absolute
  destination and the resolved symlink target. It rejects direct patches to
  `.codex/hooks.json` and Claude settings because a diff cannot prove the
  resulting configuration safe. This covers paths only. Shell writes to
  Codex configuration, TOML changes, other editors and indirect changes
  are outside this additional check.
- **PostToolUse** resets director state only on positive structured delegation
  evidence such as a returned task ID without an error. For a client PR,
  the existing auto-merge hook must recognize the create command and a
  single candidate URL. The bridge also requires structured stdout or
  output and an explicit zero exit code. Hosts that send only text, omit
  the exit code or return ambiguous output skip this automation. Verify
  the open inbox record after creation and use `~/.claude/bin/merge-ask`
  if missing. The PM still refines the next step.

The adapter uses the existing policy, state and inbox under `~/.claude`.
Session IDs have a `codex-` prefix. Observation records retain selected
metadata only. Bash and MCP actions matching the existing action-log
patterns record redacted attempts, including failed attempts. Commands,
prompt text, patch bodies and tool responses stay out of those records.
The adapter does not implement Claude stop, cleanup or context-limit hooks.
