import tempfile,unittest,sqlite3
from pathlib import Path
from tools.fixtures.https.auth import Auth,AuthDenied
from awqm.audit import AuditLog

class AuditTests(unittest.TestCase):
    def test_durable_no_credentials(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"audit.db"
            a=AuditLog(path);auth=Auth({"op":"operator"},lambda u,p:True,audit_sink=a.auth_event)
            token=auth.login("op","fictional-secret")
            auth.logout(token,auth.session(token).csrf)
            b=AuditLog(path)
            self.assertEqual(b.summary()["events"],2)
            c=sqlite3.connect(path)
            try:
                records=c.execute("SELECT username,event,target FROM audit ORDER BY id").fetchall()
                self.assertEqual(records,[("op","login",None),("op","logout",None)])
            finally:c.close()
            self.assertNotIn(token.encode(),path.read_bytes())
            self.assertNotIn(b"fictional-secret",path.read_bytes())
    def test_audit_failure_no_session(self):
        def fail(entry):raise OSError("audit unavailable")
        auth=Auth({"op":"operator"},lambda u,p:True,audit_sink=fail)
        with self.assertRaises(OSError):auth.login("op","fictional")
        self.assertEqual(auth.sessions,{})

    def test_recent_operational_settings_is_bounded_redacted_and_stable(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"audit.db"
            audit = AuditLog(path, clock=lambda: 1797012345)
            self.assertEqual(audit.recent_settings(), [])
            expected = []
            events = ["wlc_pause_requested","wlc_resume_requested","wlc_planned_maintenance_4h",
                      "wlc_planned_maintenance_off","wlc_planned_maintenance_1h"]
            for i in range(67):
                event = events[i%len(events)]
                audit.record("PRIVATE_USER", event, "PRIVATE_HOST_"+str(i))
                audit.record("PRIVATE_USER","report_download","PRIVATE_PATH")
                expected.append({"at":1797012345,"event":event})
            self.assertEqual(AuditLog(path).recent_settings(), expected[-50:][::-1])
            self.assertNotIn("PRIVATE",repr(audit.recent_settings()))

    def test_desktop_settings_success_only_and_failed_audit_is_not_a_failed_save(self):
        from unittest.mock import patch
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb
        with tempfile.TemporaryDirectory() as root:
            profiles=Profiles(Path(root))
            devices=DeviceWeb(profiles)
            self.addCleanup(devices.close)
            read=devices.operations.audit_log().recent_settings
            with self.assertRaises(ValueError):
                devices.dispatch({"action":"interval","seconds":1})
            self.assertEqual(read(),[])
            for _ in range(2):
                self.assertTrue(devices.dispatch({"action":"interval","seconds":120})["ok"])
                self.assertTrue(devices.dispatch({"action":"quiet_collection","enabled":True})["ok"])
                self.assertTrue(devices.dispatch({"action":"alerts","enabled":True})["ok"])
            self.assertEqual([event["event"] for event in read()],[
                "desktop_alerts_changed","desktop_quiet_collection_changed","desktop_interval_changed"])
            with patch.object(devices.operations,"record",side_effect=OSError("PRIVATE_PATH")):
                self.assertEqual(devices.dispatch({"action":"interval","seconds":180}),
                                 {"ok":True,"audit_recorded":False})
            self.assertEqual(profiles.poll_interval(),180)
            self.assertEqual(len(read()),3)
