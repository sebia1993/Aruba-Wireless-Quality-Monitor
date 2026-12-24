"""Synthetic backup destination relocation; source snapshots never get mutated."""
from collections import namedtuple
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from awqm.maintenance import verified_backup
from awqm.storage import Store
from awqm import storage_locations as locations


class BackupRelocation(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=root/"state"
        self.data=self.state/"data"
        self.backup=self.state/"backup"
        self.target=root/"new backup"
        for path in (self.data,self.backup,self.target):
            path.mkdir(parents=True)
        self.snapshot=self.backup/("manual-"+"a"*32)
        usage=namedtuple("Usage","total used free")
        self.usage=lambda _:usage(10**12,0,120*10**9)
        self.allow=lambda:True
        self.enterContext(patch("awqm.storage_locations._system_protected_roots",return_value=()))
        with Store(self.data,mode="diagnostic",recover=False) as store:
            verified_backup(store,self.snapshot,usage=self.usage)
        self.selection=locations.LocationSelectionStore(self.state)
        self.original=self.selection.read()

    def preview(self):
        return locations.preview_location("backup",self.data,self.backup,self.target,
                       state_root=self.state,copy_bytes=10**9,usage=self.usage)

    def capture(self):
        return locations.capture_closed_backup(self.preview(),quiescent=self.allow)

    def stage(self):
        return locations.stage_closed_backup(self.capture(),state_root=self.state,
                         authorized=self.allow,quiescent=self.allow,usage=self.usage)

    def test_backup_only_switch_persists_exact_copies_without_source_changes(self):
        old={p.name:p.read_bytes() for p in self.snapshot.iterdir()}
        staged=self.stage()
        self.assertEqual(self.selection.read(),self.original)
        updated=self.selection.select_backup(self.original,staged,authorized=self.allow,
                                              quiescent=self.allow,usage=self.usage)
        self.assertEqual(updated.collection,self.data)
        self.assertEqual(updated.identities[0],self.original.identities[0])
        self.assertEqual(updated.backup,self.target/"AWQM-backup")
        self.assertEqual(locations.LocationSelectionStore(self.state).read(),updated)
        self.assertEqual({p.name:p.read_bytes() for p in self.snapshot.iterdir()},old)
        self.assertEqual({p.name:p.read_bytes() for p in (updated.backup/self.snapshot.name).iterdir()},old)

    def test_source_foreign_corrupt_or_unknown_is_rejected(self):
        for path in (self.backup/"important.txt",self.snapshot/"not-registered.txt"):
            path.write_bytes(b"keep")
            with self.assertRaises(ValueError):
                self.capture()
            self.assertEqual(path.read_bytes(),b"keep")
            path.unlink()
        snap=self.snapshot/"core.db"
        snap.write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(self.selection.read(),self.original)

    def test_staged_changed_cancelled_or_disconnected_never_switches(self):
        staged=self.stage()
        with self.assertRaises(PermissionError):
            self.selection.select_backup(self.original,staged,authorized=lambda:False,
                                          quiescent=self.allow,usage=self.usage)
        with self.assertRaises(OSError):
            self.selection.select_backup(self.original,staged,authorized=self.allow,
                        quiescent=self.allow,usage=lambda *_:(_ for _ in ()).throw(OSError("gone")))
        (staged.path/self.snapshot.name/"core.db").write_bytes(b"incorrect")
        with self.assertRaises(ValueError):
            self.selection.select_backup(self.original,staged,authorized=self.allow,
                                          quiescent=self.allow,usage=self.usage)
        self.assertEqual(locations.LocationSelectionStore(self.state).read(),self.original)
        self.assertTrue((self.snapshot/"core.db").exists())

    def test_partial_copy_or_failed_state_publish_leaves_old_selection(self):
        with self.assertRaises(PermissionError):
            locations.stage_closed_backup(self.capture(),state_root=self.state,
                 authorized=lambda:not any(p.name.endswith(".partial") for p in self.target.iterdir()),
                 quiescent=self.allow,usage=self.usage)
        self.assertEqual(self.selection.read(),self.original)
        # Simulate explicit operator resolution in the synthetic fixture only.
        import shutil
        partial,=self.target.iterdir()
        self.assertTrue(partial.name.endswith(".partial"))
        shutil.rmtree(partial)
        staged=self.stage()
        with patch("awqm.fs_safe.atomic_write_bytes",side_effect=OSError("synthetic power loss")), \
             self.assertRaises(OSError):
            self.selection.select_backup(self.original,staged,authorized=self.allow,
                                          quiescent=self.allow,usage=self.usage)
        self.assertEqual(locations.LocationSelectionStore(self.state).read(),self.original)
        self.assertTrue((self.target/"AWQM-backup"/self.snapshot.name).is_dir())
        self.assertTrue(self.snapshot.is_dir())

    def test_duplicate_manifest_keys_are_not_adopted(self):
        manifest=self.snapshot/"manifest.json"
        original=manifest.read_bytes()
        manifest.write_bytes(b'{"format":1,'+original.lstrip()[1:])
        with self.assertRaisesRegex(ValueError,"duplicate"):
            self.capture()
        self.assertEqual(self.selection.read(),self.original)
