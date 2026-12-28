from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from awqm.hang_investigation import HangInvestigationManager
from awqm.investigation_history_archive import capture_investigation_projection, verify_investigation_projection


class InvestigationProjectionTest(unittest.TestCase):
    def test_snapshot_is_historical_and_sanitized_not_live_queue(self):
        with TemporaryDirectory() as d:
            root=Path(d); manager=HangInvestigationManager(root)
            inc=manager.register_manual_report(physical_ap_id="private-ap",ap_name="secret-host",
                owner_wlc_id="secret-wlc",owner_wlc_ip="10.12.34.56",symptom_type="ap_drop",
                channel="operator",note="private-note",evidence={"raw":"secret-raw"})
            job=manager.approve_and_queue(inc["incident_id"],physical_ap_id="private-ap",ap_name="secret-host",
                owner_wlc_id="secret-wlc",actor="private-actor",idempotency_key="private-replay")
            manager.complete_investigation(job["job_id"],state="PARTIAL",
                                           result={"raw":"secret-command-result"},reason="private-reason")
            dst=root/"projection.db"
            with capture_investigation_projection(manager.db_path,allowed=lambda:True) as capture:
                with self.assertRaises(ValueError):
                    capture.write(dst,created_at="2026-12-23T11:00:00+00:00",binding="service-v1:"+"a"*64)
                self.assertFalse(dst.exists())
                capture.write(dst,created_at="2026-12-23T11:00:00+00:00",binding="desktop-v1:"+"a"*64)
            summary=verify_investigation_projection(dst,allowed=lambda:True)
            self.assertEqual(summary,{"incidents":1,"terminal_jobs":1,"created_at":"2026-12-23T11:00:00+00:00"})
            with self.assertRaises(ValueError):
                verify_investigation_projection(dst,allowed=lambda:True,binding="desktop-v1:"+"b"*64)
            with self.assertRaises(ValueError):
                verify_investigation_projection(dst,allowed=lambda:True,binding="desktop-v1:"+"a"*64,
                                                 created_at="2026-12-23T11:01:00+00:00")
            detail=verify_investigation_projection(dst,allowed=lambda:True,include_rows=True)
            self.assertEqual(detail["recent_incidents"][0]["symptom_type"],"ap_drop")
            self.assertEqual(detail["recent_incidents"][0]["terminal_jobs"],1)
            self.assertEqual(detail["recent_jobs"][0]["incident_number"],1)
            self.assertEqual(detail["recent_jobs"][0]["state"],"PARTIAL")
            self.assertNotIn("private",str(detail))
            raw=dst.read_bytes()
            for secret in ("private-ap","secret-host","secret-wlc","10.12.34.56","private-note","secret-raw",
                           "private-actor","private-replay","secret-command-result","private-reason",
                           inc["incident_id"],job["job_id"],job["approval_id"]):
                self.assertNotIn(secret.encode(),raw)
            with closing(sqlite3.connect(dst)) as c:
                self.assertEqual(c.execute("SELECT incident_no,state FROM historical_jobs").fetchall(),[(1,"PARTIAL")])
                self.assertEqual(c.execute("SELECT symptom_type FROM historical_incidents").fetchone(),("ap_drop",))

    def test_active_and_unrecognized_source_fail_closed(self):
        with TemporaryDirectory() as d:
            root=Path(d); manager=HangInvestigationManager(root)
            inc=manager.register_manual_report(physical_ap_id="ap",ap_name="ap",owner_wlc_id="wlc",
                                               symptom_type="ap_drop",channel="operator")
            manager.approve_and_queue(inc["incident_id"],physical_ap_id="ap",ap_name="ap",owner_wlc_id="wlc")
            with self.assertRaises(ValueError), capture_investigation_projection(manager.db_path,allowed=lambda:True):
                pass
            with closing(sqlite3.connect(manager.db_path)) as c:
                c.execute("DELETE FROM hang_investigations");c.execute("CREATE TABLE unexpected(x)");c.commit()
            with self.assertRaises(ValueError), capture_investigation_projection(manager.db_path,allowed=lambda:True):
                pass

    def test_detects_concurrent_update_and_unavailable_owner(self):
        with TemporaryDirectory() as d:
            root=Path(d); manager=HangInvestigationManager(root); dst=root/"projection.db"
            with self.assertRaises(ValueError),capture_investigation_projection(manager.db_path,allowed=lambda:True) as cap:
                manager.register_manual_report(physical_ap_id="ap",ap_name="ap",owner_wlc_id="wlc",
                                               symptom_type="ap_drop",channel="operator")
                cap.write(dst,created_at="2026-12-23T11:00:00+00:00",binding="desktop-v1:"+"a"*64)
            self.assertFalse(dst.exists())
            with self.assertRaises(PermissionError),capture_investigation_projection(manager.db_path,allowed=lambda:False):
                pass
