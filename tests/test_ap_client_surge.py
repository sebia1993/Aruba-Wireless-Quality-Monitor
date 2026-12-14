import unittest

from awqm.ap_client_surge import APClientSurgeHistory, SurgeSource, compare_surge_sources

MAC = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
SCOPE = ("LAB-AP-1", "192.0.2.1", (("slot1", "5GHz"), ("slot2", "2.4GHz")))


class APClientSurgeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.t = APClientSurgeHistory()

    def put(self, count, stamp, *, scope=SCOPE):
        self.t.record({MAC: (scope, count)}, stamp)

    def test_weekday_average_counts_only_completed_same_owner_evidence(self):
        from datetime import datetime
        monday=int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
        offset=monday-8*86400
        def push(stamp,count,*,scope=SCOPE,extra=0):
            self.t.record({MAC:(scope,count)},stamp,observed_at=offset+stamp+extra)
        push(20,99)  # outside the seven completed days
        push(86400+30,0)
        push(86400+60,20)
        push(2*86400+1,30)
        push(8*86400+50,40)  # today's live corroboration is not a completed day
        report=self.t.weekday_clients(MAC,monday+51)
        self.assertEqual(len(report["days"]),7)
        self.assertEqual(report["days"][0],{"weekday":0,"samples":2,"average":10})
        self.assertEqual(report["days"][1],{"weekday":1,"samples":1,"average":30})
        self.assertEqual(report["days"][2],{"weekday":2,"samples":0,"average":None})
        self.assertIsNone(self.t.weekday_clients(OTHER,monday+51))
        self.t.reset()  # routine source loss: no label or read until corroborated again
        self.assertIsNone(self.t.weekday_clients(MAC,monday+52))
        push(8*86400+80,2)
        self.assertEqual(self.t.weekday_clients(MAC,monday+82)["days"][0]["samples"],2)
        push(8*86400+90,3,extra=60)  # wall/monotonic diverge; previous days are not comparable
        self.assertEqual(sum(r["samples"] for r in self.t.weekday_clients(MAC,monday+151)["days"]),0)

    def test_weekday_history_never_joins_changed_radio_scope(self):
        from datetime import datetime
        monday=int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
        self.t.record({MAC:(SCOPE,6)},10,observed_at=monday-90)
        changed=(SCOPE[0],SCOPE[1],(("slot3","5GHz"),))
        self.t.retain_confirmable({MAC:(changed,8)})
        self.t.record({MAC:(changed,8)},200,observed_at=monday+100)
        result=self.t.weekday_clients(MAC,monday+101)
        self.assertEqual(sum(row["samples"] for row in result["days"]),0)
        self.t.clear_weekday_clients()
        self.assertIsNone(self.t.weekday_clients(MAC,monday+102))

    def test_gradual_rise_on_comparable_samples_within_ten_minutes(self):
        for stamp, count in ((60, 6), (360, 11), (660, 17)):
            self.put(count, stamp)
        self.assertEqual(self.t.alert(MAC, 660), (6, 17, 60, 660))
        self.assertIsNone(self.t.alert(OTHER, 660))
        self.assertIsNone(self.t.alert(MAC, 659))
        self.assertIsNone(self.t.alert(MAC, 1261))

    def test_absolute_and_relative_bounds_include_confirmed_zero(self):
        for before, after, fires in ((0, 10, True), (0, 9, False), (20, 30, True),
                                     (21, 31, False), (4, 13, False), (30, 44, False), (30, 45, True)):
            with self.subTest(before=before, after=after):
                self.t = APClientSurgeHistory()
                self.put(before, 60)
                self.put(after, 360)
                self.assertEqual(self.t.alert(MAC, 360) is not None, fires)

    def test_gap_scope_change_and_missing_break_comparability(self):
        for mutation in ("expired", "scope", "missing", "explicit_reset"):
            with self.subTest(mutation=mutation):
                self.t = APClientSurgeHistory()
                self.put(1, 50)
                if mutation == "missing":
                    self.t.record({OTHER: (SCOPE, 0)}, 100)
                if mutation == "explicit_reset":
                    self.t.reset()
                at = 651 if mutation == "expired" else 200
                alternate = (*SCOPE[:2], (("slot2", "2.4GHz"),))
                self.put(20, at, scope=alternate if mutation == "scope" else SCOPE)
                self.assertIsNone(self.t.alert(MAC, at))

    def test_independent_disappearance_between_counts_discards_baseline(self):
        self.put(0, 100)
        self.t.retain_confirmable({OTHER: (SCOPE, 24)})
        self.put(22, 400)
        self.assertIsNone(self.t.alert(MAC, 400))

    def test_duplicate_invalid_and_future_queries_never_manufacture_a_rise(self):
        self.put(0, 100)
        self.put(100, 100)
        self.put(100, 90)
        self.assertIsNone(self.t.alert(MAC, 100))
        for value in (None, True, 5.5, -1, 50001):
            self.put(value, 101)
        self.put(20, 200)
        self.assertIsNone(self.t.alert(MAC, 199))
        self.assertIsNone(self.t.alert(MAC, 200))

    def test_bounded_windows_prefer_recent_lowest_comparable_baseline(self):
        for stamp in range(1, 10):
            self.put(0, stamp)
        self.put(10, 10)
        self.assertEqual(self.t.alert(MAC, 10), (0, 10, 9, 10))
        self.assertEqual(len(self.t._samples[MAC][1]), self.t.MAX_SAMPLES)
        self.put(4, 11)
        self.assertIsNone(self.t.alert(MAC, 11))


