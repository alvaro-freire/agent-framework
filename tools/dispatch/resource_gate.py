"""Local macOS resource admission. The caller owns the allocation transaction."""
import ctypes
import re
import subprocess
import sys
import time

import dispatch

GRACE = 20
RECOVERY = 15
WINDOW = 20
MAX_AGE = 3600
WARMUP = 5
FLOORS = {role: (5, 4) for role in dispatch.TIERS}
FLOORS.update(extract=(2, 2), implement=(4, 3))
MAX_COST = (15, 12)
PRESSURE = {"1": "normal", "2": "warning", "4": "critical"}


def _ticks():
    # PROCESSOR_CPU_LOAD_INFO returns user, system, idle and nice for each CPU.
    # host_statistics can serve cached totals during bursts of allocations.
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    task = ctypes.c_uint.in_dll(lib, "mach_task_self_").value
    cpus = ctypes.c_uint32()
    counts = ctypes.POINTER(ctypes.c_uint32)()
    size = ctypes.c_uint32()
    if lib.host_processor_info(lib.mach_host_self(), 2, ctypes.byref(cpus),
                               ctypes.byref(counts), ctypes.byref(size)) or not counts:
        raise ValueError
    try:
        if not cpus.value or size.value != 4 * cpus.value:
            raise ValueError
        return tuple(sum(counts[i:size.value:4]) for i in range(4))
    finally:
        if lib.vm_deallocate(task, ctypes.cast(counts, ctypes.c_void_p),
                             ctypes.c_size_t(4 * size.value)):
            raise ValueError


def _cpu(before, after):
    delta = [end - start for start, end in zip(before, after)]
    if len(delta) != 4 or min(delta) < 0 or not sum(delta):
        raise ValueError
    return 100 * (sum(delta) - delta[2]) / sum(delta)


def _ram(stats, total):
    # File-backed cache is reclaimable. Count physical compressor pages once.
    def number(pattern):
        values = re.findall(pattern, stats, re.MULTILINE)
        if len(values) != 1:
            raise ValueError
        return int(values[0])

    size = number(r"page size of (\d+) bytes")
    used = sum(number(r"^" + key + r":\s*(\d+)\.$") for key in
               ("Pages wired down", "Anonymous pages", "Pages occupied by compressor"))
    if size not in (4096, 16384) or not 0 < used * size <= total:
        raise ValueError
    return 100 * used * size / total


def _sample():
    if sys.platform != "darwin":
        raise ValueError

    def read(*args):
        return subprocess.check_output(args, timeout=1, stderr=subprocess.DEVNULL,
                                       env={"LC_ALL": "C"}, text=True)

    before = _ticks()
    # macOS can return cached counters. Retry only an unchanged tuple.
    for _ in range(4):
        time.sleep(0.15)
        after = _ticks()
        if after != before:
            break
    cpu = _cpu(before, after)
    stats = read("/usr/bin/vm_stat")
    total, level = read("/usr/sbin/sysctl", "-n", "hw.memsize",
                        "kern.memorystatus_vm_pressure_level").split()
    if level not in PRESSURE:
        raise ValueError
    return cpu, _ram(stats, int(total)), PRESSURE[level]


