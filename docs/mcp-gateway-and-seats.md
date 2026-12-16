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
Codex         /      (inbound bearer token)                                 +-- mcp-remote https://mcp.slack.com/mcp  3403
                                                                            +-- mcp-remote GitHub MCP (read-only), header from github-auth.sh
                                                                            \-- mcp-remote gmail/drive/calendar MCP, header from google/auth-header.sh
```

- `mcp-proxy` (a `uv` tool, 0.15.x) runs with `--named-server-config`, bound to
  `127.0.0.1:8765`. The inbound bearer token comes from `MCP_PROXY_AUTH_TOKEN`.
- Each service is one `mcp-remote` process (npm global, pinned to 0.18.3) started as
  `mcp-remote <url> <callback port>`. All of them share one OAuth store through
  `MCP_REMOTE_CONFIG_DIR=~/.mcp-gateway/auth`.
- GitHub and Google need no OAuth callback port: their `mcp-remote` entries use
  `--transport http-only --no-oauth --header-command <script>`, and the script prints an
  `Authorization` header (from the `gh` CLI login, or from a Google refresh token).
  `mcp-remote` re-runs it after a 401.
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
and your `mcp-remote` location. The plist is regenerated on every run; other files are never overwritten. It also copies `github-auth.sh` and `google/{oauth.py,login.sh,auth-header.sh}` (scripts are 0700). Before loading, delete from `servers.json` the services you have not set up (HubSpot and Slack need their `*-client.json` files first; GitHub needs a `gh` login; the three Google entries need the Google sign-in below). `run.sh` pins `PATH` to `/opt/homebrew/bin:/usr/bin:/bin` and expects `mcp-proxy` in `~/.local/bin`; edit `~/.mcp-gateway/run.sh` if your `node` (nvm, Volta) lives elsewhere.

Credentials never live in the repo. Everything secret stays under `~/.mcp-gateway`:
`token`, `auth/` and the `*-client.json` files below. Keep them out of git and out of
agent reads.

### First sign-in, per service

Holded, HubSpot and Slack: run once per service; it opens a browser, and the login lands in the shared store. GitHub and Google have no `mcp-remote` login (see their sections below the table):

```bash
MCP_REMOTE_CONFIG_DIR=~/.mcp-gateway/auth mcp-remote-client <url> <port> [--static-oauth-client-info @<file>]
```

| Service | URL | Port | Client |
|---|---|---|---|
| Holded | `https://mcp.holded.com/mcp` | 3401 | dynamic client registration, nothing to prepare |
| HubSpot | `https://mcp.hubspot.com/` | 3402 | needs an MCP connector app (below) |
| Slack | `https://mcp.slack.com/mcp` | 3403 | needs an internal Slack app (below) |
| GitHub (`github_account`) | `https://api.githubcopilot.com/mcp/readonly` | none | `gh auth login`, nothing else (below) |
| Gmail, Drive, Calendar (`gmail`, `gdrive`, `gcalendar`) | `https://{gmailmcp,drivemcp,calendarmcp}.googleapis.com/mcp/v1self` | none | Desktop OAuth client + `google/login.sh` (below) |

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

**GitHub.** `github_account` is the read-only GitHub MCP server. Log in once with
`gh auth login` (`gh auth status` should show a `github.com` account). `github-auth.sh`
asks the `gh` CLI for its current login on every start and every 401 and prints it as an
`Authorization` header, so nothing is stored in the gateway. With several `gh` accounts,
set `GH_USER=<login>` in the script to pick one. Rotating the `gh` login needs no
gateway change.

**Google (Gmail, Drive, Calendar).** One Google grant serves all three servers.

1. In Google Cloud Console pick (or create) a project. Under APIs & Services, OAuth
   consent screen, use an Internal screen for a Workspace org (no verification, no
   test-user list).
2. Under APIs & Services, Credentials, Create credentials, OAuth client ID, choose
   application type Desktop app. Download the JSON and save it as
   `~/.mcp-gateway/google/desktop-oauth-client.json` (`chmod 600`). Never commit it.
3. Run `~/.mcp-gateway/google/login.sh`. It opens a browser for Google consent and writes
   the offline refresh credential to `~/.mcp-gateway/google/workspace-credentials.json`
   (0600).
4. Restart the gateway. `google/auth-header.sh` calls `oauth.py header`, which refreshes
   and prints a short-lived access credential each time `mcp-remote` asks.

If Google returns a 403 `SERVICE_DISABLED` on the first call, enable the API from the
link in the error, wait a minute, and retry.

`oauth.py` imports `google_auth_oauthlib`. With gcloud installed through Homebrew it
loads it from the SDK's `lib/third_party`, so no separate install is needed. Otherwise
run `pip install google-auth-oauthlib` for the `python3` that `login.sh` uses (the
package pulls in `google-auth` and `requests`).

Scopes (`SCOPES` in `oauth.py`): `gmail.modify`, `gmail.settings.basic`, `drive`,
`calendar`, `userinfo.email`. To change them: edit `SCOPES`, run `google/login.sh`
again, then restart the gateway. The restart matters: cached access tokens keep the old
scopes and fail with 403, not 401, so `mcp-remote` does not refresh them by itself.

### Register the clients

```bash
~/.mcp-gateway/register.sh holded     # then hubspot, slack, github_account, gmail, gdrive, gcalendar
```

`register.sh <name>` runs `claude mcp add -s user -t http` for the default seat and
every directory in `CLAUDE_EXTRA_SEATS` (default `~/.claude-second`; set it to an empty string for a single seat; a directory without a login is skipped), and writes an
`[mcp_servers.<name>]` block to `~/.codex/config.toml` when Codex is installed, first
removing any existing table with that name (and its sub-tables), so re-running never
leaves a duplicate. The file stays 0600. It reads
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

1. Add an entry to `~/.mcp-gateway/servers.json`.
   - OAuth service: `mcp-remote <url> <free callback port>` (next free port is 3404), the
     same `MCP_REMOTE_CONFIG_DIR`, and `--static-oauth-client-info @<file>` if the service
     has no dynamic client registration.
   - Service whose credential comes from somewhere else (like GitHub and Google):
     `mcp-remote <url> --transport http-only --no-oauth --header-command <script>`, where
     the script prints one `Authorization: Bearer ...` line and nothing else. No port.
2. Do its first sign-in (above) with that port, or set up where the header script reads
   its credential.
3. Restart the gateway.
4. `~/.mcp-gateway/register.sh <name>`.

### Troubleshooting

**`url is not supported for stdio in mcp_servers.<name>` in Codex.** A project-level
`.codex/config.toml` defines a server with the same name as a gateway server (for
example a stdio `gdrive` using `npx`). Codex merges it with the global `url` entry and
fails every turn. Rename or delete the project-level entry, or give the gateway server
another name in `servers.json` and re-register it.

**Slack calls fail with auth errors after about 30 days.** PKCE refresh tokens expire.
Repeat the Slack first sign-in and restart the gateway.

**Google returns 403 after a scope change.** Run `google/login.sh` again, then restart
the gateway; cached access tokens keep the old scopes. If the 403 is `SERVICE_DISABLED`,
enable the API from the link in the error. An error from `oauth.py header` about the
refresh (revoked or expired grant) also means running `login.sh` again.

**Gateway not running (connection refused on 127.0.0.1:8765).** Check
`launchctl print gui/$(id -u)/com.innogando.mcp-gateway`, start it with the `bootstrap`
command above, and read `tail ~/.mcp-gateway/gateway.log`. A server that crashes at start
(bad path in `servers.json`, missing `mcp-remote`, missing `token` file) shows up there.
