"""Cluster cards count only aligned, positively available status and metrics."""
import unittest

from awqm import operations_overview as overview


class ClusterScopeSummaryTests(unittest.TestCase):
    def test_partial_samples_keep_selected_member_denominator(self):
        summary = overview.cluster_resource_summary([
            {"id":"A1","ssh_connection":{"status":"connected"},"last_success_at":95,
             "resource_collection":{"cpu":0,"cpu_status":"observed","memory":40,"memory_status":"observed"}},
            {"id":"A2","ssh_connection":{"status":"disconnected"},"last_success_at":85,
             "resource_collection":{"cpu":99,"cpu_status":"stale","memory":98,"memory_status":"stale"}},
            {"id":"A3","ssh_connection":{"status":"connected"},"last_success_at":105,
             "resource_collection":{"cpu":20,"cpu_status":"observed","memory":None,"memory_status":"unavailable"}},
            {"id":"B1","ssh_connection":{"status":"connected"},"last_success_at":99,
             "resource_collection":{"cpu":70,"cpu_status":"observed","memory":35,"memory_status":"observed"}},
        ], ("A1","A2","A3","A4"), 100)
        self.assertEqual(summary["members"],4)
        self.assertEqual(summary["connection"],{"connected":2,"disconnected":1,"unconfirmed":1})
        self.assertEqual(summary["cpu"],{"mean":10,"max":20,"samples":2})
        self.assertEqual(summary["memory"],{"mean":40,"max":40,"samples":1})
        self.assertEqual(summary["last_success_at"],95)

    def test_deduplicated_association_cohorts_do_not_add_counts_or_shift_sample_time(self):
        from types import SimpleNamespace
        from awqm.client_count_aggregation import cluster_association_cohorts
        def sample(at, *macs):
            return SimpleNamespace(observed_at=at, data=[{
                "client_mac": mac, "active": True, "ap_name": "fixture",
                "bssid": "fixture-bss", "ssid": "fixture-ssid",
            } for mac in macs])
        rows = cluster_association_cohorts(
            (("A","B"),("C","D"),("E","F")),
            {"A":sample(100,"fixture1","fixture2"),"B":sample(105,"fixture1"),
             "C":sample(100,"other"),"D":sample(150,"other"),"E":sample(100)})
        self.assertEqual([item["members"] for item in rows], [("A","B"),("E","F")])
        self.assertEqual(rows[0]["active"], 2)
        self.assertEqual(rows[0]["observed_at"], 100)
        self.assertEqual(rows[0]["newest_at"], 105)
        self.assertEqual(rows[1]["observed_members"], ("E",))
        self.assertEqual(rows[1]["active"], 0)
        self.assertNotIn("fixture1", repr(rows))

    def test_same_mac_different_locations_are_not_promoted_to_true_sessions(self):
        from types import SimpleNamespace
        from awqm.client_count_aggregation import cluster_association_cohorts

        def row(mac, ap, bss, *, aid, associated_for, num_assoc, active=True):
            return {"client_mac": mac, "active": active, "ap_name": ap, "bssid": bss,
                    "ssid": "test-ssid", "aid": aid, "association_time": associated_for,
                    "num_assoc": num_assoc}

        left = [row("duplicate", "AP1", "B1", aid=1, associated_for="0m:20s", num_assoc=4),
                row("ambiguous", "AP1", "B1", aid=3, associated_for="2m:00s", num_assoc=7)]
        right = [row("duplicate", "AP1", "B1", aid=2, associated_for="0m:24s", num_assoc=5),
                 row("ambiguous", "AP2", "B2", aid=3, associated_for="0m:03s", num_assoc=1),
                 row("inactive", "AP2", "B2", aid=4, associated_for="0m:08s", num_assoc=1, active=False)]
        cohort, = cluster_association_cohorts((("A", "B"),), {
            "A": SimpleNamespace(observed_at=100, data=left),
            "B": SimpleNamespace(observed_at=105, data=right),
        })
        self.assertEqual((cohort["active"], cohort["conflicts"]), (1, 1))
        self.assertNotIn("ambiguous", repr(cohort))
        self.assertNotIn("duplicate", repr(cohort))
        self.assertNotIn("B2", repr(cohort))

    def test_cluster_only_count_change_bypasses_identical_fleet_publish_cache(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from awqm.diagnostic_runtime import DashboardPublication
        publish = DashboardPublication(SimpleNamespace(publish=Mock()))
        engine = SimpleNamespace()
        group = {"members": ("A","B"), "observed_members": ("A","B"),
                 "active": 6, "conflicts": 1, "observed_at": 100, "newest_at": 101}
        frame = {"client_count":{"cohort_active_clients": 15, "cluster_cohorts": (group,)}}
        self.assertTrue(publish.publish_if_due(engine, frame, "ok", 1, lambda: 110))
        self.assertFalse(publish.publish_if_due(engine, frame, "ok", 2, lambda: 111))
        changed = {"client_count":{**frame["client_count"], "cluster_cohorts": ({**group,"active":7},)}}
        self.assertTrue(publish.publish_if_due(engine, changed, "ok", 3, lambda: 112))
