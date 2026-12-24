"""Actual app schemas: compare all retained operator records and erased history.

Only disposable data; no network, real profile, production credentials or
Windows service changes. POSIX staging and Windows native custody are separate.
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import patch
import json,os,sqlite3,sys

from awqm.data_reset import Mode,preview
from awqm.storage import Store
from awqm.hang_store import HangStore
from awqm.hang_investigation import HangInvestigationManager
from awqm.ap_focus_history import APFocusHistory
from awqm.device_profiles import Profiles
from awqm.maintenance import verified_backup
from test_hang_store import AP,sample
from types import SimpleNamespace


def seed(root):
    (root/"data").mkdir(parents=True,mode=0o700)
    profiles=Profiles(root)
    profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
    with profiles._database() as db:
        db.execute("INSERT INTO ssh_host_keys VALUES(?,22,?)",("192.0.2.1","SHA256:"+"A"*43))
    with Store(root/"data",recover=False) as store:
        hang=HangStore(store,clock=lambda:150)
        hang.record_observation(sample())
        hang.operator_action(dict(request_id="mixed-report",action_type="REPORT",ap_key=AP,
              symptom_type="DATA_STALL",note="fixture operator note",action_utc=101),actor="fixture")
        with closing(sqlite3.connect(root/"data/core.db")) as db,db:
            db.execute("INSERT INTO latest VALUES('fixture',1,'{}','OK')")
        backup=root/"backup/core-1000-deadbeef"
        verified_backup(store,backup,include_aggregates=False,
                       usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
    focus=root/"data/ap-focus.db"
    APFocusHistory(focus,lambda:100)
    with closing(sqlite3.connect(focus)) as db,db:
        db.execute("INSERT INTO episode(id,fingerprint,label,location,band,started,provider_generation,provider_epoch,final_down,final_up,final_at) VALUES (1,'AP-1','fixture','site','5GHz',42,2,'epoch',29.,44.,88)")
        db.execute("INSERT INTO note(episode_id,text,impact,created) VALUES(1,'fixture focus note','unknown',66)")
        db.execute("INSERT INTO ap_location VALUES('AP-1','fixture location')")
    investigation=HangInvestigationManager(root,clock=lambda:1000)
    incident=investigation.record_auto_candidate(physical_ap_id="fixture-ap",ap_name="fixture-ap",owner_wlc_id="fixture")[0]
    investigation.register_manual_report(physical_ap_id="fixture-ap",ap_name="fixture-ap",owner_wlc_id="fixture",note="fixture investigation note",actor="fixture")
    job=investigation.approve_and_queue(incident["incident_id"],physical_ap_id="fixture-ap",ap_name="fixture-ap",owner_wlc_id="fixture",idempotency_key="fixture-job",actor="fixture")
    investigation.complete_investigation(job["job_id"],result={"raw":"fixture collected"})
    with closing(sqlite3.connect(root/"data/radio_20000101.db")) as db,db:
        db.execute("CREATE TABLE radio_raw(radio_id TEXT NOT NULL, observed_at INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(radio_id,observed_at))")
        db.execute("INSERT INTO radio_raw VALUES('fixture-radio',946684800,'{}')")
    (root/"config").mkdir(exist_ok=True)
    (root/"config/collection.json").write_bytes(b"{}\n")
    (root/"fixture-unclassified.txt").write_bytes(b"fixture outside approved names")
    for path in root.rglob("*.db"):
        if backup in path.parents:continue
        with closing(sqlite3.connect(path)) as db:db.execute("PRAGMA journal_mode=DELETE").fetchone()
    for path in root.rglob("*.sqlite3"):
        with closing(sqlite3.connect(path)) as db:db.execute("PRAGMA journal_mode=DELETE").fetchone()
    return backup


def retained(test,core,focus,investigation,profiles):
    with closing(sqlite3.connect(core)) as db:
        test.assertEqual(db.execute("SELECT note FROM reset_retained_actions WHERE request_id='mixed-report'").fetchall(),[("fixture operator note",)])
        test.assertEqual(db.execute("SELECT count(*) FROM latest").fetchone(),(0,))
        test.assertEqual(db.execute("SELECT count(*) FROM hang_events").fetchone(),(0,))
        test.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
    with closing(sqlite3.connect(focus)) as db:
        test.assertEqual(db.execute("SELECT text FROM note").fetchall(),[("fixture focus note",)])
        test.assertEqual(db.execute("SELECT location FROM ap_location").fetchall(),[("fixture location",)])
        test.assertEqual(db.execute("SELECT provider_epoch,final_down,final_up FROM episode").fetchall(),[(None,None,None)])
    with closing(sqlite3.connect(investigation)) as db:
        records={kind:json.loads(payload) for kind,payload in db.execute("SELECT kind,payload FROM reset_hang_investigation_archive")}
        test.assertEqual(set(records),{"incident","approval"})
        test.assertEqual(records["incident"]["manual_reports"][0]["note"],"fixture investigation note")
        test.assertEqual(records["approval"]["actor"],"fixture")
        test.assertEqual(records["approval"]["state"],"COMPLETED")
        test.assertNotIn("fixture collected",repr(records))
        test.assertEqual(db.execute("SELECT COUNT(*) FROM hang_investigations").fetchone(),(0,))
        test.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
    with closing(sqlite3.connect(profiles)) as db:
        test.assertEqual(db.execute("SELECT host FROM profiles").fetchall(),[("192.0.2.1",)])
        test.assertEqual(db.execute("SELECT host FROM ssh_host_keys").fetchall(),[("192.0.2.1",)])


class MixedRealFixture(TestCase):
    @skipUnless(os.name=="posix","descriptor-rooted staging")
    def test_actual_schemas_stage_without_modifying_originals(self):
        from awqm import data_reset_journal as journal
        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"AWQM"/"desktop"
        backup=seed(root)
        before={p.relative_to(root):p.read_bytes() for p in root.rglob("*") if p.is_file()}
        plan=preview(root,"desktop",Mode.HISTORY)
        self.assertEqual(set(plan.mixed_databases),{"data/core.db","data/ap-focus.db","data/hang-investigations.sqlite3","devices.sqlite3"})
        self.assertEqual(plan.purge_files,("data/radio_20000101.db",))
        intent=journal.prepare_intent(plan,backup=False)
        seal=journal.prepare_history_copies(plan,intent)
        self.assertEqual(seal,journal.verify_stage_seal(plan,intent))
        stage=root/(".awqm-reset-stage-"+intent.id)
        copies={name:stage/f"{i:04d}.sqlite" for i,name in enumerate(plan.mixed_databases,1)}
        retained(self,copies["data/core.db"],copies["data/ap-focus.db"],copies["data/hang-investigations.sqlite3"],copies["devices.sqlite3"])
        self.assertEqual(before,{p:(root/p).read_bytes() for p in before})
        self.assertTrue(backup.is_dir())

    @skipUnless(sys.platform=="win32","requires native fixed NTFS custody")
    def test_native_real_mixed_history_and_full_exact_scope(self):
        import win32api,win32con,win32file
        from awqm.windows_reset_prepare import _private_security
        from awqm.windows_security import current_sid
        from awqm import data_reset_quiescence as gate
        from awqm.windows_history_reset import run_windows_desktop_history_reset
        from awqm.windows_full_reset import run_windows_desktop_full_reset
        from awqm.data_reset_fence import require_startup_clear
        folder=Path(self.enterContext(TemporaryDirectory())).resolve()
        if (win32file.GetDriveType(folder.anchor)!=win32con.DRIVE_FIXED
                or win32api.GetVolumeInformation(folder.anchor)[4]!="NTFS"):
            self.skipTest("fixed NTFS required")
        staged=folder/"seed/AWQM/desktop"
        seed(staged)
        inputs={p.relative_to(staged):p.read_bytes() for p in staged.rglob("*") if p.is_file()}
        for mode,runner in ((Mode.HISTORY,run_windows_desktop_history_reset),(Mode.FULL,run_windows_desktop_full_reset)):
            with self.subTest(mode=mode):
                root=folder/mode.value/"AWQM/desktop"
                root.mkdir(parents=True)
                protected=root.parent/"external-fixture.txt";protected.write_bytes(b"fixture external preserve")
                for relative,raw in inputs.items():
                    path=root/relative;path.parent.mkdir(parents=True,exist_ok=True)
                    handle=win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,_private_security(current_sid()),
                        win32con.CREATE_NEW,win32con.FILE_ATTRIBUTE_NORMAL,None)
                    try:
                        self.assertEqual(win32file.WriteFile(handle,raw),(0,len(raw)))
                        win32file.FlushFileBuffers(handle)
                    finally:handle.Close()
                plan=preview(root,"desktop",mode)
                with patch.object(gate,"_native_scope_root",return_value=root),patch.object(gate,"_desktop_scm_state",return_value="stopped"):
                    result=runner(plan,backup=False,authorized=lambda:True)
                self.assertEqual(result.status,"completed")
                require_startup_clear(root)
                self.assertEqual(protected.read_bytes(),b"fixture external preserve")
                self.assertEqual((root/"fixture-unclassified.txt").read_bytes(),inputs[Path("fixture-unclassified.txt")])
                if mode is Mode.HISTORY:
                    retained(self,root/"data/core.db",root/"data/ap-focus.db",root/"data/hang-investigations.sqlite3",root/"devices.sqlite3")
                    self.assertFalse((root/"data/radio_20000101.db").exists())
                    for path,raw in inputs.items():
                        if path.parts[0] in ("backup","config"):
                            self.assertEqual((root/path).read_bytes(),raw)
                else:
                    self.assertIn("backup/core-1000-deadbeef/core.db",plan.purge_files)
                    self.assertIn("backup/core-1000-deadbeef/manifest.json",plan.purge_files)
                    self.assertIn("devices.sqlite3",plan.purge_files)
                    self.assertIn("config/collection.json",plan.purge_files)
                    for name in plan.purge_files:
                        self.assertFalse(os.path.lexists(root/name),name)