class APClientSurgeSourceTests(unittest.TestCase):
    host = "192.0.2.10"

    @staticmethod
    def source(kind, rows, stamp):
        return SurgeSource(stamp, rows, {
            "parser_contract": "aos8_"+kind+"_v2", "primary_footer_count": 1,
            "declared_row_count": len(rows),
            "structure": {"stage2": {"parsed_record_count": len(rows), "dropped_row_count": 0,
                                     "batch_complete": True}},
        })

    def fixtures(self, n, at, *, claimed=None):
        inv = [dict(mac=MAC, name="LAB-AP-1", ip="192.0.2.1", switch_ip=self.host, model="AP-535", status="Up")]
        active = [dict(name="LAB-AP-1", ip="192.0.2.1", roles=["A"], radios=[
            {"radio_id":1, "band":"5GHz", "clients":n if claimed is None else claimed},
        ])]
        assoc = [{"client_mac": f"02:01:02:03:04:{i:02x}", "ap_name": "LAB-AP-1",
                  "bssid": "02:00:00:00:00:11", "ssid": "fixture", "active": True} for i in range(n)]
        return (self.source("database_long", inv, at-100), self.source("active_details", active, at-3),
                self.source("association", assoc, at))

    def test_confirmed_zero_and_comparable_rise_with_matching_active(self):
        t = APClientSurgeHistory()
        for n, at in ((0, 400), (10, 700)):
            result = compare_surge_sources(*self.fixtures(n, at), self.host, at+2)
            self.assertEqual(result[MAC][1], n)
            t.record(result, at)
        self.assertEqual(t.alert(MAC, 700), (0, 10, 400, 700))
        self.assertEqual(compare_surge_sources(*self.fixtures(10, 700, claimed=9), self.host, 702), {})

    def test_bad_footer_wrong_parser_skew_or_missing_source_withhold_cohort(self):
        for part, key, value in ((0, "declared_row_count", 2), (1, "primary_footer_count", 0),
                                 (2, "parser_contract", "untrusted"), (2, "primary_footer_count", True)):
            args = list(self.fixtures(10, 700))
            args[part].diagnostics[key] = value
            self.assertIsNone(compare_surge_sources(*args, self.host, 701))
        inv, active, assoc = self.fixtures(10, 700)
        for offset in (-151, 151):
            self.assertIsNone(compare_surge_sources(inv, active._replace(at=700+offset), assoc, self.host, 855))
        self.assertIsNone(compare_surge_sources(inv, active, assoc, self.host, 699))
        self.assertIsNone(compare_surge_sources(inv, None, assoc, self.host, 702))
        assoc.diagnostics["structure"]["stage2"]["batch_complete"] = False
        self.assertIsNone(compare_surge_sources(inv, active, assoc, self.host, 702))

    def test_unknown_model_and_duplicate_inventory_name_cannot_start_a_history(self):
        inv, active, assoc = self.fixtures(10, 700)
        unknown = {**inv.rows[0], "mac": OTHER, "ip": "192.0.2.2", "model": None}
        dup = self.source("database_long", [*inv.rows, unknown], inv.at)
        self.assertEqual(compare_surge_sources(dup, active, assoc, self.host, 701), {})
        unknown = self.source("database_long", [{**inv.rows[0], "model": None}], inv.at)
        self.assertEqual(compare_surge_sources(unknown, active, assoc, self.host, 701), {})


