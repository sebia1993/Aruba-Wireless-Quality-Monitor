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
from awqm.auth import Auth
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_view import DiagnosticView
from awqm.diagnostic_web import RestrictedTLS, handler_for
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
from awqm.web_config import WebConfig, cert_expiry, tls_context
from test_diagnostic_web import certificate
from test_manual_jobs import Worker


def _make_radio(radio_id, ap_id, ap_name, controller, band, channel, now, util=35, interf=6, noise=-93):
    return Radio(
        radio_id, ap_id, ap_name, controller, band, channel, now,
        util, interf, noise, source="aos8-cli-unvalidated",
    )


class ObservationsHubUnitTests(unittest.TestCase):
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

        # Service AP detail MUST redact raw SSID/BSSID and desktop inventory cache
        svc_detail = ap_detail(
            self.view, ap1_token, source="service", role="operator",
            desktop_cache=self.ops.desktop_observation_cache(),
        )
        self.assertFalse(svc_detail["ssids"]["available"])
        self.assertEqual(svc_detail["ssids"]["reason"], "service_raw_ssid_bssid_not_published")
        self.assertEqual(svc_detail["ssids"]["rows"], [])
        self.assertIsNone(svc_detail["inventory"]["model"])

        # Unknown token -> 404
        st404, body404 = self.ops.dispatch({"source": "/api/observations/ap?id=" + "0" * 32})
        self.assertEqual(st404, 404)
        self.assertEqual(body404["error"], "unknown_ap")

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
            handler = handler_for(
                view, auth, audit, proxy,
                service_targets=targets, workers=workers,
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
                self.assertNotIn("198.51.100.10", raw.decode())

                st, raw, _ = req("GET", "/api/observations/aps", cookie=op_cookie)
                self.assertEqual(st, 200)
                aps = json.loads(raw)
                self.assertEqual(aps["total"], 1)
                ap_token = aps["rows"][0]["id"]
                self.assertNotIn("02:00:00:00:09:01", raw.decode())

                st, raw, _ = req("GET", f"/api/observations/ap?id={ap_token}", cookie=op_cookie)
                self.assertEqual(st, 200)
                ap_det = json.loads(raw)
                self.assertFalse(ap_det["ssids"]["available"])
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
            for removed_label in ("AP 품질 관측", "사용자 분석", "RF 분석", "장애 분석", "장애 및 이력"):
                self.assertNotIn(removed_label, html)
            # Top-level navigation is intentionally limited to three menus.
            nav = html.split('<nav id="nav"',1)[1].split("</nav>",1)[0]
            self.assertEqual(re.findall(r'data-view="([^"]+)"', nav), ["overview","observations","settings"])
            self.assertIn('id="noc-mode" data-view="noc"', html)
            quality = html.split('<nav id="quality-pages"',1)[1].split("</nav>",1)[0]
            self.assertIn('id="quality-observations"', quality)
            self.assertIn('id="quality-incidents">장애 관리', quality)
            self.assertIn('data-settings-tab="collection" data-view="operations"', html)
            advanced = html.split('<details id="settings-advanced" hidden>',1)[1].split("</details>",1)[0]
            self.assertIn('id="advanced-diagnostics"', advanced)
            for tab in ("data","advanced"):
                self.assertIn(f'data-settings-tab="{tab}"', advanced)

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
