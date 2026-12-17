# One framework for Claude Code and Codex

Use a stable, reviewed checkout and the default directories under the same
`HOME`. Both hosts use the framework, utilities and local policy under
`~/.claude`. Use lowercase `~/.codex` even on case-insensitive macOS volumes.
On a case-sensitive filesystem `~/.Codex` is a different directory.
The sync tool rejects alternate host directories and symlinked destination
directories. It needs Python 3.9 or later.

## Set up both hosts

1. Complete [the Claude install](../README.md#install) including `./install.sh`
   and the Claude settings. Keep private backups of existing instructions and
   hook configuration. Review the checkout before updating it because linked
   skills and hooks change immediately.
2. Optionally put personal conventions shared by both hosts in
   `~/.claude/provider-common.local.md`. Use a regular file owned by you with
   mode 600. Keep credentials and managed block markers out of it.
3. From the checkout run the following commands.

```bash
tools/provider-sync --install
tools/codex-hooks --install
```

   The second command registers `hooks/codex-bridge.py` in
   `~/.codex/hooks.json` for `UserPromptSubmit`, `PreToolUse` and `PostToolUse`.
   It records absolute paths to Python and the bridge. Keep both paths stable.
   Claude lifecycle events outside these three have no registration here.

4. Start a fresh Codex session and review the exact commands and paths in
   `/hooks`. Trust only the reviewed hooks through the host UI. If the host
   cannot show or trust them, treat enforcement as unavailable. Never edit
   trust records or bypass a prompt. Recheck trust after changes.

## What stays in sync

- Both `~/.claude/skills` and `~/.agents/skills` link to the same seven skill
  directories in this checkout. The latter is the Codex discovery location.
- `agents/*.md` supplies the Claude definitions and the name, description and
  instructions for the generated `~/.codex/agents/{implementer,reviewer,scout}.toml`.
  Codex inherits host model selection. Reviewer and scout request read-only
  sandboxes. Role instructions still apply to connected tools.
- `templates/provider-common.md` followed by the optional local file is managed
  between `<!-- agent-framework:begin -->` and `<!-- agent-framework:end -->` in
  `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`. Both files become owner-only
  when using local rules. Text outside the block stays intact. Review older
  instructions manually for duplicate or conflicting rules.
- Edit the sources and rerun `tools/provider-sync --install` after updates.
  Managed blocks and generated TOMLs are replaced on sync. Foreign files,
  unexpected skill links and malformed blocks stop preflight. Resolve these
  manually before retrying. Writes are atomic per file. After an interrupted
  install, rerun it and verify.

## Verify

```bash
tools/provider-sync --check --claude-links && tools/codex-hooks --check
```

The first check covers the Claude links (including the framework, skills,
hooks, utilities and agents), both managed instruction blocks, Codex skills
and generated roles. The second checks Codex hook registration. Exit 0 means
the files match, 1 indicates drift and 2 indicates an error or conflict.
The checks write nothing. Inspect Claude hook settings and Codex trust
separately. Confirm that both hosts list the skills in fresh sessions.

Host permissions, credentials, available events and approval controls vary.
Check [access for each operation](model-routing.md) in the executing host.
File checks cannot prove runtime enforcement or grant access.

## Operator rollback

Close active sessions first. Restore the backed-up Codex hook configuration,
retaining unrelated edits and required protections. If there was no prior
configuration, identify the three groups by the exact bridge command in
`~/.codex/hooks.json` and remove only those groups. Remove only the skill
links in `~/.agents/skills` that resolve to this checkout and the three TOMLs
bearing the provider-sync generated header. Remove the marked blocks from
both instruction files, preserving any later edits outside them. Restore
original file permissions only after removing private content. Keep the
base Claude installation and any personal rules file. Restart and inspect
the remaining hooks and instructions before resuming work.
