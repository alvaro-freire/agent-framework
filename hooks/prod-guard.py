#!/usr/bin/env python3
"""PreToolUse floor: guard self-protection, prod writes, IAM changes and secret printing.

Register on PreToolUse with matcher "Bash|Write|Edit|MultiEdit|NotebookEdit".
Bypass mode turns off every permission prompt, so this hook is what stands
between an agent and these actions.

    self        Never tier, always denied, no date, no budget: any Bash, Write,
                Edit, MultiEdit or NotebookEdit call that writes, moves or
                deletes ~/.claude/state/director/, the guards' config
                (agent-framework.local.json), ~/.claude/hooks/ (and the files
                its symlinks point to) or ~/.claude/settings*.json.
    secret      denied from `enforce_from`. A command that reads a secret is
                allowed only when its output goes to /dev/null, a file, a
                variable (`X=$(…)`), `| wc`, a hash, or `| jq` with a pure
                key/length filter (`keys`, `length`, `.data|keys`). Covers
                kubectl get secret -o yaml|json|jsonpath|custom-columns (unless
                the expression reads only metadata; `-o name` is fine),
                kubectl exec … env|printenv|set|export -p|/environ|os.environ,
                gcloud secrets versions access, security find-*-password -w,
                and reading .env, *.key, private-key *.pem, *credentials*.json,
                *key.json files (certificate chains are fine).
    prod        denied from `enforce_from` without an approved inbox item:
                kubectl writes and helm installs in a prod context or
                namespace, gcloud IAM policy changes, curl writes to prod
                hosts, and terraform/tofu apply|destroy whose dir, workspace or
                var-file matches a prod pattern. Other applies are logged only.
                The anchor is an env prefix:
                    PROD_WRITE_OK=inbox/2026-12-03.md#rotate-keys kubectl ...
                valid when that inbox file (7 days at most) has a line with
                both `#rotate-keys` and `approved:`.
    prod-exec   `kubectl exec` in prod: logged only, until
                `exec_enforce_from` is set (it has no default).

Wrappers are looked through: timeout, env, nice, sudo, xargs, bash -c, sh -c,
eval, $(…), backticks, `k` for kubectl (see lib/shellparse.py).

Dates: until `guards.prod_guard.enforce_from` (default 2026-12-06) the secret
and prod rules only log to ~/.claude/hook-observe.jsonl. A malformed date
observes and logs a warning; it never enforces. Self-protection ignores dates.

Org-specific names (prod contexts, namespaces, hosts, terraform dirs) go in
~/.claude/agent-framework.local.json (AGENT_FRAMEWORK_CONFIG overrides it);
see templates/agent-framework.local.example.json.

Fail-safe: if parsing crashes, coarse regexes still catch self-protection
and secret patterns. Everything else is allowed, so a bug never blocks all work.
"""

import datetime
import fnmatch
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
except Exception:  # the coarse checks below still run
    shellparse = None

HOME = os.path.expanduser("~")
CLAUDE_HOMES = sorted({os.path.join(HOME, ".claude"), os.environ.get("CLAUDE_HOME") or os.path.join(HOME, ".claude")})
CLAUDE = os.environ.get("CLAUDE_HOME") or os.path.join(HOME, ".claude")
CONFIG = os.environ.get("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
STATE = os.environ.get("AGENT_FRAMEWORK_STATE", os.path.join(CLAUDE, "state"))
OBSERVE_LOG = os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))
INBOX = os.environ.get("AGENT_FRAMEWORK_INBOX", os.path.join(CLAUDE, "inbox"))
DEFAULT_ENFORCE_FROM = "2026-12-06"
ANCHOR_MAX_AGE_DAYS = 7
FILE_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}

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
    "-p", "--pod-running-timeout", "--template", "--sort-by", "--chunk-size",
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
    r"|(^|/)\.(netrc|pgpass)$",
    re.I,
)
SECRET_FILE_SAFE = re.compile(r"\.(example|sample|template|dist|pub)$", re.I)
FILE_READERS = {
    "cat", "head", "tail", "less", "more", "bat", "strings", "xxd", "od", "base64",
    "grep", "egrep", "fgrep", "rg", "ag", "awk", "gawk", "sed", "jq", "yq", "sort",
    "uniq", "cut", "nl", "diff", "tr", "paste", "column", "openssl", "pbcopy",
    "python", "python3", "node", "ruby", "perl", "dotenv", "tac", "rev", "view",
}
GREP_QUIET = {"-q", "-c", "-l", "-L", "--quiet", "--silent", "--count",
              "--files-with-matches", "--files-without-match"}
