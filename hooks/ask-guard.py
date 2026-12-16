#!/usr/bin/env python3
"""Stop: flag a session that stops to ask permission for work the autonomy policy allows.

The autonomy policy (policies/autonomy.md) says asking the person about anything in
Do or Do and log is a bug. Register this on Stop, next to cleanup.py. It reads the last
assistant turn from `transcript_path` and looks only at its tail (the last paragraph,
the last 400 characters). A message is flagged when it ENDS with a yes/no permission
question whose action is clearly Do or Do and log: push a branch, open or comment on a
PR or issue, re-run CI, deploy to dev or staging, launch an agent/PM/worker/review,
write or publish a draft, send a relevant reply, merge (only when the repo named in the
message is in `internal_repos` and nothing else repo-like or product-like is named), or a bare "shall I continue?".

    ES / EN:  ¿La mergeo cuando esté en verde?   Should I merge it?   Want me to re-run CI?
              OK to deploy to dev?   ¿Sigo?   Let me know if you want me to ...

Never flagged (false negatives are fine, false positives are not):
  - Ask or Never tier in the question or the 600 characters before it: a client-facing
    or unknown repo, prod, customers or outsiders, pricing/pay/people, spend, `--admin`,
    force-push, protected branches, secrets, "irreversible". Logged as `ask-tier`.
  - A design or product question with options ("A or B?", "which ...", "¿prefieres ...?").
  - A question in the middle of a report, a statement of intent ("I'll merge once CI is
    green"), a question inside a code block, a quote (">" lines, "..."), or a message
    that does not end with the question.

Also flagged (verb "tell-me-when-merged"): "tell me when it's merged", "avísame cuando lo
mergees", "dime cuando esté mergeado". The fix is a MERGE-ASK line (`merge-ask`) and finishing the turn, so
this one is flagged for any repo and tier.

Rollout: until `guards.ask_guard.enforce_from` (a date in ~/.claude/agent-framework.local.json,
default 2026-12-21) a hit is only logged as "ask-would-block" in ~/.claude/hook-observe.jsonl.
A malformed date keeps observing and logs a warning. After the date:

    on_flag "block" (default)  {"decision":"block","reason":...}; a director session is told
                               to delegate. At most `max_blocks` (2) blocks per session.
    on_flag "inbox"            no block; the question is appended under
                               "## Asked instead of acted" in ~/.claude/inbox/<date>.md.

`stop_hook_active` always allows (no loops). Fail-safe: any error, a missing or unparsable
transcript, or a malformed payload exits 0 and prints nothing.
"""

import datetime
import fcntl
import json
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib"))
try:
    import deadline  # issue #81: deny when the guard runs out of time
except Exception:
    deadline = None

HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
DEFAULT_ENFORCE_FROM = "2026-12-21"
DEFAULT_MAX_BLOCKS = 2
TAIL_CHARS = 400
CONTEXT_CHARS = 600
READ_BYTES = 1 << 20
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")  # the same as director-guard.py


def _inside_claude(path):
    try:
        rp = os.path.realpath(os.path.expanduser(path)).lower()
        return rp.startswith(os.path.realpath(CLAUDE).lower() + os.sep)
    except (OSError, ValueError):
        return False


def _env_path(var, default):
    """An env override is honoured only inside ~/.claude, so a project's
    settings `env` can't point the guard at an agent-owned file."""
    v = os.environ.get(var)
    return v if v and _inside_claude(v) else default


CONFIG = _env_path("AGENT_FRAMEWORK_CONFIG", os.path.join(CLAUDE, "agent-framework.local.json"))
OBSERVE_LOG = _env_path("AGENT_FRAMEWORK_OBSERVE_LOG", os.path.join(CLAUDE, "hook-observe.jsonl"))
STATE_ROOT = _env_path("AGENT_FRAMEWORK_STATE", os.path.join(CLAUDE, "state"))
INBOX = os.path.join(CLAUDE, "inbox")


# ------------------------------------------------------------------ config / log

_ALL = None  # read once per run, before the deadline forks, so both sides agree


def load_all():
    global _ALL
    if _ALL is None:
        _ALL = _read_all()
    return _ALL


