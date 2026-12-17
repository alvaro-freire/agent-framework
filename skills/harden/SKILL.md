---
name: harden
description: Turn a correction the user just gave into the cheapest durable fix, so it never needs repeating. Use when the user corrects the same behaviour twice, says "harden", "don't do that again", "otra vez…", "que no vuelva a pasar", or after a post-mortem.
---

Pick the first option that fits, and say which and why in one line:

1. **Hard rule with no exceptions** → a supported host permission rule or
   repository check. Verify enforcement on the affected hosts. Claude Code's
   `~/.claude/settings.json` hooks do not enforce Codex policy.
2. **A fact the model can't see** → one pointer line in the project's index or
   handoff, or a Gotchas bullet in the skill that was running.
3. **A judgement preference** → one line in a memory file, linked from the memory index.
4. **The model already does this by default** → nothing; say so.

Rules:
- Edit an existing file before creating one. Generated or synced files are fixed
  at their source, not in place.
- Show the diff and wait for an OK before writing settings or hooks.
- A hook gets a test: feed it the JSON of the case that went wrong and show the result.
