#!/usr/bin/env python3
"""PreToolUse (Bash) floor for prod writes, IAM changes and secret printing.

Bypass mode turns off every permission prompt, so this hook is what stands
between an agent and prod writes or printed secrets.

    prod write   needs an approved inbox item. Covers kubectl writes, exec,
                 rollout and similar, and helm install/upgrade/uninstall/rollback,
                 in a prod context or namespace; gcloud IAM policy changes;
                 terraform/tofu apply|destroy; and curl writes to a prod host.
                 The command carries the anchor as an env prefix:
                     PROD_WRITE_OK=inbox/2026-12-03.md#rotate-keys kubectl ...
                 It is valid when ~/.claude/inbox/2026-12-03.md (7 days at most)
                 has a line containing both `#rotate-keys` and `approved:`.
    secret       is always denied (Never tier). Covers kubectl get secret -o
                 yaml|json|jsonpath (unless piped to wc or jq keys);
                 kubectl exec ... env|printenv|os.environ|process.env|/environ;
                 gcloud secrets versions access and security find-*-password -w
                 (unless redirected to a file or captured in $(...)); and
                 cat/head/tail/less of *.pem, *.key, *credentials*.json or .env.

Rollout: until `guards.prod_guard.enforce_from` (a date in
~/.claude/agent-framework.local.json, AGENT_FRAMEWORK_CONFIG overrides the
path), the hook only logs what it would deny to ~/.claude/hook-observe.jsonl.
On and after that date it denies.

Org-specific names (prod contexts, namespaces, hosts, read-only wrappers) go in
the same local file; see templates/agent-framework.local.example.json.

Fail-safe: if the full parser crashes, a coarse regex still catches the secret
patterns (Never tier). Everything else is allowed, so a bug never blocks all
work.
"""

import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
CONFIG = os.environ.get(
    "AGENT_FRAMEWORK_CONFIG", os.path.join(HOME, ".claude", "agent-framework.local.json")
)
OBSERVE_LOG = os.environ.get(
    "AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(HOME, ".claude", "hook-observe.jsonl")
)
INBOX = os.environ.get("AGENT_FRAMEWORK_INBOX", os.path.join(HOME, ".claude", "inbox"))
DEFAULT_ENFORCE_FROM = "2026-12-06"
ANCHOR_MAX_AGE_DAYS = 7

DEFAULTS = {
    # Regexes matched (case-insensitive) against kube contexts, namespaces,
    # helm --kube-context values and URL hosts.
    "prod_patterns": [r"(^|[^a-z])prod(uction)?([^a-z]|$)"],
    # Extra hosts that are prod even without "prod" in the name.
    "prod_hosts": [],
    # Namespaces that are not prod even in a prod context or cluster.
    "non_prod_namespace_patterns": [r"(^|[-_])(dev|develop|staging|stage|test|qa|preview)$"],
    # Scripts that wrap read-only prod access; they never count as a write.
    "read_only_wrappers": ["prod-ro.sh"],
}

SEPARATORS = {";", "&&", "||", "|", "&"}
KUBECTL_WRITE = {
    "apply", "delete", "patch", "scale", "edit", "create", "replace", "set",
    "label", "annotate", "drain", "cordon", "uncordon", "taint", "exec", "cp",
    "debug", "autoscale", "expose", "run",
}
ROLLOUT_WRITE = {"restart", "undo", "pause", "resume"}
HELM_WRITE = {"install", "upgrade", "uninstall", "delete", "rollback"}
IAM_WRITE = re.compile(r"^(add|remove)-iam-policy-binding$|^set-iam-policy$")
SECRET_FILE = re.compile(
    r"(\.pem|\.key|credentials[^/]*\.json|(^|/)\.env(\.[^/]*)?)$", re.I
)
SECRET_FILE_SAFE = re.compile(r"\.(example|sample|template|dist)$", re.I)
# Inside an exec'd script: dumping the whole environment, not reading one var.
EXEC_LEAK = re.compile(
    r"printenv|/environ\b"
    # `env | cut -d= -f1` is not safe: a multi-line value (a JSON key) prints
    # whole lines through cut. That is how two SA private keys leaked.
    r"|(^|[;&|(]\s*)env\s*($|[;&)>]|\|(?!\s*wc\b))"
    r"|(print|dict|json\.dumps|pprint)\s*\(\s*(dict\()?os\.environ\s*\)"
    r"|(console\.log|JSON\.stringify)\s*\(\s*process\.env\s*[,)]"
)
READERS = {"cat", "head", "tail", "less", "more", "bat", "strings", "xxd", "od", "base64"}

