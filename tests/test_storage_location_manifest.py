"""Synthetic closed-store evidence before storage relocation."""
from collections import namedtuple
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from awqm.storage import Store
from awqm.storage_locations import preview_location

Usage=namedtuple("Usage","total used free")

class ClosedLocationManifest(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state=self.root/"state";self.data=self.state/"data";self.backup=self.state/"backup";self.target=self.root/"new storage"
        for p in (self.data,self.backup,self.target):p.mkdir(parents=True)
        with Store(self.data,recover=False):pass
        self.usage=lambda _:Usage(10**12,0,120*10**9)
        self.enterContext(patch("awqm.storage_locations._system_protected_roots",return_value=()))
    def capture(self,**extra):
        from awqm.storage_locations import capture_closed_collection
        preview=preview_location("collection",self.data,self.backup,self.target,state_root=self.state,
                                     copy_bytes=10**9,usage=self.usage)
        return capture_closed_collection(preview,quiescent=lambda:True,**extra)

    def test_exact_bytes_and_sqlite_invariant_read_only(self):
        from hashlib import sha256
        (self.data/"maintenance.json").write_text('{"legacy":true}')
        expected={p.name:sha256(p.read_bytes()).hexdigest() for p in self.data.iterdir()}
        result=self.capture()
        self.assertEqual({r.name:r.sha256 for r in result.files},expected)
        self.assertEqual(result.total_bytes,sum(p.stat().st_size for p in self.data.iterdir()))
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual({p.name:sha256(p.read_bytes()).hexdigest() for p in self.data.iterdir()},expected)

    def test_sidecar_unknown_file_and_pending_fail_without_mutation(self):
        for name in ("core.db-wal","credential.json","mystery.db"):
            p=self.data/name;p.write_bytes(b"keep")
            with self.subTest(name=name),self.assertRaises(ValueError):self.capture()
            self.assertEqual(p.read_bytes(),b"keep");p.unlink()
        with closing(sqlite3.connect(self.data/"core.db")) as db, db:
            db.execute("INSERT INTO pending VALUES(?,?,?,?)",("r",100,"{}", "20261201"))
        with self.assertRaises(ValueError):self.capture()
        self.assertEqual(list(self.target.iterdir()),[])

    def test_read_only_scope_and_symlink_are_refused(self):
        from awqm.storage_locations import capture_closed_collection
        preview=preview_location("collection",self.data,self.backup,self.target,state_root=self.state,
                                  copy_bytes=10**9,usage=self.usage)
        with self.assertRaises(PermissionError):
            capture_closed_collection(preview,quiescent=lambda:False)
        link=self.data/"maintenance.json";outside=self.root/"not-data";outside.write_text("keep")
        try:link.symlink_to(outside)
        except OSError:self.skipTest("symlink unavailable")
        with self.assertRaises(ValueError):self.capture()
        self.assertEqual(outside.read_text(),"keep")

    def test_staged_copy_compare_and_original_retained(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        result=stage_closed_collection(manifest,state_root=self.state,authorized=lambda:True,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual(result.manifest,manifest)
        self.assertEqual(result.path.parent,self.target)
        self.assertTrue(result.path.name.endswith(".partial"))
        self.assertEqual(sorted(p.name for p in result.path.iterdir()),[f.name for f in manifest.files])
        for proof in manifest.files:
            self.assertEqual((self.data/proof.name).read_bytes(),(result.path/proof.name).read_bytes())
        self.assertFalse((self.target/"core.db").exists()) # no path switch

    def test_stage_rejects_source_drift_and_cancellation(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        (self.data/"maintenance.json").write_text('{"added":true}')
        with self.assertRaises(ValueError):
            stage_closed_collection(manifest,state_root=self.state,authorized=lambda:True,
                          quiescent=lambda:True,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])
        manifest=self.capture()
        with self.assertRaises(PermissionError):
            stage_closed_collection(manifest,state_root=self.state,authorized=lambda:False,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])


    def test_mid_copy_revocation_keeps_original_and_never_switches(self):
        from awqm.storage_locations import stage_closed_collection
        manifest=self.capture()
        before={p.name:p.read_bytes() for p in self.data.iterdir()}
        def gate():
            return not any(p.name.endswith(".partial") for p in self.target.iterdir())
        with self.assertRaises(PermissionError):
            stage_closed_collection(manifest,state_root=self.state,authorized=gate,
                    quiescent=lambda:True,usage=self.usage)
        self.assertEqual({p.name:p.read_bytes() for p in self.data.iterdir()},before)
        self.assertFalse((self.target/"core.db").exists())
        self.assertTrue(all(p.name.endswith(".partial") for p in self.target.iterdir()))
