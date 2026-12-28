import json
import re
import ssl
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.client import HTTPSConnection
from ipaddress import IPv4Network
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

from awqm.aos8 import ControllerSnapshot
from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.model import Radio
from awqm.observations_view import (
    ap_detail,
    summarize_aps,
    summarize_clients,
    summarize_diagnostics,
    summarize_ssids,
    summarize_wlcs,
)
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from test_diagnostic_web import certificate
from test_manual_jobs import Worker


def _make_radio(radio_id, ap_id, ap_name, controller, band, channel, now, util=35, interf=6, noise=-93):
    return Radio(
        radio_id, ap_id, ap_name, controller, band, channel, now,
        util, interf, noise, source="aos8-cli-unvalidated",
    )


class ObservationsHubUnitTests(unittest.TestCase):
    def test_ap_note_is_separate_from_ephemeral_maintenance_and_account(self):
        from awqm.user_interests import UserInterests
        store = UserInterests(self.root / "interests.db")
        note = lambda physical: store.ap_note_id("note-operator", physical)
        old_view = self.view
        first = summarize_aps(old_view, source="service", controller="WLC-1", ap_note_ref=note)["rows"]
        self.assertEqual(len(first), 1)
        row = first[0]
        self.assertRegex(row["operator_note_id"], "^[a-f0-9]{32}$")
        detail = ap_detail(old_view, row["id"], source="service", role="operator", ap_note_ref=note)
        self.assertEqual(row["operator_note_id"], detail["operator_note_id"])
        self.assertNotEqual(row["maintenance_id"], row["operator_note_id"])
        replacement = DiagnosticView(self.store, lambda: self.now, key=b"second-view")
        replacement.publish({}, [(r.radio_id, r.observed_at) for r in (self.r1_2g,self.r1_5g,self.r2_5g)])
        after = summarize_aps(replacement, source="service", controller="WLC-1", ap_note_ref=note)["rows"][0]
        self.assertNotEqual(row["maintenance_id"], after["maintenance_id"])
        self.assertEqual(row["operator_note_id"], after["operator_note_id"])
        other = store.ap_note_id("other-operator", f"site:{self.mac1}")
        self.assertNotEqual(row["operator_note_id"], other)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")
        self.ledger = QualityLedger(self.store)
        self.now = 5000
        self.view = DiagnosticView(
            self.store, lambda: self.now, key=b"s06-fixture-key",
            incidents=self.ledger.incidents,
        )

        self.mac1 = "02:00:00:00:01:01"
        self.mac2 = "02:00:00:00:01:02"
        self.r1_2g = _make_radio(f"site:{self.mac1}:0", f"site:{self.mac1}", "AP-OLD", "WLC-1", "2.4GHz", 6, self.now - 30, 42, 8, -91)
        self.r1_5g = _make_radio(f"site:{self.mac1}:1", f"site:{self.mac1}", "AP-NEW", "WLC-1", "5GHz", 44, self.now, 78, 12, -88)
        self.r2_5g = _make_radio(f"site:{self.mac2}:1", f"site:{self.mac2}", "AP-WEST", "WLC-2", "5GHz", 149, self.now, 0, 0, -96)
        for r in (self.r1_2g, self.r1_5g, self.r2_5g):
            self.store.save(r)

        self.radio_obs_payload = {
            "controllers": {
                "WLC-1": {
                    "pipeline": {
                        "connected": True,
                        "generation": 1,
                        "last_radio_attempt_at": self.now,
                        "last_radio_success_at": self.now,
                        "next_radio_due_at": self.now + 60,
                        "scheduled_radio_interval": 60,
                        "commands": {
                            "show ap radio-summary": {"status": "ok", "last_attempt_at": self.now, "last_success_at": self.now, "last_success_generation": 1},
                        },
                    },
                    "strict_fresh": True,
                    "identified_count": 2,
                    "unidentified_count": 1,
                    "raw_service_count": 3,
                    "identification_reason": "partial_wired_mac_mapping",
                    "db_status": "committed",
                    "last_db_commit_at": self.now,
                },
                "WLC-2": {
                    "pipeline": {
                        "connected": True,
                        "generation": 1,
                        "last_radio_attempt_at": self.now,
                        "last_radio_success_at": self.now,
                        "next_radio_due_at": self.now + 60,
                        "scheduled_radio_interval": 60,
                        "commands": {
                            "show ap radio-summary": {"status": "ok", "last_attempt_at": self.now, "last_success_at": self.now, "last_success_generation": 1},
                        },
                    },
                    "strict_fresh": True,
                    "identified_count": 1,
                    "unidentified_count": 0,
                    "raw_service_count": 1,
                    "identification_reason": None,
                    "db_status": "committed",
                    "last_db_commit_at": self.now,
                },
            },
            "unidentified_reference": {
                "count": 1,
                "truncated": False,
                "rows": [
                    {
                        "controller": "WLC-1",
                        "ap_name": "AP-RAW-UNID",
                        "band": "5GHz",
                        "channel": 36,
                        "utilization": 61,
                        "interference": 9,
                        "noise": -90,
                        "observed_at": self.now,
                        "identification_reason": "missing_wired_mac_mapping",
                    }
                ],
            },
        }
        self.client_count_payload = {
            "expected_controllers": 2,
            "cohort_controllers": ["WLC-1", "WLC-2"],
            "cohort_active_clients": 23,
            "cohort_conflicting_clients": 0,
            "cohort_observed_at": self.now,
            "cohort_newest_observed_at": self.now,
            "controllers": {
                "WLC-1": {
                    "snapshot": {
                        "connected": True, "generation": 1, "status": "ok",
                        "attempt_at": self.now, "last_success_at": self.now, "last_success_generation": 1,
                        "scheduled_interval": 60, "next_due_at": self.now + 60,
                    },
                    "active_clients": 14,
                    "conflicting_clients": 0,
                },
                "WLC-2": {
                    "snapshot": {
                        "connected": True, "generation": 1, "status": "ok",
                        "attempt_at": self.now, "last_success_at": self.now, "last_success_generation": 1,
                        "scheduled_interval": 60, "next_due_at": self.now + 60,
                    },
                    "active_clients": 9,
                    "conflicting_clients": 0,
                },
            },
        }
        self.cluster_meta = {
            "expected": 2,
            "nodes": [
                {
                    "controller": "WLC-1", "state": "connected_observed", "role": "leader",
                    "observed_at": self.now, "cpu": 24, "memory": 41,
                    "peer_observations": 1, "aligned_peer_observations": 1,
                    "cross_check": {"status": "confirmed"},
                },
                {
                    "controller": "WLC-2", "state": "connected_observed", "role": "member",
                    "observed_at": self.now, "cpu": 18, "memory": 39,
                    "peer_observations": 1, "aligned_peer_observations": 1,
                    "cross_check": {"status": "confirmed"},
                },
            ],
            "links": [
                {"from": "WLC-1", "to": "WLC-2", "state": "CONNECTED", "observed_at": self.now},
                {"from": "WLC-2", "to": "WLC-1", "state": "CONNECTED", "observed_at": self.now},
            ],
            "load": {
                "ap": {
                    "data_source": "cluster_load",
                    "status": "crosschecked",
                    "registration_scope": "complete",
                    "observed_at": self.now,
                    "active_total": 30,
                    "standby_total": 30,
                    "rows": [
                        {"controller": "WLC-1", "active": 20, "standby": 10, "active_share_percent": 66.7, "standby_share_percent": 33.3},
                        {"controller": "WLC-2", "active": 10, "standby": 20, "active_share_percent": 33.3, "standby_share_percent": 66.7},
                    ],
                    "command_diagnostics": [
                        {"controller": "WLC-1", "command": "show lc-cluster load distribution ap", "representative": True, "status": "success", "reason": "ok", "last_success_at": self.now, "next_due_at": self.now + 120},
                        {"controller": "WLC-2", "command": "show lc-cluster load distribution ap", "representative": False, "status": "deferred", "reason": "non_representative", "last_success_at": None, "next_due_at": self.now + 120},
                    ],
                },
                "client": {
                    "data_source": "cluster_load",
                    "status": "crosschecked",
                    "registration_scope": "complete",
                    "observed_at": self.now,
                    "active_total": 100,
                    "standby_total": 100,
                    "rows": [
                        {"controller": "WLC-1", "active": 60, "standby": 40, "active_share_percent": 60.0, "standby_share_percent": 40.0},
                        {"controller": "WLC-2", "active": 40, "standby": 60, "active_share_percent": 40.0, "standby_share_percent": 60.0},
                    ],
                    "command_diagnostics": [
                        {"controller": "WLC-1", "command": "show lc-cluster load distribution client", "representative": True, "status": "success", "reason": "ok", "last_success_at": self.now, "next_due_at": self.now + 120},
                    ],
                },
            },
        }
        self._publish_base()

        # Desktop monitor & capture fixtures (in-memory only, zero SSH).
        self.ssh_calls = []
        self.monitor_states = {
            "WLC-1": {
                "hostname": "HQ-WLC-01",
                "running": True,
                "stale": False,
                "observed_at": self.now,
                "current_command": None,
                "sources": [
                    {"command": "show ap radio-summary", "label": "Radio 요약", "status": "ok", "rows": 3, "reason_code": None, "last_success_at": self.now, "last_attempt_at": self.now, "next_due_at": self.now + 60, "run_id": "run-1"},
                ],
                "tables": {
                    "AP": (
                        ("AP", "WLC", "그룹", "모델", "상태", "활성 목록", "DB 시각", "활성 시각"),
                        (
                            ("AP-NEW", "WLC-1", "HQ-GRP", "AP-515", "Up 5d", "예", "2026-12-04 22:00:00", "2026-12-04 22:00:01"),
                            ("AP-UNMAPPED", "WLC-1", "LAB-GRP", "AP-505", "Up 1d", "예", "2026-12-04 22:00:00", "2026-12-04 22:00:01"),
                        ),
                    ),
                    "SSID / BSSID": (
                        ("AP", "SSID", "BSSID", "대역", "채널", "BSS 연결 수", "연관 단말", "BSS 시각", "연관 시각"),
                        (
                            ("AP-NEW", "CORP-WIFI", "02:aa:bb:cc:01:01", "5GHz", "44", "5", "4", "2026-12-04 22:00:00", "2026-12-04 22:00:00"),
                            ("AP-NEW", "(빈 SSID)", "02:aa:bb:cc:01:02", "5GHz", "44", "0", "0", "2026-12-04 22:00:00", "2026-12-04 22:00:00"),
                            ("AP-NEW", "미확인", "02:aa:bb:cc:01:03", "2.4GHz", "6", "미측정", "2", "2026-12-04 22:00:00", "2026-12-04 22:00:00"),
                        ),
                    ),
                },
                "row_filter_keys": {
                    "SSID / BSSID": (
                        MappingProxyType({"ssid": "CORP-WIFI", "band": "5GHz"}),
                        MappingProxyType({"ssid": "", "band": "5GHz"}),
                        MappingProxyType({"ssid": "미확인", "band": "2.4GHz"}),
                    ),
                },
            },
            "WLC-2": {
                "hostname": "HQ-WLC-02",
                "running": True,
                "stale": False,
                "observed_at": self.now,
                "current_command": None,
                "sources": [],
                "tables": {
                    "AP": (
                        ("AP", "WLC", "그룹", "모델", "상태", "활성 목록", "DB 시각", "활성 시각"),
                        (("AP-WEST", "WLC-2", "WEST-GRP", "AP-535", "Up 2d", "예", "2026-12-04 22:00:00", "2026-12-04 22:00:01"),),
                    ),
                    "SSID / BSSID": (
                        ("AP", "SSID", "BSSID", "대역", "채널", "BSS 연결 수", "연관 단말", "BSS 시각", "연관 시각"),
                        (("AP-WEST", "CORP-WIFI", "02:aa:bb:cc:02:01", "5GHz", "149", "3", "3", "2026-12-04 22:00:00", "2026-12-04 22:00:00"),),
                    ),
                },
                "row_filter_keys": {
                    "SSID / BSSID": (MappingProxyType({"ssid": "CORP-WIFI", "band": "5GHz"}),),
                },
            },
        }
        self.monitor = SimpleNamespace(
            tray_metadata=lambda ids: [
                {"id": cid, "status": "ok", "connection": "connected", "running": True, "stale": False,
                 "hostname": self.monitor_states[cid]["hostname"], "hostname_status": "observed",
                 "cpu": 24 if cid == "WLC-1" else 18, "next_poll_at": self.now + 60,
                 "sources": self.monitor_states[cid]["sources"]}
                for cid in ids if cid in self.monitor_states
            ],
            state=lambda slot: self.monitor_states.get(slot),
            poll_now=lambda *a, **kw: self.ssh_calls.append((a, kw)),
        )
        self.captures = SimpleNamespace(
            evidence_status=lambda *a, **kw: "available",
            source_sidecar=lambda owner, command, **kw: {
                "availability": "available", "snapshot_id": f"snap-{owner}", "run_id": "run-1", "captured_at": self.now,
            },
        )
        profiles = SimpleNamespace(
            root=self.root,
            list=lambda: [
                SimpleNamespace(id="WLC-1", host="192.0.2.11"),
                SimpleNamespace(id="WLC-2", host="192.0.2.12"),
            ],
        )
        self.devices = SimpleNamespace(
            profiles=profiles,
            monitor=self.monitor,
            lock=threading.RLock(),
            _registered_ids=("WLC-1", "WLC-2"),
            closed=False,
            handoff_pending=False,
            captures=self.captures,
        )
        self.diagnostics = Mock(spec=["view", "status", "capture_evidence"])
        self.diagnostics.view.return_value = self.view
        self.diagnostics.status.return_value = {"mode": "diagnostic", "writable": True}
        self.ops = self.devices.operations = DesktopOperations(self.devices, self.diagnostics)

    def _publish_base(self, *, client_views=(), client_enabled=False):
        self.view.publish(
            {
                "coherent_controllers": 2,
                "expected_controllers": 2,
                "mapped_radios": 3,
                "cluster": self.cluster_meta,
                "radio_observation": self.radio_obs_payload,
                "client_count": self.client_count_payload,
            },
            [
                (self.r1_2g.radio_id, self.r1_2g.observed_at),
                (self.r1_5g.radio_id, self.r1_5g.observed_at),
                (self.r2_5g.radio_id, self.r2_5g.observed_at),
            ],
            client_views=client_views,
            client_enabled=client_enabled,
        )

    def _sample_client_row(self, token_seed, controller, ap_name, band="5GHz", health=88, snr=32, phy=433):
        return {
            "id": self.view.token("client\0" + token_seed),
            "controller": controller,
            "ap_name": ap_name,
            "band": band,
            "observed_at": self.now,
            "valid_until": self.now + 3600,
            "health": health,
            "snr": snr,
            "last_phy_rate": phy,
            "quality_score": 84,
            "quality_status": "partial",
            "airtime": None,
            "retry": None,
            "candidate": None,
            "scope": "local_operator_attested_ephemeral_detail",
            "station_retry": None,
            "station_start": None,
            "station_end": None,
            "station_tx_activity": "unknown",
            "confidence": "unavailable",
            "peer_comparable": None,
            "peer_degraded": None,
            "candidate_scope": None,
        }

    def test_preview_location_is_bounded_to_visible_verified_desktop_rows(self):
        lookup = Mock(side_effect=lambda values: {value:"로컬 위치" for value in values})
        query = dict(query="AP-WEST", controller="WLC-2", page=1, size=1)
        data = summarize_aps(self.view, source="desktop", ap_locations=lookup, **query)
        lookup.assert_called_once_with((f"site:{self.mac2}",))
        self.assertEqual(data["rows"][0]["location"], "로컬 위치")
        self.assertNotIn(f"site:{self.mac2}", json.dumps(data))
        lookup.reset_mock()
        self.assertNotIn("location", summarize_aps(
            self.view, source="service", ap_locations=lookup, **query)["rows"][0])
        self.assertEqual(summarize_aps(self.view, source="desktop", ap_locations=lookup,
                                      **dict(query, page=2))["rows"], [])
        lookup.assert_not_called()

    def test_desktop_alias_search_matches_only_verified_scoped_ap(self):
        alias = "서관회의실"
        lookup = Mock(return_value=lambda physical: alias if physical == f"site:{self.mac2}" else None)
        out = summarize_aps(self.view, source="desktop", query=alias, controller="WLC-2",
                            ap_location_search=lookup)
        self.assertEqual([(r["ap_name"], r["location"]) for r in out["rows"]], [("AP-WEST", alias)])
        self.assertNotIn(self.mac2, json.dumps(out))
        lookup.assert_called_once()
        self.assertFalse(summarize_aps(self.view, source="desktop", query=alias, controller="WLC-1",
                                       ap_location_search=lookup)["rows"])
        lookup.reset_mock()
        self.assertEqual(summarize_aps(self.view, source="service", query=alias,
                                       ap_location_search=lookup)["rows"], [])
        self.assertTrue(summarize_aps(self.view, source="desktop", ap_location_search=lookup)["rows"])
        lookup.assert_not_called()

    def test_wlc_tab_registration_load_and_ip_role_boundary(self):
        status, desk = self.ops.dispatch({"source": "/api/observations/wlcs?page=1&size=10"})
        self.assertEqual(status, 200)
        self.assertEqual(desk["registered_total"], 2)
        self.assertEqual(desk["registered_controllers"], ["WLC-1", "WLC-2"])
        self.assertEqual([r["id"] for r in desk["rows"]], ["WLC-1", "WLC-2"])
        self.assertEqual(desk["rows"][0]["management_ip"], "192.0.2.11")
        self.assertEqual(desk["rows"][0]["ap_load"]["active"], 20)
        self.assertEqual(desk["rows"][0]["ap_load"]["standby"], 10)
        self.assertTrue(desk["rows"][0]["ap_load"]["official"])
        self.assertEqual(desk["rows"][0]["client_load"]["active"], 60)

        # Search and controller filter
        _, filtered = self.ops.dispatch({"source": "/api/observations/wlcs?q=HQ-WLC-02"})
        self.assertEqual([r["id"] for r in filtered["rows"]], ["WLC-2"])
        _, by_ctrl = self.ops.dispatch({"source": "/api/observations/wlcs?controller=WLC-1"})
        self.assertEqual([r["id"] for r in by_ctrl["rows"]], ["WLC-1"])

        # Defense-in-depth: service operator must NEVER receive management_ip even if overview supplied one.
        op_wlcs = summarize_wlcs(
            self.view, self.ops.overview, source="service", role="operator",
            desktop_cache=self.ops.desktop_observation_cache(),
        )
        self.assertTrue(all(r["management_ip"] is None for r in op_wlcs["rows"]))
        self.assertTrue(all(r["desktop_sources_count"] == 0 for r in op_wlcs["rows"]))

        admin_wlcs = summarize_wlcs(self.view, self.ops.overview, source="service", role="admin")
        self.assertEqual(admin_wlcs["rows"][0]["management_ip"], "192.0.2.11")
        self.assertEqual(self.ssh_calls, [])

    def test_empty_ap_query_does_not_create_pin_data_and_real_aps_keep_their_tokens(self):
        database = self.ops.storage_paths.collection / "interests.db"
        empty_store = self.enterContext(Store(self.root / "empty-data", mode="diagnostic"))
        empty = DiagnosticView(empty_store, lambda: self.now, key=b"no-ap")
        empty.publish({}, [])
        self.diagnostics.view.return_value = empty
        status, result = self.ops.dispatch({"source": "/api/observations/aps"})
        self.assertEqual((status, result["rows"]), (200, []))
        self.assertFalse(database.exists())

        self.diagnostics.view.return_value = self.view
        status, result = self.ops.dispatch({"source": "/api/observations/aps"})
        self.assertEqual(status, 200)
        west = next(row for row in result["rows"] if row["ap_name"] == "AP-WEST")
        self.assertTrue(database.exists())
        fingerprint = self.ops.interests.ap_fingerprint(f"site:{self.mac2}")
        self.assertEqual(west["interest_group_id"], self.view.token("physical-ap\0" + fingerprint))

    def test_ap_saved_pin_order_is_bounded_and_scope_preserving_before_pagination(self):
        class InterestFingerprint:
            def ap_fingerprint(self, physical):
                return self.view.token("test-pin:" + physical)

            def __init__(self, view):
                self.view = view

        interests = InterestFingerprint(self.view)
        baseline = summarize_aps(self.view, source="service", interests=interests, sort="utilization")
        by_name = {row["ap_name"]: row for row in baseline["rows"]}
        self.assertEqual(baseline["rows"][0]["ap_name"], "AP-NEW")
        pin = by_name["AP-WEST"]["interest_group_id"]
        result = summarize_aps(self.view, source="service", interests=interests, sort="utilization",
                               pins=(pin,), size=1)
        self.assertEqual(result["total"], baseline["total"])
        self.assertEqual(result["rows"][0]["ap_name"], "AP-WEST")
        for filters in ({"controller": "WLC-1"}, {"quick": "attention"}, {"query": "AP-NEW"}):
            scoped = summarize_aps(self.view, source="service", interests=interests, sort="utilization",
                                   pins=(pin,), size=1, **filters)
            self.assertEqual(scoped["rows"][0]["ap_name"], "AP-NEW")
        for invalid in (("",), (pin, pin), ("not-a-token",)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                summarize_aps(self.view, source="service", interests=interests, pins=invalid)

    def test_ap_factory_name_filter_matches_only_its_own_verified_mac(self):
        first = self.mac1.upper().replace(":", "-")
        with self.view.lock:
            for row in self.view.rows:
                mac = self.view.ap_index.get(row["id"])
                if mac in {f"site:{self.mac1}", f"site:{self.mac2}"}:
                    row["ap_name"] = first  # second row looks like a MAC but belongs to another AP
        status, result = self.ops.dispatch({
            "source": "/api/observations/aps?quick=factory_name&size=1",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["total"], 1)
        self.assertTrue(result["rows"][0]["factory_name"])
        self.assertEqual(result["rows"][0]["controller"], "WLC-1")
        self.assertNotIn(self.mac1, json.dumps(result))
        for source, total in (("controller=WLC-2", 0), ("controller=WLC-1&band=5GHz", 1)):
            status, data = self.ops.dispatch({"source": "/api/observations/aps?quick=factory_name&"+source})
            self.assertEqual((status, data["total"]), (200, total))

    def test_inventory_only_down_uses_existing_ap_route_scope_and_pagination(self):
        self.monitor.ap_down_reports = lambda slot: {
            "WLC-1": (("DOWN-ONLY", 86400), ("DOWN-LONG", 3600), ("DOWN-SHORT", 3599)),
            "WLC-2": (("DOWN-OTHER", 7200),),
        }.get(slot, ())
        with self.view.lock:
            self.view.rows = []
        status, data = self.ops.dispatch({"source": "/api/observations/aps?controller=WLC-1"})
        self.assertEqual(status, 200)
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["down_inventory"]["total"], 3)
        in_scope = data["down_inventory"]["rows"]
        self.assertEqual(in_scope[0], {"controller": "WLC-1", "ap_name": "DOWN-ONLY", "elapsed_seconds": 86400})
        self.assertNotIn("DOWN-OTHER", json.dumps(data))
        for args, total, names in (
            ("&controller=WLC-1&size=1&page=2", 3, ["DOWN-LONG"]),
            ("&controller=WLC-1&q=short", 1, ["DOWN-SHORT"]),
            ("&controller=WLC-2", 1, ["DOWN-OTHER"]),
            ("&controller=WLC-1&band=5GHz", 0, []),
        ):
            status, data = self.ops.dispatch({"source": "/api/observations/aps?quick=long_down"+args})
            self.assertEqual((status, data["total"]), (200, total))
            self.assertEqual(data["rows"], [])
            self.assertEqual([r["ap_name"] for r in data["down_inventory"]["rows"]], names)
        service = summarize_aps(self.view, source="service", quick="long_down",
                                desktop_cache=self.ops.desktop_observation_cache(include_ap_down=True))
        self.assertNotIn("down_inventory", service)
        self.assertFalse(service["rows"])
        self.assertEqual(self.ssh_calls, [])

    def test_idle_reference_respects_desktop_wlc_search_and_evidence_threshold(self):
        self.monitor.ap_idle_reports = lambda slot: {
            "WLC-1": (("LAB-IDLE", 86400), ("TOO-SHORT", 86399)),
            "WLC-2": (("OTHER-IDLE", 172800),),
        }.get(slot, ())
        with self.view.lock:
            self.view.rows = []
        for query, expected in (
            ("controller=WLC-1&q=idle", ["LAB-IDLE"]),
            ("controller=WLC-2", ["OTHER-IDLE"]),
            ("controller=WLC-1&q=other", []),
            ("controller=WLC-1&band=5GHz", []),
            ("controller=WLC-1&freshness=observed", []),
        ):
            status, result = self.ops.dispatch({"source": "/api/observations/aps?"+query})
            self.assertEqual(status, 200)
            self.assertEqual(result["rows"], [])
            self.assertEqual([r["ap_name"] for r in result["idle_inventory"]["rows"]], expected)
        self.monitor.ap_idle_reports = lambda slot: tuple((f"IDLE-{i}", 86400+i) for i in range(15))
        _, bounded = self.ops.dispatch({"source": "/api/observations/aps?controller=WLC-1"})
        self.assertEqual(bounded["idle_inventory"]["total"], 15)
        self.assertEqual(len(bounded["idle_inventory"]["rows"]), 10)
        service = summarize_aps(self.view, source="service", desktop_cache={
            "slots": {"WLC-1": {}}, "ap_idle_reports": self.monitor.ap_idle_reports,
        })
        self.assertNotIn("idle_inventory", service)
        self.assertEqual(self.ssh_calls, [])

    def test_client_surge_reference_is_paged_scoped_and_conflict_safe(self):
        lookup = Mock(side_effect=lambda slot, mac: (2, 15, self.now-80, self.now-5)
                      if (slot, mac) == ("WLC-1", self.mac1) else None)
        self.monitor.ap_client_surge_reference = lookup
        req = "/api/observations/aps?controller=WLC-1&size=1"
        status, data = self.ops.dispatch({"source": req})
        self.assertEqual(status, 200)
        expected = {"previous": 2, "current": 15, "previous_at": self.now-80,
                    "observed_at": self.now-5, "reference_only": True}
        self.assertEqual(data["rows"][0]["client_surge_reference"], expected)
        lookup.assert_called_once_with("WLC-1", self.mac1)
        self.assertNotIn(self.mac1, json.dumps(data))
        token = data["rows"][0]["id"]
        status, detail = self.ops.dispatch({"source": "/api/observations/ap?id="+token})
        self.assertEqual(status, 200)
        self.assertEqual(detail["client_surge_reference"], expected)
        _, filtered = self.ops.dispatch({"source": req+"&band=5GHz"})
        self.assertNotIn("client_surge_reference", filtered["rows"][0])
        _, muted = self.ops.dispatch({"source": req+"&maintenance="+data["rows"][0]["maintenance_id"]})
        self.assertEqual(muted["rows"][0]["client_surge_reference"], expected)
        lookup.side_effect = None
        lookup.return_value = (2, 15, self.now-720, self.now-3)
        _, expired = self.ops.dispatch({"source": req})
        self.assertNotIn("client_surge_reference", expired["rows"][0])
        lookup.return_value = (2, 15, self.now-80, self.now-5)
        with self.view.lock:
            orig = next(row for row in self.view.rows if row["ap_name"] == "AP-NEW")
            alias = {**orig, "id": "other-current-owner", "controller": "WLC-2"}
            self.view.ap_index[alias["id"]] = self.view.ap_index[orig["id"]]
            self.view.rows.append(alias)
        _, conflicted = self.ops.dispatch({"source": req})
        self.assertNotIn("client_surge_reference", conflicted["rows"][0])
        self.assertEqual(self.ssh_calls, [])

    def test_ap_loss_reference_safe_zero_area_and_conflict(self):
        lookup = Mock(side_effect=lambda slot, mac: (0, 1, 1, self.now-5, 20)
                      if (slot, mac) == ("WLC-1", self.mac1) else None)
        self.monitor.ap_loss_reference = lookup
        self.monitor.ap_group_loss_reference = lambda slot, label: (None, 2, 3, self.now-5, 20)
        self.monitor.ap_area_loss_reports = lambda slot: (("LAB-3F", 3, self.now-5),) if slot == "WLC-1" else ()
        req = "/api/observations/aps?controller=WLC-1&size=1"
        status, data = self.ops.dispatch({"source": req})
        self.assertEqual(status, 200)
        expected = {"clients": 0, "measured_aps": 1, "affected_aps": 1,
                    "observed_at": self.now-5, "prior_age_seconds": 20, "reference_only": True}
        self.assertEqual(data["rows"][0]["loss_reference"], expected)
        self.assertEqual(data["ap_area_loss"][0]["loss_reference"], {
            **expected, "clients": None, "measured_aps": 2, "affected_aps": 3})
        lookup.assert_called_once_with("WLC-1", self.mac1)
        self.assertNotIn(self.mac1, json.dumps(data))
        _, detail = self.ops.dispatch({"source": "/api/observations/ap?id="+data["rows"][0]["id"]})
        self.assertEqual(detail["loss_reference"], expected)
        for query in ("&band=5GHz", "&maintenance="+data["rows"][0]["maintenance_id"]):
            _, filtered = self.ops.dispatch({"source": req+query})
            self.assertEqual(filtered["rows"][0].get("loss_reference"), None if "band=" in query else expected)
        lookup.side_effect = None
        lookup.return_value = (13, 0, 1, self.now-5, None)
        _, invalid = self.ops.dispatch({"source": req})
        self.assertNotIn("loss_reference", invalid["rows"][0])
        lookup.return_value = (0, 1, 1, self.now-5, 20)
        with self.view.lock:
            orig = next(row for row in self.view.rows if row["ap_name"] == "AP-NEW")
            alias = {**orig, "id": "conflicting-loss-owner", "controller": "WLC-2"}
            self.view.ap_index[alias["id"]] = self.view.ap_index[orig["id"]]
            self.view.rows.append(alias)
        _, invalid = self.ops.dispatch({"source": req})
        self.assertNotIn("loss_reference", invalid["rows"][0])
        self.assertEqual(self.ssh_calls, [])

    def test_intermittent_ap_reference_is_scoped_and_withdrawn_on_conflict(self):
        self.monitor.ap_intermittent_reference = lambda slot, mac: (
            (3, self.now - 40) if (slot, mac) == ("WLC-1", self.mac1) else None
        )
        route = "/api/observations/aps?controller=WLC-1"
        _, aps = self.ops.dispatch({"source": route})
        row = aps["rows"][0]
        expected = {"transitions": 3, "minimum_transitions": 3, "window_hours": 24,
                    "observed_at": self.now - 40, "reference_only": True}
        self.assertEqual(row.get("intermittent_reference"), expected)
        quick = route + "&quick=intermittent"
        for args in ("", "&sort=severity&area_chips=1&model_chips=1"):
            status, filtered = self.ops.dispatch({"source": quick + args})
            self.assertEqual((status, filtered["total"], filtered["rows"][0]["id"]), (200, 1, row["id"]))
            self.assertEqual(filtered["rows"][0]["intermittent_reference"], expected)
        for suffix in ("&band=5GHz", "&maintenance="+row["maintenance_id"]):
            _, filtered = self.ops.dispatch({"source": quick + suffix})
            self.assertEqual(filtered["total"], 0 if "band=" in suffix else 1)
        detail = "/api/observations/ap?id="+row["id"]
        _, ap = self.ops.dispatch({"source": detail})
        self.assertEqual(ap.get("intermittent_reference"), expected)
        self.assertNotIn(self.mac1, json.dumps(ap))
        for suffix in ("&band=5GHz", "&maintenance="+row["maintenance_id"]):
            _, filtered = self.ops.dispatch({"source": route+suffix})
            self.assertEqual(filtered["rows"][0].get("intermittent_reference"), None if "band=" in suffix else expected)
        _, muted = self.ops.dispatch({"source": detail+"&maintenance="+row["maintenance_id"]})
        self.assertEqual(muted["intermittent_reference"], expected)
        with self.view.lock:
            orig = next(r for r in self.view.rows if r["ap_name"] == "AP-NEW")
            alias = {**orig, "id": "other-owner-24h", "controller": "WLC-2"}
            self.view.ap_index[alias["id"]] = self.view.ap_index[orig["id"]]
            self.view.rows.append(alias)
        _, conflicted = self.ops.dispatch({"source": route})
        self.assertNotIn("intermittent_reference", conflicted["rows"][0])
        _, filtered = self.ops.dispatch({"source": quick})
        self.assertEqual(filtered["total"], 0)

    def test_ap_inventory_intermittent_is_separate_and_private_without_radio(self):
        mac = "02:00:00:00:09:78"
        self.monitor.ap_intermittent_events = lambda slot: (
            (mac, "SCOPE-AP", (3, self.now-10)),
            (self.mac1, "ALREADY-MAPPED", (3, self.now-10)),
        ) if slot == "WLC-1" else ()
        req = "/api/observations/aps?controller=WLC-1"
        _, data = self.ops.dispatch({"source": req})
        rows = data.get("ap_inventory_intermittent", [])
        self.assertEqual([r["ap_name"] for r in rows], ["SCOPE-AP"])
        self.assertNotIn(mac, json.dumps(data))
        self.assertEqual(rows[0]["intermittent_reference"]["minimum_transitions"], 3)
        with self.view.lock:
            self.view.rows = []
            self.view.ap_index = {}
        _, data = self.ops.dispatch({"source": req+"&q=SCOPE-AP"})
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["ap_inventory_intermittent"], rows)
        original = self.monitor.ap_intermittent_events
        self.monitor.ap_intermittent_events = lambda slot: (
            (mac, "OTHER-AP", (3, self.now-10)),
        ) if slot == "WLC-2" else original(slot)
        _, data = self.ops.dispatch({"source": req+"&q=SCOPE-AP"})
        self.assertNotIn("ap_inventory_intermittent", data)

    def test_inventory_only_loss_reference_is_private_and_unambiguous(self):
        mac = "02:00:00:42:01:01"
        ref = (0, 1, 1, self.now-5, 20)
        self.monitor.ap_loss_events = lambda slot: (
            (mac, "AP-INVENTORY", ref),
            (self.mac1, "AP-MAPPED", ref),
            ("02:00:00:42:01:02", "10.2.3.4", ref),
        ) if slot == "WLC-1" else ()
        base = "/api/observations/aps?controller=WLC-1"
        status, data = self.ops.dispatch({"source": base})
        self.assertEqual(status, 200)
        rows = data["ap_inventory_loss"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ap_name"], "AP-INVENTORY")
        self.assertEqual(rows[0]["loss_reference"]["clients"], 0)
        self.assertNotIn(mac, json.dumps(data))
        for suffix in ("&q=AP-MAPPED", "&band=5GHz", "&freshness=observed"):
            _, scoped = self.ops.dispatch({"source": base+suffix})
            self.assertNotIn("ap_inventory_loss", scoped)
        original = self.monitor.ap_loss_events
        self.monitor.ap_loss_events = lambda slot: (
            (mac, "AP-ALIAS", ref),
        ) if slot == "WLC-2" else original(slot)
        _, conflicted = self.ops.dispatch({"source": base+"&q=AP-INVENTORY"})
        self.assertNotIn("ap_inventory_loss", conflicted)
        self.monitor.ap_loss_events = original
        with self.view.lock:
            self.view.rows = []
            self.view.ap_index = {}
        _, empty_rf = self.ops.dispatch({"source": base+"&q=AP-INVENTORY"})
        self.assertEqual(empty_rf["total"], 0)
        self.assertEqual(empty_rf["ap_inventory_loss"], rows)
        self.monitor.ap_loss_events = lambda _: ()
        _, withdrawn = self.ops.dispatch({"source": base+"&q=AP-INVENTORY"})
        self.assertNotIn("ap_inventory_loss", withdrawn)

    def test_desktop_ap_area_loss_is_wlc_scoped_and_not_radio_dependent(self):
        rows = {"WLC-1": (("LAB-3F", 3, self.now - 25), ("LAB-RF", 2, self.now - 30),
                          ("10.88.77.66", 6, self.now - 20)),
                "WLC-2": (("LAB-4F", 5, self.now - 15),)}
        self.monitor.ap_area_loss_reports = lambda slot: rows.get(slot, ())
        with self.view.lock:
            self.view.rows = []
        for query, labels in (
            ("controller=WLC-1", ["LAB-3F"]),
            ("controller=WLC-2", ["LAB-4F"]),
            ("q=3f", ["LAB-3F"]),
            ("controller=WLC-1&q=4f", []),
            ("band=5GHz", []),
            ("quick=attention", []),
            ("freshness=observed", []),
        ):
            status, data = self.ops.dispatch({"source": "/api/observations/aps?"+query})
            self.assertEqual(status, 200)
            self.assertFalse(data["rows"])
            self.assertEqual([r["area_prefix"] for r in data.get("ap_area_loss", [])], labels)
            self.assertNotIn("10.88.77.66", json.dumps(data))
            if query == "controller=WLC-1":
                self.assertEqual(data["ap_area_loss"], [{
                    "controller": "WLC-1", "area_prefix": "LAB-3F", "ap_count": 3,
                    "observed_at": self.now - 25, "reference_only": True,
                }])
        rows["WLC-1"] = ()
        _, data = self.ops.dispatch({"source": "/api/observations/aps?controller=WLC-1"})
        self.assertNotIn("ap_area_loss", data)
        self.assertEqual(self.ssh_calls, [])

    def test_service_ap_area_loss_withdrawal_updates_without_radio_change(self):
        from awqm.diagnostic_runtime import DashboardPublication

        engine = SimpleNamespace(_ap_area_loss_references=(
            ("WLC-1", "LAB-4F", 3, self.now - 30),
            ("WLC-2", "LAB-4F", 5, self.now - 25),
            ("WLC-1", "LAB-5F", 3, self.now - 661),
            ("WLC-1", "LAB-6F", 4, self.now + 60),
        ))
        publication = DashboardPublication(self.view)
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 0, lambda: self.now))
        expected = [{"controller": "WLC-1", "area_prefix": "LAB-4F", "ap_count": 3,
                     "observed_at": self.now - 30, "reference_only": True}]
        self.assertEqual(summarize_aps(self.view, source="service", controller="WLC-1")["ap_area_loss"], expected)
        self.assertNotIn("ap_area_loss", summarize_aps(self.view, source="desktop", controller="WLC-1"))
        self.assertNotIn("LAB-4F", json.dumps(self.view.meta))
        self.assertTrue(publication.publish_if_due(engine, {"paused": True}, "normal", 1, lambda: self.now))
        self.assertNotIn("ap_area_loss", summarize_aps(self.view, source="service"))
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 2, lambda: self.now))
        engine._ap_area_loss_references = ()
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 3, lambda: self.now))
        self.assertNotIn("ap_area_loss", summarize_aps(self.view, source="service"))

    def test_factory_name_strict_supported_formats(self):
        from awqm.observations_view import _is_factory_ap_name

        physical = "site:02:ab:00:01:bb:ee"
        for name in ("02AB0001BBEE", "02:Ab:00:01:BB:ee", "02-AB-00-01-BB-EE", "02ab.0001.bbee"):
            self.assertTrue(_is_factory_ap_name(name, physical))
        for name in (None, "AP-02AB0001BBEE", "02:AB-00:01:bb:ee", " 02AB0001BBEE", "02AB0001BBEF"):
            self.assertFalse(_is_factory_ap_name(name, physical))
        self.assertFalse(_is_factory_ap_name("000000000000", "site:00:00:00:00:00:00"))

    def test_ap_owner_move_requires_current_exact_identity_and_owner(self):
        from awqm.diagnostic_runtime import DashboardPublication

        current = tuple((r.radio_id, r.observed_at) for r in (self.r1_5g, self.r2_5g))
        applicable = (self.mac1, "WLC-2", "WLC-1", self.now - 60)
        wrong_owner = (self.mac2, "WLC-2", "WLC-1", self.now - 60)
        engine = SimpleNamespace(site="site", published_radios=current,
                                 _ap_owner_references=(applicable, wrong_owner))
        publication = DashboardPublication(self.view)
        publication.publish_if_due(engine, {"radio_observation": self.radio_obs_payload},
                                   "normal", 0, lambda: self.now)
        for source in ("desktop", "service"):
            result = summarize_aps(self.view, source=source)
            rows = {r["ap_name"]: r for r in result["rows"]}
            self.assertEqual(rows["AP-NEW"]["wlc_move_reference"], {
                "from": "WLC-2", "to": "WLC-1", "observed_at": self.now - 60,
                "reference_only": True,
            })
            self.assertNotIn("wlc_move_reference", rows["AP-WEST"])
            self.assertNotIn(self.mac1, json.dumps(result))
            detail = ap_detail(self.view, rows["AP-NEW"]["id"], source=source, role="operator")
            self.assertEqual(detail["wlc_move_reference"], rows["AP-NEW"]["wlc_move_reference"])
        with self.view.lock:
            row = next(r for r in self.view.rows if r["ap_name"] == "AP-NEW")
            alias = {**row, "id": "conflicting-owner", "controller": "WLC-2"}
            self.view.ap_index[alias["id"]] = self.view.ap_index[row["id"]]
            self.view.rows.append(alias)
        filtered = summarize_aps(self.view, source="service", controller="WLC-1")
        self.assertTrue(filtered["rows"])
        self.assertTrue(all("wlc_move_reference" not in row for row in filtered["rows"]))
        engine.site = "another-site"
        self.assertTrue(publication.publish_if_due(engine, {}, "normal", 1, lambda: self.now))
        self.assertTrue(all("wlc_move_reference" not in row
                            for row in summarize_aps(self.view, source="service")["rows"]))
        engine.site = "site"
        engine._ap_owner_references = ((self.mac1, "WLC-2", "WLC-1", self.now - 86400),)
        publication.publish_if_due(engine, {}, "normal", 2, lambda: self.now)
        self.assertTrue(all("wlc_move_reference" not in row
                            for row in summarize_aps(self.view, source="service")["rows"]))

    def test_ap_tab_physical_grouping_strict_unidentified_separation_and_zero_mac_leak(self):
        # Add one stored radio row without verified physical AP mapping inside view.ap_index.
        unid_row = {
            "id": "abcdef0123456789abcdef0123456789",
            "controller": "WLC-1",
            "ap_name": "AP-STORED-NO-PHY",
            "band": "5GHz",
            "channel": 52,
            "utilization": 33,
            "interference": 4,
            "noise": -92,
            "observed_at": self.now,
            "freshness": "observed",
            "risk_status": "UNKNOWN",
            "quality": "unvalidated",
            "quality_score": None,
            "incident_id": None,
        }
        with self.view.lock:
            self.view.rows.append(unid_row)

        status, desk = self.ops.dispatch({"source": "/api/observations/aps?page=1&size=50"})
        self.assertEqual(status, 200)
        self.assertEqual(desk["scope"], "verified_physical_aps_only")
        self.assertEqual(desk["total"], 2)
        by_name = {r["ap_name"]: r for r in desk["rows"]}
        self.assertEqual(set(by_name), {"AP-NEW", "AP-WEST"})

        # Renamed physical AP grouped strictly by verified physical AP ID across 5GHz + 2.4GHz
        ap1 = by_name["AP-NEW"]
        self.assertEqual(ap1["radio_count"], 2)
        self.assertEqual(ap1["bands"], ["5GHz", "2.4GHz"])
        self.assertEqual(set(ap1["observed_names"]), {"AP-NEW", "AP-OLD"})
        self.assertEqual(ap1["max_utilization"], 78)
        self.assertEqual(ap1["model"], "AP-515")
        self.assertEqual(ap1["ap_group"], "HQ-GRP")

        # Zero metrics preserved distinctly from None (unmeasured)
        ap2 = by_name["AP-WEST"]
        self.assertEqual(ap2["max_utilization"], 0)
        self.assertEqual(ap2["max_interference"], 0)

        # Unidentified rows strictly separated (never merged into verified physical APs)
        unid = desk["unidentified"]
        self.assertEqual(unid["raw_radio_reference"]["count"], 1)
        self.assertEqual(unid["raw_radio_reference"]["rows"][0]["ap_name"], "AP-RAW-UNID")
        self.assertEqual(unid["stored_without_physical_id"]["count"], 1)
        self.assertEqual(unid["stored_without_physical_id"]["rows"][0]["ap_name"], "AP-STORED-NO-PHY")
        self.assertEqual(unid["desktop_source_aps"]["count"], 1)
        self.assertEqual(unid["desktop_source_aps"]["rows"][0]["ap_name"], "AP-UNMAPPED")

        # Wired MACs MUST NEVER appear in public response JSON!
        serialized = json.dumps(desk, ensure_ascii=False)
        self.assertNotIn(self.mac1, serialized)
        self.assertNotIn(self.mac2, serialized)
        self.assertNotIn('"physical_id"', serialized)
        self.assertTrue(all("physical_id" not in r for r in desk["rows"]))

        # Filters: band=2.4GHz matches only AP-NEW; controller=WLC-2 matches only AP-WEST
        _, band_2g = self.ops.dispatch({"source": "/api/observations/aps?band=2.4GHz"})
        self.assertEqual([r["ap_name"] for r in band_2g["rows"]], ["AP-NEW"])
        _, wlc2 = self.ops.dispatch({"source": "/api/observations/aps?controller=WLC-2"})
        self.assertEqual([r["ap_name"] for r in wlc2["rows"]], ["AP-WEST"])

        # Fail-closed on Service even if desktop_cache is mistakenly passed
        svc = summarize_aps(self.view, source="service", desktop_cache=self.ops.desktop_observation_cache())
        self.assertEqual(svc["total"], 2)
        self.assertEqual(svc["unidentified"]["desktop_source_aps"]["count"], 0)
        self.assertTrue(all(r["ssids"] == [] and r["model"] is None for r in svc["rows"]))

    @unittest.skipUnless(shutil.which("node"), "Node.js is required to load the dashboard")
    def test_quality_labels_distinguish_automatic_explicit_and_unmeasured(self):
        script = """
global.document = {body:{dataset:{}}}; global.window = {}; global.location = {hash:""};
require("./awqm/static/unified.js");
const label = window.AwqmUnified.radioAttestationText;
console.log(JSON.stringify([
  label({quality:"aos8_observed"}), label({attestation_status:"aos8_observed"}),
  label({attestation_status:"attested"}), label({attestation_status:"not_evaluated"}),
  label({attestation_status:"unattested",attestation_reason:"field_approval_expired"}),
  window.AwqmUnified.clientQualityText({scope:"aos8_observed_client_table"}),
  window.AwqmUnified.clientQualityText({scope:"locally_attested_client_table"}),
  window.AwqmUnified.clientQualityText({})
]));
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                                check=True, capture_output=True, encoding="utf-8", timeout=10)
        auto, observed, explicit, withheld, expired, client_auto, client_explicit, unknown = json.loads(result.stdout)
        self.assertIn("현장 미검증", client_auto)
        self.assertIn("현장 검증", client_explicit)
        self.assertIn("미확인", unknown)
        self.assertEqual(auto, observed)
        self.assertIn("자동 평가", auto)
        self.assertIn("현장 미검증", auto)
        self.assertIn("현장 검증", explicit)
        self.assertIn("평가 보류", withheld)
        self.assertIn("만료", expired)

    def test_automatic_radio_quality_is_not_promoted_to_field_validation(self):
        row = next(r for r in self.view.rows if r["ap_name"] == "AP-NEW")
        row.update(quality="aos8_observed", quality_score=74, risk_status="WATCH",
                   approval_until=self.now + 60)
        _, aps = self.ops.dispatch({"source": "/api/observations/aps"})
        ap = next(r for r in aps["rows"] if r["ap_name"] == "AP-NEW")
        self.assertEqual(ap["attestation_status"], "aos8_observed")
        _, details = self.ops.dispatch({"source": "/api/observations/ap?id=" + ap["id"]})
        radio = next(r for r in details["radios"] if r["ap_name"] == "AP-NEW")
        self.assertEqual(radio["quality"], "aos8_observed")
        self.assertEqual(radio["quality_score"], 74)
        self.assertEqual(radio["risk_status"], "WATCH")
        self.assertEqual(radio["attestation_status"], "aos8_observed")

    def test_ap_retry_lifetime_is_shortest_across_aliases_and_targets(self):
        def client(seed, name, ratio, ttl):
            row = self._sample_client_row(seed, "WLC-1", name)
            row.update(station_retry=ratio, station_start=self.now-65, station_end=self.now-5,
                       station_until=self.now+ttl, station_tx_activity="successful_tx_observed")
            return row

        self._publish_base(client_enabled=True, client_views=[
            client("first", "AP-NEW", 15, 14), client("second", "AP-OLD", 0, 3),
            client("unrelated", "OTHER-AP", 25, 1),
        ])
        token = summarize_aps(self.view, source="service", controller="WLC-1")["rows"][0]["id"]

        def snapshot(source):
            detail = ap_detail(self.view, token, source=source, role="local" if source == "desktop" else "operator")
            return detail["clients"]["attested_detail"]

        for source in ("desktop", "service"):
            result = snapshot(source)
            self.assertEqual(result["refresh_after"], 3)
            self.assertEqual(result["total"], 2)
            self.assertEqual({row["station_retry"] for row in result["rows"]}, {0, 15})
            for row in result["rows"]:
                self.assertEqual((row["station_start"], row["station_end"]), (self.now-65, self.now-5))
                self.assertNotIn("station_until", row)
        self.now += 3
        result = snapshot("desktop")
        self.assertEqual(result["refresh_after"], 11)
        self.assertEqual({row["station_retry"] for row in result["rows"]}, {None, 15})
        self.now += 11
        for row in snapshot("service")["rows"]:
            self.assertIsNone(row["station_retry"])
            self.assertIsNone(row["station_start"])
            self.assertIsNone(row["station_end"])

    def test_client_search_and_ap_detail_use_exact_unique_owner_before_paging(self):
        selected = self._sample_client_row("wanted", "WLC-1", "AP-NEW")
        others = [self._sample_client_row(str(n), "WLC-1", "AP-NEW-10") for n in range(104)]
        self._publish_base(client_enabled=True, client_views=[
            *others, self._sample_client_row("other", "WLC-2", "AP-NEW"), selected])
        query = selected["id"][:16]
        matches = summarize_aps(self.view, source="desktop", query=query)
        self.assertEqual([r["ap_name"] for r in matches["rows"]], ["AP-NEW"])
        self.assertEqual(matches["rows"][0]["search_match"], "client")
        self.assertEqual(summarize_aps(self.view, source="desktop", query=query, controller="WLC-2")["total"], 0)
        token = matches["rows"][0]["id"]
        def clients():
            return ap_detail(self.view, token, source="desktop", role="operator")["clients"]["attested_detail"]
        self.assertEqual([r["id"] for r in clients()["rows"]], [selected["id"]])
        other = next(r for r in self.view.rows if r["controller"]=="WLC-2")
        other.update(controller="WLC-1", ap_name="AP-NEW")
        self.assertEqual(summarize_aps(self.view, source="desktop", query=query)["total"], 0)
        self.assertTrue(clients()["ambiguous"])
        self.assertFalse(clients()["rows"])

    def test_search_distinguishes_cached_ssid_and_expired_client_id(self):
        row = self._sample_client_row("expired", "WLC-1", "AP-NEW")
        row["valid_until"] = self.now
        self._publish_base(client_enabled=True, client_views=[row])
        self.assertEqual(summarize_aps(self.view, source="desktop", query=row["id"])["total"], 0)
        result = summarize_aps(self.view, source="desktop", query="corp-wifi",
                               desktop_cache=self.ops.desktop_observation_cache())
        self.assertEqual(result["rows"][0]["search_match"], "ssid")

    def test_ap_detail_five_sections_and_service_vs_desktop_boundaries(self):
        # Enable attested client on AP-NEW and another client on OTHER-AP
        self._publish_base(
            client_enabled=True,
            client_views=[
                self._sample_client_row("02:cc:00:00:00:01", "WLC-1", "AP-NEW", "5GHz", 88, 32, 433),
                self._sample_client_row("02:cc:00:00:00:02", "WLC-1", "OTHER-AP", "5GHz", 70, 22, 144),
            ],
        )

        _, aps = self.ops.dispatch({"source": "/api/observations/aps"})
        ap1_token = next(r["id"] for r in aps["rows"] if r["ap_name"] == "AP-NEW")

        status, detail = self.ops.dispatch({"source": f"/api/observations/ap?id={ap1_token}"})
        self.assertEqual(status, 200)
        self.assertEqual(detail["ap_name"], "AP-NEW")
        self.assertEqual(len(detail["radios"]), 2)
        self.assertEqual(detail["inventory"]["model"], "AP-515")
        self.assertTrue(detail["ssids"]["available"])
        self.assertEqual({b["ssid"] for b in detail["ssids"]["rows"]}, {"CORP-WIFI", "", "미확인"})
        self.assertEqual(detail["clients"]["attested_detail"]["total"], 1)
        self.assertEqual(detail["clients"]["attested_detail"]["rows"][0]["ap_name"], "AP-NEW")
        self.assertFalse(detail["clients"]["general_association"]["raw_mac_exposed"])
        self.assertFalse(detail["clients"]["attested_detail"]["airtime_validated"])
        self.assertEqual(detail["history"]["resolutions"], ["raw", "5m", "1h"])

        # Raw wired MAC and raw client MAC MUST NOT leak
        serialized = json.dumps(detail, ensure_ascii=False)
        self.assertNotIn(self.mac1, serialized)
        self.assertNotIn("02:cc:00:00:00:01", serialized)

        fresh_cache = self.ops.desktop_observation_cache()
        row = fresh_cache["slots"]["WLC-1"]
        fresh_cache["slots"]["WLC-1"] = dict(row, running=True, stale=False, sources=[
            {"command":"show ap bss-table","status":"parsed","last_success_at":self.now}])
        requested = []
        def pending(owner, now):
            requested.append((owner, now))
            return {"state":"queued", "reason":"active_gap", "scheduled_at":now+300}
        fresh_cache["desktop_inventory_status"] = pending
        joined = ap_detail(self.view, ap1_token, source="desktop", role="operator", desktop_cache=fresh_cache)
        self.assertEqual(requested, [("WLC-1", self.now)])
        self.assertEqual(joined["inventory"]["inventory_recheck"]["state"], "queued")
        grid = joined["ssids"]["radio_grid"]
        self.assertIn("CORP-WIFI",{r["ssid"] for r in grid["rows"]})
        self.assertNotIn("02:aa:bb:cc",json.dumps(grid))
        self.assertNotIn("healthy",json.dumps(grid))

        # Service AP detail MUST redact raw SSID/BSSID and desktop inventory cache
        svc_detail = ap_detail(
            self.view, ap1_token, source="service", role="operator",
            desktop_cache=fresh_cache,
        )
        self.assertNotIn("radio_grid",svc_detail["ssids"])
        self.assertNotIn("inventory_recheck",svc_detail["inventory"])
        self.assertEqual(requested, [("WLC-1", self.now)])
        self.assertFalse(svc_detail["ssids"]["available"])
        self.assertEqual(svc_detail["ssids"]["reason"], "service_raw_ssid_bssid_not_published")
        self.assertEqual(svc_detail["ssids"]["rows"], [])
        self.assertIsNone(svc_detail["inventory"]["model"])

        # Unknown token -> 404
        st404, body404 = self.ops.dispatch({"source": "/api/observations/ap?id=" + "0" * 32})
        self.assertEqual(st404, 404)
        self.assertEqual(body404["error"], "unknown_ap")

    def test_inventory_delta_is_desktop_only_and_controller_scoped(self):
        baseline = summarize_wlcs(self.view, self.ops.overview, source="desktop")
        first, second = (row["id"] for row in baseline["rows"][:2])
        cache = {"slots": {
            first: {"running": True, "stale": False, "ap_inventory_delta": (2, 1)},
            second: {"running": True, "stale": True, "ap_inventory_delta": (7, 4)},
        }}
        for source, expected in (("desktop", {"added": 2, "removed": 1}), ("service", None)):
            data = summarize_wlcs(self.view, self.ops.overview, source=source, desktop_cache=cache)
            by_id = {row["id"]: row for row in data["rows"]}
            self.assertEqual(by_id[first]["ap_inventory_delta"], expected)
            self.assertIsNone(by_id[second]["ap_inventory_delta"])

    def test_ap_flap_evidence_is_scoped_to_verified_physical_identity(self):
        _, aps = self.ops.dispatch({"source": "/api/observations/aps"})
        ap = next(r for r in aps["rows"] if r["ap_name"] == "AP-NEW")
        calls = []
        def lookup(controller, mac):
            calls.append((controller, mac))
            return (2, (12, 0)) if (controller, mac) == (ap["controller"], self.mac1) else None
        cache = {**self.ops.desktop_observation_cache(), "ap_stability_evidence": lookup}
        detail = ap_detail(self.view, ap["id"], source="desktop", role="operator", desktop_cache=cache)
        self.assertIs(detail["inventory"]["flap_threshold_met"], True)
        self.assertEqual(detail["clients"]["recent_drop"], {"previous": 12, "current": 0})
        self.assertEqual(calls, [(ap["controller"], self.mac1)])
        self.assertNotIn(self.mac1, json.dumps(detail))
        service = ap_detail(self.view, ap["id"], source="service", role="operator", desktop_cache=cache)
        self.assertNotIn("flap_threshold_met", service["inventory"])
        self.assertNotIn("recent_drop", service["clients"])
        self.view.meta["paused"] = True
        paused = ap_detail(self.view, ap["id"], source="desktop", role="operator", desktop_cache=cache)
        self.assertNotIn("flap_threshold_met", paused["inventory"])
        self.assertNotIn("recent_drop", paused["clients"])
        self.assertEqual(len(calls), 1)

    def test_ssid_bssid_auxiliary_view_desktop_preservation_and_service_fail_closed(self):
        status, res = self.ops.dispatch({"source": "/api/observations/ssids?page=1&size=50"})
        self.assertEqual(status, 200)
        self.assertTrue(res["available"])
        self.assertEqual(res["ssid_total"], 3)
        self.assertEqual(res["bssid_total"], 4)

        by_ssid = {s["ssid"]: s for s in res["ssids"]}
        self.assertIn("", by_ssid)
        self.assertTrue(by_ssid[""]["is_empty"])
        self.assertEqual(by_ssid[""]["bss_clients_sum"], 0)
        self.assertIn("미확인", by_ssid)
        self.assertFalse(by_ssid["미확인"]["is_empty"])
        self.assertIsNone(by_ssid["미확인"]["bss_clients_sum"])
        self.assertEqual(by_ssid["미확인"]["assoc_clients_sum"], 2)
        self.assertEqual(by_ssid["CORP-WIFI"]["bssid_count"], 2)
        self.assertEqual(by_ssid["CORP-WIFI"]["bss_clients_sum"], 8)
        self.assertEqual(by_ssid["CORP-WIFI"]["assoc_clients_sum"], 7)

        # Exact empty SSID filter and literal "미확인" filter stay completely separate
        _, empty_only = self.ops.dispatch({"source": "/api/observations/ssids?ssid=__EMPTY__"})
        self.assertEqual(empty_only["bssid_total"], 1)
        self.assertEqual(empty_only["bssids"][0]["bssid"], "02:aa:bb:cc:01:02")

        _, literal_unk = self.ops.dispatch({"source": "/api/observations/ssids?" + urlencode({"ssid": "미확인"})})
        self.assertEqual(literal_unk["bssid_total"], 1)
        self.assertEqual(literal_unk["bssids"][0]["bssid"], "02:aa:bb:cc:01:03")

        # BSSID search
        _, bssid_q = self.ops.dispatch({"source": "/api/observations/ssids?q=02:aa:bb:cc:02:01"})
        self.assertEqual(bssid_q["bssid_total"], 1)
        self.assertEqual(bssid_q["bssids"][0]["controller"], "WLC-2")

        # Service fails closed
        svc = summarize_ssids(source="service", desktop_cache=self.ops.desktop_observation_cache())
        self.assertFalse(svc["available"])
        self.assertEqual(svc["reason"], "service_raw_ssid_bssid_not_published")
        self.assertEqual(svc["ssids"], [])
        self.assertEqual(svc["bssids"], [])

    def test_bss_warning_respects_scope_and_only_links_the_same_capture(self):
        cache = self.ops.desktop_observation_cache()
        capture = {"snapshot_id": "a"*32, "run_id": "b"*32, "captured_at": 5000,
                   "relation": "same_attempt", "availability": "available", "private": "never-return"}
        item = {"command": "show ap bss-table", "status": "parsed", "run_id": "b"*32,
                "capture": capture, "diagnostics": {"command_key": "show ap bss-table",
                                                   "structure": {"trace": {"run_id": "b"*32}},
                                                   "warning_codes": ["BSS_SECONDARY_TOTAL_MISMATCH"],
                                                   "bss_client_totals": {"reported_total": "never-return"}}}
        cache["slots"]["WLC-1"]["sources"] = [item]

        def warnings(**filters):
            return summarize_ssids(source="desktop", desktop_cache=cache, **filters)["bss_warnings"]

        self.assertEqual(warnings(), [{"controller": "WLC-1", "capture": {
            "run_id": "b"*32, "snapshot_id": "a"*32, "captured_at": 5000}}])
        self.assertEqual(warnings(controller="WLC-2"), [])
        self.assertEqual(warnings(ssid_kind="exact", ssid="absent"), [])
        self.assertNotIn("bss_warnings", summarize_ssids(source="service", desktop_cache=cache))
        for change in ({"run_id": "c"*32}, {"relation": "previous_attempt"}, {"availability": "evicted"}):
            item["capture"] = {**capture, **change}
            self.assertEqual(warnings(), [{"controller": "WLC-1", "capture": None}])
        item["capture"] = capture
        item["diagnostics"]["structure"]["trace"]["run_id"] = "d"*32
        self.assertEqual(warnings(), [])
        item["diagnostics"]["structure"]["trace"]["run_id"] = "b"*32
        item["status"] = "parse_error"
        self.assertEqual(warnings(), [])
        item.update(status="parsed", diagnostics={"warning_codes": []})
        self.assertEqual(warnings(), [])

    def test_client_tab_separation_capability_disclosure_and_role_boundary(self):
        # Before attestation: attested_detail disabled, general association still visible
        status, desk = self.ops.dispatch({"source": "/api/observations/clients?page=1&size=50"})
        self.assertEqual(status, 200)
        self.assertFalse(desk["general_association"]["raw_mac_exposed"])
        self.assertEqual(desk["general_association"]["desktop_ap_summary_total"], 2)
        self.assertFalse(desk["attested_detail"]["enabled"])
        self.assertEqual(desk["attested_detail"]["rows"], [])
        cap = desk["capability_disclosure"]
        self.assertFalse(cap["station_retry_stats"]["requires_separate_approval"])
        self.assertNotIn("승인", cap["attested_health_snr"]["scope"])
        self.assertNotIn("승인", cap["station_retry_stats"]["scope"])
        self.assertFalse(cap["client_airtime"]["supported"])
        self.assertFalse(cap["client_airtime"]["collected"])
        self.assertFalse(cap["association_history"]["permitted"])

        # Enable attestation and verify role boundaries on Service operator vs admin
        self._publish_base(
            client_enabled=True,
            client_views=[
                self._sample_client_row("02:cc:00:00:00:99", "WLC-1", "AP-NEW", "5GHz", 91, 34, 866),
            ],
        )

        op = summarize_clients(
            self.view, self.ops.overview, source="service", role="operator",
            desktop_cache=self.ops.desktop_observation_cache(),
        )
        self.assertEqual(op["attested_detail"]["total"], 1)
        self.assertEqual(op["general_association"]["desktop_ap_summary"], [])
        self.assertFalse(op["capability_disclosure"]["association_history"]["permitted"])
        self.assertFalse(op["capability_disclosure"]["client_airtime"]["supported"])
        self.assertNotIn("02:cc:00:00:00:99", json.dumps(op))

        # Service admin sees permitted=True (enabled reflects whether association_history store is attached)
        admin = summarize_clients(self.view, self.ops.overview, source="service", role="admin")
        self.assertTrue(admin["capability_disclosure"]["association_history"]["permitted"])
        self.assertFalse(admin["capability_disclosure"]["association_history"]["enabled"])

    def test_station_capability_is_separate_from_client_table(self):
        view = SimpleNamespace(association_history=None)
        for enabled in (False, True, None):
            with self.subTest(enabled=enabled):
                view.clients_page = Mock(return_value={"enabled": True, "station_enabled": enabled})
                result = summarize_clients(view, lambda *_: {}, source="desktop", role="local")
                cap = result["capability_disclosure"]
                self.assertTrue(cap["attested_health_snr"]["enabled"])
                self.assertIs(cap["station_retry_stats"]["enabled"], enabled)
                self.assertFalse(result["field_validated"])

    def test_common_diagnostics_zero_ssh_and_no_raw_cli_leak(self):
        status, desk = self.ops.dispatch({"source": "/api/observations/diagnostics"})
        self.assertEqual(status, 200)
        self.assertTrue(desk["raw_capture_supported"])
        self.assertFalse(desk["extra_ssh_triggered"])
        self.assertEqual([c["controller"] for c in desk["controllers"]], ["WLC-1", "WLC-2"])
        wlc1 = desk["controllers"][0]
        self.assertEqual(wlc1["radio"]["observation_status"], "observed")
        self.assertEqual(wlc1["association"]["active_clients"], 14)
        self.assertEqual(wlc1["cluster_load"]["ap"]["status"], "success")
        self.assertEqual(len(wlc1["desktop_sources"]), 1)
        self.assertEqual(wlc1["desktop_sources"][0]["capture"]["availability"], "available")

        # Filter by controller
        _, one = self.ops.dispatch({"source": "/api/observations/diagnostics?controller=WLC-2"})
        self.assertEqual([c["controller"] for c in one["controllers"]], ["WLC-2"])

        # Service diagnostics fails closed on raw capture
        svc_overview = lambda v, f: {**self.ops.overview(v, f), "source": "service"}
        svc = summarize_diagnostics(self.view, svc_overview, desktop_cache=self.ops.desktop_observation_cache())
        self.assertFalse(svc["raw_capture_supported"])
        self.assertTrue(all(c["desktop_sources"] == [] for c in svc["controllers"]))
        self.assertEqual(self.ssh_calls, [])

    def test_large_scale_4_wlcs_2000_physical_aps_4000_radios(self):
        # S06-05 synthetic scale verification: 4 WLCs, 2,000 physical APs, 4,000 Radios
        scale_view = DiagnosticView(self.store, lambda: self.now, key=b"scale-s06-key")
        rows = []
        ap_index = {}
        wlcs = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
        for idx in range(2000):
            wlc = wlcs[idx % 4]
            hi = (idx >> 8) & 0xFF
            lo = idx & 0xFF
            physical = f"site:02:00:00:00:{hi:02x}:{lo:02x}"
            ap_name = f"AP-{idx:04d}"
            for band_idx, (band, ch) in enumerate((("2.4GHz", 6), ("5GHz", 44))):
                rid = f"{physical}:{band_idx}"
                tok = scale_view.token("radio\0" + rid)
                ap_index[tok] = physical
                rows.append({
                    "id": tok,
                    "controller": wlc,
                    "ap_name": ap_name,
                    "band": band,
                    "channel": ch,
                    "utilization": (idx + band_idx * 10) % 95,
                    "interference": idx % 20,
                    "noise": -92,
                    "observed_at": self.now,
                    "freshness": "observed",
                    "risk_status": "UNKNOWN",
                    "quality": "unvalidated",
                    "quality_score": None,
                    "incident_id": None,
                })
        with scale_view.lock:
            scale_view.rows = rows
            scale_view.ap_index = ap_index
            scale_view.meta = {
                "available": True,
                "paused": False,
                "published_at": self.now,
                "expected_controllers": 4,
                "coherent_controllers": 4,
                "registered_controllers": list(wlcs),
            }

        t0 = time.perf_counter()
        p1 = summarize_aps(scale_view, source="service", page=1, size=50)
        p40 = summarize_aps(scale_view, source="service", page=40, size=50)
        by_wlc = summarize_aps(scale_view, source="service", controller="WLC-3", page=1, size=50)
        by_q = summarize_aps(scale_view, source="service", query="AP-1999", page=1, size=50)
        elapsed = time.perf_counter() - t0

        self.assertEqual(p1["total"], 2000)
        self.assertEqual(len(p1["rows"]), 50)
        self.assertEqual(len(p40["rows"]), 50)
        self.assertEqual(p40["rows"][-1]["ap_name"], "AP-1999")
        self.assertEqual(by_wlc["total"], 500)
        self.assertEqual(by_q["total"], 1)
        self.assertEqual(by_q["rows"][0]["radio_count"], 2)
        self.assertEqual(by_q["rows"][0]["bands"], ["5GHz", "2.4GHz"])
        self.assertNotIn("02:00:00:00:", json.dumps(p1))
        self.assertLess(elapsed, 3.0)

    def test_unmeasured_empty_multi_cluster_fallback_and_fail_closed_validation(self):
        # Empty/unmeasured radio metrics + multi-cluster + active AP fallback + fail-closed invalid params
        unmeasured_radio = _make_radio(
            "site:02:00:00:00:08:01:0", "site:02:00:00:00:08:01",
            "AP-UNMEASURED", "WLC-1", "5GHz", 36, self.now, None, None, None,
        )
        empty_store = Store(self.root / "empty_data", mode="diagnostic")
        empty_store.save(unmeasured_radio)
        view = DiagnosticView(empty_store, lambda: self.now, key=b"s06-unmeasured")
        view.publish(
            {
                "coherent_controllers": 2,
                "expected_controllers": 2,
                "mapped_radios": 1,
                "cluster": {
                    "expected": 2,
                    "nodes": [
                        {"controller": "WLC-1", "state": "connected_observed", "observed_at": self.now},
                        {"controller": "WLC-2", "state": "connected_observed", "observed_at": self.now},
                    ],
                    "load": {
                        "ap": {
                            "data_source": "cluster_load",
                            "status": "multi_cluster",
                            "groups": [
                                {"group_id": "cluster-1", "status": "single_source", "registration_scope": "complete", "observed_at": self.now, "rows": [{"controller": "WLC-1", "active": 5, "standby": 0, "active_share_percent": 100.0, "standby_share_percent": 0.0}]},
                                {"group_id": "cluster-2", "status": "single_source", "registration_scope": "complete", "observed_at": self.now, "rows": [{"controller": "WLC-2", "active": 0, "standby": 0, "active_share_percent": None, "standby_share_percent": None}]},
                            ],
                        },
                        "client": {
                            "data_source": "unavailable",
                            "status": "unknown",
                            "reason": "budget_deferred",
                            "fallback": {
                                "available": True,
                                "rows": [{"controller": "WLC-1", "active": 4, "active_share_percent": 100.0, "observed_at": self.now}],
                            },
                        },
                    },
                },
            },
            [(unmeasured_radio.radio_id, self.now)],
        )
        aps = summarize_aps(view, source="service")
        self.assertEqual(aps["total"], 1)
        row = aps["rows"][0]
        self.assertIsNone(row["max_utilization"])
        self.assertIsNone(row["max_interference"])
        self.assertIsNone(row["worst_noise"])

        wlcs = summarize_wlcs(view, lambda v, f: self.ops.overview(v, f), source="service", role="operator")
        by_id = {r["id"]: r for r in wlcs["rows"]}
        self.assertEqual(by_id["WLC-1"]["ap_load"]["group_id"], "cluster-1")
        self.assertEqual(by_id["WLC-2"]["ap_load"]["group_id"], "cluster-2")
        self.assertEqual(by_id["WLC-2"]["ap_load"]["active"], 0)
        self.assertFalse(by_id["WLC-1"]["client_load"]["official"])
        self.assertIsNone(by_id["WLC-1"]["client_load"]["standby"])

        # Fail-closed validation for bad query / page / freshness / risk_status / ap token
        with self.assertRaises(ValueError):
            summarize_aps(view, source="service", page=0)
        with self.assertRaises(ValueError):
            summarize_aps(view, source="service", size=101)
        with self.assertRaises(ValueError):
            summarize_aps(view, source="service", freshness="bogus")
        with self.assertRaises(ValueError):
            summarize_aps(view, source="service", risk_status="BOGUS")
        with self.assertRaises(ValueError):
            summarize_wlcs(view, self.ops.overview, query="bad\x00char")
        with self.assertRaises(ValueError):
            self.ops.dispatch({"source": "/api/observations/ap?id=not-a-hex-token"})


class ObservationsHubServiceHTTPTests(unittest.TestCase):
    def test_service_http_auth_roles_and_audit(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            cert, key = certificate(p)
            now = int(time.time())
            store = Store(p / "data", mode="diagnostic")
            r = _make_radio("site:02:00:00:00:09:01:1", "site:02:00:00:00:09:01", "SVC-AP-1", "w1", "5GHz", 36, now, 55, 8, -91)
            store.save(r)
            view = DiagnosticView(store, time.time, key=b"svc-s06-key")
            view.publish(
                {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1, "registered_controllers": ["w1"]},
                [(r.radio_id, now)],
            )
            audit = AuditLog(p / "audit.db")
            auth = Auth({"op": "operator", "admin": "admin"}, lambda u, pw: pw == "fixture", audit_sink=audit.auth_event)
            cfg = WebConfig("127.0.0.1", "127.0.0.1:0", 0, (IPv4Network("127.0.0.1/32"),), "w1", cert, key, {}, cert_expiry(cert, "127.0.0.1"))
            proxy = SimpleNamespace(**vars(cfg))
            targets = (SimpleNamespace(id="w1", ip="198.51.100.10"),)
            workers = {"w1": Worker(lambda: now)}
            workers["w1"].ap_client_surge_reference = lambda mac: (
                (0, 14, now-80, now-5) if mac == "02:00:00:00:09:01" else None)
            workers["w1"].cpu_display_snapshot = lambda: (
                {"peak_percent": 82, "peak_at": now, "first_observed_at": now,
                 "latest_observed_at": now, "private_fixture": "never-expose"},
                (82, now),
            )
            handler = handler_for(
                view, auth, audit, proxy,
                service_targets=targets, workers=workers,
                ap_loss=lambda slot, mac: (0, 1, 1, now-5, 20)
                if (slot, mac) == ("w1", "02:00:00:00:09:01") else None,
                ap_intermittent=lambda slot, mac: (3, now-40)
                if (slot, mac) == ("w1", "02:00:00:00:09:01") else None,
                ap_intermittent_events=lambda slot: (("02:00:00:00:09:79", "SVC-INTERMITTENT", (3, now-40)),)
                if slot == "w1" else self.fail("unregistered intermittent lookup"),
                ap_loss_events=lambda slot: (("02:00:00:00:09:77", "SVC-INV-ONLY", (0, 1, 1, now-5, 20)),)
                if slot == "w1" else self.fail("unregistered inventory event lookup"),
            )
            server = RestrictedTLS(proxy, handler, tls_context(cert, key))
            proxy.port = server.server_port
            proxy.authority = f"127.0.0.1:{proxy.port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            ctx = ssl.create_default_context(cafile=str(cert))
            try:
                def req(method, path, body=None, cookie=None):
                    conn = HTTPSConnection("127.0.0.1", proxy.port, context=ctx, timeout=5)
                    headers = {"Host": proxy.authority}
                    if method == "POST":
                        headers["Origin"] = "https://" + proxy.authority
                    if cookie:
                        headers["Cookie"] = cookie
                    if body is not None:
                        headers["Content-Type"] = "application/x-www-form-urlencoded"
                    conn.request(method, path, body=body, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    set_cookie = resp.getheader("Set-Cookie")
                    conn.close()
                    return resp.status, raw, set_cookie

                def login(user):
                    st, _, sc = req("POST", "/auth/login", urlencode({"username": user, "password": "fixture"}).encode())
                    self.assertEqual(st, 303)
                    return sc.split(";", 1)[0]

                # Unauthenticated requests fail closed (401)
                for route in (
                    "/api/observations/wlcs",
                    "/api/observations/aps",
                    "/api/observations/ssids",
                    "/api/observations/clients",
                    "/api/observations/diagnostics",
                ):
                    st, _, _ = req("GET", route)
                    self.assertEqual(st, 401, route)

                # Operator session: management_ip redacted, SSID redacted, association_history not permitted
                op_cookie = login("op")
                st, raw, _ = req("GET", "/api/observations/wlcs", cookie=op_cookie)
                self.assertEqual(st, 200)
                op_wlcs = json.loads(raw)
                self.assertEqual(op_wlcs["rows"][0]["id"], "w1")
                self.assertIsNone(op_wlcs["rows"][0]["management_ip"])
                self.assertEqual(op_wlcs["rows"][0]["resource_collection"]["daily_cpu"], {
                    "peak_percent": 82, "peak_at": now, "first_observed_at": now,
                    "latest_observed_at": now, "headroom_pp": -12, "current_at": now,
                })
                self.assertNotIn("never-expose", raw.decode())
                self.assertNotIn("198.51.100.10", raw.decode())

                st, raw, _ = req("GET", "/api/observations/aps", cookie=op_cookie)
                self.assertEqual(st, 200)
                aps = json.loads(raw)
                self.assertEqual(aps["total"], 1)
                self.assertEqual(aps["rows"][0]["client_surge_reference"], {
                    "previous": 0, "current": 14, "previous_at": now-80,
                    "observed_at": now-5, "reference_only": True,
                })
                loss_expected = {"clients": 0, "measured_aps": 1, "affected_aps": 1,
                                 "observed_at": now-5, "prior_age_seconds": 20, "reference_only": True}
                self.assertEqual(aps["rows"][0]["loss_reference"], loss_expected)
                intermittent_expected = {"transitions": 3, "minimum_transitions": 3, "window_hours": 24,
                                         "observed_at": now-40, "reference_only": True}
                self.assertEqual(aps["rows"][0]["intermittent_reference"], intermittent_expected)
                self.assertEqual(aps["ap_inventory_intermittent"], [
                    {"controller": "w1", "ap_name": "SVC-INTERMITTENT", "intermittent_reference": intermittent_expected},
                ])
                self.assertNotIn("02:00:00:00:09:79", raw.decode())
                self.assertEqual(aps["ap_inventory_loss"], [
                    {"controller": "w1", "ap_name": "SVC-INV-ONLY", "loss_reference": loss_expected},
                ])
                self.assertNotIn("02:00:00:00:09:77", raw.decode())
                ap_token = aps["rows"][0]["id"]
                self.assertNotIn("02:00:00:00:09:01", raw.decode())

                st, raw, _ = req("GET", f"/api/observations/ap?id={ap_token}", cookie=op_cookie)
                self.assertEqual(st, 200)
                ap_det = json.loads(raw)
                self.assertFalse(ap_det["ssids"]["available"])
                self.assertEqual(ap_det["loss_reference"], loss_expected)
                self.assertEqual(ap_det["intermittent_reference"], intermittent_expected)
                self.assertEqual(ap_det["ssids"]["reason"], "service_raw_ssid_bssid_not_published")

                st, raw, _ = req("GET", "/api/observations/ssids", cookie=op_cookie)
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(raw)["available"])

                st, raw, _ = req("GET", "/api/observations/clients", cookie=op_cookie)
                self.assertEqual(st, 200)
                op_clients = json.loads(raw)
                self.assertFalse(op_clients["capability_disclosure"]["association_history"]["permitted"])
                self.assertFalse(op_clients["capability_disclosure"]["client_airtime"]["supported"])

                st, raw, _ = req("GET", "/api/observations/diagnostics", cookie=op_cookie)
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(raw)["raw_capture_supported"])

                # Admin session: management_ip visible, association_history permitted
                admin_cookie = login("admin")
                st, raw, _ = req("GET", "/api/observations/wlcs", cookie=admin_cookie)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(raw)["rows"][0]["management_ip"], "198.51.100.10")

                st, raw, _ = req("GET", "/api/observations/clients", cookie=admin_cookie)
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(raw)["capability_disclosure"]["association_history"]["permitted"])

                # Audit events recorded
                summary = audit.summary()
                self.assertGreaterEqual(summary["events"], 4)
            finally:
                server.shutdown()
                server.server_close()

    def test_s07_consolidated_menu_shell_and_preserved_routes(self):
        from awqm.operations_queries import READ_PATHS
        from awqm.operations_shell import operations_shell

        for desktop, role in ((True, "operator"), (False, "operator"), (False, "admin")):
            html = operations_shell(desktop=desktop, role=role, csrf="fixture-csrf").decode("utf-8")
            # S07 + S09 remove duplicate main menus (radios, clients, rf, workbench, history)
            for removed_view in ("radios", "clients", "rf", "workbench", "history"):
                self.assertNotIn(f'data-view="{removed_view}"', html)
            for removed_label in ("AP 품질 관측", "사용자 분석", "RF 분석", ">장애 분석<", "장애 및 이력"):
                self.assertNotIn(removed_label, html)
            # Top-level navigation is intentionally limited to three menus.
            nav = html.split('<nav id="nav"',1)[1].split("</nav>",1)[0]
            self.assertEqual(re.findall(r'data-view="([^"]+)"', nav), ["overview","observations","settings"])
            self.assertIn('id="noc-mode" data-view="noc"', html)
            self.assertIn('>AP 상태</span>', nav)
            self.assertNotIn('id="quality-pages"', html)
            self.assertNotIn('id="quality-incidents"', html)
            self.assertNotIn('id="quality-client"', html)
            self.assertNotIn('>장애 관리</button>', html)
            self.assertNotIn('data-settings-tab="collection" data-view="operations"', html)
            self.assertNotIn('<details id="settings-advanced"', html)
            settings_tabs = html.split('<div id="settings-tabs"', 1)[1].split("</div>", 1)[0]
            self.assertEqual(
                re.findall(r'data-settings-tab="([^"]+)"', settings_tabs),
                ["devices", "collection", "quality", "data", "display"],
            )

        # All legacy API paths and S06 observation endpoints remain intact
        for route in (
            "/api/operations/overview", "/api/radios", "/api/radio", "/api/ap-radios",
            "/api/neighbors", "/api/history", "/api/clients", "/api/client",
            "/api/incidents", "/api/incidents/as-of", "/api/incident",
            "/api/observations/wlcs", "/api/observations/aps", "/api/observations/ap",
            "/api/observations/ssids", "/api/observations/clients", "/api/observations/diagnostics",
        ):
            self.assertIn(route, READ_PATHS)


if __name__ == "__main__":
    unittest.main()
