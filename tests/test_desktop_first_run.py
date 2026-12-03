"""Fresh, local-only profiles must open read menus before the first WLC is configured."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb


class DesktopFirstRunTests(unittest.TestCase):
    def test_read_before_first_device_creates_only_operator_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            devices = DeviceWeb(Profiles(root))
            try:
                self.assertFalse(root.exists())
                for route in ("/api/clients?q=&page=1", "/api/interests"):
                    status, result = devices.operations.dispatch({"source": route})
                    self.assertEqual(status, 200)
                self.assertEqual({p.name for p in root.iterdir()}, {"interests.sqlite3", "operations-audit.sqlite3"})
                self.assertFalse(devices.operations.diagnostics.status()["writer_active"])
                with closing(sqlite3.connect(root / "operations-audit.sqlite3")) as db:
                    self.assertEqual(db.execute("SELECT event FROM audit ORDER BY id").fetchall(),
                                     [("client_view",), ("interest_list",)])
            finally:
                devices.close()

    def test_refuses_reparse_sidecar_before_opening_local_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            root.mkdir()
            target = Path(tmp) / "other"
            target.mkdir()
            sidecar = root / "operations-audit.sqlite3-wal"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(sidecar))
            else:
                sidecar.symlink_to(target, target_is_directory=True)
            devices = DeviceWeb(Profiles(root))
            try:
                with self.assertRaises(ValueError):
                    devices.operations.dispatch({"source":"/api/clients?q=&page=1"})
                self.assertEqual(list(target.iterdir()), [])
                self.assertFalse((root / "operations-audit.sqlite3").exists())
            finally:
                devices.close()
