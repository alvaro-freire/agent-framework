"""Local shadow routing. No network, spawn, credential lookup or guard decisions."""
import hashlib
import json
from pathlib import Path
import sqlite3
import time

VERSION = 1
# Optional observations for shadow comparisons only.
FEATURES = {
    "task_kind": ("feature", "bugfix", "refactor", "docs", "test", "review", "research",
                  "design", "coordination", "other"),
    "file_band": ("none", "one", "few", "many"),
    "spec_clarity": ("clear", "partial", "unclear"),
    "tests": ("present", "absent", "unknown"),
    "familiarity": ("low", "medium", "high"),
    "dependencies": ("none", "few", "many"),
    "prior_attempts": ("none", "one", "multiple"),
    "sensitivity": ("ordinary", "elevated"),
    "reasoning": ("low", "medium", "high"),
    "verification": ("none", "manual", "automated", "both"),
}

TIERS = {"implement": "normal", "extract": "small", "design": "top",
         "pm": "top", "director": "top", "debug": "top", "review": "top"}
ROLES = {"unknown": None, "status": None, "extract": "fast", "implement": "default",
         "pm": "architect", "director": "architect", "design": "architect",
         "debug": "reasoning", "review": "code-review"}
VENDORS = ("unknown", "claude", "codex", "cursor", "other")
EFFORT = ("unknown", "low", "medium", "high", "xhigh", "max")


def private_path(filename):
    root = Path.home() / ".claude" / "dispatch"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / filename
    if root.is_symlink() or path.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("private dispatch directory required")
    return path


def coverage_schema(db):
    db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS allocations(
            day TEXT, role TEXT, action TEXT, reason TEXT, n INTEGER, PRIMARY KEY(day,role,action,reason));
        CREATE TABLE IF NOT EXISTS candidates(
            id TEXT PRIMARY KEY, day TEXT, role TEXT, skip TEXT,
            risk TEXT NOT NULL DEFAULT 'small', head_hash TEXT, slot TEXT);
    """)
    with db:
        # Legacy candidates were exclusively small-risk implement/extract.
        columns = {row[1] for row in db.execute("PRAGMA table_info(candidates)")}
        if "risk" not in columns:
            db.execute("ALTER TABLE candidates ADD COLUMN risk TEXT NOT NULL DEFAULT 'small'")
        if "head_hash" not in columns:
            db.execute("ALTER TABLE candidates ADD COLUMN head_hash TEXT")
        if "slot" not in columns:
            db.execute("ALTER TABLE candidates ADD COLUMN slot TEXT")


def open_db():
    db = sqlite3.connect(private_path("shadow.sqlite3"), timeout=0.25)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS routes(
            id TEXT PRIMARY KEY, ts INTEGER, parent TEXT, surface TEXT, role TEXT,
            instance TEXT, effort TEXT, vendor TEXT, risk INTEGER, response TEXT);
        CREATE TABLE IF NOT EXISTS limits(
            instance TEXT PRIMARY KEY, ts INTEGER, state TEXT, until_ts INTEGER);
        CREATE TABLE IF NOT EXISTS explicit_limits(
            instance TEXT PRIMARY KEY, exhausted_ts INTEGER, available_ts INTEGER);
        CREATE TABLE IF NOT EXISTS throttles(
            instance TEXT PRIMARY KEY, ts INTEGER, until_ts INTEGER);
        CREATE TABLE IF NOT EXISTS outcomes(
            id TEXT, ts INTEGER, result TEXT, fresh INTEGER, elapsed INTEGER,
            PRIMARY KEY(id, result));
    """)
    return db


