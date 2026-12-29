"""Measured used-volume growth, KST boundaries and profile isolation."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from awqm.storage_growth_ledger import StorageGrowthLedger
from awqm.operations_capacity import Capacity


class StorageGrowthLedgerTest(TestCase):
    def test_durable_real_measurements_project_separate_stop_and_exhaustion(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        disk=root/"data"
        disk.mkdir()
        ledger=StorageGrowthLedger(root)
        total=1_000_000_000_000
        now=datetime(2026,12,1,9,tzinfo=timezone(timedelta(hours=9)))
        last_free=120_000_000_000
        self.assertEqual(ledger.forecast(disk,0,total,last_free,now=now.timestamp()).reason,"insufficient_samples")
        self.assertFalse(ledger.path.exists())
        for day in range(8):
            stamp=(now+timedelta(days=day)).timestamp()
            free=last_free+(7-day)*10_000_000_000
            self.assertTrue(ledger.observe(disk,0,usage=lambda _:SimpleNamespace(total=total,free=free),
                now=stamp,owned=lambda:True))
        last=(now+timedelta(days=7)).timestamp()
        restored=StorageGrowthLedger(root).forecast(disk,0,total,last_free,now=last)
        self.assertEqual((restored.samples,restored.stop_after_days,restored.full_after_days),(7,11.5,12))
        backup=root/"backup"
        backup.mkdir()
        panel=Capacity(disk,backup_root=backup,growth=ledger,wall_clock=lambda:last,
            usage=lambda path:SimpleNamespace(total=total if path==disk else total*2,
                                                free=last_free if path==disk else last_free*2))
        display=panel.report(4000,show_path=True)
        self.assertEqual(display["volumes"]["backup"]["total_bytes"],total*2)
        self.assertEqual(display["collection_forecast"]["stop_on"],"2026-12-19")
        self.assertEqual(display["collection_forecast"]["full_on"],"2026-12-20")
        self.assertNotIn("collection_forecast",panel.report(4000,show_path=False))
        self.assertEqual(ledger.forecast(disk,1,total,last_free,now=last).reason,"insufficient_samples")
        other=root/"fresh"
        other.mkdir()
        self.assertEqual(ledger.forecast(other,0,total,last_free,now=last).reason,"insufficient_samples")
        self.assertFalse(ledger.observe(disk,0,usage=lambda _:self.fail("unowned probe"),now=last,owned=lambda:False))
        changed=(now+timedelta(days=8)).timestamp()
        self.assertTrue(ledger.observe(disk,0,usage=lambda _:SimpleNamespace(total=total,free=220_000_000_000),
            now=changed,owned=lambda:True))
        self.assertEqual(ledger.forecast(disk,0,total,220_000_000_000,now=changed).reason,"insufficient_samples")

    def test_warning_edge_seen_once_across_restart_until_observed_recovery(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        data=root/"data"
        data.mkdir()
        total=100_000_000_000
        def warning(value,revision=0):
            return StorageGrowthLedger(root).warning_edge(data,revision,total,value,owned=lambda:True)
        self.assertFalse(warning(False))
        self.assertTrue(warning(True))
        self.assertFalse(warning(True))
        self.assertFalse(warning(False))
        self.assertTrue(warning(True))
        self.assertTrue(warning(True,1))
        self.assertFalse(warning(True,1))
