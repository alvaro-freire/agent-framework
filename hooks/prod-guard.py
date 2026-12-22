#!/usr/bin/env python3
"""PreToolUse floor: guard self-protection, prod writes, IAM changes and secret printing.

Register on PreToolUse with matcher "*". It checks every tool whose input has a
`command` string (Bash, Monitor and PowerShell in Claude Code 2.1.335, and any
later shell runner) and every file-writing tool (Write, Edit, MultiEdit,
NotebookEdit). Bypass mode turns off every permission prompt, so this hook is
what stands between an agent and these actions.

Threat model: the guards stop mistakes by well-meaning agents, the commands an
agent plausibly types. They are not a sandbox against a model that deliberately
obfuscates: shell quoting tricks (`$'n'`, `${X:-i}`, `g[h]`), flags or code read
from files, paths built at run time. README § Known limits lists what is out of
scope; the floor for those is server-side (a ruleset with no admin bypass).

    self        Never tier, always denied, no date, no budget. Writes, moves,
                deletes, links or extracts onto ~/.claude/state/director/,
                ~/.claude/state/leftovers/ (cleanup's records), the
                guards' config (agent-framework.local.json), ~/.claude/hooks/,
                ~/.claude/bin/ (and the files their links point to), the install
                checkout's hooks/ (lib/ included) and bin/, and
                ~/.claude/settings*.json. Paths compare case-insensitively on
                macOS. git checkout/stash/reset/restore/apply/am/pull/... inside
                the install checkout (a separate worktree is fine).
                `install.sh --from-worktree`, however it is started (`bash -x
                ./install.sh`), unless HOME= points at a scratch home and
                CLAUDE_HOME, if set anywhere, points away too. A project's
                .claude/settings*.json when the change adds disableAllHooks,
                changes `hooks`, or sets AGENT_FRAMEWORK_* / CLAUDE_*HOOK* env.
    secret      denied from `enforce_from`. A command that reads a secret is
                allowed only when its output goes to /dev/null, a file, a
                variable (`X=$(…)`, then never printed in the same command; `${#X}`
                is fine), `| wc`, a hash, or `| jq` with a pure key/length filter.
                Covers kubectl get secret -o yaml|json|jsonpath|custom-columns
                (unless the expression reads only name/namespace/labels-style
                metadata; never annotations), `get --raw …/secrets`, `-v` 6 or
                more on secrets, kubectl exec … env|printenv|set|/environ,
                gcloud secrets versions access, token printers (gh auth token,
                gh auth status -t, gcloud auth print-*-token, security
                find-*-password -w|-g, kubectl config view --raw,
                kubectl auth whoami unless it prints only the user
                name, UID or groups), git show /
                cat-file of a secret path, and reading .env*, .envrc, *.env, *.key,
                private-key *.pem, *credentials*.json, *key.json,
                *service-account*.json, ~/.aws/credentials, ~/.git-credentials,
                ~/.netrc, ~/.npmrc, ~/.pypirc, ~/.docker/config.json, *.kubeconfig,
                ~/.kube/config, *.tfstate (directly, through a glob, `<`, dd, or
                cp to /dev/stdout, `git diff --no-index`, comm), `cat
                "$KUBECONFIG"`, `gcloud config config-helper`. A copy of a secret
                file (`cp .env /tmp/e`) or a file a secret was written to
                (`> f`, `--out-file=f`) is a secret file too, for the rest of the
                command and of the session, until it is deleted or overwritten
                (`>`) with something else; `echo <path>` only prints the path.
                `docker [compose] exec … env|printenv`. `helm get values|all`, `terraform
                output -raw|-json`, `terraform show -json`, `terraform state pull`,
                `docker compose config`; in a pod, `busybox env` and reads of
                /var/run/secrets, /run/secrets, /etc/secrets. The agent's own
                environment: `env`/`printenv`/`export`/`set` unfiltered or grepped
                for token|key|secret|pass, `printenv GH_TOKEN`, `echo $GH_TOKEN`
                (a name ending in _TOKEN, _SECRET, _PASSWORD, _PASS, _KEY, or exactly
                TOKEN/SECRET/PASSWORD; never *_PATH/_FILE/_URL/_ID/_CREDENTIALS).
                Names-only or counting pipes (`| cut -d= -f1`, `| grep -c`) pass.
                `tee` to the terminal and `md5 -p|-s` print. A secret as an
                argument (`$(…)`) is fine only for an allow-list of consumers:
                curl/wget/httpie without -v/--trace/-d/--debug, DB clients, `gh
                api` -H values only (not --verbose), registry logins, `docker
                run -e X=$(…)` whose container command doesn't print X, and
                credential slots (token in a git remote URL, kubectl --token,
                argocd login --auth-token, npm config set …_authToken),
                export/declare, test. A `NAME=$(…)` argument (`awk -v`) is text.
                Anything else prints or publishes it (gh pr/issue bodies, gh api
                -f/-F/--field values, `git commit -m`, envsubst). `gh api -F
                k=@<secret file>` / `--input <secret file>` post it. `terraform
                -var` / `docker build --build-arg` with a secret are denied as
                storing it (state, image layers). `sed -i` with no print command
                is an edit, not a read. After `set -x` / `bash -x` every expansion
                of a secret prints. Piping to `--password-stdin` / `--with-token`
                and `export $(grep -v '^#' .env | xargs)` are fine.
    prod        denied from `enforce_from` without an approved inbox item:
                kubectl writes and helm installs in a prod context or
                namespace, gcloud IAM policy changes, curl writes to prod
                hosts, and terraform/tofu apply|destroy whose dir, workspace or
                var-file matches a prod pattern. Other applies are logged only.
                psql/mysql/mongosh/redis-cli write statements (in args, files,
                heredocs, or piped in; SQL incl. copy…from, vacuum, reindex,
                replace/merge into; redis SET/DEL/EXPIRE/RENAME/HSET/FLUSH*…)
                to a host in `prod_hosts` (or a prod
                pattern), set by -h/URL/PGHOST=/MYSQL_HOST=/DATABASE_URL=, or
                through a $PROD_* URL. `cloud-sql-proxy` and `gcloud sql
                connect` to a prod instance, unless through prod-ro.sh.
                `gh api` / curl writes to branch protection or rulesets
                (`…/branches/<b>/protection…`, `…/rulesets…`).
                A context switched earlier in the command (`kubectl config
                use-context|set-context --current`, kubectx, kubens, `gcloud
                container clusters get-credentials`), --kubeconfig,
                KUBECONFIG=, or a --context from $VAR/$(…) is unknown, and
                unknown counts as prod. So do writes (curl, psql, …) after a
                prod or unknown `kubectl port-forward|proxy` in the same command.
                The anchor is an env prefix:
                    PROD_WRITE_OK=inbox/2026-12-03.md#rotate-keys kubectl ...
                valid when that inbox file (7 days at most) has a line with
                both `#rotate-keys` and `approved:`.
    prod-exec   `kubectl exec` in prod: logged only, until
                `exec_enforce_from` is set (it has no default). A read-only
                exec is not a finding: when an allow-list proof (amtool
                queries, a GET to localhost/*.svc, one read-only psql/mysql
                statement, fixed inspection tools, or an `sh -c` of those; no
                -i, no stdin, no interpreters) holds, it is logged as
                `exec-allowed` instead. `node -e` / `python -c` stay findings.

Wrappers are looked through: timeout, env, nice, sudo, xargs, bash -c, sh -c,
eval, $(…), backticks, `k` for kubectl (see lib/shellparse.py).

Dates: until `guards.prod_guard.enforce_from` (default 2026-12-06) the secret
and prod rules only log to ~/.claude/hook-observe.jsonl. A malformed date
observes and logs a warning; it never enforces. Self-protection ignores dates.

Org-specific names (prod contexts, namespaces, hosts, terraform dirs) go in
~/.claude/agent-framework.local.json; see templates/agent-framework.local.example.json.
AGENT_FRAMEWORK_CONFIG / _STATE / _INBOX override the paths only when they
point inside ~/.claude.

Fail-safe: if parsing crashes, coarse regexes still catch self-protection
and secret patterns. Everything else is allowed, so a bug never blocks all work.
"""

import copy
import datetime
import fnmatch
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
try:
    import shellparse
except Exception:  # main() then denies with MISSING_PARSER; coarse checks alone are not enough
    shellparse = None
try:
    import pysafe as _pysafe
except Exception:  # no read-only proof: python keeps the strict guard-literal check
    _pysafe = None
try:
    import deadline  # issue #81: deny when the guard runs out of time
except Exception:
    deadline = None

HOME = os.path.expanduser("~")
REAL_CLAUDE = os.path.join(HOME, ".claude")
# macOS (APFS, HFS+) compares paths case-insensitively; os.path.normcase is a
# no-op there, so fold case by hand.
CASE_FOLD = sys.platform == "darwin" or os.path.normcase("A") == "a"


def fold(p):
    p = os.path.normcase(p)
    return p.lower() if CASE_FOLD else p


def inside_claude(path):
    """True when `path` resolves inside the real ~/.claude."""
    try:
        rp = fold(os.path.realpath(os.path.expanduser(path)))
        base = fold(os.path.realpath(REAL_CLAUDE))
    except (OSError, ValueError):
        return False
    return rp.startswith(base + os.sep)


def env_path(var, default):
    """An env override is honoured only when it points inside ~/.claude, so a
    project's settings `env` can't point the guards at an agent-owned file."""
    v = os.environ.get(var)
    return v if v and inside_claude(v) else default


# CLAUDE_HOME only ever adds paths to protect; it never moves the config.
CLAUDE_HOMES = sorted({REAL_CLAUDE, os.environ.get("CLAUDE_HOME") or REAL_CLAUDE})
CLAUDE = REAL_CLAUDE
CONFIG = env_path("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
STATE = env_path("AGENT_FRAMEWORK_STATE", os.path.join(CLAUDE, "state"))
OBSERVE_LOG = os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))
INBOX = env_path("AGENT_FRAMEWORK_INBOX", os.path.join(CLAUDE, "inbox"))
HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
DEFAULT_ENFORCE_FROM = "2026-12-06"
ANCHOR_MAX_AGE_DAYS = 7
FILE_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# Claude Code 2.1.335 runs shell through Bash, Monitor and PowerShell; any
# other tool whose input carries a `command` string is treated the same way.
SHELL_TOOLS = {"Bash", "Monitor", "PowerShell"}
WRITE_KEYS = ("content", "new_string", "edits", "new_source")


def shell_command(tool, inp):
    cmd = inp.get("command")
    return cmd if isinstance(cmd, str) else None


def is_file_write(tool, inp):
    if tool in FILE_WRITE_TOOLS:
        return True
    return (tool not in ("Read", "Glob", "Grep", "LSP") and not str(tool).startswith("mcp__")
            and any(k in inp for k in ("file_path", "notebook_path")) and any(k in inp for k in WRITE_KEYS))

# A name is prod when "prod"/"production" is its last part (x-prod, x_prod-1)
# or its first part (prod-cluster). "app-prod-dev" is not prod.
PROD_NAME = [r"(^|[-_])prod(uction)?([-_]?\d+)?$", r"^prod(uction)?([-_]|$)"]
DEFAULTS = {
    # Extra regexes (searched, case-insensitive) for contexts, namespaces,
    # helm --kube-context values and hosts.
    "prod_patterns": [],
    "prod_hosts": [],
    # Namespaces that are not prod even in a prod context or cluster.
    "non_prod_namespace_patterns": [r"(^|[-_])(dev|develop|staging|stage|test|qa|preview)$"],
    # Scripts that wrap read-only prod access; they never count as a write.
    "read_only_wrappers": ["prod-ro.sh"],
    # Regexes searched in a terraform dir, workspace or var-file path.
    "terraform_prod_patterns": [],
    # Regexes searched in the *.tf files of the dir being applied (the backend
    # bucket of the prod state), so a clone of the prod root counts too.
    "terraform_prod_backend_patterns": [],
}

KUBECTL_WRITE = {
    "apply", "delete", "patch", "scale", "edit", "create", "replace", "set",
    "label", "annotate", "drain", "cordon", "uncordon", "taint", "exec", "cp",
    "debug", "autoscale", "expose", "run",
}
KUBECTL_VERBS = KUBECTL_WRITE | {
    "get", "describe", "logs", "explain", "top", "api-resources", "api-versions",
    "version", "config", "cluster-info", "auth", "wait", "events", "diff",
    "port-forward", "proxy", "attach", "rollout", "view-secret", "certificate",
    "kustomize", "plugin",
}
ROLLOUT_WRITE = {"restart", "undo", "pause", "resume"}
HELM_WRITE = {"install", "upgrade", "uninstall", "delete", "rollback"}
IAM_WRITE = re.compile(r"^(add|remove)-iam-policy-binding$|^set-iam-policy$")
KUBECTL_VALUE_OPTS = {
    "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user",
    "-o", "--output", "-f", "--filename", "-l", "--selector", "-c", "--container",
    "--as", "--as-group", "--as-uid", "--token", "--server", "-s", "--field-selector",
    "--type", "--request-timeout", "-v", "--v", "--cache-dir", "--certificate-authority",
    "--client-certificate", "--client-key", "--tls-server-name", "--profile",
    "--profile-output", "--log-file", "--vmodule", "--password", "--username",
    "-p", "--pod-running-timeout", "--template", "--sort-by", "--chunk-size", "--raw",
    "-L", "--label-columns", "--subresource",
}
GCLOUD_VALUE_OPTS = {
    "--project", "--account", "--configuration", "--impersonate-service-account",
    "--verbosity", "--format", "--billing-project", "--flags-file", "--flatten",
    "--secret", "--location", "--region", "--zone",
}

SECRET_FILE = re.compile(
    r"(^|/)\.env(\.[^/]*)?$"
    r"|\.key$"
    r"|(^|/)[^/]*(key|priv|private)[^/]*\.pem$"
    r"|(^|/)privkey[^/]*$"
    r"|credentials[^/]*\.json$"
    r"|(^|/|[-_.])((sa|service[-_]?account)[-_]?)?key\.json$"
    r"|(^|/)id_(rsa|dsa|ecdsa|ed25519)$"
    r"|(^|/)\.(netrc|pgpass|envrc|git-credentials)$"
    r"|[\w-]\.env$"
    r"|(^|/)\.aws/credentials$"
    r"|(^|/)\.docker/config\.json$"
    r"|\.kubeconfig$"
    r"|(^|/)\.kube/config$"
    r"|service[-_]?account[^/]*\.json$"
    r"|\.tfstate(\.backup)?$"
    r"|(^|/)gh/hosts\.yml$",
    re.I,
)
# Names a glob like `.e*` or `*.env*` must not be able to reach.
GLOB_CANDIDATES = [".env", ".env.local", ".env.production", ".envrc", "prod.env", "app.env",
                   ".git-credentials", ".netrc", ".pgpass"]
HOME_SECRET_FILES = {".npmrc", ".pypirc"}
# Variables that name a credential file (echoing them prints a path; reading
# the file they name prints the credential).
SECRET_FILE_VAR = re.compile(r"^\$\{?(KUBECONFIG|GOOGLE_APPLICATION_CREDENTIALS|CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE)\}?$")
SECRET_FILE_SAFE = re.compile(r"\.(example|sample|template|dist|pub)$", re.I)
FILE_READERS = {
    "cat", "head", "tail", "less", "more", "bat", "strings", "xxd", "od", "base64",
    "grep", "egrep", "fgrep", "rg", "ag", "awk", "gawk", "sed", "jq", "yq", "sort",
    "uniq", "cut", "nl", "diff", "tr", "paste", "column", "openssl", "pbcopy",
    "python", "python3", "node", "ruby", "perl", "dotenv", "tac", "rev", "view",
    "comm", "sdiff", "join",
}
GREP_NAMES = {"grep", "egrep", "fgrep", "rg", "ag"}
GREP_VALUE = {"-e", "--regexp", "-f", "--file", "-A", "-B", "-C", "-m", "--max-count", "-g", "--glob",
              "-t", "--type", "--include", "--exclude", "-d", "-D"}
GREP_QUIET = {"-q", "-c", "-l", "-L", "--quiet", "--silent", "--count",
              "--files-with-matches", "--files-without-match"}
# Python/Node code that prints the whole environment.
ENV_CODE = re.compile(
    r"(print|dict|json\.dumps|pprint)\s*\(\s*(dict\()?os\.environ\s*\)"
    r"|(console\.log|JSON\.stringify)\s*\(\s*process\.env\s*[,)]"
    r"|\bos\.environ\s*$|items\(\)\s*\)\s*$"
)
# A secret printed into a variable and then expanded into one of these
# (in the same command) reaches the agent.
VAR_PRINTERS = {
    "echo", "printf", "print", "cat", "tee", "base64", "xxd", "od", "hexdump", "rev",
    "tr", "sed", "gsed", "awk", "gawk", "head", "tail", "jq", "yq", "fold", "cut",
    "python", "python3", "node", "perl", "ruby", "logger", "md5", "printenv", "env",
    "export", "set", "declare", "typeset",
}
TTY = re.compile(r"^/dev/(stdout|stderr|tty|fd/[12])$")
# A variable whose name says it holds a credential: the last `_` part is
# TOKEN, SECRET, PASSWORD, PASS or KEY (GH_TOKEN, DB_PASSWORD, OPENAI_API_KEY,
# AWS_SECRET_ACCESS_KEY), or the whole name is TOKEN, SECRET or PASSWORD.
# Never a name that ends in what it isn't (KEYCHAIN_PATH, KEY_FILE, TOKEN_URL,
# GPG_KEY_ID, GOOGLE_APPLICATION_CREDENTIALS: paths, ids, urls), nor a
# substring (MONKEY), nor a bare KEY (a loop variable).
SECRET_VAR = re.compile(r"^(TOKEN|SECRET|PASSWORD)$|_(TOKEN|SECRET|PASSWORD|PASS|KEY)$", re.I)
# Local code that prints the whole environment (copying it is fine).
LOCAL_ENV_CODE = re.compile(
    r"\b(print|pprint|console\.log|puts|p)\s*\(\s*(dict\(|json\.dumps\(|JSON\.stringify\()?(os\.environ|process\.env|ENV)\s*\)"
    r"|(^|=)\s*(process\.env|os\.environ)\s*;?\s*$")  # `node --print=process.env`
# What a `grep` after `env` may look for and still print a secret.
# Not "cred": *_CREDENTIALS variables hold paths (GOOGLE_APPLICATION_CREDENTIALS).
SECRET_WORDS = re.compile(r"token|key|secret|pass|pat\b|auth", re.I)
# `export $(…)`, `declare X=$(…)`: assign, print nothing.
ASSIGNERS = {"export", "declare", "typeset", "local", "readonly"}
# Programs that read a secret on stdin and never echo it.
STDIN_SECRET_FLAGS = ("--password-stdin", "--with-token", "--token-stdin")
HASHERS = {"wc", "sha256sum", "sha1sum", "sha512sum", "shasum", "md5", "md5sum", "cksum", "b2sum"}
FILTERS = {
    "base64", "tr", "cut", "sed", "gsed", "grep", "egrep", "fgrep", "rg", "head",
    "tail", "sort", "uniq", "jq", "yq", "awk", "gawk", "xxd", "od", "rev", "fold",
    "tee", "cat", "column", "nl", "fmt", "paste", "strings", "tac", "expand",
}
JQ_VALUE_OPTS = {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2,
                 "--indent": 1, "-L": 1, "--jsonargs": 0, "--args": 0}
META_FIELDS = r"(name|namespace|labels|uid|creationTimestamp|resourceVersion|generation)"
JQ_SAFE = re.compile(
    r"^(?:(?:(?:\.[A-Za-z_]\w*|\.\[\"[^\"]*\"\])+|\.)\|)?"
    r"(?:keys(?:_unsorted)?(?:\[\])?|length|type|has\(\"[^\"]*\"\)|keys(?:_unsorted)?\|length)$"
    r"|^(?:\.items\[\]|\.items\|\.\[\])?\.metadata\." + META_FIELDS + r"(?:\.[A-Za-z_][\w-]*)*$"
    r"|^\.items\|length$"
)
# Metadata fields that never hold the data. Not annotations: kubectl apply's
# last-applied-configuration annotation is the whole Secret, data included.
# When a jsonpath fails (an index past the end, an index on a map, a filter that
# compares two types), kubectl prints the whole object in the error. So a list
# takes only an index that fails on nothing but an empty list, which has nothing
# to print, or a filter that compares a text field with a quoted text.
JSON_KEY = r"(?:\.(?:\\.|[\w/-])+|\['[^'\]]*'\]|\[\"[^\"\]]*\"\])"
LIST_FILTER = (
    r"\?\(\s*@(?:" + JSON_KEY + r"+|\.(?:type|kind|metadata\.(?:name|namespace|uid|creationTimestamp"
    r"|(?:labels|annotations)" + JSON_KEY + r"))\s*[=!]=\s*(?:'[^']*'|\"[^\"]*\"))\s*\)"
)
LIST_INDEX = r"\[(?:\*|0?:?|-1:?|" + LIST_FILTER + r")\]"
META_PATH = re.compile(
    r"^\$?(\.items(" + LIST_INDEX + r")?)?(\.metadata\." + META_FIELDS + JSON_KEY
    + r"*|\.(kind|type|apiVersion))$"
)
JSONPATH_TEXT = re.compile(r"\"[^\"]*\"|'[^']*'")  # a literal and nothing after it
# Fields of `kubectl auth whoami` that identify the caller and hold no credential.
WHOAMI_PATH = re.compile(r"\$?\.status\.userInfo\.(username|uid|groups(\[\*\])?)")

SECRET_HINT = (
    "Locate it without printing it: name, keys, length or hash "
    "(`| wc -c`, `jq 'keys'`, `> file`, `-o name`, `${#X}`). Hand a value to the "
    "program that needs it (a file, stdin, `--password-stdin`); never echo it."
)
PROD_HINT = (
    "Ask tier: prod/IAM write without an approved inbox item. Write the ask to "
    "~/.claude/inbox/<date>.md; once the person approves, add a line "
    "`approved: <ts> #<id>` and re-run as `PROD_WRITE_OK=inbox/<date>.md#<id> <command>`."
)
EXEC_HINT = (
    "Allowed without an anchor (no -i, no stdin): amtool queries (alert|silence query, config show, "
    "cluster show), a GET with wget/curl to localhost or *.svc, one read-only psql/mysql statement "
    "(-c/-e select|with|show|explain), ls/df/du/ps/date/hostname/uname/id/whoami/pwd/uptime/wc, "
    "or `sh -c` of those. Anything else (node -e, python -c, writes): app-DB reads through the "
    "read-only wrapper (prod-ro.sh), else an approved inbox item: "
    "`PROD_WRITE_OK=inbox/<date>.md#<id> kubectl exec …`."
)
SELF_HINT = (
    "Never tier: the guards' own state, config, hooks and settings are not "
    "agent-writable (disabling a guard). Ask in the inbox; the person edits them."
)


# ---------------------------------------------------------------- config


def load_config():
    try:
        with open(CONFIG) as f:
            cfg = (json.load(f).get("guards") or {}).get("prod_guard") or {}
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def setting(cfg, key):
    val = cfg.get(key)
    if key in DEFAULTS and isinstance(DEFAULTS[key], list):
        extra = val if isinstance(val, list) else []
        return list(DEFAULTS[key]) + [str(v) for v in extra]
    return val


def gate(cfg, key, default, data, today=None):
    """True when the dated rule `key` is enforced today. No date and no default,
    or a malformed date: observe (and warn about the malformed one)."""
    raw = cfg.get(key) or default
    if not raw:
        return False
    try:
        return (today or datetime.date.today()) >= datetime.date.fromisoformat(str(raw))
    except ValueError:
        record(data, {"event": "config-warning", "key": key, "value": str(raw)[:40],
                      "effect": "observe (malformed date)"})
        return False


# ---------------------------------------------------------------- self-protection


def _links_in(d):
    """Real targets of the symlinks in `d`."""
    out = []
    try:
        for name in os.listdir(d):
            p = os.path.join(d, name)
            real = os.path.realpath(p)
            if real != p:
                out.append(real)
    except OSError:
        pass
    return out


def install_checkouts():
    """Roots of the framework checkout(s) the installed hooks run from."""
    out = {os.path.dirname(HOOK_DIR)} if os.path.basename(HOOK_DIR) == "hooks" else set()
    for h in CLAUDE_HOMES:
        link = os.path.join(h, "agent-framework")
        if os.path.isdir(link):
            out.add(os.path.realpath(link))
        for sub in ("hooks", "bin"):
            for real in _links_in(os.path.join(h, sub)):
                parent = os.path.dirname(real)
                if os.path.basename(parent) == sub:
                    out.add(os.path.dirname(parent))
    return out


_PROTECTED = None


def protected():
    """[(absolute path or glob, is_dir)] the guards depend on."""
    global _PROTECTED
    if _PROTECTED is not None:
        return _PROTECTED
    out = [(os.path.join(STATE, "director"), True), (os.path.join(STATE, "leftovers"), True),
           (CONFIG, False), (HOOK_DIR, True)]
    for h in CLAUDE_HOMES:
        out += [
            (os.path.join(h, "state", "director"), True),
            (os.path.join(h, "state", "leftovers"), True),
            (os.path.join(h, "agent-framework.local.json"), False),
            (os.path.join(h, "hooks"), True),
            (os.path.join(h, "bin"), True),
            (os.path.join(h, "settings*.json"), False),
        ]
        for sub in ("hooks", "bin"):
            out += [(real, os.path.isdir(real)) for real in _links_in(os.path.join(h, sub))]
    for root in install_checkouts():
        out += [(os.path.join(root, "hooks"), True), (os.path.join(root, "bin"), True)]
    more = []
    for p, d in out:
        base, tail = os.path.split(p)
        rp = os.path.join(os.path.realpath(base), tail)
        if rp != p:
            more.append((rp, d))
    _PROTECTED = [(fold(p), d) for p, d in out + more]
    return _PROTECTED


def _parts(path):
    return [p for p in os.path.normpath(path).split("/") if p]


