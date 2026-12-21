"""RE-001 (S02) tests: policy-linked display client count aggregation separated from strict RF TTL."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import time
from unittest.mock import patch

from awqm import device_monitor

from awqm.aos8 import associations
from awqm.client_count_aggregation import (
    ASSOCIATION_DISPLAY_GRACE_SECONDS,
    STRICT_RF_ASSOCIATION_TTL_SECONDS,
    evaluate_association_freshness,
    evaluate_client_count_view,
    scheduled_association_window,
)
from awqm.device_monitor import DeviceMonitor
from awqm.diagnostic_view import DiagnosticView
from awqm.engine import Engine
from awqm.local_diagnostics import LocalDiagnostics
from awqm.operations_overview import summarize
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_aos8 import table
from test_device_monitor import Session as MonitorSession, profile as monitor_profile, until


class Clock:
    def __init__(self, start=1000):
        self.t = start

    def now(self):
        return self.t


class HistoryObserver:
    def __init__(self):
        self.claims = set()

    def ingest(self, radios, snapshots, frames, claims, now):
        self.claims = set(claims)


class FakeSession:
    def __init__(self, responses, *, key_bytes=b"synthetic-s02-key"):
        self.responses = dict(responses)
        self.calls = []
        self.closed = False
        self._key = key_bytes

    def open(self):
        self.closed = False

    def run(self, name, timeout=30):
        self.calls.append(name)
        value = self.responses[name]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


def _assoc_table(rows):
    return table(
        "Association Table",
        ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"],
        rows,
        f"Num Clients:{len(rows)}",
    )


def _controller_responses(index, assoc_rows, *, ap_name=None, wired_mac=None, ap_ip=None):
    ap = ap_name or f"AP-{index:02d}"
    ip = ap_ip or f"192.0.2.{10 + index}"
    mac = wired_mac or f"02:00:00:00:{index:02x}:10"
    inv = table(
        "AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
        [[ap, "demo", "535", ip, "Up 1d", "192.0.2.1", "192.0.2.2", mac, f"SN-{index:02d}"]],
        "Total APs:1",
    )
    # Deliberately set Radio active-details client count to 16 (distinct from show ap association).
    act = table(
        "Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients", "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[ap, ip, "A", "AP:5GHz-HE:44+/18/24/12", "AP:2.4GHz-HE:6/12/20/4"]],
        "Num APs:1",
    )
    rf = table(
        "APs Radios information",
        ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"],
        [
            [ap, "demo", "535", ip, "5", "AP:44+", "18/24", "-94/ 30/ 4", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
            [ap, "demo", "535", ip, "2.4", "AP:6", "12/20", "-96/ 20/ 2", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
        ],
        "Total Radios:2",
    )
    # Deliberately set BSS cur-cl = 25 to verify BSS connection sum is never mixed into unique client count.
    bss = table(
        "Aruba AP BSS Table",
        ["bss", "ess", "port", "ip", "phy", "type", "ch/EIRP/max-EIRP", "cur-cl", "ap name", "in-t(s)", "tot-t", "mtu", "acl-state", "acl", "fm"],
        [[f"02:00:00:00:{index:02x}:11", "Demo-Corp-SSID", "N/A", ip, "a-HE", "ap", "44+/18/24", "25", ap, "0", "1d", "1500", "-", "1", "T"]],
        "Num APs:1\nNum Associations:25",
    )
    return {
        "show cpuload": "user 10%, system 10%, idle 80%",
        "show ap radio-summary": rf,
        "show ap database long": inv,
        "show ap active details": act,
        "show ap bss-table": bss,
        "show ap association": _assoc_table(assoc_rows),
        "show version": "ArubaOS (MODEL: Fixture), Version 8.10.0.0",
    }


def _default_assoc_rows(index, count=2):
    ap = f"AP-{index:02d}"
    bssid = f"02:00:00:00:{index:02x}:11"
    return [
        [ap, bssid, f"02:aa:bb:{index:02x}:00:{c:02x}", "y", "y", "Demo-Corp-SSID", "WAB"]
        for c in range(1, count + 1)
    ]


def _drive_workers(workers_list, engine, view, *, ticks=7):
    last_readings = {}
    for _ in range(ticks):
        for w in workers_list:
            reading = w.tick()
            if reading is not None:
                last_readings[w.controller] = reading
    frames = {
        w.controller: engine.observation_frame(w, last_readings.get(w.controller))
        for w in workers_list
        if w.controller in last_readings
    }
    result = engine.pulse(external_frames=frames)
    available = not result.get("storage_error") and not result.get("paused")
    view.publish(
        result,
        engine.published_radios if available else (),
        available=available,
        quality=engine.field_quality,
    )
    return result


class ClientCountAggregationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")

    def _make_cluster(self, count=4, *, mode="standard", clients_per_wlc=2, clock=None, history=None):
        clock = clock or Clock(1000)
        sessions = []
        workers_list = []
        for idx in range(1, count + 1):
            rows = _default_assoc_rows(idx, clients_per_wlc)
            sess = FakeSession(_controller_responses(idx, rows))
            sessions.append(sess)
            workers_list.append(
                ControllerWorker(f"WLC-{idx}", lambda s=sess: s, clock.now, clock.now, mode=mode)
            )
        engine = Engine(
            workers_list,
            self.store,
            clock=clock.now,
            wall=clock.now,
            association_history=history,
        )
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s02")
        return clock, sessions, workers_list, engine, view

    def test_freshness_policy_boundaries_and_clock_skew(self):
        self.assertEqual(ASSOCIATION_DISPLAY_GRACE_SECONDS, 30)
        self.assertEqual(STRICT_RF_ASSOCIATION_TTL_SECONDS, 150)
        self.assertEqual(scheduled_association_window(120), 150)
        self.assertEqual(scheduled_association_window(300), 330)
        self.assertEqual(scheduled_association_window(3000), 3030)
        self.assertEqual(scheduled_association_window(None, mode="standard"), 150)
        self.assertEqual(scheduled_association_window(None, mode="safe"), 330)

        # Standard 120s -> 150s exact boundary.
        self.assertEqual(evaluate_association_freshness(1000, 1150, scheduled_interval=120), (True, "ok", 150))
        self.assertEqual(evaluate_association_freshness(1000, 1151, scheduled_interval=120), (False, "refresh_delayed", 150))
        # Safe / Desktop default 300s -> 330s exact boundary.
        self.assertEqual(evaluate_association_freshness(1000, 1330, scheduled_interval=300), (True, "ok", 330))
        self.assertEqual(evaluate_association_freshness(1000, 1331, scheduled_interval=300), (False, "refresh_delayed", 330))
        # Desktop 600s setting (show ap association = 5 * 600 = 3000s) -> 3030s exact boundary.
        self.assertEqual(evaluate_association_freshness(1000, 4030, scheduled_interval=3000), (True, "ok", 3030))
        self.assertEqual(evaluate_association_freshness(1000, 4031, scheduled_interval=3000), (False, "refresh_delayed", 3030))
        # Missing observation and clock skew (observed_at in the future).
        self.assertEqual(evaluate_association_freshness(None, 1000, scheduled_interval=300), (False, "awaiting_first_collection", 330))
        self.assertEqual(evaluate_association_freshness(1050, 1000, scheduled_interval=300), (False, "clock_skew", 330))

    def test_four_wlc_lifecycle_full_partial_zero_and_recovery(self):
        clock, sessions, wlcs, engine, view = self._make_cluster(4, mode="standard", clients_per_wlc=2)

        # 1) 4/4 full coverage -> 8 unique active clients.
        _drive_workers(wlcs, engine, view)
        ov = summarize(view, {}, source="service")
        cc = ov["client_count"]
        self.assertEqual(cc["mode"], "full")
        self.assertEqual(cc["reason"], "ok")
        self.assertEqual(cc["full"]["active_clients"], 8)
        self.assertEqual(cc["full"]["coverage"], 4)
        self.assertEqual(cc["full"]["expected_controllers"], 4)
        self.assertIsNone(cc["partial"]["active_clients"])
        self.assertEqual(cc["last_full_success"]["active_clients"], 8)
        self.assertFalse(cc["last_full_success"]["stale"])
        self.assertEqual(ov["kpis"]["clients"], 8)

        # 2) 3/4 partial coverage (WLC-4 fails association parse) -> NEVER expose 6 as full or kpis.clients.
        clock.t = 1120
        sessions[3].responses["show ap association"] = "incomplete association output"
        wlcs[3].schedule.due["show ap association"] = 0
        for w in wlcs[:3]:
            w.schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=4)
        ov_partial = summarize(view, {}, source="service")
        cc_partial = ov_partial["client_count"]
        self.assertEqual(cc_partial["mode"], "partial")
        self.assertEqual(cc_partial["reason"], "partial_coverage")
        self.assertIsNone(ov_partial["kpis"]["clients"])
        self.assertIsNone(cc_partial["full"]["active_clients"])
        self.assertEqual(cc_partial["partial"]["active_clients"], 6)
        self.assertEqual(cc_partial["partial"]["coverage"], 3)
        self.assertEqual(cc_partial["partial"]["expected_controllers"], 4)
        self.assertEqual(cc_partial["partial"]["observed_controllers"], ["WLC-1", "WLC-2", "WLC-3"])
        self.assertEqual([m["controller"] for m in cc_partial["partial"]["missing_controllers"]], ["WLC-4"])
        self.assertEqual(cc_partial["partial"]["missing_controllers"][0]["status"], "failed")
        self.assertEqual(cc_partial["last_full_success"]["active_clients"], 8)
        self.assertTrue(cc_partial["last_full_success"]["stale"])

        # 3) 0/4 coverage (all 4 WLCs expire beyond 150s without new poll) -> stale_last_full retains 8.
        clock.t = 1300
        result_zero = engine.pulse(external_frames={})
        view.publish(result_zero, engine.published_radios, available=True, quality=engine.field_quality)
        ov_zero = summarize(view, {}, source="service")
        cc_zero = ov_zero["client_count"]
        self.assertEqual(cc_zero["mode"], "stale_last_full")
        self.assertIsNone(ov_zero["kpis"]["clients"])
        self.assertIsNone(cc_zero["full"]["active_clients"])
        self.assertIsNone(cc_zero["partial"]["active_clients"])
        self.assertEqual(cc_zero["last_full_success"]["active_clients"], 8)
        self.assertTrue(cc_zero["last_full_success"]["stale"])
        self.assertEqual(len(cc_zero["partial"]["missing_controllers"]), 4)

        # 4) Recovery back to 4/4 (WLC-4 recovers with 3 clients -> new total 9).
        clock.t = 1320
        sessions[3].responses["show ap association"] = _assoc_table(_default_assoc_rows(4, count=3))
        for w in wlcs:
            w.schedule.due["show ap association"] = 0
            w.schedule.due["show cpuload"] = 0
        _drive_workers(wlcs, engine, view, ticks=5)
        ov_rec = summarize(view, {}, source="service")
        cc_rec = ov_rec["client_count"]
        self.assertEqual(cc_rec["mode"], "full")
        self.assertEqual(ov_rec["kpis"]["clients"], 9)
        self.assertEqual(cc_rec["full"]["active_clients"], 9)
        self.assertEqual(cc_rec["last_full_success"]["active_clients"], 9)
        self.assertFalse(cc_rec["last_full_success"]["stale"])

        # 5) Between-pulse read-time expiry guard: WLC-4 had an older timestamp and expires while
        #    publication is still <= 20s fresh -> refuse to reuse stale 4-WLC merged cohort as 3-WLC total.
        clock.t = 1440
        for w in wlcs[:3]:
            w.schedule.due["show ap association"] = 0
        wlcs[3].schedule.due["show ap association"] = float("inf")
        _drive_workers(wlcs, engine, view, ticks=4)
        # At t=1465, publish while all 4 are still fresh (WLC-4 observed_at=1320, age=145 <= 150).
        clock.t = 1465
        res_465 = engine.pulse(external_frames={})
        view.publish(res_465, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 9)
        # At t=1475 (published_at=1465 -> pub age 10s <= 20s, but WLC-4 age=155 > 150!):
        clock.t = 1475
        ov_between = summarize(view, {}, source="service")
        self.assertEqual(ov_between["client_count"]["mode"], "stale_last_full")
        self.assertIsNone(ov_between["kpis"]["clients"])
        self.assertIsNone(ov_between["client_count"]["partial"]["active_clients"])
        self.assertEqual(ov_between["client_count"]["last_full_success"]["active_clients"], 9)

    def test_normal_zero_clients_distinct_from_unavailable(self):
        clock, _sessions, wlcs, engine, view = self._make_cluster(4, mode="safe", clients_per_wlc=0)

        # Before first collection: unavailable (None), NEVER 0.
        res_init = engine.pulse(external_frames={})
        view.publish(res_init, engine.published_radios, available=True, quality=engine.field_quality)
        ov_init = summarize(view, {}, source="service")
        self.assertEqual(ov_init["client_count"]["mode"], "unavailable")
        self.assertEqual(ov_init["client_count"]["reason"], "awaiting_first_collection")
        self.assertIsNone(ov_init["kpis"]["clients"])
        self.assertIsNone(ov_init["client_count"]["full"]["active_clients"])
        self.assertIsNone(ov_init["client_count"]["last_full_success"])

        # After 4/4 valid empty association tables: full with exact integer 0!
        _drive_workers(wlcs, engine, view)
        ov_zero = summarize(view, {}, source="service")
        self.assertEqual(ov_zero["client_count"]["mode"], "full")
        self.assertEqual(ov_zero["kpis"]["clients"], 0)
        self.assertEqual(ov_zero["client_count"]["full"]["active_clients"], 0)
        self.assertEqual(ov_zero["client_count"]["full"]["coverage"], 4)
        self.assertEqual(ov_zero["client_count"]["last_full_success"]["active_clients"], 0)
        self.assertFalse(ov_zero["client_count"]["last_full_success"]["stale"])

    def test_safe_300s_survives_151_to_330_while_rf_alignment_stays_strict_150(self):
        history = HistoryObserver()
        clock, _sessions, wlcs, engine, view = self._make_cluster(4, mode="safe", clients_per_wlc=2, history=history)
        _drive_workers(wlcs, engine, view)

        # t=1000: both display and strict RF alignment succeed.
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 8)
        self.assertEqual(len(history.claims), 8)

        # t=1150 (150s boundary): both still fresh.
        clock.t = 1150
        res_150 = engine.pulse(external_frames={})
        view.publish(res_150, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 8)
        self.assertTrue(all(w.snapshot() is not None and w.snapshot().associations is not None for w in wlcs))
        self.assertEqual(len(history.claims), 8)

        # t=1151 and t=1299 (between 5-minute polls, >150s!):
        # Strict RF contract MUST drop associations (>150s), while display client count MUST stay 8!
        for t in (1151, 1299, 1330):
            clock.t = t
            res = engine.pulse(external_frames={})
            view.publish(res, engine.published_radios, available=True, quality=engine.field_quality)
            self.assertTrue(all(w.snapshot() is None or w.snapshot().associations is None for w in wlcs))
            self.assertEqual(len(history.claims), 0)
            ov = summarize(view, {}, source="service")
            self.assertEqual(ov["client_count"]["mode"], "full")
            self.assertEqual(ov["kpis"]["clients"], 8)
            self.assertEqual(ov["client_count"]["full"]["active_clients"], 8)

        # t=1331 (300s + 30s grace exceeded): display expires to stale_last_full.
        clock.t = 1331
        res_331 = engine.pulse(external_frames={})
        view.publish(res_331, engine.published_radios, available=True, quality=engine.field_quality)
        ov_331 = summarize(view, {}, source="service")
        self.assertEqual(ov_331["client_count"]["mode"], "stale_last_full")
        self.assertIsNone(ov_331["kpis"]["clients"])
        self.assertEqual(ov_331["client_count"]["last_full_success"]["active_clients"], 8)
        self.assertTrue(ov_331["client_count"]["last_full_success"]["stale"])
        self.assertTrue(all(c["reason"] == "refresh_delayed" for c in ov_331["client_count"]["controllers"]))

    def test_desktop_600s_interval_device_monitor_and_local_diagnostics_e2e(self):
        # 1) Real DeviceMonitor(interval=600) + LocalDiagnostics verifies 3000s (5*600) sync end-to-end.
        class _DesktopSession(MonitorSession):
            def run(self, name, **kwargs):
                if name not in self.responses and name != "show ap debug client-stats":
                    self.calls.append(name)
                    return "% Invalid input detected"
                return super().run(name, **kwargs)

        p = monitor_profile(60)
        desk_root = self.root / "desktop-600" / "data"
        diag = LocalDiagnostics(desk_root, profiles=lambda: [p])
        shell = _DesktopSession()
        mon = DeviceMonitor(lambda *a, **kw: shell, interval=600, diagnostics=diag)
        self.addCleanup(mon.close)
        # Let the first publication reflect the intentionally uncollected
        # Association data, then drive the next 600s slot using simulated time.
        offset = 0
        clock = SimpleNamespace(monotonic=lambda:time.monotonic()+offset,time=time.time)
        with patch.object(device_monitor,"time",clock):
            mon.start(p, "fixture")
            until(lambda: mon.state(p.id)["observed_at"] is not None)
            self.assertEqual(diag.view().page()["client_count"]["mode"],"unavailable")
            self.assertNotIn("show ap association",shell.calls)
            offset = 601
            self.assertEqual(mon.request_poll(p.id),"requested")
            until(lambda: diag.view().page()["client_count"]["mode"] == "full")
            # Wait for the same completed poll in the public monitor snapshot.
            def association_source():
                return next((source for source in mon.state(p.id).get("sources", ())
                             if source["command"] == "show ap association"
                             and source["status"] == "parsed"
                             and source["scheduled_at"] is not None), None)
            until(association_source)
            nominal = association_source()["period_seconds"]
        page = diag.view().page()
        cc = page["client_count"]
        expected_active = len({r["client_mac"] for r in associations(shell.responses["show ap association"]) if r["active"]})
        self.assertEqual(cc["full"]["active_clients"], expected_active)
        self.assertGreater(expected_active, 0)
        self.assertEqual(len(cc["controllers"]), 1)
        controller = cc["controllers"][0]
        self.assertEqual(nominal, 3000)
        self.assertIsNotNone(controller["next_due_at"])
        # The configured period is exact. The real next slot is anchored to
        # round start, while the observation is timestamped at reply completion.
        # Their integer timestamps may straddle a second even with fast replay.
        assigned_interval = controller["next_due_at"] - controller["last_success_at"]
        self.assertIn(assigned_interval, (2999, 3000))
        self.assertEqual(controller["scheduled_interval"], assigned_interval)
        self.assertEqual(controller["freshness_window_seconds"],
                         assigned_interval + ASSOCIATION_DISPLAY_GRACE_SECONDS)
        mon.stop(p.id)
        until(lambda: mon.ownership_state() == "idle")

        # 2) Deterministic clock check across 3030s boundary for 600s desktop interval.
        clock, _sessions, wlcs, engine, view = self._make_cluster(1, mode="safe", clients_per_wlc=2)
        wlcs[0].sync_desktop_observation(
            schedule={"show ap association": {"interval": 3000, "next_due_at": 4000}}
        )
        _drive_workers(wlcs, engine, view)
        # t=4030 (age 3030s): still fresh.
        clock.t = 4030
        res_ok = engine.pulse(external_frames={})
        view.publish(res_ok, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertEqual(summarize(view, {}, source="desktop")["kpis"]["clients"], 2)
        self.assertEqual(summarize(view, {}, source="desktop")["client_count"]["controllers"][0]["freshness_window_seconds"], 3030)
        # t=4031 (age 3031s): expired.
        clock.t = 4031
        res_exp = engine.pulse(external_frames={})
        view.publish(res_exp, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertIsNone(summarize(view, {}, source="desktop")["kpis"]["clients"])
        self.assertEqual(summarize(view, {}, source="desktop")["client_count"]["mode"], "stale_last_full")

        # 3) Desktop CPU >= 70% protection hold sets show ap association status to protection_withheld.
        p_cpu = monitor_profile(61)
        cpu_root = self.root / "desktop-cpu" / "data"
        diag_cpu = LocalDiagnostics(cpu_root, profiles=lambda: [p_cpu])
        shell_cpu = MonitorSession()
        shell_cpu.responses["show cpuload"] = "user 70%, system 10%, idle 20%"
        mon_cpu = DeviceMonitor(lambda *a, **kw: shell_cpu, interval=60, diagnostics=diag_cpu)
        self.addCleanup(mon_cpu.close)
        mon_cpu.start(p_cpu, "fixture")
        until(lambda: mon_cpu.state(p_cpu.id)["observed_at"] is not None)
        cpu_cc = diag_cpu.view().page()["client_count"]
        self.assertEqual(cpu_cc["mode"], "unavailable")
        self.assertEqual(cpu_cc["controllers"][0]["status"], "protection_withheld")
        self.assertEqual(cpu_cc["controllers"][0]["reason"], "cpu_protection")
        mon_cpu.stop(p_cpu.id)
        until(lambda: mon_cpu.ownership_state() == "idle")

    def test_ap_identification_failure_does_not_drop_client_count(self):
        clock = Clock(1000)
        # WLC-1 is completely normal; WLC-2 fails show ap active details (so worker.snapshot() is None!).
        s1 = FakeSession(_controller_responses(1, _default_assoc_rows(1, 2)))
        r2 = _controller_responses(2, _default_assoc_rows(2, 3))
        r2["show ap active details"] = "corrupted active details output"
        s2 = FakeSession(r2)
        w1 = ControllerWorker("WLC-1", lambda: s1, clock.now, clock.now, mode="safe")
        w2 = ControllerWorker("WLC-2", lambda: s2, clock.now, clock.now, mode="safe")
        engine = Engine([w1, w2], self.store, clock=clock.now, wall=clock.now)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s02")

        res = _drive_workers([w1, w2], engine, view)
        # WLC-2 has no valid AP/Radio snapshot, yet unique client total across 2/2 WLCs is intact (2 + 3 = 5)!
        self.assertIsNone(w2.snapshot())
        self.assertEqual(res["coherent_controllers"], 1)
        self.assertEqual(res["mapped_radios"], 2)
        ov = summarize(view, {}, source="service")
        self.assertEqual(ov["client_count"]["mode"], "full")
        self.assertEqual(ov["client_count"]["full"]["coverage"], 2)
        self.assertEqual(ov["client_count"]["full"]["active_clients"], 5)
        self.assertEqual(ov["kpis"]["clients"], 5)

    def test_cross_wlc_duplicate_and_conflicting_roaming_clients(self):
        history = HistoryObserver()
        clock = Clock(1000)
        shared_mac = "02:cc:dd:ee:00:01"
        roaming_mac = "02:cc:dd:ee:00:99"
        rows_1 = [
            ["AP-01", "02:00:00:00:01:11", shared_mac, "y", "y", "Demo-Corp-SSID", "WAB"],
            ["AP-01", "02:00:00:00:01:11", roaming_mac, "y", "y", "Demo-Corp-SSID", "WAB"],
            ["AP-01", "02:00:00:00:01:11", "02:cc:dd:ee:00:02", "y", "y", "Demo-Corp-SSID", "WAB"],
        ]
        # WLC-2 reports shared_mac on SAME (AP-01, bssid, ssid) -> duplicate (count once);
        # roaming_mac on DIFFERENT (AP-02, bssid) -> conflict (withheld, counted in conflicting_clients).
        rows_2 = [
            ["AP-01", "02:00:00:00:01:11", shared_mac, "y", "y", "Demo-Corp-SSID", "WAB"],
            ["AP-02", "02:00:00:00:02:11", roaming_mac, "y", "y", "Demo-Corp-SSID", "WAB"],
            ["AP-02", "02:00:00:00:02:11", "02:cc:dd:ee:00:03", "y", "y", "Demo-Corp-SSID", "WAB"],
        ]
        s1 = FakeSession(_controller_responses(1, rows_1))
        s2 = FakeSession(_controller_responses(2, rows_2))
        w1 = ControllerWorker("WLC-1", lambda: s1, clock.now, clock.now, mode="standard")
        w2 = ControllerWorker("WLC-2", lambda: s2, clock.now, clock.now, mode="standard")
        engine = Engine([w1, w2], self.store, clock=clock.now, wall=clock.now, association_history=history)
        self.addCleanup(engine.close)
        view = DiagnosticView(self.store, clock.now, key=b"fixture-s02")

        res = _drive_workers([w1, w2], engine, view)
        # Unique non-conflicting: shared_mac, :02, :03 -> 3 active; roaming_mac -> 1 conflict.
        self.assertEqual(res["active_clients"], 3)
        self.assertEqual(res["client_conflicts"], 1)
        self.assertIn(shared_mac, history.claims)
        self.assertNotIn(roaming_mac, history.claims)

        page = view.page()
        ov = summarize(view, {}, source="service")
        self.assertEqual(ov["kpis"]["clients"], 3)
        self.assertEqual(ov["client_count"]["full"]["active_clients"], 3)
        self.assertEqual(ov["client_count"]["full"]["conflicting_clients"], 1)

        # Privacy invariant: zero client MACs, BSSIDs, or SSIDs in Engine.last_result["client_count"], page, or overview.
        serialized = json.dumps(
            {
                "engine": res["client_count"],
                "page": page["client_count"],
                "overview": ov["client_count"],
            },
            ensure_ascii=False,
        )
        for secret in (shared_mac, roaming_mac, "02:cc:dd:ee:00:02", "02:00:00:00:01:11", "Demo-Corp-SSID"):
            self.assertNotIn(secret, serialized)

    def test_parse_error_partial_permission_cpu_protection_reconnect_pause_and_pub_expiry(self):
        clock, sessions, wlcs, engine, view = self._make_cluster(2, mode="standard", clients_per_wlc=2)
        _drive_workers(wlcs, engine, view)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 4)

        # 1) Partial parse (dropped malformed row) -> failed/partial on WLC-2, partial coverage 1/2.
        clock.t = 1125
        partial_assoc = _assoc_table(
            [
                ["AP-02", "02:00:00:00:02:11", "02:aa:bb:02:00:01", "y", "y", "Demo-Corp-SSID", "WAB"],
                ["AP-02", "02:00:00:00:02:11", "NOT-A-MAC", "y", "y", "Demo-Corp-SSID", "WAB"],
            ]
        )
        sessions[1].responses["show ap association"] = partial_assoc
        for w in wlcs:
            w.schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=4)
        ov_part = summarize(view, {}, source="service")
        self.assertEqual(ov_part["client_count"]["mode"], "partial")
        self.assertIsNone(ov_part["kpis"]["clients"])
        self.assertEqual(ov_part["client_count"]["partial"]["active_clients"], 2)
        w2_item = next(c for c in ov_part["client_count"]["controllers"] if c["controller"] == "WLC-2")
        self.assertEqual(w2_item["status"], "failed")
        self.assertEqual(w2_item["reason"], "partial")

        # 2) Permission denied on WLC-2.
        clock.t = 1135
        sessions[1].responses["show ap association"] = "% Authorization failed."
        wlcs[1].schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=3)
        ov_perm = summarize(view, {}, source="service")
        w2_perm = next(c for c in ov_perm["client_count"]["controllers"] if c["controller"] == "WLC-2")
        self.assertEqual(w2_perm["status"], "permission_denied")
        self.assertEqual(w2_perm["reason"], "permission_denied")

        # Re-enable WLC-2 cleanly for CPU protection, reconnect, pause, and pub expiry tests.
        wlcs[1].disabled.discard("show ap association")
        sessions[1].responses["show ap association"] = _assoc_table(_default_assoc_rows(2, 2))
        clock.t = 1145
        for w in wlcs:
            w.schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=4)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 4)

        # 3) CPU protection skip on WLC-2 (service critical CPU >= 80%).
        clock.t = 1270
        sessions[1].responses["show cpuload"] = "user 82%, system 5%, idle 13%"
        wlcs[1].schedule.due["show cpuload"] = 0
        wlcs[1].schedule.due["show ap association"] = 0
        wlcs[0].schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=4)
        ov_cpu = summarize(view, {}, source="service")
        self.assertEqual(ov_cpu["client_count"]["mode"], "partial")
        self.assertEqual(ov_cpu["client_count"]["partial"]["active_clients"], 2)
        w2_cpu = next(c for c in ov_cpu["client_count"]["controllers"] if c["controller"] == "WLC-2")
        self.assertEqual(w2_cpu["status"], "protection_withheld")
        self.assertEqual(w2_cpu["reason"], "cpu_protection")

        # Recover CPU (3 distinct normal samples required by critical protection hysteresis) & full coverage.
        sessions[1].responses["show cpuload"] = "user 10%, system 10%, idle 80%"
        for t in (1520, 1550, 1580):
            clock.t = t
            for w in wlcs:
                w.schedule.due["show cpuload"] = 0
                w.schedule.due["show ap association"] = 0
            _drive_workers(wlcs, engine, view, ticks=4)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 4)

        # 4) Reconnect (generation bump invalidates prior association session on WLC-2).
        prior_gen = wlcs[1].generation
        wlcs[1].close()
        wlcs[1].next_connect = clock.t
        clock.t = 1585
        # Reconnect and run only show cpuload (not yet show ap association).
        wlcs[1].schedule.due["show cpuload"] = 0
        wlcs[1].schedule.due["show ap association"] = clock.t + 60
        reading = wlcs[1].tick()
        res_rec = engine.pulse(external_frames={"WLC-2": engine.observation_frame(wlcs[1], reading)})
        view.publish(res_rec, engine.published_radios, available=True, quality=engine.field_quality)
        self.assertGreater(wlcs[1].generation, prior_gen)
        ov_reconn = summarize(view, {}, source="service")
        self.assertEqual(ov_reconn["client_count"]["mode"], "partial")
        self.assertEqual(ov_reconn["client_count"]["partial"]["active_clients"], 2)
        w2_reconn = next(c for c in ov_reconn["client_count"]["controllers"] if c["controller"] == "WLC-2")
        self.assertEqual(w2_reconn["status"], "delayed")
        self.assertEqual(w2_reconn["reason"], "session_reconnected")

        # 5) Collection pause retains last_full_success while withdrawing live full total.
        engine.paused = True
        res_pause = engine.pulse(external_frames={})
        view.publish(res_pause, (), available=False)
        ov_pause = summarize(view, {}, source="service")
        self.assertEqual(ov_pause["client_count"]["mode"], "stale_last_full")
        self.assertIsNone(ov_pause["kpis"]["clients"])
        self.assertEqual(ov_pause["client_count"]["last_full_success"]["active_clients"], 4)
        self.assertTrue(ov_pause["client_count"]["last_full_success"]["stale"])
        engine.paused = False

        # 6) Publication expiry (>20s without republish) moves to stale_last_full with publication_expired.
        clock.t = 1590
        wlcs[1].schedule.due["show ap association"] = 0
        _drive_workers(wlcs, engine, view, ticks=4)
        self.assertEqual(summarize(view, {}, source="service")["kpis"]["clients"], 4)
        clock.t = 1611
        ov_pub = summarize(view, {}, source="service")
        self.assertEqual(ov_pub["client_count"]["mode"], "stale_last_full")
        self.assertEqual(ov_pub["client_count"]["reason"], "publication_expired")
        self.assertIsNone(ov_pub["kpis"]["clients"])
        self.assertEqual(ov_pub["client_count"]["last_full_success"]["active_clients"], 4)

    def test_filtered_scope_and_bss_count_separation(self):
        clock, _sessions, wlcs, engine, view = self._make_cluster(2, mode="safe", clients_per_wlc=2)
        _drive_workers(wlcs, engine, view)

        # Unfiltered: 4 unique active clients (NOT 25+25=50 from BSS cur-cl, NOT 16+16=32 from active details).
        ov_all = summarize(view, {}, source="service")
        self.assertTrue(ov_all["client_count"]["bss_count_distinct"])
        self.assertEqual(ov_all["client_count"]["basis"], "unique_active_client_macs_from_association")
        self.assertEqual(ov_all["kpis"]["clients"], 4)

        # Single WLC filter on 2-WLC cluster: scope holds WLC-1 count (2), kpis.clients stays None (not full total).
        ov_single = summarize(view, {"controller": "WLC-1"}, source="service")
        cc_single = ov_single["client_count"]
        self.assertEqual(cc_single["mode"], "partial")
        self.assertEqual(cc_single["scope"]["kind"], "single_controller")
        self.assertEqual(cc_single["scope"]["controller"], "WLC-1")
        self.assertEqual(cc_single["scope"]["active_clients"], 2)
        self.assertIsNone(cc_single["full"]["active_clients"])
        self.assertIsNone(cc_single["partial"]["active_clients"])
        self.assertIsNone(ov_single["kpis"]["clients"])
        self.assertEqual([c["controller"] for c in cc_single["controllers"]], ["WLC-1"])

        # Unsupported filters (band, q, freshness, risk_status, inventory_ip, ap_group) -> scope_unsupported + reason.
        for filt, key in (
            ({"band": "5GHz"}, "band"),
            ({"q": "AP-01"}, "q"),
            ({"freshness": "observed"}, "freshness"),
            ({"risk_status": "UNKNOWN"}, "risk_status"),
        ):
            ov_f = summarize(view, filt, source="service")
            cc_f = ov_f["client_count"]
            self.assertEqual(cc_f["mode"], "scope_unsupported")
            self.assertEqual(cc_f["reason"], "filter_not_supported_for_unique_clients")
            self.assertEqual(cc_f["scope"]["kind"], "unsupported_filter")
            self.assertIn(key, cc_f["scope"]["unsupported_filters"])
            self.assertIsNone(ov_f["kpis"]["clients"])

        # Also verify inventory_ip / ap_group direct view.page() scope_unsupported handling.
        page_ip = view.page(inventory_ip="192.0.2.11")
        self.assertEqual(page_ip["client_count"]["mode"], "scope_unsupported")
        self.assertIn("inventory_ip", page_ip["client_count"]["scope"]["unsupported_filters"])
        page_grp = view.page(ap_group="demo")
        self.assertEqual(page_grp["client_count"]["mode"], "scope_unsupported")
        self.assertIn("ap_group", page_grp["client_count"]["scope"]["unsupported_filters"])

    def test_legacy_publish_fallback_without_client_count_state(self):
        # Full legacy publish (e.g. synthetic overview fixture without Engine client_count state).
        full_cc = evaluate_client_count_view(
            None,
            {"available": True, "published_at": 1000, "expected_controllers": 2, "association_coverage": 2, "active_clients": 102, "client_conflicts": 0},
            1005,
        )
        self.assertEqual(full_cc["mode"], "full")
        self.assertEqual(full_cc["full"]["active_clients"], 102)
        self.assertTrue(full_cc["bss_count_distinct"])

        # Partial legacy publish must never put partial total into full.active_clients.
        part_cc = evaluate_client_count_view(
            None,
            {"available": True, "published_at": 1000, "expected_controllers": 4, "association_coverage": 3, "active_clients": 75, "client_conflicts": 1},
            1005,
        )
        self.assertEqual(part_cc["mode"], "partial")
        self.assertIsNone(part_cc["full"]["active_clients"])
        self.assertEqual(part_cc["partial"]["active_clients"], 75)


if __name__ == "__main__":
    unittest.main()
