"""Synthetic observation restore never swaps or removes an existing data tree."""
from collections import namedtuple
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sqlite3
import unittest

from awqm.storage import Store
from awqm.maintenance import verified_backup
from awqm.storage_locations import LocationSelectionStore,preview_location


class ObservationRestorePointer(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=root/"state"
        self.data=self.state/"data"
        self.backup=self.state/"backup"
        self.target=root/"new observations"
        for path in (self.data,self.backup,self.target):path.mkdir(parents=True)
        self.allow=lambda:True
        usage=namedtuple("Usage","total used free")
        self.usage=lambda _:usage(10**12,0,120*10**9)
        self.enterContext(patch("awqm.storage_locations._system_protected_roots",return_value=()))
        self.name="manual-"+"b"*32
        with Store(self.data,mode="diagnostic",recover=False) as store:
            verified_backup(store,self.backup/self.name,usage=self.usage)
        with closing(sqlite3.connect(self.data/"core.db")) as db, db:
            db.execute("CREATE TABLE current_only(value)")
            db.execute("INSERT INTO current_only VALUES (1)")
        self.selection=LocationSelectionStore(self.state,owner="desktop")
        self.location=preview_location("collection",self.data,self.backup,self.target,
                         state_root=self.state,copy_bytes=10**9,usage=self.usage)

    def prepare(self):
        from awqm.observation_restore_pointer import preview_observation_restore
        return preview_observation_restore(self.location,self.name,self.selection.read(),quiescent=self.allow)

    def apply(self,approved,**override):
        from awqm.observation_restore_pointer import apply_observation_restore
        kw=dict(authorized=lambda plan:plan==approved,quiescent=self.allow,usage=self.usage)
        kw.update(override)
        return apply_observation_restore(self.selection,approved,**kw)

    def test_restore_copy_switch_keeps_old_bytes_and_fixed_ledger(self):
        approved=self.prepare()
        old=(self.data/"core.db").read_bytes()
        original=(self.backup/self.name/"core.db").read_bytes()
        updated=self.apply(approved)
        self.assertEqual(updated.backup,self.backup)
        self.assertEqual(updated.collection,self.target/"AWQM-data")
        self.assertEqual(self.selection.read(),updated)
        self.assertEqual((self.data/"core.db").read_bytes(),old)
        self.assertEqual((self.backup/self.name/"core.db").read_bytes(),original)
        self.assertEqual((updated.collection/"core.db").read_bytes(),original)

    def test_changed_copy_or_failed_selection_does_not_displace_original(self):
        approved=self.prepare()
        baseline=self.selection.read()
        with self.assertRaises(PermissionError):
            self.apply(approved,authorized=lambda _:False)
        self.assertEqual(list(self.target.iterdir()),[])
        from awqm.fs_safe import atomic_write_bytes
        def fail_selection(path,raw):
            if path.name=="storage-locations.json":raise OSError("synthetic disk error")
            return atomic_write_bytes(path,raw)
        with patch("awqm.fs_safe.atomic_write_bytes",side_effect=fail_selection):
            with self.assertRaises(OSError):self.apply(approved)
        self.assertEqual(self.selection.read(),baseline)
        self.assertTrue((self.data/"core.db").exists())
        self.assertTrue((self.backup/self.name/"core.db").exists())
        self.assertTrue((self.target/"AWQM-data"/"core.db").exists())

    def test_current_change_or_active_control_fails_before_staging(self):
        from awqm.control_ledger import ControlRestoreBlocked
        approved=self.prepare()
        with patch("awqm.observation_restore_pointer._begin_operation_fence",
                   side_effect=ControlRestoreBlocked("synthetic active operation")):
            with self.assertRaises(ControlRestoreBlocked):self.apply(approved)
        self.assertEqual(list(self.target.iterdir()),[])
        with closing(sqlite3.connect(self.data/"core.db")) as db, db:
            db.execute("INSERT INTO current_only VALUES (2)")
        with patch("awqm.observation_restore_pointer.ControlLedger") as ledger:
            with self.assertRaisesRegex(ValueError,"inventory changed"):self.apply(approved)
            ledger.assert_not_called()
        self.assertEqual(list(self.target.iterdir()),[])

    def test_foreign_live_data_is_not_displaced(self):
        (self.data/"maintenance.json").write_bytes(b"operator state")
        with self.assertRaisesRegex(ValueError,"separately scoped"):
            self.prepare()
        self.assertEqual((self.data/"maintenance.json").read_bytes(),b"operator state")
        self.assertEqual(list(self.target.iterdir()),[])

    def test_interrupted_after_pointer_is_classified_without_releasing_fence(self):
        from awqm.control_ledger import ControlLedger
        from awqm.observation_restore_pointer import inspect_observation_restore_recovery
        from awqm.storage_locations import resolve_runtime_storage_locations,StorageRestoreRecoveryRequired
        approved=self.prepare()
        with patch("awqm.observation_restore_pointer._resolve_operation_fence",
                   side_effect=OSError("synthetic interrupted release")):
            with self.assertRaises(OSError):self.apply(approved)
        self.assertEqual(inspect_observation_restore_recovery(self.selection),"verified_copy_selected")
        self.assertTrue(ControlLedger(self.state).continuity_info()["restore_pending"])
        with self.assertRaises(StorageRestoreRecoveryRequired):
            resolve_runtime_storage_locations(self.state,owner="desktop")
        self.assertTrue((self.data/"core.db").exists())

    def test_explicit_recovery_only_releases_the_exact_same_operation(self):
        from awqm.control_ledger import ControlLedger
        from awqm.observation_restore_pointer import reconcile_observation_restore
        approved=self.prepare()
        with patch("awqm.observation_restore_pointer._resolve_operation_fence",
                   side_effect=OSError("synthetic crash before completion")):
            with self.assertRaises(OSError):self.apply(approved)
        ledger=ControlLedger(self.state)
        self.assertTrue(ledger.continuity_info()["restore_pending"])
        with self.assertRaises(PermissionError):
            reconcile_observation_restore(self.selection,authorized=lambda *_:False,quiescent=self.allow)
        self.assertTrue(ledger.continuity_info()["restore_pending"])
        state=reconcile_observation_restore(self.selection,authorized=lambda *_:True,quiescent=self.allow)
        self.assertEqual(state,"verified_copy_selected")
        self.assertFalse(ledger.continuity_info()["restore_pending"])
        self.assertTrue((self.data/"core.db").exists())

    def test_recovery_refuses_foreign_fence_or_tampered_restored_data(self):
        from awqm.control_ledger import ControlLedger
        from awqm.observation_restore_pointer import reconcile_observation_restore
        from awqm.storage_locations import StorageRestoreRecoveryRequired
        approved=self.prepare()
        with patch("awqm.observation_restore_pointer._resolve_operation_fence",
                   side_effect=OSError("synthetic interrupted release")):
            with self.assertRaises(OSError):self.apply(approved)
        selected=self.selection.read().collection/"core.db"
        intact=selected.read_bytes()
        selected.write_bytes(b"tampered")
        with self.assertRaises(StorageRestoreRecoveryRequired):
            reconcile_observation_restore(self.selection,authorized=lambda *_:True,quiescent=self.allow)
        selected.write_bytes(intact)
        ledger=ControlLedger(self.state)
        self.assertTrue(ledger.continuity_info()["restore_pending"])
        ledger.end_restore_fence(actor="foreign")
        ledger.begin_restore_fence(actor="foreign",reason="foreign")
        with self.assertRaises(StorageRestoreRecoveryRequired):
            reconcile_observation_restore(self.selection,authorized=lambda *_:True,quiescent=self.allow)
        self.assertTrue(ledger.continuity_info()["restore_pending"])

    def test_bound_modern_point_restore_preserves_original_and_legacy_point_refused(self):
        from awqm.hourly_rf_store import HourlyRFStore
        from awqm.storage_locations import desktop_backup_binding
        from awqm.observation_restore_pointer import preview_observation_restore
        from awqm.storage import day_start
        when=day_start("20261113")+60
        store=HourlyRFStore(self.data)
        try:
            store.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                radio_id="fixture-radio",band="5GHz",observed_at=when,ap_name="fixture",owner_wlc_id="WLC-1",
                utilization=30,interference=2,noise=-95,clients=3)])
        finally:store.close()
        with closing(sqlite3.connect(self.data/"hourly-rf-v2.db")) as db:
            db.execute("PRAGMA journal_mode=DELETE").fetchone()
        old_name="manual-"+"d"*32
        new_name="manual-"+"e"*32
        with Store(self.data,mode="diagnostic",recover=False) as base:
            # A full but old unowned point cannot account for modern aggregate state.
            verified_backup(base,self.backup/old_name,include_raw=True,usage=self.usage)
            verified_backup(base,self.backup/new_name,include_raw=True,usage=self.usage,
                authorized=self.allow,desktop_binding=desktop_backup_binding(self.state))
        with closing(sqlite3.connect(self.data/"core.db")) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            db.execute("PRAGMA journal_mode=DELETE").fetchone()
        with self.assertRaises(ValueError):
            preview_observation_restore(self.location,old_name,self.selection.read(),quiescent=self.allow,owner_state=self.state)
        before=(self.data/"hourly-rf-v2.db").read_bytes()
        chosen=preview_observation_restore(self.location,new_name,self.selection.read(),quiescent=self.allow,owner_state=self.state)
        copy=self.apply(chosen)
        self.assertEqual((self.data/"hourly-rf-v2.db").read_bytes(),before)
        self.assertEqual((copy.collection/"hourly-rf-v2.db").read_bytes(),(self.backup/new_name/"hourly-rf-v2.db").read_bytes())
        with closing(sqlite3.connect(copy.collection/"hourly-rf-v2.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM rf_hourly_v2").fetchone(),(1,))