def relates(target, ancestors=False, entries=None):
    """True when `target` is a protected path or inside one (or, with
    `ancestors`, contains one: `rm -rf ~/.claude`). Globs on either side.
    Case-insensitive on macOS; symlinks resolved."""
    if not target:
        return False
    cands = {os.path.normpath(target)}
    try:
        base, tail = os.path.split(os.path.normpath(target))
        cands.add(os.path.join(os.path.realpath(base), tail))
        if os.path.exists(target):
            cands.add(os.path.realpath(target))
    except (OSError, ValueError):
        pass
    for t in cands:
        tp = _parts(fold(t))
        for e, is_dir in entries or protected():
            ep = _parts(e)
            k = min(len(tp), len(ep))
            if all(fnmatch.fnmatchcase(tp[i], ep[i]) or fnmatch.fnmatchcase(ep[i], tp[i]) for i in range(k)):
                if len(tp) == len(ep) or (len(tp) > len(ep) and is_dir) or (len(tp) < len(ep) and ancestors):
                    return True
    return False


PROTECTED_TEXT = re.compile(
    r"state/director|state/leftovers(?![\w-])|\.claude/(hooks|bin)\b|agent-framework\.local|\.claude/settings[^/\s]*\.json"
    r"|agent-framework/(hooks|bin)\b|hooks/lib\b",
    re.I,
)


def mentions_guard(text):
    if PROTECTED_TEXT.search(text.replace(HOME, "~")):
        return True
    t = fold(text)
    return any(fold(os.path.join(r, "hooks")) in t or fold(os.path.join(r, "bin")) in t
               for r in install_checkouts())


WRITERS_ALL = {
    "rm", "rmdir", "unlink", "mv", "touch", "truncate", "chmod", "chown",
    "chgrp", "chflags", "xattr", "tee", "shred", "trash", "srm", "sponge", "setfacl",
    "patch", "mkfifo",
}
# Only the destination (last argument or -t) is written.
WRITERS_DEST = {"cp", "install", "rsync", "ditto", "scp", "gcp"}
LINKERS = {"ln", "link"}
INPLACE = {"sed", "gsed", "perl"}
PLUTIL_WRITE = {"-replace", "-insert", "-remove", "-convert", "-create", "-o"}
ARCHIVERS = {"tar", "bsdtar", "gtar", "unzip", "cpio", "pax", "7z", "7za"}
READ_OK = {
    "cat", "head", "tail", "less", "more", "bat", "grep", "egrep", "fgrep", "rg", "ag",
    "jq", "yq", "wc", "ls", "stat", "file", "diff", "cmp", "test", "[", "[[", "realpath",
    "readlink", "sha256sum", "shasum", "md5", "md5sum", "cksum", "du", "echo", "printf",
    "cd", "pushd", "source", ".", "mkdir", "sort", "uniq", "cut", "tr", "nl", "column",
    "xxd", "od", "strings", "base64", "tree", "fd", "code", "open",
    "type", "which", "command", "true", "false", "sed", "gsed", "plutil",
}
# git subcommands that rewrite the work tree; denied inside the install checkout.
GIT_WRITE = {
    "checkout", "stash", "reset", "restore", "apply", "am", "pull", "merge", "rebase",
    "switch", "cherry-pick", "revert", "clean", "rm", "mv",
}
GIT_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
WRITE_CODE = re.compile(
    r"open\([^)]*['\"][wax]\+?b?['\"]|open\([^\n]*?['\"](?:[wax]\+?|r\+)b?['\"]|open\((?:[^()]|\([^()]*\))*['\"](?:[wax]\+?|r\+)b?['\"]|\.write\(|write_text|write_bytes|unlink|remove\(|rmtree"
    r"|rename|replace\(|os\.system|subprocess|Popen|json\.dump\(|truncate|chmod|symlink"
    r"|shutil|writeFile|appendFile|rmSync|unlinkSync|renameSync|copyFile|>\s*\"|system\(",
)


INTERP_VALUE_FLAGS = {
    "python": {"-W", "-X", "-Q", "--check-hash-based-pycs"},
    "python3": {"-W", "-X", "-Q", "--check-hash-based-pycs"},
    "python2": {"-W", "-X", "-Q", "--check-hash-based-pycs"},
    "node": {"-r", "--require", "--import", "--loader", "--experimental-loader"},
    "nodejs": {"-r", "--require", "--import", "--loader", "--experimental-loader"},
    "perl": {"-I", "-M"},
    "ruby": {"-I", "-r"},
    "php": {"-d", "-c"},
}


def code_of(c):
    """Inline program text of an interpreter call, else None."""
    if c.name in ("awk", "gawk"):
        pos = [a for a in c.argv[1:] if not a.startswith("-")]
        return pos[0] if pos else None
    vflags = INTERP_VALUE_FLAGS.get(os.path.basename(c.name), set())
    skip = False
    for i, a in enumerate(c.argv[1:], 1):
        if skip:
            skip = False
        elif a in vflags:
            skip = True  # `python3 -W ignore -c CODE`: the value is not the program
        elif a in ("-c", "-e", "-E", "--eval", "-p") and i + 1 < len(c.argv):
            return c.argv[i + 1]
    skip = False
    for a in c.argv[1:]:
        if skip:
            skip = False
        elif a in vflags:
            skip = True
        elif a == "-":
            return c.heredoc() or c.herestring()  # `python3 - arg ...`: stdin is the program
        elif not a.startswith("-"):
            return None  # `python3 run.py <<EOF`: the heredoc is the script's input
    return c.heredoc() or c.herestring()


GUARD_PARTS = re.compile(r"^(settings[^/]*\.json|hooks|bin|director|agent-framework\.local\.json)$", re.I)


_LIT = r"""(?:'[^'\n]*'|"[^"\n]*")"""
_OPEN_RO = (r"open\(\s*(?:os\.path\.expanduser\(\s*" + _LIT + r"\s*\)|" + _LIT + r")\s*"
            r"(?:,\s*(?:'r[bt]?'|\"r[bt]?\")\s*)?\)")
# Only reads consumed on the spot: json.load(open(LIT)), open(LIT).read(),
# Path(LIT).read_text()/.read_bytes(). A bare open(LIT) (a handle that can be
# passed on: `open(open(LIT).name, 'w')`, `os.remove(open(LIT).name)`), a
# variable, a write mode, extra arguments or concatenation are not matched and
# stay a touch of the guard file.
READ_ONLY_OPEN = re.compile(
    r"\bjson\.load\(\s*" + _OPEN_RO + r"\s*\)"
    r"|\b" + _OPEN_RO + r"\.read\(\s*\)"
    r"|\bPath\(\s*" + _LIT + r"\s*\)\.read_(?:text|bytes)\(\s*\)")
MODE_LIT = re.compile(r"^[rwxa][+bt]*$")


PY_BOOL_FLAGS = set("bBdEhiOPqRsSuvVx")
PY_VALUE_FLAGS = set("WXQ")


def py_isolation(c):
    """(isolated, program) for a python call. isolated is True only when `-I` is
    a flag letter met before any flag that takes a value (`-I`, `-IEc`, `-I -W
    ignore`, `-IW ignore`; not `-W ignore -I`) and every flag up to the program
    is a known one. program is the text of `-c CODE` / `-cCODE`, the stdin text
    for `-`, else None. Any unknown or unparsed form is not isolated. This is
    additional to code_of(): it can only withdraw an exemption, never grant a deny
    a pass."""
    argv, isolated, i = c.argv[1:], False, 0
    seen_value = False
    while i < len(argv):
        a = argv[i]
        if a == "-":
            return isolated, c.heredoc() or c.herestring()
        if not a.startswith("-") or a.startswith("--"):
            return False, None  # a script path, `--`, a long option: not proven
        letters = a[1:]
        for k, ch in enumerate(letters):
            if ch == "I":
                isolated = isolated or not seen_value
            elif ch in PY_VALUE_FLAGS:
                seen_value = True
                if k + 1 == len(letters):
                    i += 1  # the value is the next word
                break
            elif ch == "c":
                rest = letters[k + 1:]
                return isolated, (rest or (argv[i + 1] if i + 1 < len(argv) else None))
            elif ch not in PY_BOOL_FLAGS:
                return False, None
        i += 1
    return False, None


def code_candidates(c, code, heredocs=True):
    """Every text that may be a program of this interpreter call, each to be
    checked ON ITS OWN (never joined: a `\"\"\"` decoy in one erases text in
    another): the other words of the command line (whatever flag form
    carries the program: `-Ic CODE`, `--eval=CODE`, `-pe CODE`, a second `-e`)
    and the here-document / here-string bodies. Not `code`, which has its own
    check."""
    out = []
    for a in c.argv[1:] + ([c.heredoc(), c.herestring()] if heredocs else []):
        if a and a != code and a not in out:
            out.append(a)
    return out


def code_touches_guard(code, cwd, python=False, planted=False):
    """True when program text names a guard path in a string literal, anywhere
    except a read consumed on the spot: a whole path (`'~/.claude/settings.json'`),
    `.claude` plus a guard file name as separate parts (`join(home, '.claude',
    'settings.json')`), or, when the code writes at all, a bare name that lands
    in a guard cwd (`open('settings.json', 'w')` from ~/.claude). For python, a
    script that pysafe.read_only() proves writes nothing is allowed to name them
    (`python`: the caller proved `-I`, so a planted stdlib module cannot run).
    `planted`: python without `-I`, where an `import` can load a module planted
    in the cwd: then no read is consumed on the spot either."""
    if python and _pysafe is not None and _pysafe.read_only(code):
        return False  # a script that cannot write at all cannot write a guard file
    code = re.sub(r"'''.*?'''|\"\"\".*?\"\"\"", "", code, flags=re.S)  # text blocks, not paths
    writes = bool(WRITE_CODE.search(code))
    if not (planted and re.search(r"\bimport\b|__import__", code)):
        code = READ_ONLY_OPEN.sub("", code)
    lits = [a or b for a, b in re.findall(r"'([^'\n]*)'|\"([^\"\n]*)\"", code)]
    lits = [x for x in lits if x and not re.search(r"\s", x)]
    for x in lits:
        if ("/" in x or x.startswith("~")) and relates(shellparse.resolve(x, cwd)):
            return True
        if writes and "/" not in x and not x.startswith("~") and not MODE_LIT.match(x) and relates(
                shellparse.resolve(x, cwd)):
            return True
    return any(x.strip("/").lower() == ".claude" for x in lits) and any(GUARD_PARTS.match(x) for x in lits)


def interp_path_args(name, args, code, cwd, vflags=None):
    """Resolved path arguments of an interpreter call: not the inline program
    text (`-c CODE`, awk's program), the `-` stdin marker or the `-m` module,
    which are not paths. With a script file, the script itself is skipped as
    before (running a guard script is fine; handing it to a program is not)."""
    if name in ("awk", "gawk"):
        pos = [a for a in shellparse.positional(args) if a]
        if code and pos and pos[0] == code:
            pos = pos[1:]
    else:
        vflags = INTERP_VALUE_FLAGS.get(name, set())
        pos = [a for a in shellparse.positional(args, takes_value=INLINE_FLAGS | vflags) if a and a != "-"]
        if not code and pos and not (INLINE_FLAGS & set(args)) and "-" not in args:
            pos = pos[1:]  # the script file; with `-` stdin is the program and every word is an argument
    if os.path.basename(name).startswith("ruby"):
        # attached chdir value, alone or clustered (`-C~/.claude/hooks`, `-wC/dir`,
        # `-X/dir`, `-x/dir`; a bare `-x` has no value): additional to the positional set, so it can only add a deny
        for a in args:
            m = re.fullmatch(r"-[A-Za-z0-9]*[CXx](.+)", a) if not a.startswith("--") else None
            if m:
                pos.append(m.group(1))
    return [shellparse.resolve(a, cwd) for a in pos]


INLINE_FLAGS = {"-c", "-e", "-E", "--eval", "-p", "-m"}


def in_place(name, args):
    """sed/perl editing files in place: -i, -i.bak, -Ei, -ni, -pi, --in-place[=SUF]."""
    if name not in INPLACE:
        return False
    for a in args:
        if a == "--in-place" or a.startswith("--in-place="):
            return True
        if not a.startswith("--") and re.fullmatch(r"-[A-Za-z0-9]*i.*", a):
            return True
    return False


def repo_root(d):
    """The work tree root holding `d` (the first ancestor with a .git entry)."""
    d = os.path.realpath(d)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def git_reason(c, cwd):
    """git commands that rewrite the install checkout's hooks."""
    args, here, i = c.argv[1:], cwd, 0
    while i < len(args):
        a = args[i]
        if a == "-C" and i + 1 < len(args):
            here = shellparse.resolve(args[i + 1], here)
            i += 2
            continue
        if a in GIT_VALUE and i + 1 < len(args):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        break
    sub = args[i] if i < len(args) else ""
    rest = args[i + 1 :]
    if sub not in GIT_WRITE or (sub == "stash" and rest[:1] in (["list"], ["show"])):
        return None
    if relates(here):
        return "git " + sub + " in a guard dir"
    root = repo_root(here)
    if root and fold(root) in {fold(os.path.realpath(r)) for r in install_checkouts()}:
        return "git " + sub + " in the install checkout (use a worktree)"
    return None


def archive_dest(c, cwd):
    """Where an archive extraction writes, or None when `c` doesn't extract."""
    name, args = c.name, c.argv[1:]
    if name in ("tar", "bsdtar", "gtar"):
        first = args[0] if args else ""
        extract = (not first.startswith("-") and "x" in first) or any(
            a in ("--extract", "--get") or re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", a) for a in args)
        if not extract:
            return None
        d = shellparse.opt(args, "-C", "--directory", "--cd")
        return shellparse.resolve(d, cwd) if d else cwd
    if name == "unzip":
        if any(a in ("-l", "-t", "-p", "-Z", "-v", "-z") for a in args):
            return None
        d = shellparse.opt(args, "-d")
        return shellparse.resolve(d, cwd) if d else cwd
    if name == "cpio":
        return cwd if any(re.fullmatch(r"-[A-Za-z]*i[A-Za-z]*", a) or a == "--extract" for a in args) else None
    if name == "pax":
        return cwd if any(re.fullmatch(r"-[A-Za-z]*r[A-Za-z]*", a) for a in args) else None
    if name in ("7z", "7za"):
        if not args or args[0] not in ("x", "e"):
            return None
        d = next((a[2:] for a in args if a.startswith("-o")), None)
        return shellparse.resolve(d, cwd) if d else cwd
    return None


# The only variables expanded in a scratch HOME: temp-dir names. Not PWD or
# OLDPWD (a `cd ~` first makes them the live home), nor anything else.
EXPANDABLE = {"TMPDIR", "TMP", "TEMP", "RUNNER_TEMP"}


def _expand_env(v, skip=()):
    """Expand `$TMPDIR`-style variables from this process's environment (see
    EXPANDABLE) unless the command line sets them itself. Anything else stays,
    so it still fails."""
    def one(m):
        n = m.group(1) or m.group(2)
        return os.environ[n] if n in EXPANDABLE and n not in skip and n in os.environ else m.group(0)
    return re.sub(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})", one, v)


def _points_away(v, skip=(), expand=True):
    v = _expand_env(v, skip) if v and expand else v
    if not v or "$" in v or "`" in v or re.fullmatch(r"~(/.*)?", v) or not os.path.isabs(v):
        return False  # a relative path means another place after a cd
    try:
        r = fold(os.path.realpath(os.path.expanduser(v)))
    except (OSError, ValueError):
        return False
    live = (fold(os.path.realpath(HOME)), fold(os.path.realpath(REAL_CLAUDE)))
    return r not in live and not r.startswith(live[1] + os.sep)


def fake_home(c, shell_vars=None):
    """`HOME=/tmp/fh bash install.sh …`: it links into a scratch home, not the
    live one. install.sh uses $CLAUDE_HOME first, then $HOME/.claude, so both
    must point away: HOME set on the call (or earlier in the line), and
    CLAUDE_HOME, wherever it is set (the call, the line, or this environment)."""
    env = dict(shell_vars or {}, **c.assigns)
    expand = not getattr(c, "after_cd", False)  # after cd/pushd a relative value means another place
    if not _points_away(env.get("HOME"), env, expand):
        return False
    ch = env.get("CLAUDE_HOME", os.environ.get("CLAUDE_HOME"))
    return ch is None or _points_away(ch, env, expand)


def install_from_worktree(c):
    """`install.sh --from-worktree` however it is started: `./install.sh`,
    `bash -x install.sh`, `sh -e ./install.sh`, `env bash …`."""
    if "--from-worktree" not in c.argv[1:]:
        return False
    stop = c.argv.index("--from-worktree")
    return any(os.path.basename(a) == "install.sh" for a in c.argv[:stop])


def self_reason(c, cwd, mention):
    """Reason when the simple command `c` writes a protected path, else None.
    `mention`: this command or one feeding it names a guard path."""
    name = c.name
    outs = [t for _fd, t in c.out_targets()]
    for t in outs:
        if t and not t.startswith("&") and relates(shellparse.resolve(t, cwd)):
            return "writes " + t
    if not c.argv:
        return None
    args = c.argv[1:]
    pos = [a for a in shellparse.positional(args) if a]
    paths = [shellparse.resolve(a, cwd) for a in pos]
    unresolved = any("$" in a or "`" in a for a in pos)
    if name == "git":
        return git_reason(c, cwd)
    if install_from_worktree(c) and not fake_home(c, getattr(c, "line_vars", None)):
        return "install.sh --from-worktree (re-points the live hooks at unreviewed code)"
    if name in ARCHIVERS:
        dest = archive_dest(c, cwd)
        if dest and relates(dest, ancestors=True):
            return name + " extracting into a guard dir"
        return None
    if name in LINKERS:
        if any(relates(p, ancestors=True) for p in paths):
            return name + " linking a guard file"
        return None
    writes_all = (name in WRITERS_ALL or in_place(name, args)
                  or (name == "plutil" and PLUTIL_WRITE & set(args))
                  or (name == "defaults" and args[:1] in (["write"], ["delete"], ["import"], ["rename"])))
    if writes_all:
        if any(relates(p, ancestors=True) for p in paths):
            return name + " on a guard file"
        if mention and ("xargs" in c.via or unresolved or not pos):
            return name + " fed a guard path"
        return None
    if name in WRITERS_DEST:
        dest = shellparse.opt(args, "-t", "--target-directory")
        dest = shellparse.resolve(dest, cwd) if dest else (paths[-1] if len(paths) > 1 else None)
        if dest and relates(dest, ancestors=True):
            return name + " onto a guard file"
        if mention and ("xargs" in c.via or unresolved):
            return name + " fed a guard path"
        return None
    if name == "dd":
        for a in args:
            if a.startswith("of=") and relates(shellparse.resolve(a[3:], cwd)):
                return "dd onto a guard file"
        return None
    if name == "find":
        roots = []
        for a in args:
            if a.startswith("-") or a in ("(", "!"):
                break
            roots.append(shellparse.resolve(a, cwd))
        if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf") for a in args):
            if any(relates(r, ancestors=True) for r in roots or [cwd]):
                return "find -delete/-exec over a guard dir"
        return None
    if name in shellparse.INTERPRETERS or name in ("awk", "gawk"):
        code = code_of(c) or ""
        is_py = os.path.basename(name).startswith("python")
        isolated, prog = py_isolation(c) if is_py else (False, None)
        # main's whole-argv scan result is checked as before, but read_only()
        # exempts it only when `-I` is proven and the program is that text
        exempt = is_py and isolated and prog is not None and prog == code
        if code and code_touches_guard(code, cwd, python=exempt, planted=is_py and not isolated):
            return name + " code writing a guard file"
        # additional, independent check: every other word and body on its own
        for cand in code_candidates(c, code):
            if code_touches_guard(cand, cwd, planted=is_py and not isolated):
                return name + " code writing a guard file"
        script_args = interp_path_args(name, args, code, cwd)
        if any(relates(p) for p in script_args):
            return name + " given a guard file to change"
        return None
    if name in READ_OK or name in shellparse.SHELLS:
        return None
    for a in args:  # --out=~/.claude/settings.json
        if a.startswith("-") and "=" in a and relates(shellparse.resolve(a.split("=", 1)[1], cwd)):
            return name + " writing a guard file"
    if any(relates(p) for p in paths):
        return name + " on a guard file"
    return None


# ------------------------------------------------ project settings
# Claude Code merges <repo>/.claude/settings*.json into the user's settings:
# `disableAllHooks`, a `hooks` block or an `env` entry there can switch the
# guards off for every later session in that repo. Repos already ship hooks
# there (synced from a platform repo), so the rule is about changing them.

HOOKY_TEXT = re.compile(r"disableAllHooks|allowManagedHooksOnly|\bhooks\b|AGENT_FRAMEWORK_|CLAUDE_\w*HOOK|CLAUDE_HOME", re.I)
GUARD_ENV = re.compile(r"^(AGENT_FRAMEWORK_\w*|CLAUDE_HOME|CLAUDE_\w*HOOK\w*)$", re.I)


def is_project_settings(path):
    parts = _parts(path)
    return len(parts) >= 2 and parts[-2].lower() == ".claude" and re.fullmatch(
        r"settings[^/]*\.json", parts[-1], re.I) is not None


def settings_change(old_text, new_text, changed_text):
    """Reason when a settings file change touches hooks or the guards' env."""
    try:
        old = json.loads(old_text) if old_text and old_text.strip() else {}
        new = json.loads(new_text)
    except ValueError:
        return "settings edit mentioning hooks" if HOOKY_TEXT.search(changed_text or "") else None
    if not isinstance(new, dict):
        return None
    old = old if isinstance(old, dict) else {}
    if "disableAllHooks" in new or "allowManagedHooksOnly" in new:
        return "sets disableAllHooks"
    if new.get("hooks") != old.get("hooks"):
        return "changes the hooks block"
    oenv = old.get("env") if isinstance(old.get("env"), dict) else {}
    nenv = new.get("env") if isinstance(new.get("env"), dict) else {}
    for k in set(oenv) | set(nenv):
        if GUARD_ENV.match(str(k)) and oenv.get(k) != nenv.get(k):
            return "sets " + str(k)
    return None


def _read(path, limit=1_000_000):
    try:
        with open(path, errors="ignore") as f:
            return f.read(limit)
    except OSError:
        return ""


def project_settings_file(tool, inp, path):
    """Reason when a file tool changes hooks in a project's .claude/settings*.json."""
    old = _read(path)
    if tool == "Write":
        new = str(inp.get("content") or "")
        changed = new
    elif tool == "Edit":
        a, b = str(inp.get("old_string") or ""), str(inp.get("new_string") or "")
        new = old.replace(a, b) if inp.get("replace_all") else old.replace(a, b, 1)
        changed = b
    elif tool == "MultiEdit":
        new, changed = old, ""
        for e in inp.get("edits") or []:
            if isinstance(e, dict):
                a, b = str(e.get("old_string") or ""), str(e.get("new_string") or "")
                new = new.replace(a, b) if e.get("replace_all") else new.replace(a, b, 1)
                changed += b + "\n"
    else:
        new = changed = json.dumps(inp)
    r = settings_change(old, new, changed)
    return (tool + " of " + path + ": " + r) if r else None


def project_settings_bash(c, cwd, raw, upstream=()):
    """Reason when `c` writes a project .claude/settings*.json and the command
    mentions hooks or the guards' env, or a file it copies, moves or reads in
    (`mv /tmp/s.json …`, `cat /tmp/s.json > …`, `jq . /tmp/s.json > …`)
    would add disableAllHooks or change hooks."""
    redirected = [shellparse.resolve(t, cwd) for _fd, t in c.out_targets() if t and not t.startswith("&")]
    targets = list(redirected)
    args = c.argv[1:]
    pos = [shellparse.resolve(a, cwd) for a in shellparse.positional(args) if a]
    sources = []
    if c.name in WRITERS_ALL or in_place(c.name, args) or c.name == "plutil" or c.name in LINKERS:
        targets += pos
    if c.name in ("mv", "tee"):
        sources = pos[:-1] if c.name == "mv" else []
    if c.name in WRITERS_DEST and len(pos) > 1:
        targets.append(pos[-1])
        sources = pos[:-1]
    if c.name == "tee" or any(is_project_settings(t) for t in redirected):
        # what flows into the file: this command's file arguments, `<` files,
        # and the files the commands piping into it read
        sources += [p for p in pos if p not in targets]
        sources += [shellparse.resolve(t, cwd) for op, _fd, t in c.redirects if op == "<"]
        for u in upstream:
            sources += [shellparse.resolve(a, cwd) for a in shellparse.positional(u.argv[1:]) if a]
    if c.name == "dd":
        targets += [shellparse.resolve(a[3:], cwd) for a in args if a.startswith("of=")]
    unproven_python = False
    if c.name in shellparse.INTERPRETERS:
        code = code_of(c) or ""
        is_py = os.path.basename(c.name).startswith("python")
        texts = [t for t in [code] + code_candidates(c, code) if t]
        if is_py:
            # one notion of "writes": python that is not proven read-only under
            # `-I` (pysafe.read_only on the program, each text on its own)
            isolated, prog = py_isolation(c)
            progs = [t for t in dict.fromkeys([code, prog, c.heredoc(), c.herestring()]) if t]
            if _pysafe is None:
                writes = any(WRITE_CODE.search(t) for t in texts)
            else:
                writes = not isolated or any(not _pysafe.read_only(t) for t in progs)
            unproven_python = writes and _pysafe is not None
        else:
            writes = any(WRITE_CODE.search(t) for t in texts)
        if writes:
            targets += interp_path_args(c.name, args, code, cwd)
            for t in texts:
                for lit in re.findall(r"['\"]([^'\"\s]*\.claude/settings[^'\"/\s]*\.json)['\"]", t):
                    targets.append(shellparse.resolve(lit, cwd))
    hits = [t for t in targets if is_project_settings(t) and not relates(t)]
    if not hits:
        return None
    if unproven_python:
        return ("python code touching " + hits[0] + " is not provably read-only "
                "(use `python3 -I` with read-only code)")
    if HOOKY_TEXT.search(raw):
        return "writes " + hits[0] + " with hooks or guard env in it"
    old = _read(hits[0])
    for src in sources:
        if not os.path.isfile(src) or is_project_settings(src) and fold(src) == fold(hits[0]):
            continue
        text = _read(src, 1_000_000)
        if re.search(r"disableAllHooks|allowManagedHooksOnly", text):
            return "writes " + hits[0] + " from " + os.path.basename(src) + ", which sets disableAllHooks"
        try:
            json.loads(text)
        except ValueError:
            continue
        r = settings_change(old, text, text)
        if r:
            return "writes " + hits[0] + " from " + os.path.basename(src) + ", which " + r
    return None


