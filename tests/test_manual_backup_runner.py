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
