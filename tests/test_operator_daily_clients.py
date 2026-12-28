"""Today peak only trusts exact-scope, coherent unique-association results."""
import unittest

from awqm.operator_daily_clients import OperatorDailyClients


DAY = 1796828400  # Thursday KST 00:00
A, B = "WLC-1", "WLC-2"


def frame(first, second, *, counts=(7, 4), merged=10, second_status="success"):
    def wlc(at, n, status):
        return {"snapshot": {"connected": True, "status": status, "generation": 1,
                              "last_success_generation": 1, "last_success_at": at},
                "active_clients": n}
    return {"expected_controllers":2, "cohort_controllers":[A,B],
            "cohort_active_clients":merged, "cohort_observed_at":min(first,second),
            "cohort_newest_observed_at":max(first,second),
            "controllers":{A:wlc(first, counts[0],"success"), B:wlc(second,counts[1],second_status)}}


class OperatorDailyClientsTest(unittest.TestCase):
    def setUp(self):
        self.rollup = OperatorDailyClients()

    def ingest(self, at, raw, *, roster=(A,B), **meta):
        self.rollup.ingest(at, roster, raw, {"available":True,"published_at":at,**meta})

    def test_keeps_exact_unique_cohort_not_sum_or_partial(self):
        at=DAY+36000
        self.ingest(at+10,frame(at,at+5))
        both=self.rollup.read(at+10, (A,B))
        self.assertEqual(both,{"clients":10,"at":at,"newest_at":at+5,"controllers":2})
        self.assertEqual(self.rollup.read(at+10,(A,))["clients"],7)
        self.assertIsNone(self.rollup.read(at+10,(A,"WLC-3")))
        self.ingest(at+140,frame(at+100,at+140,merged=99,second_status="parse_error"))
        self.assertEqual(self.rollup.read(at+140,(A,B)),both)
        self.ingest(at+300,frame(at+239,at+299,merged=99))
        self.assertEqual(self.rollup.read(at+300,(A,B)),both)
        self.ingest(at+308,frame(at+305,at+306,merged=99),storage_error="fixture")
        self.assertEqual(self.rollup.read(at+308,(A,B)),both)

    def test_kst_hours_roster_change_clock_rollback_and_zero(self):
        at=DAY+7*3600
        self.ingest(at+3,frame(at+1,at+2,merged=50))
        business=at+3600
        self.ingest(business+3,frame(business+1,business+2,counts=(0,0),merged=0))
        self.assertEqual(self.rollup.read(business+3,(B,A))["clients"],50)
        self.assertEqual(self.rollup.read(business+3,(A,B),business_hours=True)["clients"],0)
        self.assertIsNone(self.rollup.read(DAY+86400,(A,B)))
        self.ingest(business+4,frame(business+3,business+3),roster=(A,"WLC-3"))
        self.assertIsNone(self.rollup.read(business+4,(A,B)))
        self.assertIsNone(self.rollup.read(business+4,(A,)))
        self.ingest(business+5,frame(business+4,business+4))
        self.assertIsNotNone(self.rollup.read(business+5,(A,B)))
        self.assertIsNone(self.rollup.read(business+4,(A,B)))
        self.ingest(business-1,None)
        self.assertIsNone(self.rollup.read(business+5,(A,B)))

    def test_thirty_completed_days_same_scope_zero_and_current_are_distinct(self):
        day=DAY+35*86400
        for delta,count in ((-31,88),(-30,55),(-1,0),(0,99)):
            at=day+delta*86400+36000
            self.ingest(at+1,frame(at,at,merged=count))
        now=day+36003
        out=self.rollup.compare_window(now,(A,B))
        self.assertEqual((out["start"],out["end"],out["eligible_days"],out["observed_days"]),
                         (day-30*86400,day,30,2))
        self.assertEqual(out["reference"]["clients"],55)
        self.assertEqual(out["today"]["clients"],99)
        self.assertEqual(out["delta"],44)
        self.assertEqual(self.rollup.compare_window(now,(A,))["reference"]["clients"],7)
        self.assertIsNone(self.rollup.compare_window(now,(A,"WLC-9")))
        next_day=day+86400
        no_today=self.rollup.compare_window(next_day,(A,B))
        self.assertIsNone(no_today["today"])
        self.assertEqual(no_today["reference"]["clients"],99)
        self.ingest(next_day,None,roster=(A,"WLC-3"))
        self.assertIsNone(self.rollup.compare_window(next_day,(A,B)))
        self.assertIsNone(self.rollup.compare_window(next_day,(A,))["reference"])
        self.rollup.reset()
        self.assertIsNone(self.rollup.compare_window(next_day,(A,)))

    def test_thirty_day_business_filters_prior_and_today_eligibility(self):
        friday=DAY+86400
        for at,count in ((DAY+7*3600,90),(DAY+8*3600,0),(friday+10*3600,2)):
            self.ingest(at,frame(at,at,merged=count))
        status=self.rollup.compare_window(friday+11*3600,(A,B),business_hours=True)
        self.assertEqual((status["reference"]["clients"],status["observed_days"],status["delta"]),(0,1,2))
        self.assertLess(status["eligible_days"],30)

    def test_wrong_sample_stamp_duplicate_cohort_and_legacy_meta(self):
        at=DAY+36000
        self.ingest(at+1,None,active_clients=100,association_coverage=2)
        raw=frame(at,at)
        raw["cohort_observed_at"] -= 1
        self.ingest(at+2,raw)
        raw=frame(at,at)
        raw["cohort_controllers"].append(A)
        self.ingest(at+3,raw)
        self.assertIsNone(self.rollup.read(at+3,(A,B)))
        self.assertEqual(self.rollup.read(at+3,(A,))["clients"],7)

    def test_diagnostic_publish_captures_real_admitted_association_only(self):
        from tempfile import TemporaryDirectory

        from awqm.diagnostic_view import DiagnosticView
        from awqm.storage import Store

        now = DAY+36000
        with TemporaryDirectory() as root:
            view = DiagnosticView(Store(root, mode="diagnostic"),lambda:now,selected_controllers=(A,B))
            view.publish({"client_count":frame(now-8,now-2,merged=10)})
            peak = view.operator_daily_clients.read(now,(A,B))
            self.assertEqual((peak["clients"],peak["at"],peak["newest_at"]),(10,now-8,now-2))
            view.publish({"client_count":frame(now-1,now,merged=50),"paused":True})
            self.assertEqual(view.operator_daily_clients.read(now,(A,B)),peak)
            view.publish({"client_count":frame(now-1,now,merged=80)},available=False)
            self.assertEqual(view.operator_daily_clients.read(now,(A,B)),peak)

    def test_rf_peak_focus_never_falls_back_to_same_name_sibling(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit

        from awqm.diagnostic_view import DiagnosticView
        from awqm.operations_queries import read_query
        from awqm.model import Radio
        from awqm.search_filters import maintenance_id
        from awqm.storage import Store

        now = DAY+36000
        physical = "lab:02:00:00:00:aa:01"
        radio = Radio(physical+":0",physical,"FixtureAP",A,"5GHz",44,now-1,70,2,-95,
                      source="aos8-cli-unvalidated")
        sibling = Radio(physical+":1",physical,"FixtureAP",A,"5GHz",48,now-1,71,2,-95,
                        source="aos8-cli-unvalidated")
        with TemporaryDirectory() as root, Store(root,mode="diagnostic") as store:
            for row in (radio,sibling):
                store.save(row)
            view=DiagnosticView(store,lambda:now,selected_controllers=(A,B))
            view.publish({},[(row.radio_id,row.observed_at) for row in (radio,sibling)])
            anchor=view.token(radio.radio_id)
            alternate=view.token(sibling.radio_id)
            maintenance=maintenance_id(view,physical)
            def read(suffix=""):
                return read_query(urlsplit("/api/rf/hourly"+suffix),view,lambda *_:None)[1]
            view.operator_hourly_rf.ingest(now,[(maintenance,{"controller":A,"band":"5GHz","id":anchor,
                "ap_name":"FixtureAP","utilization":93,"interference":3,"noise":-100,"observed_at":now-32})])
            peak=read()["peak_utilization"]
            self.assertEqual(peak["focus"],{"radio":anchor,"controller":A,"at":now-32})
            self.assertNotIn(alternate,str(peak))
            self.assertNotIn(physical,str(peak))
            self.assertEqual(read("?maintenance="+maintenance)["peak_utilization"], read()["peak_utilization"])
            view.publish({},[(sibling.radio_id,sibling.observed_at)])
            peak=read()["peak_utilization"]
            self.assertEqual(peak["utilization"],93)
            self.assertNotIn("focus",peak)
            self.assertIsNone(read("?controller="+B)["peak_utilization"])

    def test_client_focus_requires_current_exact_peak_and_uses_only_measured_scope(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit

        from awqm.diagnostic_view import DiagnosticView
        from awqm.operations_queries import read_query
        from awqm.storage import Store

        at = DAY + 36000
        now = [at - 1802]
        with TemporaryDirectory() as root, Store(root, mode="diagnostic") as store:
            view = DiagnosticView(store, lambda: now[0], selected_controllers=(A, B))

            def publish(stamp, value, **kwargs):
                now[0] = stamp + 1
                view.publish({"client_count":frame(stamp, stamp, counts=(3, 2), merged=value, **kwargs)})

            for offset, count in [(-1803, 3), (-1800, 0), (-400, 99), (0, 4),
                                  (24, 1), (300, 2), (1800, 3)]:
                publish(at+offset, count, **({"second_status":"parse_error"} if count==99 else {}))

            def read(center, suffix=""):
                path = urlsplit(f"/api/rf/hourly?client_focus_at={center}{suffix}")
                return read_query(path, view, lambda *_:None)[1].get("client_focus")

            focus = read(at)
            self.assertEqual((focus["start"], focus["end"], focus["at"], focus["controllers"]),
                             (at-1800, at+1800, at, 2))
            self.assertEqual(focus["points"], [{"at":at-1800,"clients":0}, {"at":at,"clients":4},
                                              {"at":at+300,"clients":2}])
            self.assertIsNone(read(at-1))
            self.assertIsNone(read(at, "&controller=WLC-1"))
            self.assertIsNone(read(at, "&band=5GHz"))
            publish(at+1801, 8)
            self.assertIsNone(read(at))
            self.assertIsNotNone(read(at+1801))
            view.reset_operator_daily_peaks()
            self.assertIsNone(read(at+1801))

    def test_existing_whole_day_route_keeps_peaks_distinct_and_protects_scope(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit

        from awqm.diagnostic_view import DiagnosticView
        from awqm.operations_queries import read_query
        from awqm.storage import Store

        now = DAY+36000
        with TemporaryDirectory() as root:
            view=DiagnosticView(Store(root,mode="diagnostic"),lambda:now,selected_controllers=(A,B))
            view.publish({"client_count":frame(now-8,now-2,merged=10)})
            view.operator_hourly_rf.ingest(now,[("sample",{"controller":A,"band":"5GHz",
                "ap_name":"Known AP","utilization":93,"interference":3,"noise":-100,"observed_at":now-32})])
            def read(suffix=""):
                return read_query(urlsplit("/api/rf/hourly"+suffix),view,lambda *_:None)[1]
            out=read()
            self.assertEqual(out["peak_clients"]["clients"],10)
            comparison=read("?client_peak_days=30")["client_peak_comparison"]
            self.assertEqual(comparison["today"]["clients"],10)
            self.assertIsNone(comparison["reference"])
            self.assertEqual(comparison["observed_days"],0)
            self.assertIsNone(read("?client_peak_days=30&band=5GHz")["client_peak_comparison"])
            with self.assertRaises(ValueError):
                read("?client_peak_days=30&client_focus_at="+str(now-8))
            with self.assertRaises(ValueError):
                read("?client_peak_days=300")
            self.assertEqual(out["peak_utilization"]["at"],now-32)
            self.assertNotEqual(out["peak_clients"]["at"],out["peak_utilization"]["at"])
            self.assertIsNone(read("?band=5GHz")["peak_clients"])
            self.assertIsNone(read("?controller=WLC-3")["peak_clients"])
            self.assertIsNone(read("?controller=WLC-3")["peak_utilization"])
            self.assertEqual(read("?controller=WLC-1")["peak_clients"]["clients"],7)
            self.assertNotIn("peak_clients",read("?start="+str(now)))
            view.reset_operator_daily_peaks()
            self.assertIsNone(read()["peak_clients"])
            self.assertIsNone(read()["peak_utilization"])
