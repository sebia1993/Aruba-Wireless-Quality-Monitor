"""Reset preparation must stop at existing AWQM collection/control boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import ExitStack
import os
import unittest

from awqm.collection_owner import CollectionBusy, local_collection_lease
from awqm.control_ledger import ControlLedger, ControlRestoreBlocked, settings_restore_guard
from awqm.data_reset import Mode, StalePlan, preview
from awqm.data_reset_fence import RecoveryRequired, require_startup_clear
from awqm.data_reset_journal import read_pending
from awqm.data_reset_quiescence import prepare_desktop_reset
from awqm.uninstall_scope import RESET_MARKER


@unittest.skipUnless(os.name == "posix", "isolated POSIX rehearsal before native qualification")
class Preparation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / "AWQM" / "desktop"
        self.root.mkdir(parents=True, mode=0o700)
        self.source = self.root / "devices.sqlite3"
        self.source.write_bytes(b"synthetic original")
        with settings_restore_guard(self.root):  # initialize fixture coordination lock before review
            pass
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        self.marker = self.root / RESET_MARKER

    def test_active_collection_does_not_write_intent(self):
        with local_collection_lease(), self.assertRaises(CollectionBusy):
            with prepare_desktop_reset(self.plan, backup=False, authorized=lambda: True):
                self.fail("blocked reset was prepared")
        self.assertFalse(self.marker.exists())

    def test_unfinished_control_blocks_without_opening_reset(self):
        control = ControlLedger(self.root)
        with control._exclusive(allow_during_restore=True) as db:
            db.execute("INSERT OR REPLACE INTO control_meta(key,value) VALUES('restore_pending','1')")
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        with self.assertRaises(ControlRestoreBlocked):
            with prepare_desktop_reset(self.plan, backup=False, authorized=lambda: True):
                self.fail("blocked reset was prepared")
        self.assertFalse(self.marker.exists())

    def test_rechecks_approval_and_inventory_while_holding_both_locks(self):
        allowed = iter((True, False))
        with self.assertRaises(StalePlan):
            with prepare_desktop_reset(self.plan, backup=False, authorized=lambda: next(allowed)):
                self.fail("expired consent was accepted")
        self.assertFalse(self.marker.exists())
        self.source.write_bytes(b"another synthetic original")
        with self.assertRaises(StalePlan):
            with prepare_desktop_reset(self.plan, backup=False, authorized=lambda: True):
                self.fail("blocked reset was prepared")
        self.assertFalse(self.marker.exists())

    def test_only_prepares_and_leaves_startup_fence_active(self):
        self.plan = preview(self.root, "desktop", Mode.HISTORY)
        with prepare_desktop_reset(self.plan, backup=False, authorized=lambda: True) as result:
            self.assertEqual(read_pending(self.root, "desktop"), result)
            with self.assertRaises(CollectionBusy), local_collection_lease():
                self.fail("collection acquired while reset prepares")
        self.assertEqual(read_pending(self.root, "desktop"), result)
        with self.assertRaises(RecoveryRequired):
            require_startup_clear(self.root)
        with ExitStack() as held:
            held.enter_context(local_collection_lease())
            held.enter_context(settings_restore_guard(self.root))
        self.assertEqual(self.source.read_bytes(), b"synthetic original")
