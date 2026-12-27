"""Explicit local session opt-in, stale/replayed settings, no writes in reads."""
from unittest import TestCase
from unittest.mock import Mock
from pathlib import Path
from tempfile import TemporaryDirectory
from awqm.backup_schedule import BackupScheduleStore
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_exports import ExportDenied
from test_backup_schedule_calendar import at

ROUTE="/api/operations/backup-schedule"

class SettingsTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        devices=Mock()
        devices.profiles.root=self.root
        devices.closed=False
        devices.handoff_pending=False
        self.ops=DesktopOperations(devices,Mock())
        self.clock=at(22,8)
    def call(self,fields=None,authorized=True):
        from unittest.mock import patch
        def guard():
            if not authorized:raise ExportDenied("session changed")
        req={"source":ROUTE}
        if fields is not None:req["fields"]=fields
        with patch("time.time",return_value=self.clock):
            return self.ops.dispatch(req,restore_owner="session",authorize_restore=guard)
    def test_recovery_means_a_new_verified_backup(self):
        from awqm.backup_schedule import BackupRun, backup_event_text, backup_schedule_transition
        failed=backup_schedule_transition(None,BackupRun("failed"),at=self.clock,due=self.clock,next_at=None)
        recovered=backup_schedule_transition(failed,BackupRun("verified"),
                                             at=self.clock+1,due=self.clock,next_at=None)
        self.assertEqual(recovered["state"],"recovered")
        self.assertIn("예약 백업 정상화 · 새 백업 검증 완료",backup_event_text(recovered))
        self.assertNotIn("복원",backup_event_text(recovered))

    def test_default_read_then_explicit_opt_in_replay_disable(self):
        status,value=self.call()
        self.assertEqual(status,200)
        self.assertEqual((value["enabled"],value["hours"]),(False,6))
        self.assertFalse((self.root/"config/backup-schedule.json").exists())
        fields={"revision":value["revision"],"confirmed":True,"enabled":True,
                "hours":6,"mode":"interval","anchor_minutes":480,"weekday":0}
        import json
        status,value=self.call({"payload":json.dumps(fields)})
        self.assertEqual(status,200)
        self.assertEqual(value["next_at"],at(22,14))
        self.assertTrue(BackupScheduleStore(self.root).read().policy.enabled)
        self.assertEqual(self.call(fields)[0],409)
        self.clock+=1
        fields.update(revision=value["revision"],enabled=False)
        status,value=self.call(fields)
        self.assertEqual(status,200)
        self.assertFalse(value["enabled"])
        self.assertIsNone(value["next_at"])
    def test_bad_confirmation_and_no_authority(self):
        status,value=self.call()
        fields={"revision":value["revision"],"confirmed":False,"enabled":True,
                "hours":6,"mode":"interval","anchor_minutes":0,"weekday":0}
        self.assertEqual(self.call(fields)[0],400)
        with self.assertRaises(ExportDenied):self.call(authorized=False)
        self.ops.devices.handoff_pending=True
        self.assertEqual(self.call()[0],409)
        self.ops.devices.handoff_pending=False
        self.ops.devices.closed=True
        with self.assertRaisesRegex(RuntimeError, "Local session closed"):
            self.call()
        self.assertFalse((self.root/"config/backup-schedule.json").exists())

    def test_invalid_payload_and_duplicate_keys(self):
        for payload in ("{", '{"a":1,"a":2}', "[]", "x"*1025):
            self.assertEqual(self.call({"payload":payload})[0],400)
        self.assertFalse((self.root/"config/backup-schedule.json").exists())
