"""Fresh, local-only profiles must open read menus before the first WLC is configured."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from awqm.desktop_app import Dashboard
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.maintenance import verified_backup
from awqm.storage import Store


class DesktopFirstRunTests(unittest.TestCase):
    def test_first_controller_landing_reuses_the_local_admin_origin_only(self):
        with Dashboard() as dashboard:
            dashboard.local_port = 8765
            root = "http://127.0.0.1:8765/"
            self.assertEqual(dashboard.browser_url(root, first_controller=True).split("#")[0],
                             root + "devices")
            self.assertEqual(dashboard.browser_url(root).split("#")[0], root)
            remote = "https://awqm.example.test/"
            self.assertEqual(dashboard.browser_url(remote, first_controller=True), remote)
            dashboard.service_origin = remote
            self.assertEqual(dashboard.browser_url(remote, first_controller=True), remote)

    def test_read_before_first_device_creates_only_operator_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            devices = DeviceWeb(Profiles(root))
            try:
                self.assertFalse(root.exists())
                for route in ("/api/clients?q=&page=1", "/api/interests"):
                    status, result = devices.operations.dispatch({"source": route})
                    self.assertEqual(status, 200)
                self.assertEqual({p.name for p in root.iterdir()}, {"data", "logs"})
                self.assertEqual({p.name for p in (root / "data").iterdir()}, {"interests.db"})
                self.assertFalse(devices.operations.diagnostics.status()["writer_active"])
                with closing(sqlite3.connect(root / "logs" / "web-audit.db")) as db:
                    self.assertEqual(db.execute("SELECT event FROM audit ORDER BY id").fetchall(),
                                     [("client_view",), ("interest_list",)])
            finally:
                devices.close()

    def test_default_desktop_reports_primary_command_periods_including_memory(self):
        with TemporaryDirectory() as tmp:
            devices=DeviceWeb(Profiles(Path(tmp)/"desktop"))
            self.addCleanup(devices.close)
            payload=devices.dispatch({"action":"read","id":"WLC-1","table":"AP","page":0})
            self.assertTrue(payload["core_only"])
            self.assertEqual(
                [p["command"] for p in payload["supplemental_periods"]],
                [
                    "show lc-cluster group-membership",
                    "show lc-cluster load distribution ap",
                    "show lc-cluster load distribution client",
                ],
            )
            self.assertEqual(payload["command_periods"][0]["command"],"show cpuload")
            self.assertEqual({p["command"]:p["seconds"] for p in payload["command_periods"]}["show memory"],180)
            self.assertIsNone(devices.ap_detail)

    def test_existing_backup_copies_operator_audit_and_interests(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            devices = DeviceWeb(Profiles(root))
            try:
                devices.operations.dispatch({"source":"/api/interests"})
            finally:
                devices.close()
            archive = verified_backup(Store(root / "data", mode="diagnostic"), root / "backup" / "verified",
                                      audit_path=root / "logs" / "web-audit.db")
            manifest = json.loads((archive / "manifest.json").read_text(encoding="utf8"))
            self.assertEqual(manifest["scope"], "radio-core-audit")
            self.assertTrue({"web-audit.db", "interests.db"} <= manifest["sha256"].keys())
            with closing(sqlite3.connect(archive / "web-audit.db")) as db:
                self.assertEqual(db.execute("SELECT event FROM audit").fetchall(), [("interest_list",)])

    def test_refuses_reparse_sidecar_before_opening_local_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            root.mkdir()
            target = Path(tmp) / "other"
            target.mkdir()
            (root / "logs").mkdir()
            sidecar = root / "logs" / "web-audit.db-wal"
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
                self.assertFalse((root / "logs" / "web-audit.db").exists())
            finally:
                devices.close()
