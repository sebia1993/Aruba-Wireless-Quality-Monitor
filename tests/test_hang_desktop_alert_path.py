"""Synthetic parser -> Desktop Hang ledger -> timer -> native alert API."""
from dataclasses import replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.desktop_app import DesktopWindow
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.engine import Engine
from awqm.hang_detection import PassiveMonitor
from awqm.hang_observations import ACTIVE, INVENTORY, RADIO
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.worker import ControllerWorker, PARSERS
from test_aos8 import table


OWNER = "192.0.2.1"


def replies(missing):
    identities = [(f"LAB-AP-{i}", f"192.0.2.{10+i}", f"02:00:00:00:00:{10+i:02x}")
                  for i in range(3)]
    yield INVENTORY, table("AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"],
        [[name, "demo", "535", address, "Up 1d", OWNER, wired]
         for name, address, wired in identities], "Total APs:3")
    yield ACTIVE, table("Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients",
         "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[name, address, "A", "AP:5GHz-HE:44+/18/24/12", "AP:2.4GHz-HE:6/12/20/4"]
         for name, address, _ in identities], "Num APs:3")
    radios = [[name, "demo", "535", address, band, channel, "18/24", "-94/ 91/ 5",
               "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"]
              for i, (name, address, _) in enumerate(identities)
              for band, channel in (("5", "AP:44+"), ("2.4", "AP:6"))
              if band == "5" or i not in missing]
    yield RADIO, table("APs Radios information",
        ["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"],
        radios, f"Total Radios:{len(radios)}")


class DesktopHangAlertPath(TestCase):
    def test_parsed_radio_signal_publishes_only_eligible_unexpired_incident(self):
        tmp = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(Path(tmp) / "observations", recover=False))
        profiles = Profiles(Path(tmp) / "desktop")
        device = DeviceWeb(profiles)
        self.addCleanup(device.close)
        diagnostics = device.operations.diagnostics
        now = [1_800_000_000]
        policy = [HangPolicy(enabled=True, mode="shadow")]
        worker = ControllerWorker("W1", Mock(), clock=lambda: now[0], wall=lambda: now[0], mode="standard")
        worker.session = Mock()
        idle_transport = worker.session
        detector = PassiveMonitor(store, {"W1": OWNER}, lambda: policy[0])
        detector.alert_publish = diagnostics.hang_publish
        engine = Engine([worker], store, site="test", clock=lambda: now[0],
                        wall=lambda: now[0], hang_detector=detector)
        self.addCleanup(engine.close)

        window = object.__new__(DesktopWindow)
        window.dashboard = SimpleNamespace(devices=device)
        window._shutting_down = False
        window.manager = window.panels = window._tray_sync = None
        window._sync_tray = Mock()
        window.tray_icon = Mock(registered=True)
        window.open = Mock()  # native-launch boundary, not a device action

        def round(missing):
            readings = []
            for cmd, body in replies(missing):
                context = ParseContext.from_reply(CliReply(body, ReceiveEvidence(
                    cmd, source="ssh", sequence=now[0], prompt_status="matched")))
                readings.append(worker._record(cmd, "success", PARSERS[cmd](body, context=context),
                    diagnostics=context.diagnostics.to_dict(), run_id=str(now[0])))
            engine._accept_frame("W1", (readings[-1], None, None, None, None, None))
            self.assertFalse(engine.hang_errors)
            now[0] += 60

        os_modules = {name: SimpleNamespace() for name in ("win32event", "win32gui", "win32process")}
        with patch("awqm.hang_roles.confirmed_md", return_value=(OWNER, "synthetic")), \
                patch.dict("sys.modules", os_modules), \
                patch("awqm.device_web.time.time", side_effect=lambda: now[0]):
            device.alerts_enabled = True
            for missing in ((), (), (0,), (0,), (0,), (0,)):
                round(missing)
            # Shadow mode records the incident but does not enqueue a balloon.
            first = store.hang.list_incidents()[0]
            self.assertEqual(first["stage"], "SUSTAINED")
            window.tick()
            window.tray_icon.show_alert.assert_not_called()

            policy[0] = replace(policy[0], mode="alert")
            round((0,))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 1)
            self.assertRegex(window._last_balloon_fragment, r"^hang_incident=[a-f0-9]{32}&ap=$")
            self.assertEqual(window._last_balloon_fragment.split("&", 1)[0].split("=", 1)[1], first["incident_id"])
            window._open_balloon_deep_link()
            window.open.assert_called_once_with(hang_incident=first["incident_id"])
            self.assertIsNone(window._last_balloon_fragment)
            for _ in range(4):
                round((0, 1))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            self.assertNotIn(first["incident_id"], window._last_balloon_fragment)
            round((0, 1))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)

            for _ in range(4):
                round((0, 1, 2))
            now[0] += 1  # step beyond the third notice's 60s TTL
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            device.alerts_enabled = False
            now[0] += 1800
            for _ in range(4):
                round((0, 1, 2))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            self.assertFalse(device._stability_notices)
            self.assertEqual(len(store.hang.list_incidents()), 3)
            self.assertFalse(re.search(r"192\.0\.2\.|02:00:00:|LAB-AP",
                repr(window.tray_icon.show_alert.call_args_list)))
        worker.session_factory.assert_not_called()
        self.assertFalse(any(call[0].startswith("run") for call in idle_transport.mock_calls))

    def test_pause_resume_does_not_replay_pending_hang_notice(self):
        tmp = self.enterContext(TemporaryDirectory())
        device = DeviceWeb(Profiles(Path(tmp) / "desktop"))
        self.addCleanup(device.close)
        profile = DeviceProfile("W1", OWNER, "fixture")
        device.alerts_enabled = True
        device.monitored.add(profile.id)
        with patch("awqm.device_web.time.time", return_value=1_800_000_000), \
                patch.object(device, "_saved", return_value={"W1": profile}), \
                patch.object(device, "_ownership", return_value="idle"), \
                patch.object(device, "_begin_sequence") as resume, \
                patch.object(device, "_record_intervention"), \
                patch.object(device.monitor, "stop_all"):
            self.assertTrue(device._accept_hang_notice({
                "kind": "hang_suspect", "expires_at": 1_800_000_060,
            }))
            self.assertTrue(device._accept_stability_notice("fixture stability"))
            device.toggle_collection_pause()
            device.toggle_collection_pause()
            resume.assert_called_once_with("resume", None, targets=[profile])
            self.assertEqual([event["kind"] for event in device.poll_alerts()], ["ap_stability"])
            self.assertEqual(device.poll_alerts(), [])
