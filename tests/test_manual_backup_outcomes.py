from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from awqm.backup_schedule import backup_schedule_event
from awqm.tray_status import LocalTraySnapshot
from awqm.desktop_panels import manual_backup_log_samples

class ManualOutcomes(TestCase):
    def setUp(self):
        from awqm.backup_operation_events import BackupOperationEvents
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.store=BackupOperationEvents(self.root)

    def test_independent_durable_events_and_no_sensitive_payload(self):
        from awqm.backup_operation_events import backup_operation_text,backup_operation_event
        self.store.publish("manual_backup","pending",at=1780000000,authorized=lambda:True)
        self.store.publish("manual_backup","disk_protection",at=1780000001,authorized=lambda:True)
        self.store.publish("restore","verified",at=1780000002,authorized=lambda:True)
        from awqm.backup_operation_events import BackupOperationEvents
        got=BackupOperationEvents(self.root).read()
        self.assertEqual({event['kind']:event['cause'] for event in got},{"manual_backup":"disk_protection","restore":"verified"})
        self.assertIn("수동",backup_operation_text(got[0]))
        self.assertIn("재시작",backup_operation_text(got[1]))
        self.assertIsNone(backup_operation_event({**got[0],"path":"secret"}))
        with self.assertRaises(ValueError):self.store.publish("restore","C:\\secret",at=1780000002,authorized=lambda:True)
        with self.assertRaises(ValueError):self.store.publish("restore","verified",at=1780000002,authorized=lambda:False)
        self.assertEqual(BackupOperationEvents(self.root).read(),got)

    def test_tampered_event_does_not_become_status(self):
        self.store.publish("manual_backup","verified",at=1780000000,authorized=lambda:True)
        path=self.root/"config/manual-backup-outcome.json"
        path.write_text('{"kind":"manual_backup","state":"verified","cause":"C:/sensitive"}')
        self.assertEqual(self.store.read(),())

    def test_log_dedup_is_independent_from_scheduled_failure(self):
        snapshot=LocalTraySnapshot(backup_summary="예약 백업 검증 실패",backup_event_at=1780000000,
          manual_backup_events=((1780000001,"수동 백업 검증 완료"),(1780000002,"복원 검증 완료")))
        self.assertEqual(manual_backup_log_samples(snapshot,()),snapshot.manual_backup_events)
        self.assertEqual(manual_backup_log_samples(snapshot,snapshot.manual_backup_events),())
        self.assertEqual(snapshot.backup_summary,"예약 백업 검증 실패")

    def test_native_guard_does_not_publish_after_recovery_fence(self):
        import sys
        from unittest.mock import patch
        from uuid import uuid4
        if sys.platform!="win32":self.skipTest("actual native owner/control lease required")
        from awqm.desktop_backup_location import _native_guard
        from awqm.manual_history_raw_candidate import _FENCE
        from awqm.storage_locations import _mkdir_storage_stage
        from awqm.backup_operation_events import BackupOperationEvents
        state=self.root/"desktop";_mkdir_storage_stage(state,desktop_private=True)
        store=BackupOperationEvents(state)
        with (patch("awqm.windows_manual_history_lease._native_desktop_state",return_value=state),
              patch("awqm.collection_owner.NAME",r"Global\AWQM-manual-backup-outcome-"+uuid4().hex),
              patch("awqm.desktop_app.service_state",return_value="stopped")):
            with _native_guard(state,lambda:True,lambda:True,owns_control_fence=True) as (active,_):
                pending=store.publish("restore","pending",at=1780000000,authorized=active)
                marker=state/_FENCE
                marker.write_bytes(b"synthetic unresolved recovery")
                with self.assertRaises(ValueError):
                    store.publish("restore","verified",at=1780000001,authorized=active)
                self.assertEqual(store.read(),(pending,))
                marker.unlink()