SECRET_HINT = (
    "Never tier: this prints a secret. Locate it without printing it: name, keys, "
    "length or hash (`| wc -c`, `jq 'keys'`, `> file`, `$(...)`). "
    "See memory locate-secrets-without-printing."
)
PROD_HINT = (
    "Ask tier: prod/IAM write without an approved inbox item. Write the ask to "
    "~/.claude/inbox/<date>.md; once the person approves, add a line "
    "`approved: <ts> #<id>` and re-run as `PROD_WRITE_OK=inbox/<date>.md#<id> <command>`."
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


def enforcing(cfg, today=None):
    today = today or datetime.date.today()
    raw = str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM)
    try:
        return today >= datetime.date.fromisoformat(raw)
    except ValueError:
        return True  # unreadable date: enforce rather than silently observe forever


# ---------------------------------------------------------------- parsing


HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def strip_heredocs(command):
    """Drop heredoc bodies: they are data for the command, not shell."""
    lines, out, end = command.split("\n"), [], None
    for line in lines:
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        m = HEREDOC.search(line)
        if m:
            end = m.group(2)
    return "\n".join(out)


def tokenize(command):
    command = strip_heredocs(command)
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|<>()")
    lex.whitespace_split = True
    lex.commenters = ""  # `#` is literal inside words (the anchor uses it)
    return list(lex)


def segments(tokens):
    """Yield (segment, next_separator) pairs."""
    seg = []
    for t in tokens:
        if t in SEPARATORS:
            if seg:
                yield seg, t
            seg = []
        elif t in ("(", ")"):
            if seg:
                yield seg, ";"
            seg = []
        else:
            seg.append(t)
    if seg:
        yield seg, None


def strip_env(seg):
    env = {}
    while seg and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", seg[0]):
        k, v = seg[0].split("=", 1)
        env[k] = v
        seg = seg[1:]
    while seg and seg[0] in ("sudo", "command", "exec", "time", "nohup", "env"):
        seg = seg[1:]
        while seg and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", seg[0]):
            k, v = seg[0].split("=", 1)
            env[k] = v
            seg = seg[1:]
    return seg, env


def opt(args, *names):
    """Value of the first of `names` (`--x v`, `--x=v`, `-xv` for one-letter)."""
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                return args[i + 1]
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
            if len(n) == 2 and a.startswith(n) and len(a) > 2 and not a.startswith("--"):
                return a[2:]
    return None


def positional(args, takes_value=()):
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("-"):
            if a in takes_value:
                i += 1
        else:
            out.append(a)
        i += 1
    return out


KUBECTL_VALUE_OPTS = {
    "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user",
    "-o", "--output", "-f", "--filename", "-l", "--selector", "-c", "--container",
    "--as", "--token", "--server", "-s", "--field-selector", "--type",
}


