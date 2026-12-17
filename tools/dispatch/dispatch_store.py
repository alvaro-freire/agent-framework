"""Bounded lock waits for lease and capacity writers only."""
import sqlite3
import time

import dispatch


def open_store():
    # dispatch.open_db initializes the shared schema with a short timeout.
    deadline = time.monotonic() + 5
    while True:
        try:
            db = dispatch.open_db()
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    db.execute("PRAGMA busy_timeout=5000")
    return db