class DesktopClientSurgeTests(unittest.TestCase):
    host = APClientSurgeSourceTests.host
    source = staticmethod(APClientSurgeSourceTests.source)
    fixtures = APClientSurgeSourceTests.fixtures

    def test_desktop_counted_association_projection_and_retraction(self):
        from threading import Event
        from unittest.mock import patch
        from awqm.device_monitor import DeviceMonitor, _ObservationHistory, INVENTORY, ACTIVE, ASSOCIATION
        from awqm.device_profiles import DeviceProfile

        monitor = DeviceMonitor(interval=60)
        self.addCleanup(monitor.close)
        profile = DeviceProfile("WLC-A", self.host, "fixture")
        history = _ObservationHistory()
        stopped = Event()
        monitor._histories[profile.id] = ((profile.host, profile.username, "fixture-key"), history)
        state = {"profile": profile, "host_key_fingerprint": "fixture-key", "running": True, "stale": False}
        monitor._states[profile.id] = state

        def feed(n, stamp, *, omit=(), invalid=False, focused=False):
            inv, active, assoc = self.fixtures(n, stamp)
            samples = {INVENTORY: inv, ACTIVE: active, ASSOCIATION: assoc}
            samples = {cmd: v for cmd, v in samples.items() if cmd not in omit}
            marker = monitor._update_ap_client_surge(
                profile, history, stopped, True,
                {cmd: v.rows for cmd, v in samples.items() if cmd != ASSOCIATION},
                {cmd: {"status": "parsed", "diagnostics": v.diagnostics} for cmd, v in samples.items()},
                {cmd: v.at for cmd, v in samples.items()},
                assoc.rows if ASSOCIATION in samples else None, None, stamp+2, stamp+10002,
                invalid=invalid, focused=focused,
            )
            state.update(_ap_client_surge_publication=marker, observed_at=stamp+10002)

        feed(0, 400)
        feed(10, 700)
        self.assertEqual(history.ap_pre_loss.estimate((MAC,), 703, history.ap_loss_scope).clients, 10)
        self.assertIsNone(history.ap_pre_loss.estimate((MAC,), 702, history.ap_loss_scope).clients)
        with patch("awqm.device_monitor.time.monotonic", return_value=702),                 patch("awqm.device_monitor.time.time", return_value=10702):
            self.assertEqual(monitor.ap_client_surge_reference(profile.id, MAC), (0, 10, 10400, 10700))
            self.assertIsNone(monitor.ap_client_surge_reference(profile.id, OTHER))
            self.assertNotIn("_ap_client_surge_publication", monitor.state(profile.id))
        feed(1, 721, omit=(INVENTORY, ASSOCIATION))
        with patch("awqm.device_monitor.time.monotonic", return_value=723),                 patch("awqm.device_monitor.time.time", return_value=10723):
            self.assertIsNone(monitor.ap_client_surge_reference(profile.id, MAC))
        feed(35, 850)
        with patch("awqm.device_monitor.time.monotonic", return_value=852),                 patch("awqm.device_monitor.time.time", return_value=10852):
            self.assertEqual(monitor.ap_client_surge_reference(profile.id, MAC), (0, 35, 10400, 10850))
            self.assertEqual(monitor.set_planned_maintenance(profile, "1h"), 3600)
            self.assertIsNone(history.ap_pre_loss.estimate((MAC,), 853, history.ap_loss_scope).clients)
            self.assertIsNone(monitor.ap_client_surge_reference(profile.id, MAC))
        with patch("awqm.device_monitor.time.monotonic", return_value=875):
            monitor.set_planned_maintenance(profile, "off")
        feed(45, 1000, focused=True)
        feed(55, 1150)
        with patch("awqm.device_monitor.time.monotonic", return_value=1152),                 patch("awqm.device_monitor.time.time", return_value=11152):
            self.assertIsNone(monitor.ap_client_surge_reference(profile.id, MAC))



