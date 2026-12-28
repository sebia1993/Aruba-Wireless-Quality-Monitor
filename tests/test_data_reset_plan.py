"""Disposable paths and redacted planning for both reset callers."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.data_reset import Confirmations, Mode, StalePlan, preview
from awqm.uninstall_scope import ScopeUnsafe, plan_owned_files, scope_root


class ResetPlanTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name).resolve()
        self.local=self.home/"Local"
        self.program=self.home/"ProgramData"
        self.desktop=scope_root("desktop",self.local,self.program)
        self.service=self.program/"AWQM"

    def file(self, relative, value=b"fixture", root=None):
        dest=(root or self.desktop)/relative
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(value)
        return dest

    def test_legacy_service_data_is_never_an_uninstall_target(self):
        old_data=self.file("data/core.db",root=self.service)
        with self.assertRaises(ScopeUnsafe):
            scope_root("service",self.local,self.program)
        for mode in (Mode.HISTORY,Mode.FULL):
            with self.assertRaises(ValueError):
                preview(self.service,"service",mode)
        for scope in ("desktop","service"):
            with self.assertRaises(ScopeUnsafe):
                plan_owned_files(self.service,scope)
        self.assertEqual(old_data.read_bytes(),b"fixture")

    def test_absent_scope_does_not_create_dirs(self):
        self.assertEqual(preview(self.desktop,"desktop",Mode.HISTORY).public()["file_count"],0)
        self.assertFalse(self.local.exists())

    def test_history_never_plans_whole_mixed_store_and_keeps_unknown_exports(self):
        for relative in ("data/core.db","data/ap-focus.db","data/association.db",
                         "data/radio_20261101.db","data/report.csv","devices.sqlite3",
                         "data/radio_20261301.db","data/radio_5m_202611.db-wal"):
            self.file(relative)
        self.file("devices.sqlite3",root=self.service)
        history=preview(self.desktop,"desktop",Mode.HISTORY)
        full=preview(self.desktop,"desktop",Mode.FULL)
        self.assertEqual(history.purge_files,("data/association.db","data/radio_20261101.db",
                                            "data/radio_5m_202611.db-wal"))
        self.assertEqual(history.mixed_databases,("data/ap-focus.db","data/core.db","devices.sqlite3"))
        self.assertEqual(history.reclaim_bytes,21)
        self.assertIn("devices.sqlite3",full.purge_files)
        self.assertNotIn("data/report.csv",full.purge_files)
        self.assertEqual(len(full.purge_files),6)
        self.assertEqual(full.unclassified_count,2)
        self.assertNotIn(str(self.desktop),str(history.public()))
        self.assertNotIn("report.csv",str(history.public()))
        self.assertTrue((self.service/"devices.sqlite3").is_file())

    def test_anonymous_investigation_archive_is_full_local_only_and_history_retained(self):
        from awqm.windows_full_reset import _full_reset_sources
        from awqm.windows_history_purge import history_purge_paths
        from awqm.reset_backup_logical import review_reset_backup_coverage
        from awqm.windows_reset_plan import _name_allowed
        archive="data/investigation-history-v1.db"
        # Projection includes both historical manual-origin decisions and
        # automatic observations. Never purge the whole archive in HISTORY.
        local=self.file(archive,b"anonymous manual and automatic history")
        sidecar=self.file(archive+"-wal",b"synthetic local SQLite sidecar")
        authority=self.file("data/hang-investigations.sqlite3",b"live operator authority")
        controls=self.file("control/control-ledger.db",b"live controls")
        ordinary=self.file("data/association.db",b"ordinary observation")
        pointer=self.file("config/storage-locations.json",b"external selection metadata")
        external=self.file("investigation-history-v1.db",b"external active archive",root=self.home/"external"/"AWQM-data")
        backup=self.file("investigation-history-v1.db",b"original verified backup",root=self.home/"external"/"AWQM-backup")
        original_backup=self.file("backup/operator-copy/investigation-history-v1.db",b"original local backup")
        other_user=self.file(archive,b"other Windows scope",root=self.service)
        unrelated=self.file("data/investigation-history-v2.db",b"unrecognized name")
        disguised=self.file("config/investigation-history-v1.db",b"wrong directory")
        objects=(local,sidecar,authority,controls,ordinary,pointer,external,backup,original_backup,other_user,unrelated,disguised)
        before={p:p.read_bytes() for p in objects}
        # A fixed-root reset must not advertise complete scope when either
        # externally selected storage or an unfinished restoration exists.
        for mode in (Mode.HISTORY,Mode.FULL):
            with self.assertRaises(StalePlan):preview(self.desktop,"desktop",mode)
        self.assertEqual({p:p.read_bytes() for p in objects},before)
        pointer.unlink()  # Remove only this synthetic selection fixture.
        history=preview(self.desktop,"desktop",Mode.HISTORY)
        self.assertIn(archive,dict(history.identities))
        self.assertIn(archive+"-wal",dict(history.identities))
        self.assertNotIn(archive,history.purge_files+history.mixed_databases)
        self.assertNotIn(archive+"-wal",history.purge_files+history.mixed_databases)
        self.assertIn("data/hang-investigations.sqlite3",history.mixed_databases)
        self.assertNotIn("control/control-ledger.db",history.purge_files+history.mixed_databases)
        self.assertEqual(history_purge_paths(history),("data/association.db",))
        full=preview(self.desktop,"desktop",Mode.FULL)
        self.assertIn(archive,full.purge_files);self.assertIn(archive+"-wal",full.purge_files)
        self.assertIn(archive,dict(_full_reset_sources(full,backup=False)))
        self.assertTrue(_name_allowed(archive));self.assertFalse(_name_allowed("config/investigation-history-v1.db"))
        self.assertNotIn("config/storage-locations.json",full.purge_files)
        self.assertNotIn("backup/operator-copy/investigation-history-v1.db",full.purge_files)
        self.assertNotIn("data/investigation-history-v2.db",full.purge_files)
        self.assertNotIn("config/investigation-history-v1.db",full.purge_files)
        pointer.write_bytes(before[pointer])
        self.assertIn(archive,review_reset_backup_coverage(full).unsupported)
        self.assertNotIn(archive,review_reset_backup_coverage(full).selected)
        self.assertEqual({p:p.read_bytes() for p in objects},before)

    def test_investigation_archive_hardlink_cannot_admit_external_target(self):
        external=self.file("investigation-history-v1.db",root=self.home/"external"/"AWQM-data")
        path=self.desktop/"data/investigation-history-v1.db";path.parent.mkdir(parents=True)
        os.link(external,path)
        with self.assertRaises(ScopeUnsafe):preview(self.desktop,"desktop",Mode.FULL)
        self.assertEqual(external.read_bytes(),b"fixture")

    def test_scope_and_symlink_cannot_change_target(self):
        other=self.file("external.db",root=self.home)
        self.desktop.mkdir(parents=True)
        (self.desktop/"devices.sqlite3").symlink_to(other)
        with self.assertRaises(ScopeUnsafe):plan_owned_files(self.desktop,"desktop")
        with self.assertRaises(ScopeUnsafe):plan_owned_files(self.desktop,"service")
        self.assertEqual(other.read_bytes(),b"fixture")

    def test_confirmations_bound_to_session_mode_and_backup_once(self):
        plan=preview(self.desktop,"desktop",Mode.HISTORY)
        grants=Confirmations()
        token=grants.issue("ownerA",plan,backup=True)
        for actor, mode, backup in (("ownerB",Mode.HISTORY,True),("ownerA",Mode.FULL,True),("ownerA",Mode.HISTORY,False)):
            with self.assertRaises(StalePlan):
                grants.consume(actor,token,mode=mode,scope="desktop",backup=backup)
        self.assertEqual(grants.consume("ownerA",token,mode=Mode.HISTORY,scope="desktop",backup=True),plan)
        with self.assertRaises(StalePlan):
            grants.consume("ownerA",token,mode=Mode.HISTORY,scope="desktop",backup=True)

    def test_preview_identity_changes_if_new_history_arrives(self):
        path=self.file("data/radio_20261201.db")
        before=preview(self.desktop,"desktop",Mode.HISTORY)
        path.write_bytes(b"new observations")
        self.assertNotEqual(before.signature,preview(self.desktop,"desktop",Mode.HISTORY).signature)

    def test_internal_manifest_archive_classified_without_overreaching(self):
        prefix="backup/core-1797825000-a1b2c3d4/"
        data=b"synthetic core backup"
        self.file(prefix+"core.db",data)
        content={"format":1,"mode":"diagnostic","scope":"radio-core-only","include_raw":False,
                 "include_aggregates":False,"files":["core.db"],"sha256":{"core.db":sha256(data).hexdigest()}}
        self.file(prefix+"manifest.json",json.dumps(content).encode())
        self.assertEqual(preview(self.desktop,"desktop",Mode.HISTORY).purge_files,())
        self.assertEqual(preview(self.desktop,"desktop",Mode.FULL).purge_files,
                         (prefix+"core.db",prefix+"manifest.json"))
        self.file(prefix+"user-report.pdf")
        self.assertEqual(preview(self.desktop,"desktop",Mode.FULL).purge_files,())

    def test_owned_names_may_not_be_links_to_other_profiles(self):
        third_party=self.file("elsewhere.sqlite3",root=self.home)
        self.desktop.mkdir(parents=True,exist_ok=True)
        os.link(third_party,self.desktop/"devices.sqlite3")
        with self.assertRaises(ScopeUnsafe):
            preview(self.desktop,"desktop",Mode.FULL)

    def test_new_preview_revokes_old_approval_only_in_same_session(self):
        now=[100.]
        grants=Confirmations(clock=lambda:now[0],ttl=5)
        plan=preview(self.desktop,"desktop",Mode.HISTORY)
        a=grants.issue("a",plan,backup=False)
        b=grants.issue("b",plan,backup=False)
        fresh=grants.issue("a",plan,backup=False)
        with self.assertRaises(StalePlan):
            grants.consume("a",a,mode=Mode.HISTORY,scope="desktop",backup=False)
        self.assertEqual(grants.consume("b",b,mode=Mode.HISTORY,scope="desktop",backup=False),plan)
        now[0]+=5
        with self.assertRaises(StalePlan):
            grants.consume("a",fresh,mode=Mode.HISTORY,scope="desktop",backup=False)
