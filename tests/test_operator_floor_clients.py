import unittest

from awqm.operator_floor_clients import FloorClientHistory, complete_area_counts


OWNER = "192.0.2.5"
WALL = 1_800_000_000 // 3600 * 3600


def ap(i, *, name=None, owner=OWNER, model="AP-535"):
    return dict(mac=f"02:00:00:00:00:{i:02x}", name=name or f"LAB-3F-{i:02}",
                model=model, switch_ip=owner, ip=f"192.0.2.{i+100}")


def samples(rows, counts):
    return {row["mac"]: (((row["name"], row["ip"], ((0, "5GHz"),)), row["model"]), count)
            for row, count in zip(rows, counts)}


class FloorClientTests(unittest.TestCase):
    def test_exact_owner_roster_and_genuine_zero(self):
        rows = [ap(1), ap(2), ap(3, owner="192.0.2.6"), ap(4, model="AP-505")]
        groups = complete_area_counts(rows, samples(rows[:2], [0, 0]), OWNER)
        self.assertEqual(set(groups), {"LAB-3F"})
        self.assertEqual(groups["LAB-3F"][1:3], (2, 0))
        self.assertNotIn(rows[0]["mac"], groups["LAB-3F"][0])

    def test_unknown_owner_missing_member_and_case_ambiguous_name_withhold_total(self):
        rows = [ap(1), ap(2)]
        self.assertEqual(complete_area_counts(rows, samples(rows[:1], [12]), OWNER), {})
        self.assertEqual(complete_area_counts([rows[0], ap(2, owner=None)],
                                              samples(rows[:1], [12]), OWNER), {})
        rows = [ap(1), ap(2, name="lab-3f-01")]
        self.assertEqual(complete_area_counts(rows, samples(rows, [12, 10]), OWNER), {})

    def test_filter_matches_recorded_roster_and_stops_on_unmeasured(self):
        hist = FloorClientHistory()
        rows = [ap(1), ap(2)]
        hist.record(complete_area_counts(rows, samples(rows, [2, 3]), OWNER), 20, WALL + 20)
        hist.record(complete_area_counts(rows, samples(rows, [0, 0]), OWNER), 3620, WALL + 3620)
        self.assertEqual(hist.trend("LAB-3F", WALL + 3621)["points"], [
            {"bucket": WALL, "at": WALL + 20, "clients": 5},
            {"bucket": WALL + 3600, "at": WALL + 3620, "clients": 0}])
        hist.record({}, 3640, WALL + 3640)
        self.assertIsNone(hist.trend("LAB-3F", WALL + 3641))
        single = complete_area_counts(rows[:1], samples(rows[:1], [9]), OWNER)
        hist.record(single, 3660, WALL + 3660)
        self.assertEqual(hist.trend("LAB-3F", WALL + 3661)["points"],
                         [{"bucket": WALL + 3600, "at": WALL + 3660, "clients": 9}])

    def test_latest_sample_per_hour_and_clock_reset(self):
        hist = FloorClientHistory()
        group = lambda n: complete_area_counts([ap(1)], samples([ap(1)], [n]), OWNER)
        hist.record(group(4), 20, WALL + 20)
        hist.record(group(7), 40, WALL + 40)
        hist.record(group(30), 35, WALL + 35)
        self.assertEqual(hist.trend("LAB-3F", WALL + 41)["points"][0]["clients"], 7)
        self.assertIsNone(hist.trend("LAB-3F", WALL + 641))
        hist.record(group(1), 45, WALL + 3620)
        self.assertEqual(hist.trend("LAB-3F", WALL + 3621)["points"], [
            {"bucket": WALL + 3600, "at": WALL + 3620, "clients": 1}])

    def test_missing_hours_and_expiry_do_not_make_synthetic_zeros(self):
        hist = FloorClientHistory()
        for stamp, count in ((20, 33), (3600 * 5 + 20, 0), (86400 * 14 + 20, 6)):
            hist.record(complete_area_counts([ap(1)], samples([ap(1)], [count]), OWNER),
                        stamp, WALL + stamp)
        result = hist.trend("LAB-3F", WALL + 86400 * 14 + 21)
        self.assertEqual(result["roster_size"], 1)
        self.assertEqual([r["clients"] for r in result["points"]], [0, 6])