def kube_current_context():
    try:
        out = subprocess.run(  # noqa: S603,S607 — fixed argv
            ["kubectl", "config", "current-context"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def is_prod(value, cfg):
    if not value:
        return False
    for p in setting(cfg, "prod_patterns"):
        try:
            if re.search(p, value, re.I):
                return True
        except re.error:
            continue
    return value.lower() in {h.lower() for h in setting(cfg, "prod_hosts")}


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


# ---------------------------------------------------------------- rules


def stdout_redirected(seg):
    """True when the segment sends stdout (not just stderr) to a file."""
    for i, t in enumerate(seg):
        if t in (">", ">>", ">|", "&>", "&>>"):
            fd = seg[i - 1] if i else ""
            target = seg[i + 1] if i + 1 < len(seg) else ""
            if fd.isdigit() and fd != "1":
                continue
            if target in ("/dev/stdout", "/dev/stderr", "/dev/tty"):
                continue
            return True
    return False


PRINTERS = {
    "cat", "tee", "less", "more", "head", "tail", "base64", "xxd", "od", "strings",
    "jq", "yq", "sed", "awk", "grep", "cut", "tr", "column", "sort", "uniq", "pbcopy",
    "echo", "printf", "python", "python3", "node",
}
SAFE_JQ = re.compile(r"\bkeys\b|\bhas\(|\blength\b|\btype\b")


def pipe_safe(piped_to):
    """True when stdout goes into a command that consumes it without echoing it:
    a counter or hash, `jq keys|has()|length`, or a program (kubectl apply -f -,
    a script) that is not a known printer."""
    if not piped_to:
        return False
    cmd = os.path.basename(piped_to[0])
    if cmd in ("wc", "sha256sum", "shasum", "md5", "md5sum", "cksum"):
        return True
    if cmd == "jq":
        return any(SAFE_JQ.search(a) for a in piped_to[1:] if not a.startswith("-"))
    if cmd in ("python", "python3", "node") and any(a == "-c" for a in piped_to[1:]):
        return True  # a script that uses the value; printing it is its own act
    return cmd not in PRINTERS and not cmd.startswith("$")


def captured(raw, pattern):
    return re.search(r"\$\([^)]*" + pattern, raw) is not None


def secret_reason(seg, nxt, rest_of_command, raw):
    """Reason string when `seg` prints a secret, else None."""
    cmd = os.path.basename(seg[0])
    args = seg[1:]
    redirected = stdout_redirected(seg)
    piped_to = rest_of_command if nxt == "|" else []
    contained = redirected or pipe_safe(piped_to)

    if cmd == "kubectl":
        pos = positional(args, KUBECTL_VALUE_OPTS)
        if pos[:1] == ["get"] and len(pos) > 1 and re.match(r"^secrets?(/|$|,)", pos[1]):
            out = (opt(args, "-o", "--output") or "").lstrip("=")
            if re.match(r"(yaml|json|jsonpath|go-template|template|custom-columns)", out):
                if not contained and not captured(raw, r"kubectl[^)]*get\s+secrets?"):
                    return "kubectl get secret -o " + out.split("=")[0]
        if pos[:1] == ["exec"]:
            after = args[args.index("--") + 1 :] if "--" in args else []
            first = os.path.basename(after[0]) if after else ""
            bare_env = first == "env" and all(a.startswith("-") for a in after[1:])
            scripts = [a for a in after if " " in a or "(" in a or "/environ" in a]
            if first == "printenv" or bare_env or any(EXEC_LEAK.search(a) for a in scripts):
                return "kubectl exec printing the environment"
    if cmd == "gcloud" and args[:3] == ["secrets", "versions", "access"]:
        if not contained and not captured(raw, r"gcloud\s+secrets\s+versions\s+access"):
            return "gcloud secrets versions access to stdout"
    if cmd == "security" and args[:1] and re.match(r"find-(generic|internet)-password", args[0]):
        if "-w" in args and not contained and not captured(raw, r"security\s+find-"):
            return "Keychain password to stdout"
    if cmd in READERS:
        for a in args:
            if not a.startswith("-") and SECRET_FILE.search(a) and not SECRET_FILE_SAFE.search(a):
                if not (piped_to and os.path.basename(piped_to[0]) in ("wc", "sha256sum", "shasum", "md5")):
                    return cmd + " of secret file " + os.path.basename(a)
    return None


def dry_run(args):
    for i, a in enumerate(args):
        if a == "--dry-run":
            nxt = args[i + 1] if i + 1 < len(args) else ""
            return nxt != "none"
        if a.startswith("--dry-run="):
            return a.split("=", 1)[1] != "none"
    return False


def non_prod_ns(ns, cfg):
    """A namespace that is not prod even inside a prod cluster (app-dev, x-staging)."""
    if not ns or "$" in ns:
        return False
    for p in setting(cfg, "non_prod_namespace_patterns"):
        try:
            if re.search(p, ns, re.I):
                return True
        except re.error:
            continue
    return False


def prod_reason(seg, cfg):
    """Reason string when `seg` writes to prod or IAM, else None."""
    cmd = os.path.basename(seg[0])
    args = seg[1:]
    if cmd in setting(cfg, "read_only_wrappers"):
        return None
    if cmd == "kubectl":
        pos = positional(args, KUBECTL_VALUE_OPTS)
        verb = pos[0] if pos else ""
        write = verb in KUBECTL_WRITE or (verb == "rollout" and len(pos) > 1 and pos[1] in ROLLOUT_WRITE)
        if not write or dry_run(args):
            return None
        ctx = opt(args, "--context")
        ns = opt(args, "-n", "--namespace")
        if is_prod(ns, cfg):
            return "kubectl " + verb + " in " + ns
        if non_prod_ns(ns, cfg):
            return None
        if is_prod(ctx, cfg):
            return "kubectl " + verb + " in " + (ctx if is_prod(ctx, cfg) else ns)
        if ctx is None or "$" in ctx:
            cur = kube_current_context()
            if is_prod(cur, cfg):
                return "kubectl " + verb + " in current context " + cur
        return None
    if cmd == "helm":
        pos = positional(args, {"-n", "--namespace", "--kube-context", "-f", "--values", "--set", "--version"})
        if not pos or pos[0] not in HELM_WRITE or dry_run(args):
            return None
        ctx = opt(args, "--kube-context")
        ns = opt(args, "-n", "--namespace")
        if non_prod_ns(ns, cfg) and not is_prod(ns, cfg):
            return None
        if is_prod(ctx, cfg) or is_prod(ns, cfg) or (ctx is None and is_prod(kube_current_context(), cfg)):
            return "helm " + pos[0] + " in prod"
        return None
    if cmd == "gcloud":
        hit = next((a for a in args if IAM_WRITE.match(a)), None)
        return "gcloud " + hit if hit else None
    if cmd in ("terraform", "tofu", "terragrunt"):
        pos = positional(args)
        if pos[:1] in (["apply"], ["destroy"]) or pos[:2] == ["run-all", "apply"]:
            return cmd + " " + " ".join(pos[:2] if pos[0] == "run-all" else pos[:1])
        return None
    if cmd == "curl":
        method = (opt(args, "-X", "--request") or "").upper()
        has_data = any(
            a in ("-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form", "--json", "-T", "--upload-file")
            or re.match(r"--(data|json|form)", a)
            for a in args
        )
        if method in ("POST", "PUT", "PATCH", "DELETE") or (has_data and method != "GET"):
            for a in args:
                m = re.match(r"^(?:https?://)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost)(?::\d+)?(/|$)", a)
                if m and not a.startswith("-") and is_prod(m.group(1), cfg):
                    return "curl " + (method or "POST") + " to " + m.group(1)
        return None
    return None


def evaluate(command, cfg):
    """List of (kind, reason) for each offending segment; kind is secret|prod."""
    tokens = tokenize(command)
    segs = list(segments(tokens))
    found = []
    shell_vars = {}
    for idx, (seg, nxt) in enumerate(segs):
        seg = [expand(t, shell_vars) for t in seg]
        if seg[:1] == ["export"]:
            seg = seg[1:]
        seg, env = strip_env(seg)
        if not seg:
            shell_vars.update(env)  # a bare `C=ctx;` applies to later segments
            continue
        rest = segs[idx + 1][0] if idx + 1 < len(segs) else []
        rest, _ = strip_env(list(rest))
        reason = secret_reason(seg, nxt, rest, command)
        if reason:
            found.append(("secret", reason))
            continue
        reason = prod_reason(seg, cfg)
        if reason:
            anchor = env.get("PROD_WRITE_OK") or leading_anchor(segs)
            if not anchor_ok(anchor):
                found.append(("prod", reason))
    return found


def expand(token, shell_vars):
    return re.sub(
        r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?",
        lambda m: shell_vars.get(m.group(1), m.group(0)),
        token,
    )


def leading_anchor(segs):
    """An `export PROD_WRITE_OK=...` or bare assignment as the command's first segment."""
    if not segs:
        return None
    first = segs[0][0]
    if first[:1] == ["export"]:
        first = first[1:]
    for t in first:
        if t.startswith("PROD_WRITE_OK="):
            return t.split("=", 1)[1]
    return None


COARSE_SECRET = re.compile(
    r"kubectl\b.*\bget\s+secrets?\b.*-o\s*=?\s*(yaml|json|jsonpath)"
    r"|kubectl\b.*\bexec\b.*\s--\s.*\b(printenv|env)\b"
    r"|gcloud\s+secrets\s+versions\s+access"
)


# ---------------------------------------------------------------- output


def observe(data, decision_kind, reason, would):
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hook": "prod-guard",
        "would": would,
        "kind": decision_kind,
        "reason": reason,
        "session": data.get("session_id"),
        "agent_id": data.get("agent_id"),
        "cwd": data.get("cwd"),
        "command": ((data.get("tool_input") or {}).get("command") or "")[:400],
    }
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def deny(reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}) + "\n")


def decide(data, cfg, findings):
    if not findings:
        return
    kinds = {k for k, _ in findings}
    reason = "; ".join(r for _, r in findings)
    kind = "secret" if "secret" in kinds else "prod"
    msg = "prod-guard: " + reason + ". " + (SECRET_HINT if kind == "secret" else PROD_HINT)
    if enforcing(cfg):
        observe(data, kind, reason, "deny(enforced)")
        deny(msg)
    else:
        observe(data, kind, reason, "deny")


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(data, dict) or data.get("tool_name") != "Bash":
        return
    command = (data.get("tool_input") or {}).get("command") or ""
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    try:
        findings = evaluate(command, cfg)
    except Exception as exc:  # parser bug: keep the Never-tier floor only
        findings = [("secret", "unparsed command matching a secret pattern")] if COARSE_SECRET.search(command) else []
        observe(data, "error", repr(exc)[:200], "n/a")
    decide(data, cfg, findings)


if __name__ == "__main__":
    main()