def self_reason_file(tool, inp, cwd):
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
    if not path:
        return None
    p = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(str(path))))
    if relates(p):
        return tool + " of " + str(path)
    if is_project_settings(p):
        return project_settings_file(tool, inp, p)
    return None


COARSE_SELF = re.compile(
    r"\b(rm|mv|cp|ln|tee|truncate|chmod|install|rsync|ditto|tar|unzip|find|dd|unlink|shred|plutil)\b"
    r"|\b(sed|perl)\s+-[A-Za-z]*i|--in-place|>",
    re.I,
)


# ---------------------------------------------------------------- secrets


def jq_filter(argv):
    i, args = 1, argv
    while i < len(args):
        a = args[i]
        if a in ("-f", "--from-file"):
            return None
        if a in JQ_VALUE_OPTS:
            i += 1 + JQ_VALUE_OPTS[a]
            continue
        if a.startswith("-") and len(a) > 1:
            i += 1
            continue
        return a
    return "."


def jq_safe(c):
    """A filter made only of key/length/type forms: `keys`, `.data|keys`,
    `length`, `keys, (.a // {} | keys)`. Anything that can emit a value is not."""
    f = jq_filter(c.argv)
    if f is None:
        return False
    f = re.sub(r"\s+", "", f)
    parts = re.split(r",(?![^(]*\))", f)
    for part in parts:
        part = re.sub(r"^\((.*)\)$", r"\1", part)
        part = re.sub(r"//(\{\}|\[\])", "", part)
        part = re.sub(r"^\((.*)\)\|", r"\1|", part)
        if not JQ_SAFE.match(part):
            return False
    return True


def sed_unsafe(script):
    if re.search(r"(?:^|[;\n{}])\s*(?:\d+|\$|/[^/]*/)?\s*[ewWrR](?:\s|$)", script):
        return True
    for m in re.finditer(r"s(.)(?:\\.|(?!\1).)*\1(?:\\.|(?!\1).)*\1([A-Za-z0-9]*)", script):
        if set(m.group(2)) & set("ewW"):
            return True
    return False


SED_PRINTS = re.compile(r"(?:^|[;\n{}])\s*(?:\d+|\$|/[^/]*/)?(?:,(?:\d+|\$|/[^/]*/))?\s*!?\s*[pPl=](?:\s|;|}|$)")


def sed_in_place_quiet(c):
    """`sed -i` whose script has no p/P/l/= command, no s///p flag and no
    w/e/r: everything it writes goes back into the file."""
    if c.name not in ("sed", "gsed") or not in_place(c.name, c.argv[1:]):
        return False
    args, scripts, files, i = c.argv[1:], [], [], 0
    while i < len(args):
        a = args[i]
        if a in ("-e", "--expression") and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
        elif a in ("-f", "--file"):
            return False  # script from a file: can't see it
        elif a == "-i" and i + 1 < len(args) and args[i + 1] == "":
            i += 1  # BSD `-i ''`
        elif not a.startswith("-") or a == "-":
            files.append(a)
        i += 1
    if not scripts:
        if not files:
            return False
        scripts, files = files[:1], files[1:]
    if not files:
        return False  # no file: it filters stdin to stdout
    for sc in scripts:
        if sed_unsafe(sc) or SED_PRINTS.search(sc):
            return False
        for m in re.finditer(r"s(.)(?:\\.|(?!\1).)*\1(?:\\.|(?!\1).)*\1([A-Za-z0-9]*)", sc):
            if "p" in m.group(2):
                return False
    return True


def awk_unsafe(prog):
    return bool(re.search(r"\bsystem\s*\(|\bgetline\b|(?<!\|)\|(?!\|)", prog or ""))


NAMES_SED = re.compile(r"s/=\.\*/[^\\&/\n;]*/?")  # s/=.*/=…/ and s/=.*//: no backreference, no flags
NAMES_AWK = re.compile(r"\s*\{\s*print\s+\$1\s*\}\s*")


# `.env`, `.env.<stage>` (letters only, never a key/cert/json suffix), `.env.<stage>.local`, `*.env`
DOTENV = re.compile(
    r"\.env(\.(?!(?:pem|key|crt|cer|cert|der|p12|pfx|json|jks|p8|asc|gpg)(?:\.|$))[a-z]+(\.local)?)?|[^/]+\.env",
    re.I)
_EVAL_CWD = "/"
_EVAL_COMMAND = ""  # the line being judged (exec_value_ok looks for loops in it)
_OUTER_LINE_OK = None  # memo for outer_line_ok(_EVAL_COMMAND) during evaluate()


def dotenv_file(f):
    """A dotenv file by name, and (after symlinks) by the name of its target."""
    if not DOTENV.fullmatch(os.path.basename(f)):
        return False
    try:
        real = os.path.realpath(shellparse.resolve(f, _EVAL_CWD))
    except (OSError, ValueError):
        return False
    return DOTENV.fullmatch(os.path.basename(real)) is not None


def names_only_files(p):
    """None unless `p` is one of the exact key-only filters: `sed 's/=.*/=x/'`
    (or `s/=.*//`), `cut -d= -f1`, `awk -F= '{print $1}'`. Then the file
    arguments (maybe none). No other flag, no extra awk assignment (`FS=' '`),
    no backreference, no `e`/`w`. It only prints the key of KEY=value lines;
    callers decide whether the *source* is a dotenv file."""
    args = p.argv[1:]
    if p.name in ("sed", "gsed"):
        pos = []
        for a in args:
            if a.startswith("-") and len(a) > 1:
                return None  # -n, -i, -e, -f, -s, -E...: not the plain filter
            pos.append(a)
        return pos[1:] if pos and NAMES_SED.fullmatch(pos[0]) else None
    if p.name == "cut":
        delim, field, files, i, nd, nf = None, None, [], 0, 0, 0
        while i < len(args):
            a = args[i]
            nxt = args[i + 1] if i + 1 < len(args) else None
            if a == "-d" and nxt is not None:
                delim, i, nd = nxt, i + 2, nd + 1
            elif a.startswith("-d") and len(a) > 2:
                delim, i, nd = a[2:], i + 1, nd + 1
            elif a.startswith("--delimiter="):
                delim, i, nd = a.split("=", 1)[1], i + 1, nd + 1
            elif a == "-f" and nxt is not None:
                field, i, nf = nxt, i + 2, nf + 1
            elif a.startswith("-f") and len(a) > 2:
                field, i, nf = a[2:], i + 1, nf + 1
            elif a.startswith("--fields="):
                field, i, nf = a.split("=", 1)[1], i + 1, nf + 1
            elif a.startswith("-") and len(a) > 1:
                return None  # -s, --complement, -b, -c...
            else:
                files.append(a)
                i += 1
        # BSD cut merges repeated -f lists (`-f2 -f1` prints the values): exactly one of each
        return files if (delim, field, nd, nf) == ("=", "1", 1, 1) else None
    if p.name in ("awk", "gawk"):
        sep, pos, i = None, [], 0
        while i < len(args):
            a = args[i]
            if a == "-F" and i + 1 < len(args):
                sep, i = args[i + 1], i + 2
            elif a.startswith("-F") and len(a) > 2:
                sep, i = a[2:], i + 1
            elif a.startswith("-") and len(a) > 1:
                return None  # -f prog.awk, -v var=...
            else:
                pos.append(a)
                i += 1
        if sep != "=" or not pos or not NAMES_AWK.fullmatch(pos[0]):
            return None
        return None if any("=" in a for a in pos[1:]) else pos[1:]  # FS=' ' / RS=... assignments
    return None


def names_only_stdout_ok(p):
    return not any(op in (">", ">>", ">|", "&>", "&>>") and TTY.match(t) for op, _fd, t in p.redirects)


def dotenv_names_only(c):
    """`cut -d= -f1 .env.local`, `awk -F= '{print $1}' .env`, `cut -d= -f1 < .env`:
    the filter itself reads only dotenv files."""
    files = names_only_files(c)
    if files is None or not names_only_stdout_ok(c):
        return False
    srcs = list(files) + [t for op, _fd, t in c.redirects if op in ("<", "<>")]
    return bool(srcs) and all(dotenv_file(f) for f in srcs)


def dotenv_pipe_source(c):
    """`cat .env.local | <names-only filter>`: `c` is a plain `cat` of dotenv
    files only and the filter is its immediate consumer."""
    if c.name != "cat" or c.redirects or not c.pipe_next:
        return False
    files = [a for a in c.argv[1:] if not a.startswith("-") or a == "-"]
    return (bool(files) and all(dotenv_file(f) for f in files) and names_only_files(c.pipe_next[0]) == []
            and names_only_stdout_ok(c.pipe_next[0]))


def is_sink(p):
    """A consumer that never echoes what it reads."""
    if p.name == "md5" and any(re.fullmatch(r"-[a-z]*[ps][a-z]*", a) for a in p.argv[1:]):
        return False  # md5 -p echoes stdin, -s echoes its string
    if p.name in HASHERS:
        return True
    if any(a in STDIN_SECRET_FLAGS or a.startswith("--password-stdin=") for a in p.argv[1:]):
        return True  # docker/podman/helm registry login, gh auth login --with-token
    if p.name == "jq":
        return jq_safe(p)
    if p.name in ("grep", "egrep", "fgrep", "rg") and grep_quiet(p.argv[1:]):
        return True  # -c, -l, -q, and clusters such as -ci
    if p.name == "gh" and gh_sub(p.argv)[:2] == ["secret", "set"] and not shellparse.opt(p.argv[1:], "-b", "--body") and not any(
            a.startswith(("--body=", "-b")) for a in p.argv[1:]):
        return True  # `gh auth token | gh secret set X` reads stdin and stores it
    if p.name == "kubectl":
        verb, rest = kubectl_verb(p.argv[1:])
        stdin = "-" in p.argv or (verb == "create" and rest[:1] in (["secret"], ["secrets"]) and any(
            a.endswith("=/dev/stdin") or a == "--from-file=/dev/stdin" for a in p.argv))
        if verb in ("apply", "create", "replace") and stdin and not shellparse.opt(p.argv[1:], "-o", "--output"):
            return True
    return False


def is_filter(p):
    if p.name in ("sed", "gsed"):
        return not any(sed_unsafe(a) for a in p.argv[1:] if not a.startswith("-"))
    if p.name in ("awk", "gawk"):
        return not awk_unsafe(code_of(p))
    return p.name in FILTERS


def contained(c):
    """True when stdout of `c` cannot reach the agent: a file, /dev/null,
    a variable, a counter, a hash or a pure key/length jq. A `tee` to the
    terminal (/dev/stdout, /dev/stderr, /dev/tty) always prints."""
    if any(p.name == "tee" and any(TTY.match(a) for a in p.argv[1:]) for p in [c] + c.pipe_next):
        return False
    if (c.captured == "assign" and assign_contained(c)) or c.stdout_to():
        return True  # the whole pipeline inside `X=$(…)` ends in the variable
    if c.captured == "arg" and c.parent is not None and arg_consumer(c.parent, c):
        return True  # `curl -H "Bearer $(gcloud auth print-access-token)"`
    if dotenv_pipe_source(c):
        return True  # keys of a dotenv file; the filter is the immediate consumer
    for p in c.pipe_next:
        if is_sink(p) or p.stdout_to():
            return True
        if not is_filter(p):
            return False
    return False  # the terminal, or an argument of another command


def assign_contained(c):
    """`X=$(…)` / `X=$(…) cmd` / `export X=$(…)` end in a variable. A
    `NAME=$(…)` *argument* of another command (`awk -v t="$(…)"`, `make
    T=$(…)`, `docker run -e T=$(…)`) is text for that command: the
    argument allow-list decides."""
    p = c.parent
    if p is None or not p.argv or p.name in ASSIGNERS:
        return True
    in_args = any(re.match(r"[A-Za-z_]\w*=", a) and ("$(" in a or "`" in a) for a in p.argv[1:])
    if not in_args:
        return True
    return arg_consumer(p)


HTTP_CLIENTS = {"curl", "wget", "http", "https", "xh", "xhs"}
REGISTRY_LOGIN = {"docker", "podman", "nerdctl", "buildah", "skopeo", "crane", "oras", "helm"}


def arg_consumer(parent, child=None):
    """True when a command given a secret as an argument (`$(…)`) uses it
    without printing or publishing it. An allow-list: HTTP clients without a
    verbose/debug flag, DB clients, `gh api` (not --verbose), registry logins,
    `export`/`declare` and `test`. Everything else that gets the secret as text
    prints or publishes it: echo, PR/issue bodies (`gh pr comment --body`),
    `git commit -m`, envsubst, `kubectl … -o yaml`."""
    name, args = parent.name, parent.argv[1:]
    if name in ASSIGNERS:
        return len(parent.argv) > 1 and not (name != "export" and any(
            a.startswith("-") and "p" in a for a in args))
    if prints_vars(parent):
        # `curl -H @<(printf 'k: %s' "$(cat key)")`: the printer's output is
        # itself an argument of a consumer
        return parent.captured == "arg" and parent.parent is not None and arg_consumer(parent.parent)
    if name in HTTP_CLIENTS or name in DB_CLIENTS or name in ("test", "[", "[["):
        return True  # verbose clients are printers (prints_vars, above)
    if name == "gh":
        # gh brings its own auth: the only place a secret belongs is a header
        # for another API. A secret in -f/-F/--field/--raw-field is posted.
        return gh_sub(parent.argv)[:1] == ["api"] and subs_in_slots(args, GH_HEADER_SLOT, child)
    if name in REGISTRY_LOGIN:
        pos = shellparse.positional(args, {"-u", "--username", "-p", "--password"})
        if "login" in pos[:3]:
            return True
        return container_env_only(args)
    return credential_slot(name, args)


GH_HEADER_SLOT = ({"-H", "--header"}, re.compile(r"(--header=|-H)\S"))
CRED_URL = re.compile(r"^[A-Za-z][\w+.-]*://[^/@\s]*(\$\(|`)[^@]*@")
GIT_URL_SUBS = {"fetch", "push", "pull", "ls-remote", "submodule"}  # clone and remote set-url|add persist the URL: stores_secret
NPM_AUTH_KEY = re.compile(r"_auth(Token)?\b|_password\b|:_auth", re.I)


def sub_indices(args):
    return [i for i, a in enumerate(args) if "$(" in a or "`" in a]


def subs_in_slots(args, slot, child=None):
    """True when every `$(…)` argument (or, given the inner command `child`,
    every argument holding it) is the value of one of slot's options."""
    opts, joined = slot
    subs = sub_indices(args)
    if child is not None and child.text:
        mine = [i for i in subs if child.text in args[i]]
        subs = mine or subs
    if not subs:
        return False
    for i in subs:
        if joined.match(args[i]) or (i > 0 and args[i - 1] in opts):
            continue
        return False
    return True


def credential_slot(name, args):
    """A secret handed to a credential option that stores or sends it and
    prints nothing: a token in a git remote URL, `kubectl --token`,
    `argocd login --auth-token`, `npm config set …:_authToken`."""
    subs = sub_indices(args)
    if not subs:
        return False
    if name == "git":
        pos = shellparse.positional(args, {"-C", "-c"})
        if not (pos[:1] and pos[0] in GIT_URL_SUBS) or pos[:2] == ["submodule", "add"]:
            return False
        return all(CRED_URL.match(args[i]) for i in subs)
    if name in ("kubectl", "oc"):
        return kubectl_verbosity(args) < 6 and subs_in_slots(args, ({"--token"}, re.compile(r"--token=\S")))
    if name == "argocd" and "login" in args:
        return subs_in_slots(args, ({"--auth-token", "--password"}, re.compile(r"--(auth-token|password)=\S")))
    if name in ("npm", "pnpm", "yarn") and args[:2] == ["config", "set"]:
        return any(NPM_AUTH_KEY.search(a.split("=", 1)[0]) for a in args[2:])
    return False


STORE_OPTS = {
    "terraform": ({"-var", "--var"}, re.compile(r"--?var=")),
    "tofu": ({"-var", "--var"}, re.compile(r"--?var=")),
    "terragrunt": ({"-var", "--var"}, re.compile(r"--?var=")),
    "docker": ({"--build-arg"}, re.compile(r"--build-arg=")),
    "podman": ({"--build-arg"}, re.compile(r"--build-arg=")),
    "buildah": ({"--build-arg"}, re.compile(r"--build-arg=")),
    "nerdctl": ({"--build-arg"}, re.compile(r"--build-arg=")),
}
STORE_HINT = (
    "Never tier: this would store the secret in state or image layers (or .git/config, for a git URL). Use a file "
    "(-var-file, `docker build --secret`), an env var (`TF_VAR_name=$(…) terraform …`) or, for git, "
    "`GH_TOKEN=$(gh auth token) gh repo clone` / `git -c credential.helper='!gh auth git-credential'`."
)


URL_USERINFO = re.compile(r"^[A-Za-z][\w+.-]*://([^/@\s]*)@")
GIT_PERSISTING = (["clone"], ["remote", "set-url"], ["remote", "add"], ["submodule", "add"])


def git_url_store(c, tainted, values):
    """`git clone|submodule add|remote set-url|add <url with a secret>`: the
    URL is saved in .git/config. The secret is a `$(…)`, a secret-named
    variable or one that held a secret earlier. Returns a description or None."""
    if c.name != "git":
        return None
    pos = shellparse.positional(c.argv[1:], {"-C", "-c"})
    sub = next((g for g in GIT_PERSISTING if pos[:len(g)] == g), None)
    if sub is None:
        return None
    for a in c.argv[1:]:
        m = URL_USERINFO.match(a)
        names = re.findall(r"\$\{?([A-Za-z_]\w*)", m.group(1)) if m else []
        expanded = m and any(v and v in a for v in values)
        if CRED_URL.match(a) or expanded or any(SECRET_VAR.search(n) or n in tainted for n in names):
            return "git " + " ".join(sub) + " (the URL lands in .git/config)"
    return None


def stores_secret(c):
    """`terraform -var t=$(…)`, `docker build --build-arg T=$(…)`: the value is
    not printed, but it lands in plan/state files or the image history."""
    p = c.parent
    if c.captured in ("arg", "assign") and p is not None and p.name == "git":
        return git_url_store(p, (), ())
    if c.captured not in ("arg", "assign") or p is None or not p.argv or p.name not in STORE_OPTS:
        return None
    if subs_in_slots(p.argv[1:], STORE_OPTS[p.name]):
        return p.name + (" -var" if p.name not in ("docker", "podman", "buildah", "nerdctl") else " --build-arg")
    return None


def env_bare(tokens):
    """True when what follows `env` is options and assignments only (no
    command), so it prints the environment. `-u NAME` takes a value."""
    j = 0
    while j < len(tokens):
        t = tokens[j]
        if t in ("-u", "--unset", "-C", "--chdir"):
            j += 2
        elif re.fullmatch(r"-\S+|\w+=\S*", t):
            j += 1
        else:
            return False
    return True


def container_env_only(args):
    """`docker run|create|exec -e T="$(…)" img …`: every substitution sits in
    an -e/--env value, so it lands in the container's environment, not on
    stdout (`docker run img echo "$(…)"` is still a print)."""
    if not any(a in ("run", "create", "exec") for a in args[:3]):
        return False
    subs = [i for i, a in enumerate(args) if "$(" in a or "`" in a]
    if not subs:
        return False
    names = []
    for i in subs:
        a = args[i]
        m = re.match(r"(?:--env=|-e)([A-Za-z_]\w*)=", a) or (
            i > 0 and args[i - 1] in ("-e", "--env") and re.match(r"([A-Za-z_]\w*)=", a))
        if not m:
            return False
        names.append(m.group(1))
    # the container command must not print it: `… alpine env`, `sh -c 'echo $T'`
    rest = [a for i, a in enumerate(args) if i not in subs]
    for i, a in enumerate(rest):
        if re.fullmatch(r"(?:\S*/)?env", a):  # `env`, `/usr/bin/env`: a dump only with no command after it
            if env_bare(rest[i + 1:]):
                return False
        elif CONTAINER_PRINTER.search(a):
            return False
        if CONTAINER_ECHO.search(a) and any(re.search(r"\$\{?" + re.escape(n) + r"\b", a) for n in names):
            return False
    return True


# A container command that dumps its environment: `printenv`, a bare `env`
# (not `env node app.js`), a bare `set` or `set -x` (not `set -e`, not
# `npm config set k v`).
_END = r"\s*(?:$|[;&|)])"
_SETOPT = r"(?:\s+(?:-o\s+\w+|[-+]\w+))"
_ENVOPT = r"(?:\s+(?:(?:-u|--unset|-C|--chdir)(?:\s+|=)\S+|-\S+|\w+=\S*))"
CONTAINER_PRINTER = re.compile(
    r"(?:^|[\s;&|(/])(?:printenv\b"
    r"|env" + _ENVOPT + "*" + _END +
    r"|set" + _END +
    r"|set" + _SETOPT + r"*?\s+(?:-[A-Za-z]*x[A-Za-z]*|-o\s+xtrace)" + _SETOPT + "*" + _END + ")")
# A word that writes its arguments out: only then does `$NAME` print.
CONTAINER_ECHO = re.compile(
    r"\b(?:echo|printf|cat|tee|print|base64|xxd|od|head|tail|awk|sed|perl|python3?|ruby|node|curl|wget|nc|logger|cut)\b")


def written_files(c, cwd):
    out = []
    dest = c.stdout_to()
    if dest and dest != "/dev/null":
        out.append(shellparse.resolve(dest, cwd))
    for p in c.pipe_next:
        if p.name == "tee":
            out += [shellparse.resolve(a, cwd) for a in shellparse.positional(p.argv[1:])]
        d = p.stdout_to()
        if d and d != "/dev/null":
            out.append(shellparse.resolve(d, cwd))
    return out