# Python/Node code that prints the whole environment.
ENV_CODE = re.compile(
    r"(print|dict|json\.dumps|pprint)\s*\(\s*(dict\()?os\.environ\s*\)"
    r"|(console\.log|JSON\.stringify)\s*\(\s*process\.env\s*[,)]"
    r"|\bos\.environ\s*$|items\(\)\s*\)\s*$"
)
HASHERS = {"wc", "sha256sum", "sha1sum", "sha512sum", "shasum", "md5", "md5sum", "cksum", "b2sum"}
FILTERS = {
    "base64", "tr", "cut", "sed", "gsed", "grep", "egrep", "fgrep", "rg", "head",
    "tail", "sort", "uniq", "jq", "yq", "awk", "gawk", "xxd", "od", "rev", "fold",
    "tee", "cat", "column", "nl", "fmt", "paste", "strings", "tac", "expand",
}
JQ_VALUE_OPTS = {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2,
                 "--indent": 1, "-L": 1, "--jsonargs": 0, "--args": 0}
JQ_SAFE = re.compile(
    r"^(?:(?:(?:\.[A-Za-z_]\w*|\.\[\"[^\"]*\"\])+|\.)\|)?"
    r"(?:keys(?:_unsorted)?(?:\[\])?|length|type|has\(\"[^\"]*\"\)|keys(?:_unsorted)?\|length)$"
    r"|^(?:\.items\[\]|\.items\|\.\[\])?\.metadata(?:\.[A-Za-z_][\w-]*)*$"
    r"|^\.items\|length$"
)
META_PATH = re.compile(r"^(\.items(\[[^\]]*\])?)?\.(metadata|kind|type|apiVersion)(\.[\w-]+|\[[^\]]*\])*$")