def _reading():
    try:
        cpu, ram, pressure = _sample()
        if 0 <= cpu <= 100 and 0 < ram <= 100 and pressure in PRESSURE.values():
            return cpu, ram, pressure
    except (AttributeError, OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    return None


def _initialized(db, table="resource_starts"):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def release(db, token_hash, now):
    if _initialized(db):
        db.execute("""UPDATE resource_starts SET expires=?, released=1
                      WHERE token=? AND released=0 AND expires>?""", (now + GRACE, token_hash, now))


def _reservations(db, now):
    costs = FLOORS.copy()
    count = cpu = ram = 0
    if _initialized(db):
        for role, c, r in db.execute("SELECT role,cpu,ram FROM resource_costs"):
            if role not in FLOORS or not all(low <= x <= high for low, x, high in
                                             zip(FLOORS[role], (c, r), MAX_COST)):
                raise ValueError
            costs[role] = (c, r)
        count, cpu, ram = db.execute("""SELECT count(*),coalesce(sum(cpu),0),coalesce(sum(ram),0)
                                        FROM resource_starts WHERE expires>?""", (now,)).fetchone()
    return count, cpu, ram, costs


def _band(cpu, ram, pressure):
    if pressure != "normal" or max(cpu, ram) >= 90:
        return "hard"
    return "soft" if max(cpu, ram) >= 80 else "normal"


def _estimates(db, costs, now):
    """Overlay nearest-rank p90 without feeding it back into the EWMA."""
    if not _initialized(db, "resource_deltas"):
        return costs
    for role, baseline in costs.items():
        rows = db.execute("""SELECT cpu,ram FROM resource_deltas WHERE role=?
                             AND observed>? AND observed<=? ORDER BY rowid DESC LIMIT ?""",
                          (role, now - MAX_AGE, now, WINDOW)).fetchall()
        if len(rows) >= WARMUP:
            rank = len(rows) - len(rows) // 10 - 1
            if any(not 0 <= x <= cap for row in rows for x, cap in zip(row, MAX_COST)):
                raise ValueError
            costs[role] = tuple(max(low, sorted(values)[rank])
                                for low, values in zip(baseline, zip(*rows)))
    return costs


def _recovery(db, now):
    if _initialized(db, "resource_pressure"):
        row = db.execute("SELECT observed FROM resource_pressure WHERE id=1").fetchone()
        if row:
            return max(0, row[0] + RECOVERY - now) if now >= row[0] else 0
    return 0


def snapshot(db, now):
    """Read-only even before the first allocation. Expose no lease identifiers."""
    sample = _reading()
    if sample is None:
        return dict(action="manual", reason="resource-telemetry")
    cpu, ram, pressure = sample
    count, c, r, costs = _reservations(db, now)
    return dict(cpu_pct=cpu, ram_pct=ram, pressure=pressure, band=_band(*sample),
                recovery_s=_recovery(db, now), reservations=count, reserved_cpu_pct=c, reserved_ram_pct=r,
                estimates={role: dict(cpu_pct=x, ram_pct=y) for role, (x, y) in _estimates(db, costs, now).items()})


def _observe(db, now, cpu, ram, costs):
    # One global delta per isolated launch, never process attribution. Overlapping
    # starts invalidate both baselines, even if one expires before the next read.
    row = db.execute("""SELECT role,started,base_cpu,base_ram FROM resource_starts
                        WHERE base_cpu IS NOT NULL""").fetchone()
    if not row or now - row[1] < 3:
        return
    role, started, old_cpu, old_ram = row
    db.execute("UPDATE resource_starts SET base_cpu=NULL,base_ram=NULL")
    delta = (cpu - old_cpu, ram - old_ram)
    if now - started > GRACE or any(abs(x) > cap for x, cap in zip(delta, MAX_COST)):
        return
    db.execute("INSERT INTO resource_deltas VALUES(?,?,?,?)",
               (role, now, max(0, delta[0]), max(0, delta[1])))
    db.execute("""DELETE FROM resource_deltas WHERE role=? AND rowid NOT IN
                  (SELECT rowid FROM resource_deltas WHERE role=? ORDER BY rowid DESC LIMIT ?)""",
               (role, role, WINDOW))
    # Smooth system noise and never train below the role's conservative floor.
    costs[role] = tuple(max(low, .75 * last + .25 * max(low, x))
                        for low, last, x in zip(FLOORS[role], costs[role], delta))
    db.execute("INSERT OR REPLACE INTO resource_costs VALUES(?,?,?)", (role, *costs[role]))


def admit(db, role, token_hash, expires, now):
    """Under BEGIN IMMEDIATE reserve a start, or return a fixed decision."""
    sample = _reading()
    if sample is None:
        return dict(action="manual", reason="resource-telemetry")
    cpu, ram, pressure = sample
    if _band(*sample) == "hard":
        db.execute("""CREATE TABLE IF NOT EXISTS resource_pressure(
            id INTEGER PRIMARY KEY, observed INTEGER)""")
        db.execute("INSERT OR REPLACE INTO resource_pressure VALUES(1,?)", (now,))
        if _initialized(db):
            db.execute("UPDATE resource_starts SET base_cpu=NULL,base_ram=NULL")
        reason = "resource-pressure" if pressure != "normal" else "resource-limit"
        return dict(action="queue", reason=reason, retry_after_s=RECOVERY)

    db.execute("""CREATE TABLE IF NOT EXISTS resource_deltas(
        role TEXT, observed INTEGER, cpu REAL, ram REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS resource_starts(
        token TEXT PRIMARY KEY, role TEXT, started INTEGER, expires INTEGER,
        cpu REAL, ram REAL, base_cpu REAL, base_ram REAL, released INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS resource_costs(
        role TEXT PRIMARY KEY, cpu REAL, ram REAL)""")
    db.execute("DELETE FROM resource_starts WHERE expires<=?", (now,))
    count, reserved_cpu, reserved_ram, costs = _reservations(db, now)
    _observe(db, now, cpu, ram, costs)
    c, r = _estimates(db, costs, now)[role]
    projected = max(cpu + reserved_cpu + c, ram + reserved_ram + r)
    margin = 1 if max(cpu + reserved_cpu, ram + reserved_ram) >= 80 else 0
    if projected + margin >= 90:
        return dict(action="queue", reason="resource-projected", retry_after_s=15)

    remaining = _recovery(db, now)
    if remaining:
        return dict(action="queue", reason="resource-recovery", retry_after_s=remaining)

    if count:
        db.execute("UPDATE resource_starts SET base_cpu=NULL,base_ram=NULL")
    db.execute("INSERT INTO resource_starts VALUES(?,?,?,?,?,?,?,?,0)",
               (token_hash, role, now, expires, c, r, None if count else cpu, None if count else ram))
    return None