def kubectl_parse(args):
    """([(flag, value or None)], [positional]) the way kubectl reads them: `-Ao
    yaml` is `-A -o yaml`, the value of a flag is never a flag, and nothing
    after `--` is one."""
    flags, pos, i = [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            pos.extend(args[i:])
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if not eq:
                value = None
        elif a.startswith("-") and len(a) > 1:
            j = 1  # in a group only the last short flag may take a value
            while "-" + a[j] not in KUBECTL_VALUE_OPTS and a[j + 1 : j + 2] not in ("", "="):
                flags.append(("-" + a[j], None))
                j += 1
            name, value = "-" + a[j], a[j + 1 :] or None
            if value and value.startswith("="):
                value = value[1:]
        else:
            pos.append(a)
            continue
        if value is None and name in KUBECTL_VALUE_OPTS:
            value = args[i] if i < len(args) else ""
            i += 1
        flags.append((name, value))
    return flags, pos


def kubectl_values(args, *names):
    return [v for f, v in kubectl_parse(args)[0] if f in names]


def kubectl_verb(args):
    pos = kubectl_parse(args)[1]
    for i, p in enumerate(pos):
        if p in KUBECTL_VERBS:
            return p, pos[i + 1 :]
    return "", []


def metadata_only(fmt):
    kind, _, expr = fmt.partition("=")
    kind = kind.lower()
    if kind in ("", "name", "wide"):
        return True
    if kind == "custom-columns":
        cols = [col.split(":", 1)[1] if ":" in col else "" for col in expr.split(",")]
        return bool(cols) and all(META_PATH.match(col.strip()) for col in cols)
    if kind in ("jsonpath", "jsonpath-as-json"):
        if ".." in expr or not expr:
            return False
        for inner in re.findall(r"\{([^{}]*)\}", expr):
            s = inner.strip()
            if s == "end" or JSONPATH_TEXT.fullmatch(s):
                continue
            if s.startswith("range "):
                s = s[6:].strip()
                if re.fullmatch(r"\$?\.items(" + LIST_INDEX + r")?", s):
                    continue
            if not META_PATH.match(s):
                return False
        return True
    return False


def output_format(args):
    """The value of `-o`, "" without one, or None when more than one flag
    chooses the format. `--template` prints even without `-o`."""
    outs = kubectl_values(args, "-o", "--output")
    if len(outs) > 1 or kubectl_values(args, "--template"):
        return None
    return outs[0] if outs else ""


def missing_key_fails(args):
    """With this flag off a missing key is an error, and the error prints the object."""
    return any((v or "true").lower() not in ("true", "t", "1")
               for v in kubectl_values(args, "--allow-missing-template-keys"))


def whoami_safe(args):
    """True when stdout of `kubectl auth whoami` holds only the user name, UID or
    groups, or its help. The default table, json and yaml also print the `extra`
    fields, which hold identity assertions on GKE."""
    if kubectl_values(args, "-h", "--help") or kubectl_parse(args)[1][:1] == ["help"]:
        return True
    if missing_key_fails(args):
        return False
    kind, _, expr = (output_format(args) or "").partition("=")
    if kind.lower() == "name":
        return True
    if kind.lower() not in ("jsonpath", "jsonpath-as-json"):
        return False
    in_groups, seen = False, False
    for s in re.findall(r"\{([^{}]*)\}", expr):
        s = s.strip()
        if re.fullmatch(r"range \s*\$?\.status\.userInfo\.groups\[\*\]", s):
            in_groups = True
        elif s == "end":
            in_groups = False
        elif not (JSONPATH_TEXT.fullmatch(s) or WHOAMI_PATH.fullmatch(s) or (in_groups and s in ("@", "."))):
            return False
        seen = True
    return seen


def is_secret_resource(word):
    return any(
        re.fullmatch(r"secrets?(\.v1)?\.?", item.split("/")[0])
        for item in word.lower().split(",")
    )


def env_dump(x):
    """A command inside a pod that prints the whole environment."""
    name, args = x.name, x.argv[1:]
    if name == "printenv":
        return True
    if name == "env" and all(a.startswith("-") for a in args):
        return True
    if name == "set" and not args:
        return True
    if name == "export" and all(a == "-p" for a in args):
        return True
    if name in ("declare", "typeset") and args and all(a.startswith("-") for a in args) and re.search(r"[px]", "".join(args)):
        return True
    if any(a.endswith("/environ") for a in args):
        return True
    if name in shellparse.INTERPRETERS:
        code = code_of(x)
        if code and ENV_CODE.search(code):
            return True
        # additional check: every other word on its own (`python3 -E -c CODE`,
        # `node --print=CODE`, `perl -pe CODE`), never joined with `code`
        if any(ENV_CODE.search(t) for t in code_candidates(x, code, heredocs=False)):
            return True
    return False


POD_SECRET_PATH = re.compile(r"^/(var/)?run/secrets(/|$)|^/etc/secrets?(/|$)")
MULTICALL = {"busybox", "toybox"}


def exec_leak(remote):
    """True when a kubectl exec remote command prints the environment or a
    mounted secret to kubectl's stdout (in-pod files and counters don't count)."""
    while remote and os.path.basename(remote[0]) in MULTICALL:
        remote = remote[1:]  # `busybox env` is `env`
    if not remote:
        return False
    try:
        cmds = shellparse.all_commands(" ".join(shlex.quote(a) for a in remote))
    except ValueError:  # unparsable remote command: fail closed
        return True
    files = set()
    for x in cmds:
        if x.argv and x.name in MULTICALL and len(x.argv) > 1:
            x.argv = x.argv[1:]
        if x.name in FILE_READERS and not contained(x) and any(
                POD_SECRET_PATH.search(a) or (SECRET_FILE.search(a) and not SECRET_FILE_SAFE.search(a))
                for a in shellparse.positional(x.argv[1:])):
            return True
        if env_dump(x):
            if not contained(x):
                return True
            files.update(written_files(x, "/"))
        elif files and x.name in FILE_READERS and any(shellparse.resolve(a, "/") in files for a in x.argv[1:]):
            if not contained(x):
                return True
    return False


# ------------------------------------------------- read-only `kubectl exec` route
#
# `exec_read_only(c)` is an allow-list proof, not a filter: it returns a short
# label only when the kubectl call and every in-pod command match a known
# read-only form, and None on any doubt (parse error, unknown tool or flag,
# variable, substitution, redirect, stdin). None keeps the `prod-exec` finding.

EXEC_KUBE_VALUE = {"-n", "--namespace", "-c", "--container", "--context", "--request-timeout",
                   "--pod-running-timeout"}
EXEC_PLAIN = re.compile(r"^[\w./-]+$")
EXEC_VAR = re.compile(r"^\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})$")   # $P, ${P}: no operators
_CONN_NAME = r"(?:POSTGRES|PG|MYSQL|MARIADB|DB)_?(?:USER|DB|DATABASE|HOST|NAME)"
CONN_VAR = re.compile(r"^\$(?:%s|\{%s(?::-[\w.-]*)?\})$" % (_CONN_NAME, _CONN_NAME))   # $PGUSER, ${POSTGRES_DB:-app}
CONN_VAR_DEFAULT = re.compile(r"^\$\{%s(?::-([\w.-]+))?\}$" % _CONN_NAME)   # default in ${DB:-app}
CONN_PLAIN = re.compile(r"^[\w.:-]+$")   # a leading `-` is rejected separately in judge_db
INPUT_REDIRECTS = {"<", "<<", "<<-", "<<<", "<&", "<>"}
POD_BIN = re.compile(r"^/(?:usr/)?(?:local/)?s?bin/([\w.-]+)$")


def opt_parse(args, noval="", val="", nolong=(), vallong=(), digits=False):
    """(opts, positionals) of an allow-listed option set, else None. `opts` is
    [(name, value|None)]. Short flags may be clustered (`-At`, `-qO-`); a bare `-`
    is a positional; `--` and any option not listed fail closed."""
    opts, pos, i = [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return None
        if a.startswith("--"):
            name, eq, v = a.partition("=")
            if name in nolong and not eq:
                opts.append((name, None))
            elif name in vallong:
                if not eq:
                    if i >= len(args):
                        return None
                    v = args[i]
                    i += 1
                opts.append((name, v))
            else:
                return None
        elif a.startswith("-") and len(a) > 1:
            if digits and re.fullmatch(r"-\d+", a):
                opts.append(("-n", a[1:]))
                continue
            for k, ch in enumerate(a[1:], 1):
                if ch in val:
                    v = a[k + 1:]
                    if not v:
                        if i >= len(args):
                            return None
                        v = args[i]
                        i += 1
                    opts.append(("-" + ch, v))
                    break
                if ch not in noval:
                    return None
                opts.append(("-" + ch, None))
        else:
            pos.append(a)
    return opts, pos


EXEC_SPECIAL_VARS = {"_", "PWD", "OLDPWD", "REPLY", "IFS", "PIPESTATUS", "RANDOM", "LINENO", "SECONDS"}
EXEC_BINDERS = re.compile(
    r"\b(?:mapfile|readarray|source|eval|declare|typeset|let|getopts|read)\b|printf\s+-v|(?:^|[\s;&|(])\.\s")


def exec_value_ok(v, c, shell_vars):
    """A kubectl option or target value: plain text, or a lone variable. The line
    gate (`outer_line_ok`) already allows only literal assignments of the safe
    charset, so a variable nobody assigns here comes from the caller's environment
    and no command on the line can rebind or split it."""
    if EXEC_PLAIN.match(v):
        return True
    if not EXEC_VAR.match(v):
        return False
    name = re.match(r"\$\{?(\w+)", v).group(1)
    if name in EXEC_SPECIAL_VARS or name.startswith("BASH"):
        return False
    if name in shell_vars or name in c.assigns:
        return False  # shellparse expands what it can resolve; what is left is unresolved
    # Env-sourced variables: reject when the line can bind or split them (same as main).
    return not (EXEC_BINDERS.search(_EVAL_COMMAND) or re.search(
        r"\bfor\s+%s\b|\bselect\s+%s\b" % ((re.escape(name),) * 2), _EVAL_COMMAND))


def exec_kube_shape(c, shell_vars):
    """The in-pod argv when `c` is `kubectl [opts] exec [opts] <target> -- <remote…>`
    with only the allowed options, nothing piped or redirected into it, else None."""
    if c.name != "kubectl" or c.piped_in or "xargs" in c.via:
        return None
    if any(op in INPUT_REDIRECTS for op, _fd, _t in c.redirects):
        return None
    args = c.argv[1:]
    if "--" not in args:
        return None
    k = args.index("--")
    head, remote = args[:k], args[k + 1:]
    pos, i = [], 0
    while i < len(head):
        a = head[i]
        i += 1
        if a in ("-t", "--tty"):
            continue  # -i/--stdin and any cluster holding `i` fall through to None
        if a.startswith("--"):
            name, eq, v = a.partition("=")
            if name not in EXEC_KUBE_VALUE:
                return None
        elif a.startswith("-") and len(a) > 1 and a[1] in "nc":
            name, v = "-" + a[1], a[2:]
            eq = "=" if v else ""
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            pos.append(a)
            continue
        if not eq:
            if i >= len(head):
                return None
            v = head[i]
            i += 1
        if not exec_value_ok(v, c, shell_vars):
            return None
    if len(pos) != 2 or pos[0] != "exec" or not exec_value_ok(pos[1], c, shell_vars):
        return None
    return remote or None


# One read-only statement. Allow-list: it must start like a query and carry no
# write verb (DB_WRITE) and none of the extras below (DB_WRITE stays as it is).
RO_SQL_START = re.compile(r"^(select|with|show|explain)\b", re.I)
PSQL_META_RO = re.compile(
    r"^\\(?:l\+?|du|dt\+?|di|dn|dv|ds|df|dT|d\+|d)(?:\s+[\w.\"*?]+)?$")
RO_SQL_EXTRAS = re.compile(
    r"\binto\b|\bfor\s+(?:update|share|no\s+key\s+update|key\s+share)\b"
    r"|\b(?:pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|pg_read_file"
    r"|pg_read_binary_file|pg_stat_file|pg_ls_\w+|pg_notify|pg_sleep|set_config|nextval|setval"
    r"|dblink\w*|lo_\w+|copy|do|call|execute|lock|listen|notify|load_file|sleep|benchmark|get_lock"
    r"|pg_stat_reset\w*|pg_switch_wal|pg_create_\w+|pg_drop_\w+|pg_promote|pg_replication_\w+"
    r"|pg_advisory\w*|pg_backup\w*|pg_start_backup|pg_stop_backup|pg_wal_replay\w*|pg_import_\w+"
    r"|pg_logical_\w+|txid_\w+|pg_file_\w+|brin_\w*summarize\w*|gin_clean_pending_list"
    r"|pg_stat_statements_reset|pg_try_advisory\w*|pg_(?:clear|restore|set)_\w*stats"
    r"|pg_authid|pg_shadow|(?<![A-Za-z0-9])_?pg_user_mappings?|authentication_string|global_priv|slave_master_info"
    r"|(?:master|replica|slave)_\w*info|pg_subscription|subconninfo|user_mapping_options|srvoptions)\b"
    r"|\bquery_to_xml(?:_and_xmlschema)?\b|\bcursor_to_xml\b"
    r"|\bmysql\b\s*[`\"]?\s*\."
    r"|\bset\s+(?:session\s+|local\s+)?(?:characteristics\s+as\s+)?transaction\s+read\s+write",
    re.I)
DB_RO = {
    "psql": {"noval": "AtqxXwn", "val": "cdhpU",
             "nolong": {"--no-align", "--tuples-only", "--quiet", "--expanded", "--no-psqlrc", "--no-password"},
             "vallong": {"--command", "--dbname", "--host", "--port", "--username"},
             "stmt": {"-c", "--command"}, "var": {"-U", "-d", "-h", "--username", "--dbname", "--host"}},
    "mysql": {"noval": "NBstrE", "val": "euhPD",
              "nolong": {"--batch", "--skip-column-names", "--silent", "--table", "--vertical", "--raw"},
              "vallong": {"--execute", "--user", "--host", "--port", "--database"},
              "stmt": {"-e", "--execute"}, "var": {"-u", "-h", "-D", "--user", "--host", "--database"}},
}
DB_RO["mariadb"] = DB_RO["mysql"]


SQL_STRING = re.compile(r"'(?:[^']|'')*'")
SQL_CALL = re.compile(r'(\.\s*)?("(?:[^"]|"")+"|[A-Za-z_][A-Za-z_0-9]*)\s*\(')
SQL_PAREN_WORDS = {  # keywords that may sit in front of `(`
    "in", "from", "and", "or", "not", "where", "select", "as", "on", "using", "exists", "any", "all", "some",
    "over", "by", "values", "union", "intersect", "except", "join", "when", "then", "else", "case", "having",
    "limit", "offset", "between", "like", "ilike", "is", "distinct", "filter", "group", "order", "lateral",
    "array", "cast", "with", "partition",
}
SQL_PURE = {
    "count", "sum", "min", "max", "avg", "coalesce", "nullif", "lower", "upper", "length", "now", "date_trunc",
    "to_char", "extract", "round", "array_agg", "string_agg", "greatest", "least", "pg_size_pretty",
    "pg_database_size", "pg_relation_size", "pg_total_relation_size", "version", "current_user", "current_date",
    "date_part", "abs", "substring", "trim", "concat",
}
SQL_JSON_READ = re.compile(r"jsonb?_(?:array_length|array_elements|array_elements_text|each|each_text|"
                           r"extract_path|extract_path_text|object_keys|typeof|pretty|path_query\w*|path_exists)")


def sql_quote_body(t, mysql=False):
    """Strip string/identifier quotes before call scanning; fail closed on confusion."""
    if mysql and '"' in t:
        return None
    out, i = [], 0
    while i < len(t):
        ch = t[i]
        if ch == "'":
            j = i + 1
            while j < len(t):
                if t[j] == "'":
                    if j + 1 < len(t) and t[j + 1] == "'":
                        j += 2
                    else:
                        break
                else:
                    j += 1
            else:
                return None
            out.append(" ")
            i = j + 1
        elif ch == '"':
            j = i + 1
            inner = []
            while j < len(t):
                if t[j] == '"':
                    if j + 1 < len(t) and t[j + 1] == '"':
                        inner.append('"')
                        j += 2
                    else:
                        break
                else:
                    inner.append(t[j])
                    j += 1
            else:
                return None
            if "'" in inner:
                return None
            k = j + 1
            while k < len(t) and t[k].isspace():
                k += 1
            if k < len(t) and t[k] == "(":
                return None  # quoted call `"f"(`: never allowed (linear, no regex)
            out.append(" ")
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def sql_calls_ok(t, mysql=False):
    """Function calls are an allow-list: every `name(` must be a keyword or a known
    pure function; qualified (`s.f(`) and quoted (`"f"(`) calls never pass."""
    if "$" in t or "`" in t or re.search(r"\banaly[sz]e\b|^explain\s*\(", t, re.I):
        return False
    body = sql_quote_body(t, mysql=mysql)
    if body is None:
        return False
    if "'" in body or '"' in body:
        return False
    for m in SQL_CALL.finditer(body):
        dot, ident = m.groups()
        n = ident.lower()
        if dot or ident.startswith('"') or not (n in SQL_PAREN_WORDS or n in SQL_PURE or SQL_JSON_READ.fullmatch(n)):
            return False
    return True


def conn_var_default_literal(text):
    """Literal default from ${NAME:-x}, ${NAME-x}, ${NAME:=x}, ${NAME=x}, else None."""
    m = re.match(r"^\$\{%s(.*)\}$" % _CONN_NAME, text, re.I)
    if not m:
        return None
    tail = m.group(1)
    if tail.startswith(":-"):
        return tail[2:]
    if tail.startswith(":="):
        return tail[2:]
    if tail.startswith("="):
        return tail[1:]
    if tail.startswith("-"):
        return tail[1:]
    return None


def read_only_sql(s, db="psql"):
    """True for exactly one plain read statement (a query, or a psql \\d / \\l)."""
    mysql = db in ("mysql", "mariadb")
    t = s.strip()
    if t.endswith(";"):
        t = t[:-1].rstrip()
    if not t or ";" in t or "--" in t or "/*" in t or "\x00" in t:
        return False
    if mysql and ("#" in t or "\n" in t or "\r" in t):
        return False
    if db == "psql" and (re.search(r"U&\s*[\"']", t, re.I) or re.search(r"\bUESCAPE\b", t, re.I)):
        return False
    if t.startswith("\\"):
        return bool(PSQL_META_RO.match(t))
    if "\\" in t or not RO_SQL_START.match(t):
        return False
    if DB_WRITE.search(t) or RO_SQL_EXTRAS.search(t):
        return False  # cheap deny first, as on main: the call scans below cost more
    # main's sql_calls_ok runs once, inside judge_db_main (judge_db's parity gate).
    return sql_calls_ok(t, mysql=mysql)


# Hard cap on the text the DB route analyses (PR #78 round 6). The SQL scans
# below (and main's, in judge_db_main) are regex-based and some are quadratic
# on long runs (issue #75); a hook that runs past its 5 s timeout lets the
# command through. Above the cap the DB route denies before any scan. Checked
# on every argument of the client (the statement is one of them), so it holds
# for direct exec and for `sh -c` / `bash -c` scripts alike. Real read queries
# typed in a session are far below both limits; just under them the worst
# inputs we found (runs of `""`, long identifiers after `"f("`) judge in about
# 0.3 s, most of it in judge_db_main, against 6 s and more without the cap.
SQL_MAX_CHARS = 4000   # total characters across the client's arguments
SQL_MAX_WORD = 1000    # longest whitespace-free run in any argument
SQL_TOO_LONG = ("SQL text too long to analyse safely (over %d characters, or a word over %d); "
                "split the query or use the read-only wrapper" % (SQL_MAX_CHARS, SQL_MAX_WORD))
_SQL_TOO_LONG_HIT = [False]  # set by judge_db, read by the prod-exec finding


def sql_text_too_long(texts):
    """True when the DB client's arguments exceed SQL_MAX_CHARS / SQL_MAX_WORD (linear)."""
    if sum(len(t) for t in texts) > SQL_MAX_CHARS:
        return True
    return any(len(w) > SQL_MAX_WORD for t in texts for w in t.split())


def judge_db(name, words, allow_vars):
    """psql/mysql/mariadb: one -c/-e read statement and connection options only."""
    spec = DB_RO[name]
    if sql_text_too_long([t for t, _q in words[1:]]):
        _SQL_TOO_LONG_HIT[0] = True
        return None  # before opt_parse, the SQL scans and judge_db_main
    args = []
    db_defaults = []
    for j, (text, quoted) in enumerate(words[1:], 1):
        if "$" in text:
            if not (allow_vars and quoted and CONN_VAR.match(text) and words[j - 1][0] in spec["var"]):
                return None
            lit = conn_var_default_literal(text)
            if lit is not None and lit.startswith("-"):
                return None  # `-h "${DB_HOST:--e}"`: a default that reads like an option
            if name in ("mysql", "mariadb") and lit is not None and lit.lower() == "mysql":
                return None
            if words[j - 1][0] in ("-D", "-d", "--database", "--dbname"):
                m = CONN_VAR_DEFAULT.match(text)
                if m and m.group(1):
                    db_defaults.append(m.group(1))
            text = "VAR"  # a connection value taken from the pod's own environment
        args.append(text)
    r = opt_parse(args, spec["noval"], spec["val"], spec["nolong"], spec["vallong"])
    if r is None:
        return None
    opts, pos = r
    stmts = [v for o, v in opts if o in spec["stmt"]]
    if len(stmts) != 1 or not read_only_sql(stmts[0], name):
        return None
    if any(v is not None and v.startswith("-") for o, v in opts if o not in spec["stmt"]):
        return None
    if any(not CONN_PLAIN.match(v) for o, v in opts if o not in spec["stmt"] and v is not None):
        return None
    if any(not re.fullmatch(r"[\w.-]+", p) for p in pos):
        return None
    dbs = [v for o, v in opts if o in ("-D", "-d", "--database", "--dbname")] + pos + db_defaults
    if any(d.lower() == "mysql" for d in dbs):
        return None  # the `mysql` schema holds the credential tables
    probe = shellparse.Simple()
    probe.argv = [name] + args
    if db_write(probe, "/"):
        return None
    if judge_db_main(name, words, allow_vars) is None:
        return None  # parity gate: never allow what origin/main 7b10bc4 denies
    return name + " read statement"


# ---------------------------------------------------------------------------
# Main-branch DB judgement, pinned to origin/main 7b10bc4 (PR #78 round 4).
# Verbatim copies of main's judge_db / read_only_sql / sql_calls_ok and the
# tables they read, renamed *_MAIN / *_main. judge_db() above requires
# judge_db_main() as an extra AND at its single exit, and main_judge_command()
# calls judge_db_main() directly, so every allow path out of the DB route
# (direct exec, `sh -c` / `bash -c` scripts) can only allow what main allows.
# Do not edit these to match head changes: they are the reference, not the rule.
# Shared helpers not copied (unchanged since 7b10bc4): opt_parse, DB_WRITE,
# db_write, shellparse.
# ---------------------------------------------------------------------------
CONN_VAR_MAIN = re.compile(r"^\$(?:%s|\{%s(?::-[\w.-]*)?\})$" % (_CONN_NAME, _CONN_NAME))
CONN_PLAIN_MAIN = re.compile(r"^[\w.:-]+$")
RO_SQL_START_MAIN = re.compile(r"^(select|with|show|explain)\b", re.I)
PSQL_META_RO_MAIN = re.compile(r"^\\(?:d[A-Za-z+]{0,3}|l\+?)(?:\s+[\w.\"*?]+)?$")
RO_SQL_EXTRAS_MAIN = re.compile(
    r"\binto\b|\bfor\s+(?:update|share|no\s+key\s+update|key\s+share)\b"
    r"|\b(?:pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|pg_read_file"
    r"|pg_read_binary_file|pg_stat_file|pg_ls_\w+|pg_notify|pg_sleep|set_config|nextval|setval"
    r"|dblink\w*|lo_\w+|copy|do|call|execute|lock|listen|notify|load_file|sleep|benchmark|get_lock"
    r"|pg_stat_reset\w*|pg_switch_wal|pg_create_\w+|pg_drop_\w+|pg_promote|pg_replication_\w+"
    r"|pg_advisory\w*|pg_backup\w*|pg_start_backup|pg_stop_backup|pg_wal_replay\w*|pg_import_\w+"
    r"|pg_logical_\w+|txid_\w+|pg_file_\w+|brin_\w*summarize\w*|gin_clean_pending_list"
    r"|pg_stat_statements_reset|pg_try_advisory\w*|pg_(?:clear|restore|set)_\w*stats"
    r"|pg_authid|pg_shadow|pg_user_mappings?|authentication_string|global_priv|slave_master_info"
    r"|(?:master|replica|slave)_\w*info|pg_subscription|subconninfo|user_mapping_options|srvoptions)\b"
    r"|\bmysql\b\s*`?\s*\."
    r"|\bset\s+(?:session\s+|local\s+)?(?:characteristics\s+as\s+)?transaction\s+read\s+write",
    re.I)
DB_RO_MAIN = {
    "psql": {"noval": "AtqxXwn", "val": "cdhpU",
             "nolong": {"--no-align", "--tuples-only", "--quiet", "--expanded", "--no-psqlrc", "--no-password"},
             "vallong": {"--command", "--dbname", "--host", "--port", "--username"},
             "stmt": {"-c", "--command"}, "var": {"-U", "-d", "-h", "--username", "--dbname", "--host"}},
    "mysql": {"noval": "NBstrE", "val": "euhPD",
              "nolong": {"--batch", "--skip-column-names", "--silent", "--table", "--vertical", "--raw"},
              "vallong": {"--execute", "--user", "--host", "--port", "--database"},
              "stmt": {"-e", "--execute"}, "var": {"-u", "-h", "-D", "--user", "--host", "--database"}},
}
DB_RO_MAIN["mariadb"] = DB_RO_MAIN["mysql"]
SQL_STRING_MAIN = re.compile(r"'(?:[^']|'')*'")
SQL_CALL_MAIN = re.compile(r'(\.\s*)?("(?:[^"]|"")+"|[A-Za-z_][A-Za-z_0-9]*)\s*\(')
SQL_PAREN_WORDS_MAIN = frozenset({
    "in", "from", "and", "or", "not", "where", "select", "as", "on", "using", "exists", "any", "all", "some",
    "over", "by", "values", "union", "intersect", "except", "join", "when", "then", "else", "case", "having",
    "limit", "offset", "between", "like", "ilike", "is", "distinct", "filter", "group", "order", "lateral",
    "array", "cast", "with", "partition",
})
SQL_PURE_MAIN = frozenset({
    "count", "sum", "min", "max", "avg", "coalesce", "nullif", "lower", "upper", "length", "now", "date_trunc",
    "to_char", "extract", "round", "array_agg", "string_agg", "greatest", "least", "pg_size_pretty",
    "pg_database_size", "pg_relation_size", "pg_total_relation_size", "version", "current_user", "current_date",
    "date_part", "abs", "substring", "trim", "concat",
})
SQL_JSON_READ_MAIN = re.compile(r"jsonb?_(?:array_length|array_elements|array_elements_text|each|each_text|"
                                r"extract_path|extract_path_text|object_keys|typeof|pretty|path_query\w*|path_exists)")


def sql_calls_ok_main(t):
    """origin/main 7b10bc4 sql_calls_ok (dual-gate: must agree with sql_calls_ok)."""
    if "$" in t or "`" in t or re.search(r"\banaly[sz]e\b|^explain\s*\(", t, re.I):
        return False
    body = SQL_STRING_MAIN.sub("''", t).replace("''", "")
    if "'" in body:
        return False
    for m in SQL_CALL_MAIN.finditer(body):
        dot, ident = m.groups()
        n = ident.lower()
        if dot or ident.startswith('"') or not (
                n in SQL_PAREN_WORDS_MAIN or n in SQL_PURE_MAIN or SQL_JSON_READ_MAIN.fullmatch(n)):
            return False
    return True


def read_only_sql_main(s):
    """origin/main 7b10bc4 read_only_sql."""
    t = s.strip()
    if t.endswith(";"):
        t = t[:-1].rstrip()
    if not t or ";" in t or "--" in t or "/*" in t or "\x00" in t:
        return False
    if t.startswith("\\"):
        return bool(PSQL_META_RO_MAIN.match(t))
    if "\\" in t or not RO_SQL_START_MAIN.match(t):
        return False
    return not (DB_WRITE.search(t) or RO_SQL_EXTRAS_MAIN.search(t)) and sql_calls_ok_main(t)


def judge_db_main(name, words, allow_vars):
    """origin/main 7b10bc4 judge_db (parity gate for the DB route)."""
    if name not in DB_RO_MAIN:
        return None
    spec = DB_RO_MAIN[name]
    args = []
    for j, (text, quoted) in enumerate(words[1:], 1):
        if "$" in text:
            if not (allow_vars and quoted and CONN_VAR_MAIN.match(text) and words[j - 1][0] in spec["var"]):
                return None
            text = "VAR"
        args.append(text)
    r = opt_parse(args, spec["noval"], spec["val"], spec["nolong"], spec["vallong"])
    if r is None:
        return None
    opts, pos = r
    stmts = [v for o, v in opts if o in spec["stmt"]]
    if len(stmts) != 1 or not read_only_sql_main(stmts[0]):
        return None
    if any(not CONN_PLAIN_MAIN.match(v) for o, v in opts if o not in spec["stmt"] and v is not None):
        return None
    if any(not re.fullmatch(r"[\w.-]+", p) for p in pos):
        return None
    dbs = [v for o, v in opts if o in ("-D", "-d", "--database", "--dbname")] + pos
    if any(d.lower() == "mysql" for d in dbs):
        return None
    probe = shellparse.Simple()
    probe.argv = [name] + args
    if db_write(probe, "/"):
        return None
    return name + " read statement"


AM_URL = re.compile(r"^http://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?/?$")
AM_MATCHER = re.compile(r"^[A-Za-z_][\w.]*(?:=~|!~|!=|=)[^\x00-\x1f]*$")
AM_VERBS = [("alert", "query"), ("silence", "query"), ("config", "show"), ("config", "routes", "show"),
            ("check-config",), ("cluster", "show")]


def judge_amtool(args):
    r = opt_parse(args, "q", "o",
                  {"--verbose", "--quiet", "--active", "--expired", "--inhibited", "--silenced", "--unprocessed"},
                  {"--alertmanager.url", "--output", "--within", "--limit", "--author", "--receiver"})
    if r is None:
        return None
    opts, pos = r
    for o, v in opts:
        ok = (AM_URL.match(v) if o == "--alertmanager.url" else
              v in ("simple", "extended", "json") if o in ("-o", "--output") else
              re.fullmatch(r"[\w.]+", v) if o == "--within" else
              re.fullmatch(r"\d+", v) if o == "--limit" else
              re.fullmatch(r"[\w.@ -]+", v) if o in ("--author", "--receiver") else True)
        if not ok:
            return None
    for verb in AM_VERBS:
        if tuple(pos[:len(verb)]) == verb:
            rest = pos[len(verb):]
            if rest and verb[1:] != ("query",):
                return None
            if not all(AM_MATCHER.match(m) for m in rest):
                return None
            return "amtool " + " ".join(verb)
    return None


HTTP_URL = re.compile(
    r"^https?://(?:localhost|127\.0\.0\.1|\[::1\]|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.svc(?:\.cluster\.local)?)"
    r"(?::\d{1,5})?(?P<rest>[/?#].*)?$", re.I)
HTTP_DENY_PATH = re.compile(r"/admin|/-/(?:reload|quit)|/shutdown|/_shutdown|/delete|/webhook|/actuator|/debug", re.I)


def http_url_ok(u):
    m = HTTP_URL.match(u)
    if not m or re.search(r"[\x00-\x20\x7f\\]", u):
        return False
    rest = m.group("rest") or ""
    return "%" not in re.split(r"[?#]", rest, maxsplit=1)[0] and not HTTP_DENY_PATH.search(rest)


def judge_http(name, args):
    """wget/curl: one GET of a local or in-cluster URL, body to stdout."""
    if name == "wget":
        r = opt_parse(args, "q", "O", {"--quiet"}, {"--output-document", "--timeout"})
    else:
        r = opt_parse(args, "sSf", "oXHm", {"--silent", "--show-error", "--fail"},
                      {"--output", "--request", "--header", "--max-time", "--connect-timeout"})
    if r is None:
        return None
    opts, pos = r
    out = None
    for o, v in opts:
        if o in ("-O", "--output-document", "-o", "--output"):
            if v not in ("-", "/dev/null"):
                return None
            out = v
        elif o in ("-X", "--request"):
            if v != "GET":
                return None
        elif o in ("-H", "--header"):
            if "method" in v.lower() or not re.fullmatch(r"[\w-]+: ?[\w ./;,=*+()-]*", v):
                return None
        elif o in ("-m", "--max-time", "--connect-timeout", "--timeout"):
            if not re.fullmatch(r"\d+", v):
                return None
    if name == "curl" and pos and re.search(r"[{}\[\]]", HTTP_URL.sub(lambda m: m.group("rest") or "", pos[0])):
        return None  # curl globs `{a,b}` and `[1-3]` into several requests
    if len(pos) != 1 or not http_url_ok(pos[0]) or (name == "wget" and out is None):
        return None
    return name + " GET"


# Fixed inspection tools: no file contents, no environment, no side effects.
FIXED_TOOLS = {"ls", "df", "du", "ps", "date", "hostname", "uname", "id", "whoami", "pwd", "uptime", "wc"}
FIXED_ARG = re.compile(r"^[\w./:=+@%,*?~-]+$")


PS_FLAGS = "eAafxlw"          # selection / layout flags without a value
PS_VALUE = {"o": r"[\w,=%]+", "p": r"[\d,]+", "u": r"[A-Za-z0-9_,]+"}


# Main-branch exec-route checks (issue #68 round 6): the allow path must stay a subset
# of what origin/main would allow; head may be stricter but never looser.
EXEC_PLAIN_MAIN = re.compile(r"^[\w.:/@-]+$")
EXEC_VAR_MAIN = re.compile(r"^\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*(?:#[\w./-]*)?\})$")
KUBECTL_REDEFINED = re.compile(
    r"\bfunction\s+(?:kubectl|k)\b|(?<![\w./-])(?:kubectl|k)\s*\(\s*\)|\balias\s+(?:-\w+\s+)*(?:kubectl|k)\b")


def exec_value_ok_main(v, c, shell_vars):
    if EXEC_PLAIN_MAIN.match(v):
        return True
    if not EXEC_VAR_MAIN.match(v):
        return False
    name = re.match(r"\$\{?(\w+)", v).group(1)
    if re.search(r"\$\{%s:?=" % re.escape(name), _EVAL_COMMAND):
        return False
    if name in EXEC_SPECIAL_VARS or name.startswith("BASH"):
        return False
    if name in shell_vars or name in c.assigns:
        return False
    return not (EXEC_BINDERS.search(_EVAL_COMMAND) or re.search(
        r"\bfor\s+%s\b|\bselect\s+%s\b" % ((re.escape(name),) * 2), _EVAL_COMMAND))


def main_exec_kube_shape(c, shell_vars):
    if c.name != "kubectl" or c.piped_in or "xargs" in c.via:
        return None
    if any(op in INPUT_REDIRECTS for op, _fd, _t in c.redirects):
        return None
    args = c.argv[1:]
    if "--" not in args:
        return None
    k = args.index("--")
    head, remote = args[:k], args[k + 1:]
    pos, i = [], 0
    while i < len(head):
        a = head[i]
        i += 1
        if a in ("-t", "--tty"):
            continue
        if a.startswith("--"):
            name, eq, v = a.partition("=")
            if name not in EXEC_KUBE_VALUE:
                return None
        elif a.startswith("-") and len(a) > 1 and a[1] in "nc":
            name, v = "-" + a[1], a[2:]
            eq = "=" if v else ""
        elif a.startswith("-") and len(a) > 1:
            return None
        else:
            pos.append(a)
            continue
        if not eq:
            if i >= len(head):
                return None
            v = head[i]
            i += 1
        if not exec_value_ok_main(v, c, shell_vars):
            return None
    if len(pos) != 2 or pos[0] != "exec" or not exec_value_ok_main(pos[1], c, shell_vars):
        return None
    return remote or None


def ps_safe_main(args):
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a in ("-o", "-p"):
            if i >= len(args) or not re.fullmatch(r"[\w,=%]+", args[i]) or "environ" in args[i]:
                return False
            i += 1
        elif a.startswith("-"):
            if not re.fullmatch(r"-[A-Za-z]+", a):
                return False
        elif not re.fullmatch(r"[A-Za-df-z]+", a):
            return False
    return True


def judge_fixed_main(name, args):
    if not fixed_opts_ok(name, args):
        return None
    for a in args:
        if name == "date" and a.startswith("+") and re.fullmatch(r"\+[\w%:/ .-]*", a):
            continue
        if not FIXED_ARG.match(a) or "files0" in a:
            return None
        if POD_SECRET_PATH.search(a) or (SECRET_FILE.search(a) and not SECRET_FILE_SAFE.search(a)):
            return None
        if name == "date" and a not in ("-u", "--utc", "-R", "-I"):
            return None
        if name == "hostname" and not re.fullmatch(r"-[fisdaAI]+", a):
            return None
    if name == "ps" and not ps_safe_main(args):
        return None
    return name


def judge_amtool_main(args):
    r = opt_parse(args, "q", "o",
                  {"--verbose", "--quiet", "--active", "--expired", "--inhibited", "--silenced", "--unprocessed"},
                  {"--alertmanager.url", "--output", "--within", "--limit", "--author", "--receiver"})
    if r is None:
        return None
    opts, pos = r
    for o, v in opts:
        ok = (AM_URL.match(v) if o == "--alertmanager.url" else
              v in ("simple", "extended", "json") if o in ("-o", "--output") else
              re.fullmatch(r"[\w.]+", v) if o == "--within" else
              re.fullmatch(r"\d+", v) if o == "--limit" else
              re.fullmatch(r"[\w.@ -]+", v) if o in ("--author", "--receiver") else True)
        if not ok:
            return None
    for verb in AM_VERBS:
        if tuple(pos[:len(verb)]) == verb:
            rest = pos[len(verb):]
            if rest and verb[1:] != ("query",):
                return None
            return "amtool " + " ".join(verb)
    return None


def main_judge_command(words, piped, allow_vars):
    if not words:
        return None
    first = words[0][0]
    m = POD_BIN.match(first)
    name = m.group(1) if m else first
    if not re.fullmatch(r"[A-Za-z][\w.-]*", name):
        return None
    if name in DB_RO_MAIN:
        return judge_db_main(name, words, allow_vars)
    args = [t for t, _q in words[1:]]
    if any("$" in a or "`" in a for a in args):
        return None
    if name == "amtool":
        return judge_amtool_main(args)
    if name in ("wget", "curl"):
        return judge_http(name, args)
    if name in FIXED_TOOLS:
        return judge_fixed_main(name, args)
    if name in FILTERS and piped and not m:
        return judge_filter(name, args)
    return None


def main_exec_read_only(c, shell_vars=None):
    """Same proof as origin/main's exec_read_only (subset gate for #68)."""
    try:
        if KUBECTL_REDEFINED.search(_EVAL_COMMAND):
            return None
        remote = main_exec_kube_shape(c, shell_vars or {})
        if not remote or exec_leak(remote):
            return None
        while remote and os.path.basename(remote[0]) in MULTICALL:
            remote = remote[1:]
        if not remote:
            return None
        if remote[0] in ("sh", "bash") or os.path.basename(remote[0]) in shellparse.SHELLS:
            if remote[0] in ("sh", "bash") and len(remote) == 3 and remote[1] == "-c":
                return None if script_expands_main(remote[2]) else main_judge_script(remote[2])
            return None
        if any("$" in a or "`" in a for a in remote):
            return None
        return main_judge_command([(a, True) for a in remote], False, False)
    except Exception:
        return None


def script_expands_main(script):
    """Main's `script_expands` (no `#` comment rule) for the subset gate."""
    q, i, n = None, 0, len(script)
    while i < n:
        ch = script[i]
        if q == "'":
            q = None if ch == "'" else q
        elif ch == "\\":
            i += 1
        elif q == '"':
            q = None if ch == '"' else q
        elif ch in "'\"":
            q = ch
        elif ch in "*?[" or (ch == "{" and script[i - 1:i] != "$"):
            return True
        i += 1
    return False


def main_judge_script(script):
    if "((" in script:
        return None
    try:
        toks = shellparse.lex(script)
    except ValueError:
        return None
    labels, words, redirect, joiner = [], [], None, None
    for t in toks:
        if t[0] == "w":
            w = t[1]
            if w.subs or "`" in w.value or "$(" in w.value:
                return None
            if redirect is not None:
                fd, op = redirect
                redirect = None
                if not ((op == ">" and fd in ("", "1", "2") and w.value == "/dev/null")
                        or (op == ">&" and fd == "2" and w.value == "1")):
                    return None
            else:
                words.append((w.value, w.quoted))
        elif t[0] == "redir":
            if redirect is not None or not words:
                return None
            redirect = (t[1], t[2])
        else:
            op = ";" if t[0] == "nl" else t[1]
            if op not in ("|", "&&", "||", ";") or redirect is not None:
                return None
            if not words:
                if t[0] == "nl" and (not labels or joiner in ("|", "&&", "||")):
                    continue
                return None
            label = main_judge_command(words, joiner == "|", True)
            if label is None:
                return None
            labels.append(label)
            words, joiner = [], op
    if redirect is not None:
        return None
    if words:
        label = main_judge_command(words, joiner == "|", True)
        if label is None:
            return None
        labels.append(label)
    elif joiner in ("|", "&&", "||"):
        return None
    return "; ".join(labels) or None


def ps_safe(args):
    """`ps` from an explicit option allow-list: dash clusters of PS_FLAGS that may end
    in -o/-p/-u with a checked value (attached or next word; `environ` is refused),
    and BSD words made of a, x, u, w, f only (`ps aux`). Anything else fails closed
    (`ps e` and `ps -A e` print every process's environment)."""
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                if ch in PS_FLAGS:
                    continue
                if ch not in PS_VALUE:
                    return False
                v = a[k + 1:]
                if not v:
                    if i >= len(args):
                        return False
                    v = args[i]
                    i += 1
                ok = re.fullmatch(PS_VALUE[ch], v) and "environ" not in v
                if not ok:
                    return False
                break
        elif not re.fullmatch(r"[axuwf]+", a):
            return False
    return True


# Per tool: clustered short flags, short flags with a numeric value, long flags
# (bare, or `=<digits>` for those in the last set). Anything else is a finding.
FIXED_OPTS = {
    "ls": ("lahAd1trSFisknRLq", "", {"--all", "--almost-all", "--human-readable", "--recursive", "--reverse",
                                     "--size", "--classify", "--directory", "--inode"}, ()),
    "df": ("hkmPTiaHl", "", {"--human-readable", "--local", "--print-type", "--inodes", "--all"}, ()),
    "du": ("hskmcaxL", "d", {"--human-readable", "--summarize", "--total", "--all", "--one-file-system"},
           ("--max-depth",)),
    "uname": ("asnrvmopi", "", {"--all", "--kernel-name", "--nodename", "--kernel-release", "--machine"}, ()),
    "id": ("ugGnr", "", {"--user", "--group", "--groups", "--name", "--real"}, ()),
    "pwd": ("LP", "", set(), ()),
    "uptime": ("ps", "", {"--pretty", "--since"}, ()),
    "wc": ("lwcmL", "", {"--lines", "--words", "--bytes", "--chars"}, ()),
    "whoami": ("", "", set(), ()),
}


def fixed_opts_ok(name, args):
    spec = FIXED_OPTS.get(name)
    if spec is None:
        return True
    short, numval, longs, longnum = spec
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return False
        if a.startswith("--"):
            n, eq, v = a.partition("=")
            if not (n in longs and not eq) and not (n in longnum and re.fullmatch(r"\d+", v)):
                return False
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                if ch in numval:
                    v = a[k + 1:] or (args[i] if i < len(args) else "")
                    if not re.fullmatch(r"\d+", v):
                        return False
                    i += 0 if a[k + 1:] else 1
                    break
                if ch not in short:
                    return False
    return True


def judge_fixed(name, args):
    if not fixed_opts_ok(name, args):
        return None
    for a in args:
        if name == "date" and a.startswith("+") and re.fullmatch(r"\+[\w%:/ .-]*", a):
            continue
        if not FIXED_ARG.match(a) or "files0" in a:
            return None
        if POD_SECRET_PATH.search(a) or (SECRET_FILE.search(a) and not SECRET_FILE_SAFE.search(a)):
            return None
        if name == "date" and a not in ("-u", "--utc", "-R", "-I"):
            return None  # `date -s` / `date MMDDhhmm` set the clock
        if name == "hostname" and not re.fullmatch(r"-[fisdaAI]+", a):
            return None  # a bare argument renames the host
    if name == "ps" and not ps_safe(args):
        return None
    return name


# Filters inside an `sh -c` script: only when fed by a pipe and with no file operand.
FILTERS = {
    "grep": {"noval": "oivEFcnwxqsHh", "val": "mABCe", "nolong": {"--only-matching", "--ignore-case",
             "--invert-match", "--extended-regexp", "--count", "--line-number", "--fixed-strings"}},
    "head": {"val": "nc", "digits": True}, "tail": {"val": "nc", "digits": True},
    "sort": {"noval": "rnufbhV", "val": "kt"}, "cut": {"noval": "s", "val": "dfcb"},
    "paste": {"noval": "s", "val": "d"}, "tr": {"noval": "dscC"},
}


def judge_filter(name, args, table=None):
    spec = (table or FILTERS)[name]
    r = opt_parse(args, spec.get("noval", ""), spec.get("val", ""), spec.get("nolong", ()), (),
                  spec.get("digits", False))
    if r is None:
        return None
    opts, pos = r
    if name == "grep":
        want = 0 if any(o == "-e" for o, _ in opts) else 1
    elif name == "tr":
        want = 1 if any(o == "-d" for o, _ in opts) else 2
        if len(pos) not in (want, want + 1) or len(pos) < 1:
            return None
        return name
    elif name == "paste":
        return name if all(p == "-" for p in pos) else None
    else:
        want = 0
    return name if len(pos) == want else None


def judge_command(words, piped, allow_vars):
    """Label of one in-pod simple command, or None. `words` is [(text, quoted)]."""
    if not words:
        return None
    first = words[0][0]
    m = POD_BIN.match(first)
    name = m.group(1) if m else first
    if not re.fullmatch(r"[A-Za-z][\w.-]*", name):
        return None
    if name in DB_RO:
        return judge_db(name, words, allow_vars)
    args = [t for t, _q in words[1:]]
    if any("$" in a or "`" in a for a in args):
        return None
    if name == "amtool":
        return judge_amtool(args)
    if name in ("wget", "curl"):
        return judge_http(name, args)
    if name in FIXED_TOOLS:
        return judge_fixed(name, args)
    if name in FILTERS and piped and not m:
        return judge_filter(name, args)
    return None


def judge_script(script):
    """Labels of every command of an `sh -c` script made only of allowed commands
    joined by | && || ; (or newlines), with no substitution, background, subshell,
    heredoc or redirect other than 2>&1 and >/dev/null; else None."""
    if "((" in script:
        return None  # shellparse.lex skips `(( … ))` and `$(( … ))`, whose body can run $(…)
    try:
        toks = shellparse.lex(script)
    except ValueError:
        return None
    labels, words, redirect, joiner = [], [], None, None
    for t in toks:
        if t[0] == "w":
            w = t[1]
            if w.subs or "`" in w.value or "$(" in w.value:
                return None
            if redirect is not None:
                fd, op = redirect
                redirect = None
                if not ((op == ">" and fd in ("", "1", "2") and w.value == "/dev/null")
                        or (op == ">&" and fd == "2" and w.value == "1")):
                    return None
            else:
                words.append((w.value, w.quoted))
        elif t[0] == "redir":
            if redirect is not None or not words:
                return None
            redirect = (t[1], t[2])
        else:
            op = ";" if t[0] == "nl" else t[1]
            if op not in ("|", "&&", "||", ";") or redirect is not None:
                return None
            if not words:
                if t[0] == "nl" and (not labels or joiner in ("|", "&&", "||")):
                    continue  # blank line, or a line continuing after `|` / `&&`
                return None
            label = judge_command(words, joiner == "|", True)
            if label is None:
                return None
            labels.append(label)
            words, joiner = [], op
    if redirect is not None:
        return None
    if words:
        label = judge_command(words, joiner == "|", True)
        if label is None:
            return None
        labels.append(label)
    elif joiner in ("|", "&&", "||"):
        return None
    return "; ".join(labels) or None


# Whole-line gate: an ALLOW-LIST over the outer line, tokenised from the raw text
# (quotes still visible). The route applies only when every outer simple command is
# one of: a literal assignment, `export PATH=…`, `echo <plain>`, a `kubectl exec`
# (optionally after `timeout N`), or a read-only filter fed by a pipe. Anything else
# (declare, read, printf, eval, source, `.`, alias, shopt, enable, function, subshell,
# `bash -c`, …) means no route. Quoted data (SQL, patterns) is never scanned here.
SAFE_VAR_VALUE = re.compile(r"[A-Za-z0-9._/:=@,+-]*")
ASSIGN_HEAD = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
PATH_DIRS = ("/opt/homebrew/share/google-cloud-sdk/bin", "/opt/homebrew/bin", "/usr/local/bin", "/opt/bin")
ASSIGN_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")   # lowercase names alias zsh specials (path, fpath, cdpath, ...)
OUTER_URL_ARG = re.compile(r"https?://[A-Za-z0-9._:/?=&%@,+-]*")


def path_export_ok(word):
    """`PATH=` + `:`-separated components, each `$PATH`, `${PATH}` or a fixed absolute dir.
    Split-based (no nested quantifiers, so no backtracking)."""
    if not word.startswith("PATH="):
        return False
    return all(c in PATH_DIRS or c in ("$PATH", "${PATH}") for c in word[5:].split(":"))


OUTER_KUBECTL = re.compile(r"kubectl|k|/(?:usr/)?(?:local/)?bin/kubectl|/opt/homebrew/bin/kubectl")
OUTER_TIMEOUT_N = re.compile(r"\d+[smhd]?")
OUTER_ECHO_ARG = re.compile(r"[\w.,:/=+ -]*")
ASSIGN_DENY = {"IFS", "ENV", "PROMPT_COMMAND", "PATH", "SHELLOPTS", "CDPATH", "GLOBIGNORE", "HOME", "SHELL",
               "PS4", "POSIXLY_CORRECT", "FUNCNEST", "TMPDIR", "TIMEFORMAT"}
ASSIGN_DENY_PREFIX = ("BASH", "LD_", "DYLD_", "KUBE")   # BASH_ENV, BASHOPTS, KUBECONFIG, KUBECTL_*
OUTER_FILTERS = dict(FILTERS, wc={"noval": "lwcm"})


def outer_segments(text):
    """The outer line as [(words, piped)]; a word is (raw, [(kind, text)]) with kind
    b (bare) | s ('…') | d ("…", no expansion inside) | v ($NAME, ${NAME}) | r (2>&1).
    Raises ValueError for anything the allow-list does not model: `\\`, backtick,
    `$(`, `${…}` other than ${NAME}, `$'`, redirects other than 2>&1, `&`, `|&`,
    parentheses, braces, comments, an unterminated quote."""
    segs, words, frags = [], [], []
    st = {"w": None, "piped": False, "op": None, "bare": None}
    i, n = 0, len(text)

    def end_bare(k):
        if st["bare"] is not None:
            frags.append(("b", text[st["bare"]:k]))
            st["bare"] = None

    def end_word(k):
        nonlocal frags
        end_bare(k)
        if frags:
            words.append((text[st["w"]:k], frags))
        frags, st["w"] = [], None

    def end_seg(sep):
        nonlocal words
        if not words:
            if sep == "nl" or (sep is None and st["op"] in (None, ";", "nl")):
                return  # blank line, a line continuing after `|` / `&&`, a trailing `;`
            raise ValueError("empty command")
        segs.append((words, st["piped"]))
        words, st["piped"], st["op"] = [], sep == "|", sep

    while i < n:
        ch = text[i]
        if ch == "\r":
            raise ValueError("carriage return")
        if ch in " \t":
            end_word(i)
            i += 1
            continue
        if ch == "\\" and text[i + 1:i + 2] == "\n":
            end_word(i)
            i += 2
            continue
        if ch == "\n":
            end_word(i)
            end_seg("nl")
            i += 1
            continue
        if ch in ";&|":
            end_word(i)
            op = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else ch
            if op in ("&",) or text[i:i + 2] == "|&":
                raise ValueError("background or |&")
            end_seg(op)
            i += len(op)
            continue
        if st["w"] is None:
            st["w"] = i
            if ch == "#":
                raise ValueError("comment")
            if text.startswith("2>&1", i) and text[i + 4:i + 5] in ("", " ", "\t", "\n", ";", "&", "|"):
                end_bare(i)
                frags.append(("r", "2>&1"))
                i += 4
                continue
        if ch in "()<>`{}\\":
            raise ValueError("unmodelled character")
        if ch == "'":
            end_bare(i)
            j = text.find("'", i + 1)
            if j < 0:
                raise ValueError("unterminated quote")
            frags.append(("s", text[i + 1:j]))
            i = j + 1
        elif ch == '"':
            end_bare(i)
            k, buf = i + 1, []
            while k < n and text[k] != '"':
                c = text[k]
                if c == "\\" and text[k + 1:k + 2] in ('"', "\\", "$", "`"):
                    buf.append(text[k + 1])
                    k += 2
                    continue
                if c == "`" or (c == "$" and re.match(r"[A-Za-z0-9_{(@*#?!$-]", text[k + 1:k + 2])):
                    raise ValueError("expansion in double quotes")
                buf.append(c)
                k += 1
            if k >= n:
                raise ValueError("unterminated quote")
            frags.append(("d", "".join(buf)))
            i = k + 1
        elif ch == "$":
            end_bare(i)
            m = re.match(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})", text[i:])
            if not m:
                raise ValueError("unmodelled expansion")
            frags.append(("v", m.group(1) or m.group(2)))
            i += m.end()
        else:
            if st["bare"] is None:
                st["bare"] = i
            i += 1
    end_word(n)
    end_seg(None)
    return segs


def _cooked(w):
    return "".join(t for k, t in w[1] if k != "v")


def _plain_word(w):
    return all(k in "bsd" for k, _t in w[1])


def _bare_glob(w, url_q_ok=False):
    """An unquoted `*`, `[`, `?` (a curl/wget URL may carry `?`) or a leading `~` in a bare fragment."""
    for idx, (k, t) in enumerate(w[1]):
        if k != "b":
            continue
        if "*" in t or "[" in t or (idx == 0 and t.startswith("~")):
            return True
        if "?" in t and not (url_q_ok and OUTER_URL_ARG.fullmatch(w[0])):
            return True
    return False


def _url_q_word_indices(words):
    """Word indices whose bare `?` may appear only as curl/wget URL operands after `kubectl exec … --`."""
    i = 0
    if i < len(words) and words[i][0] == "timeout":
        if i + 1 >= len(words) or not OUTER_TIMEOUT_N.fullmatch(words[i + 1][0]):
            return set()
        i += 2
    if i >= len(words) or not OUTER_KUBECTL.fullmatch(words[i][0]):
        return set()
    args = words[i + 1:]
    cooked = [_cooked(a) for a in args]
    if "--" not in cooked:
        return set()
    dd = cooked.index("--")
    if dd + 1 >= len(cooked):
        return set()
    first = cooked[dd + 1]
    m = POD_BIN.match(first)
    name = m.group(1) if m else first
    url_arg_start = dd + 2
    if name in MULTICALL:
        if dd + 2 >= len(cooked):
            return set()
        inner = cooked[dd + 2]
        m2 = POD_BIN.match(inner)
        inner_name = m2.group(1) if m2 else inner
        if inner_name not in ("curl", "wget"):
            return set()
        url_arg_start = dd + 3
    elif name not in ("curl", "wget"):
        return set()
    ok = set()
    base = i + 1
    for ai in range(url_arg_start, len(args)):
        wi = base + ai
        if OUTER_URL_ARG.fullmatch(words[wi][0]):
            ok.add(wi)
    return ok


def _outer_command_ok(words, piped):
    w0 = words[0]
    url_q = _url_q_word_indices(words)
    if any(_bare_glob(a, i in url_q) for i, a in enumerate(words)):
        return False
    kind0, head = w0[1][0]
    m = ASSIGN_HEAD.match(head) if kind0 == "b" else None
    if m:  # NAME=value, alone: one bare word or one quoted string of the safe charset
        if len(words) != 1 or piped or not ASSIGN_NAME.fullmatch(m.group(1)) or m.group(1) in ASSIGN_DENY or m.group(1).startswith(ASSIGN_DENY_PREFIX):
            return False
        rest = head[m.end():]
        if len(w0[1]) == 1:
            val = rest
        elif len(w0[1]) == 2 and not rest and w0[1][1][0] in "sd":
            val = w0[1][1][1]
        else:
            return False  # adjacent fragments, `$`, a second quoted piece
        return bool(SAFE_VAR_VALUE.fullmatch(val))
    raw = w0[0]
    if raw == "export":
        return len(words) == 2 and not piped and path_export_ok(words[1][0])
    args = words[1:]
    if raw == "echo":
        return all(_plain_word(a) and OUTER_ECHO_ARG.fullmatch(_cooked(a)) for a in args)
    if raw == "timeout":
        if not args or not OUTER_TIMEOUT_N.fullmatch(args[0][0]):
            return False
        raw, args = (args[1][0], args[2:]) if len(args) > 1 else ("", [])
    if OUTER_KUBECTL.fullmatch(raw):
        for a in args:
            if not _plain_word(a) and not (len(a[1]) == 1 and a[1][0][0] == "v"):
                return False  # a variable only as a whole word
        cooked = [_cooked(a) if _plain_word(a) else "$" for a in args]
        return "--" in cooked and "exec" in cooked[:cooked.index("--")]
    if piped and raw in OUTER_FILTERS and all(_plain_word(a) for a in args):
        return judge_filter(raw, [_cooked(a) for a in args], OUTER_FILTERS) is not None
    return False


def outer_line_ok(text):
    """True when every outer simple command is on the allow-list above."""
    try:
        segs = outer_segments(text)
        segs = [([x for x in w if x[1][0][0] != "r"], p) for w, p in segs]  # `2>&1` only changes stderr
        return bool(segs) and all(w and _outer_command_ok(w, p) for w, p in segs)
    except ValueError:
        return False


def script_expands(script):
    """True when an `sh -c` script has an unquoted `{`, `*`, `?`, `[` (brace or
    pathname expansion changes argv after the words were judged) or a `#` comment."""
    q, i, n = None, 0, len(script)
    while i < n:
        ch = script[i]
        if q == "'":
            q = None if ch == "'" else q
        elif ch == "\\":
            i += 1
        elif q == '"':
            q = None if ch == '"' else q
        elif ch in "'\"":
            q = ch
        elif ch in "*?[" or (ch == "{" and script[i - 1:i] != "$"):
            return True
        elif ch == "#" and (i == 0 or script[i - 1] in " \t\n;&|("):
            return True  # a comment hides the rest of the line from the word judge
        i += 1
    return False


def exec_read_only(c, shell_vars=None):
    """A label such as "amtool alert query" when this `kubectl exec` provably runs
    only read-only in-pod commands, else None (see Design in issue #23)."""
    _SQL_TOO_LONG_HIT[0] = False
    try:
        if not _OUTER_LINE_OK:
            return None  # the `kubectl` that runs may not be kubectl (general case: issue #64)
        remote = exec_kube_shape(c, shell_vars or {})
        if not remote or exec_leak(remote):
            return None
        if remote and os.path.basename(remote[0]) in MULTICALL:
            # same bare-name / standard-dir rule as the final tool; one wrapper only
            if remote[0] not in MULTICALL and not POD_BIN.match(remote[0]):
                return None
            remote = remote[1:]
        if not remote or os.path.basename(remote[0]) in MULTICALL:
            return None
        label = None
        if remote[0] in ("sh", "bash") or os.path.basename(remote[0]) in shellparse.SHELLS:
            if remote[0] in ("sh", "bash") and len(remote) == 3 and remote[1] == "-c":
                if script_expands(remote[2]):
                    return None
                label = judge_script(remote[2])
            else:
                return None
        elif any("$" in a or "`" in a for a in remote):
            return None
        else:
            label = judge_command([(a, True) for a in remote], False, False)
        if label is None or main_exec_read_only(c, shell_vars) is None:
            return None
        return label
    except Exception:
        return None


def kubectl_verbosity(args):
    """The highest `-v` on the line: kubectl takes the last one. `--vmodule`
    raises the level of single files, so it counts as the highest."""
    if kubectl_values(args, "--vmodule"):
        return 9
    level = 0
    for v in kubectl_values(args, "-v", "--v"):
        m = re.fullmatch(r"\+?(?:0[xX]([0-9a-fA-F]+)|([0-9]+))", v)
        if m:
            level = max(level, int(m.group(1), 16) if m.group(1) else int(m.group(2)))
    return level


def secret_path(f, cwd):
    """True when the word `f` names a secret file, or is a glob that can."""
    if SECRET_FILE.search(f) and not SECRET_FILE_SAFE.search(f):
        return True
    if SECRET_FILE_VAR.search(f):
        return True  # `cat "$KUBECONFIG"`: the variable names a credential file
    if os.path.basename(f) in HOME_SECRET_FILES:  # ~/.npmrc holds tokens; a repo's .npmrc rarely does
        try:
            if fold(os.path.dirname(shellparse.resolve(f, cwd))) == fold(HOME):
                return True
        except (OSError, ValueError):
            pass
    if not re.search(r"[*?\[]", f):
        return False
    try:
        for hit in glob.glob(shellparse.resolve(f, cwd))[:200]:
            if SECRET_FILE.search(hit) and not SECRET_FILE_SAFE.search(hit):
                return True
    except (OSError, ValueError, re.error):
        pass
    base = os.path.basename(f)
    if len(re.sub(r"\[[^\]]*\]|[*?]", "", base)) < 2:
        return False  # `*`, `[0-9]*`: only what actually exists counts (above)
    return any((base.startswith(".") or not cand.startswith(".")) and fnmatch.fnmatchcase(cand, base)
               for cand in GLOB_CANDIDATES)


def gh_sub(argv):
    out, i = [], 1
    while i < len(argv):
        a = argv[i]
        if a in ("-R", "--repo", "--hostname") and i + 1 < len(argv):
            i += 2
            continue
        if not a.startswith("--repo="):
            out.append(a)
        i += 1
    return out


def expanded_names(text):
    """Variables the shell expands in `text`: `$NAME`/`${NAME}` outside single
    quotes and not backslash-escaped."""
    out, i, sq, dq = set(), 0, False, False
    while i < len(text):
        ch = text[i]
        if sq:
            sq = ch != "'"
        elif ch == "\\":
            i += 1
        elif ch == "'" and not dq:
            sq = True
        elif ch == '"':
            dq = not dq
        elif ch == "$":
            m = re.match(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*))", text[i:])
            if m:
                out.add(m.group(1) or m.group(2))
        i += 1
    return out


