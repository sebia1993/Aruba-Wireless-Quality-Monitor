"""Synthetic desktop role boundaries and cross-cycle aggregation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import Mock

from awqm.device_monitor import ACTIVE, CPU, MEMORY, RADIO, DeviceMonitor
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.diagnostic_view import DiagnosticView
from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_overview import summarize
from awqm.rf_rollup import compute_group_client_peak
from awqm.storage import Store
from awqm.tray_status import LocalTraySnapshot, TrayInput, derive_tray_presentation
from test_cluster_load_distribution import _DesktopClusterShell
from tools.fixtures.fixture_session import FixtureSession


class _OneRound(Event):
    def wait(self, timeout=None):
        if timeout and timeout > 1:
            self.set()
        return super().wait(timeout)


class DeviceRoleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = Profiles(self.root)
        self.addresses = ["192.0.2.1", "192.0.2.2"]
        self.configure(self.addresses)
        self.mm, self.wlc = self.profiles.list()
        self.profiles.set_device_role(self.mm, "mm")

    def configure(self, addresses):
        self.profiles.configure_shared("fixture", "fixture", False, addresses)

    def test_removed_role_does_not_follow_an_address_or_reused_slot(self):
        self.configure(self.addresses[::-1])
        self.assertEqual(self.profiles.device_role(self.mm), "mm")
        self.configure([self.wlc.host])
        self.assertEqual(self.profiles.device_roles(), {})
        self.configure(self.addresses)
        self.assertEqual(self.profiles.device_role(self.mm), "wlc")
        self.profiles.set_device_role(self.mm, "mm")
        self.profiles.remove(self.mm.id)
        self.profiles.save(self.mm, "", False)
        self.assertEqual(self.profiles.device_role(self.mm), "wlc")
        self.profiles.set_device_role(self.mm, "mm")
        self.profiles.save(DeviceProfile(self.mm.id, "192.0.2.3", "fixture"), "", False)
        self.assertEqual(self.profiles.device_roles(), {})

    def test_resource_only_poll_suppresses_supplemental_cluster_and_unknown_role(self):
        diag = LocalDiagnostics(self.root / "data", profiles=self.profiles.list, core_only=True)
        diag.open_writer(self.mm)
        self.addCleanup(diag.close_writer)
        for policy in (self.profiles.device_role, Mock(side_effect=RuntimeError("role unavailable"))):
            shell = _DesktopClusterShell({CPU: "user 10%, system 10%, idle 80%"})
            monitor = DeviceMonitor(diagnostics=diag, role_policy=policy)
            monitor._states[self.mm.id] = {}
            monitor._poll(self.mm, shell, _OneRound(), once=False)
            self.assertEqual(shell.calls, [CPU, MEMORY])
            sources = monitor.state(self.mm.id)["sources"]
            self.assertEqual([entry["command"] for entry in sources], [CPU, MEMORY])

    def test_preflight_respects_saved_role_and_failed_lookup(self):
        for profile, policy, wireless in (
            (self.mm, self.profiles.device_role, False),
            (self.wlc, self.profiles.device_role, True),
            (self.mm, Mock(side_effect=OSError()), False),
        ):
            shell = FixtureSession(1)
            shell.run = Mock(wraps=shell.run)
            monitor = DeviceMonitor(lambda *a, **kw: shell, role_policy=policy)
            try:
                result = monitor.start(profile, "fixture", once=True, probe=True, preflight=True)
                self.assertEqual(result.result(5), "success")
                commands = [call.args[0] for call in shell.run.call_args_list]
                self.assertEqual(commands, ["show hostname", CPU] + ([RADIO, ACTIVE] if wireless else []))
                if not wireless:
                    row = monitor.state(profile.id)["preflight"]
                    self.assertEqual((row["radio"], row["active"]), ("not_run", "not_run"))
            finally:
                monitor.close()

    def test_cpu_protection_is_visible_without_a_held_memory_command_and_clears_on_recovery(self):
        monitor = DeviceMonitor(role_policy=self.profiles.device_role, memory_policy=lambda _: False)
        self.addCleanup(monitor.close)
        monitor._states[self.mm.id] = {"running": True, "connection": "SSH 인증 성공"}
        shell = _DesktopClusterShell({})
        for percent, reason in ((69, "healthy"), (70, "cpu_protection"), (80, "cpu_protection"),
                                (None, "parse_error"), (10, "healthy")):
            with self.subTest(percent=percent):
                shell.responses[CPU] = ("invalid" if percent is None else
                                        f"user {percent}%, system 0%, idle {100-percent}%")
                monitor._poll(self.mm, shell, _OneRound(), once=False)
                devices = monitor.tray_state([self.mm.id])["devices"]
                state = devices[0]
                counts = state["command_summary"]
                self.assertEqual((counts["ok"], counts["active"], counts["held"]), (int(percent is not None), 1, 0))
                tray = derive_tray_presentation(TrayInput(
                    local=LocalTraySnapshot(monitored_ids=(self.mm.id,), devices=devices), now=time.time()))
                self.assertEqual(tray.reason_code, reason)
                self.assertEqual(tray.healthy_count, int(reason == "healthy"))
                if reason == "healthy":
                    self.assertEqual((state["observation"], tray.icon_key), ("정상 관측", "ok"))
                else:
                    self.assertEqual(tray.icon_key, "warning")
                    self.assertNotIn("수집 정상", tray.tooltip)
                    self.assertIsNone(tray.all_healthy_at)
                    if reason == "cpu_protection":
                        self.assertIn("CPU 보호", state["status"])
                        self.assertIn("CPU 보호", state["observation"])
                        self.assertIn("CPU 보호", tray.summary)
        self.assertEqual(shell.calls, [CPU] * 5)

    def test_mm_and_wlc_cpu_holds_and_command_failures_cannot_be_healthy(self):
        monitor = DeviceMonitor(role_policy=self.profiles.device_role)
        self.addCleanup(monitor.close)
        devices = []
        for profile in (self.mm, self.wlc):
            monitor._states[profile.id] = {"running": True}
            shell = _DesktopClusterShell({CPU: "user 70%, system 0%, idle 30%"})
            monitor._poll(profile, shell, _OneRound(), once=False)
            devices.append(monitor.tray_state([profile.id])["devices"][0])
            self.assertEqual(shell.calls, [CPU])
            self.assertGreater(devices[-1]["command_summary"]["held"], 0)
        ids = (self.mm.id, self.wlc.id)
        tray = derive_tray_presentation(TrayInput(
            local=LocalTraySnapshot(monitored_ids=ids, devices=tuple(devices)), now=time.time()))
        self.assertEqual((tray.icon_key, tray.reason_code, tray.issue_count), ("warning", "cpu_protection", 2))

    def test_overview_retains_mm_card_but_excludes_it_from_wlc_scope(self):
        ids = (self.mm.id, self.wlc.id)
        with Store(self.root / "data", mode="diagnostic") as store:
            view = DiagnosticView(store, lambda: 2000, selected_controllers=ids)
            view.publish({"expected_controllers": 2, "coherent_controllers": 0, "mapped_radios": 0}, ())
            for filters, count in (({}, 1), ({"controller": self.mm.id}, 0), ({"controller": self.wlc.id}, 1)):
                result = summarize(view, filters, source="desktop", registered_controllers=ids,
                                   controller_status=[{"id": self.mm.id, "device_role": "mm"}, {"id": self.wlc.id}])
                self.assertEqual([row["id"] for row in result["controllers"]], list(ids))
                self.assertEqual(result["kpis"]["wlcs"], count)
                self.assertEqual(result["expected_controllers"], 1)
                self.assertEqual(result["radio_observation"]["controllers"]["denominator"], count)
                self.assertEqual(result["operator_integrated_summary"]["wlc"] or 0, count)


class GroupPeakTests(unittest.TestCase):
    def test_concurrent_peak_never_pairs_staggered_samples_from_adjacent_rounds(self):
        samples = [[1001, "A", 44, 40, 1], [1000, "B", 44, 10, 1],
                   [1121, "A", 44, 15, 1], [1120, "B", 44, 40, 1]]
        peak = compute_group_client_peak(samples, expected_members=2)
        self.assertEqual((peak["status"], peak["max"], peak["at"]), ("complete", 55, 1120))
