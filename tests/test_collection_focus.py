"""One existing WLC session, bounded cadence, and fail-closed CPU focus."""
from unittest.mock import patch
import unittest

from awqm import device_monitor as dm
from awqm.device_profiles import DeviceProfile


class CollectionFocusTests(unittest.TestCase):
    def setUp(self):
        self.monitor=dm.DeviceMonitor(interval=60)
        self.addCleanup(self.monitor.close)
        self.a=self.slot(1)
        self.b=self.slot(2)
        self.addCleanup(self.monitor._slots.clear)

    def slot(self,n):
        p=DeviceProfile(f"WLC-{n}",f"192.0.2.{n}","fixture")
        slot=dm._Slot(session=object(),routine=True)
        self.monitor._slots[p.id]=slot
        self.monitor._states[p.id]=dict(dm._initial(p),running=True,cpu=69,observed_at=1000,
            sources=[{"command":dm.CPU,"status":"parsed","last_success_at":1000}])
        return slot

    @patch.object(dm.time,"time",return_value=1005)
    def test_one_scope_and_repeat_does_not_reset_fifteen_minutes(self,_):
        with patch.object(dm.time,"monotonic",return_value=100):
            status = self.monitor.set_collection_focus("WLC-1", True)
            self.assertEqual(status,{"active":True,"eligible":True,"remaining_seconds":900,"reason":None})
            self.assertFalse(self.monitor.state("WLC-2")["collection_focus"]["eligible"])
        with patch.object(dm.time,"monotonic",return_value=160):
            self.assertEqual(self.monitor.set_collection_focus("WLC-1",True)["remaining_seconds"],840)
        with patch.object(dm.time,"monotonic",return_value=1000):
            self.assertFalse(self.monitor.state("WLC-1")["collection_focus"]["active"])

    @patch.object(dm.time,"time",return_value=1005)
    def test_high_unknown_stale_and_quiet_are_ineligible(self,_):
        state=self.monitor._states["WLC-1"]
        for cpu in (70,84,85,None,float("nan")):
            state["cpu"]=cpu
            with self.assertRaisesRegex(ValueError,"집중 관찰"):
                self.monitor.set_collection_focus("WLC-1",True)
        state["cpu"]=65
        state["sources"][0]["last_success_at"]=100
        with self.assertRaises(ValueError):
            self.monitor.set_collection_focus("WLC-1",True)
        state["sources"][0]["last_success_at"]=1005
        with patch.object(self.monitor,"_collection_factor",return_value=2), self.assertRaises(ValueError):
            self.monitor.set_collection_focus("WLC-1",True)

    @patch.object(dm.time,"time",return_value=1005)
    def test_explicit_stop_and_cpu_protection_revert_to_normal(self,_):
        self.monitor.set_collection_focus("WLC-1",True)
        self.monitor._finish_focus_if_unsafe("WLC-1",self.a.stopped,None)
        state=self.monitor.state("WLC-1")["collection_focus"]
        self.assertFalse(state["active"])
        self.assertEqual(state["reason"],"cpu_protection")
        self.monitor._states["WLC-1"]["cpu"]=65
        self.monitor.set_collection_focus("WLC-1",True)
        self.assertFalse(self.monitor.set_collection_focus("WLC-1",False)["active"])

    def test_accelerated_round_respects_cooldown_and_expiry(self):
        self.assertEqual(dm.focus_deadline(160,100,116,60,1000),131)
        self.assertEqual(dm.focus_deadline(160,100,116,60,130),160)
        self.assertEqual(dm.focus_deadline(160,100,116,60,None),160)
        self.assertEqual(dm.focus_deadline(160,100,116,600,1000),160)


class CollectionFocusWorkerTests(unittest.TestCase):
    def test_only_cpu_radio_on_extra_round_and_auto_stop_at_seventy(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb
        from test_device_monitor import until
        from tools.fixtures.fixture_session import FixtureSession

        opened, rounds = [], []

        class Wire(FixtureSession):
            def run(self, name, **kwargs):
                if name==dm.CPU:
                    rounds.append([])
                if rounds:
                    rounds[-1].append(name)
                if name==dm.CPU and len(rounds)==3:
                    return "user 60%, system 10%, idle 30%"
                return super().run(name, **kwargs)

        def factory(*args, **kwargs):
            opened.append(1)
            return Wire(1)

        with TemporaryDirectory() as root:
            profiles=Profiles(Path(root))
            profiles.configure_shared("fixture","fixture",False,["192.0.2.1"])
            monitor=dm.DeviceMonitor(factory,interval=1.4)
            web=DeviceWeb(profiles,monitor)
            target=profiles.list()[0].id
            with patch.object(dm,"MIN_FOCUS_ROUND",.25), patch.object(dm,"MIN_ROUND_COOLDOWN",.04):
                try:
                    self.assertEqual(web.dispatch({"action":"collection_focus","id":target,"enabled":False}),
                                     {"ok":True,"active":False,"eligible":False,"remaining_seconds":0,"reason":None})
                    monitor.start(profiles.list()[0],"fixture")
                    until(lambda:monitor.state(target)["collection_focus"]["eligible"])
                    self.assertTrue(web.dispatch({"action":"collection_focus","id":target,"enabled":True})["active"])
                    until(lambda:monitor.state(target)["collection_focus"]["reason"]=="cpu_protection")
                    self.assertEqual(rounds[1],[dm.CPU,dm.RADIO])
                    self.assertEqual(rounds[2],[dm.CPU])
                    self.assertEqual(opened,[1])
                    self.assertEqual(monitor.state(target)["ssh_session"]["active"],1)
                finally:
                    web.close()