GH_POST_OPTS = ("--body", "-b", "--title", "-t", "--message", "-m", "--notes", "-n", "--description", "-d",
                "--field", "-F", "--raw-field", "-f")


def gh_posted_secret_var(c, tainted, loop_vars=(), values=(), command=None):
    """`gh pr comment --body "$T"`, `gh api … -f body="token: $GH_TOKEN"`: a
    secret variable (named like one, or holding a secret earlier) in a text
    gh publishes. Returns its name or None."""
    args, texts = c.argv[1:], []
    live = expanded_names(command if command is not None else c.text)  # the line as typed: quotes still there
    for i, a in enumerate(args):
        if a in GH_POST_OPTS and i + 1 < len(args):
            texts.append(args[i + 1])
        else:
            m = re.match(r"(--[a-z-]+)=(.*)", a, re.S)
            if m and m.group(1) in GH_POST_OPTS:
                texts.append(m.group(2))
            elif re.match(r"-[bmtndfF](?!-)\S", a):
                texts.append(a[2:])
    for t in texts:
        for k, v in zip(tainted, values):
            if v and v in t:  # the line's own `T=$(…)` is already expanded in argv
                return k
        for x, y in re.findall(r"\$([A-Za-z_]\w*)|\$\{([A-Za-z_]\w*)(?!\w)(?!:?[+?])", t):
            n = x or y
            if (SECRET_VAR.search(n) or n in tainted) and n not in loop_vars and n in live:
                return n
    return None