class ServiceClientSurgeTests(unittest.TestCase):
    def test_worker_uses_only_regular_authenticated_samples_and_retracts_on_protection(self):
        from unittest.mock import patch
        from awqm.worker import ControllerWorker
        from test_aos8 import sample, table
        from test_worker import Clock, Session

        inv, active, _, _ = sample()
        cpu, inv_cmd, act_cmd, assoc_cmd = (
            "show cpuload", "show ap database long", "show ap active details", "show ap association",
        )
        clock = Clock()
        clock.t = 1000
        session = Session({cpu: "user 10%, system 10%, idle 80%", inv_cmd: inv})
        worker = ControllerWorker("WLC-A", lambda: session, clock.now, lambda: clock.t + 10000,
                                  mode="standard", ap_surge_host="192.0.2.1")
        self.addCleanup(worker.close)

        def run(cmd):
            worker.schedule.due.update({cmd: float("inf") for cmd in worker.schedule.due})
            worker.schedule.due[cmd] = clock.t
            result = worker.tick()
            self.assertIsNotNone(result)
            self.assertEqual((result.command, result.status), (cmd, "success"))
            clock.t += 1

        def inputs(n):
            session.responses[act_cmd] = active.replace("44+/18/24/12", "44+/18/24/"+str(n)).replace(
                "6/12/20/4", "6/12/20/0")
            session.responses[assoc_cmd] = table(
                "Association Table", ["Name","bssid","mac","auth","assoc","essid","Flags"],
                [["DEMO-AP", "02:00:00:00:00:11", f"02:00:00:00:01:{i:02x}",
                  "y", "y", "Demo SSID", "WAB"] for i in range(n)], "Num Clients:"+str(n))

        with patch("awqm.worker.fingerprint", return_value="fixture-host-key"):
            inputs(0)
            for cmd in (cpu, inv_cmd, act_cmd, assoc_cmd):
                run(cmd)
            clock.t = 1300
            inputs(10)
            for cmd in (cpu, act_cmd, assoc_cmd):
                run(cmd)
            mac = "02:00:00:00:00:10"
            self.assertEqual(worker.ap_client_surge_reference(mac), (0, 10, 11003, 11302))
            self.assertIsNone(worker.ap_client_surge_reference(MAC))
            scope = (worker._daily_cpu_key, worker.generation, worker._ap_surge_cutoff)
            self.assertEqual(worker._ap_pre_loss.estimate((mac,), 1303, scope).clients, 10)
            self.assertIsNone(worker._ap_pre_loss.estimate((mac,), 1302, scope).clients)
            self.assertIsNone(worker._ap_pre_loss.estimate((mac,), 1303, (scope[0], scope[1]+1, scope[2])).clients)
            self.assertIsNone(worker._ap_pre_loss.estimate((mac,), 1303, (scope[0], scope[1], 1250)).clients)
            before = session.calls.copy()
            self.assertEqual(worker.ap_client_surge_reference(mac), (0, 10, 11003, 11302))
            self.assertEqual(before, session.calls)
            worker.set_planned_maintenance("1h")
            self.assertIsNone(worker._ap_pre_loss.estimate((mac,), 1304, scope).clients)
            self.assertIsNone(worker.ap_client_surge_reference(mac))
            worker.set_planned_maintenance("off")
            self.assertIsNone(worker.ap_client_surge_reference(mac))
            clock.t = 1400
            for cmd in (cpu, inv_cmd, act_cmd, assoc_cmd):
                run(cmd)
            self.assertIsNone(worker.ap_client_surge_reference(mac))
            clock.t = 1550
            inputs(25)
            for cmd in (cpu, act_cmd, assoc_cmd):
                run(cmd)
            self.assertEqual(worker.ap_client_surge_reference(mac), (10, 25, 11403, 11552))
            clock.t = 1560
            run(inv_cmd)
            inputs(32)
            for cmd in (act_cmd, assoc_cmd):
                run(cmd)
            capture = worker.ap_owner_frame(int(worker.wall())).pre_loss_counts
            self.assertEqual(capture.estimate((mac,)).clients, 25)
            self.assertEqual(capture.estimate((mac,)).loss_at, 1560)
            self.assertEqual(capture.estimate((mac,)).baseline_at, 1552)
            session.responses[cpu] = "user 65%, system 5%, idle 30%"
            run(cpu)
            self.assertIsNone(worker._ap_pre_loss.estimate((mac,), 1565, scope).clients)
            self.assertIsNone(worker.ap_client_surge_reference(mac))



if __name__ == "__main__":
    unittest.main()
