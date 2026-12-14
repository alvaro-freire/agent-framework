#!/usr/bin/env bash
# Link this framework into ~/.claude so there is one copy to improve.
#
#   skills/<name>/  -> ~/.claude/skills/<name>
#   hooks/<file>    -> ~/.claude/hooks/<file>
#   bin/<file>      -> ~/.claude/bin/<file>
#   agents/<file>   -> ~/.claude/agents/<file>
#   repo root       -> ~/.claude/agent-framework   (skills read policies/ through it)
#
# Anything it replaces is moved to ~/.claude/backup-<yyyy-mm-dd>/ first.
# It never touches *.local.* files and is safe to run again.
# Usage: ./install.sh [--dry-run] [--launchd [--load]]
#   --launchd  also render templates/launchd/com.innogando.merge-watch.plist.example into
#              ~/Library/LaunchAgents/ and print the `launchctl bootstrap` command; it loads
#              nothing unless --load is also given (LAUNCHD_DIR and MERGE_WATCH_LABEL override
#              the directory and label, for tests).
#
# It refuses to run from a git worktree (a checkout whose .git is a file):
# that would point the live hooks at unreviewed code. Install from the main
# checkout after the change is merged.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
claude="${CLAUDE_HOME:-$HOME/.claude}"
backup="$claude/backup-$(date +%Y-%m-%d)"
dry=false
from_worktree=false
launchd=false
load=false
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=true ;;
    --from-worktree) from_worktree=true ;;
    --launchd) launchd=true ;;
    --load) load=true ;;
    *) echo "unknown option: $arg (usage: ./install.sh [--dry-run] [--launchd [--load]])" >&2; exit 2 ;;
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
for f in "$repo"/hooks/* "$repo"/bin/* "$repo"/agents/*.md; do
  [ -f "$f" ] || continue
  link "$f" "$claude/$(basename "$(dirname "$f")")/$(basename "$f")"
done
link "$repo" "$claude/agent-framework"

for f in agent-framework.local.json projects.local.md; do
  [ -e "$claude/$f" ] || echo "note   $claude/$f is missing; start from templates/${f%%.*}.local.example.${f##*.}"
done
if $load && ! $launchd; then echo "--load needs --launchd" >&2; exit 2; fi
if $launchd; then
  label="${MERGE_WATCH_LABEL:-com.innogando.merge-watch}"
  agents="${LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
  plist="$agents/$label.plist"
  tpl="$repo/templates/launchd/com.innogando.merge-watch.plist.example"
  if $dry; then
    echo "would: render $tpl -> $plist"
  else
    mkdir -p "$agents"
    envline=""
    if [ "$claude" != "$HOME/.claude" ]; then
      envline="    <key>CLAUDE_HOME</key>
    <string>$claude</string>
"
    fi
    ENVLINE="$envline" awk '{ if ($0 == "__CLAUDE_HOME_ENV__") printf "%s", ENVIRON["ENVLINE"]; else print }' "$tpl" \
      | sed -e "s|__CLAUDE__|$claude|g" -e "s|__HOME__|$HOME|g" -e "s|__LABEL__|$label|g" > "$plist"
    echo "wrote  $plist"
  fi
  cmd="launchctl bootstrap gui/$(id -u) $plist"
  if $load && ! $dry; then
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    $cmd
    echo "loaded $label (stop it: launchctl bootout gui/$(id -u)/$label)"
  else
    echo "to load it, run: $cmd"
  fi
fi
echo "Hooks still need entries in $claude/settings.json; see README.md § Install."