def _id(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing identifier")
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _enum(value, allowed):
    if value not in allowed:
        raise ValueError("invalid enumeration")
    return value


def _number(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("nonnegative integer expected")
    return value


def _now(now):
    return int(time.time() if now is None else now)


def capacity(db, req, now=None):
    """Order hard limits independently of throttles and passive recovery."""
    state = _enum(req["state"], ("throttled", "exhausted", "available"))
    now = _now(now)
    until = _number(req.get("until"))
    if state == "throttled" and until is None:
        until = now + 60
    if state == "exhausted" and until is not None and until <= now:
        until = None  # Not a reset time still to come, such as a number of seconds to wait.
    key = _id(req["instance"])
    hold = None  # A throttle on an exhausted seat, kept apart from the quota reset.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT ts,state,until_ts FROM limits WHERE instance=?", (key,)).fetchone()
        latest, prior, expiry = row or (-1, None, None)
        history = db.execute("SELECT exhausted_ts,available_ts FROM explicit_limits WHERE instance=?",
                             (key,)).fetchone()
        # A legacy available row may reflect a passive probe. Only seed a hard block.
        exhausted, available = history or (latest if prior == "exhausted" else -1, -1)
        if state != "throttled":
            previous = max(exhausted, available)
            if state == "exhausted":
                exhausted = max(exhausted, now)
            else:
                available = max(available, now)
            db.execute("INSERT OR REPLACE INTO explicit_limits VALUES(?,?,?)",
                       (key, exhausted, available))
            # Delayed exhaustion still blocks a newer throttle, even after a
            # passive recovery. A delayed release cannot clear a newer signal.
            if now < previous or (state == "available" and now < latest):
                return {"updated": False}
        elif now < latest:
            # A throttle reported just before the exhaustion still counts,
            # whichever of the two was written first.
            if prior != "exhausted" or available >= now or (expiry is not None and expiry <= now):
                return {"updated": False}
            return {"updated": bool(db.execute(
                "INSERT INTO throttles VALUES(?,?,?) ON CONFLICT(instance) DO UPDATE SET "
                "ts=excluded.ts, until_ts=excluded.until_ts WHERE excluded.ts>=throttles.ts",
                (key, now, until)).rowcount)}
        elif prior == "exhausted" and (expiry is None or expiry > now):
            # Still out of quota. After the announced reset, the throttle
            # replaces the elapsed limit instead.
            hold, state, until = until, prior, expiry
        if state == prior == "exhausted" and until is None and expiry is not None and expiry > now:
            until = expiry  # A second report without the reset time must not erase it.
        if state == "exhausted" and prior == "throttled":
            hold = expiry
        if hold is not None:
            db.execute("INSERT OR REPLACE INTO throttles VALUES(?,?,?)",
                       (key, latest if prior == "throttled" else now, hold))
        elif state != "exhausted":
            db.execute("DELETE FROM throttles WHERE instance=?", (key,))
        db.execute("INSERT OR REPLACE INTO limits VALUES(?,?,?,?)",
                   (key, max(latest, now), state, until))
    if state == "exhausted" and until is None:
        return {"updated": True, "hint": "No future reset time: this seat stays blocked until someone records "
                                         "available. If the notice gives a reset time, resend with until "
                                         "(Unix seconds)."}
    return {"updated": True}


def _plan(req, role, vendor, state):
    if role == "review":
        author = _enum(req.get("author_vendor", "unknown"), VENDORS)
        lens = _enum(req.get("lens", "primary"), ("primary", "adversarial"))
        if (vendor in ("other", "unknown") or author in ("other", "unknown")
                or req.get("fresh") is not True):
            return "manual", None, "verify-panel"
        if lens == "primary" and vendor == author:
            return "manual", None, "independent-vendor-required"
        if lens == "adversarial" and req.get("risky") is not True:
            return "manual", None, "verify-risk"
    elif req.get("risky") is True:
        return "manual", None, "risk-policy"
    elif role == "status":
        return "tool", None, "deterministic"
    elif req.get("duplicate") is True:
        return "join", None, "already-pending"
    if state in ("exhausted", "throttled", "probe-due"):
        return "queue", None, state
    if role == "unknown":
        return "manual", None, "unclassified"
    if role == "implement" and req.get("verified_failure") is True:
        return "escalate", "reasoning", "reproduced-failure"
    if role != "review" and req.get("warm") is True:
        return "inline", None, "same-owner"
    return "spawn", ROLES[role], "role"


def decide(db, req, now=None):
    key = _id(req["request_id"])
    parent = _id(req["parent_id"]) if req.get("parent_id") else None
    instance = _id(req["instance"]) if req.get("instance") else None
    role = _enum(req.get("role", "unknown"), ROLES)
    vendor = _enum(req.get("vendor", "unknown"), VENDORS)
    surface = _enum(req.get("surface", "cli"), ("cli", "root", "native", "t3"))
    effort = _enum(req.get("effort", "unknown"), EFFORT)
    now = _now(now)
    for flag in ("warm", "duplicate", "verified_failure", "risky", "fresh"):
        if flag in req and type(req[flag]) is not bool:
            raise ValueError("invalid flag")
    with db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT response FROM routes WHERE id=?", (key,)).fetchone()
        if prior:
            return json.loads(prior[0])
        row = db.execute("SELECT state, until_ts FROM limits WHERE instance=? AND ts<=?", (instance, now)).fetchone()
        state = "unknown"
        if row:
            state, until = row
            if state != "available" and until is not None and now >= until:
                state = "probe-due"
        action, alias, reason = _plan(req, role, vendor, state)
        source = ("attempt" if req["request_id"].startswith("attempt:") else
                  "history" if req["request_id"].startswith(("t3:", "native:")) else "cli")
        response = dict(shadow=True, version=VERSION, source=source, action=action, alias=alias,
                        reason=reason, capacity=state,
                        effort="medium" if alias else None)
        db.execute("INSERT INTO routes VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (key, now, parent, surface, role, instance, effort, vendor,
                    req.get("risky"), json.dumps(response)))
    return response


def outcome(db, req, now=None):
    key = _id(req["request_id"])
    result = _enum(req["result"], ("started", "accepted", "blocked", "cancelled",
                                   "reopened", "failed"))
    with db:
        if not db.execute("SELECT 1 FROM routes WHERE id=?", (key,)).fetchone():
            raise ValueError("unknown request")
        cur = db.execute("INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?)",
                         (key, _now(now), result, _number(req.get("fresh_tokens")),
                          _number(req.get("elapsed_ms"))))
    return {"updated": bool(cur.rowcount)}


def summary(db):
    return {"routes": [dict(surface=s, role=r, instance=i, requested_effort=e, count=n,
                            **json.loads(response))
                       for s, r, i, e, response, n in db.execute("""
        SELECT surface,role,instance,effort,response,count(*) FROM routes GROUP BY 1,2,3,4,5""")],
            "outcomes": [dict(result=r, count=n, fresh_tokens=f, elapsed_ms=t)
                         for r, n, f, t in db.execute("""
        SELECT result,count(*),sum(fresh),sum(elapsed) FROM outcomes GROUP BY 1""")]}


def observer(db, event):
    """Claude PreToolUse measures attempts only. Ignore the brief and model entirely."""
    tool = event["tool_name"]
    inp = event["tool_input"]
    if tool in ("Agent", "Task"):
        surface = "native"
        role = {"reviewer": "review", "implementer": "implement", "scout": "extract"}.get(
            inp.get("subagent_type"), "unknown")
        instance = None
        effort = inp.get("effort")
        vendor = "claude"
    elif tool in ("mcp__t3-code__delegate_task", "mcp__t3_code__delegate_task",
                  "mcp__t3_code_direct__delegate_task"):
        surface = "t3"
        role = {"review": "review", "implementation": "implement", "design": "design"}.get(
            inp.get("role"), "unknown")
        target = inp.get("target") or {}
        instance = target.get("providerInstanceId")
        vendor = "unknown"
        opts = target.get("options") or {}
        if isinstance(opts, list):
            opts = {item.get("id"): item.get("value") for item in opts}
        effort = opts.get("effort") or opts.get("reasoningEffort") or opts.get("reasoning_effort")
        if isinstance(effort, dict):
            effort = effort.get("value")
    else:
        return
    decide(db, dict(request_id="attempt:" + event["session_id"] + ":" + event["tool_use_id"],
                    parent_id=event["session_id"], surface=surface, role=role, vendor=vendor,
                    instance=instance, effort=effort if effort in EFFORT else "unknown"))
