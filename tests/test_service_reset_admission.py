"""Synthetic Service planning/authority only. No SCM or real credentials."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from awqm.data_reset import Mode, StalePlan
from awqm import service_reset_admission as admission


class ServiceResetAdmissionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / 'ProgramData' / 'AWQM'
        for directory in ('config', 'secrets', 'data', 'backup', 'logs'):
            (self.root / directory).mkdir(parents=True)
        (self.root/'config/service.json').write_text(json.dumps({
            'version': 1, 'mode': 'diagnostic', 'windows_account': 'fixture-service',
            'site': 'fixture', 'known_hosts': 'secrets/known-hosts',
            'controllers': [{'id': 'WLC-1', 'ip': '192.0.2.10', 'username': 'fixture',
                             'credential': 'secrets/controller-a.dpapi'}],
        }))
        for name in ('secrets/known-hosts', 'secrets/controller-a.dpapi',
                     'secrets/unowned.dpapi', 'data/association.db'):
            (self.root/name).write_bytes(b'synthetic')
        self.active = True
        self.admin = 'S-1-5-21-10'
        self.service = 'S-1-5-21-20'
        self.state = 'stopped'
        self.hold = False
        self.identity = (10, 20)
        self.enterContext(patch.object(admission, '_native_service_root', return_value=self.root))
        self.enterContext(patch.object(admission, '_inspect_admin', side_effect=lambda: self.admin))
        self.enterContext(patch.object(admission, '_protected_service_sid', side_effect=lambda cfg: self.service))
        self.enterContext(patch.object(admission, '_scm_state', side_effect=lambda: self.state))
        self.enterContext(patch.object(admission, '_held_service', side_effect=self.held_service))

    @contextmanager
    def held_service(self, root, operation, cfg):
        self.assertEqual(root, self.root)
        self.hold = True
        try:
            yield lambda: self.identity
        finally:
            self.hold = False

    def test_full_review_includes_exact_configured_credentials_but_not_unowned(self):
        review = admission.review_service_scope(admission.Operation.RESET, Mode.FULL,
                                                authorized=lambda: self.active)
        self.assertEqual(review.plan.scope, 'service')
        self.assertIn('secrets/controller-a.dpapi', review.plan.purge_files)
        self.assertIn('secrets/known-hosts', review.plan.purge_files)
        self.assertIn('config/service.json', review.plan.purge_files)
        self.assertNotIn('secrets/unowned.dpapi', review.plan.purge_files)
        self.assertEqual(review.plan.unclassified_count, 1)
        self.assertFalse(review.public()['can_execute'])
        self.assertEqual(review.public()['requires_service_reconfiguration'], True)
        self.assertNotIn(str(self.root), repr(review.public()))

    def test_history_preserves_configured_credentials(self):
        review = admission.review_service_scope(admission.Operation.RESET, Mode.HISTORY,
                                                authorized=lambda: self.active)
        self.assertIn('data/association.db', review.plan.purge_files)
        self.assertNotIn('secrets/controller-a.dpapi', review.plan.purge_files)
        self.assertNotIn('config/service.json', review.plan.purge_files)
        self.assertGreaterEqual(review.plan.retained_count, 4)

    def test_removed_registration_is_required_for_service_uninstall(self):
        with self.assertRaises(StalePlan):
            admission.review_service_scope(admission.Operation.UNINSTALL, Mode.FULL,
                                            authorized=lambda: self.active)
        self.state = 'missing'
        review = admission.review_service_scope(admission.Operation.UNINSTALL, Mode.HISTORY,
                                                authorized=lambda: self.active)
        self.assertEqual(review.operation, admission.Operation.UNINSTALL)
        self.assertFalse(review.public()['can_execute'])
        with self.assertRaises(StalePlan):
            admission.review_service_scope(admission.Operation.RESET, Mode.HISTORY,
                                            authorized=lambda: self.active)

    def test_revalidation_refuses_changed_plan_and_owner(self):
        review = admission.review_service_scope(admission.Operation.RESET, Mode.FULL,
                                                authorized=lambda: self.active)
        self.assertEqual(admission.revalidate_service_scope(review, authorized=lambda: self.active), review)
        (self.root/'secrets/controller-a.dpapi').write_bytes(b'changed synthetic')
        with self.assertRaises(StalePlan):
            admission.revalidate_service_scope(review, authorized=lambda: self.active)
        self.admin = 'S-1-5-21-99'
        with self.assertRaises(StalePlan):
            admission.revalidate_service_scope(review, authorized=lambda: self.active)
        self.assertFalse(self.hold)
        self.assertTrue((self.root/'secrets/controller-a.dpapi').exists())

    def test_revalidation_rejects_changed_native_root_and_lost_permission(self):
        review = admission.review_service_scope(admission.Operation.RESET, Mode.HISTORY,
                                                authorized=lambda: self.active)
        self.identity = (10, 21)
        with self.assertRaises(StalePlan):
            admission.revalidate_service_scope(review, authorized=lambda: self.active)
        self.active = False
        with self.assertRaises(StalePlan):
            admission.revalidate_service_scope(review, authorized=lambda: self.active)

    def test_revalidation_binds_service_config_even_with_restored_file_metadata(self):
        review = admission.review_service_scope(admission.Operation.RESET, Mode.HISTORY,
                                                authorized=lambda: self.active)
        path = self.root/'config/service.json'
        info = path.stat()
        raw = path.read_bytes()
        changed = raw.replace(b'192.0.2.10', b'192.0.2.11')
        self.assertEqual(len(raw), len(changed))
        path.write_bytes(changed)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        with self.assertRaises(StalePlan):
            admission.revalidate_service_scope(review, authorized=lambda: self.active)

    def test_native_file_custody_rejects_alias_and_captures_distinct_held_hashes(self):
        from types import SimpleNamespace
        from awqm import service_reset_custody as custody
        review = admission.review_service_scope(admission.Operation.RESET, Mode.FULL,
                                                authorized=lambda: self.active)
        alias = [False]
        identities = {name: (10, index+30) for index, (name, _) in enumerate(review.plan.identities)}
        @contextmanager
        def held_root(root):
            yield root, SimpleNamespace(identity=self.identity, handle='root')
        @contextmanager
        def held(path, *, directory, volume, acl_owner, read_content=False):
            self.assertEqual(acl_owner, None)
            obj_id = (10, 200+len(path.name)) if directory else identities[path.relative_to(self.root).as_posix()]
            if alias[0] and not directory:
                obj_id = self.identity
            yield SimpleNamespace(identity=obj_id, handle=path, size=0 if directory else path.stat().st_size)
        def receipt(obj, *, volume):
            return (obj.identity, obj.size, 1, 'f'*64)
        with patch.object(custody, '_hold_approved_reset_root', side_effect=held_root), \
             patch.object(custody, '_hold_reset_handle', side_effect=held), \
             patch.object(custody, '_read_reset_content_receipt', side_effect=receipt), \
             patch.object(custody, '_acl_proof', return_value=b'private'):
            captured = custody._capture_native(review, authorized=lambda: self.active)
            self.assertEqual(captured.public()['verified_file_count'], len(review.plan.identities))
            self.assertFalse(captured.public()['can_execute'])
            self.assertNotIn('controller-a', repr(captured))
            alias[0] = True
            with self.assertRaises(StalePlan):
                custody._capture_native(review, authorized=lambda: self.active)

    def test_nested_credential_cannot_be_silently_omitted(self):
        nested = self.root/'secrets/nested'
        nested.mkdir()
        (nested/'a.dpapi').write_bytes(b'fixture')
        path = self.root/'config/service.json'
        raw = json.loads(path.read_text())
        raw['controllers'][0]['credential'] = 'secrets/nested/a.dpapi'
        path.write_text(json.dumps(raw))
        with self.assertRaises(StalePlan):
            admission.review_service_scope(admission.Operation.RESET, Mode.FULL,
                                            authorized=lambda: self.active)


    def test_selected_storage_and_restore_receipts_are_never_default_data_scope(self):
        parent=self.root.parent.parent/"external"
        collection=parent/"AWQM-data";backup=parent/"AWQM-backup"
        collection.mkdir(parents=True);backup.mkdir()
        sentinels={collection/"observation.db":b"external history",backup/"backup.zip":b"external backup"}
        for path,data in sentinels.items():path.write_bytes(data)
        def identities(path):
            return tuple((p.stat().st_dev,p.stat().st_ino) for p in (*reversed(path.parents),path))
        selection=self.root/"config/storage-locations.json"
        before={p:p.read_bytes() for p in sentinels}
        for selected_collection in (collection,self.root/"data"):
            body=json.dumps({"version":2,"binding":["service",self.service,identities(self.root)],
                "revision":1,"collection":str(selected_collection),"backup":str(backup),
                "identities":[identities(selected_collection),identities(backup)]},sort_keys=True,separators=(",",":")).encode()
            selection.write_bytes(body)
            for op,state in ((admission.Operation.RESET,"stopped"),(admission.Operation.UNINSTALL,"missing")):
                self.state=state
                for mode in (Mode.HISTORY,Mode.FULL):
                    with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):
                        admission.review_service_scope(op,mode,authorized=lambda:True)
                    self.assertEqual(selection.read_bytes(),body)
                    self.assertEqual({p:p.read_bytes() for p in sentinels},before)
            selection.unlink()
        for marker in ("storage-locations.json","observation-restore-pointer.json"):
            pointer=self.root/"config"/marker
            for payload in (b"broken JSON",b'{"phase":"closed"}',b'{"phase":"pending"}'):
                pointer.write_bytes(payload)
                with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):
                    admission.require_default_service_storage(self.root)
                self.assertEqual(pointer.read_bytes(),payload)
            pointer.unlink()
            pointer.mkdir()
            with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):
                admission.require_default_service_storage(self.root)
            pointer.rmdir()
            # A reparse/symlink is unsafe even when dangling.
            try:pointer.symlink_to(parent/"missing-record")
            except OSError:pass
            else:
                with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):
                    admission.require_default_service_storage(self.root)
                pointer.unlink()
        admission.require_default_service_storage(self.root)


class NativeServiceGuardContract(unittest.TestCase):
    """Exercise actual lock adapter calls with fake SCM/native handles."""

    def test_holds_runtime_machine_control_and_exact_root_and_rechecks_scm(self):
        from types import SimpleNamespace
        from awqm import collection_owner, control_ledger, data_reset_quiescence
        from awqm import service_runtime, windows_security
        events = []
        root=Path(self.enterContext(TemporaryDirectory())).resolve()/"ProgramData"/"AWQM"
        (root/"config").mkdir(parents=True)
        cfg = SimpleNamespace(root=root)
        state = ['stopped']

        def lease(label):
            @contextmanager
            def hold(*args, **kwargs):
                events.append(label+' acquired')
                try:
                    yield
                finally:
                    events.append(label+' released')
            return hold

        @contextmanager
        def scm(actual_root):
            self.assertEqual(actual_root, root)
            events.append('scm acquired')
            def verify():
                events.append('scm checked')
                if state[0] != 'stopped':
                    raise ValueError('synthetic running Service')
            try:
                yield verify
            finally:
                events.append('scm released')

        @contextmanager
        def native(actual_root):
            self.assertEqual(actual_root, root)
            events.append('NTFS acquired')
            try:
                yield root, SimpleNamespace(identity=(8, 99))
            finally:
                events.append('NTFS released')

        with patch.object(admission, '_scm_state', side_effect=lambda: state[0]), \
             patch.object(admission, '_native_service_root', return_value=root), \
             patch.object(admission, 'load_config', return_value=cfg), \
             patch.object(service_runtime, 'exclusive', side_effect=lease('runtime')), \
             patch.object(collection_owner, 'collection_lease', side_effect=lease('machine')), \
             patch.object(data_reset_quiescence, '_native_registered_service', side_effect=scm), \
             patch.object(control_ledger, 'settings_restore_guard', side_effect=lease('control')), \
             patch.object(windows_security, '_hold_approved_reset_root', side_effect=native):
            with admission._held_service(root, admission.Operation.RESET, cfg) as checked:
                self.assertEqual(checked(), (8, 99))
                late=root/"config/storage-locations.json"
                late.write_bytes(b'{"selection":"late"}')
                with self.assertRaises(admission.SelectedServiceStorageNotAdmitted):checked()
                self.assertEqual(late.read_bytes(),b'{"selection":"late"}')
                late.unlink()
                state[0] = 'running'
                with self.assertRaises(StalePlan):
                    checked()
                state[0] = 'stopped'
            self.assertEqual(events[:5], ['runtime acquired','machine acquired','scm acquired',
                                          'control acquired','NTFS acquired'])
            self.assertEqual(events[-5:], ['NTFS released','control released','scm released',
                                          'machine released','runtime released'])


if __name__ == '__main__':
    unittest.main()
