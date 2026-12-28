"""Explicit per-WLC pause and monitor-owned SSH occupancy."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile,Profiles
from awqm.device_web import DeviceWeb
from test_device_monitor import until
from tools.fixtures.fixture_session import FixtureSession


READ={"action":"read","id":"WLC-1","table":"장비","page":0}


class DesktopSessionPauseTests(unittest.TestCase):
    def test_failed_close_cannot_open_second_session_and_meaningful_close_state(self):
        calls=[]
        can_close=False
        class Wire(FixtureSession):
            def close(self):
                if not can_close:
                    raise OSError("unconfirmed fixture close")
                super().close()
        def connect(*args,**kwargs):
            calls.append(True)
            return Wire(1)
        mon=DeviceMonitor(connect)
        p=DeviceProfile("WLC-1","192.0.2.1","fixture")
        try:
            self.assertEqual(mon.start(p,"fixture",probe=True).result(2),"close_failed")
            until(lambda:mon.ownership_state()=="close_unconfirmed")
            self.assertEqual(mon.state(p.id)["ssh_session"],{"active":1,"limit":1,"last_close":"unconfirmed"})
            self.assertEqual(mon.start(p,"fixture",probe=True).result(2),"close_failed")
            self.assertEqual(calls,[True])
            can_close=True
            self.assertEqual(mon.start(p,"fixture",probe=True).result(2),"success")
            self.assertEqual(calls,[True,True])
            until(lambda:mon.ownership_state()=="idle")
            self.assertEqual(mon.state(p.id)["ssh_session"],{"active":0,"limit":1,"last_close":"closed"})
        finally:
            mon.close()

    def test_pause_persists_blocks_group_and_target_retry_and_leaves_peer_running(self):
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            profiles=Profiles(base)
            profiles.configure_shared("fixture","fixture",False,["192.0.2.1","192.0.2.2"])
            opened=[]
            def factory(profile,*args,**kwargs):
                opened.append(profile.id)
                return FixtureSession(int(profile.id[-1]))
            mon=DeviceMonitor(factory)
            web=DeviceWeb(profiles,mon)
            try:
                web.dispatch({"action":"start_all"})
                until(lambda:not web.dispatch(READ)["testing"] and all(mon.state(i)["running"] for i in ("WLC-1","WLC-2")))
                web.dispatch({"action":"pause_wlc","id":"WLC-1"})
                until(lambda:mon.state("WLC-1").get("ssh_session",{}).get("active")==0)
                rows=web.dispatch(READ)["slots"]
                self.assertTrue(rows[0]["collection_paused"])
                ctx=web.operations._incident_context()
                self.assertEqual(ctx["paused_controllers"],{"WLC-1"})
                self.assertEqual(set(ctx["stopped_at"]),{"WLC-1"})
                self.assertFalse(rows[0]["can_start"])
                self.assertTrue(rows[1]["running"])
                self.assertIn("192.0.2.1",Profiles(base).paused_hosts())
                self.assertFalse(web.dispatch({"action":"start_all"}).get("error"))
                with self.assertRaises(ValueError):
                    web.dispatch({"action":"retry_collection","id":"WLC-1"})
                self.assertEqual(opened.count("WLC-1"),1)
                web.dispatch({"action":"resume_wlc","id":"WLC-1"})
                until(lambda:opened.count("WLC-1")==2 and not web.dispatch(READ)["testing"])
                self.assertNotIn("192.0.2.1",Profiles(base).paused_hosts())
                resumed=web.operations._incident_context()
                self.assertFalse(resumed["paused_controllers"])
                self.assertEqual(resumed["stopped_at"],ctx["stopped_at"])
                self.assertEqual(opened.count("WLC-2"),1)
                self.assertEqual(web.operations.audit_log().summary()["events"],2)
            finally:
                web.close()