def gh_api_posts_file(c, cwd, tainted_files=()):
    """`gh api … -F body=@.env` / `--input .env`: gh reads the file and posts it."""
    if c.name != "gh" or gh_sub(c.argv)[:1] != ["api"]:
        return None
    args, files = c.argv[1:], []
    for i, a in enumerate(args):
        val = None
        if a in ("-F", "--field") and i + 1 < len(args):
            val = args[i + 1]
        elif a.startswith("--field=") or (a.startswith("-F") and len(a) > 2):
            val = a.split("=", 1)[1] if a.startswith("--field=") else a[2:]
        if val and "=@" in val:
            files.append(val.split("=@", 1)[1])
        if a == "--input" and i + 1 < len(args):
            files.append(args[i + 1])
        elif a.startswith("--input="):
            files.append(a.split("=", 1)[1])
    for f in files:
        if f and f != "-" and (secret_path(f, cwd) or shellparse.resolve(f, cwd) in tainted_files):
            return "gh api posting secret file " + os.path.basename(f) + " (it publishes it)"
    return None


def token_printer(c):
    """Commands whose only job is to print a credential."""
    name, args = c.name, c.argv[1:]
    if name == "gh":
        sub = gh_sub(c.argv)
        if sub[:2] == ["auth", "token"]:
            return "gh auth token"
        if sub[:2] == ["auth", "status"] and any(a in ("-t", "--show-token") for a in sub):
            return "gh auth status --show-token"
    if name == "gcloud":
        pos = shellparse.positional(args, GCLOUD_VALUE_OPTS)
        if "auth" in pos and any(p in ("print-access-token", "print-identity-token") for p in pos):
            return "gcloud auth print-*-token"
        if pos[:2] == ["config", "config-helper"]:
            fmt = shellparse.opt(args, "--format") or ""
            if not fmt or "credential" in fmt.lower() or re.fullmatch(r"\s*(json|yaml|default|flattened)\s*", fmt):
                return "gcloud config config-helper (prints the access token)"
    if name == "security" and args and re.match(r"find-(generic|internet)-password", args[0]):
        if any(a in ("-w", "-g") for a in args):
            return "Keychain password"
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        if verb == "config" and rest[:1] == ["view"] and any(
                a == "--raw" or (a.startswith("--raw=") and a[6:].lower() != "false") for a in args):
            return "kubectl config view --raw"
    return None


def secret_source(c, cwd):
    """Reason when `c` reads a secret value (wherever its output goes), else None.
    A reason starting with "stderr:" leaks on stderr, not stdout."""
    name, args = c.name, c.argv[1:]
    tok = token_printer(c)
    if tok:
        return tok
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        raw = shellparse.opt(args, "--raw") or ""
        on_secret = (rest and is_secret_resource(rest[0])) or "/secrets" in raw.lower()
        whoami = verb == "auth" and rest[:1] == ["whoami"]
        printed = None
        if verb == "get" and "/secrets" in raw.lower():
            printed = "kubectl get --raw on secrets"
        elif verb == "get" and rest and is_secret_resource(rest[0]):
            fmt = output_format(args)
            if fmt is None:
                printed = "kubectl get secret with --template or more than one -o"
            elif not metadata_only(fmt) or (fmt.startswith("jsonpath") and missing_key_fails(args)):
                printed = "kubectl get secret -o " + (fmt.split("=")[0] or "metadata")
        elif whoami and not whoami_safe(args):
            printed = ("kubectl auth whoami (prints identity assertions; use "
                       "`kubectl auth whoami -o jsonpath='{.status.userInfo.username}'` "
                       "or `{.status.userInfo.groups[*]}`)")
        if (on_secret or whoami) and kubectl_verbosity(args) >= 6 and not (
                printed and stderr_contained(c) and not contained(c)):
            return "stderr:kubectl -v 6 or more on %s logs the response" % ("auth whoami" if whoami else "secrets")
        if printed:
            return printed
        if verb == "view-secret":
            return "kubectl view-secret"
        if verb == "exec" and "--" in args and exec_leak(args[args.index("--") + 1 :]):
            return "kubectl exec printing the environment or a mounted secret"
    if name == "helm":
        pos = shellparse.positional(args, HELM_VALUE_OPTS)
        if pos[:1] == ["get"] and pos[1:2] in (["values"], ["all"]):
            return "helm get " + pos[1] + " (release values hold credentials)"
    if name in ("terraform", "tofu", "terragrunt"):
        targs = [a for a in args if not a.startswith("-chdir=")]
        pos = shellparse.positional(targs, {"-state", "-var-file", "-var"})
        flags = {a.split("=", 1)[0] for a in targs if a.startswith("-")}
        if pos[:1] == ["output"] and flags & {"-raw", "-json", "--raw", "--json"}:
            return name + " output -raw/-json (sensitive outputs in clear)"
        if pos[:1] == ["show"] and flags & {"-json", "--json"}:
            return name + " show -json (sensitive values in clear)"
        if pos[:2] == ["state", "pull"]:
            return name + " state pull"
    if name in ("docker", "podman", "nerdctl", "docker-compose", "podman-compose"):
        remote = container_exec_remote(name, args)
        if remote and exec_leak(remote):
            return name + " exec printing the environment or a mounted secret"
        pos = shellparse.positional(args, {"-f", "--file", "-p", "--project-name", "--env-file",
                                           "--profile", "--project-directory", "--context", "-H", "--host"})
        if name.endswith("compose"):
            pos = ["compose"] + pos
        if pos[:2] == ["compose", "config"] and not (set(args) & COMPOSE_CONFIG_SAFE) and not shellparse.opt(
                args, "-o", "--output") and grep_filter(c) is not True:
            return "docker compose config (prints the .env-interpolated config)"
    if name == "gcloud":
        pos = [p for p in shellparse.positional(args, GCLOUD_VALUE_OPTS) if p not in ("alpha", "beta")]
        for i in range(len(pos) - 2):
            if pos[i : i + 3] == ["secrets", "versions", "access"]:
                return "gcloud secrets versions access"
    if name == "git":
        sub = [a for a in shellparse.positional(args, {"-C", "-c"})]
        if sub[:1] == ["diff"] and "--no-index" in args:
            for a in sub[1:]:
                if secret_path(a, cwd):
                    return "git diff --no-index of secret file " + os.path.basename(a)
        if sub[:1] in (["show"], ["cat-file"]):
            for a in sub[1:]:
                path = a.split(":", 1)[1] if ":" in a else a
                if path and secret_path(path, cwd):
                    return "git " + sub[0] + " of secret file " + os.path.basename(path)
    # stdin from a secret file, for any command that isn't a counter
    for op, _fd, t in c.redirects:
        if op in ("<", "<>") and secret_path(t, cwd) and not (is_sink(c) or dotenv_names_only(c)):
            return name + " reading secret file " + os.path.basename(t)
    if name == "dd":
        src = [a[3:] for a in args if a.startswith("if=")]
        dst = [a[3:] for a in args if a.startswith("of=")]
        if any(secret_path(f, cwd) for f in src) and (not dst or any(TTY.match(d) for d in dst)):
            return "dd of a secret file"
    if name in ("cp", "install", "ditto", "rsync") and len(shellparse.positional(args)) > 1:
        pos = shellparse.positional(args)
        if TTY.match(pos[-1]) and any(secret_path(f, cwd) for f in pos[:-1]):
            return name + " of a secret file to the terminal"
    if name in FILE_READERS:
        if sed_in_place_quiet(c):
            return None  # `sed -i 's/^DEBUG=.*/DEBUG=1/' .env` edits, prints nothing
        if name in ("grep", "egrep", "fgrep", "rg") and (grep_quiet(args) or grep_names_only(args)):
            return None
        if dotenv_names_only(c):
            return None
        if name == "openssl" and not (args[:1] and args[0] in ("rsa", "pkey", "ec", "pkcs8", "pkcs12")
                                      and "-out" not in args and "-noout" not in args):
            return None
        if name in shellparse.INTERPRETERS:
            # inline code that opens the file; a script given a path uses it
            code = code_of(c) or ""
            texts = [code] + code_candidates(c, code, heredocs=False)
            files = [m.group(3) for t in texts for m in OPEN_LITERAL.finditer(t)]
            for t in texts:  # perl/ruby backticks run a shell command: `cat .env`
                for m in re.finditer(r"`([^`]+)`", t):
                    for inner in shellparse.all_commands(m.group(1)):
                        r = inner.argv and secret_source(inner, cwd)
                        if r:
                            return name + " running " + r
        else:
            files = shellparse.positional(args, GREP_VALUE if name in GREP_NAMES else ())
            if name in GREP_NAMES and not any(a in ("-e", "--regexp", "-f", "--file") for a in args):
                files = files[1:]  # the first one is the pattern
        for f in files:
            if secret_path(f, cwd):
                hint = " (use `kubectl config get-contexts`)" if re.search(r"\.kube/config$|kubeconfig$", f) else ""
                return name + " of secret file " + os.path.basename(f) + hint
    return None


DOCKER_GLOBAL_VALUE = {"-f", "--file", "-p", "--project-name", "--env-file", "--profile", "--project-directory",
                       "--context", "-H", "--host", "-c", "--config", "-l", "--log-level"}
DOCKER_EXEC_VALUE = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--detach-keys",
                     "--index"}


