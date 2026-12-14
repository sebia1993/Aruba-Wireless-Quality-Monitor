"""Presentation-only WLC exceptions and bounded pins before pagination."""
import unittest

from awqm.observations_view import summarize_wlcs
from awqm.operations_queries import local_path, read_query


class WlcObservationExceptionPinTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.paused = False
        self.nodes = [
            {"id": "WLC-healthy", "ssh_connection": {"status": "connected"}},
            {"id": "WLC-fault", "ssh_connection": {"status": "auth_blocked"},
             "management_ip": "192.0.2.10"},
            {"id": "WLC-missing", "ssh_connection": {"status": "waiting"}},
            {"id": "WLC-planned", "ssh_connection": {"status": "disconnected"},
             "planned_maintenance_seconds": 120},
            {"id": "WLC-cpu", "ssh_connection": {"status": "connected"}, "cpu": 70,
             "resource_collection": {"cpu_status": "observed"}},
            {"id": "WLC-stale-cpu", "ssh_connection": {"status": "connected"}, "cpu": 95,
             "resource_collection": {"cpu_status": "stale"}},
        ]

    def overview(self, view, filters):
        self.calls += 1
        return {"available": True, "paused": self.paused, "controllers": self.nodes}

    def test_filter_then_pin_then_paginate_without_changing_scope(self):
        data = summarize_wlcs(None, self.overview, exceptions=True,
                              pins=("WLC-cpu", "WLC-healthy"), size=1)
        self.assertEqual(self.calls, 1)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["rows"][0]["id"], "WLC-cpu")
        self.assertEqual(data["rows"][0]["attention_reasons"], ["cpu_protection"])
        self.assertEqual(len(data["registered_controllers"]), len(self.nodes))
        second = summarize_wlcs(None, self.overview, exceptions=True, size=1, page=2,
                                pins=("WLC-cpu", "WLC-healthy"))["rows"][0]
        self.assertEqual(second["attention_reasons"], ["auth_blocked"])
        self.assertIsNone(second["management_ip"])
        self.assertFalse(second["outage_inferred"])
        self.assertEqual(summarize_wlcs(None, self.overview, controller="WLC-healthy",
                         exceptions=True, pins=("WLC-fault",))["rows"], [])
        self.paused = True
        self.assertEqual(summarize_wlcs(None, self.overview, exceptions=True)["rows"], [])

    def test_read_route_enforces_parameters_and_stable_default(self):
        def get(q):
            return read_query(local_path("/api/observations/wlcs?" + q), None, None,
                              overview=self.overview)[1]
        self.assertEqual(get("page=1")["rows"][0]["id"], "WLC-healthy")
        self.assertEqual(get("exceptions=1&pins=WLC-cpu,WLC-healthy&size=1")["rows"][0]["id"], "WLC-cpu")
        for q in ("exceptions=0", "pins=WLC-cpu,WLC-cpu", "pins=unknown%20slot", "pins="):
            with self.subTest(q=q), self.assertRaises(ValueError):
                get(q)
