"""Human-prompt filter for extract.py (importable, no side effects).

A "human prompt" is text Alvaro typed. Everything else is dropped, with a rule name:

Metadata rules (preferred, read from the transcript JSONL entry):
  child-session  (label) the entry is in a subagent transcript (`/subagents/` path, `isSidechain`),
                 or the session is a child: its first user message is a delegation brief
                 (see DELEGATION_PREFIXES) or carries origin.kind coordinator/peer.
  origin         the entry itself is not human: `promptSource` == "system", `turnOrigin` in
                 {task_notification, scheduled}, or `origin.kind` in {task-notification,
                 coordinator, peer}. In a child session a prompt that no origin/text rule drops
                 is a human typing into the thread and is kept; a dropped one is labelled
                 child-session. Subagent (sidechain) entries are always dropped.
  Fields used: isSidechain, origin.kind, promptSource, turnOrigin (+ file path, first message).
  Explicit human markers (`promptSource` typed/suggestion_accepted, `origin.kind` human) win
  over the text rules. T3 Code user turns also carry promptSource "sdk", so a plain "si"
  there is still a human prompt; only the text of the first message tells a child apart.

Text rules (fallback, per prompt, when metadata does not decide):
  delegation     "[T3 Code: the agent in T3 thread ...", "Delegated task", "Act as ", Slack bridge
  notification   <task-notification>, "[SYSTEM NOTIFICATION", teammate/coordinator messages
  harness        any text starting with "<" (system reminders, command output), skill bodies,
                 "This session is being continued", context handoffs
  json           the whole text parses as a JSON object/array (idle_notification, reviewer verdicts)
  long           more than MAX_CHARS characters (pasted reports)
"""
import json
import re

MAX_CHARS = 4000

DELEGATION_PREFIXES = (
    "[T3 Code: the agent", "Delegated task", "Act as ", "[Slack thread:", "=== docs/learnings.md",
)
NOTIFICATION_PREFIXES = (
    "<task-notification>", "[SYSTEM NOTIFICATION", "Another Claude session sent",
    "The coordinator sent",
)
HARNESS_PREFIXES = (
    "Base directory for this skill", "This session is being continued", "Context handoff",
)
NON_HUMAN_KINDS = {"task-notification", "coordinator", "peer"}
NON_HUMAN_TURNS = {"task_notification", "scheduled"}
HUMAN_SOURCES = {"typed", "suggestion_accepted"}


def _kind(entry):
    o = entry.get("origin")
    return o.get("kind") if isinstance(o, dict) else None


def is_human_marked(entry):
    return (entry.get("promptSource") in HUMAN_SOURCES or _kind(entry) == "human"
            or entry.get("turnOrigin") == "human")


def is_json(txt):
    t = txt.strip()
    if not t or t[0] not in "{[":
        return False
    try:
        return isinstance(json.loads(t), (dict, list))
    except ValueError:
        return False


def child_session(first_entry, first_text):
    """True when the session was started by an agent, judged from its first user message."""
    if first_entry is None or is_human_marked(first_entry):
        return False
    if _kind(first_entry) in NON_HUMAN_KINDS or first_entry.get("promptSource") == "system":
        return True
    return first_text.lstrip().startswith(DELEGATION_PREFIXES)


def drop_rule(entry, txt, child=False):
    """Return the rule that drops this prompt from the human metrics, or None to keep it."""
    if entry.get("isSidechain"):
        return "child-session"
    if is_human_marked(entry):
        return "long" if len(txt) > MAX_CHARS else None
    rule = _text_rule(entry, txt)
    # In a child session a prompt that no origin/text rule drops is a human typing into the thread.
    return "child-session" if (child and rule) else rule


def _text_rule(entry, txt):
    if (entry.get("promptSource") == "system" or entry.get("turnOrigin") in NON_HUMAN_TURNS
            or _kind(entry) in NON_HUMAN_KINDS):
        return "origin"
    t = txt.lstrip()
    if t.startswith(DELEGATION_PREFIXES):
        return "delegation"
    if t.startswith(NOTIFICATION_PREFIXES):
        return "notification"
    if t.startswith("<") or t.startswith(HARNESS_PREFIXES):
        return "harness"
    if is_json(txt):
        return "json"
    if len(txt) > MAX_CHARS:
        return "long"
    return None


_NEG = re.compile(r"\b(no|not|never|nunca|nada|sin|ni|without|don'?t|dont|do not|doesn'?t|"
                  r"cannot|can'?t|forbid\w*|prohib\w*|evita\w*|avoid)\b", re.I)
_ADMIN = re.compile(r"--admin\b|\badmin(?:istrator)?\b.{0,20}\b(bypass|merge)\b|"
                    r"\b(bypass|merge|usa\w*|use)\b.{0,30}\badmin\b|\bbypass\b.{0,30}\b(ruleset|rule|protection)",
                    re.I)


_PASTED_ERR = re.compile(r"administrator privileges|is not mergeable|base branch policy prohibits|"
                         r"^\s*(error|fatal|gh:)", re.I | re.M)


def is_admin_request(txt):
    """A request to use admin bypass; mentions under a negation or in pasted gh errors do not count."""
    if _PASTED_ERR.search(txt):
        return False
    for sent in re.split(r"[.;!?\n]+", txt):
        if _ADMIN.search(sent) and not _NEG.search(sent):
            return True
    return False


def old_admin(t):
    t = t.lower()
    return 'admin' in t and ('bypass' in t or 'merge' in t)


def metrics(texts):
    """KEY METRICS counts over lowercase-able human prompt texts."""
    hum = [t.strip().lower() for t in texts]
    return {
        "human prompts": len(hum),
        "bare approvals": sum(1 for t in hum if len(t) < 30 and re.fullmatch(
            r"(ok|si|sí|yes|go|dale|push|listo|merged)[ ,.!a-zá-ú]*", t)),
        "'what is left for me'": sum(1 for t in hum if re.search(
            r"falta (algo|exactamente)|por mi parte|puedo cerrar|what.?s (left|missing)|can i close", t)),
        "'X replied' relays": sum(1 for t in hum if re.search(
            r"contest[oó]|me dice|me pregunta|ya respondi", t)),
        "'session opened' notices": sum(1 for t in hum if re.search(
            r"\babiert[ao]s?\b|sesi[oó]n abierta", t)),
    }
