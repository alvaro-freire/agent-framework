"""Best-effort current PM context from local T3 and provider records."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3

TAIL = 4 << 20


def _session(home, thread):
    path = (home / ".t3/userdata/statev2.sqlite").resolve()
    if not path.is_relative_to(home):
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        db.execute("BEGIN")
        runs = db.execute("""
            SELECT ordinal, provider, provider_thread_id, requested_at
            FROM orchestration_v2_projection_runs WHERE thread_id=?
            ORDER BY ordinal DESC LIMIT 2""", (thread,)).fetchall()
        if not runs or (len(runs) == 2 and runs[0][0] == runs[1][0]):
            return
        ordinal, provider, ref, start = runs[0]
        vendor = provider.split("_")[0]
        if type(ordinal) is not int or vendor not in ("codex", "claudeAgent"):
            return
        rows = db.execute("""
            SELECT json_extract(payload_json, '$.nativeThreadRef.nativeId')
            FROM orchestration_v2_projection_provider_threads
            WHERE thread_id=? AND provider=? AND provider_thread_id=? LIMIT 2""",
                          (thread, provider, ref)).fetchall()
        if len(rows) != 1:
            return
        native = rows[0][0]
        if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", native):
            return
        if db.execute("""
            SELECT 1 FROM orchestration_v2_projection_provider_threads
            WHERE thread_id<>? AND json_valid(payload_json)
              AND json_extract(payload_json, '$.nativeThreadRef.nativeId')=? LIMIT 1""",
                      (thread, native)).fetchone():
            return
        return vendor, native, _time(start)


def _time(stamp):
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError
    return value


def _latest(path, vendor, start):
    with path.open("rb") as source:
        offset = max(0, source.seek(0, 2) - TAIL)
        source.seek(offset)
        lines = source.read(TAIL).splitlines()
    for raw in reversed(lines[bool(offset):]):
        row = json.loads(raw)
        if vendor == "claudeAgent":
            if row.get("isSidechain"):
                continue
            if row.get("subtype") == "compact_boundary":
                return
            if row.get("type") != "assistant":
                continue
            usage = row["message"]["usage"]
            counts = [usage[k] for k in ("input_tokens", "output_tokens",
                                          "cache_read_input_tokens", "cache_creation_input_tokens")]
        else:
            if row.get("type") == "compacted":
                return
            if row.get("type") != "event_msg":
                continue
            payload = row["payload"]
            if payload.get("type") == "context_compacted":
                return
            if payload.get("type") != "token_count":
                continue
            # Cached inputs are already included. Never use cumulative totals.
            usage = payload["info"]["last_token_usage"]
            counts = [usage["input_tokens"], usage["output_tokens"]]
        if _time(row["timestamp"]) < start or any(type(n) is not int or n < 0 for n in counts):
            return
        return sum(counts) or None


def active_tokens(thread_id):
    """Return latest main-thread input plus output, or None when uncertain."""
    try:
        home = Path.home().resolve()
        session = _session(home, thread_id)
        if not session:
            return
        vendor, native, start = session
        pattern = (".claude/projects/*/" + native + ".jsonl" if vendor == "claudeAgent"
                   else ".codex/sessions/*/*/*/rollout-*-" + native + ".jsonl")
        paths = home.glob(pattern)
        path = next(paths, None)
        if (path and next(paths, None) is None and path.is_file()
                and path.resolve().is_relative_to(home) and not path.is_symlink()):
            return _latest(path, vendor, start)
    except (OSError, sqlite3.Error, TypeError, KeyError, ValueError, AttributeError, RuntimeError):
        return None