SECRET_HINT = (
    "Locate it without printing it: name, keys, length or hash "
    "(`| wc -c`, `jq 'keys'`, `> file`, `X=$(...)`, `-o name`). "
    "See memory locate-secrets-without-printing."
)
PROD_HINT = (
    "Ask tier: prod/IAM write without an approved inbox item. Write the ask to "
    "~/.claude/inbox/<date>.md; once the person approves, add a line "
    "`approved: <ts> #<id>` and re-run as `PROD_WRITE_OK=inbox/<date>.md#<id> <command>`."
)
EXEC_HINT = (
    "Read-only prod queries go through the read-only wrapper (prod-ro.sh); other "
    "execs need an approved inbox item: `PROD_WRITE_OK=inbox/<date>.md#<id> kubectl exec …`."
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


def protected():
    """[(absolute path or glob, is_dir)] the guards depend on."""
    out = [(os.path.join(STATE, "director"), True), (CONFIG, False)]
    for h in CLAUDE_HOMES:
        out += [
            (os.path.join(h, "state", "director"), True),
            (os.path.join(h, "agent-framework.local.json"), False),
            (os.path.join(h, "hooks"), True),
            (os.path.join(h, "settings*.json"), False),
        ]
        hooks = os.path.join(h, "hooks")
        try:
            for name in os.listdir(hooks):
                real = os.path.realpath(os.path.join(hooks, name))
                if real != os.path.join(hooks, name):
                    out.append((real, os.path.isdir(real)))
        except OSError:
            pass
    more = []
    for p, d in out:
        base, tail = os.path.split(p)
        rp = os.path.join(os.path.realpath(base), tail)
        if rp != p:
            more.append((rp, d))
    return out + more


def _parts(path):
    return [p for p in os.path.normpath(path).split("/") if p]


def relates(target, ancestors=False, entries=None):
    """True when `target` is a protected path or inside one (or, with
    `ancestors`, contains one: `rm -rf ~/.claude`). Globs on either side."""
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
        tp = _parts(t)
        for e, is_dir in entries or protected():
            ep = _parts(e)
            k = min(len(tp), len(ep))
            if all(fnmatch.fnmatchcase(tp[i], ep[i]) or fnmatch.fnmatchcase(ep[i], tp[i]) for i in range(k)):
                if len(tp) == len(ep) or (len(tp) > len(ep) and is_dir) or (len(tp) < len(ep) and ancestors):
                    return True
    return False


PROTECTED_TEXT = re.compile(
    r"state/director|\.claude/hooks|agent-framework\.local|\.claude/settings[^/\s]*\.json"
)
WRITERS_ALL = {
    "rm", "rmdir", "unlink", "mv", "touch", "truncate", "chmod", "chown",
    "chgrp", "chflags", "xattr", "tee", "shred", "trash", "srm", "sponge", "setfacl",
    "patch", "mkfifo",
}
# Only the destination (last argument or -t) is written.
WRITERS_DEST = {"cp", "install", "rsync", "ditto", "scp", "gcp", "ln", "link"}
INPLACE = {"sed", "gsed", "perl"}
READ_OK = {
    "cat", "head", "tail", "less", "more", "bat", "grep", "egrep", "fgrep", "rg", "ag",
    "jq", "yq", "wc", "ls", "stat", "file", "diff", "cmp", "test", "[", "[[", "realpath",
    "readlink", "sha256sum", "shasum", "md5", "md5sum", "cksum", "du", "echo", "printf",
    "cd", "pushd", "source", ".", "mkdir", "sort", "uniq", "cut", "tr", "nl", "column",
    "xxd", "od", "strings", "base64", "git", "tree", "fd", "code", "open", "plutil",
    "defaults", "type", "which", "command", "true", "false", "sed", "gsed",
}
WRITE_CODE = re.compile(
    r"open\([^)]*['\"][wax]\+?b?['\"]|\.write\(|write_text|write_bytes|unlink|remove\(|rmtree"
    r"|rename|replace\(|os\.system|subprocess|Popen|json\.dump\(|truncate|chmod|symlink"
    r"|shutil|writeFile|appendFile|rmSync|unlinkSync|renameSync|copyFile|>\s*\"|system\(",
)


def code_of(c):
    """Inline program text of an interpreter call, else None."""
    if c.name in ("awk", "gawk"):
        pos = [a for a in c.argv[1:] if not a.startswith("-")]
        return pos[0] if pos else None
    for i, a in enumerate(c.argv[1:], 1):
        if a in ("-c", "-e", "-E", "--eval", "-p") and i + 1 < len(c.argv):
            return c.argv[i + 1]
    script = [a for a in c.argv[1:] if not a.startswith("-")]
    if script and script[0] != "-":
        return None  # `python3 run.py <<EOF`: the heredoc is the script's input
    return c.heredoc() or c.herestring()


GUARD_PARTS = re.compile(r"^(settings[^/]*\.json|hooks|director|agent-framework\.local\.json)$")


def code_touches_guard(code, cwd):
    """True when program text names a guard path in a string literal: a whole
    path (`'~/.claude/settings.json'`), or `.claude` plus a guard file name as
    separate parts (`join(home, '.claude', 'settings.json')`)."""
    code = re.sub(r"'''.*?'''|\"\"\".*?\"\"\"", "", code, flags=re.S)  # text blocks, not paths
    lits = [a or b for a, b in re.findall(r"'([^'\n]*)'|\"([^\"\n]*)\"", code)]
    lits = [x for x in lits if x and not re.search(r"\s", x)]
    for x in lits:
        if ("/" in x or x.startswith("~")) and relates(shellparse.resolve(x, cwd)):
            return True
    return any(x.strip("/") == ".claude" for x in lits) and any(GUARD_PARTS.match(x) for x in lits)


def self_reason(c, cwd, raw):
    """Reason when the simple command `c` writes a protected path, else None."""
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
    mention = PROTECTED_TEXT.search(raw.replace(HOME, "~")) is not None
    if name in WRITERS_ALL or (name in INPLACE and any(a.startswith("-i") or a == "--in-place" for a in args)):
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
        if code and WRITE_CODE.search(code) and code_touches_guard(code, cwd):
            return name + " code writing a guard file"
        script_args = [p for p in paths[1:]] if pos and not code else paths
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


def self_reason_file(tool, inp, cwd):
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
    if not path:
        return None
    p = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(str(path))))
    return tool + " of " + str(path) if relates(p) else None


COARSE_SELF = re.compile(r"\b(rm|mv|cp|ln|tee|truncate|chmod|install|rsync|find|dd|unlink|shred)\b|\bsed\s+-i|\bperl\s+-[a-z]*i|>")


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


def awk_unsafe(prog):
    return bool(re.search(r"\bsystem\s*\(|\bgetline\b|(?<!\|)\|(?!\|)", prog or ""))


