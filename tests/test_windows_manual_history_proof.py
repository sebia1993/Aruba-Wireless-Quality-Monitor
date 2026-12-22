"""Native read-only proof pins for manual deletion qualification, temp fixtures only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
from unittest import TestCase,skipUnless
from unittest.mock import Mock,patch

from awqm.manual_history_plan import PlanRejected
from awqm.windows_manual_history_lease import _pin
from awqm.windows_manual_history_proof import _proof_paths,_pin_existing_proof


class WindowsHistoryProofTest(TestCase):
    def test_readonly_evidence_holds_no_write_or_delete_sharing(self):
        handle=Mock()
        files=SimpleNamespace(CreateFile=Mock(return_value=handle),FILE_FLAG_OPEN_REPARSE_POINT=0x200000)
        con=SimpleNamespace(READ_CONTROL=0x20000,FILE_SHARE_READ=1,FILE_SHARE_WRITE=2,
                            OPEN_EXISTING=3,FILE_FLAG_BACKUP_SEMANTICS=0x02000000)
        rights=SimpleNamespace(FILE_LIST_DIRECTORY=1,FILE_READ_DATA=1,FILE_READ_ATTRIBUTES=0x80)
        with (patch.dict(sys.modules,win32file=files,win32con=con,ntsecuritycon=rights),
              patch("awqm.windows_manual_history_lease._handle_id",return_value=(1,2)),
              patch("awqm.windows_manual_history_lease._handle_acl")):
            with _pin(Path("manifest.json"),directory=False,volume=1,owner="owner",share_write=False):
                files.CreateFile.assert_called_once_with("manifest.json",0x20081,1,None,3,0x200000,None)

    def test_proof_locations_exclude_live_writer_and_abort_unpinnable_absence(self):
        class Proof:
            state=Path("/test")
            live=state/"data"
            backup=state/"backup"/"chosen"
            file_name="radio_1h_202611.db"
            binding=((((1,2), (("core.db",(1,3)),("radio_1h_202611.db",(1,4)))),"digest"),
                     ((),(("core.db",(1,5)),("ap-focus.db",(1,6)),
                           ("hang-investigations.sqlite3",(1,7)),("user-interventions.db",(1,8)))))
        roots,files=_proof_paths(Proof())
        self.assertIn(Proof.state/"control",roots)
        self.assertIn(Proof.backup/Proof.file_name,files)
        self.assertNotIn(Proof.live/Proof.file_name,files)
        malformed=Proof()
        malformed.binding=(Proof.binding[0],((),(("core.db",(1,5)),("ap-focus.db",None))))
        with self.assertRaises(PlanRejected):
            _proof_paths(malformed)

    @skipUnless(sys.platform=="win32","requires fixed native NTFS")
    def test_native_proof_file_rejects_write_and_delete_then_releases(self):
        import win32api
        import win32con as c
        import win32file as f
        from pywintypes import error
        from ntsecuritycon import DELETE
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"proof"
            root.mkdir()
            if f.GetDriveType(root.anchor)!=c.DRIVE_FIXED or win32api.GetVolumeInformation(root.anchor)[4]!="NTFS":
                self.skipTest("fixed NTFS required")
            path=root/"manifest.json"
            path.write_text("synthetic")
            def open_right(access):
                return f.CreateFile(str(path),access,c.FILE_SHARE_READ|c.FILE_SHARE_WRITE|c.FILE_SHARE_DELETE,
                                    None,c.OPEN_EXISTING,f.FILE_FLAG_OPEN_REPARSE_POINT,None)
            open_right(c.GENERIC_WRITE|DELETE).Close()
            with _pin_existing_proof((root,),(path,),allowed=lambda:True,sid=None) as active:
                self.assertTrue(active())
                self.assertEqual(path.read_text(),"synthetic")
                for access in (c.GENERIC_WRITE,DELETE):
                    with self.assertRaises(error) as caught:
                        open_right(access).Close()
                    self.assertEqual(caught.exception.winerror,32)
            self.assertFalse(active())
            open_right(c.GENERIC_WRITE|DELETE).Close()
            self.assertEqual(path.read_text(),"synthetic")
