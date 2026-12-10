import os
import sys
import tempfile
import unittest
from pathlib import Path

from awqm.health_metrics import HealthSampler, process_usage, wal_bytes


class HealthMetricsTests(unittest.TestCase):
    def test_status_is_cached_for_five_minutes_and_warns_on_three_high_samples(self):
        tick = [0]
        calls = []
        memory = [20]
        def process():
            calls.append(tick[0])
            return memory[0], 4
        m = HealthSampler("service", probe=process, wal_probe=lambda _: 4,
                          clock=lambda: tick[0], rss_limit=10, wal_limit=10)
        with self.assertLogs("awqm.health", level="INFO") as logs:
            for current in (0, 120, 300, 599, 600, 601):
                tick[0] = current
                result = m.sample(Path("not recorded"))
            self.assertTrue(result["pressure_warning"])
            self.assertEqual(result["handle_count"], 4)
            self.assertGreaterEqual(result["python_threads"], 1)
            self.assertEqual(calls, [0, 300, 600])
            self.assertEqual(sum("WARNING" in line for line in logs.output), 1)
            self.assertNotIn("not recorded", str(logs.output))
            memory[0] = 2
            tick[0] = 900
            self.assertFalse(m.sample(Path("unused"))["pressure_warning"])

    def test_unavailable_and_copies_never_fabricate_zero(self):
        def unavailable():
            raise OSError("a private path")
        m = HealthSampler("desktop", probe=unavailable, wal_probe=lambda _: None, clock=lambda: 0)
        state = m.sample(Path("unused"))
        self.assertIsNone(state["rss_bytes"])
        self.assertIsNone(state["handle_count"])
        self.assertIsNone(state["wal_bytes"])
        state["rss_bytes"] = 123
        self.assertIsNone(m.sample(Path("unused"))["rss_bytes"])

    @unittest.skipUnless(sys.platform == "win32", "native Windows process counters")
    def test_native_reads_current_process_without_opening_an_owned_handle(self):
        rss, handles = process_usage()
        self.assertGreater(rss, 0)
        self.assertGreater(handles, 0)

    def test_only_known_regular_wal_files_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"core.db-wal").write_bytes(b"123")
            (p/"radio_20261210.db-wal").write_bytes(b"12345")
            (p/"unrelated.db-wal").write_bytes(b"123456789")
            (p/"radio_20261211.db-wal").mkdir()
            try:
                os.symlink(p/"unrelated.db-wal", p/"radio_20261212.db-wal")
            except (OSError, NotImplementedError):
                pass
            self.assertEqual(wal_bytes(p), 8)