def is_sink(p):
    """A consumer that never echoes what it reads."""
    if p.name in HASHERS:
        return True
    if p.name == "jq":
        return jq_safe(p)
    if p.name in ("grep", "egrep", "fgrep", "rg") and any(a in GREP_QUIET for a in p.argv[1:]):
        return True
    if p.name == "kubectl":
        verb, _ = kubectl_verb(p.argv[1:])
        if verb in ("apply", "create", "replace") and ("-" in p.argv) and not shellparse.opt(p.argv[1:], "-o", "--output"):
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
    a variable, a counter, a hash or a pure key/length jq."""
    if c.captured == "assign" or c.stdout_to():
        return True  # the whole pipeline inside `X=$(…)` ends in the variable
    for p in c.pipe_next:
        if is_sink(p) or p.stdout_to():
            return True
        if not is_filter(p):
            return False
    return False  # the terminal, or an argument of another command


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


def kubectl_verb(args):
    pos = shellparse.positional(args, KUBECTL_VALUE_OPTS)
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
            if s == "end" or s[:1] in ("'", '"'):
                continue
            if s.startswith("range "):
                s = s[6:].strip()
                if re.fullmatch(r"\.items(\[[^\]]*\])?", s):
                    continue
            if not META_PATH.match(s):
                return False
        return True
    return False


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
    return False


def exec_leak(remote):
    """True when a kubectl exec remote command prints the environment
    to kubectl's stdout (in-pod files and counters don't count)."""
    if not remote:
        return False
    try:
        cmds = shellparse.all_commands(" ".join(shlex.quote(a) for a in remote))
    except ValueError:
        return bool(re.search(r"\b(printenv|env)\b|/environ", " ".join(remote)))
    files = set()
    for x in cmds:
        if env_dump(x):
            if not contained(x):
                return True
            files.update(written_files(x, "/"))
        elif files and x.name in FILE_READERS and any(shellparse.resolve(a, "/") in files for a in x.argv[1:]):
            if not contained(x):
                return True
    return False


def secret_source(c, cwd):
    """Reason when `c` reads a secret value (wherever its output goes), else None."""
    name, args = c.name, c.argv[1:]
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        if verb == "get" and rest and is_secret_resource(rest[0]):
            fmt = (shellparse.opt(args, "-o", "--output") or "").lstrip("=")
            if not metadata_only(fmt):
                return "kubectl get secret -o " + fmt.split("=")[0]
        if verb == "view-secret":
            return "kubectl view-secret"
        if verb == "exec" and "--" in args and exec_leak(args[args.index("--") + 1 :]):
            return "kubectl exec printing the environment"
    if name == "gcloud":
        pos = [p for p in shellparse.positional(args, GCLOUD_VALUE_OPTS) if p not in ("alpha", "beta")]
        for i in range(len(pos) - 2):
            if pos[i : i + 3] == ["secrets", "versions", "access"]:
                return "gcloud secrets versions access"
    if name == "security" and args and re.match(r"find-(generic|internet)-password", args[0]) and "-w" in args:
        return "Keychain password"
    if name in FILE_READERS:
        if name in ("grep", "egrep", "fgrep", "rg") and (grep_quiet(args) or grep_names_only(args)):
            return None
        if name == "openssl" and not (args[:1] and args[0] in ("rsa", "pkey", "ec", "pkcs8", "pkcs12")
                                      and "-out" not in args and "-noout" not in args):
            return None
        if name in shellparse.INTERPRETERS:
            # inline code that opens the file; a script given a path uses it
            files = [m.group(3) for m in OPEN_LITERAL.finditer(code_of(c) or "")]
        else:
            files = shellparse.positional(args)
        files += [t for op, _fd, t in c.redirects if op == "<"]
        for f in files:
            if SECRET_FILE.search(f) and not SECRET_FILE_SAFE.search(f):
                return name + " of secret file " + os.path.basename(f)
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


def prod_reason(c, cfg, cwd, shell_vars, tf):
    """(kind, reason) when `c` writes to prod/IAM or applies terraform, else None."""
    name, args = c.name, c.argv[1:]
    if name in setting(cfg, "read_only_wrappers"):
        return None
    if name == "kubectl":
        verb, rest = kubectl_verb(args)
        write = verb in KUBECTL_WRITE or (verb == "rollout" and rest[:1] and rest[0] in ROLLOUT_WRITE)
        if not write or dry_run(args):
            return None
        ctx = shellparse.opt(args, "--context")
        ns = shellparse.opt(args, "-n", "--namespace")
        if non_prod_ns(ns, cfg):
            return None
        kind = "prod-exec" if verb == "exec" else "prod"
        if is_prod(ns, cfg):
            return kind, "kubectl " + verb + " in " + ns
        if is_prod(ctx, cfg):
            return kind, "kubectl " + verb + " in " + ctx
        if ctx is None or "$" in ctx:
            cur = kube_current_context()
            if is_prod(cur, cfg):
                return kind, "kubectl " + verb + " in current context " + cur
        return None
    if name == "helm":
        pos = shellparse.positional(args, {"-n", "--namespace", "--kube-context", "-f", "--values", "--set", "--version"})
        if not pos or pos[0] not in HELM_WRITE or dry_run(args):
            return None
        ctx = shellparse.opt(args, "--kube-context")
        ns = shellparse.opt(args, "-n", "--namespace")
        if non_prod_ns(ns, cfg):
            return None
        if is_prod(ctx, cfg) or is_prod(ns, cfg) or (ctx is None and is_prod(kube_current_context(), cfg)):
            return "prod", "helm " + pos[0] + " in prod"
        return None
    if name == "gcloud":
        hit = next((a for a in args if IAM_WRITE.match(a)), None)
        return ("prod", "gcloud " + hit) if hit else None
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


def evaluate(command, cfg, cwd=None):
    """[(kind, reason)] for each offending simple command.
    kind: self | secret | prod | prod-exec | terraform (logged only)."""
    cmds = shellparse.all_commands(command)
    cwd = cwd or "/"
    found, shell_vars, tf = [], {}, {}
    tainted_files = set()
    for c in cmds:
        if not c.argv:
            shell_vars.update(c.assigns)
            for _fd, t in c.out_targets():
                if relates(shellparse.resolve(t, cwd)):
                    found.append(("self", "writes " + t))
            continue
        if c.name in ("cd", "pushd"):
            cwd = shellparse.resolve(c.argv[1] if len(c.argv) > 1 else "~", cwd)
            continue
        reason = self_reason(c, cwd, command)
        if reason:
            found.append(("self", reason))
            continue
        src = secret_source(c, cwd)
        if src:
            if not contained(c):
                found.append(("secret", src))
                continue
            tainted_files.update(written_files(c, cwd))
        elif tainted_files and not contained(c) and any(
            shellparse.resolve(a, cwd) in tainted_files for a in shellparse.positional(c.argv[1:])
        ) and c.name not in ("rm", "ls", "stat", "wc", "chmod", "test", "["):
            found.append(("secret", c.name + " of a file holding a secret"))
            continue
        pr = prod_reason(c, cfg, cwd, shell_vars, tf)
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
    r"|gcloud\b.*\bsecrets\s+versions\s+access",
    re.I,
)


def coarse(command):
    """Findings from regexes alone, for when the parser fails."""
    out = []
    if PROTECTED_TEXT.search(command.replace(HOME, "~")) and COARSE_SELF.search(command):
        out.append(("self", "unparsed command writing near a guard file"))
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
        if kind == "self":
            on = True
        elif kind in ("secret", "prod"):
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
    elif kinds == {"prod-exec"}:
        hint = EXEC_HINT
    else:
        hint = PROD_HINT
    return "prod-guard: " + reason + ". " + hint


def deny(reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}) + "\n")


def main():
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
    if tool in FILE_WRITE_TOOLS:
        try:
            reason = self_reason_file(tool, inp, data.get("cwd"))
        except Exception:
            path = str(inp.get("file_path") or inp.get("notebook_path") or "")
            reason = "unparsed path" if PROTECTED_TEXT.search(path.replace(HOME, "~")) else None
        if reason:
            msg = decide(data, cfg, [("self", reason)])
            if msg:
                deny(msg)
        return
    if tool != "Bash":
        return
    command = inp.get("command") or ""
    if not isinstance(command, str):
        return
    try:
        if shellparse is None:
            raise RuntimeError("shellparse unavailable")
        findings = evaluate(command, cfg, data.get("cwd"))
    except Exception as exc:  # parser bug: keep the Never-tier floor only
        findings = coarse(command)
        record(data, {"would": "n/a", "kind": "error", "reason": repr(exc)[:200], "command": what(data)})
    try:
        msg = decide(data, cfg, findings)
    except Exception:
        msg = "prod-guard: " + "; ".join(r for k, r in findings if k == "self") + ". " + SELF_HINT if any(
            k == "self" for k, _ in findings) else None
    if msg:
        deny(msg)


if __name__ == "__main__":
    main()
