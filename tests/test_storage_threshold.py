from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_capacity import Capacity
from awqm.storage import ObservationDiskProtection,Store
from awqm.storage_threshold import StorageThreshold
from tests.test_device_monitor import profile


class StorageThresholdTests(TestCase):
    def test_live_writer_and_dashboard_share_selection_no_stale_revision(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        available=[80_000_000_000]
        use=lambda _:SimpleNamespace(free=available[0],total=100_000_000_000)
        diag=LocalDiagnostics(root/"data",profiles=lambda:[profile()],usage=use)
        self.addCleanup(diag.close_writer)
        diag.open_writer(profile())
        policy=diag.storage_threshold
        store=diag._runtime.engine.store
        self.assertIsInstance(store,Store)
        report=Capacity(diag.root,backup_root=root/"backup",usage=use,stop_policy=policy.current)
        before=policy.describe()
        self.assertEqual(before["percent"],5)
        available[0]=6_000_000_000
        with patch("awqm.storage.shutil.disk_usage",side_effect=use):
            self.assertTrue(store.observation_writes_allowed())
            self.assertEqual(report.report(None,show_path=True)["volumes"]["collection"]["stop_below_bytes"],5_000_000_000)
            self.assertEqual(policy.configure(before["revision"],7,authorized=lambda:True)["percent"],7)
            with self.assertRaises(ValueError):
                policy.configure(before["revision"],3,authorized=lambda:True)
            self.assertFalse(store.observation_writes_allowed())
            with self.assertRaises(ObservationDiskProtection):
                diag.check_ready()
            self.assertEqual(report.report(None,show_path=True)["volumes"]["collection"]["stop_below_bytes"],7_000_000_000)
            self.assertEqual(StorageThreshold(root).current(),7)
            policy.configure(policy.describe()["revision"],3,authorized=lambda:True)
            available[0]=10_000_000_000
            self.assertFalse(store.observation_writes_allowed())
            available[0]=10_000_000_001
            self.assertTrue(store.observation_writes_allowed())
            diag.check_ready()
            self.assertEqual(report.report(None,show_path=True)["volumes"]["collection"]["stop_below_bytes"],5_000_000_000)
            self.assertEqual(StorageThreshold(root).current(),3)
