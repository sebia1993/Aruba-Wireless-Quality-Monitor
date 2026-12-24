"""Synthetic disk and maintenance checks, never writes to any real data root."""
import sqlite3
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from awqm.maintenance import Maintenance, verified_backup
from awqm.model import Radio
from awqm.storage import ObservationDiskProtection, Store


DiskUsage = namedtuple("DiskUsage", "total used free")


def space(free):
    return DiskUsage(100 * 10**9, (100 - free) * 10**9, free * 10**9)


class StorageStabilityGates(unittest.TestCase):
    def test_unknown_collection_volume_blocks_staging_until_recovery_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            row = Radio("r:0", "r", "DEMO", "w1", "5GHz", 44, 2_000_000_000,
                        20, 5, -94, 2, source="aos8-cli-unvalidated", epoch=0)
            with patch("awqm.storage.shutil.disk_usage",
                       side_effect=[OSError("mount unavailable"), space(10), space(11)]):
                with self.assertRaisesRegex(ObservationDiskProtection, "disk_protection"):
                    store.save_batch([row])
                self.assertEqual(store.pending_count(), 0)
                self.assertFalse(store.observation_writes_allowed())
                self.assertEqual(store.save_batch([row]), 1)
                self.assertEqual(store.pending_count(), 0)

    def test_both_backup_entry_points_refuse_before_creating_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            store = Store(p / "data")
            for which in ("source", "destination"):
                root = p / which / "backup"
                def usage(path):
                    source = Path(path) == store.root
                    return space(4 if source == (which == "source") else 70)
                with self.subTest(which=which), patch("awqm.storage.shutil.disk_usage", side_effect=usage):
                    for backup in (store.backup, lambda dest: verified_backup(store, dest)):
                        with self.assertRaisesRegex(RuntimeError, "disk_protection"):
                            backup(root)
                        self.assertFalse(root.parent.exists())
            self.assertEqual(store.pending_count(), 0)

    def test_optimize_skips_read_only_and_runs_on_one_cached_writer(self):
        with tempfile.TemporaryDirectory() as tmp, patch("awqm.storage.shutil.disk_usage", return_value=space(70)):
            store = Store(tmp, pooled=True)
            trace = []
            core = (store.root / "core.db").resolve()
            connection = sqlite3.connect(core)
            self.addCleanup(connection.close)
            connection.set_trace_callback(trace.append)
            connection.execute("PRAGMA query_only=ON")
            trace.clear()
            self.assertFalse(store._optimize_connection(connection))
            self.assertNotIn("PRAGMA optimize", trace)
            connection.close()
            with store._pool_lock:
                writable = store._conn_pool[(core, False)][0]
            writable.set_trace_callback(trace.append)
            store.close()
            store.close()
            self.assertEqual(trace.count("PRAGMA optimize"), 1)
            self.assertFalse(any("VACUUM" in sql for sql in trace))

    def test_close_critical_never_optimizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp, pooled=True)
            with patch("awqm.storage.shutil.disk_usage", return_value=space(4)), mock_optimize(store) as optimize:
                store.close()
                optimize.assert_not_called()

    def test_one_idle_optimize_per_day_only_for_extended_maintenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            store = Store(p / "data")
            now = [2_000_000_000]
            step = Maintenance(store, p / "backup", lambda: now[0], lambda _: space(70))
            # Isolate cadence from the independent backup stream.
            step.state.update(last_aggregate_backup=now[0] + 86400, last_core_backup=now[0] + 86400)
            with mock_optimize(store) as optimize:
                step.tick()
                now[0] += 400
                step.tick(force=True)
                self.assertEqual(optimize.call_count, 1)
                now[0] += 86400
                step.tick()
                self.assertEqual(optimize.call_count, 2)
                core = Maintenance(store, p / "core-backup", lambda: now[0], lambda _: space(70), core_only=True)
                core.tick()
                self.assertEqual(optimize.call_count, 2)


    def test_idle_optimize_defers_while_a_durable_receipt_is_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            core = store.root / "core.db"
            with store._db(core) as writer:
                writer.execute("INSERT INTO pending VALUES(?,?,?,?)", ("r", 1, "{}", "19700101"))
            self.assertFalse(store.optimize_idle(usage=lambda _: space(70)))
            self.assertEqual(store.pending_count(), 1)
            with store._db(core) as writer:
                writer.execute("DELETE FROM pending")
            self.assertTrue(store.optimize_idle(usage=lambda _: space(70)))
            self.assertFalse(store.optimize_idle(usage=lambda _: space(4)))


def mock_optimize(store):
    return patch.object(store, "_optimize_connection", return_value=True)
