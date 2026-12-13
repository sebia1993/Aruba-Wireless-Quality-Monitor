import tempfile
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.operations_queries import local_path, read_query
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from awqm.storage import Store


class APModelChipTests(unittest.TestCase):
    def setUp(self):
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), mode="diagnostic")
        self.view = DiagnosticView(store, lambda: 2000)
        samples = []
        for seq, (physical, band, channel, wlc) in enumerate(((1, "5GHz", 36, "W1"), (1, "2.4GHz", 1, "W1"),
                                              (2, "5GHz", 36, "W1"), (3, "5GHz", 36, "W2"))):
            key = f"lab:02:00:00:00:00:{physical:02x}"
            samples.append(Radio(f"{key}:{seq}", key, f"LAB-AP-{physical}", wlc, band,
                                 channel, 2000, 50, 10, -96, 3, source="aos8-cli-unvalidated"))
        store.save_batch(samples)
        self.view.publish({}, [(r.radio_id, r.observed_at) for r in samples])
        self.cache = {"ap_model_identity": {
            "W1": {"02:00:00:00:00:01": "ap-535", "02:00:00:00:00:02": "10.0.0.1"},
            "W2": {"02:00:00:00:00:03": "AP-515"},
        }}

    def read(self, source="desktop", **filters):
        return summarize_aps(self.view, source=source, desktop_cache=self.cache, size=1,
                             model_chips=True, **filters)

    def test_counts_physical_aps_before_paging_and_scope_intersects_selection(self):
        payload = self.read()
        self.assertEqual(payload["total"], 3)
        models = payload["model_chips"]
        self.assertEqual([(x["label"], x["total"]) for x in models["items"]], [("AP-515", 1), ("AP-535", 1)])
        self.assertEqual(models["unknown"], 1)
        selected = models["items"][1]["id"]
        self.assertNotIn("02:00:", str(models))
        self.assertEqual(self.read(model=selected)["rows"][0]["ap_name"], "LAB-AP-1")
        self.assertEqual(self.read(model=selected, controller="W2")["total"], 0)
        self.assertEqual(self.read(query="LAB-AP-2")["model_chips"]["unknown"], 1)

    def test_stale_or_service_never_turns_an_unavailable_chip_into_all_results(self):
        selected = self.read()["model_chips"]["items"][0]["id"]
        service = self.read(source="service", model=selected)
        self.assertEqual(service["total"], 0)
        self.assertTrue(service["model_chips"]["selection_unavailable"])
        self.assertEqual(self.read(source="service")["model_chips"]["unknown"], 3)
        self.view.publish({}, (), available=False)
        stale = self.read(model=selected)
        self.assertEqual(stale["total"], 0)
        self.assertEqual(stale["model_chips"]["items"], [])


    def test_endpoint_validates_model_filter_and_keeps_exact_scope(self):
        def api(query):
            return read_query(local_path("/api/observations/aps?" + query), self.view,
                              lambda *args: None, source="desktop", role="operator",
                              desktop_cache=self.cache)

        status, initial = api("model_chips=1&controller=W1")
        self.assertEqual(status, 200)
        selected = initial["model_chips"]["items"][0]["id"]
        status, matched = api("model_chips=1&model=" + selected)
        self.assertEqual((status, matched["total"]), (200, 1))
        self.assertNotIn("unidentified", matched)
        for query in ("model_chips=0", "model=AP-535", "model=" + selected,
                      "model_chips=1&quick=long_down"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                api(query)

    def test_monitor_public_state_never_contains_model_mac_and_cache_expires(self):
        monitor = DeviceMonitor(session_factory=lambda *args: self.fail("device access"))
        self.addCleanup(monitor.close)
        marker = ((("02:00:00:00:00:01", "AP-535"),))
        with monitor._lock:
            monitor._states["W1"] = {"running": True, "stale": False, "observed_at": None,
                                     "host_key_fingerprint": "synthetic-identity",
                                     "_ap_model_identity": (100, "synthetic-identity", marker)}
        with patch("awqm.device_monitor.time.monotonic", return_value=100):
            self.assertNotIn("_ap_model_identity", monitor.state("W1"))
            self.assertEqual(monitor.observation_state("W1")["_ap_model_identity"], marker)
        with patch("awqm.device_monitor.time.monotonic", return_value=101):
            self.assertNotIn("_ap_model_identity", monitor.observation_state("W1"))
        with monitor._lock:
            monitor._states["W1"]["host_key_fingerprint"] = "different-identity"
        with patch("awqm.device_monitor.time.monotonic", return_value=99):
            self.assertNotIn("_ap_model_identity", monitor.observation_state("W1"))
