"""Synthetic macOS counters and private in-memory admission transactions."""
import ctypes
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/dispatch"))
import resource_gate as gate

STATS = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages wired down:  200.
Anonymous pages: 300.
File-backed pages: 399.
Pages stored in compressor: 750.
Pages occupied by compressor: 100.
"""


class Measurements(unittest.TestCase):
    def test_per_cpu_counters_release_mach_buffer(self):
        data = (ctypes.c_uint32 * 8)(1, 2, 3, 0, 4, 5, 6, 1)
        for cores, size in [(2, 8), (2, 7), (0, 8)]:
            def read(host, flavor, cpu_out, counts_out, size_out):
                self.assertEqual((host, flavor), (23, 2))
                cpu_out._obj.value = cores
                size_out._obj.value = size
                ctypes.cast(counts_out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(data)
                return 0

            with patch.object(ctypes, "CDLL") as loader, patch.object(ctypes, "c_uint") as uint:
                lib = loader.return_value
                uint.in_dll.return_value.value = 42
                lib.mach_host_self.return_value = 23
                lib.host_processor_info.side_effect = read
                lib.vm_deallocate.return_value = 0
                if cores == 2 and size == 8:
                    self.assertEqual(gate._ticks(), (5, 7, 9, 1))
                else:
                    with self.assertRaises(ValueError):
                        gate._ticks()
                lib.vm_deallocate.assert_called_once()
                task, buffer, length = lib.vm_deallocate.call_args.args
                self.assertEqual((task, buffer.value, length.value), (42, ctypes.addressof(data), size * 4))

    def test_processor_query_error(self):
        with patch.object(ctypes, "CDLL") as loader, patch.object(ctypes, "c_uint"):
            lib = loader.return_value
            lib.host_processor_info.return_value = 1
            with self.assertRaises(ValueError):
                gate._ticks()
            lib.vm_deallocate.assert_not_called()

    def test_sample(self):
        with patch.object(sys, "platform", "darwin"), patch.object(gate.time, "sleep"), \
                patch.object(gate, "_ticks", side_effect=[(1, 2, 3, 0), (11, 12, 73, 10)]), \
                patch.object(subprocess, "check_output", side_effect=[STATS, "16384000\n2\n"]):
            self.assertEqual(gate._sample(), (30, 60, "warning"))

    def test_cached_ticks_recover_on_last_attempt(self):
        ticks = [(1, 2, 3, 0)] * 4 + [(11, 12, 73, 10)]
        with patch.object(sys, "platform", "darwin"), patch.object(gate.time, "sleep") as sleep, \
                patch.object(gate, "_ticks", side_effect=ticks), \
                patch.object(subprocess, "check_output", side_effect=[STATS, "16384000\n1\n"]):
            self.assertEqual(gate._sample(), (30, 60, "normal"))
            self.assertEqual(sleep.call_args_list, [call(0.15)] * 4)

    def test_stale_or_decreasing_ticks_fail_closed(self):
        first = (1, 2, 3, 0)
        for ticks in ([first] * 5, [first, (0, 3, 4, 0)]):
            with patch.object(sys, "platform", "darwin"), patch.object(gate.time, "sleep") as sleep, \
                    patch.object(gate, "_ticks", side_effect=ticks):
                self.assertEqual(gate.snapshot(None, 0), dict(action="manual", reason="resource-telemetry"))
                self.assertEqual(sleep.call_args_list, [call(0.15)] * (len(ticks) - 1))

    def test_reject_bad_counters(self):
        for end in [(1, 1, 1, 1), (0, 3, 1, 1)]:
            with self.assertRaises(ValueError):
                gate._cpu((1, 1, 1, 1), end)
        for data in ("", STATS.replace("Anonymous", "Other"), STATS * 2):
            with self.assertRaises(ValueError):
                gate._ram(data, 16384000)
        with self.assertRaises(ValueError):
            gate._ram(STATS, 1)


class Admission(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN IMMEDIATE")
        mock = patch.object(gate, "_sample", return_value=(40, 40, "normal"))
        self.sample = mock.start()
        self.addCleanup(mock.stop)

    def start(self, now=0, role="implement"):
        return gate.admit(self.db, role, str(now), now + 120, now)

    def status(self, now=0):
        return gate.snapshot(self.db, now)

    def test_read_only(self):
        self.db.execute("PRAGMA query_only=ON")
        for cpu, ram, band in [(79, 79, "normal"), (80, 20, "soft"), (20, 90, "hard")]:
            self.sample.return_value = cpu, ram, "normal"
            self.assertEqual(self.status()["band"], band)
            self.assertEqual(self.status()["reservations"], 0)

    def test_bad_readings(self):
        for value in [(float("nan"), 50, "normal"), (40, 101, "normal"),
                      (0, 0, "normal"), (10, 10, "unknown"), None]:
            self.sample.return_value = value
            self.assertEqual(self.start(), dict(action="manual", reason="resource-telemetry"))
        self.sample.side_effect = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.status(), dict(action="manual", reason="resource-telemetry"))

    def test_actual_pressure_and_margin(self):
        for cpu, ram, pressure, reason in [
                (90, 40, "normal", "limit"), (40, 90, "normal", "limit"),
                (30, 20, "warning", "pressure"), (30, 20, "critical", "pressure"),
                (85, 40, "normal", "projected"), (40, 86, "normal", "projected")]:
            self.sample.return_value = cpu, ram, pressure
            self.assertEqual(self.start(), dict(action="queue", reason="resource-" + reason,
                                                retry_after_s=15))
            self.assertEqual(self.status()["reservations"], 0)

    def test_grace(self):
        self.sample.return_value = 84, 40, "normal"
        self.assertIsNone(self.start())
        gate.release(self.db, "0", 0)
        gate.release(self.db, "0", 10)
        self.assertEqual(self.start(19)["reason"], "resource-projected")
        self.assertIsNone(self.start(20))
        self.assertEqual(self.status(20)["reservations"], 1)
        self.assertEqual(self.status(140)["reservations"], 0)

    def test_late_release(self):
        self.start()
        gate.release(self.db, "0", 119)
        self.assertEqual(self.status(138)["reservations"], 1)
        self.assertEqual(self.status(139)["reservations"], 0)

    def test_rollback(self):
        self.start()
        self.db.rollback()
        self.assertEqual(self.status()["reservations"], 0)

    def test_projection_below_soft_band(self):
        for n in range(3):
            self.assertIsNone(self.start(n))
        self.assertEqual(self.status(2)["reserved_cpu_pct"], 12)
        for reading in [(74, 40, "normal"), (40, 78, "normal")]:
            self.sample.return_value = reading
            self.assertEqual(self.start(3)["reason"], "resource-projected")

    def test_isolated_observation(self):
        self.start()
        gate.release(self.db, "0", 1)
        self.sample.return_value = 52, 47, "normal"
        self.assertIsNone(self.start(4))
        status = self.status(4)
        self.assertEqual(status["estimates"]["implement"], dict(cpu_pct=6, ram_pct=4))
        self.assertEqual(status["reserved_cpu_pct"], 10)
        self.assertEqual(status["estimates"]["extract"], dict(cpu_pct=2, ram_pct=2))

    def test_skip_overlap_spikes_and_stale(self):
        self.start()
        self.start(1)
        self.sample.return_value = 52, 47, "normal"
        self.start(5)
        self.start(126)
        self.sample.return_value = 70, 53, "normal"
        self.start(130)
        self.start(260)
        self.sample.return_value = 75, 58, "normal"
        self.start(281)
        self.assertEqual(self.status(281)["estimates"]["implement"], dict(cpu_pct=4, ram_pct=3))

    def test_recovery_refresh_and_expiry(self):
        self.sample.return_value = 90, 40, "normal"
        self.assertEqual(self.start()["reason"], "resource-limit")
        self.sample.return_value = 40, 40, "warning"
        self.assertEqual(self.start(10)["reason"], "resource-pressure")
        self.sample.return_value = 40, 40, "normal"
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.status(24)["recovery_s"], 1)
        self.db.execute("PRAGMA query_only=OFF")
        self.assertEqual(self.start(24), dict(action="queue", reason="resource-recovery",
                                              retry_after_s=1))
        self.assertIsNone(self.start(25))

    def test_rolling_p90_independent_of_ewma(self):
        for i in range(25):
            now = i * 150
            self.sample.return_value = 40, 40, "normal"
            self.assertIsNone(self.start(now))
            initial = self.status(now)["reserved_cpu_pct"]
            self.sample.return_value = (52, 48, "normal") if i < 5 else (40, 40, "normal")
            self.assertIsNone(self.start(now + 4))
            if i == 4:
                status = self.status(now + 4)
                self.assertEqual(status["estimates"]["implement"], dict(cpu_pct=12, ram_pct=8))
                self.assertEqual(status["reserved_cpu_pct"], initial + 12)
                self.assertEqual(status["estimates"]["review"], dict(cpu_pct=5, ram_pct=4))
        self.assertEqual(self.db.execute("SELECT count(*) FROM resource_deltas").fetchone(), (20,))
        self.db.execute("PRAGMA query_only=ON")
        estimate = self.status(now + 4)["estimates"]["implement"]
        self.assertGreater(estimate["cpu_pct"], 4)
        self.assertLess(estimate["cpu_pct"], 5)

    def test_percentile_expires_even_without_new_starts(self):
        self.start()
        self.db.executemany("INSERT INTO resource_deltas VALUES(?,?,?,?)",
                            [("implement", 0, 15, 11)] * 5)
        self.sample.return_value = 75, 40, "normal"
        self.assertEqual(self.start(gate.MAX_AGE - 1)["reason"], "resource-projected")
        self.assertIsNone(self.start(gate.MAX_AGE))
