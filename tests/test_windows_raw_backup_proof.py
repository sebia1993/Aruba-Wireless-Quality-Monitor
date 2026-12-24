"""Raw backup candidate uses all exact saved-point members, no mutation."""
from dataclasses import replace
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch
from contextlib import contextmanager
import sys

from awqm.manual_history_plan import PlanRejected
from awqm.storage_locations import desktop_backup_binding
from awqm.manual_history_raw_candidate import make_raw_candidate_intent
from awqm.windows_manual_history_proof import _raw_backup_binding, pin_reviewed_windows_raw_backup
import test_manual_history_raw_review as fixtures


class RawBackupPinCandidate(TestCase):
    def setUp(self):
        f=fixtures.RawBackupReview()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f=f
        rec=f.planner.preview(f.days,("raw",),owner=f.owner,quiescent=f.idle)
        self.intent=make_raw_candidate_intent(f.planner,rec.receipt,f.days,state=f.root,
            backup=f.backup,owner=f.owner,quiescent=f.idle,approved=True,operation="a"*32)

    def test_all_reviewed_backup_files_bound_and_manifest_digest_required(self):
        folders, files, binding = _raw_backup_binding(self.f.root,self.f.backup,self.intent,lambda:True)
        self.assertEqual(set(p.name for p in files),set(p.name for p in self.f.backup.iterdir()))
        self.assertEqual(folders[-1],self.f.backup)
        self.assertEqual(binding[1],self.intent.backup_digest)
        self.assertTrue(all(p.parent==self.f.backup for p in files))
        with self.assertRaises(PlanRejected):
            _raw_backup_binding(self.f.root,self.f.backup,replace(self.intent,backup_digest="f"*64),lambda:True)
        (self.f.backup/"extra.raw").write_bytes(b"unexpected")
        with self.assertRaises(PlanRejected):
            _raw_backup_binding(self.f.root,self.f.backup,self.intent,lambda:True)

    def test_pin_callback_rejects_revoked_and_new_members_without_mutating(self):
        real={p.name:p.read_bytes() for p in self.f.backup.iterdir()}
        allow=[True]
        @contextmanager
        def pin(folders,files,*,allowed,sid,phase_parent):
            self.assertEqual(set(p.name for p in files),set(real))
            self.assertEqual(sid,"fixture"); self.assertEqual(phase_parent,self.f.root)
            yield allowed

        module="awqm.windows_manual_history_proof."
        owner_binding=desktop_backup_binding(self.f.root)
        with (patch(module+"sys.platform","win32"),patch(module+"current_sid",return_value="fixture"),
              patch("awqm.storage_locations.desktop_backup_binding",return_value=owner_binding),
              patch(module+"_pin_existing_proof",side_effect=pin)):
            with pin_reviewed_windows_raw_backup(self.f.root,self.f.backup,self.intent,"fixture",
                                                 allowed=lambda:allow[0]) as held:
                self.assertTrue(held())
                allow[0]=False;self.assertFalse(held());allow[0]=True
                added=self.f.backup/"extra.raw";added.write_bytes(b"fixture")
                self.assertFalse(held())
                added.unlink();self.assertTrue(held())
        self.assertEqual({p.name:p.read_bytes() for p in self.f.backup.iterdir()},real)

    @skipUnless(sys.platform=="win32","requires fixed native NTFS")
    def test_native_private_backup_manifest_and_raw_members_refuse_write_while_held(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        import win32con, win32file
        from awqm.storage_locations import _mkdir_storage_stage,desktop_backup_binding
        from awqm.windows_security import current_sid
        from awqm.storage import Store,day_start
        from awqm.quality_ledger import QualityLedger
        from awqm.maintenance import verified_backup
        from awqm.manual_history_plan import ManualHistoryPlanner
        from test_retention import sample
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"private-raw-proof"
            _mkdir_storage_stage(root,desktop_private=True)
            live=root/"data"; _mkdir_storage_stage(live,desktop_private=True)
            parent=root/"backup"; _mkdir_storage_stage(parent,desktop_private=True)
            backup=parent/"verified-fixture"
            days=("20261130","20261201")
            with Store(live,mode="diagnostic") as store:
                QualityLedger(store)
                for day in (*days,"20261202"):
                    store.save(sample(day_start(day)+3600))
                for day in days:
                    store.aggregate_day(day,day_start("20261203"))
                verified_backup(store,backup,include_aggregates=True,include_raw=True,
                                desktop_binding=desktop_backup_binding(root),authorized=lambda:True,usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
            owner=lambda:"native-disposable"
            active=[True]
            now=day_start("20270201")
            planner=ManualHistoryPlanner(live,wall_clock=lambda:now)
            rec=planner.preview(days,("raw",),owner=owner,quiescent=lambda:True)
            intent=make_raw_candidate_intent(planner,rec.receipt,days,state=root,backup=backup,
                owner=owner,quiescent=lambda:True,approved=True,operation="c"*32)
            original={p.name:p.read_bytes() for p in backup.iterdir()}
            with pin_reviewed_windows_raw_backup(root,backup,intent,current_sid(),allowed=lambda:active[0]) as held:
                self.assertTrue(held())
                _mkdir_storage_stage(root/"disposable-phase-dir",desktop_private=True)
                self.assertTrue(held())
                for name in ("manifest.json","radio_20261130.db","radio_20261201.db"):
                    try:
                        handle=win32file.CreateFile(str(backup/name),win32con.GENERIC_WRITE,
                            win32con.FILE_SHARE_READ|win32con.FILE_SHARE_WRITE,None,
                            win32con.OPEN_EXISTING,win32con.FILE_ATTRIBUTE_NORMAL,None)
                    except Exception as exc:
                        self.assertEqual(getattr(exc,"winerror",None),32)
                    else:
                        handle.Close()
                        self.fail("pinned original backup granted write access")
                active[0]=False
                self.assertFalse(held())
            self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
            # Actual protected archive with live synthetic SQLite members
            # and the verified saved point, no raw deletion or startup clear.
            from awqm.windows_raw_phase_store import WindowsRawPhaseCandidateStore
            from awqm.manual_history_raw_candidate import require_raw_candidate_startup_clear
            import sqlite3
            from contextlib import closing
            active[0]=True
            phase=WindowsRawPhaseCandidateStore(root,expected_sid=current_sid(),
                                                owner_tag=intent.owner_tag,active=lambda:active[0])
            with self.assertRaises(PlanRejected):
                phase.verify_archived_terminal(intent,backup)
            phase.begin(intent)
            phase.advance(intent,"rolled_back")
            phase.advance(intent,"modes_restored")
            phase.prepare_closeout(intent)
            phase.archive_terminal(intent)
            self.assertEqual(phase.verify_archived_terminal(intent,backup),"rolled_back")
            # A new instance must re-attest the actual DB, not just adopt
            # the archive because the old fence name is gone.
            restarted=WindowsRawPhaseCandidateStore(root,expected_sid=current_sid(),
                                                    owner_tag=intent.owner_tag,active=lambda:active[0])
            self.assertEqual(restarted.verify_archived_terminal(intent,backup),"rolled_back")
            active[0]=False
            with self.assertRaises(PlanRejected):
                restarted.verify_archived_terminal(intent,backup)
            active[0]=True
            with closing(sqlite3.connect(live/"core.db")) as db,db:
                db.execute("UPDATE aggregate_manifest SET retired=1 WHERE day=?",(days[0],))
            with self.assertRaises(PlanRejected):
                restarted.verify_archived_terminal(intent,backup)
            with self.assertRaises(PlanRejected):
                restarted.closeout_terminal_candidate(intent,backup)
            with self.assertRaises(PlanRejected):
                require_raw_candidate_startup_clear(root)

            # Restore the synthetic manifest to exactly all-before, then
            # atomically archive only the held closeout file. Both
            # phase evidence and verified saved point must remain intact.
            with closing(sqlite3.connect(live/"core.db")) as db,db:
                db.execute("UPDATE aggregate_manifest SET retired=0 WHERE day=?",(days[0],))
            closed=root/(".awqm-raw-retirement-closed-"+intent.operation)
            closed.mkdir()
            with self.assertRaises(PlanRejected):
                restarted.closeout_terminal_candidate(intent,backup)
            self.assertTrue(restarted.closeout.is_file())
            closed.rmdir()
            active[0]=False
            with self.assertRaises(PlanRejected):
                restarted.closeout_terminal_candidate(intent,backup)
            active[0]=True
            guard_bytes=restarted.closeout.read_bytes()
            archive=root/(".awqm-raw-retirement-receipt-"+intent.operation)
            evidence={p.name:p.read_bytes() for p in archive.iterdir()}
            self.assertEqual(restarted.closeout_terminal_candidate(intent,backup),"rolled_back")
            self.assertFalse(restarted.closeout.exists())
            self.assertEqual(closed.read_bytes(),guard_bytes)
            self.assertEqual({p.name:p.read_bytes() for p in archive.iterdir()},evidence)
            self.assertEqual({p.name:p.read_bytes() for p in backup.iterdir()},original)
            require_raw_candidate_startup_clear(root)
            with self.assertRaises(PlanRejected):
                restarted.closeout_terminal_candidate(intent,backup)

    def test_callback_rejection_after_hold_is_not_misreported_as_backup_admission(self):
        @contextmanager
        def pin(folders,files,*,allowed,sid,phase_parent):
            yield allowed
        module="awqm.windows_manual_history_proof."
        owner_binding=desktop_backup_binding(self.f.root)
        with (patch(module+"sys.platform","win32"),patch(module+"current_sid",return_value="fixture"),
              patch("awqm.storage_locations.desktop_backup_binding",return_value=owner_binding),
              patch(module+"_pin_existing_proof",side_effect=pin)):
            with self.assertRaisesRegex(PlanRejected,"native raw closeout rename unconfirmed"):
                with pin_reviewed_windows_raw_backup(self.f.root,self.f.backup,self.intent,"fixture",
                                                     allowed=lambda:True) as held:
                    self.assertTrue(held())
                    raise PlanRejected("native raw closeout rename unconfirmed")
