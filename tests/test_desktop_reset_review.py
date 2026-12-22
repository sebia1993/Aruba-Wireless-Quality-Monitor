"""Read-only local preview/cancel using the common allowlist."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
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
        # The synthetic profile is not the Windows token's real known folder.
        # Supply the fixture root only at the OS discovery boundary, not in the product.
        self.enterContext(patch("awqm.data_reset_quiescence._native_scope_root", return_value=self.root.resolve()))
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
    def test_windows_known_folder_mismatch_is_denied(self):
        with patch("awqm.data_reset_quiescence._is_windows", return_value=True), \
                patch("awqm.data_reset_quiescence._native_scope_root", return_value=self.root.parent / "other"):
            status, value = self.call({"action":"preview","mode":"history","backup":False})
        self.assertEqual((status,value),(409,{"error":"reset_local_scope_unavailable"}))
        self.assertEqual((self.root/"data"/"association.db").read_bytes(),b"history")

    def test_invalid_owner_scope_or_operation_is_denied(self):
        with self.assertRaises(ExportDenied):
            self.call({"action":"preview","mode":"full","backup":True},allowed=False)
        self.assertEqual(self.call({"action":"execute","receipt":"x"})[0],400)
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True,"path":"C:\\"})[0],400)
        self.ops.devices.handoff_pending=True
        self.assertEqual(self.call({"action":"preview","mode":"full","backup":True})[0],409)
