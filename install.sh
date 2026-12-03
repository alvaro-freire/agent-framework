#!/usr/bin/env bash
# Link this framework into ~/.claude so there is one copy to improve.
#
#   skills/<name>/  -> ~/.claude/skills/<name>
#   hooks/<file>    -> ~/.claude/hooks/<file>
#   bin/<file>      -> ~/.claude/bin/<file>
#   repo root       -> ~/.claude/agent-framework   (skills read policies/ through it)
#
# Anything it replaces is moved to ~/.claude/backup-<yyyy-mm-dd>/ first.
# It never touches *.local.* files and is safe to run again.
# Usage: ./install.sh [--dry-run]
#
# It refuses to run from a git worktree (a checkout whose .git is a file):
# that would point the live hooks at unreviewed code. Install from the main
# checkout. A person who really means to install a worktree passes
# --from-worktree; the guards deny that flag to agents (Never tier).
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
claude="${CLAUDE_HOME:-$HOME/.claude}"
backup="$claude/backup-$(date +%Y-%m-%d)"
dry=false
from_worktree=false
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=true ;;
    --from-worktree) from_worktree=true ;;
    *) echo "unknown option: $arg (usage: ./install.sh [--dry-run])" >&2; exit 2 ;;
  esac
done
if [ -f "$repo/.git" ] && ! $from_worktree; then
  echo "refusing: $repo is a git worktree; installing from it would point ~/.claude/hooks at unreviewed code." >&2
  echo "Install from the main checkout after the change is merged. Agents: stop here and ask the person who owns this install (inbox); don't look for a way around this." >&2
  exit 1
fi

run() { if $dry; then echo "would: $*"; else "$@"; fi; }

link() {  # link <source in repo> <destination in ~/.claude>
  local src="$1" dst="$2"
  case "$(basename "$dst")" in *.local.*) echo "skip   $dst (local file)"; return;; esac
  if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then
    echo "ok     $dst"; return
  fi
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    local rel="${dst#"$claude"/}" target="$backup/${dst#"$claude"/}"
    if [ -e "$target" ] || [ -L "$target" ]; then target="$target.$(date +%H%M%S)"; fi
    run mkdir -p "$(dirname "$target")"
    run mv "$dst" "$target"
    echo "backup $rel -> $target"
  fi
  run mkdir -p "$(dirname "$dst")"
  run ln -s "$src" "$dst"
  echo "link   $dst -> $src"
}

for d in "$repo"/skills/*/; do
  d="${d%/}"; link "$d" "$claude/skills/$(basename "$d")"
done
for f in "$repo"/hooks/* "$repo"/bin/*; do
  [ -f "$f" ] || continue
  link "$f" "$claude/$(basename "$(dirname "$f")")/$(basename "$f")"
done
link "$repo" "$claude/agent-framework"

for f in agent-framework.local.json projects.local.md; do
  [ -e "$claude/$f" ] || echo "note   $claude/$f is missing; start from templates/${f%%.*}.local.example.${f##*.}"
done
echo "Hooks still need entries in $claude/settings.json; see README.md § Install."