def container_exec_remote(name, args):
    """The command `docker [compose] exec … <container> <cmd…>` runs, else None."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in DOCKER_GLOBAL_VALUE else 1
    rest = args[i:]
    if name.endswith("compose"):
        rest = ["compose"] + rest
    if rest[:1] == ["compose"]:
        rest = rest[1:]
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if rest[i] in DOCKER_GLOBAL_VALUE else 1
        rest = rest[i:]
    if rest[:1] != ["exec"] and rest[:2] != ["container", "exec"]:
        return None
    rest = rest[2:] if rest[0] == "container" else rest[1:]
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        if "=" not in rest[i] and rest[i] in DOCKER_EXEC_VALUE:
            i += 2
        else:
            i += 1
    return rest[i + 1 :] if i < len(rest) else None


HELM_VALUE_OPTS = {"-n", "--namespace", "--kube-context", "--kubeconfig", "--revision", "-o", "--output",
                   "--template"}
COMPOSE_CONFIG_SAFE = {"--no-interpolate", "--services", "--volumes", "--images", "--profiles", "--networks",
                       "-q", "--quiet", "--hash", "--variables"}


def var_names(c):
    """Variables `c` expands in its own words (not inside $(…), not `${#X}`
    or `${X:+…}`)."""
    text = c.text
    for _ in range(4):
        text = re.sub(r"\$\([^()]*\)|`[^`]*`", "", text)
    text = re.sub(r"^(\s*[A-Za-z_]\w*=\S*\s+)*\S+", "", text)
    texts = [text]
    if c.name in shellparse.INTERPRETERS:
        main = code_of(c) or ""
        texts = [main] + code_candidates(c, main, heredocs=False)  # each on its own, never joined
    out = set()
    for text in texts:
        text = re.sub(r"'[^']*'", "", text) if c.name not in ("awk", "gawk") else text
        out |= set(re.findall(r"\$([A-Za-z_]\w*)", text))
        out |= set(re.findall(r"\$\{([A-Za-z_]\w*)(?!\w)(?!:?[+?])", text))
    return out


def grep_patterns(p):
    args = p.argv[1:]
    pats = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-e", "--regexp")]
    if not pats:
        pos = shellparse.positional(args, GREP_VALUE)
        pats = pos[:1]
    return pats


def names_only_stage(p):
    """A pipe stage that keeps only `NAME` of `NAME=value` lines, or counts:
    `cut -d= -f1`, `sed 's/=.*//'`, `awk -F= '{print $1}'`, `grep -o '^[A-Z_]*'`,
    `grep -c|-l|-q`, `wc`."""
    args = p.argv[1:]
    if p.name in HASHERS and not (p.name == "md5" and not is_sink(p)):
        return True
    if p.name == "cut" and (shellparse.opt(args, "-d") == "=" or "-d=" in args) and (
            shellparse.opt(args, "-f") == "1" or "-f1" in args):
        return True
    if p.name in ("sed", "gsed"):
        scripts = [a for a in args if not a.startswith("-")]
        return bool(scripts) and all(re.fullmatch(r"s(.)=\.\*\1\1g?", x) for x in scripts[:1])
    if p.name in ("awk", "gawk"):
        sep, progs, i = None, [], 0
        while i < len(args):
            a = args[i]
            if a == "-F" and i + 1 < len(args):
                sep, i = args[i + 1], i + 2
                continue
            if a.startswith("-F"):
                sep = a[2:]
            elif not a.startswith("-"):
                progs.append(a)
            i += 1
        prog = re.sub(r"\s+", "", progs[0]) if progs else ""
        return sep == "=" and prog in ("{print$1}", "{print$1;}")
    if p.name in GREP_NAMES:
        return grep_quiet(args) or grep_names_only(args)
    return False


def grep_filter(c):
    """For a dump piped into grep: True when the grep keeps only lines that
    can't be credentials (`| grep -i path`, names only), False when it looks
    for them (`| grep -i token`), None when nothing filters it."""
    if any(p.name == "tee" and any(TTY.match(a) for a in p.argv[1:]) for p in c.pipe_next):
        return False
    if any(names_only_stage(p) for p in c.pipe_next):
        return True  # `env | grep -i token | cut -d= -f1`: names or a count
    for p in c.pipe_next:
        if p.name in GREP_NAMES and not any(a in ("-v", "--invert-match") for a in p.argv[1:]):
            if grep_names_only(p.argv[1:]):
                return True
            return not any(SECRET_WORDS.search(x) for x in grep_patterns(p))
        if p.name == "cut" and (shellparse.opt(p.argv[1:], "-d") == "=" or "-d=" in p.argv) and (
                shellparse.opt(p.argv[1:], "-f") == "1" or "-f1" in p.argv):
            return True
    return None


def local_secret_print(c, loop_vars=()):
    """Reason when `c` prints the agent's own credentials: an unfiltered
    env/printenv dump, one grepped for token|key|secret|pass, `printenv
    GH_TOKEN`, or `echo $GH_TOKEN`. Assumes stdout is not contained."""
    name, args = c.name, c.argv[1:]
    if name == "printenv" and shellparse.positional(args):
        hit = [a for a in shellparse.positional(args) if SECRET_VAR.search(a)]
        return ("printenv " + hit[0]) if hit else None
    if name in shellparse.INTERPRETERS:
        main = code_of(c) or ""
        for code in [main] + code_candidates(c, main, heredocs=False):
            code = re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "''", code)  # text in literals is data
            if LOCAL_ENV_CODE.search(code):
                return "inline code printing the environment"
        return None
    if name in ("env", "printenv", "export", "set", "declare", "typeset"):
        if not env_dump(c):
            return None
        f = grep_filter(c)
        if f is True:
            return None
        return name + (" dump of the environment" if f is None else " of the environment grepped for credentials")
    if prints_vars(c):
        hit = sorted(n for n in var_names(c) if SECRET_VAR.search(n) and n not in loop_vars)
        if hit:
            return c.name + " of $" + hit[0]
    return None


OPEN_LITERAL = re.compile(
    r"(open|Path|read_text|readFileSync|load_dotenv|dotenv_values|File\.read|IO\.read)\s*\(\s*(r|f)?['\"]([^'\"\n]+)['\"]"
)


def grep_quiet(args):
    return any(a in GREP_QUIET or re.fullmatch(r"-[a-zA-Z]*[qclL][a-zA-Z]*", a) for a in args)


def grep_names_only(args):
    """`grep -o '^[A-Z_]*=' .env`: prints variable names, never values."""
    if not any(a in ("-o", "--only-matching") or re.fullmatch(r"-[a-zA-Z]*o[a-zA-Z]*", a) for a in args):
        return False
    pats = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-e", "--regexp")]
    if not pats:
        pos = shellparse.positional(args)
        pats = pos[:1]
    return bool(pats) and all(re.fullmatch(r"\^?[A-Za-z0-9_\[\]()|*+?\\-]*=?", p) for p in pats)


# ---------------------------------------------------------------- prod


def kube_current_context():
    try:
        out = subprocess.run(  # noqa: S603,S607 — fixed argv
            ["kubectl", "config", "current-context"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _search_any(patterns, value):
    for p in patterns:
        try:
            if re.search(p, value, re.I):
                return True
        except re.error:
            continue
    return False


def is_prod(value, cfg):
    if not value or "$" in value:
        return False
    return _search_any(PROD_NAME + setting(cfg, "prod_patterns"), value)


def is_prod_host(host, cfg):
    if host.lower() in {h.lower() for h in setting(cfg, "prod_hosts")}:
        return True
    if _search_any(setting(cfg, "prod_patterns"), host):
        return True
    return any(_search_any(PROD_NAME, label) for label in host.split("."))


def non_prod_ns(ns, cfg):
    return bool(ns) and "$" not in ns and _search_any(setting(cfg, "non_prod_namespace_patterns"), ns)


def dry_run(args):
    for i, a in enumerate(args):
        if a == "--dry-run":
            nxt = args[i + 1] if i + 1 < len(args) else ""
            return nxt != "none"
        if a.startswith("--dry-run="):
            return a.split("=", 1)[1] != "none"
    return False


def terraform_prod(dirpath, workspace, varfiles, cfg):
    pats = setting(cfg, "terraform_prod_patterns")
    for v in [dirpath, workspace] + varfiles:
        if v and _search_any(pats, v):
            return True
    if workspace and _search_any(PROD_NAME, workspace):
        return True
    for vf in varfiles:
        stem = re.sub(r"(\.auto)?\.tfvars(\.json)?$", "", os.path.basename(vf))
        if _search_any(PROD_NAME, stem):
            return True
    if any(_search_any(PROD_NAME, part) for part in _parts(dirpath or "")):
        return True
    # A clone of the prod root in a scratch dir still has the prod backend.
    backend = setting(cfg, "terraform_prod_backend_patterns")
    if backend and dirpath:
        try:
            for name in sorted(os.listdir(dirpath))[:200]:
                if name.endswith(".tf"):
                    with open(os.path.join(dirpath, name), errors="ignore") as f:
                        if _search_any(backend, f.read(200_000)):
                            return True
        except OSError:
            pass
    return False


def kube_target(c, args, ctx_flag, cfg, shell_vars, line):
    """(prod?, why) for the cluster a kubectl/helm call talks to. A context
    switched earlier in the line, a --kubeconfig/KUBECONFIG, or a context taken
    from a variable or $(…) is unknown, and unknown counts as prod."""
    ctx = shellparse.opt(args, ctx_flag)
    ns = shellparse.opt(args, "-n", "--namespace")
    if non_prod_ns(ns, cfg):
        return False, None
    if is_prod(ns, cfg):
        return True, ns
    if is_prod(ctx, cfg):
        return True, ctx
    if line.get("ctx_switched"):
        return True, "a context switched earlier in this command"
    if shellparse.opt(args, "--kubeconfig") is not None or "KUBECONFIG" in c.assigns or "KUBECONFIG" in shell_vars:
        return True, "an unknown kubeconfig"
    if ctx is not None and re.search(r"[$`]", ctx):
        return True, "a context from a variable"
    if ctx is None:
        cur = kube_current_context()
        if is_prod(cur, cfg):
            return True, "current context " + cur
    return False, None


# One list of write statements for every SQL/Mongo client (DB_WRITE), also
# for anything sent through a tunnel (redis-cli goes through redis_write).
# `copy … from` / `\copy … from` load data; `copy … to` is an export (a read).
DB_WRITE = re.compile(
    r"\b(insert|update|delete|alter|drop|truncate|create|grant|revoke|upsert)\b"
    r"|(?:^|;)\s*(?:vacuum|reindex|cluster)\b"  # statement start: `cluster` is also a host or column name
    r"|\\?\bcopy\s+[\w.\"]+(?:\s*\([^)]*\))?\s+from\b|\brefresh\s+materialized\b|\b(replace|merge)\s+into\b|\bload\s+data\b"
    r"|\.(insert|update|delete|replace)(One|Many)\s*\(|\.drop(Database)?\s*\(|findOneAnd(Update|Delete|Replace)"
    r"|\\(?:i|ir|include|include_relative)\b|(?:^|;)\s*(?:source|\\\.)\s",  # runs a script we cannot read
    re.I | re.M)
REDIS_WRITE = {
    "set", "setex", "setnx", "psetex", "mset", "msetnx", "getset", "getdel", "getex", "append", "setrange",
    "incr", "incrby", "incrbyfloat", "decr", "decrby", "del", "unlink", "expire", "pexpire", "expireat",
    "pexpireat", "persist", "rename", "renamenx", "move", "copy", "restore", "migrate", "flushall", "flushdb",
    "swapdb", "hset", "hsetnx", "hmset", "hdel", "hincrby", "hincrbyfloat", "lpush", "rpush", "lpushx",
    "rpushx", "lpop", "rpop", "lset", "lrem", "ltrim", "linsert", "lmove", "blmove", "rpoplpush", "brpoplpush",
    "blpop", "brpop", "lmpop", "blmpop", "sadd", "srem", "spop", "smove", "sinterstore", "sunionstore",
    "sdiffstore", "zadd", "zrem", "zincrby", "zpopmin", "zpopmax", "bzpopmin", "bzpopmax", "zmpop", "bzmpop",
    "zremrangebyscore", "zremrangebyrank", "zremrangebylex", "zunionstore", "zinterstore", "zdiffstore",
    "zrangestore", "xadd", "xdel", "xtrim", "xgroup", "xack", "xclaim", "xautoclaim", "pfadd", "pfmerge",
    "geoadd", "setbit", "bitop", "bitfield", "eval", "evalsha", "fcall", "function", "publish",
    "spublish", "shutdown", "replicaof", "slaveof", "failover", "debug", "module", "bgrewriteaof", "save",
    "bgsave", "sort",
}
REDIS_READ_SUB = {"function": {"list", "stats", "dump"}, "debug": {"object"}}  # reads of a write verb
REDIS_WRITE_SUB = {"config": {"set", "rewrite", "resetstat"}, "script": {"flush", "load", "kill"},
                   "acl": {"setuser", "deluser", "load", "save"}, "client": {"kill", "pause", "no-evict"},
                   "cluster": {"reset", "failover", "forget", "addslots", "delslots", "meet", "setslot",
                               "flushslots", "replicate"}}
REDIS_VALUE_OPTS = {"-h", "-p", "-s", "-a", "-u", "-n", "-r", "-i", "-d", "--user", "--pass", "--askpass",
                    "--cacert", "--cacertdir", "--cert", "--key", "--sni", "--tls-ciphers", "--tls-ciphersuites",
                    "--rdb", "--functions-rdb", "--pattern", "--count", "--quoted-pattern", "--memkeys-samples",
                    "--eval", "--hotkeys", "-t", "--pipe-timeout", "--resp"}
# Short options per client: `stmt` letters take the statement text (psql -c,
# mysql -e, sqlcmd -Q/-q; `psql -q` is --quiet and takes none), `file` letters
# a script path (psql -f, sqlcmd -i), `val` letters a connection value that is
# never SQL (a host such as `app.cluster-ro.rds…`, user, database), `attached`
# letters only an attached value (`mysql -pSECRET`; a bare -p takes none).
DB_SHORT = {
    "psql": {"stmt": "c", "file": "f", "val": "hpUdoPFLTv", "attached": ""},
    "mysql": {"stmt": "e", "file": "", "val": "hPuDS", "attached": "p"},
    "mariadb": {"stmt": "e", "file": "", "val": "hPuDS", "attached": "p"},
    "sqlcmd": {"stmt": "Qq", "file": "i", "val": "SUPdohltvwWHKNmaxy", "attached": ""},
    "cqlsh": {"stmt": "e", "file": "f", "val": "upk", "attached": ""},
    "mongosh": {"stmt": "", "file": "", "val": "", "attached": ""},
    "mongo": {"stmt": "", "file": "", "val": "", "attached": ""},
}
DB_SHORT_DEFAULT = {"stmt": "ce", "file": "", "val": "hpUdouPDSFLT", "attached": ""}
STATEMENT_LONG = {"--command", "--execute", "--eval", "--query", "--sql"}
CONN_LONG = {"--host", "--port", "--user", "--username", "--dbname", "--database", "--password", "--socket",
             "--output", "--file", "--pset", "--set", "--variable", "--server", "--protocol", "--default-character-set"}


def parse_db_args(args, name="psql", spec=None):
    """(statement text, script files) of a DB client call. The text has one
    statement per line: values of the statement options (also inside a
    short-flag cluster: `-tAc`, `-Xqc`, `-ve`, `-NBe`) plus every argument that
    is not the value of a connection option, so a form we do not parse fails
    closed. The files are the scripts it runs (`-f m.sql`, `-1f m.sql`,
    `-fm.sql`, `--file=m.sql`, a mongosh `script.js`)."""
    spec = spec or DB_SHORT.get(name, DB_SHORT_DEFAULT)
    out, files, i = [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a.startswith("--"):
            opt, eq, val = a.partition("=")
            if opt == "--file":
                if eq:
                    files.append(val)
                elif i < len(args):
                    files.append(args[i])
                    i += 1
            elif opt in CONN_LONG:
                i += 0 if eq else 1
            elif opt in STATEMENT_LONG:
                if eq:
                    out.append(val)
                elif i < len(args):
                    out.append(args[i])
                    i += 1
            else:
                out.append(a)
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                rest = a[k + 1:]
                if ch in spec["stmt"] or ch in spec["file"]:
                    target = out if ch in spec["stmt"] else files
                    if rest:
                        target.append(rest)
                    elif i < len(args):
                        target.append(args[i])
                        i += 1
                    break
                if ch in spec["attached"]:
                    break
                if ch in spec["val"]:
                    if not rest:
                        i += 1  # the value is the next argument
                        if name == "sqlcmd" and ch in "Wx" and "W" in spec["val"]:
                            # `-W`/`-x` stay value letters as on main (the next token is swallowed, so a
                            # `-v` value is still scanned as a positional); a real `-W`/`-x` takes no
                            # value, so also scan the rest of the line with them valueless (adds denies only)
                            vl = dict(spec, val=spec["val"].replace("W", "").replace("x", ""))
                            so, sf = parse_db_args(args[i - 1:], name, vl)
                            out.append(so)
                            files.extend(sf)
                    break
        elif name in ("mongosh", "mongo") and a.endswith(".js"):
            files.append(a)
        else:
            out.append(a)
    return "\n".join(out), files


def statement_args(args, name="psql"):
    return parse_db_args(args, name)[0]


DB_CLIENTS = {"psql", "mysql", "mariadb", "mongosh", "mongo", "redis-cli", "pg_restore", "sqlcmd", "cqlsh"}


def tunnel_write(c):
    """A write that can travel through a port-forward or proxy opened earlier."""
    name, args = c.name, c.argv[1:]
    if name == "curl":
        method = (shellparse.opt(args, "-X", "--request") or "").upper()
        data = any(re.match(r"-(d|F|T)$|--(data|json|form|upload-file)", a) for a in args)
        return method in ("POST", "PUT", "PATCH", "DELETE") or (data and method != "GET")
    if name in DB_CLIENTS:
        texts = [c.heredoc() or "", c.herestring() or ""]
        if name == "redis-cli":
            write = redis_write(c, texts)
        else:
            write = any(DB_WRITE.search(t) for t in [statement_args(args, name)] + texts)
        return (name == "pg_restore" or write or "-f" in args or "--file" in args
                or bool(parse_db_args(args, name)[1]) or any(op == "<" for op, _fd, _t in c.redirects))
    return False


def context_switch(c):
    """`kubectl config use-context|set-context --current`, `kubectx <ctx>`,
    `kubens <ns>`, `gcloud container clusters get-credentials`: after these,
    later kubectl/helm calls in the same command talk to an unknown cluster."""
    name, args = c.name, c.argv[1:]
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        return verb == "config" and (rest[:1] in (["use-context"], ["use"]) or (
            rest[:1] == ["set-context"] and "--current" in args))
    if name in ("kubectx", "kubens"):
        pos = [a for a in args if not a.startswith("-")]
        return bool(pos) or "-" in args
    if name == "gcloud":
        pos = shellparse.positional(args, GCLOUD_VALUE_OPTS)
        return pos[:3] == ["container", "clusters", "get-credentials"]
    return False


DB_URI = re.compile(r"(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|rediss?)://(?:[^@/\s]*@)?([^:/?\s,]+)", re.I)


DB_HOST_ENV = ("PGHOST", "PGHOSTADDR", "PGSERVICE", "MYSQL_HOST", "DATABASE_URL", "MONGODB_URI",
               "MONGO_URL", "REDIS_URL", "REDIS_HOST")


def db_prod_target(c, cfg, shell_vars=None):
    """The prod host (or $PROD_* variable) a DB client connects to, else None.
    Reads -h/--host/URIs/host= in the args and PGHOST=, MYSQL_HOST=,
    DATABASE_URL=… set in front of it or earlier in the command."""
    args = c.argv[1:]
    hosts = []
    env = dict(shell_vars or {}, **c.assigns)
    for k in DB_HOST_ENV:
        v = env.get(k)
        if v:
            found = DB_URI.findall(v)
            hosts += found or [v]
    for i, a in enumerate(args):
        if a in ("-h", "--host") and i + 1 < len(args):
            hosts.append(args[i + 1])
        elif a.startswith("--host="):
            hosts.append(a.split("=", 1)[1])
        elif re.fullmatch(r"-h[A-Za-z0-9.-]+\.[A-Za-z0-9.-]+", a):
            hosts.append(a[2:])  # mysql -hdb.example
        hosts += DB_URI.findall(a)
        hosts += re.findall(r"(?:^|\s)host=([^\s'\"]+)", a)
    for h in hosts:
        h = h.split(",")[0].split(":")[0]
        if h and "$" not in h and is_prod_host(h, cfg):
            return h
    for a in args + list(c.assigns.values()):
        for v in re.findall(r"\$\{?([A-Za-z_]\w*)", a):
            if re.search(r"(^|_)PROD(UCTION)?(_|$)", v, re.I):
                return "$" + v
    return None


def redis_line_write(words):
    """True when a redis command (its words) writes."""
    if not words:
        return False
    cmd = words[0].lower()
    if len(words) > 1 and words[1].lower() in REDIS_READ_SUB.get(cmd, ()):
        return False
    if cmd in REDIS_WRITE:
        return cmd != "sort" or any(w.lower() == "store" for w in words[1:])
    subs = REDIS_WRITE_SUB.get(cmd)
    return bool(subs) and len(words) > 1 and words[1].lower() in subs


def redis_write(c, texts):
    """redis-cli: the command in its arguments, or each line fed on stdin."""
    args = c.argv[1:]
    if "--pipe" in args or "--eval" in args or any(a.startswith("--eval=") for a in args):
        return True
    pos = shellparse.positional(args, REDIS_VALUE_OPTS)
    if pos:
        return redis_line_write(pos)
    for t in texts:
        for ln in t.splitlines():
            try:
                words = shlex.split(ln, comments=False)
            except ValueError:
                words = ln.split()
            if redis_line_write(words):
                return True
    return False


def db_write(c, cwd, upstream=()):
    """True when a DB client call carries a write statement (args, heredoc,
    here-string, -f file, `<` file, or SQL piped in by echo/printf/cat). An
    unreadable script, or SQL from any other producer, counts as a write."""
    args = c.argv[1:]
    stmt, files = parse_db_args(args, c.name)
    texts = [stmt, c.heredoc() or "", c.herestring() or ""]
    for u in upstream:
        texts += [u.heredoc() or "", u.herestring() or ""]
        uargs = u.argv[1:]
        if u.name in ("echo", "printf"):
            texts.append(" ".join(uargs))
        elif u.name in ("cat", "tac", "head", "tail", "sed", "grep", "sort", "tr"):
            for f in shellparse.positional(uargs):
                try:
                    with open(shellparse.resolve(f, cwd), errors="ignore") as fh:
                        texts.append(fh.read(500_000))
                except OSError:
                    return True
            if u.name != "cat":
                texts.append(" ".join(uargs))
        else:
            return True  # `gunzip -c dump.sql.gz | psql`: unknown SQL
    files += [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-f", "--file") and args[i + 1] not in files]
    files += [t for op, _fd, t in c.redirects if op == "<"]
    for f in files:
        try:
            with open(shellparse.resolve(f, cwd), errors="ignore") as fh:
                texts.append(fh.read(500_000))
        except OSError:
            return True
    if c.name == "pg_restore":
        return True
    if c.name == "redis-cli":
        return redis_write(c, texts[1:])
    return any(DB_WRITE.search(t) for t in texts)


CLOUD_SQL_PROXY = {"cloud-sql-proxy", "cloud_sql_proxy"}


def cloud_sql_prod(c, cfg):
    """The prod Cloud SQL instance a proxy or `gcloud sql connect` opens, else None.
    Instance names look like project:region:instance (v1: -instances=…=tcp:5432)."""
    args = c.argv[1:]
    if c.name in CLOUD_SQL_PROXY:
        cands = [a.split("=", 1)[1] if a.startswith("-") and "=" in a else a for a in args
                 if not a.startswith("-") or re.match(r"-{1,2}instances?=", a)]
    elif c.name == "gcloud":
        pos = [p for p in shellparse.positional(args, GCLOUD_VALUE_OPTS | {"--user", "--database", "--port"})
               if p not in ("alpha", "beta")]
        if pos[:2] != ["sql", "connect"] or len(pos) < 3:
            return None
        cands = pos[2:3]
    else:
        return None
    for cand in cands:
        for inst in cand.split(","):
            inst = inst.split("=", 1)[0].split("?", 1)[0]
            if inst and (is_prod(inst, cfg) or is_prod(inst.split(":")[-1], cfg)):
                return inst
    return None


def prod_reason(c, cfg, cwd, shell_vars, tf, line=None, upstream=()):
    """(kind, reason) when `c` writes to prod/IAM or applies terraform, else None.
    `line` carries what earlier commands in the same line did (context switch,
    a prod port-forward)."""
    line = {} if line is None else line
    name, args = c.name, c.argv[1:]
    if name in setting(cfg, "read_only_wrappers"):
        return None
    if line.get("tunnel") and tunnel_write(c):
        return "prod", name + " write through " + line["tunnel"]
    if context_switch(c):
        line["ctx_switched"] = True
        return None
    inst = cloud_sql_prod(c, cfg)
    if inst and not line.get("ro_wrapper"):
        line["tunnel"] = "a Cloud SQL connection to " + inst
        return "prod", ("gcloud sql connect" if name == "gcloud" else name) + " to prod instance " + inst + (
            " (read-only queries go through prod-ro.sh)")
    if name in DB_CLIENTS:
        host = db_prod_target(c, cfg, shell_vars)
        if host and db_write(c, cwd, upstream):
            return "prod", name + " write to " + host
        return None
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        if verb in ("port-forward", "proxy"):
            hit, why = kube_target(c, args, "--context", cfg, shell_vars, line)
            if hit:
                line["tunnel"] = "a kubectl " + verb + " to " + why
            return None
        write = verb in KUBECTL_WRITE or (verb == "rollout" and rest[:1] and rest[0] in ROLLOUT_WRITE)
        if not write or dry_run(args):
            return None
        kind = "prod-exec" if verb == "exec" else "prod"
        if line.get("tunnel"):
            return kind, "kubectl " + verb + " after " + line["tunnel"]
        hit, why = kube_target(c, args, "--context", cfg, shell_vars, line)
        if hit and verb == "exec":
            ro = exec_read_only(c, shell_vars)
            if ro:  # logged only: the observe log shows what the route lets through
                return "exec-allowed", "read-only: " + ro
            if _SQL_TOO_LONG_HIT[0]:
                return kind, "kubectl exec in " + why + ": " + SQL_TOO_LONG
        return (kind, "kubectl " + verb + " in " + why) if hit else None
    if name == "helm":
        pos = shellparse.positional(args, {"-n", "--namespace", "--kube-context", "-f", "--values", "--set",
                                           "--version", "--kubeconfig"})
        if not pos or pos[0] not in HELM_WRITE or dry_run(args):
            return None
        hit, why = kube_target(c, args, "--kube-context", cfg, shell_vars, line)
        return ("prod", "helm " + pos[0] + " in " + why) if hit else None
    if name == "gcloud":
        hit = next((a for a in args if IAM_WRITE.match(a)), None)
        return ("prod", "gcloud " + hit) if hit else None
    if name == "gh" or name == "curl":
        hit = repo_rules_write(c, cwd)
        if hit:
            return "prod", hit
    if name in ("terraform", "tofu", "terragrunt"):
        chdir = next((a.split("=", 1)[1] for a in args if a.startswith("-chdir=")), None)
        pos = shellparse.positional([a for a in args if not a.startswith("-chdir=")], {"-var-file", "-var", "-target"})
        dirpath = shellparse.resolve(chdir, cwd) if chdir else cwd
        if pos[:2] in (["workspace", "select"], ["workspace", "new"]) and len(pos) > 2:
            tf["ws"] = pos[2]
            return None
        if not (pos[:1] in (["apply"], ["destroy"]) or pos[:2] == ["run-all", "apply"]):
            return None
        ws = c.assigns.get("TF_WORKSPACE") or shell_vars.get("TF_WORKSPACE") or tf.get("ws")
        if not ws:
            try:
                with open(os.path.join(dirpath, ".terraform", "environment")) as f:
                    ws = f.read().strip()
            except OSError:
                ws = None
        varfiles = []
        for i, a in enumerate(args):
            if a.startswith("-var-file="):
                varfiles.append(a.split("=", 1)[1])
            elif a == "-var-file" and i + 1 < len(args):
                varfiles.append(args[i + 1])
        what = name + " " + ("run-all apply" if pos[0] == "run-all" else pos[0])
        if terraform_prod(dirpath, ws, varfiles, cfg):
            return "prod", what + " in prod (" + (ws or os.path.basename(dirpath)) + ")"
        return "terraform", what + " outside prod (logged)"
    if name == "curl":
        method = (shellparse.opt(args, "-X", "--request") or "").upper()
        has_data = any(
            a in ("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form", "--json", "-T", "--upload-file")
            or re.match(r"--(data|json|form)", a)
            for a in args
        )
        if method in ("POST", "PUT", "PATCH", "DELETE") or (has_data and method != "GET"):
            for a in args:
                m = re.match(r"^(?:https?://)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost)(?::\d+)?(/|$)", a)
                if m and not a.startswith("-") and is_prod_host(m.group(1), cfg):
                    return "prod", "curl " + (method or "POST") + " to " + m.group(1)
        return None
    return None


# Branch protection and rulesets are the server-side floor the merge guards
# rely on: changing or removing them is an Ask-tier change (inbox token).
REPO_RULES = re.compile(
    r"(?:^|/)(repos/[^/\s]+/[^/\s]+/branches/[^/\s]+/protection(?:/[^\s?]*)?"
    r"|(?:repos/[^/\s]+/[^/\s]+|orgs/[^/\s]+|enterprises/[^/\s]+)/rulesets(?:/[^\s?]*)?)(?:\?|$)")


RULES_MUTATION = re.compile(r"\b(?:create|update|delete)(?:BranchProtectionRule|RepositoryRuleset)\b")


CURL_DATA = ("-d", "--data", "--data-binary", "--data-raw", "--data-urlencode", "--json")


def graphql_texts(c, cwd):
    """The query text of a `gh api graphql` / `curl …/graphql` call: its
    arguments plus the files behind `-F query=@file`, `--input file` and
    `-d @file`. None when it cannot be read: an unreadable file, or a query
    built at run time (`query="$(…)"`, backticks)."""
    args = c.argv[1:]
    texts, files, dyn = list(args), [], lambda t: "$(" in t or "`" in t
    for i, a in enumerate(args):
        nxt = args[i + 1] if i + 1 < len(args) else ""
        if c.name == "gh":
            if a == "--input" and nxt:
                files.append(nxt)
            elif a.startswith("--input="):
                files.append(a.split("=", 1)[1])
            elif "=@" in a:
                files.append(a.split("=@", 1)[1])
            # `-f query=…`, `-fquery=…`, `-Fquery=…`, `--field=query=…`, `--raw-field=query=…`
            field = nxt if a in ("-f", "-F", "--field", "--raw-field") else (
                a.split("=", 1)[1] if re.match(r"--(raw-)?field=", a) else
                a[2:] if re.match(r"-[fF][^-]", a) else a)
            if field.startswith("query=") and dyn(field):
                return None
        else:
            if a in ("-T", "--upload-file") and nxt:
                files.append(nxt)
                continue
            if a.startswith("--upload-file="):
                files.append(a.split("=", 1)[1])
                continue
            if re.match(r"-T.", a) and not a.startswith("--"):
                files.append(a[2:])
                continue
            long_opt = a.partition("=")[0]
            val = nxt if a in CURL_DATA or a in ("-F", "--form") else (
                a.split("=", 1)[1] if long_opt in CURL_DATA or long_opt == "--form"
                else a[2:] if re.match(r"-[dF].", a) else None)
            if val is None:
                continue
            if dyn(val):
                return None
            if a in ("-F", "--form") or long_opt == "--form" or a.startswith("-F"):
                m = re.match(r"[^=]*=[@<](.*)", val, re.S)  # `name=@file`, `name=<file`
                if m:
                    files.append(m.group(1).split(";")[0])
            elif "urlencode" in a:
                # `@file`, `name@file` (a `name=text@x` value is text)
                m = re.match(r"(?:[^=@]*)@(.*)", val, re.S)
                if m:
                    files.append(m.group(1))
            elif val.startswith("@"):
                files.append(val[1:])
    for f in files:
        try:
            with open(shellparse.resolve(f, cwd or os.getcwd()), errors="ignore") as fh:
                texts.append(fh.read(500_000))
        except OSError:
            return None
    return texts


def is_graphql_call(c):
    args = c.argv[1:]
    return any(a.strip("/") == "graphql" or a.split("?")[0].rstrip("/").endswith("api.github.com/graphql")
               for a in args)


def graphql_rules_write(c, cwd):
    texts = graphql_texts(c, cwd)
    if texts is None:
        return c.name + " graphql with a query that cannot be read (file or run-time text; it may change " \
            "branch protection or rulesets: Ask tier)"
    hit = RULES_MUTATION.search("\n".join(texts))
    if hit:
        return c.name + " graphql " + hit.group(0) + " (branch protection and rulesets are repo settings: Ask tier)"
    return None


CURL_SHORT_VALUE = "AbcCdDeEFHKmoPQrtTuUwxXyYz"  # curl short options that take a value


def curl_short_data(a):
    """`-Tfile`, `-dX`, `-Fa=b`, `-sT`, `-sd@f`: a short-flag cluster that sends a body."""
    if not re.match(r"-[A-Za-z]", a):
        return False
    for ch in a[1:]:
        if ch in "dFT":
            return True
        if ch in CURL_SHORT_VALUE:
            return False  # the rest of the cluster is this option's value
    return False


def repo_rules_write(c, cwd=None):
    """`gh api -X DELETE repos/o/r/branches/main/protection`, PATCH/DELETE on
    rulesets, the same through curl to api.github.com, or a GraphQL mutation
    of a branch protection rule or ruleset."""
    args = c.argv[1:]
    if c.name == "gh":
        if gh_sub(c.argv)[:1] != ["api"]:
            return None
        if is_graphql_call(c):
            return graphql_rules_write(c, cwd)
        method = ""
        for i, a in enumerate(args):
            if a in ("-X", "--method") and i + 1 < len(args):
                method = args[i + 1]
            elif a.startswith("--method="):
                method = a.split("=", 1)[1]
            elif a.startswith("-X") and len(a) > 2:
                method = a[2:]
        fields = any(re.match(r"-[fF]$|-[fF].|--(raw-)?field\b|--input\b", a) for a in args)
        method = method.upper() or ("POST" if fields else "GET")
        endpoints = shellparse.positional(args, {"-X", "--method", "-H", "--header", "-f", "-F", "--field",
                                                 "--raw-field", "--input", "-q", "--jq", "-t", "--template",
                                                 "--hostname", "-p", "--preview", "--cache"})
    else:
        if is_graphql_call(c):
            hit = graphql_rules_write(c, cwd)
            if hit:
                return hit
        method = (shellparse.opt(args, "-X", "--request") or "").upper()
        data = any(re.match(r"-(d|F|T)$|--(data|json|form|upload-file)", a) or curl_short_data(a) for a in args)
        method = method or ("POST" if data else "GET")
        endpoints = [re.sub(r"^https?://api\.github\.com/", "", a, flags=re.I)  # hosts are case-insensitive
                     for a in args if "api.github.com/" in a.lower()]
    if method in ("GET", "HEAD"):
        return None
    for e in endpoints:
        m = REPO_RULES.search(e.strip("/"))
        if m:
            return c.name + " " + method + " " + m.group(1) + (
                " (branch protection and rulesets are repo settings: Ask tier)")
    return None


# ---------------------------------------------------------------- anchor


def anchor_ok(anchor, today=None):
    """True when `inbox/<date>.md#<id>` points to an approved inbox line."""
    m = re.fullmatch(r"(?:inbox/)?(\d{4}-\d{2}-\d{2})\.md#([A-Za-z0-9._-]+)", anchor or "")
    if not m:
        return False
    try:
        day = datetime.date.fromisoformat(m.group(1))
    except ValueError:
        return False
    today = today or datetime.date.today()
    if not 0 <= (today - day).days <= ANCHOR_MAX_AGE_DAYS:
        return False
    tag = re.compile(r"#" + re.escape(m.group(2)) + r"(?![A-Za-z0-9._-])")
    try:
        with open(os.path.join(INBOX, m.group(1) + ".md")) as f:
            return any("approved:" in line and tag.search(line) for line in f)
    except OSError:
        return False


# ---------------------------------------------------------------- evaluate


def stderr_contained(c):
    """True when stderr of `c` goes to a file or /dev/null (not the terminal)."""
    dest, at = None, 0
    for i, (op, fd, target) in enumerate(c.redirects):
        if op in ("&>", "&>>") or (op in (">", ">>", ">|") and fd == "2"):
            dest = target
        elif op == ">&" and fd == "2":
            dest, at = ("&1" if target == "1" else target), i
    if dest == "&1":
        # `2>&1 >/dev/null`: stderr keeps the stdout from before the later redirect
        before = copy.copy(c)
        before.redirects = c.redirects[:at]
        return contained(before)
    return bool(dest) and not TTY.match(dest)


def uses_vars(c, names, values, raw_names=False):
    """True when `c` expands one of `names` (not as `${#X}`) or carries one of
    the assigned `values` after expansion."""
    text = c.text
    for _ in range(4):  # $(…) runs its own commands; only what it prints lands here
        text = re.sub(r"\$\([^()]*\)|`[^`]*`", "", text)
    text = re.sub(r"^(\s*[A-Za-z_]\w*=\S*\s+)*\S+", "", text)  # assignments and the command word
    texts = [text] + [t for op, _fd, t in c.redirects if op == "<<<"]
    if c.name in shellparse.INTERPRETERS:
        main = code_of(c) or ""
        texts = [main] + code_candidates(c, main, heredocs=False)  # each on its own, never joined
    for n in names:
        n = n if raw_names else re.escape(n)
        pat = re.compile(r"\$(?:%s\b|\{%s\b)" % (n, n))
        if any(pat.search(t) for t in texts):
            return True
    expanded = " ".join(texts[1:])  # here-strings are stored expanded
    return any(v and len(v) > 3 and v in expanded for v in values)


def sourced_names(paths):
    """Variable names a sourced env file sets, or None when it can't be read."""
    names = set()
    for p in paths:
        try:
            with open(p, errors="ignore") as f:
                text = f.read(200_000)
        except OSError:
            return None
        names.update(re.findall(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=", text, re.M))
    return names


CURL_VALUE_OPTS = {
    "-H", "--header", "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form",
    "-o", "--output", "-u", "--user", "-X", "--request", "-A", "--user-agent", "-e", "--referer",
    "-b", "--cookie", "-c", "--cookie-jar", "-T", "--upload-file", "-w", "--write-out", "-x", "--proxy",
    "-m", "--max-time", "--json", "--url", "-K", "--config", "-E", "--cert", "--key", "--cacert",
    "-r", "--range", "-C", "--continue-at", "-Y", "-y", "-z", "--connect-timeout", "--retry",
}


def verbose_client(c):
    """An HTTP client that echoes the request (headers included) to the terminal:
    curl -v / -sv / -sSv / -vvv / --verbose / --trace*, httpie -v / --verbose /
    --offline / --print with H or B, wget -d / --debug, gh api --verbose."""
    name, args = c.name, c.argv[1:]
    if name == "curl":
        skip = False
        for a in args:
            if skip:
                skip = False
                continue
            if a in CURL_VALUE_OPTS:
                skip = True
                continue
            if a == "--verbose" or a.startswith("--trace"):
                return True
            if re.fullmatch(r"-[A-Za-z0-9#:]*v[A-Za-z0-9#:]*", a):
                return True
        return False
    if name in ("http", "https", "xh", "xhs"):
        if any(a in ("--verbose", "--offline") or re.fullmatch(r"-[A-Za-z]*v[A-Za-z]*", a) for a in args):
            return True
        pr = shellparse.opt(args, "-p", "--print")
        return bool(pr) and bool(re.search(r"[HB]", pr))
    if name == "wget":
        return any(a in ("-d", "--debug") for a in args)
    if name == "gh":
        return gh_sub(c.argv)[:1] == ["api"] and "--verbose" in args
    return False


def prints_vars(c):
    if c.name in VAR_PRINTERS:
        return True
    return verbose_client(c)


COPIERS = {"cp", "mv", "install", "ditto", "rsync", "gcp", "scp"}
# Commands that show a file's content. A file that got a secret earlier (in
# this command or this session) is a secret file for them. Not echo/printf:
# `echo /tmp/x` prints the path, not what the file holds.
SHOWERS = (FILE_READERS | VAR_PRINTERS | {"bat", "view", "vim", "vi", "nano", "emacs", "code", "open", "pbcopy"}) - {
    "echo", "printf", "print", "logger", "env", "printenv", "export", "set", "declare", "typeset"}
DELETERS = {"rm", "unlink", "shred", "trash", "srm"}
TAINT_KEEP = 500
TAINT_MAX_AGE_DAYS = 7


class Taint:
    """Files that hold a secret, oldest first, keyed by realpath so /tmp/x and
    /private/tmp/x (macOS) are one file."""

    def __init__(self, items=()):
        self.d = {}
        for p in items:
            self.d[self.key(p)] = None
        self.changed = False

    @staticmethod
    def key(p):
        try:
            return os.path.realpath(p)
        except (OSError, ValueError):
            return os.path.normpath(p)

    def add(self, p):
        k = self.key(p)
        self.d.pop(k, None)
        self.d[k] = None  # newest last
        self.changed = True

    def update(self, paths):
        for p in paths:
            self.add(p)

    def discard(self, p, tree=False):
        k = self.key(p)
        for x in [x for x in self.d if x == k or (tree and x.startswith(k.rstrip("/") + "/"))]:
            del self.d[x]
            self.changed = True

    def __contains__(self, p):
        return self.key(p) in self.d

    def __bool__(self):
        return bool(self.d)

    def __iter__(self):
        return iter(self.d)

    def newest(self, n=TAINT_KEEP):
        return list(self.d)[-n:]


def copy_dest(c, cwd):
    """(sources, destination file) for a copy or move, else None."""
    args = c.argv[1:]
    if c.name == "dd":
        src = [a[3:] for a in args if a.startswith("if=")]
        dst = [a[3:] for a in args if a.startswith("of=")]
        return (src, shellparse.resolve(dst[-1], cwd)) if src and dst else None
    if c.name not in COPIERS:
        return None
    pos = shellparse.positional(args)
    tdir = shellparse.opt(args, "-t", "--target-directory")
    if tdir:
        srcs, dest = pos, shellparse.resolve(tdir, cwd) + "/"
    elif len(pos) > 1:
        srcs, dest = pos[:-1], pos[-1]
    else:
        return None
    dest_r = shellparse.resolve(dest, cwd)
    if dest.endswith("/") or os.path.isdir(dest_r) or len(srcs) > 1:
        return srcs, [os.path.join(dest_r, os.path.basename(f.rstrip("/"))) for f in srcs]
    return srcs, dest_r


def overwritten(c, cwd):
    """Files `c` replaces wholesale: `>` (not `>>`), tee without -a, cp/mv/dd
    onto them, `truncate -s 0`."""
    out = []
    for op, fd, t in c.redirects:
        if op in (">", ">|", "&>") and (fd or "1") == "1" and t and not t.startswith("&") and t != "/dev/null":
            out.append(shellparse.resolve(t, cwd))
    if c.name == "tee" and not any(a in ("-a", "--append") or re.fullmatch(r"-[a-z]*a[a-z]*", a)
                                   for a in c.argv[1:]):
        out += [shellparse.resolve(a, cwd) for a in shellparse.positional(c.argv[1:])]
    cd = copy_dest(c, cwd)
    if cd:
        out += cd[1] if isinstance(cd[1], list) else [cd[1]]
    if c.name == "truncate" and (shellparse.opt(c.argv[1:], "-s", "--size") or "").strip() == "0":
        out += [shellparse.resolve(a, cwd) for a in shellparse.positional(c.argv[1:], {"-s", "--size", "-r"})]
    return out


def reads_tainted(c, cwd, tainted_files):
    return any(shellparse.resolve(a, cwd) in tainted_files for a in shellparse.positional(c.argv[1:])) or any(
        op == "<" and shellparse.resolve(t, cwd) in tainted_files for op, _fd, t in c.redirects)


def flag_out_file(c, cwd):
    """`gcloud secrets versions access --out-file=<path>`: the value goes to a
    file, not stdout. Returns the path, else None."""
    v = shellparse.opt(c.argv[1:], "--out-file")
    if v and v != "-" and not TTY.match(v):
        return shellparse.resolve(v, cwd)
    return None


XTRACE_SHELL = re.compile(r"(?:^|[\s;&|(])(?:ba|z|da|k)?sh\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*x[A-Za-z]*\b")


def sets_xtrace(c):
    """`set -x`, `set -ex`, `set -o xtrace`: every later command is echoed with
    its expansions, `$(…)` results included."""
    if c.name != "set":
        return False
    args = c.argv[1:]
    return any(re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", a) for a in args) or any(
        a == "-o" and args[i + 1 : i + 2] == ["xtrace"] for i, a in enumerate(args))


def evaluate(command, cfg, cwd=None, tainted_files=None):
    global _EVAL_CWD, _EVAL_COMMAND, _OUTER_LINE_OK
    _EVAL_COMMAND = command
    _OUTER_LINE_OK = None  # set after the parse (outer_line_ok scans the whole input)
    """[(kind, reason)] for each offending simple command.
    kind: self | secret | prod | prod-exec | terraform | exec-allowed (the last two logged only).
    `tainted_files` (a Taint): files that hold a secret (from earlier calls in
    the session). Files this command fills with a secret are added to it; files
    it deletes or overwrites with something else are dropped from it.
    A `coproc` word in any spelling is one `coproc` finding, before any parse
    (#77): the line is denied, so it changes no tainted file."""
    if shellparse.mentions_coproc(command):
        return [("coproc", "the line has a `coproc` word, which this guard does not model (#77)")]
    cmds = shellparse.all_commands(command)  # first parse: raises TooLarge before any full-input scan
    _OUTER_LINE_OK = outer_line_ok(command)
    cwd = cwd or "/"
    found, shell_vars, tf = [], {}, {}
    line = {"ro_wrapper": any(re.search(r"(^|[/\s;&|(])" + re.escape(w) + r"\b", command)
                              for w in setting(cfg, "read_only_wrappers"))}
    if tainted_files is None:
        tainted_files = Taint()
    elif not isinstance(tainted_files, Taint):
        tainted_files = Taint(tainted_files)
    tainted_vars = {}       # NAME -> the $(…) text it was assigned
    env_tainted = False     # `source .env` loaded secrets into the shell
    xtrace = bool(XTRACE_SHELL.search(command))  # `bash -x -c …`
    upstream = {}           # id(command) -> commands piping into it
    secret_flow = set()     # id(command) whose stdin carries a secret
    moved = False           # a cd/pushd came earlier on the line
    # `for KEY in a b`: the loop variable holds the list, not a credential,
    # unless the list comes from a command.
    loop_vars = {m.group(1) for m in re.finditer(r"\bfor\s+([A-Za-z_]\w*)\s+in\b([^;\n]*)", command)
                 if not re.search(r"\$\(|`", m.group(2))}
    for c in cmds:
        for p in c.pipe_next:
            upstream.setdefault(id(p), []).append(c)
    for c in cmds:
        if not c.argv:
            shell_vars.update(c.assigns)
            for _fd, t in c.out_targets():
                if relates(shellparse.resolve(t, cwd)):
                    found.append(("self", "writes " + t))
            continue
        if c.name in ("cd", "pushd"):
            cwd = shellparse.resolve(c.argv[1] if len(c.argv) > 1 else "~", cwd)
            moved = True
            continue
        if sets_xtrace(c):
            xtrace = True
            continue
        fed_secret = any(id(u) in secret_flow for u in upstream.get(id(c), []))
        seg_text = " ".join([c.text] + c.argv + [t for _o, _f, t in c.redirects]
                            + [u.text for u in upstream.get(id(c), [])])
        c.line_vars = shell_vars
        c.after_cd = moved
        _EVAL_CWD = cwd
        reason = self_reason(c, cwd, mentions_guard(seg_text)) or project_settings_bash(
            c, cwd, command, upstream.get(id(c), []))
        if reason:
            found.append(("self", reason))
            continue
        posted = gh_api_posts_file(c, cwd, tainted_files)
        if posted:
            found.append(("secret", posted))
            continue
        src = secret_source(c, cwd)
        if src:
            out_file = flag_out_file(c, cwd)
            if src.startswith("stderr:"):
                if not stderr_contained(c):
                    found.append(("secret", src[7:]))
                    continue
            elif out_file:
                tainted_files.add(out_file)
            elif not contained(c):
                stored = stores_secret(c)
                if stored:
                    found.append(("store", src + " passed to " + stored))
                else:
                    found.append(("secret", src))
                continue
            if xtrace and c.captured in ("assign", "arg"):
                found.append(("secret", src + " under set -x (xtrace prints the expanded value)"))
                continue
            secret_flow.add(id(c))
            tainted_files.update(written_files(c, cwd))
            if c.captured == "assign" and c.parent is not None:
                for k, v in c.parent.assigns.items():
                    if "$(" in v or "`" in v:
                        tainted_vars[k] = v
            if c.captured == "arg" and c.parent is not None and c.parent.name in ASSIGNERS:
                # `export $(grep -v '^#' .env | xargs)`, `export T=$(gh auth token)`
                for a in c.parent.argv[1:]:
                    m = re.match(r"([A-Za-z_]\w*)=", a)
                    if m and ("$(" in a or "`" in a):
                        tainted_vars[m.group(1)] = a.split("=", 1)[1]
                    elif a.startswith("$(") or a.startswith("`"):
                        srcs = [shellparse.resolve(f, cwd) for f in shellparse.positional(c.argv[1:])
                                if secret_path(f, cwd)]
                        names = sourced_names(srcs) if srcs else None
                        if names is None:
                            env_tainted = True
                        else:
                            tainted_vars.update({n: "" for n in names})
        elif c.name in ("source", ".") and any(secret_path(a, cwd) for a in c.argv[1:]):
            names = sourced_names([shellparse.resolve(a, cwd) for a in c.argv[1:] if secret_path(a, cwd)])
            if names is None:
                env_tainted = True  # unreadable: any variable may hold a secret
            else:
                tainted_vars.update({n: "" for n in names})
            continue
        elif copy_dest(c, cwd) and any(secret_path(f, cwd) or shellparse.resolve(f, cwd) in tainted_files
                                       for f in copy_dest(c, cwd)[0]):
            # `cp .env /tmp/e`: the copy holds the secret too
            srcs, dest = copy_dest(c, cwd)
            if isinstance(dest, list):
                tainted_files.update(dest)
            elif TTY.match(dest):
                found.append(("secret", c.name + " of a secret file to the terminal"))
                continue
            else:
                tainted_files.add(dest)
            if c.name == "mv":
                for f in srcs:
                    tainted_files.discard(shellparse.resolve(f, cwd), tree=True)
            continue
        elif tainted_files and c.name in SHOWERS and reads_tainted(c, cwd, tainted_files) and not sed_in_place_quiet(c):
            if not contained(c):
                found.append(("secret", c.name + " of a file holding a secret (copied or written earlier)"))
                continue
            secret_flow.add(id(c))
            tainted_files.update(written_files(c, cwd))
            continue
        elif (tainted_vars or env_tainted) and (prints_vars(c) or xtrace) and not contained(c):
            dump = c.name in ("env", "printenv", "export", "set", "declare", "typeset") and env_dump(c)
            if dump or (env_tainted and uses_vars(c, [r"[A-Za-z_]\w*"], [], raw_names=True)) or uses_vars(
                    c, list(tainted_vars), list(tainted_vars.values())):
                found.append(("secret", c.name + " of a variable holding a secret"
                              + (" (set -x echoes it)" if xtrace and not prints_vars(c) else "")))
                continue
        if c.name == "gh":
            hit = gh_posted_secret_var(c, list(tainted_vars), loop_vars, list(tainted_vars.values()), command)
            if hit:
                found.append(("secret", "gh posts $" + hit + " (a secret) in a body, title or field "
                              "(put the text in a file and use --body-file / --input instead)"))
                continue
        if c.name == "git":
            hit = git_url_store(c, list(tainted_vars), list(tainted_vars.values()))
            if hit:
                found.append(("store", "a secret in " + hit))
                continue
        if xtrace:
            hit = sorted(n for n in var_names(c) if SECRET_VAR.search(n) and n not in loop_vars)
            if hit:
                found.append(("secret", "$" + hit[0] + " expanded under set -x (xtrace prints it)"))
                continue
        if not contained(c):
            leak = local_secret_print(c, loop_vars)
            if leak:
                found.append(("secret", leak))
                continue
        # What this command writes: a secret flowing through a filter or
        # printer taints it (`… | sort > f`, `echo "$T" > f`); a consumer's
        # output (`curl -H "Bearer $T" > resp.json`) and anything else
        # replaces (or deletes) what the file held.
        passes_on = is_filter(c) or c.name in SHOWERS or prints_vars(c)
        if id(c) in secret_flow:
            pass  # a secret source: its outputs were tainted above
        elif passes_on and (fed_secret or (tainted_vars and uses_vars(
                c, list(tainted_vars), list(tainted_vars.values())))):
            secret_flow.add(id(c))
            tainted_files.update(written_files(c, cwd))
        else:
            for f in overwritten(c, cwd):
                tainted_files.discard(f)
        if c.name in DELETERS:
            for a in shellparse.positional(c.argv[1:]):
                tainted_files.discard(shellparse.resolve(a, cwd), tree=True)
        pr = prod_reason(c, cfg, cwd, shell_vars, tf, line, upstream.get(id(c), []))
        if pr:
            kind, reason = pr
            if kind in ("prod", "prod-exec"):
                anchor = c.assigns.get("PROD_WRITE_OK") or shell_vars.get("PROD_WRITE_OK")
                if anchor_ok(anchor):
                    continue
            found.append((kind, reason))
    return found


COARSE_SECRET = re.compile(
    r"kubectl\b.*\bget\s+secrets?\b.*-o\s*=?\s*(yaml|json|jsonpath)"
    r"|kubectl\b.*\bexec\b.*\s--\s.*\b(printenv|env)\b"
    r"|gcloud\b.*\bsecrets\s+versions\s+access"
    r"|\bgh\s+auth\s+token\b|print-(access|identity)-token|config\s+view\s+--raw",
    re.I,
)


def coarse(command):
    """Findings from regexes alone, for when the parser fails."""
    out = []
    if mentions_guard(command) and COARSE_SELF.search(command):
        out.append(("self", "unparsed command writing near a guard file"))
    if re.search(r"install\.sh\b[^\n;&|]*--from-worktree", command) and not re.search(r"\b(CLAUDE_)?HOME=\S", command):
        out.append(("self", "unparsed install.sh --from-worktree"))
    if COARSE_SECRET.search(command):
        out.append(("secret", "unparsed command matching a secret pattern"))
    return out


# ---------------------------------------------------------------- output


def record(data, rec):
    base = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hook": "prod-guard",
        "session": data.get("session_id"),
        "agent_id": data.get("agent_id"),
        "cwd": data.get("cwd"),
    }
    base.update(rec)
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(base, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _taint_path(session):
    if not session or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", str(session)):
        return None
    return os.path.join(STATE, "prod-guard", "tainted-" + str(session) + ".json")


def load_tainted(session):
    """Files that got a secret earlier in this session (`cp .env /tmp/e`,
    `kubectl get secret … > /tmp/s.yaml`): printing them later is a secret print."""
    p = _taint_path(session)
    try:
        with open(p) as f:
            items = json.load(f)
        return Taint(str(x) for x in items if isinstance(x, str))
    except (OSError, ValueError, TypeError):
        return Taint()


def save_tainted(session, files):
    """Keep the newest TAINT_KEEP entries (the file is in insertion order)."""
    p = _taint_path(session)
    if not p:
        return
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            json.dump(files.newest() if isinstance(files, Taint) else list(files)[-TAINT_KEEP:], f)
    except OSError:
        pass


def prune_tainted(now=None):
    """Drop per-session taint files untouched for TAINT_MAX_AGE_DAYS."""
    d = os.path.join(STATE, "prod-guard")
    cutoff = (now or time.time()) - TAINT_MAX_AGE_DAYS * 86400
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        if re.fullmatch(r"tainted-[A-Za-z0-9._-]{1,128}\.json", name):
            p = os.path.join(d, name)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except OSError:
                pass


def what(data):
    inp = data.get("tool_input") or {}
    return str(inp.get("command") or inp.get("file_path") or inp.get("notebook_path") or "")[:400]


def decide(data, cfg, findings):
    """Log every finding; print a deny for the enforced ones."""
    if not findings:
        return None
    enforced = []
    gates = {}
    for kind, reason in findings:
        if kind in ("self", "coproc"):
            on = True
        elif kind in ("secret", "store", "prod"):
            on = gates.setdefault("main", gate(cfg, "enforce_from", DEFAULT_ENFORCE_FROM, data))
        elif kind == "prod-exec":
            on = gates.setdefault("exec", gate(cfg, "exec_enforce_from", None, data))
        else:
            on = None  # logged only
        would = "log" if on is None else ("deny(enforced)" if on else "deny")
        record(data, {"would": would, "kind": kind, "reason": reason, "command": what(data)})
        if on:
            enforced.append((kind, reason))
    if not enforced:
        return None
    kinds = {k for k, _ in enforced}
    reason = "; ".join(r for _, r in enforced)
    if "self" in kinds:
        hint = SELF_HINT
    elif "secret" in kinds:
        hint = "Never tier: this prints a secret. " + SECRET_HINT
    elif "store" in kinds:
        hint = STORE_HINT
    elif kinds == {"prod-exec"}:
        hint = EXEC_HINT
    elif kinds == {"coproc"}:
        hint = COPROC_HINT
    else:
        hint = PROD_HINT
    return "prod-guard: " + reason + ". " + hint


COPROC_HINT = ("It cannot tell what the line runs. Run the command without `coproc`, "
               "e.g. in the background with `&`.")
MISSING_PARSER = ("prod-guard: hooks/lib/shellparse.py failed to import, so commands cannot be checked and "
                  "every shell call is denied. Reinstall the hooks (./install.sh) so hooks/lib sits next to "
                  "this file, then retry.")
DISAGREE = ("prod-guard: scanner/parser disagreement: the line scanner and the parser read a comment, "
            "quotes or a backslash-newline in this command differently, so a later line could be hidden. "
            "Remove the `#` comment or the trailing backslash next to it (or put the command on one line) "
            "and retry.")
TOO_LARGE = ("prod-guard: this command is {}, so it cannot be checked inside the hook timeout. "
             "Split it into smaller commands or write the long part to a file first, then retry.")
RARE = ("prod-guard: this command uses a rare shell construct that bash 3.2, bash 5 and zsh read "
        "differently ({}), so a hidden command cannot be ruled out. Rewrite it without that construct "
        "(or put the logic in a script file) and retry.")
UNPARSEABLE = ("prod-guard: cannot parse the quoting of this command, so it cannot be checked. "
               "Rewrite it with plain balanced quotes (no backticks or apostrophes inside a quoted "
               "program; put code in a file or a quoted heredoc) and run the pieces separately.")


def deny(reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}) + "\n")


