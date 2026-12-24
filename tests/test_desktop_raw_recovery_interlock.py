"""Raw recovery is a write fence for every other native storage mutation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch
from uuid import uuid4
import sys

from awqm.manual_history_raw_candidate import _FENCE,_CLOSEOUT

class DesktopRawRecoveryInterlock(TestCase):
    def test_fence_checks_both_durable_markers_without_touching_data(self):
        from awqm.desktop_backup_location import _raw_recovery_clear
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();backup=root/"backup";backup.mkdir()
            receipt=backup/"kept";receipt.write_bytes(b"verified synthetic backup")
            self.assertTrue(_raw_recovery_clear(root))
            for name in (_FENCE,_CLOSEOUT):
                marker=root/name;marker.write_bytes(b"synthetic unresolved recovery")
                self.assertFalse(_raw_recovery_clear(root))
                self.assertEqual(receipt.read_bytes(),b"verified synthetic backup")
                self.assertEqual(marker.read_bytes(),b"synthetic unresolved recovery")
                marker.unlink()
            self.assertTrue(_raw_recovery_clear(root))

    @skipUnless(sys.platform=="win32","requires actual native local collection mutex")
    def test_real_storage_guard_blocks_before_admission_and_during_revalidation(self):
        from awqm.desktop_backup_location import _native_guard,LocationRejected
        from awqm.storage_locations import _mkdir_storage_stage
        with TemporaryDirectory() as tmp:
            state=Path(tmp).resolve()/"desktop";_mkdir_storage_stage(state,desktop_private=True)
            kept=state/"keep";kept.write_bytes(b"verified backup identity")
            with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=state),
                  patch("awqm.collection_owner.NAME",r"Global\AWQM-raw-recovery-interlock-"+uuid4().hex),
                  patch("awqm.desktop_app.service_state",return_value="stopped")):
                for owns in (False,True):
                    for name in (_FENCE,_CLOSEOUT):
                        marker=state/name;marker.write_bytes(b"unresolved")
                        with self.assertRaises(LocationRejected):
                            with _native_guard(state,lambda:True,lambda:True,owns_control_fence=owns):
                                self.fail("a raw recovery fence was admitted")
                        self.assertEqual(marker.read_bytes(),b"unresolved")
                        marker.unlink()
                        with _native_guard(state,lambda:True,lambda:True,owns_control_fence=owns) as (active,_):
                            self.assertTrue(active())
                            marker.write_bytes(b"new recovery marker")
                            self.assertFalse(active())
                        marker.unlink()
                        self.assertEqual(kept.read_bytes(),b"verified backup identity")
