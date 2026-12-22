from pathlib import Path
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from awqm import hang_web
from awqm.service_config import HangPolicy, load_config, load_hang_policy, set_hang_pilot
from awqm.storage import Store


class PublishedView:
    anchor = "a" * 32
    physical = "test:02:00:00:00:00:08"

    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.rows = [{"id": self.anchor, "ap_name": "Synthetic AP"}]
        self.ap_index = {self.anchor: self.physical}

    def physical_interest_target(self, anchor):
        return self.ap_index.get(anchor)


class HangWebTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.view = PublishedView(Store(self.root / "data"))
        self.addCleanup(self.view.store.close)
        self.events = []

    def get(self, path):
        return hang_web.read(urlsplit("/api/hang/" + path), self.view, self.events.append)

    def submit(self, **fields):
        return hang_web.record_action(self.view.store, self.view, fields,
                                      "synthetic-operator", self.events.append)

    def test_reading_unused_feature_leaves_legacy_schema_untouched(self):
        self.assertEqual((200, {"groups": []}), self.get("summary"))
        self.assertEqual([], self.get("incidents")[1]["rows"])
        self.assertEqual("UNKNOWN", self.get("ap?anchor=" + self.view.anchor)[1]["observation_quality"])
        self.assertEqual(404, self.get("ap?anchor=" + "b" * 32)[0])
        with self.view.store._read_db(self.root / "data/core.db") as db:
            self.assertEqual([], db.execute("SELECT name FROM sqlite_master WHERE name GLOB 'hang_*'").fetchall())
        self.assertFalse((self.root / "data/core.db.pre-v1.5.bak").exists())

    def test_report_actual_time_history_after_disappearance_and_idempotent_writes(self):
        fields = dict(action_type="REPORT", request_id="synthetic-report", anchor=self.view.anchor,
                      symptom_type="CONNECTION_FAILURE", action_utc="2026-01-01T09:00:00+09:00")
        code, row = self.submit(**fields)
        self.assertEqual(200, code)
        self.assertEqual(row, self.submit(**fields)[1])
        self.assertEqual("Synthetic AP", row["ap_name"])
        self.assertNotIn(self.view.physical, json.dumps(row))
        self.assertIsNone(row["first_auto_utc"])
        self.assertGreater(row["first_registered_utc"], row["first_report_utc"])
        self.view.rows.clear()
        code, item = self.get("detail?id=" + row["incident_id"])
        self.assertEqual(200, code)
        self.assertEqual(1, len(item["actions"]))
        code, _ = self.submit(action_type="CONFIRM_IMPACT", request_id="stale", incident_id=row["incident_id"],
                              base_revision="0", symptom_type="CONNECTION_FAILURE")
        self.assertEqual(409, code)
        self.assertEqual(1, len(self.get("incidents")[1]["rows"]))
        self.assertNotIn(self.view.physical, json.dumps(self.get("export?id=" + row["incident_id"])[1]))
        self.assertIn("hang_export", self.events)

    def test_invalid_optional_policy_keeps_existing_overview_available(self):
        set_hang_pilot(self.root, True)
        (self.root / "config/hang-pilot.json").write_bytes(b"!")
        self.assertEqual({"hang_summary_unavailable": True}, hang_web.overview(self.view, self.root))

    def test_visible_ap_and_radio_rows_share_status_without_exposing_physical_keys(self):
        set_hang_pilot(self.root, True)
        self.submit(action_type="REPORT", request_id="page-status", anchor=self.view.anchor,
                    symptom_type="CONNECTION_FAILURE")
        for route, field in hang_web.ROW_ROUTES.items():
            page = {"rows": [{field:self.view.anchor}, {field:"unknown"}]}
            hang_web.mark_rows(self.view, route, page, self.root)
            self.assertEqual({"quality":"UNKNOWN", "stage":"WATCH", "badge": None,
                              "service_impact": "UNVERIFIED", "last_valid_utc": None},
                             page["rows"][0]["hang_status"])
            self.assertEqual({"state": "limited", "observed_on_page": 0, "rows_on_page": 2},
                             page["hang_observation"])
            self.assertNotIn("hang_status", page["rows"][1])
            self.assertNotIn(self.view.physical, json.dumps(page))

    def test_qualified_optional_evidence_survives_heartbeat_but_not_expiry_or_new_owner(self):
        from awqm.hang_packets import PacketSample, PacketStalls

        ledger = self.view.store.hang
        detector = PacketStalls()
        wall = 1_800_000_000
        for tick, total in zip((0, 60, 120, 180, 240), (0, 2, 2, 2, 2)):
            table = PacketSample("sim-owner", "session-a", self.view.physical, "0",
                                 "02:00:00:00:00:10", "initial-epoch", str(tick),
                                 wall + tick, tick,
                                 {(f"sim{i}", "assoc1"): (total, total) for i in range(3)},
                                 True, True)
            result = detector.observe(table, 3, independent_radio_error=True)
        ledger.clock = lambda: wall + 240
        incident = ledger.record_observation(result)
        query = "detail?id=" + incident
        beat = dict(ap_key=self.view.physical, owner_wlc_ip="sim-owner", session_gen="session-a",
                    source_cmd="show ap active details", observation_quality="OBSERVED",
                    snapshot={"packet_stall_quality":"UNKNOWN","new_join_quality":"UNKNOWN"})
        ledger.record_observation(dict(beat, run_id="heartbeat", observed_utc=wall + 260))
        with patch("awqm.hang_web.time.time", return_value=wall + 260):
            detail = self.get(query)[1]
            self.assertEqual("SUSPECTED", detail["packet_stall_quality"])
            self.assertEqual("UNKNOWN", detail["new_join_quality"])
            self.assertEqual(wall + 240, detail["packet_stall_observed_utc"])
            self.assertNotIn("sim0", json.dumps(detail))
        with patch("awqm.hang_web.time.time", return_value=wall + 391):
            detail = self.get(query)[1]
            self.assertEqual("UNKNOWN", detail["packet_stall_quality"])
            self.assertEqual("EVIDENCE_EXPIRED", detail["packet_stall_reason"])
        ledger.record_observation(dict(beat, run_id="new-session", observed_utc=wall + 280,
                                       session_gen="session-b"))
        with patch("awqm.hang_web.time.time", return_value=wall + 280):
            self.assertEqual("UNKNOWN", self.get(query)[1]["packet_stall_quality"])

    def test_optional_join_failure_is_independent_and_requires_an_ap_specific_reason(self):
        ledger = self.view.store.hang
        now = 1_800_000_000
        ledger.clock = lambda: now
        payload = dict(ap_key=self.view.physical, owner_wlc_ip="sim-owner", session_gen="s1",
                       run_id="synthetic-failure", observed_utc=now,
                       source_cmd="targeted-association-failure", observation_quality="OBSERVED",
                       entry_reason="WLC_ASSOC_FAILURE", stage="WATCH",
                       evidence={"reason":"AP_TIMEOUT","distinct_clients":2,"affected_count":1,
                                 "attachment_counts":[{"distinct_clients":2,"failed_attempts":3}]} )
        incident = ledger.record_observation(payload)
        with patch("awqm.hang_web.time.time", return_value=now):
            detail = self.get("detail?id=" + incident)[1]
        self.assertEqual("OBSERVED", detail["new_join_quality"])
        self.assertEqual("AP_TIMEOUT", detail["new_join_reason"])
        self.assertEqual(detail["events"][0]["evidence"]["attachment_counts"],[{"distinct_clients":2,"failed_attempts":3}])
        self.assertEqual("UNKNOWN", detail["packet_stall_quality"])

    def test_unqualified_optional_path_cannot_be_enabled_or_mask_role_reason(self):
        from types import SimpleNamespace
        gate = SimpleNamespace(status=lambda slot, ip: {"role":"MD_CONFIRMED", "reason":"verified"})
        policy = HangPolicy(enabled=True, allow_bulk_assoc_failure=True)
        node = hang_web.node_status(self.root, "WLC-1", "192.0.2.1", gate, policy)
        self.assertEqual("verified", node["reason"])
        self.assertFalse(node["bulk_supported"])
        status, result = hang_web.set_paths(self.root, "192.0.2.1", gate, policy,
                                            {"id":"WLC-1", "targeted":"false", "bulk":"true"}, self.events.append)
        self.assertEqual((409, {"error":"hang_scope_unverified"}), (status, result))

    def test_optional_settings_round_trip_leaves_baseline_settings_readable(self):
        config_dir = self.root / "config"
        config_dir.mkdir()
        secrets = self.root / "secrets"
        secrets.mkdir()
        (secrets / "known_hosts").touch()
        legacy = {"version":1, "mode":"diagnostic", "site":"synthetic", "known_hosts":"secrets/known_hosts",
                  "windows_account":"SyntheticService", "controllers":[{"id":"A", "ip":"192.0.2.2",
                  "username":"synthetic", "credential":"secrets/fixture.dpapi"}]}
        service = config_dir / "service.json"
        service.write_text(json.dumps(legacy), encoding="utf8")
        old_bytes = service.read_bytes()
        self.assertTrue(load_config(self.root).hang_detection.enabled)
        set_hang_pilot(self.root, True)
        self.assertTrue(load_hang_policy(self.root).enabled)
        self.assertFalse(load_hang_policy(self.root).allow_bulk_assoc_failure)
        self.assertEqual(old_bytes, service.read_bytes())
        service.write_text(json.dumps({**legacy, "hang_detection":{"common_impact_ratio":0.25},
                                       "ssh":{"allow_legacy_tofu_on_upgrade":False}}), encoding="utf8")
        cfg = load_config(self.root)
        self.assertEqual(0.25, load_hang_policy(self.root, cfg.hang_detection).common_impact_ratio)
        set_hang_pilot(self.root, False)
        self.assertFalse(load_hang_policy(self.root).enabled)
        for bad in ({"enabled":"false"}, {"common_impact_ratio":True}, {"allow_all":True}):
            with self.assertRaises(ValueError):
                HangPolicy.from_settings(bad)
