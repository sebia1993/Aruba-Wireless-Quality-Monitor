"""Read-only local preview/cancel using the common allowlist."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_exports import ExportDenied

PATH="/api/operations/data-reset-review"
class DesktopReview(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))/"AWQM"/"desktop"
        (self.root/"data").mkdir(parents=True)
        (self.root/"data"/"association.db").write_bytes(b"history")
        (self.root/"data"/"interests.db").write_bytes(b"retain")
        devices=Mock()
        devices.profiles.root=self.root
        devices.closed=False
        devices.handoff_pending=False
        devices.service_status=lambda:"missing"
        self.ops=DesktopOperations(devices,Mock())
    def call(self,fields,owner="fixture",allowed=True):
        def guard():
            if not allowed:raise ExportDenied("expired")
        return self.ops.dispatch({"source":PATH,"fields":fields},restore_owner=owner,authorize_restore=guard)
    def test_history_preview_and_cancel_do_not_mutate_anything(self):
        def files():return {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        before=files()
        status,value=self.call({"action":"preview","mode":"history","backup":False})
        self.assertEqual(status,200)
        self.assertEqual(value["plan"]["file_count"],1)
        self.assertEqual(value["plan"]["reclaim_bytes"],7)
        self.assertTrue(value["plan"]["retained_file_count"])
        self.assertEqual(files(),before)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]},owner="other")[0],409)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]})[0],200)
        self.assertEqual(self.call({"action":"cancel","receipt":value["receipt"]})[0],409)
        self.assertEqual(files(),before)
    def test_invalid_owner_scope_or_operation_is_denied(self):
        with self.assertRaises(ExportDenied):
            self.call({"action":"preview","mode":"full","backup":True},allowed=False)
        self.assertEqual(self.call({"action":"execute","receipt":"x"})[0],400)
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True,"path":"C:\\"})[0],400)
        self.ops.devices.handoff_pending=True
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True})[0],409)
