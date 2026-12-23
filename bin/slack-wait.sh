#!/usr/bin/env bash
# Wait for a new Slack message from someone other than the token owner.
# Usage: slack-wait.sh <channel_id> <oldest_ts> [thread_ts] [max_hours=8] [interval_s=10]
# Prints "author · ts · text" for each new message and exits 0, or prints "timeout" and exits 8.
# Optional filters; a message that fails them is skipped and polling goes on:
#   SLACK_WAIT_FROM=<user_id>[,<user_id>…]   only messages from these users
#   SLACK_WAIT_MATCH=<regex>                 only messages whose text matches (Python re, case-insensitive)
# Token (a read-only Slack user token; never printed), first match wins:
#   1. $SLACK_WAIT_TOKEN
#   2. macOS Keychain generic password whose service is $SLACK_WAIT_KEYCHAIN_SERVICE, or
#      "slack_wait.keychain_service" in ~/.claude/agent-framework.local.json,
#      or "slack-wait-token" by default.
set -uo pipefail
ch="$1"; oldest="$2"; thread="${3:-}"; max_h="${4:-8}"; every="${5:-10}"
cfg="${AGENT_FRAMEWORK_CONFIG:-$HOME/.claude/agent-framework.local.json}"
tok="${SLACK_WAIT_TOKEN:-}"
if [ -z "$tok" ]; then
  svc="${SLACK_WAIT_KEYCHAIN_SERVICE:-}"
  [ -z "$svc" ] && [ -r "$cfg" ] && svc=$(python3 -c 'import sys,json;print(json.load(open(sys.argv[1])).get("slack_wait",{}).get("keychain_service",""))' "$cfg" 2>/dev/null)
  svc="${svc:-slack-wait-token}"
  tok=$(security find-generic-password -s "$svc" -w 2>/dev/null) || { echo "error: no Slack token (set SLACK_WAIT_TOKEN or Keychain service $svc)"; exit 2; }
fi
# A quote, backslash or newline would change the curl config below.
case "$tok" in *[!A-Za-z0-9._-]*) echo "error: the Slack token has unexpected characters"; exit 2;; esac
# The header goes in on stdin: any process listing shows the arguments of curl,
# and printf is a shell builtin, so it never becomes a process.
api() { printf 'header = "Authorization: Bearer %s"\n' "$tok" | curl -s --max-time 20 --config - "https://slack.com/api/$1"; }
me=$(api auth.test | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d.get("user_id","")) if d.get("ok") else sys.exit(1)') \
  || { echo "error: token rejected by auth.test"; exit 2; }
deadline=$(( $(date +%s) + max_h*3600 ))
while [ "$(date +%s)" -lt "$deadline" ]; do
  # Read every page (cursor), so a long run of replies that fail the filters
  # can't hide the one that matches. Pages are NUL-separated for the filter.
  if [ -n "$thread" ]; then base="conversations.replies?channel=$ch&ts=$thread&oldest=$oldest&limit=200"
  else base="conversations.history?channel=$ch&oldest=$oldest&limit=200"; fi
  out=""; cursor=""; pages=0
  while :; do
    page=$(api "$base${cursor:+&cursor=$cursor}")
    out+="$page"$'\x1e'
    pages=$((pages + 1))
    cursor=$(printf '%s' "$page" | python3 -c '
import sys,json,urllib.parse
try: c=(json.load(sys.stdin).get("response_metadata") or {}).get("next_cursor") or ""
except Exception: c=""
print(urllib.parse.quote(c, safe=""))' 2>/dev/null)
    { [ -z "$cursor" ] || [ "$pages" -ge 50 ]; } && break
  done
  hit=$(printf '%s' "$out" | ME="$me" OLDEST="$oldest" python3 -c '
import sys,json,os,re
docs=[]
for chunk in sys.stdin.read().split("\x1e"):
    if not chunk.strip(): continue
    try: docs.append(json.loads(chunk))
    except Exception: sys.exit(0)
for d in docs:
    if not d.get("ok"): print("error: "+str(d.get("error"))); sys.exit(0)
me=os.environ["ME"]; o=float(os.environ["OLDEST"])
who={u.strip() for u in os.environ.get("SLACK_WAIT_FROM","").split(",") if u.strip()}
pat=os.environ.get("SLACK_WAIT_MATCH","")
try: rx=re.compile(pat, re.I) if pat else None
except re.error as e: print("error: bad SLACK_WAIT_MATCH: %s" % e); sys.exit(0)
seen={}
for d in docs:
    for m in d.get("messages",[]): seen[m["ts"]]=m
for m in sorted(seen.values(), key=lambda m: float(m["ts"])):
    if float(m["ts"])<=o or m.get("user")==me or m.get("subtype"): continue
    if who and m.get("user") not in who: continue
    if rx and not rx.search(m.get("text","")): continue
    print("%s · %s · %s" % (m.get("user"), m["ts"], m.get("text","")[:300]))
')
  case "$hit" in
    error:*) echo "$hit"; exit 3;;
    "") sleep "$every";;
    *) echo "$hit"; exit 0;;
  esac
done
echo timeout; exit 8