def main():
    try:
        deadline.start("prod-guard", OBSERVE_LOG)
    except Exception:  # no helper, or it failed: deny without the slow work (#81)
        deny("prod-guard: guard deadline unavailable; command denied to fail closed. Reinstall the agent-framework hooks.")
        return
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    tool = data.get("tool_name")
    inp = data.get("tool_input")
    if not isinstance(inp, dict):
        return
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    if is_file_write(tool, inp):
        try:
            reason = self_reason_file(tool, inp, data.get("cwd"))
        except Exception:
            path = str(inp.get("file_path") or inp.get("notebook_path") or "")
            reason = "unparsed path" if (PROTECTED_TEXT.search(path.replace(HOME, "~"))
                                         or re.search(r"\.claude/settings", path, re.I)) else None
        if reason:
            msg = decide(data, cfg, [("self", reason)])
            if msg:
                deny(msg)
        return
    command = shell_command(tool, inp)
    if command is None:
        return
    session = data.get("session_id")
    if shellparse is not None:
        try:
            shellparse.too_large(command)  # before any scan of the input
        except shellparse.TooLarge as exc:
            record(data, {"would": "n/a", "kind": "error", "reason": repr(exc)[:200], "command": what(data)})
            deny(TOO_LARGE.format(str(exc)))
            return
    try:
        if shellparse is None:
            raise RuntimeError("shellparse unavailable")
        prune_tainted()
        tainted = load_tainted(session)
        findings = evaluate(command, cfg, data.get("cwd"), tainted)
        if tainted.changed:
            save_tainted(session, tainted)
    except Exception as exc:
        record(data, {"would": "n/a", "kind": "error", "reason": repr(exc)[:200], "command": what(data)})
        if type(exc).__name__ == "TooLarge":  # no coarse rescan of an input too large to read in time
            deny(TOO_LARGE.format(str(exc)))
            return
        findings = coarse(command)  # names the matched pattern when there is one
        # Fail closed: a command whose quoting cannot be resolved, any parser
        # crash, or a parser that failed to import must not fall through to
        # the coarse floor alone.
        try:
            msg = decide(data, cfg, findings)
        except Exception:
            msg = None
        if shellparse is None:
            fallback = MISSING_PARSER
        elif type(exc).__name__ == "RareConstruct":
            fallback = RARE.format(str(exc).split(": ", 1)[-1])
        elif type(exc).__name__ == "ParseDisagreement":
            fallback = DISAGREE
        else:
            fallback = UNPARSEABLE
        deny(msg or fallback)
        return
    try:
        msg = decide(data, cfg, findings)
    except Exception:
        msg = "prod-guard: " + "; ".join(r for k, r in findings if k == "self") + ". " + SELF_HINT if any(
            k == "self" for k, _ in findings) else None
    if msg:
        deny(msg)


if __name__ == "__main__":
    main()