class FloorCollectorTests(unittest.TestCase):
    def test_desktop_records_only_admitted_complete_regular_collection(self):
        from threading import Event
        from awqm.device_monitor import DeviceMonitor, _ObservationHistory, INVENTORY, ACTIVE, ASSOCIATION
        from awqm.device_profiles import DeviceProfile
        from test_ap_client_surge import APClientSurgeSourceTests

        f = APClientSurgeSourceTests()
        monitor = DeviceMonitor(interval=60)
        self.addCleanup(monitor.close)
        profile, history = DeviceProfile("WLC-A", f.host, "fixture"), _ObservationHistory()

        def feed(count, clock, *, focused=False, claimed=None):
            inv, active, assoc = f.fixtures(count, clock, claimed=claimed)
            inv.rows[0]["name"] = active.rows[0]["name"] = "LAB-3F-01"
            for row in assoc.rows:
                row["ap_name"] = "LAB-3F-01"
            sources = {INVENTORY: inv, ACTIVE: active, ASSOCIATION: assoc}
            return monitor._update_ap_client_surge(
                profile, history, Event(), True, {k: v.rows for k, v in sources.items() if k != ASSOCIATION},
                {k: {"status":"parsed", "diagnostics":v.diagnostics} for k,v in sources.items()},
                {k: v.at for k, v in sources.items()}, assoc.rows, None, clock + 2, WALL + clock + 2,
                focused=focused)

        self.assertIsNotNone(feed(0, 800))
        self.assertEqual(history.ap_client_surge.floor_clients("LAB-3F", WALL+802)["points"][0]["clients"], 0)
        self.assertIsNotNone(feed(3, 900, claimed=5))
        self.assertIsNone(history.ap_client_surge.floor_clients("LAB-3F", WALL+902))
        self.assertIsNone(feed(3, 950, focused=True))
        self.assertIsNone(history.ap_client_surge.floor_clients("LAB-3F", WALL+952))

    def test_service_uses_existing_authenticated_reader_and_cpu_stop(self):
        from unittest.mock import patch
        from awqm.worker import ControllerWorker
        from test_aos8 import sample, table
        from test_worker import Clock, Session

        inv, active, _, _ = sample()
        cpu, inventory, detail, association = (
            "show cpuload", "show ap database long", "show ap active details", "show ap association")
        clock = Clock()
        clock.t = 1000
        session = Session({
            cpu: "user 10%, system 10%, idle 80%",
            inventory: inv.replace("DEMO-AP", "LAB-3F-01"),
            detail: active.replace("DEMO-AP", "LAB-3F-01").replace(
                "44+/18/24/12", "44+/18/24/2").replace("6/12/20/4", "6/12/20/0"),
            association: table("Association Table",
                               ["Name", "bssid", "mac", "auth", "assoc", "essid", "Flags"],
                               [["LAB-3F-01", "02:00:00:00:00:11", f"02:00:00:00:01:{i:02x}",
                                 "y", "y", "Demo SSID", "WAB"] for i in range(2)], "Num Clients:2"),
        })
        worker = ControllerWorker("WLC-A", lambda: session, clock.now, lambda: WALL + clock.t,
                                  mode="standard", ap_surge_host="192.0.2.1")
        self.addCleanup(worker.close)

        def run(command):
            worker.schedule.due.update({cmd: float("inf") for cmd in worker.schedule.due})
            worker.schedule.due[command] = clock.t
            reading = worker.tick()
            self.assertEqual((reading.command, reading.status), (command, "success"))
            clock.t += 1

        with patch("awqm.worker.fingerprint", return_value="fixture-host-key"):
            for command in (cpu, inventory, detail, association):
                run(command)
            calls = session.calls.copy()
            report = worker._ap_surge_history.floor_clients("LAB-3F", WALL + clock.t)
            self.assertEqual([row["clients"] for row in report["points"]], [2])
            self.assertEqual(session.calls, calls)
            session.responses[cpu] = "user 65%, system 5%, idle 30%"
            run(cpu)
            self.assertIsNone(worker._ap_surge_history.floor_clients("LAB-3F", WALL + clock.t))


