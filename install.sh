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
# Usage: ./install.sh [--dry-run] [--launchd] [--slack-inbox] [--mcp-gateway] [--load]
#   --slack-inbox  the same for com.innogando.slack-inbox (every minute; SLACK_INBOX_LABEL overrides).
#   --launchd  also render templates/launchd/com.innogando.merge-watch.plist.example into
#              ~/Library/LaunchAgents/ and print the `launchctl bootstrap` command; it loads
#              nothing unless --load is also given (LAUNCHD_DIR and MERGE_WATCH_LABEL override
#              the directory and label, for tests).
#   --mcp-gateway  opt in to the local MCP gateway (docs/mcp-gateway-and-seats.md): copy
#              templates/mcp-gateway/* into ~/.mcp-gateway (files that exist are kept), create a random gateway token there if none exists (never printed),
#              render templates/launchd/com.innogando.mcp-gateway.plist.example into
#              ~/Library/LaunchAgents/ (always regenerated) and print the `launchctl bootstrap` command. It loads nothing
#              unless --load is also given (MCP_GATEWAY_LABEL overrides the label).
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
slackinbox=false
mcpgw=false
load=false
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=true ;;
    --from-worktree) from_worktree=true ;;
    --launchd) launchd=true ;;
    --slack-inbox) slackinbox=true ;;
    --mcp-gateway) mcpgw=true ;;
    --load) load=true ;;
    *) echo "unknown option: $arg (usage: ./install.sh [--dry-run] [--launchd] [--slack-inbox] [--mcp-gateway] [--load])" >&2; exit 2 ;;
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
if $load && ! $launchd && ! $slackinbox && ! $mcpgw; then echo "--load needs --launchd, --slack-inbox or --mcp-gateway" >&2; exit 2; fi
tick_job() {  # tick_job <name> <label>: render its launchd plist; load it only with --load
  local label="$2" agents plist tpl envline cmd
  agents="${LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
  plist="$agents/$label.plist"
  tpl="$repo/templates/launchd/com.innogando.$1.plist.example"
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
}
if $launchd; then tick_job merge-watch "${MERGE_WATCH_LABEL:-com.innogando.merge-watch}"; fi
if $slackinbox; then tick_job slack-inbox "${SLACK_INBOX_LABEL:-com.innogando.slack-inbox}"; fi
if $mcpgw; then
  gw="$HOME/.mcp-gateway"
  label="${MCP_GATEWAY_LABEL:-com.innogando.mcp-gateway}"
  agents="${LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
  plist="$agents/$label.plist"
  tpl="$repo/templates/launchd/com.innogando.mcp-gateway.plist.example"
  src="$repo/templates/mcp-gateway"
  if $dry; then
    echo "would: copy $src -> $gw (keeping existing files), create $gw/token if missing, render $tpl -> $plist"
  else
    mcp_remote="$(command -v mcp-remote || true)"
    if [ -z "$mcp_remote" ]; then
      mcp_remote=/opt/homebrew/bin/mcp-remote
      echo "warn   mcp-remote not found; servers.json points at $mcp_remote (npm i -g mcp-remote@0.18.3)"
    fi
    [ -x "$HOME/.local/bin/mcp-proxy" ] || echo "warn   $HOME/.local/bin/mcp-proxy not found (uv tool install mcp-proxy)"
    mkdir -p "$gw/auth" "$gw/google" "$agents"
    chmod 700 "$gw" "$gw/auth" "$gw/google"
    put() {  # put <template> <destination name> [render]
      local dst="$gw/$2"
      if [ -e "$dst" ]; then echo "keep   $dst"; return; fi
      if [ "${3:-}" = render ]; then
        sed -e "s|__HOME__|$HOME|g" -e "s|__MCP_REMOTE__|$mcp_remote|g" "$src/$1" > "$dst"
      else
        cp "$src/$1" "$dst"
      fi
      echo "wrote  $dst"
    }
    put run.sh.example run.sh; chmod +x "$gw/run.sh"
    put register.sh.example register.sh; chmod +x "$gw/register.sh"
    put new-claude-seat.sh.example new-claude-seat.sh; chmod +x "$gw/new-claude-seat.sh"
    put servers.example.json servers.json render
    put slack-app-manifest.example.json slack-app-manifest.json
    put github-auth.sh.example github-auth.sh; chmod 700 "$gw/github-auth.sh"
    put google/oauth.py.example google/oauth.py; chmod 700 "$gw/google/oauth.py"
    put google/login.sh.example google/login.sh; chmod 700 "$gw/google/login.sh"
    put google/auth-header.sh.example google/auth-header.sh; chmod 700 "$gw/google/auth-header.sh"
    if [ -e "$gw/token" ]; then echo "keep   $gw/token"; else
      (umask 077; openssl rand -hex 32 > "$gw/token"); echo "wrote  $gw/token (random, 0600)"
    fi
    sed -e "s|__HOME__|$HOME|g" -e "s|__LABEL__|$label|g" "$tpl" > "$plist"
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
  echo "gateway: sign in per service and register clients; see docs/mcp-gateway-and-seats.md"
fi
echo "Hooks still need entries in $claude/settings.json; see README.md § Install."
