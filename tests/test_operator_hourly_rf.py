"""KST hourly reference observations remain separate from policy incidents."""
import unittest

from awqm.operator_hourly_rf import OperatorHourlyRF, kst_day


class OperatorHourlyRFTests(unittest.TestCase):
    def setUp(self):
        self.day = 1796828400  # 2026-12-10 00:00 KST
        self.assertEqual(kst_day(self.day), self.day)
        self.state = OperatorHourlyRF()

    def sample(self, hour, rows, seconds=0):
        now = self.day + hour * 3600 + seconds
        self.state.ingest(now, rows)
        return now

    def row(self, *, ap="token-a", name="AP-A", ctrl="WLC-1", band="5GHz", util=80, noise=-96):
        return (ap, {"ap_name": name, "controller": ctrl, "band": band,
                     "utilization": util, "interference": 2, "noise": noise})

    def read(self, now, **kwargs):
        return self.state.read(now, controllers={"WLC-1", "WLC-2"}, **kwargs)

    def test_counts_each_physical_ap_once_by_worst_measurement(self):
        self.sample(9, [self.row(util=55), self.row(band="2.4GHz", util=80)])
        self.sample(9, [self.row(util=20), self.row(ap="token-b", name="AP-B", util=53)], 200)
        now = self.sample(10, [self.row(util=15)])
        result = self.read(now)
        self.assertEqual(len(result["hours"]), 24)
        self.assertEqual(result["hours"][8]["state"], "unknown")
        self.assertEqual((result["hours"][9]["danger"], result["hours"][9]["watch"]), (1, 1))
        self.assertEqual(result["hours"][10]["state"], "observed")
        self.assertEqual(result["hours"][11]["state"], "future")
        scoped = self.read(now, band="5GHz")
        self.assertEqual((scoped["hours"][9]["danger"], scoped["hours"][9]["watch"]), (0, 2))

    def test_exact_single_hour_scope_others_paused_unmeasured(self):
        self.sample(9, [self.row(), self.row(ap="token-b", ctrl="WLC-2"),
                        self.row(ap="token-c", name="Unmeasured", noise=None)], 3599)
        now = self.sample(10, [self.row(ap="token-d", name="Next hour")])
        nine = self.day+9*3600
        result = self.state.read(now, controllers={"WLC-1"}, start=nine,
                                 excluded={"token-a"}, page=1)
        self.assertEqual(result["start"], nine)
        self.assertEqual(result["end"], nine+3600)
        self.assertEqual(result["total"], 0)
        self.assertFalse(result["rows"])
        result = self.state.read(now, controllers={"WLC-2"}, start=nine)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["rows"][0]["controller"], "WLC-2")
        self.assertNotIn("token-b", str(result))
        with self.assertRaises(ValueError):
            self.read(now, start=nine+1)
        with self.assertRaises(ValueError):
            self.read(now, start=nine+7200)

    def test_midnight_unknown_and_bounded_loss_not_normal(self):
        self.state = OperatorHourlyRF(hour_limit=1)
        now = self.sample(23, [self.row(), self.row(ap="token-b")])
        self.assertEqual(self.read(now)["hours"][23]["state"], "capacity")
        next_day = self.day + 86400
        result = self.read(next_day)
        self.assertEqual(result["hours"][0]["state"], "unknown")
        self.assertEqual(result["hours"][23]["state"], "future")

    def test_pagination_stays_within_exact_hour(self):
        now = self.sample(14, [self.row(ap="token-z", name="AP-Z"),
                               self.row(ap="token-b", name="AP-B", util=50),
                               self.row(ap="token-a", name="AP-A", util=20)])
        one = self.read(now,start=now,page=1,size=1)
        two = self.read(now,start=now,page=2,size=1)
        self.assertEqual(one["total"],2)
        self.assertEqual([one["rows"][0]["ap_name"],two["rows"][0]["ap_name"]],["AP-Z","AP-B"])

    def test_registered_and_configured_scope_are_not_caller_supplied_lists(self):
        from threading import RLock
        from types import SimpleNamespace
        from urllib.parse import urlsplit

        from awqm.operations_queries import read_query

        now = self.sample(11, [self.row(ctrl="WLC-1"), self.row(ctrl="WLC-2"),
                               self.row(ctrl="WLC-3", ap="token-private", name="Outside")])
        view = SimpleNamespace(lock=RLock(), registered_controllers=("WLC-1","WLC-2"),
                               operator_hourly_rf=self.state, clock=lambda: now,
                               hourly_rf_service_exclusions=frozenset())
        ctx = {"registered_controllers": view.registered_controllers,
               "display_groups": {slot: {"id":"fixture-group","type":"cluster"}
                                  for slot in ("WLC-1","WLC-2","WLC-3")}}
        def read(path):
            return read_query(urlsplit(path), view, lambda *_: None, rf_context=ctx)
        path = "/api/rf/hourly?start="+str(now)+"&cluster_group=fixture-group"
        status, detail = read(path)
        self.assertEqual(status, 200)
        self.assertEqual((detail["measured"], detail["total"]), (1, 1))
        self.assertNotIn("Outside", str(detail))
        with self.assertRaises(ValueError):
            read(path + "&controller=WLC-3")
        with self.assertRaises(ValueError):
            read(path + "&cluster_group=fixture-group")
        view.hourly_rf_service_exclusions = frozenset({"token-a"})
        self.assertEqual(read(path)[1]["total"], 0)

    def test_published_samples_have_durable_commit_and_same_generation(self):
        import tempfile

        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.radio_observation_status import RADIO_COMMAND
        from awqm.storage import Store

        with tempfile.TemporaryDirectory() as root:
            store = Store(root,mode="diagnostic")
            now = self.day + 12*3600
            view = DiagnosticView(store, lambda: now)
            ap = "site:02:00:00:00:00:01"
            row = Radio(ap+":0", ap, "Synthetic", "WLC-1", "5GHz", 44, now,
                        90, 2, -90, 15, source="aos8-cli-unvalidated")
            store.save_batch([row])
            info = {"strict_fresh":True,"db_status":"committed","last_db_commit_at":now,
                    "pipeline":{"connected":True,"generation":2,"commands":{RADIO_COMMAND:{
                        "status":"success","last_success_at":now,"last_success_generation":1}}}}
            result = {"radio_observation":{"controllers":{"WLC-1":info}}}
            def measure():
                return view.operator_hourly_rf.read(now, controllers={"WLC-1"}, start=now)
            view.publish(result, [(row.radio_id,now)])
            self.assertEqual(measure()["state"], "unknown")
            info["pipeline"]["commands"][RADIO_COMMAND]["last_success_generation"] = 2
            view.publish(result, [(row.radio_id,now)], available=False)
            self.assertEqual(measure()["state"], "unknown")
            view.publish(result, [(row.radio_id,now)])
            self.assertEqual([r["ap_name"] for r in measure()["rows"]], ["Synthetic"])
            view.publish({**result,"wips_ap_ids":[ap]}, [(row.radio_id,now)])
            self.assertIn(view.token("maintenance-ap\0"+ap), view.hourly_rf_service_exclusions)