class FloorAreaQueryTests(unittest.TestCase):
    def test_current_members_exact_area_token_and_publication(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.operations_queries import floor_client_response
        from awqm.storage import Store

        rows = [ap(1), ap(2)]
        history = FloorClientHistory()
        history.record(complete_area_counts(rows, samples(rows, [4, 0]), OWNER), 20, WALL + 20)
        with TemporaryDirectory() as temp, Store(temp, mode="diagnostic") as store:
            radios = [
                Radio("lab:"+r["mac"]+":0", "lab:"+r["mac"], r["name"], "WLC-A", "5GHz", 44,
                      WALL + 20, 20, 12, -90, source="aos8-cli-unvalidated") for r in rows
            ]
            for radio in radios:
                store.save(radio)
            view = DiagnosticView(store, lambda: WALL + 21, selected_controllers=("WLC-A",))
            view.publish({}, [(radio.radio_id, WALL + 20) for radio in radios])
            area = view.token("operator-area\0lab\0WLC-A\0LAB-3F")
            def get(*, token=area, slots=("WLC-A",), source=history):
                return floor_client_response(urlsplit("/api/observations/area-client-trend?id="+token),
                    view, slots=slots,
                    lookup=lambda slot,label,expected: source.trend(label,WALL+21,expected_members=expected))
            status, result = get()
            self.assertEqual(status, 200)
            self.assertEqual(result["trend"]["points"][0]["clients"], 4)
            self.assertNotIn(rows[0]["mac"], str(result))
            self.assertEqual(get(slots=("WLC-B",))[0], 404)
            self.assertEqual(get(token="0"*32)[0], 404)
            wrong = FloorClientHistory()
            wrong.record(complete_area_counts(rows[:1], samples(rows[:1], [99]), OWNER), 20, WALL+20)
            self.assertIsNone(get(source=wrong)[1]["trend"])
            view.pending_writes_blocked = True
            self.assertIsNone(get()[1]["trend"])


class FloorWeekTests(unittest.TestCase):
    WEEK = 7*86400

    def setUp(self):
        from datetime import datetime
        self.MON = int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
        self.aps = [ap(1), ap(2, name="LAB-4F-02"), ap(3, name="LAB-5F-03")]
        self.expected = {r["name"].rsplit("-",1)[0]: {r["mac"]} for r in self.aps}
        self.history = FloorClientHistory()

    def put(self, offset, values, *, rooms=None):
        rooms = self.aps if rooms is None else rooms
        at = self.MON + offset
        self.history.record(complete_area_counts(rooms,samples(rooms,values),OWNER),
                            2*self.WEEK+offset,at)

    def test_rank_common_completed_kst_hours_with_missing_and_zero(self):
        hr = 3600
        for i, values in ((0, (1,8,2)),(1,(4,3,4)),(2,(0,6,3)),(3,(56,55,54)),(4,(999,999,999))):
            self.put(-self.WEEK+i*hr+5,values)
        self.put(5,(4,4,2))
        self.put(hr+5,(7,0,4))
        self.put(2*hr+5,(3,5,3))
        self.put(3*hr+5,(5,5))  # one area absent, so no ranking on this hour
        self.put(4*hr+5,(33,44,55))  # current hour, not complete
        report = self.history.weekly(self.expected,self.MON+4*hr+6)
        self.assertEqual((report["week_start"],report["state"],report["completed_hours"],report["matched_hours"]),
                         (self.MON,"observed",4,3))
        self.assertEqual(report["increases"],[{"label":"LAB-3F","this_sum":14,"prior_sum":5}])
        self.assertEqual(report["decreases"],[{"label":"LAB-4F","this_sum":9,"prior_sum":17}])
        self.assertEqual(report["unchanged"],1)

    def test_prior_hours_not_carried_past_monday_and_missing_is_not_zero(self):
        self.put(-20,(99,99,99))
        self.put(10,(1,2,3))
        result=self.history.weekly(self.expected,self.MON+12)
        self.assertEqual((result["completed_hours"],result["state"],result["matched_hours"]),(0,"insufficient",0))
        self.put(3600+10,(0,0,0))
        self.assertEqual(self.history.weekly(self.expected,self.MON+3611)["matched_hours"],0)

    def test_wrong_physical_cohort_and_changed_roster(self):
        for i in range(3):
            self.put(-self.WEEK+i*3600+5,(1,2,3))
        for i in range(4):
            self.put(i*3600+5,(4,4,4))
        wrong = self.expected | {"LAB-3F":{"02:00:00:00:09:01"}}
        self.assertEqual(self.history.weekly(wrong,self.MON+10807)["state"],"withheld")
        changed = [ap(4,name="LAB-3F-04"),*self.aps[1:]]
        self.put(10820,(9,9,9),rooms=changed)
        exposed = self.expected | {"LAB-3F":{changed[0]["mac"]}}
        self.assertEqual(self.history.weekly(exposed,self.MON+10821)["matched_hours"],0)

    def test_sort_ties_by_label_and_requires_three_shared_hours(self):
        for i in range(2):
            self.put(-self.WEEK+i*3600+5,(0,0,0))
        for i in range(4):
            self.put(i*3600+5,(3,3,5))
        report=self.history.weekly(self.expected,self.MON+10807)
        self.assertEqual((report["state"],report["matched_hours"],report["increases"]),("insufficient",2,[]))
        self.history.clear()
        for i in range(3):
            self.put(-self.WEEK+i*3600+5,(0,0,0))
        for i in range(4):
            self.put(i*3600+5,(3,3,5))
        report=self.history.weekly(self.expected,self.MON+10807)
        self.assertEqual([r["label"] for r in report["increases"]],["LAB-5F","LAB-3F","LAB-4F"])


class FloorWeekQueryTests(unittest.TestCase):
    def test_exact_published_wlc_areas_and_no_private_ids_in_response(self):
        from urllib.parse import urlsplit
        from tempfile import TemporaryDirectory
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.operations_queries import floor_client_response
        from awqm.storage import Store

        now = WALL+20
        rows=[ap(1),ap(2,name="LAB-4F-02"),ap(3,name="LAB-3F-03")]
        with TemporaryDirectory() as temp,Store(temp,mode="diagnostic") as store:
            reports=[]
            for row,controller in zip(rows,("WLC-A","WLC-A","WLC-B")):
                phy="lab:"+row["mac"]
                radio=Radio(phy+":0",phy,row["name"],controller,"5GHz",44,now,20,12,-90,
                            source="aos8-cli-unvalidated")
                store.save(radio)
                reports.append((radio.radio_id,now))
            view=DiagnosticView(store,lambda:now,selected_controllers=("WLC-A","WLC-B"))
            view.publish({},reports)
            ident=view.token("operator-area\0lab\0WLC-A\0LAB-3F")
            seen=[]
            def lookup(slot,groups):
                seen.append((slot,groups))
                return {"state":"observed"}
            q=urlsplit("/api/observations/area-client-week?id="+ident)
            status,result = floor_client_response(q,view,slots=("WLC-A","WLC-B"),lookup=lookup)
            self.assertEqual((status,result["week"]),(200,{"state":"observed"}))
            self.assertEqual(seen,[("WLC-A",{"LAB-3F":frozenset({rows[0]["mac"]}),
                                           "LAB-4F":frozenset({rows[1]["mac"]})})])
            self.assertNotIn(rows[0]["mac"],str(result))
            self.assertEqual(floor_client_response(q,view,slots=("WLC-B",),lookup=lookup)[0],404)
            view.pending_writes_blocked=True
            self.assertIsNone(floor_client_response(q,view,slots=("WLC-A",),lookup=lookup)[1]["week"])
            self.assertEqual(len(seen),1)
