from types import SimpleNamespace
from unittest import TestCase

from awqm.maintenance import BackgroundMaintenance


class BackupStatusSummaryTests(TestCase):
    def test_core_only_conditional_backup_is_not_a_scheduled_receipt(self):
        worker=object.__new__(BackgroundMaintenance)
        worker.maintenance=SimpleNamespace(core_only=True)
        worker.pending=None
        worker.last={"status":"ok","last_attempt":100,"raw_history_days":14,"raw_history_backup_at":90,
                     "raw_history_backup":"private-path-placeholder","last_core_backup":60,
                     "last_aggregate_backup":50,"backup_disk_level":"limited","retention":"disk_protection"}
        response=worker.web_status(False,None)
        self.assertEqual(response["last_protection_backup"],90)
        self.assertEqual(response["protection_backup_status"],"disk_hold")
        self.assertEqual((response["last_core_backup"],response["last_aggregate_backup"]),(60,50))
        self.assertIsNone(response["core_backup_interval_days"])
        self.assertIsNone(response["aggregate_backup_interval_days"])
        self.assertNotIn("private-path-placeholder", str(response))
        worker.last={}
        response=worker.web_status(False,None)
        self.assertIsNone(response["last_protection_backup"])
        self.assertEqual(response["protection_backup_status"],"unknown")
        worker.last={"status":"ok","raw_history_days":None}
        self.assertEqual(worker.web_status(False,None)["protection_backup_status"],"disabled")
        worker.maintenance.core_only=False
        response=worker.web_status(False,None)
        self.assertEqual(response["protection_backup_status"],"unsupported")
        self.assertEqual((response["core_backup_interval_days"],response["aggregate_backup_interval_days"]),(None,None))