def _read_all():
    try:
        # O_NONBLOCK + regular files only: a FIFO here must not hang the hook
        # before its deadline starts.
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return {}
    try:
        with os.fdopen(fd) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return {}
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_config(all_cfg):
    cfg = (all_cfg.get("guards") or {}).get("ask_guard") if isinstance(all_cfg.get("guards"), dict) else None
    return cfg if isinstance(cfg, dict) else {}


def enforcing(cfg, data=None, today=None):
    today = today or datetime.date.today()
    raw = str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM)
    try:
        return today >= datetime.date.fromisoformat(raw)
    except ValueError:  # an unreadable date keeps observing
        log(data or {}, "config-warning", key="enforce_from", value=raw[:40],
            effect="observe (malformed date)")
        return False


def log(data, event, **extra):
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hook": "ask-guard",
        "event": event,
        "session": data.get("session_id") if isinstance(data, dict) else None,
    }
    rec.update(extra)
    try:
        os.makedirs(os.path.dirname(OBSERVE_LOG), exist_ok=True)
        with open(OBSERVE_LOG, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


# -------------------------------------------------------------------- transcript

def last_assistant_text(path):
    """Text blocks of the assistant entries after the last user entry, joined.
    None when the file can't be read."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - READ_BYTES))
        raw = f.read()
    lines = raw.decode("utf-8", "replace").splitlines()
    if size > READ_BYTES:
        lines = lines[1:]  # the first line is cut in the middle
    texts = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("isSidechain"):
            continue
        t = e.get("type")
        if t == "user":
            texts = []
        elif t == "assistant":
            msg = e.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, list):
                texts.extend(b.get("text", "") for b in content
                             if isinstance(b, dict) and b.get("type") == "text")
    return "\n\n".join(x for x in texts if x and x.strip()) or None


# ---------------------------------------------------------------------- matching

CLOSERS = "*_ \t)]"
QUOTES = "\"“”«»'`"

# Not a Do-tier question when these appear in the question or the 600 characters before.
ASK_TIER = re.compile(
    r"\bprod\b|\bprod[- ]|\bproduction\b|producci[oó]n|kargo\b.*\bprod|client-facing|"
    r"\bclientes?\b|\bcustomers?\b|outsider|externo|"
    r"pricing|\bprecios?\b|\bpay\b|payroll|n[oó]mina|salary|salario|\bpeople\b|personas?\b|"
    r"\bspend|\bgasto|daily cap|\$\s?\d|\d\s?(usd|eur|€)|presupuesto|"
    r"--admin|\badmin bypass|force[- ]push|--force|protected branch|rama protegida|"
    r"secret|secreto|credential|credencial|\btoken\b|irreversib|irrevocab|"
    r"ruleset|\bterraform apply|\bdrop table|\bdelete from|"
    r"granj|\bfarms?\b|ganader|difundid|broadcast|whatsapp|e-?mail|\bcorreo|\bvets?\b|veterinari|"
    r"distribu|linkedin|\bpro\b|\bprod|live (db|database)|base de datos (en vivo|real)|migraci[oó]n|migration|"
    r"(push\w*|subo\b)[^?]{0,30}\b(main|master|develop)\b|--no-verify|"
    r"(disabl\w*|desactiv\w*)[^?]{0,40}\b(guard|hook)|\b(guard|hook)\w*[^?]{0,40}\b(disabl|desactiv)\w*|"
    r"\bclients?\b|\busers\b|usuari|\bprice|invoice|factura|slack connect|newsletter|anuncio|"
    r"announcement|release notes|"
    r"\bdelet\w*[^?]{0,30}\bbranch|\b(borr|elimin)\w*[^?]{0,30}\b(rama|branch)",
    re.I)
# A genuine design or product question.
DESIGN = re.compile(
    r"\bprefer|prefieres|prefiere|which (of|one|do|should|is|option)|\bcu[aá]l (de|prefieres|es)|"
    r"qu[eé] (prefieres|opci[oó]n|opinas)|\b(option|opci[oó]n|opt)\s*[a-c1-3]\b|"
    r"\b(a|b)\)|\b(a|b)\s*\([^)]*\)\s*(or|o)\s*(b|c)\b|\bA\b[^?]{0,80}\b(or|o)\b\s+\(?B\b|"
    r"\b1/2/3\b|\bdefault\b.*\b(three|tres)\b|\b(three|tres) (of these|opciones|options)",
    re.I)

PERMISSION_EN = re.compile(
    r"\b(shall i|should i|want me to|do you want me to|would you like me to|"
    r"ok to|okay to|ok for me to|can i|may i|let me know if you want me to|"
    r"is it ok(ay)? (if i|to))\b", re.I)
PERMISSION_ES = re.compile(r"¿")
OK_PARA = re.compile(r"\btu ok para\b", re.I)
# Questions with no "?" at the end that still ask for a go-ahead.
OPEN_ASK = re.compile(r"let me know if you want me to|\btu ok para\b|avísame si quieres que|"
                      r"d[ií]me si quieres que", re.I)
TELL_MERGED = re.compile(
    r"tell me (when|once|after) (it'?s|it is|that'?s|they'?re|they are|you'?ve|you have|this is)?\s*"
    r"(been )?merged|let me know (when|once|after) [^.?!\n]{0,30}merge|"
    r"av[ií]same (cuando|una vez que|en cuanto) [^.?!\n]{0,30}merg|"
    r"d[ií]me (cuando|una vez que|en cuanto) [^.?!\n]{0,30}merg|"
    r"d[ií]me cuando est[eé] mergead", re.I)

MERGE = re.compile(r"\bmerg(e|ear|eo|eas|ing)\b|\bmergeo\b|\bmergea\b|\bmergear\b", re.I)
# verb label -> pattern on the question (lowercase-insensitive)
VERBS = [
    ("rerun-ci", re.compile(r"re-?run|relanz\w+ (el )?ci\b|lanz\w+ (el )?ci\b|reejecut\w+ (el )?ci\b|"
                            r"\bci\b.*\b(re-?run|otra vez)", re.I)),
    ("deploy-dev", re.compile(r"(deploy\w*|despleg\w+|despliego)\b[^?]{0,40}\b(dev|staging|desarrollo)\b", re.I)),
    ("launch", re.compile(r"\b(launch|lanzo|lanzar|arranco|arrancar|spin up|start (a |the |an )?"
                          r"(pm|agent|worker|review|reviewer|implementer)|inicio (el|un) (pm|agente|worker|review))", re.I)),
    ("publish", re.compile(r"\b(publish|publico|publicar)\b", re.I)),
    ("send-reply", re.compile(r"(?=.*\bslack\b)\b(send|env[ií]o|enviar|mando|post|posteo|respondo|reply|"
                              r"respond|respuesta|response)\b", re.I)),
    ("push", re.compile(r"\bpush\b|\bpusheo\b|\bhago push\b|\bsubo (la|el|mi) (rama|branch|cambio)", re.I)),
    ("open-pr", re.compile(r"\b(open|abro|abrir|create|creo|crear)\b[^?]{0,15}\b(pr|pull request|issue)\b", re.I)),
    ("comment", re.compile(r"\b(comment on|comento|comentar)\b[^?]{0,20}\b(pr|issue|pull request)\b", re.I)),
    ("proceed", re.compile(r"(\b(shall i|should i|want me to|do you want me to) (proceed|continue|go ahead|keep going)\b)|"
                           r"(^|¿)\s*(sigo|procedo|contin[uú]o|seguimos|adelante)\b|"
                           r"\b(proceed|go ahead|continue|keep going)\b[^?]{0,10}\?$", re.I)),
]
SLUG = re.compile(r"(?<![\w/.-])(?:[A-Za-z0-9_.-]+/)?([A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*)#\d+|"
                  r"github\.com/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)")
PATH_SLUG = re.compile(r"(?<![\w/.-])[A-Za-z][A-Za-z0-9_-]*/([A-Za-z][A-Za-z0-9_.-]*[A-Za-z0-9])(?![\w/.-])")


def strip_markup(text):
    """Drop fenced code. None when the message ends inside or right after a code block
    or a quote: not a clean question."""
    t = text.rstrip()
    if t.endswith("```") or t.count("```") % 2:
        return None
    return re.sub(r"```.*?```", "\n\n", t, flags=re.S).rstrip()


def final_unit(text):
    """(question_or_sentence, ends_with_question_mark) from the tail of the message."""
    clean = strip_markup(text)
    if clean is None:
        return None, False
    paras = [p for p in re.split(r"\n\s*\n", clean) if p.strip()]
    if not paras:
        return None, False
    last = paras[-1].strip()
    lines = [l for l in last.splitlines() if l.strip()]
    if all(l.lstrip().startswith(">") for l in lines):
        return None, False  # a quote
    tail = last[-TAIL_CHARS:].rstrip()
    core = tail.rstrip(CLOSERS)
    if core and core[-1] in QUOTES:
        return None, False  # ends in a quotation
    if not core.endswith("?"):
        return tail, False
    if "¿" in tail:
        q = tail[tail.rindex("¿"):]
    else:
        parts = re.split(r"(?<=[.!?:;])\s+|\n", tail)
        q = parts[-1] if parts else tail
        if len(q) < 3 and len(parts) > 1:
            q = parts[-2] + " " + q
    q = q.strip()
    if q[:1] in QUOTES:
        return None, False
    # A question can sit inside quotation marks: ends with ? but opens a quote.
    if q.count('"') % 2 or q.count("“") != q.count("”"):
        return None, False
    return q, True


NOT_REPO = {
    "the", "this", "that", "my", "your", "our", "a", "an", "it", "its", "one", "each", "every", "all", "any",
    "el", "la", "lo", "los", "las", "un", "una", "este", "esta", "tu", "mi", "su", "ese", "esa",
    "verde", "rojo", "green", "red", "main", "master", "develop", "dev", "staging", "ci", "pr", "prs",
    "when", "once", "cuando", "cuanto", "orden", "order", "case", "caso", "total", "general", "paralelo",
    "parallel", "seguida", "vez", "serie", "series", "cambio", "fix", "now", "ahora", "hoy", "today",
    "tests", "test", "checks", "check", "review", "reviewed", "draft", "merge", "mergeo", "next", "last",
    "same", "mismo", "misma", "other", "otro", "otra", "both", "ambos", "ambas", "full", "short", "long",
    "and", "or", "y", "o", "if", "si", "with", "con", "sin", "to", "al", "del", "de", "por", "para",
}
STOP_BEFORE_PR = {"the", "this", "that", "my", "your", "our", "a", "an", "same", "other", "each", "open",
                  "draft", "new", "mi", "tu", "el", "la", "un", "una", "este", "esta", "ese", "esa"}
NAMED_BEFORE = re.compile(r"(?<![\w-])([A-Za-z][\w.-]*)\s+(?:PR|pull request|repo|repository)\b")
NAMED_AFTER = re.compile(r"\b(?:en|on|in|for|de|of)\s+(?:(?:the|el|la|los|las)\s+)?([A-Za-z][\w.-]*)", re.I)


def loose_names(text):
    """Bare repo-like tokens: "<name> PR", "on/en <name>"."""
    out = set()
    for m in NAMED_BEFORE.finditer(text):
        t = m.group(1).strip(".-").lower()
        if t and t not in STOP_BEFORE_PR and t not in NOT_REPO:
            out.add(t)
    for m in NAMED_AFTER.finditer(text):
        t = m.group(1).strip(".-").lower()
        if t and t not in NOT_REPO:
            out.add(t)
    return out


def repos_in(text, internal):
    names = loose_names(text)
    for m in SLUG.finditer(text):
        names.add((m.group(1) or m.group(2)).lower())
    for m in PATH_SLUG.finditer(text):
        names.add(m.group(1).lower())
    for r in internal:
        if re.search(r"(?<![\w-])" + re.escape(r.lower().split("/")[-1]) + r"(?![\w-])", text.lower()):
            names.add(r.lower().split("/")[-1])
    return names


HYPHENATED = re.compile(r"(?<![\w-])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+(?![\w-])")
PRODUCT = re.compile(r"\b(rumi\w*|cowtrol\w*|hermes\w*|k8s\w*|kargo|litellm|fontan|innobot|aristeo)\b", re.I)
CAPITALISED = re.compile(r"(?<![.!?¿¡:\n(])\s(?:[A-Z][a-z]{2,})\b")
OUTSIDER = re.compile(r"\b(from|de)\s+[A-Z][\w&.-]*|slack connect")


def only_internal_repo(text, internal):
    """True when the message names an internal repo and no other repo-like or product token.
    Without that (an unknown, client-facing or unnamed repo) a merge question is not flagged."""
    low = text.lower()
    named = {r for r in internal if re.search(r"(?<![\w-])" + re.escape(r) + r"(?![\w-])", low)}
    if not named:
        return False
    others = set(loose_names(text))
    others |= {m.group(0).lower() for m in HYPHENATED.finditer(text)}
    others |= {m.group(0).lower() for m in PRODUCT.finditer(text)}
    for m in SLUG.finditer(text):
        others.add((m.group(1) or m.group(2)).lower())
    for m in PATH_SLUG.finditer(text):
        others.add(m.group(1).lower())
    if others - internal:
        return False
    return not CAPITALISED.search(text)


def classify(text, cfg_all, cwd=None):
    """(verdict, verb, tier, question). verdict is "flag", "ask-tier" or None."""
    raw_tail = text.rstrip()[-TAIL_CHARS:]
    if strip_markup(text) is not None and TELL_MERGED.search(raw_tail) and not _quoted(raw_tail):
        m = TELL_MERGED.search(raw_tail)
        return "flag", "tell-me-when-merged", "do-and-log", raw_tail[max(0, m.start() - 20):m.end() + 40]
    unit, is_q = final_unit(text)
    if not unit:
        return None, None, None, None
    if is_q:
        permission = PERMISSION_EN.search(unit) or "¿" in unit or OK_PARA.search(unit) or unit.endswith("?")
    else:
        permission = OPEN_ASK.search(unit)
    if not permission:
        return None, None, None, None
    verb = None
    for label, rx in VERBS:
        if rx.search(unit):
            verb = label
            break
    if verb is None and MERGE.search(unit):
        verb = "merge"
    if verb is None:
        return None, None, None, None
    if is_q and not (PERMISSION_EN.search(unit) or "¿" in unit or unit.endswith("?")):
        return None, None, None, None
    # A bare "¿sigo?" needs the yes/no shape; a real question word makes it a design question.
    if re.search(r"\b(which|what|how|qu[eé]|cu[aá]l|c[oó]mo)\b", unit, re.I) \
            and verb != "proceed":
        return None, None, None, None
    pos = text.rstrip().rfind(unit[:60])
    start = max(0, (pos if pos >= 0 else len(text) - len(unit)) - CONTEXT_CHARS)
    context = text[start:]
    if DESIGN.search(unit) or DESIGN.search(context[-300:]):
        return None, None, None, None
    if ASK_TIER.search(context):
        return "ask-tier", verb, None, unit
    internal = {str(r).lower().split("/")[-1] for r in (cfg_all.get("internal_repos") or [])}
    if MERGE.search(unit) and not only_internal_repo(text[-2000:], internal):
        return None, None, None, None  # merge: one explicit internal repo and nothing else
    if verb == "send-reply" and OUTSIDER.search(unit):
        return None, None, None, None
    return "flag", verb, "do-and-log" if MERGE.search(unit) else "do", unit


def _quoted(tail):
    last = [l for l in tail.splitlines() if l.strip()]
    return bool(last) and last[-1].lstrip().startswith(">")


# ------------------------------------------------------------------ action state

def is_director(session_id):
    safe = SAFE_ID.sub("_", str(session_id))[:120]
    if safe in ("", ".", ".."):
        safe = "_" + safe
    return os.path.exists(os.path.join(STATE_ROOT, "director", safe))


def count_block(session_id, cap):
    """Record a block; False when the session already hit the cap."""
    d = os.path.join(STATE_ROOT, "ask-guard")
    os.makedirs(d, exist_ok=True)
    safe = SAFE_ID.sub("_", str(session_id))[:120] or "_"
    path = os.path.join(d, safe)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    with os.fdopen(fd, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            n = int(f.read().strip() or 0)
        except ValueError:
            n = 0
        if n >= cap:
            return False
        f.seek(0)
        f.truncate()
        f.write(str(n + 1))
    return True


def inbox_append(session_id, question, verb):
    os.makedirs(INBOX, exist_ok=True)
    path = os.path.join(INBOX, datetime.date.today().isoformat() + ".md")
    heading = "## Asked instead of acted"
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    with os.fdopen(fd, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        heads = [l.strip() for l in text.splitlines() if l.startswith("## ")]
        out = ""
        if not heads or heads[-1] != heading:
            if text and not text.endswith("\n"):
                out += "\n"
            if text.strip():
                out += "\n"
            out += heading + "\n\n"
        elif text and not text.endswith("\n"):
            out += "\n"
        out += "- session %s (%s): %s\n" % (str(session_id)[:12], verb, " ".join(question.split())[:300])
        f.write(out)


def reason_for(verb, director):
    if verb == "tell-me-when-merged":
        base = ("Do not ask the person to tell you it was merged. Write a MERGE-ASK line with "
                "`~/.claude/bin/merge-ask <pr-url> --after \"<next step>\"` and finish; "
                "merge-watch wakes you when it merges.")
        return base + (" You are a director: have the PM write it." if director else "")
    base = ("Your last message asks the person for permission to do work the autonomy policy "
            "already allows (Do / Do and log). ")
    if director:
        return base + ("Delegate it to the PM or a worker now and report the result; do not run it "
                       "yourself. If it is really an Ask-tier item, write it to ~/.claude/inbox/<date>.md "
                       "with a default and keep working.")
    return base + ("Do it now and report the result. If it is really an Ask-tier item, write it to "
                   "~/.claude/inbox/<date>.md with a default and keep working.")


# -------------------------------------------------------------------------- main

def decide(data):
    """The block reason, or None to allow."""
    sid = data.get("session_id")
    if data.get("stop_hook_active"):
        log(data, "skip", why="stop_hook_active")
        return None
    path = data.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    text = last_assistant_text(path)
    if not text:
        return None
    all_cfg = load_all()
    cfg = load_config(all_cfg)
    verdict, verb, tier, question = classify(text, all_cfg, data.get("cwd"))
    if verdict is None:
        return None
    snippet = " ".join(question.split())[:160]
    if verdict == "ask-tier":
        log(data, "ask-tier", verb=verb, snippet=snippet)
        return None
    if not enforcing(cfg, data):
        log(data, "ask-would-block", tier=tier, verb=verb, snippet=snippet)
        return None
    if str(cfg.get("on_flag") or "block").lower() == "inbox":
        inbox_append(sid, question, verb)
        log(data, "ask-inbox", tier=tier, verb=verb, snippet=snippet)
        return None
    try:
        cap = max(0, int(cfg.get("max_blocks", DEFAULT_MAX_BLOCKS)))
    except (TypeError, ValueError):
        cap = DEFAULT_MAX_BLOCKS
    if not count_block(sid, cap):
        log(data, "skip", why="max_blocks", tier=tier, verb=verb, snippet=snippet)
        return None
    log(data, "ask-block", tier=tier, verb=verb, snippet=snippet)
    return reason_for(verb, is_director(sid))


DEADLINE_MSG = ("ask-guard: {what} while checking your last message. If it asks the person for "
                "permission to do Do / Do and log work, do that work now and report the result; "
                "otherwise end the turn again.")


def deadline_policy():
    """Whether a fallback blocks: settled before the deadline starts, from the
    same config read as the normal path, so the fallback does no I/O (#81)."""
    cfg = load_config(load_all())
    try:
        on = datetime.date.today() >= datetime.date.fromisoformat(str(cfg.get("enforce_from") or DEFAULT_ENFORCE_FROM))
    except ValueError:  # an unreadable date keeps observing
        on = False
    return on and str(cfg.get("on_flag") or "block").lower() != "inbox"


def deadline_block(block):
    """Out of time (or no valid decision): block when enforcing, else only log."""
    def payload(data, why="deadline"):
        if not block or data.get("stop_hook_active"):
            return None
        return {"decision": "block", "reason": DEADLINE_MSG.format(what=deadline.WHY.get(why, deadline.WHY["deadline"]))}
    return payload


def main():
    block = deadline_policy()
    try:
        deadline.start("ask-guard", OBSERVE_LOG, deadline_block(block))
        no_deadline = False
    except Exception:  # no helper, or it failed: block when enforcing, skip the slow work
        no_deadline = True
    try:
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict):
            return
        if no_deadline:
            reason = DEADLINE_MSG.format(what="guard deadline unavailable") if (
                block and not data.get("stop_hook_active")) else None
        else:
            reason = decide(data)
    except Exception:
        return
    if reason:
        sys.stdout.write(json.dumps({"decision": "block", "reason": reason}) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
