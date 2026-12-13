from pathlib import Path
import tempfile
from unittest.mock import patch

from awqm import device_monitor
from awqm.diagnostic import collect_readings
from threading import Event
import unittest

from awqm.controller_resources import MEMORY, local_memory, memory
from awqm.device_monitor import _ObservationHistory,DeviceMonitor
from awqm.device_profiles import DeviceProfile,Profiles
from tools.fixtures.fixture_session import FixtureSession


MEM = "Memory (Kb): total: 1000, used: 600, free: 400"


class LocalMemoryTests(unittest.TestCase):
    def test_reported_unit_and_rounding(self):
        self.assertEqual(local_memory(MEM),{"unit":"Kb","total":1000,"used":600,"free":400,"percent":60})
        self.assertEqual(local_memory("Memory (MiB): total: 200, used: 121, free: 79")["percent"],61)
        for x in ("Memory (Kb): total: 0, used: 0, free: 0",
                  "Memory (Kb): total: 10, used: 7, free: 7"):
            with self.assertRaises(ValueError):
                local_memory(x)

    def test_desktop_multiline_summary_does_not_change_attested_hosted_parser(self):
        text = f"Memory Statistics\r\n{MEM}\r\n\r\nProcess             PID\r\nfixture-proc        1"
        self.assertEqual(local_memory(text), local_memory(MEM))
        self.assertEqual(memory(MEM)["reported_used_percent"], 60)
        with self.assertRaises(ValueError):
            memory(text)

    def test_multiline_memory_rejects_ambiguous_or_invalid_summary_and_incomplete_wire(self):
        for response in (
            f"{MEM}\n{MEM}",
            f"{MEM}\nMemory (KiB): total: 20, used: 4, free: 15",
            "Memory (Kb): total: 1000,\nused: 600, free: 400",
            f"{MEM}\nPermission denied",
            f"{MEM}\n-- more --",
            f"{MEM}\n\x00unconfirmed",
            f"arbitrary text prefix {MEM} arbitrary suffix",
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                local_memory(response)

    def test_legacy_install_default_and_explicit_off_survives_reconfiguration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            profiles=Profiles(path)
            profiles.configure_shared("fixture","fixture",False,["192.0.2.1","192.0.2.2"])
            first,second=profiles.list()
            self.assertTrue(profiles.memory_enabled(first))
            profiles.set_memory_enabled(first,False)
            profiles=Profiles(path)
            self.assertFalse(profiles.memory_enabled(profiles.list()[0]))
            profiles.configure_shared("fixture","fixture",False,["192.0.2.2","192.0.2.1","192.0.2.3"])
            by_ip={p.host:p for p in profiles.list()}
            self.assertFalse(profiles.memory_enabled(by_ip[first.host]))
            self.assertTrue(profiles.memory_enabled(by_ip[second.host]))
            self.assertTrue(profiles.memory_enabled(by_ip["192.0.2.3"]))

    def test_cpu_gate_default_fixed_interval_and_failure_independent_from_radio(self):
        class Shell(FixtureSession):
            def run(self,command,**kwargs):
                if command not in self.responses:
                    raise AssertionError(command)
                calls.append(command)
                return self.responses[command]
        profile=DeviceProfile("WLC-1","192.0.2.1","fixture")
        monitor=DeviceMonitor(lambda *a:None)
        history=_ObservationHistory()
        session=Shell(1)
        session.responses[MEMORY]=MEM
        calls=[]
        monitor._states["WLC-1"]={}
        values=monitor._poll(profile,session,Event(),True,history)
        self.assertIn("show ap radio-summary",calls)
        self.assertEqual(calls.count(MEMORY),1)
        self.assertNotIn("show datapath utilization",calls)
        self.assertEqual(values["memory"]["data"]["percent"],60)
        self.assertEqual(values["memory"]["interval_seconds"],180)
        when=values["memory"]["observed_at"]
        for raw,expected in (("Permission denied","permission_denied"),
             ("Memory (Kb): total: 0, used: 0, free: 0","parse_error")):
            history.outcomes.pop(MEMORY,None)
            session.responses[MEMORY]=raw
            calls.clear()
            value=monitor._poll(profile,session,Event(),True,history)["memory"]
            self.assertEqual(value["status"],expected)
            self.assertEqual(value["observed_at"],when)
            self.assertEqual(value["data"]["percent"],60)
            self.assertIn("show ap radio-summary",calls)
        history.outcomes.pop(MEMORY,None)
        calls.clear()
        session.responses["show cpuload"]="user 80%, system 0%, idle 20%"
        protected=monitor._poll(profile,session,Event(),True,history)["memory"]
        self.assertNotIn(MEMORY,calls)
        self.assertEqual(protected["status"],"cpu_protection")

    def test_explicit_off_skips_memory_without_skipping_radio(self):
        calls=[]
        class Shell(FixtureSession):
            def run(self,command,**kwargs):
                calls.append(command)
                return self.responses[command]
        monitor=DeviceMonitor(lambda *a:None,memory_policy=lambda _:False)
        monitor._states["WLC-1"]={}
        value=monitor._poll(DeviceProfile("WLC-1","192.0.2.1","fixture"),Shell(1),Event(),True)
        self.assertNotIn(MEMORY,calls)
        self.assertIn("show ap radio-summary",calls)
        self.assertEqual(value["memory"]["status"],"disabled")
        self.assertIsNone(value["memory"]["data"])

    def test_fresh_core_only_desktop_enables_memory_and_honors_per_wlc_off(self):
        from awqm.device_web import DeviceWeb

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles = Profiles(root)
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1", "192.0.2.2"])
            first, second = profiles.list()
            devices = DeviceWeb(profiles)
            try:
                self.assertTrue(devices.core_only)
                periods = {row["command"]: row for row in devices.dispatch({"action": "read", "id": None, "table": "장비", "page": 0})["command_periods"]}
                self.assertEqual(periods[MEMORY]["seconds"], 180)
                self.assertTrue(devices.monitor._memory_policy(first))
                self.assertEqual(devices.dispatch({"action": "memory_collection", "id": first.id, "enabled": False}),
                                 {"ok": True})
                self.assertFalse(devices.monitor._memory_policy(first))
                self.assertTrue(devices.monitor._memory_policy(second))
                self.assertFalse(Profiles(root).memory_enabled(first))
            finally:
                devices.close()

    def test_due_memory_precedes_heavy_commands_under_the_same_time_budget(self):
        class Clock:
            now = 100
            def monotonic(self): return self.now
            def time(self): return self.now + 1000
        clock = Clock()
        calls = []
        class Shell(FixtureSession):
            def run(self, command, **kwargs):
                calls.append(command)
                if command == MEMORY:
                    return MEM
                if command == "show ap active details":
                    clock.now += 60
                if command == "show ap database long":
                    clock.now += 30
                return super().run(command, **kwargs)
        def collect(*args, **kwargs):
            return collect_readings(*args, clock=clock.monotonic, wall=clock.time, **kwargs)

        monitor = DeviceMonitor(lambda *args: None)
        monitor._states["WLC-1"] = {}
        profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        with patch.object(device_monitor, "time", clock), patch.object(device_monitor, "collect_readings", collect):
            result = monitor._poll(profile, Shell(1), Event(), True)
        self.assertEqual(calls[:3], ["show cpuload", "show ap radio-summary", MEMORY])
        self.assertEqual(result["memory"]["data"]["percent"], 60)

    def test_native_rounds_schedule_memory_every_180_seconds_not_every_three_rounds(self):
        class Clock:
            now=100
            def monotonic(self):return self.now
            def time(self):return self.now+1000
        clock=Clock()
        reads=[]
        class Stop:
            rounds=0
            def is_set(self):return self.rounds>=8
            def wait(self,seconds):
                self.rounds+=1
                clock.now+=seconds
        class Shell(FixtureSession):
            def run(self,command,**kwargs):
                if command==MEMORY:
                    reads.append(clock.now)
                    return MEM
                return self.responses[command]
        monitor=DeviceMonitor(lambda *a:None,interval=30)
        monitor._states["WLC-1"]={}
        def collect(*a,**k):
            return collect_readings(*a,clock=clock.monotonic,wall=clock.time,**k)
        with patch.object(device_monitor,"time",clock),patch.object(device_monitor,"collect_readings",collect):
            monitor._poll(DeviceProfile("WLC-1","192.0.2.1","fixture"),Shell(1),Stop(),False)
        self.assertEqual(reads,[100,280])

    def test_memory_detail_only_on_local_grant_and_wlc_summary_omits_units(self):
        from awqm.desktop_web import desktop_server
        from awqm.device_web import DeviceWeb
        from threading import Thread
        from urllib.request import Request,urlopen
        from urllib.error import HTTPError
        from unittest.mock import Mock
        import json,time

        with tempfile.TemporaryDirectory() as tmp:
            profiles=Profiles(Path(tmp))
            memory_state={"status":"parsed","observed_at":int(time.time()),
                          "data":{"unit":"Kb","total":1000,"used":600,"free":400,"percent":60}}
            monitor=Mock()
            monitor.diagnostics=None
            monitor.tray_metadata.return_value=({"id":"WLC-1","memory":memory_state},)
            monitor.state.return_value={"tables":{},"sources":[]}
            profiles.configure_shared("fixture","fixture",False,["192.0.2.1"])
            devices=DeviceWeb(profiles,monitor,core_only=False)
            try:
                with desktop_server(0,settings_token="test-grant",devices=devices) as http:
                    thread=Thread(target=http.serve_forever,daemon=True); thread.start()
                    try:
                        base=f"http://127.0.0.1:{http.server_port}"
                        def post(payload,grant="test-grant"):
                            req=Request(base+"/api/desktop/analysis",json.dumps(payload).encode(),
                                {"Origin":base,"X-AWQM-Settings":grant,"Content-Type":"application/json"})
                            with urlopen(req,timeout=3) as reply:return reply.status,json.load(reply)
                        target={"source":"/api/controller-memory?id=WLC-1"}
                        with self.assertRaises(HTTPError) as cm:
                            post(target,"wrong")
                        self.assertEqual(cm.exception.code,403)
                        status,record=post(target)
                        self.assertEqual(status,200)
                        self.assertEqual(record["data"]["unit"],"Kb")
                        _,list_result=post({"source":"/api/observations/wlcs"})
                        row,=list_result["rows"]
                        self.assertEqual(row["memory"],60)
                        self.assertIsNone(row["planned_maintenance_seconds"])
                        self.assertEqual(row["resource_collection"]["memory_observed_at"],memory_state["observed_at"])
                        self.assertNotIn('"unit"',json.dumps(row))
                        post({"source":"/api/controller-memory/configure","fields":{"id":"WLC-1","enabled":"off"}})
                        self.assertEqual(post(target)[1]["status"],"disabled")
                        self.assertFalse(profiles.memory_enabled(profiles.list()[0]))
                    finally:
                        http.shutdown();thread.join()
            finally:
                devices.close()
