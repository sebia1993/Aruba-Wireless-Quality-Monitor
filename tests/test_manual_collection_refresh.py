"""Routine refresh coalesces queued/in-flight work without reopening a wire."""
from contextlib import nullcontext
from threading import Event
from unittest.mock import patch
import unittest

from awqm import device_monitor as dm
from awqm.device_profiles import DeviceProfile
from test_device_monitor import until
from tools.fixtures.fixture_session import FixtureSession


class ManualCollectionRefreshTests(unittest.TestCase):
    def test_metadata_coalesces_before_cli_and_enforces_one_minute(self):
        monitor=dm.DeviceMonitor(lambda *a,**k:None,owner_factory=nullcontext)
        slot=dm._Slot()
        p=DeviceProfile("WLC-1","192.0.2.1","fixture")
        now=[100.0]
        try:
            with monitor._lock:
                monitor._slots[p.id]=slot
                monitor._states[p.id]=dict(dm._initial(p),running=True)
            with patch.object(dm.time,"monotonic",side_effect=lambda:now[0]):
                self.assertEqual(monitor.request_poll(p.id),"collecting")  # pending SSH
                slot.session=object()
                slot.poll_inflight=True
                self.assertEqual(monitor.request_poll(p.id),"collecting")
                self.assertEqual(monitor.state(p.id)["manual_refresh"],{"state":"collecting","cooldown_seconds":0})
                slot.poll_inflight=False
                self.assertEqual(monitor.request_poll(p.id),"requested")
                self.assertEqual(monitor.request_poll(p.id),"collecting")
                self.assertEqual(monitor.state(p.id)["manual_refresh"],{"state":"queued","cooldown_seconds":60})
                slot.retry_poll=False
                now[0]+=59
                self.assertEqual(monitor.request_poll(p.id),"scheduled")
                self.assertEqual(monitor.state(p.id)["manual_refresh"],{"state":"cooldown","cooldown_seconds":1})
                now[0]+=1
                self.assertEqual(monitor.request_poll(p.id),"requested")
        finally:
            with monitor._lock:
                monitor._slots.pop(p.id,None)
            monitor.close()

    def test_two_requests_share_an_actual_slow_synthetic_round(self):
        entered,release=Event(),Event()
        opened=[]
        calls=[]
        p=DeviceProfile("WLC-1","192.0.2.1","fixture")
        class Wire(FixtureSession):
            def run(self,cmd,**kwargs):
                if cmd==dm.CPU:
                    calls.append(cmd)
                    entered.set()
                    if not release.wait(2):
                        raise TimeoutError("fixture gate")
                return super().run(cmd,**kwargs)
        def wire(*args,**kwargs):
            opened.append(True)
            return Wire(1)
        monitor=dm.DeviceMonitor(wire,owner_factory=nullcontext)
        try:
            monitor.start(p,"fixture")
            self.assertTrue(entered.wait(2))
            self.assertEqual([monitor.request_poll(p.id) for _ in range(6)],["collecting"]*6)
            release.set()
            until(lambda:monitor.state(p.id).get("manual_refresh",{}).get("state")=="ready")
            self.assertEqual(calls,[dm.CPU])
            self.assertEqual(opened,[True])
        finally:
            release.set()
            monitor.close()
