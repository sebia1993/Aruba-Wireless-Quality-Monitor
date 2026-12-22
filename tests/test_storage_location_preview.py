"""Read-only, independently bound local path selection before copy/approval."""
from collections import namedtuple
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.storage_locations import preview_location

Usage = namedtuple('Usage', 'total used free')

class LocationPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state = self.root / 'state'
        self.collection = self.state / 'data'
        self.backup = self.state / 'backup'
        self.target = self.root / '별도 백업 폴더'
        for p in (self.collection, self.backup, self.target):
            p.mkdir(parents=True)
        self.marker = self.collection / 'fixture.txt'
        self.marker.write_bytes(b'fixture')
        self.usage = lambda p: Usage(10**12,0,120*10**9)
        self.enterContext(patch('awqm.storage_locations._system_protected_roots', return_value=()))

    def preview(self, to=None, *, kind='backup', amount=10*10**9):
        return preview_location(kind, self.collection, self.backup,
            self.target if to is None else to, state_root=self.state,
            copy_bytes=amount, usage=self.usage)

    def test_both_independent_paths_and_no_mutation(self):
        original = sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*'))
        a = self.preview()
        self.assertEqual((a.kind,a.source,a.other,a.target),('backup',self.backup,self.collection,self.target))
        b = self.preview(kind='collection')
        self.assertEqual((b.source,b.other),(self.collection,self.backup))
        self.assertEqual(original,sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*')))
        self.assertEqual(self.marker.read_bytes(),b'fixture')
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(a.after_copy_free,110*10**9)

    def test_overlap_root_relative_nonempty_and_protected_rejected(self):
        for path in (self.collection, self.backup, self.state, self.root, Path(self.root.anchor),
                     Path('relative'), self.state/'config', self.target/'..'):
            with self.subTest(path=path), self.assertRaises(ValueError): self.preview(path)
        (self.target/'existing').write_text('preserve')
        with self.assertRaises(ValueError): self.preview()
        self.assertEqual((self.target/'existing').read_text(),'preserve')

    def test_sync_path_and_system_scope_are_rejected(self):
        synced=self.root/'OneDrive'/'data';synced.mkdir(parents=True)
        with self.assertRaises(ValueError): self.preview(synced)
        with patch('awqm.storage_locations._system_protected_roots',return_value=(self.target,)):
            with self.assertRaises(ValueError): self.preview()

    def test_target_space_once_and_protection_floor(self):
        with self.assertRaises(ValueError): self.preview(amount=70*10**9)
        for amount in (-1,True,2**63):
            with self.assertRaises(ValueError): self.preview(amount=amount)
        self.usage=lambda p: Usage(100,0,101)
        with self.assertRaises(ValueError): self.preview()

    def test_volume_is_measured_once_and_changed_target_is_refused(self):
        seen=[]
        def measure(path):
            seen.append(path)
            return Usage(10**12,0,120*10**9)
        self.usage=measure
        self.preview()
        self.assertEqual(seen,[self.target])
        def changed(path):
            (path/"unrelated").write_text("keep")
            return measure(path)
        self.usage=changed
        with self.assertRaises(ValueError): self.preview()
        self.assertEqual((self.target/"unrelated").read_text(),"keep")

    def test_symlink_ancestor_is_rejected(self):
        alias=self.root/'link'
        try: alias.symlink_to(self.target,target_is_directory=True)
        except OSError: self.skipTest('symlink privilege unavailable')
        child=self.target/'child';child.mkdir()
        with self.assertRaises(ValueError): self.preview(alias/'child')

    def test_real_account_probe_after_exact_approval_and_no_residue(self):
        from awqm.storage_locations import prove_location_writable
        approval=self.preview()
        calls=[]
        def owned():
            calls.append(True)
            return True
        proof=prove_location_writable(approval,state_root=self.state,authorized=owned,usage=self.usage)
        self.assertEqual(proof.identities,approval.identities)
        self.assertGreaterEqual(len(calls),3)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(self.marker.read_bytes(),b'fixture')

    def test_probe_denied_or_changed_target_preserves_paths(self):
        from awqm.storage_locations import prove_location_writable
        approval=self.preview()
        with self.assertRaises(PermissionError):
            prove_location_writable(approval,state_root=self.state,authorized=lambda:False,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])
        (self.target/'new-file').write_bytes(b'keep')
        with self.assertRaises(ValueError):
            prove_location_writable(approval,state_root=self.state,authorized=lambda:True,usage=self.usage)
        self.assertEqual((self.target/'new-file').read_bytes(),b'keep')

    def test_rename_permission_failure_is_not_a_success(self):
        from awqm.storage_locations import prove_location_writable
        approval=self.preview()
        with patch('awqm.fs_safe.publish_new_directory',side_effect=PermissionError('synthetic denied')):
            with self.assertRaises(PermissionError):
                prove_location_writable(approval,state_root=self.state,authorized=lambda:True,usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(self.marker.read_bytes(),b'fixture')

    def test_revoked_during_probe_stops_and_cleans_only_owned_files(self):
        from awqm.storage_locations import prove_location_writable
        approval=self.preview()
        decisions=iter([True,True,False])
        with self.assertRaises(PermissionError):
            prove_location_writable(approval,state_root=self.state,authorized=lambda:next(decisions,False),usage=self.usage)
        self.assertEqual(list(self.target.iterdir()),[])
        self.assertEqual(self.marker.read_bytes(),b'fixture')
