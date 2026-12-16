# Extra Claude seats and a shared local MCP gateway

Two problems show up once you run agents from more than one subscription on one Mac
(for example two Claude seats plus Codex). Everything here is opt-in: nothing is
installed, linked, started or enabled unless you run the commands below.

1. **An extra Claude seat starts empty.** A new `CLAUDE_CONFIG_DIR` has no `CLAUDE.md`,
   hooks (so no guard-git / prod-guard), skills, agents or memory. An agent that fails
   over to it runs unguarded.
2. **MCP logins are per client.** claude.ai connectors (Holded, HubSpot, Slack, ...)
   belong to one claude.ai user. A second seat is a different user, and Codex cannot
   use claude.ai connectors at all, so each service needs its own login per client and
   they expire separately.

The fix for 2 is one local gateway that holds one OAuth login per service; every client
(each Claude seat, Codex) talks to the gateway with one local bearer token.

## Extra Claude seat

```bash
~/.mcp-gateway/new-claude-seat.sh ~/.claude-second   # or copy templates/mcp-gateway/new-claude-seat.sh.example
CLAUDE_CONFIG_DIR=~/.claude-second claude auth login
```

The script symlinks `CLAUDE.md`, `settings.json`, `hooks`, `skills`, `agents`,
`plugins`, `projects` and `bin` from `~/.claude` into the new directory. It does not
link `.claude.json`: that file holds the account login and the MCP server list, so each
seat keeps its own.

Because `settings.json` and `hooks` are shared, the guards apply on both seats, and
`projects` shared means transcripts and memory are one pool.

**T3 Code.** Add a second `claudeAgent` provider instance and set its config
`homePath` to the seat directory. T3 Code has no automatic failover between instances:
when seat 1 hits its usage limit you pick the other instance yourself.

## The gateway

```
Claude seat 1 \                                       /-- mcp-remote https://mcp.holded.com/mcp  3401
Claude seat 2  >-- http://127.0.0.1:8765/servers/<name>/mcp --> mcp-proxy --+-- mcp-remote https://mcp.hubspot.com/  3402
Codex         /      (inbound bearer token)                                 \-- mcp-remote https://mcp.slack.com/mcp  3403
```

- `mcp-proxy` (a `uv` tool, 0.15.x) runs with `--named-server-config`, bound to
  `127.0.0.1:8765`. The inbound bearer token comes from `MCP_PROXY_AUTH_TOKEN`.
- Each service is one `mcp-remote` process (npm global, pinned to 0.18.3) started as
  `mcp-remote <url> <callback port>`. All of them share one OAuth store through
  `MCP_REMOTE_CONFIG_DIR=~/.mcp-gateway/auth`.
- Each client gets `http://127.0.0.1:8765/servers/<name>/mcp` plus
  `Authorization: Bearer <token>`.
- launchd keeps `run.sh` alive (`KeepAlive`).

### Opt in

```bash
uv tool install mcp-proxy
npm install -g mcp-remote@0.18.3
./install.sh --dry-run --mcp-gateway   # see what it would write
./install.sh --mcp-gateway             # copy templates, create the token, render the plist
```

`--mcp-gateway` copies `templates/mcp-gateway/*` into `~/.mcp-gateway` (files that
already exist are kept), creates a random 0600 token there if none exists (it is never
printed), and renders `templates/launchd/com.innogando.mcp-gateway.plist.example` into
`~/Library/LaunchAgents/`. It loads nothing and prints the `launchctl bootstrap`
command; `--load` runs it. The paths in `servers.json` are filled in for your `$HOME`
and your `mcp-remote` location. The plist is regenerated on every run; other files are never overwritten. Before loading, delete from `servers.json` the services you have not set up (HubSpot and Slack need their `*-client.json` files first). `run.sh` pins `PATH` to `/opt/homebrew/bin:/usr/bin:/bin` and expects `mcp-proxy` in `~/.local/bin`; edit `~/.mcp-gateway/run.sh` if your `node` (nvm, Volta) lives elsewhere.

Credentials never live in the repo. Everything secret stays under `~/.mcp-gateway`:
`token`, `auth/` and the `*-client.json` files below. Keep them out of git and out of
agent reads.

### First sign-in, per service

Run once per service; it opens a browser, and the login lands in the shared store:

```bash
MCP_REMOTE_CONFIG_DIR=~/.mcp-gateway/auth mcp-remote-client <url> <port> [--static-oauth-client-info @<file>]
```

| Service | URL | Port | Client |
|---|---|---|---|
| Holded | `https://mcp.holded.com/mcp` | 3401 | dynamic client registration, nothing to prepare |
| HubSpot | `https://mcp.hubspot.com/` | 3402 | needs an MCP connector app (below) |
| Slack | `https://mcp.slack.com/mcp` | 3403 | needs an internal Slack app (below) |

**HubSpot.** Create an MCP connector app at `app.hubspot.com/l/mcp-auth-apps` with the
redirect URL `http://localhost:3402/oauth/callback`. Put its client id and secret in
`~/.mcp-gateway/hubspot-client.json` (0600) in the shape `mcp-remote` documents for
`--static-oauth-client-info`.

**Slack.** Create an internal Slack app from `~/.mcp-gateway/slack-app-manifest.json`
(from `templates/mcp-gateway/slack-app-manifest.example.json`; it uses user scopes,
PKCE and the redirect `http://localhost:3403/oauth/callback`). On the app's App
Assistant page enable "Slack MCP server access", then install it. It is a PKCE public
client, so `~/.mcp-gateway/slack-client.json` holds the client id only.

**Slack re-login every 30 days.** PKCE refresh tokens expire after 30 days. When Slack
calls start failing with auth errors, repeat the Slack first sign-in command above and
restart the gateway. Put a monthly reminder on it.

### Register the clients

```bash
~/.mcp-gateway/register.sh holded     # then hubspot, slack
```

`register.sh <name>` runs `claude mcp add -s user -t http` for the default seat and
every directory in `CLAUDE_EXTRA_SEATS` (default `~/.claude-second`; set it to an empty string for a single seat; a directory without a login is skipped), and appends an
`[mcp_servers.<name>]` block to `~/.codex/config.toml` when Codex is installed. It reads
the token from `~/.mcp-gateway/token` at run time, so the token is written only to those
client configs on your machine, never to the repo or the output.

### Operate it

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.innogando.mcp-gateway.plist  # start
launchctl kickstart -k gui/$(id -u)/com.innogando.mcp-gateway                            # restart
launchctl bootout gui/$(id -u)/com.innogando.mcp-gateway                                 # stop
tail ~/.mcp-gateway/gateway.log
```

Restart after editing `servers.json` or after a re-login.

### Add a service

1. Add an entry to `~/.mcp-gateway/servers.json` with `mcp-remote <url> <free callback port>`
   (next free port is 3404), the same `MCP_REMOTE_CONFIG_DIR`, and
   `--static-oauth-client-info @<file>` if the service has no dynamic client registration.
2. Do its first sign-in (above) with that port.
3. Restart the gateway.
4. `~/.mcp-gateway/register.sh <name>`.

### Not done yet

Google services (Gmail, Calendar, Drive) are not behind the gateway yet. That is future
work; they stay claude.ai connectors for now.
