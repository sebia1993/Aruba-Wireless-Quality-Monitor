"""Manual point creation is independent of the automatic calendar."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from awqm.backup_schedule import BackupScheduleStore
from awqm.maintenance import verify
from awqm.storage import Store

class ManualBackupRunnerTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.source=self.enterContext(Store(self.root/"data",mode="diagnostic"))
        self.target=self.root/"backup";self.target.mkdir()
        self.schedule=BackupScheduleStore(self.root)
        self.space=lambda _:SimpleNamespace(total=100*10**9,free=80*10**9)
    def run_manual(self, confirmed=True, authorized=lambda:True, usage=None):
        from awqm.backup_schedule import run_manual_backup
        return run_manual_backup(self.source,self.target,confirmed=confirmed,
            authorized=authorized,usage=usage or self.space)
    def test_off_manual_backup_preserves_calendar_and_existing_points(self):
        from test_retention import sample,DAY,T
        self.source.save(sample(T))
        before=self.schedule.read()
        result=self.run_manual()
        self.assertEqual(result.state,"verified")
        manifest=verify(self.target/result.name)
        self.assertTrue(manifest["include_raw"])
        self.assertTrue(manifest["include_aggregates"])
        self.assertIn("radio_"+DAY+".db",manifest["files"])
        self.assertNotIn("scheduled_slot",manifest)
        self.assertEqual(self.schedule.read(),before)
        self.assertFalse(before.policy.enabled)
        other=self.run_manual()
        self.assertNotEqual(result.name,other.name)
        self.assertEqual(verify(self.target/result.name),manifest)
    def test_requires_confirmation_and_capacity(self):
        with patch("awqm.maintenance.verified_backup") as copy:
            self.assertEqual(self.run_manual(confirmed=False).state,"confirmation_required")
            self.assertEqual(self.run_manual(authorized=lambda:False).state,"owner_unavailable")
            self.assertEqual(self.run_manual(usage=lambda _:SimpleNamespace(total=100*10**9,free=2*10**9)).state,"disk_protection")
            copy.assert_not_called()
        self.assertEqual(list(self.target.iterdir()),[])
    def test_revocation_before_publish_leaves_no_new_point(self):
        from awqm import maintenance
        original=maintenance.verify
        allowed=True
        def revoke(path):
            nonlocal allowed
            result=original(path);allowed=False
            return result
        with patch("awqm.maintenance.verify",side_effect=revoke):
            self.assertEqual(self.run_manual(authorized=lambda:allowed).state,"failed")
        self.assertEqual(list(self.target.iterdir()),[])

    def test_background_manual_exec_is_once_and_does_not_enable_schedule(self):
        from awqm.maintenance import Maintenance,BackgroundMaintenance
        m=Maintenance(self.source,self.target,usage=self.space,core_only=True,desktop=True,
                      backup_schedule_root=self.root,backup_owner_authorized=lambda:True)
        from awqm.backup_operation_events import BackupOperationEvents
        scheduled={"state":"failed","cause":"disk_protection","at":1780000000,"slot":1780000000,
                   "next_at":1780003600,"retry":"next_slot"}
        m.state["scheduled_backup_event"]=scheduled
        bg=BackgroundMaintenance(m)
        self.addCleanup(bg.close)
        self.assertTrue(bg.submit_manual_backup("fixture-job",authorized=lambda:True))
        self.assertFalse(bg.submit_manual_backup("fixture-job",authorized=lambda:True))
        bg.manual_future.result(timeout=10)
        self.assertEqual(bg.manual_backup_status("fixture-job")["state"],"verified")
        self.assertEqual(len(list(self.target.iterdir())),1)
        self.assertFalse(self.schedule.read().policy.enabled)
        self.assertIsNone(bg.manual_backup_status("other-job"))
        self.assertEqual(m.state["scheduled_backup_event"],scheduled)
        event,=BackupOperationEvents(self.root).read()
        self.assertEqual((event["kind"],event["state"],event["cause"]),("manual_backup","verified","verified"))

    def test_desktop_receipt_is_owner_bound_consumed_on_cancel_and_confirm(self):
        from awqm.desktop_operations import DesktopOperations
        from awqm.maintenance import Maintenance,BackgroundMaintenance
        from unittest.mock import Mock
        devices=Mock()
        devices.profiles.root=self.root
        devices.closed=devices.handoff_pending=False
        devices.service_status=lambda:"missing"
        bg=BackgroundMaintenance(Maintenance(self.source,self.target,usage=self.space,
                     core_only=True,desktop=True,backup_schedule_root=self.root,backup_owner_authorized=lambda:True))
        self.addCleanup(bg.close)
        runtime=SimpleNamespace(maintenance=bg)
        ops=DesktopOperations(devices,SimpleNamespace(_runtime=runtime))
        def call(fields=None,owner="local"):
            request={"source":"/api/operations/manual-backup"}
            if fields is not None:request["fields"]=fields
            return ops.dispatch(request,restore_owner=owner,authorize_restore=lambda:None)
        old=call({"action":"preview"})[1]["receipt"]
        self.assertEqual(call({"action":"confirm","receipt":old},owner="other")[0],409)
        self.assertEqual(call({"action":"cancel","receipt":old})[0],200)
        self.assertEqual(call({"action":"confirm","receipt":old})[0],409)
        self.assertEqual(list(self.target.iterdir()),[])
        receipt=call({"action":"preview"})[1]["receipt"]
        self.assertEqual(call({"action":"confirm","receipt":receipt})[0],202)
        self.assertEqual(call({"action":"confirm","receipt":receipt})[0],409)
        bg.manual_future.result(timeout=10)
        self.assertEqual(call()[1]["state"],"verified")
        self.assertEqual(call(owner="other")[1]["state"],"idle")
        self.assertEqual(len(list(self.target.iterdir())),1)
        self.assertFalse(self.schedule.read().policy.enabled)
