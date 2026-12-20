import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import paramiko

from awqm.device_monitor import DeviceMonitor, _ObservationHistory, _time_string
from awqm.diagnostic import collect_readings
from awqm.device_profiles import DeviceProfile, DeviceShellUnavailable, HostKeyMismatch
from awqm.collector import HostKeyUnapproved
from tools.fixtures.fixture_session import FixtureSession, table
from awqm.ssh_shell import ShellSession


def profile(number=1):
    return DeviceProfile(f"WLC-{number}", f"192.0.2.{number}", "readonly")


def until(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("worker did not reach the expected state")
        time.sleep(.005)


class Session(FixtureSession):
    def __init__(self, index=1):
        super().__init__(index)
        self.calls = []

    def run(self, name, **kwargs):
        self.calls.append(name)
        return super().run(name, **kwargs)


class DeviceMonitorTests(unittest.TestCase):
    def monitor(self, factory, interval=600):
        monitor = DeviceMonitor(session_factory=factory, interval=interval)
        self.addCleanup(monitor.close)
        return monitor

    def collect_once(self, session):
        monitor = self.monitor(lambda device, password, *, stopped: session)
        monitor.start(profile(), "private", once=True)
        until(lambda: not monitor.state("WLC-1")["running"])
        self.assertTrue(session.closed)
        return monitor.state("WLC-1")

    def test_routine_ap_client_drop_uses_complete_same_wlc_sources(self):
        session = Session()
        session.host_key_fingerprint = "SHA256:APDROP_TEST"
        inv = "show ap database long"
        active = "show ap active details"
        assoc = "show ap association"
        name, wired = session.ap, "02:00:00:00:00:01"
        session.responses[inv] = table("AP Database",
            ["Name", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"],
            [[name, "535", "192.0.2.11", "Up 1d", "192.0.2.1", wired]], "Total APs:1")

        def reports(count):
            return {
                active: table("Active AP Table", ["Name", "IP Address", "Cluster Role",
                    "Radio 0 Band Ch/EIRP/MaxEIRP/Clients"], [
                    [name, "192.0.2.11", "A", f"AP:5GHz-HE:44+/18/24/{count}"]], "Num APs:1"),
                assoc: table("Association Table", ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], [
                    [name, "02:ff:00:01:00:01", f"02:00:00:01:00:{i:02x}", "y", "y", "DEMO", "WAB"]
                    for i in range(1, count+1)], f"Num Clients:{count}"),
            }

        session.responses.update(reports(12))
        monitor = self.monitor(lambda device, password, *, stopped: session, interval=.10)
        published = threading.Event()
        from awqm.ap_stability import APClientDropHistory
        original = APClientDropHistory.record

        def recording(history, samples, stamp):
            original(history, samples, stamp)
            if samples.get(wired, (None, None))[1] == 12 and not published.is_set():
                session.responses = {**session.responses, **reports(5)}
                published.set()

        with patch.object(APClientDropHistory, "record", recording):
            self.assertEqual(monitor.start(profile(), "fixture").result(3), "success")
            self.assertTrue(published.wait(3), [(x["command"],x["status"],x.get("reason_code")) for x in monitor.state("WLC-1")["sources"]])
            until(lambda: (monitor.ap_stability_evidence("WLC-1", wired) or (None, None))[1] == (12,5))
            session.responses[assoc] += "\n(LAB) #show ap database long\n" + session.responses[inv]
            until(lambda: any(s["command"] == assoc and s["status"] == "parse_error"
                              for s in monitor.state("WLC-1")["sources"]))
            self.assertIsNone((monitor.ap_stability_evidence("WLC-1", wired) or (None, None))[1])
            self.assertNotIn(wired, str(monitor.tray_metadata(("WLC-1",))))
            self.assertTrue(all(cmd in session.responses for cmd in session.calls))

    def test_idle_reports_require_corroborated_routine_samples_and_reset_on_cpu_guard(self):
        from awqm.ap_stability import APIdleDuration

        session = Session()
        session.host_key_fingerprint = "SHA256:IDLE_FIXTURE"
        wired = "02:00:00:00:00:01"
        session.responses["show ap database long"] = table("AP Database",
            ["Name", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"],
            [[session.ap, "535", "192.0.2.11", "Up 1d", "192.0.2.1", wired]], "Total APs:1")
        session.responses["show ap active details"] = table("Active AP Table",
            ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients"],
            [[session.ap, "192.0.2.11", "A", "AP:5GHz-HE:44+/18/24/0"]], "Num APs:1")
        session.responses["show ap association"] = table("Association Table",
            ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], [], "Num Clients:0")

        monitor = self.monitor(lambda *args, **kwargs: session, interval=.05)
        with patch.object(APIdleDuration, "_MIN_SPAN", 0):
            self.assertEqual(monitor.start(profile(), "fixture").result(3), "success")
            until(lambda: bool(monitor.ap_idle_reports("WLC-1")))
            self.assertEqual(monitor.ap_idle_reports("WLC-1"), ((session.ap, 0),))
            self.assertEqual(monitor.ap_idle_reports("WLC-2"), ())
            self.assertNotIn("_ap_idle_publication", monitor.state("WLC-1"))
            self.assertNotIn(wired, str(monitor.ap_idle_reports("WLC-1")))
            session.responses["show cpuload"] = "user 60%, system 10%, idle 30%"
            until(lambda: monitor.state("WLC-1").get("cpu") == 70)
            self.assertEqual(monitor.ap_idle_reports("WLC-1"), ())
            monitor.stop("WLC-1")
            self.assertEqual(monitor.ap_idle_reports("WLC-1"), ())

    def test_routine_inventory_delta_is_published_then_cleared_by_cpu_protection(self):
        session = Session()
        session.host_key_fingerprint = "SHA256:INVENTORY_TEST"
        command = "show ap database long"
        source = session.responses[command]
        self.assertIn("Total APs:1", source)
        monitor = self.monitor(lambda *args, **kwargs: session, interval=.04)
        with patch("awqm.device_monitor.local_period_seconds", return_value=.04):
            monitor.start(profile(), "fixture").result(3)
            until(lambda: bool(monitor.state("WLC-1")["next_poll_at"]))
            self.assertIsNone(monitor.state("WLC-1")["ap_inventory_delta"])
            until(lambda: monitor.state("WLC-1")["ap_inventory_delta"] == (0, 0))
            session.responses[command] = table(
                "AP Database", ["Name", "IP Address", "Status", "Wired MAC Address"], [], "Total APs:0",
            )
            until(lambda: monitor.state("WLC-1")["ap_inventory_delta"] == (0, 1))
            self.assertNotIn("_ap_inventory_publication", monitor.state("WLC-1"))
            session.responses["show cpuload"] = "user 60%, system 10%, idle 30%"
            until(lambda: monitor.state("WLC-1").get("cpu") == 70)
            self.assertIsNone(monitor.state("WLC-1")["ap_inventory_delta"])
            monitor.stop("WLC-1")
            self.assertIsNone(monitor.state("WLC-1")["ap_inventory_delta"])

    def test_ap_down_reports_use_complete_inventory_without_radio_or_raw_keys(self):
        session = Session()
        session.host_key_fingerprint = "SHA256:AP_DOWN_TEST"
        command = "show ap database long"
        wire = "02:17:00:00:00:05"
        cols = ["Name", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"]
        session.responses[command] = table("AP Database", cols, [
            ["LAB-DOWN", "535", "192.0.2.51", "Down 8d", "192.0.2.1", wire],
            ["LAB-WIPS", "AP-505", "192.0.2.52", "Down", "192.0.2.1", "02:17:00:00:00:06"],
            ["02:17:00:00:00:07", "535", "192.0.2.53", "Down", "192.0.2.1", "02:17:00:00:00:07"],
        ], "Total APs:3")
        monitor = self.monitor(lambda *args, **kwargs: session, interval=.04)
        with patch("awqm.device_monitor.local_period_seconds", return_value=.04):
            monitor.start(profile(), "fixture").result(3)
            until(lambda: bool(monitor.ap_down_reports("WLC-1")))
            state = monitor.ap_down_reports("WLC-1")
            self.assertEqual(state, (("LAB-DOWN", 0),))
            self.assertEqual(monitor.ap_down_reports("WLC-2"), ())
            self.assertNotIn(wire, str(state))
            self.assertNotIn("_ap_down_publication", monitor.state("WLC-1"))
            session.responses[command] = session.responses[command].replace("Total APs:3", "Total APs:4")
            until(lambda: any(s["command"] == command and s["status"] != "parsed"
                              for s in monitor.state("WLC-1")["sources"]))
            self.assertEqual(monitor.ap_down_reports("WLC-1"), ())
            monitor.stop("WLC-1")
            self.assertEqual(monitor.ap_down_reports("WLC-1"), ())

    def test_planned_mute_rates_are_per_exact_profile_and_collection_continues(self):
        session = Session()
        session.host_key_fingerprint = "SHA256:MAINTENANCE_TEST"
        monitor = self.monitor(lambda *args, **kwargs: session, interval=.05)
        first = profile()
        moved = DeviceProfile(first.id, "192.0.2.100", first.username)
        self.assertEqual(monitor.set_planned_maintenance(first, "1h"), 3600)
        self.assertEqual(monitor.planned_maintenance_remaining(profile(2)), 0)
        self.assertEqual(monitor.planned_maintenance_remaining(moved), 0)
        monitor.start(first, "fixture").result(3)
        until(lambda: bool(monitor.state(first.id)["next_poll_at"]))
        self.assertGreater(len(session.calls), 1)
        self.assertIsNone(monitor.tray_metadata((first.id,))[0]["collection_success"])
        self.assertEqual(monitor.set_planned_maintenance(first, "off"), 0)
        until(lambda: bool(monitor.tray_metadata((first.id,))[0]["collection_success"]))
        monitor.set_planned_maintenance(first, "4h")
        # Registered-profile replacement deletes the old clock.
        monitor.forget(first.id)
        self.assertEqual(monitor.planned_maintenance_remaining(first), 0)

    def test_manual_retry_wakes_only_the_existing_selected_session(self):
        sessions = {i: Session(i) for i in (1, 2)}
        starts = []
        def factory(device, password, *, stopped):
            index = int(device.id[-1])
            starts.append(index)
            return sessions[index]

        monitor = self.monitor(factory, interval=600)
        for index in (1, 2):
            self.assertEqual(monitor.start(profile(index), "fixture").result(3), "success")
        until(lambda: all(monitor.state(profile(i).id)["next_poll_at"] for i in sessions))
        first = {i: s.calls.count("show ap radio-summary") for i, s in sessions.items()}
        self.assertEqual(monitor.request_poll("WLC-1"), "requested")
        until(lambda: sessions[1].calls.count("show ap radio-summary") == first[1] + 1
              and monitor.state("WLC-1")["next_poll_at"] is not None)
        self.assertEqual(monitor.request_poll("WLC-1"), "scheduled")
        self.assertEqual(sessions[2].calls.count("show ap radio-summary"), first[2])
        self.assertEqual(starts, [1, 2])
        self.assertIsNone(monitor.request_poll("WLC-3"))

    def test_partial_associations_keep_positive_rows_but_do_not_imply_a_complete_count(self):
        session = Session()
        command = "show ap association"
        raw = session.responses[command]
        corrupt = raw.replace("02:00:00:01:00:01", "zz:00:00:01:00:01", 1)
        self.assertNotEqual(corrupt, raw)
        session.responses[command] = corrupt
        state = self.collect_once(session)
        source = next(s for s in state["sources"] if s["command"] == command)
        self.assertEqual((source["status"], source["rows"]), ("partial", 7))
        self.assertIsNone(source["last_success_at"])
        self.assertIsNone(source["diagnostics"]["last_success_at"])
        self.assertEqual(source["diagnostics"]["structure"]["stage2"]["dropped_row_count"], 1)
        self.assertIn(("활성 연결 수", "미측정"), state["tables"]["장비"][1])
        headers, bsses = state["tables"]["SSID / BSSID"]
        self.assertTrue(bsses)
        self.assertTrue(all(row[headers.index("활성 연결 수")] == "미측정" for row in bsses))

    def test_complete_partial_and_failed_polls_keep_separate_radio_times(self):
        session = Session()
        command = "show ap radio-summary"
        complete = session.responses[command]
        partial = complete.replace("-96/ 24/ 2", "bad/ 24/ 2")
        self.assertNotEqual(complete, partial)
        monitor = self.monitor(lambda *args, **kwargs: session)
        history = _ObservationHistory()
        complete_at = 1_700_000_000
        partial_at = complete_at + 60
        for response, epoch, status, observed in (
            (complete, complete_at, "parsed", complete_at),
            (partial, partial_at, "partial", complete_at),
            (complete + "\n(LAB) #show ap database long\n" + session.responses["show ap database long"], partial_at + 60, "parse_error", complete_at),
        ):
            with self.subTest(status=status):
                session.responses[command] = response

                def collect_at(session, **kwargs):
                    readings, times, outcomes = collect_readings(session, wall=lambda: epoch, **kwargs)
                    radio = next(result for result in outcomes if result["command"] == command)
                    self.assertEqual(radio["diagnostics"]["last_success_at"], epoch if status == "parsed" else None)
                    return readings, times, outcomes

                with patch.object(monitor, "_publish"), patch("awqm.device_monitor.collect_readings", collect_at):
                    state = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
                source = next(s for s in state["sources"] if s["command"] == command)
                self.assertEqual((source["status"], source["last_success_at"]), (status, complete_at))
                self.assertEqual(source["diagnostics"]["last_success_at"], complete_at)
                columns, rows = state["tables"]["명령 결과"]
                result_row = next(row for row in rows if row[0] == command)
                self.assertTrue(result_row[columns.index("마지막 성공")].startswith(_time_string(complete_at)))
                columns, radios = state["tables"]["Radio"]
                observed_label = _time_string(observed) + (" · 이전 값" if status != "parsed" else "")
                self.assertEqual(radios[0][columns.index("Radio 시각")], observed_label)

    def test_new_ap_and_bss_cannot_inherit_a_negative_result_from_an_older_scope(self):
        session = Session()
        monitor = self.monitor(lambda *args, **kwargs: session)
        history = _ObservationHistory()
        names = ["LAB-A", "LAB-B", "LAB-C"]
        ips = ["192.0.2.11", "192.0.2.12", "192.0.2.13"]
        macs = ["02:00:00:00:00:11", "02:00:00:00:00:12", "02:00:00:00:00:13"]
        stations = ["02:01:00:00:00:11", "02:01:00:00:00:12", "02:01:00:00:00:13"]
        for round_no in (1, 2, 3):
            size = 2 if round_no == 1 else 3
            epoch = 1700000000 + round_no * 60
            session.responses["show ap database long"] = table("AP Database",
                ["Name", "IP Address", "Status", "Wired MAC Address"],
                [[names[i], ips[i], "Up", macs[i]] for i in range(size)], f"Total APs:{size}")
            session.responses["show ap bss-table"] = table("Aruba AP BSS Table",
                ["bss", "ess", "ip", "band", "ch/EIRP/max-EIRP", "type", "cur-cl", "ap name", "fm"],
                [[macs[i], "Demo", ips[i], "5GHz", "36/10/15", "ap", 0, names[i], "T"] for i in range(size)],
                f"Num APs:{size}")
            active = [[names[0], ips[0], "A"]]
            clients = [[names[0], macs[0], stations[0], "y", "y", "Demo", "A"]]
            if round_no == 2:
                active.append([names[2], "invalid", "A"])
                clients.append([names[2], macs[2], "invalid", "y", "y", "Demo", "A"])
            session.responses["show ap active details"] = table("Active AP Table",
                ["Name", "IP Address", "Cluster Role"], active, f"Num APs:{len(active)}")
            session.responses["show ap association"] = table("Association Table",
                ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], clients, f"Num Clients:{len(clients)}")
            def collect_at(session, **kwargs):
                return collect_readings(session, wall=lambda: epoch, **kwargs)
            with patch.object(monitor, "_publish"), patch("awqm.device_monitor.collect_readings", collect_at):
                state = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
            aps = {r[0]: r for r in state["tables"]["AP"][1]}
            bsses = {r[0]: r for r in state["tables"]["SSID / BSSID"][1]}
            if round_no == 2:
                old = _time_string(epoch - 60) + " · 이전 값"
                for i, membership, count in ((0, "활성", "1"), (1, "목록에 없음", "0"), (2, "미확인", "미측정")):
                    label = old if i < 2 else "—"
                    self.assertEqual((aps[names[i]][5], aps[names[i]][7]), (membership, label))
                    self.assertEqual((bsses[names[i]][6], bsses[names[i]][8]), (count, label))
            elif round_no == 3:
                self.assertEqual((aps["LAB-C"][5], bsses["LAB-C"][6]), ("목록에 없음", "0"))
                self.assertEqual((aps["LAB-C"][7], bsses["LAB-C"][8]), (_time_string(epoch), _time_string(epoch)))

    def test_ap_inventory_includes_down_and_radio_and_bss_counts_remain_distinct(self):
        session = Session()
        session.responses["show ap database long"] = table("AP Database",
            ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address"],
            [["DEMO-AP-001", "group", "535", "192.0.2.11", "Up", "-", "-", "02:00:00:00:00:01"],
             ["Down-AP", "group", "515", "-", "Down", "-", "-", "02:00:00:00:00:02"]], "Total APs:2")
        state = self.collect_once(session)
        self.assertGreater(state["observed_at"], 0)
        self.assertIn("인증 성공", state["connection"])
        self.assertNotIn("02:00:00:01:00:01", str(state))
        self.assertNotIn("private", str(state))
        tables = state["tables"]
        self.assertIn("Down-AP", str(tables["AP"]))
        self.assertIn("Down", str(tables["AP"]))
        offline, = (row for row in tables["AP"][1] if row[0] == "Down-AP")
        self.assertEqual((offline[5], offline[7]), ("미확인", "—"))
        radio = dict(zip(tables["Radio"][0], tables["Radio"][1][0]))
        self.assertEqual([radio[k] for k in ("대역", "채널", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수")],
                         ["5GHz", "44", "94", "5", "-94", "4"])
        bss = dict(zip(tables["SSID / BSSID"][0], tables["SSID / BSSID"][1][0]))
        self.assertEqual([bss[k] for k in ("SSID", "BSS 연결 수", "활성 연결 수")], ["DEMO-GUEST", "1", "1"])
        self.assertTrue(all(len(row) == len(cols) for cols, rows in tables.values() for row in rows))
        self.assertTrue(all(row[1] == "조회 성공" for row in tables["명령 결과"][1]))

    def test_warning_only_refreshes_bss_cache_without_changing_radio_or_active_counts(self):
        session = Session()
        cmd = "show ap bss-table"
        session.responses[cmd] += "\nNum Associations:17"
        state = self.collect_once(session)
        source = next(s for s in state["sources"] if s["command"] == cmd)
        self.assertEqual((source["status"], source["rows"]), ("parsed", 4))
        self.assertGreater(source["last_success_at"], 0)
        self.assertEqual(source["diagnostics"]["warning_codes"], ["BSS_SECONDARY_TOTAL_MISMATCH"])
        self.assertEqual(source["diagnostics"]["structure"]["trace"]["stored_rows"], 4)
        tables = state["tables"]
        self.assertIn(("활성 연결 수", "8"), tables["장비"][1])
        for table_name, column, expected in (("Radio", "연결 수", ["4", "4"]),
                                              ("SSID / BSSID", "BSS 연결 수", ["1", "1", "3", "3"]),
                                              ("SSID / BSSID", "활성 연결 수", ["1", "1", "3", "3"])):
            headers, rows = tables[table_name]
            self.assertEqual(sorted(row[headers.index(column)] for row in rows), expected)
        self.assertNotIn("bss_client_totals", str(state))

    def test_zero_associations_and_unavailable_bss_counter_are_explicit(self):
        session = Session()
        session.responses["show ap association"] = table("Association Table",
            ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"], [], "Num Clients:0")
        session.responses["show ap bss-table"] = table("Aruba AP BSS Table",
            ["bss","ess","ip","band/ht-mode/bandwidth","ch/EIRP/max-EIRP","type","cur-cl","ap name","fm"],
            [["02:ff:00:01:00:01", "staff", "192.0.2.11", "5GHz/HE/40MHz", "44+/18/24", "ap", "-", "ap", "T"]],
            "Num APs:1")
        tables = self.collect_once(session)["tables"]
        result = dict(zip(tables["SSID / BSSID"][0], tables["SSID / BSSID"][1][0]))
        self.assertEqual((result["BSS 연결 수"], result["활성 연결 수"]), ("미측정", "0"))
        self.assertIn(("활성 연결 수", "0"), tables["장비"][1])

    def test_partial_command_results_do_not_hide_other_supported_tables(self):
        session = Session()
        session.responses["show ap radio-summary"] = "% Permission denied"
        session.responses["show ap association"] = "% Invalid command"
        state = self.collect_once(session)
        self.assertIn("일부", state["cli"])
        self.assertIn("권한 부족", str(state["tables"]["명령 결과"]))
        self.assertIn("미지원", str(state["tables"]["명령 결과"]))
        self.assertIn("DEMO-AP-001", str(state["tables"]["AP"]))
        cols, rows = state["tables"]["Radio"]
        radio = dict(zip(cols, rows[0]))
        self.assertEqual([radio[k] for k in ("대역", "채널", "연결 수", "이용률(%)")], ["5GHz", "44", "4", "미측정"])
        self.assertIn(("활성 연결 수", "미측정"), state["tables"]["장비"][1])
        cols, rows = state["tables"]["SSID / BSSID"]
        self.assertEqual(dict(zip(cols, rows[0]))["활성 연결 수"], "미측정")

    def test_existing_desktop_round_rechecks_only_when_its_current_cpu_allows(self):
        cpu, inv = "show cpuload", "show ap database long"
        for protected in (False, True):
            with self.subTest(protected=protected):
                session=Session()
                monitor=self.monitor(lambda device, password, *, stopped: session, interval=.09)
                admitted=[]
                completed=threading.Event()
                diagnostics=Mock()
                diagnostics.status.return_value={"storage_error":False}
                diagnostics.accept.return_value=(False,None)

                def take(slot, borrowed, now, due, last, period):
                    if admitted:
                        return False
                    self.assertEqual(slot,"WLC-1")
                    self.assertIs(borrowed,session)
                    self.assertLess(last,now)
                    self.assertLess(now,due)
                    admitted.append(len(session.calls))
                    if protected:
                        session.responses[cpu]="user 60%, system 10%, idle 30%"
                    return True

                def receive(slot, borrowed, readings, at, attempted, *args, **kwargs):
                    if admitted:
                        completed.set()
                    return False,None

                diagnostics.take_desktop_inventory_advance.side_effect=take
                diagnostics.accept.side_effect=receive
                monitor.diagnostics=diagnostics
                try:
                    self.assertEqual(monitor.start(profile(),"fixture").result(3),"success")
                    self.assertTrue(completed.wait(3))
                    monitor.stop("WLC-1")
                    until(lambda: not monitor.state("WLC-1")["running"])
                    boundary=admitted[0]
                    self.assertIn(inv,session.calls[:boundary])
                    self.assertEqual(session.calls[boundary],cpu)
                    # Only inspect that same regular round, not later CPU polls.
                    rest=session.calls[boundary:]
                    rest=rest[:rest.index(cpu,1)] if cpu in rest[1:] else rest
                    self.assertEqual(rest.count(inv),0 if protected else 1)
                    self.assertTrue(all(cmd in session.responses for cmd in rest))
                    diagnostics.record_desktop_inventory_advance.assert_called_once_with(
                        "WLC-1",session,started=not protected)
                finally:
                    monitor.close()

    def test_unknown_or_high_cpu_performs_only_the_cpu_command(self):
        for raw, value in (("user 60%, system 10%, idle 30%", "70"),
                           ("user 74%, system 10%, idle 16%", "84"),
                           ("user 75%, system 10%, idle 15%", "85"), ("unexpected", "미측정"),
                           ("% Permission denied", "미측정"), ("% Invalid command", "미측정")):
            with self.subTest(raw=raw):
                s = Session()
                s.responses["show cpuload"] = raw
                state = self.collect_once(s)
                self.assertEqual(s.calls, ["show hostname", "show cpuload"])
                self.assertIn(("CPU 이용률(%)", value), state["tables"]["장비"][1])
                self.assertIn("보호", state["cli"])

    def test_daily_cpu_peak_tray_uses_auth_scope_and_excludes_adhoc_samples(self):
        session = Session()
        session.host_key_fingerprint = "fixture-cpu-key"
        cpu = "show cpuload"
        session.responses[cpu] = "user 60%, system 10%, idle 30%"
        monitor = self.monitor(lambda *args, **kwargs: session)
        monitor.start(profile(), "fixture")
        until(lambda: monitor.state("WLC-1")["next_poll_at"] is not None)
        self.assertEqual(session.calls, ["show hostname", cpu])
        metadata = monitor.tray_metadata(("WLC-1",))[0]
        self.assertEqual(metadata["daily_cpu_peak"]["peak_percent"], 70)
        self.assertEqual(metadata["daily_cpu_peak"]["peak_at"], metadata["cpu_reply_at"])
        self.assertEqual(metadata["routine_cpu"], (70, metadata["cpu_reply_at"]))
        self.assertNotIn("_routine_cpu", monitor.state("WLC-1"))
        self.assertNotIn("fixture-cpu-key", str(metadata["daily_cpu_peak"]))
        self.assertNotIn("daily_cpu_peak", monitor.state("WLC-1"))
        with monitor._lock:
            monitor._states["WLC-1"]["host_key_fingerprint"] = "different-key"
        self.assertIsNone(monitor.tray_metadata(("WLC-1",))[0].get("daily_cpu_peak"))
        history = _ObservationHistory()
        with patch.object(monitor, "_publish"):
            monitor._poll(profile(), session, threading.Event(), once=True, history=history)
        self.assertIsNone(history.daily_cpu_peak.snapshot(int(time.time())))

    def test_collection_success_window_counts_real_cpu_and_excludes_gated_commands(self):
        session = Session()
        session.responses["show cpuload"] = "user 74%, system 10%, idle 16%"
        monitor = self.monitor(lambda *args, **kwargs: session)
        monitor.start(profile(), "fixture")
        until(lambda: monitor.state("WLC-1")["next_poll_at"] is not None)
        self.assertEqual(session.calls, ["show hostname", "show cpuload"])
        rate = monitor.tray_metadata(("WLC-1",))[0]["collection_success"]
        self.assertEqual(rate, {"successes": 1, "attempts": 1, "window_seconds": 3600})

    def test_routine_collection_failure_window_classifies_timeout(self):
        from awqm.ssh_shell import ShellPromptTimeout

        class TimedOut(Session):
            def run(self, name, **kwargs):
                if name == "show ap radio-summary":
                    raise ShellPromptTimeout("synthetic private reason")
                return super().run(name, **kwargs)

        session = TimedOut()
        session.host_key_fingerprint = "SHA256:FAILURE_FIXTURE"
        monitor = self.monitor(lambda *args, **kwargs: session, interval=.25)
        monitor.start(profile(), "fixture").result(3)
        until(lambda: any(
            item.get("collection_failures") and item["collection_failures"]["total"]
            for item in monitor.tray_metadata(("WLC-1",))
        ))
        data = monitor.tray_metadata(("WLC-1", "WLC-2"))
        self.assertEqual(data[0]["collection_failures"]["top"], [{"category": "timeout", "count": 1}])
        self.assertIsNone(data[1].get("collection_failures"))
        self.assertNotIn("synthetic private reason", str(data))

    def test_periodic_uses_one_login_and_refreshes_until_stopped(self):
        opened = []

        def factory(device, password, *, stopped):
            opened.append(Session())
            return opened[-1]

        monitor = self.monitor(factory, interval=.02)
        monitor.start(profile(), "private")
        until(lambda: opened and opened[0].calls.count("show ap radio-summary") >= 2)
        monitor.stop("WLC-1")
        until(lambda: opened[0].closed)
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].calls.count("show ap database long"), 1)
        self.assertTrue(monitor.state("WLC-1")["stale"])
        self.assertFalse(monitor.state("WLC-1")["running"])

    def test_lost_transport_retains_last_observations_with_a_stale_label(self):
        class Dropped(Session):
            def run(self, name, **kwargs):
                if name == "show cpuload" and self.calls.count(name) >= 3:
                    raise OSError("fixture disconnected")
                return super().run(name, **kwargs)

        monitor = self.monitor(lambda p, pw, *, stopped: Dropped(), interval=.02)
        monitor.start(profile(), "private")
        until(lambda: monitor.state("WLC-1").get("retry_at") is not None)
        state = monitor.state("WLC-1")
        self.assertTrue(state["stale"])
        self.assertGreater(state["last_transport_failure_at"],0)
        self.assertIn("통신 실패", state["cli"])
        self.assertIn("DEMO-AP-001", str(state["tables"]["AP"]))
        self.assertIn("DEMO-STAFF", str(state["tables"]["SSID / BSSID"]))
        self.assertIn("CLI 통신 실패", str(state["tables"]["명령 결과"]))

    def test_unknown_cpu_keeps_last_good_observation_time_but_hides_other_readings(self):
        class CpuChanged(Session):
            def run(self, name, **kwargs):
                if name == "show cpuload":
                    # First round was CPU-protected, so CPU is the sole previous observation.
                    previous = name in self.calls
                    self.calls.append(name)
                    return "unreadable" if previous else "user 60%, system 10%, idle 30%"
                return super().run(name, **kwargs)

        monitor = self.monitor(lambda p, pw, *, stopped: CpuChanged(), interval=.02)
        monitor.start(profile(), "private")
        until(lambda: "응답 형식" in monitor.state("WLC-1")["cli"])
        state = monitor.state("WLC-1")
        self.assertTrue(state["stale"])
        self.assertIsNotNone(state["observed_at"])
        self.assertIn(("CPU 이용률(%)", "70 · 이전 값"), state["tables"]["장비"][1])
        self.assertEqual(state["tables"]["Radio"][1], [])

    def test_conflicting_active_associations_keep_the_unique_total_and_unknown_per_bss(self):
        s = Session()
        s.responses["show ap association"] = table("Association Table",
            ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"],
            [["DEMO-AP-001", "02:ff:00:01:00:01", "02:00:00:01:00:01", "y", "y", "DEMO-GUEST", "WA"],
             ["DEMO-AP-001", "02:ff:00:01:00:02", "02:00:00:01:00:01", "y", "y", "DEMO-STAFF", "WA"]],
            "Num Clients:2")
        tables = self.collect_once(s)["tables"]
        self.assertIn(("활성 연결 수", "1"), tables["장비"][1])
        cols, rows = tables["SSID / BSSID"]
        self.assertEqual([dict(zip(cols, row))["활성 연결 수"] for row in rows], ["미측정", "미측정", "0", "0"])

    def test_bssid_with_conflicting_ssid_cannot_imply_zero_for_the_other_scope(self):
        session = Session()
        session.responses["show ap association"] = table("Association Table",
            ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"],
            [["DEMO-AP-001", "02:ff:00:01:00:01", "02:00:00:01:00:01", "y", "y", "Other", "WA"]],
            "Num Clients:1")
        _, rows = self.collect_once(session)["tables"]["SSID / BSSID"]
        matching = {row[1]: (row[6], row[8]) for row in rows if row[2] == "02:ff:00:01:00:01"}
        self.assertEqual(matching["DEMO-GUEST"], ("미측정", "—"))
        self.assertEqual(matching["Other"][0], "1")

    def test_poll_sources_have_times_in_their_own_results(self):
        tables = self.collect_once(Session())["tables"]
        for name, fields in (("AP", ("인벤토리 시각", "활성 목록 시각")),
                             ("Radio", ("Radio 시각", "연결 수 시각")),
                             ("SSID / BSSID", ("BSS 시각", "활성 연결 시각"))):
            cols, rows = tables[name]
            row = dict(zip(cols, rows[0]))
            for col in fields:
                self.assertRegex(row[col], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")

    def test_key_offline_and_post_authentication_shell_errors_have_distinct_results(self):
        for issue, connection, cli in (
                (HostKeyUnapproved(), "신뢰", "미실행"), (HostKeyMismatch(), "비밀번호 전송 전", "미실행"),
                (OSError(), "연결 실패", "미실행"), (DeviceShellUnavailable(), "인증 성공", "CLI 열기 실패")):
            with self.subTest(issue=type(issue).__name__):
                attempts = []
                def factory(p, pw, *, stopped):
                    attempts.append(p)
                    raise issue
                monitor = self.monitor(factory, interval=.01)
                monitor.start(profile(), "private", probe=True)
                until(lambda: not monitor.state("WLC-1")["running"])
                failed = monitor.state("WLC-1")
                self.assertIn(connection, failed["connection"])
                self.assertIn(cli, failed["cli"])
                self.assertEqual(len(attempts), 1)

    def test_draining_login_reserves_slot_and_target_until_return(self):
        entered = threading.Event()
        release = threading.Event()
        def factory(p, pw, *, stopped):
            entered.set()
            release.wait(3)
            return Session()
        monitor = self.monitor(factory)
        try:
            monitor.start(profile(), "private")
            self.assertTrue(entered.wait(2))
            monitor.forget("WLC-1")
            with self.assertRaises(ValueError):
                monitor.start(DeviceProfile("WLC-2", "192.0.2.1", "readonly"), "private")
            for index in (2, 3, 4, 5, 6):
                monitor.start(profile(index), "private")
            self.assertTrue(monitor.state("WLC-6")["running"])
        finally:
            release.set()

    def test_failed_credentials_do_not_retry_and_other_devices_still_run(self):
        calls = []

        def factory(device, password, *, stopped):
            calls.append(device.host)
            if device.id == "WLC-1":
                raise paramiko.AuthenticationException("private")
            return Session(2)

        monitor = self.monitor(factory, interval=.02)
        monitor.start(profile(2), "private")
        until(lambda: monitor.state("WLC-2")["observed_at"] is not None)
        monitor.start(profile(), "private")
        until(lambda: not monitor.state("WLC-1")["running"])
        self.assertTrue(monitor.state("WLC-2")["running"])
        failed = monitor.state("WLC-1")
        self.assertIn("인증 실패", failed["connection"])
        self.assertIsNone(failed["observed_at"])
        self.assertNotIn("private", str(failed))
        self.assertEqual(calls.count("192.0.2.1"), 1)
        self.assertIn("DEMO-AP-002", str(monitor.state("WLC-2")["tables"]["AP"]))

    def test_replacement_waits_for_pending_connection_and_forget_discards_observations(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        previous, replacement = Session(), Session(2)
        attempts = []

        def factory(device, password, *, stopped):
            attempts.append(password)
            if password == "old":
                entered.set()
                release.wait(3)
                return previous
            self.assertTrue(previous.closed)
            return replacement

        monitor = self.monitor(factory)
        monitor.start(profile(), "old")
        self.assertTrue(entered.wait(2))
        monitor.stop("WLC-1")
        monitor.start(profile(), "new", once=True)
        self.assertEqual(attempts, ["old"])
        release.set()
        until(lambda: not monitor.state("WLC-1")["running"])
        self.assertEqual(previous.calls, [])
        self.assertTrue(replacement.closed)
        self.assertIn("DEMO-AP-002", str(monitor.state("WLC-1")))
        monitor.forget("WLC-1")
        self.assertIsNone(monitor.state("WLC-1")["profile"])
        self.assertIsNone(monitor.state("WLC-1")["observed_at"])

    def test_stopping_pending_login_cancels_old_credentials_and_keeps_replacement_live(self):
        before_auth = threading.Event()
        proceed = threading.Event()
        logins = []

        def factory(device, password, *, stopped=None):
            if password == "old":
                before_auth.set()
                proceed.wait(3)
            if stopped is not None and stopped.is_set():
                raise InterruptedError("stopped before authentication")
            logins.append(password)
            return Session(2)

        monitor = DeviceMonitor(session_factory=factory)
        self.addCleanup(monitor.close)
        try:
            monitor.start(profile(), "old")
            self.assertTrue(before_auth.wait(2))
            monitor.stop("WLC-1")
            monitor.start(profile(), "new", once=True)
        finally:
            proceed.set()
        until(lambda: not monitor.state("WLC-1")["running"])
        self.assertEqual(logins, ["new"])
        self.assertIn("DEMO-AP-002", str(monitor.state("WLC-1")["tables"]["AP"]))

    def test_stop_interrupts_bounded_shell_receive_and_closes_on_worker(self):
        sent = threading.Event()
        closed = threading.Event()
        channel = SimpleNamespace(recv_ready=lambda: False, closed=False, sendall=lambda cmd: sent.set(),
                                  close=lambda: None)
        shell = ShellSession(SimpleNamespace(close=closed.set))
        shell.channel = channel
        monitor = self.monitor(lambda p, password, *, stopped: shell)
        monitor.start(profile(), "private")
        self.assertTrue(sent.wait(2))
        monitor.stop("WLC-1")
        self.assertTrue(closed.wait(1))
        self.assertFalse(monitor.state("WLC-1")["running"])

    def test_failed_update_preserves_last_success_and_exposes_safe_diagnostics(self):
        class FlakyRadio(Session):
            def run(self, name, **kwargs):
                if name == "show ap radio-summary" and self.calls.count(name) >= 1:
                    self.calls.append(name)
                    orig = self.responses[name]
                    return orig + "\n(LAB) #show ap database long\n" + self.responses["show ap database long"]
                return super().run(name, **kwargs)

        monitor = self.monitor(lambda p, pw, *, stopped: FlakyRadio(), interval=.02)
        monitor.start(profile(), "private")
        until(lambda: any(
            s["command"] == "show ap radio-summary" and s["status"] == "parse_error"
            for s in monitor.state("WLC-1").get("sources", [])
        ))
        state = monitor.state("WLC-1")
        radio_source = next(s for s in state["sources"] if s["command"] == "show ap radio-summary")
        self.assertEqual(radio_source["reason_code"], "CLI_RESPONSE_MIXED")
        self.assertIsNotNone(radio_source["last_success_at"])
        self.assertEqual(radio_source["diagnostics"]["reason_code"], "CLI_RESPONSE_MIXED")
        self.assertEqual(radio_source["diagnostics"]["last_success_at"], int(radio_source["last_success_at"]))
        self.assertIs(radio_source["diagnostics"]["field_validated"], False)
        # Previous Radio rows remain visible with '이전 값', never overwritten with 0 rows.
        self.assertTrue(state["tables"]["Radio"][1])
        self.assertIn("이전 값", str(state["tables"]["Radio"][1]))
        self.assertIn("다른 명령 응답 혼입 감지", str(state["tables"]["명령 결과"]))
        self.assertNotIn("private", str(state))

    def test_tray_metadata_is_lightweight_isolated_and_nonblocking(self):
        session = Session()
        monitor = self.monitor(lambda device, password, *, stopped: session, interval=60)
        monitor.start(profile(), "super-secret-password")
        until(lambda: bool(monitor.state("WLC-1").get("sources")))
        calls_before = list(session.calls)

        meta = monitor.tray_metadata(("WLC-1",))
        mstate = monitor.tray_state(("WLC-1",))
        self.assertEqual(session.calls, calls_before)
        self.assertEqual(len(meta), 1)
        item = meta[0]
        self.assertEqual(item["id"], "WLC-1")
        self.assertTrue(item["running"])
        self.assertEqual(len(item["sources"]), 7)
        self.assertEqual(item["memory"]["data"]["percent"],60)
        # No tables, profiles, raw CLI, captures, or credentials in lightweight metadata.
        for forbidden in ("tables", "profile", "diagnostics", "host_key_fingerprint"):
            self.assertNotIn(forbidden, item)
        serialized = str(meta) + str(mstate)
        for secret in ("super-secret-password", "192.0.2.1", "DEMO-AP-001", "DEMO-GUEST"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(mstate["ownership"], "active")
        self.assertEqual(mstate["interval"], 60)
        self.assertFalse(mstate["closed"])

        # Mutating returned copies must never mutate DeviceMonitor internal state.
        item["status"] = "MUTATED"
        item["sources"][0]["status"] = "MUTATED"
        item["memory"]["data"]["percent"]=99
        fresh = monitor.tray_metadata(("WLC-1",))[0]
        self.assertNotEqual(fresh["status"], "MUTATED")
        self.assertNotEqual(fresh["sources"][0]["status"], "MUTATED")
        self.assertEqual(fresh["memory"]["data"]["percent"],60)

        # Non-blocking acquisition returns None immediately while _lock is held.
        held = threading.Event()
        release = threading.Event()

        def hold_lock():
            with monitor._lock:
                held.set()
                release.wait(2)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        try:
            self.assertTrue(held.wait(2))
            self.assertIsNone(monitor.tray_metadata(("WLC-1",), blocking=False))
            self.assertIsNone(monitor.tray_state(("WLC-1",), blocking=False))
        finally:
            release.set()
            holder.join(timeout=2)


class RoutineRecentCaptureMonitorTests(unittest.TestCase):
    def _shell_factory(self, response_map, *, host_prompt=b"(SYNTH) [md] # ", key="SHA256:TESTKEY1"):
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport

        sent_commands = []
        sessions = []

        def factory(device, password, *, stopped):
            class RecordingChannel(InteractiveChannel):
                def sendall(self, data):
                    text = data.decode() if isinstance(data, bytes) else data
                    sent_commands.append(text.strip())
                    super().sendall(data)

            script = {"no paging\n": [b"no paging\r\n" + host_prompt]}
            for cmd, body in response_map.items():
                if callable(body):
                    def make_action(c, fn):
                        def action(_ch):
                            val = fn()
                            if isinstance(val, bytes):
                                return [val]
                            return [(c + "\r\n" + val.replace("\n", "\r\n") + "\r\n").encode() + host_prompt]
                        return action
                    script[cmd + "\n"] = make_action(cmd, body)
                else:
                    script[cmd + "\n"] = [(cmd + "\r\n" + body.replace("\n", "\r\n") + "\r\n").encode() + host_prompt]

            channel = RecordingChannel([host_prompt], script)
            clock = Clock()
            shell = ShellSession(Transport(channel), clock.now, clock.sleep)
            shell.host_key_fingerprint = key
            shell.open()
            sessions.append(shell)
            return shell

        return factory, sent_commands, sessions

    def _base_responses(self):
        return dict(FixtureSession(1).responses)

    def test_web_stop_retains_raw_snapshot_and_clears_tray_target_then_remove_revokes(self):
        from tempfile import TemporaryDirectory
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb

        factory, sent, _ = self._shell_factory(self._base_responses())
        with TemporaryDirectory() as root:
            monitor = DeviceMonitor(session_factory=factory, interval=600)
            web = DeviceWeb(Profiles(root), monitor)
            try:
                self.assertIs(web.captures, monitor.captures)
                web.dispatch({"action": "configure", "hosts": ["192.0.2.1"],
                              "username": "readonly", "password": "fixture-only", "remember": False})
                web.dispatch({"action": "start_all"})
                command = "show ap radio-summary"
                until(lambda: any(source.get("capture", {}).get("snapshot_id")
                                  for source in monitor.state("WLC-1").get("sources", [])
                                  if source["command"] == command))
                meta = web.captures.recent_metadata("WLC-1", command)
                active_tray = web.tray_snapshot()
                self.assertEqual(active_tray.monitored_ids, ("WLC-1",))
                self.assertEqual(active_tray.registered_count, 1)
                for source in active_tray.devices[0]["sources"]:
                    self.assertNotIn("capture", source)
                    self.assertNotIn("diagnostics", source)

                web.dispatch({"action": "stop", "id": "WLC-1"})
                stopped_tray = web.tray_snapshot()
                self.assertEqual(stopped_tray.monitored_ids, ())
                self.assertIsNone(stopped_tray.oneshot_activity)
                self.assertEqual(stopped_tray.registered_count, 1)
                sent_after_stop = list(sent)
                key = "d" * 64
                opened = web.capture_request({"action": "open", "id": "WLC-1",
                                              "snapshot_id": meta.snapshot_id, "view": key})
                self.assertTrue(opened["granted"])
                capture = web.capture_request({"action": "view", "id": "WLC-1", "command": command,
                                               "run_id": opened["run_id"], "snapshot_id": meta.snapshot_id,
                                               "view": key})["capture"]
                self.assertEqual(capture["run_id"], meta.run_id)
                self.assertIn(command, capture["raw"])
                self.assertEqual(sent, sent_after_stop)

                web.dispatch({"action": "remove", "id": "WLC-1"})
                self.assertEqual(web.tray_snapshot().registered_count, 0)
                self.assertIsNone(web.captures.read_recent("WLC-1", key, meta.snapshot_id, meta.run_id, command))
                self.assertFalse(web.captures.active_recent("WLC-1", key, meta.snapshot_id, meta.run_id))
            finally:
                web.close()

    def test_routine_and_once_capture_all_six_commands_without_detail_or_extra_ssh(self):
        from awqm.diagnostic import COMMANDS, LOCAL_DETAIL

        responses = self._base_responses()
        factory, sent, _ = self._shell_factory(responses)
        monitor = DeviceMonitor(session_factory=factory, interval=600)
        self.addCleanup(monitor.close)

        # Normal one-shot run (no capture=, no detail=).
        self.assertEqual(monitor.start(profile(), "pw", once=True).result(3), "success")
        until(lambda: not monitor.state("WLC-1")["running"])
        sent_before_open = list(sent)
        expected_cmds = [cmd for cmd, _, _ in COMMANDS]
        self.assertFalse(any(detail_cmd in sent_before_open for detail_cmd in LOCAL_DETAIL))

        state = monitor.state("WLC-1")
        for idx, cmd in enumerate(expected_cmds):
            source = next(s for s in state["sources"] if s["command"] == cmd)
            sidecar = source["capture"]
            self.assertEqual((sidecar["availability"], sidecar["relation"], sidecar["mode"]),
                             ("available", "same_attempt", "once"))
            key = f"{idx:064x}"
            grant = monitor.captures.open_recent("WLC-1", key, sidecar["snapshot_id"])
            self.assertIsNotNone(grant)
            payload = monitor.captures.read_recent("WLC-1", key, grant.snapshot_id, grant.run_id, cmd)
            self.assertIsNotNone(payload)
            self.assertEqual(payload["status"], "parsed")
            self.assertEqual(payload["transport"], "complete")
            self.assertIn(cmd, payload["raw"])
            monitor.captures.discard(key)
        # Opening and reading all 6 commands caused zero additional SSH commands.
        self.assertEqual(sent, sent_before_open)

    def test_periodic_schedule_preserves_distinct_command_run_ids_and_timestamps(self):
        responses = self._base_responses()
        radio_calls = [0]
        base_radio = responses["show ap radio-summary"]

        def next_radio():
            radio_calls[0] += 1
            return base_radio.replace("-94/ 94/ 5", f"-94/ {90 + radio_calls[0]}/ 5")

        responses["show ap radio-summary"] = next_radio
        factory, sent, _ = self._shell_factory(responses)
        monitor = DeviceMonitor(session_factory=factory, interval=.02)
        self.addCleanup(monitor.close)

        monitor.start(profile(), "pw")
        until(lambda: radio_calls[0] >= 2 and any(
            s["command"] == "show ap radio-summary" and s.get("capture", {}).get("snapshot_id")
            for s in monitor.state("WLC-1").get("sources", [])
        ))
        # Wait until round 2 has published radio with a new run_id while inventory stayed on round 1.
        until(lambda: (
            monitor.captures.recent_metadata("WLC-1", "show ap radio-summary") is not None
            and monitor.captures.recent_metadata("WLC-1", "show ap database long") is not None
            and monitor.captures.recent_metadata("WLC-1", "show ap radio-summary").run_id
                != monitor.captures.recent_metadata("WLC-1", "show ap database long").run_id
        ))
        monitor.stop("WLC-1")
        until(lambda: not monitor.state("WLC-1")["running"])

        inv_meta = monitor.captures.recent_metadata("WLC-1", "show ap database long")
        radio_meta = monitor.captures.recent_metadata("WLC-1", "show ap radio-summary")
        self.assertEqual(inv_meta.mode, "routine")
        self.assertEqual(radio_meta.mode, "routine")
        self.assertNotEqual(inv_meta.run_id, radio_meta.run_id)
        self.assertEqual(sent.count("show ap database long"), 1)
        # After normal stop, both snapshots remain readable with zero extra SSH.
        sent_after_stop = list(sent)
        for idx, meta in enumerate((inv_meta, radio_meta)):
            key = f"{idx + 10:064x}"
            grant = monitor.captures.open_recent("WLC-1", key, meta.snapshot_id)
            self.assertIsNotNone(grant)
            payload = monitor.captures.read_recent("WLC-1", key, grant.snapshot_id, grant.run_id, meta.command)
            self.assertIsNotNone(payload)
            monitor.captures.discard(key)
        self.assertEqual(sent, sent_after_stop)

    def test_parse_failure_cpu_gate_and_unattributable_preserve_previous_observations_and_relations(self):
        responses = self._base_responses()
        round_no = [0]
        base_cpu = responses["show cpuload"]
        base_radio = responses["show ap radio-summary"]

        def dynamic_cpu():
            round_no[0] += 1
            return "user 75%, system 5%, idle 20%" if round_no[0] == 3 else base_cpu

        def dynamic_radio():
            if round_no[0] == 2:
                return base_radio.replace("Total Radios:2", "Total Radios:3")
            if round_no[0] == 4:
                return b"show ap radio-summary\r\nPassword: secret\r\n" + base_radio.replace("\n", "\r\n").encode() + b"\r\n(SYNTH) [md] # "
            return base_radio

        responses["show cpuload"] = dynamic_cpu
        responses["show ap radio-summary"] = dynamic_radio
        factory, _, _ = self._shell_factory(responses)
        monitor = DeviceMonitor(session_factory=factory, interval=600)
        self.addCleanup(monitor.close)
        history = _ObservationHistory()
        session = factory(profile(), "pw", stopped=threading.Event())
        self.addCleanup(session.close)

        with patch.object(monitor, "_publish"):
            # Round 1: normal parsed success.
            state1 = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
            radio1 = next(s for s in state1["sources"] if s["command"] == "show ap radio-summary")
            self.assertEqual(radio1["status"], "parsed")
            self.assertEqual((radio1["capture"]["availability"], radio1["capture"]["relation"]), ("available", "same_attempt"))

            # Round 2: radio parse_error -> failure capture published while last good Radio rows remain.
            state2 = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
            radio2 = next(s for s in state2["sources"] if s["command"] == "show ap radio-summary")
            self.assertEqual(radio2["status"], "parse_error")
            self.assertEqual(radio2["capture"]["availability"], "available")
            self.assertEqual(radio2["capture"]["relation"], "same_attempt")
            self.assertNotEqual(radio2["capture"]["snapshot_id"], radio1["capture"]["snapshot_id"])
            self.assertIsNotNone(radio2["last_success_at"])
            self.assertIn("이전 값", str(state2["tables"]["Radio"][1]))
            key = "a" * 64
            grant = monitor.captures.open_recent("WLC-1", key, radio2["capture"]["snapshot_id"])
            payload = monitor.captures.read_recent("WLC-1", key, grant.snapshot_id, grant.run_id, "show ap radio-summary")
            self.assertEqual(payload["status"], "parse_error")
            self.assertIn("Total Radios:3", payload["raw"])
            monitor.captures.discard(key)

            # Round 3: CPU >= 70% gates wireless -> radio keeps round 2 snapshot as previous_attempt.
            state3 = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
            radio3 = next(s for s in state3["sources"] if s["command"] == "show ap radio-summary")
            self.assertEqual(radio3["status"], "cpu_protection")
            self.assertEqual(radio3["capture"]["snapshot_id"], radio2["capture"]["snapshot_id"])
            self.assertEqual(radio3["capture"]["relation"], "previous_attempt")

            # Round 4: unattributable raw response (sensitive line in raw) preserves previous snapshot with unattributable.
            state4 = monitor._poll(profile(), session, threading.Event(), once=True, history=history)
            radio4 = next(s for s in state4["sources"] if s["command"] == "show ap radio-summary")
            self.assertEqual(radio4["capture"]["availability"], "unattributable")
            self.assertEqual(radio4["capture"]["relation"], "previous_attempt")
            self.assertEqual(radio4["capture"]["snapshot_id"], radio2["capture"]["snapshot_id"])

    def test_capture_exceptions_budget_exhaustion_and_large_reply_do_not_break_collection(self):
        from awqm.local_capture import CaptureStore, RAW_LIMIT

        # Build a valid > 128 KiB AP Database response so capture truncates while parser parses every row.
        rows = [[f"BIG-AP-{i:04d}", "GROUP", "535", f"192.0.{i // 250}.{i % 250 + 1}", "Up 1d",
                 "198.51.100.1", "198.51.100.9", f"02:00:00:{i // 256:02x}:{i % 256:02x}:01", f"SER-{i:04d}"]
                for i in range(1, 1301)]
        big_inventory = table("AP Database",
            ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
            rows, f"Total APs:{len(rows)}")
        self.assertGreater(len(big_inventory.encode("utf-8")), RAW_LIMIT)

        responses = self._base_responses()
        responses["show ap database long"] = big_inventory
        factory, _, sessions = self._shell_factory(responses)
        monitor = DeviceMonitor(session_factory=factory, interval=600)
        self.addCleanup(monitor.close)
        self.assertEqual(monitor.start(profile(), "pw", once=True).result(5), "success")
        until(lambda: not monitor.state("WLC-1")["running"])
        inv_source = next(s for s in monitor.state("WLC-1")["sources"] if s["command"] == "show ap database long")
        # Parser received the full untruncated reply and parsed all 1300 APs.
        self.assertEqual((inv_source["status"], inv_source["rows"]), ("parsed", 1300))
        self.assertTrue(inv_source["capture"]["truncated"])
        self.assertEqual(inv_source["capture"]["availability"], "available")

        # Tiny byte budget -> capacity_limited capture metadata, normal parsing still succeeds.
        tiny_store = CaptureStore(recent_max_bytes=64)
        self.addCleanup(tiny_store.close)
        factory2, _, _ = self._shell_factory(self._base_responses())
        monitor2 = DeviceMonitor(session_factory=factory2, interval=600, captures=tiny_store)
        self.addCleanup(monitor2.close)
        self.assertEqual(monitor2.start(profile(), "pw", once=True).result(3), "success")
        until(lambda: not monitor2.state("WLC-1")["running"])
        radio_src = next(s for s in monitor2.state("WLC-1")["sources"] if s["command"] == "show ap radio-summary")
        self.assertEqual((radio_src["status"], radio_src["rows"]), ("parsed", 2))
        self.assertEqual(radio_src["capture"]["availability"], "capacity_limited")

        # Injected exception in receive/finish/publish_recent must not close SSH or fail parsing.
        factory3, _, sessions3 = self._shell_factory(self._base_responses())
        monitor3 = DeviceMonitor(session_factory=factory3, interval=600)
        self.addCleanup(monitor3.close)
        real_begin = monitor3.captures.begin_recent

        def exploding_begin(*args, **kwargs):
            run = real_begin(*args, **kwargs)
            run.receive = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("injected receive"))
            run.finish = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("injected finish"))
            return run

        with patch.object(monitor3, "_publish"), \
             patch.object(monitor3.captures, "begin_recent", exploding_begin), \
             patch.object(monitor3.captures, "publish_recent", side_effect=RuntimeError("injected publish")):
            session = factory3(profile(), "pw", stopped=threading.Event())
            self.addCleanup(session.close)
            state = monitor3._poll(profile(), session, threading.Event(), once=True)
            self.assertIsNotNone(session.channel)
            radio_ok = next(s for s in state["sources"] if s["command"] == "show ap radio-summary")
            self.assertEqual((radio_ok["status"], radio_ok["rows"]), ("parsed", 2))
