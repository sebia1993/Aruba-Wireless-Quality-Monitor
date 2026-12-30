"""S09 (RE-008) unit & integration tests: consolidated incidents menu + manual investigation."""
import csv
import json
import re
import sqlite3
import ssl
import tempfile
import threading
import unittest
from dataclasses import replace
from http.client import HTTPSConnection
from ipaddress import IPv4Network
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.desktop_operations import DesktopOperations
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, handler_for
from awqm.field_validation import Approval
from awqm.live_clients import ClientApproval
from awqm.manual_investigation import (
    manual_investigation_csv,
    manual_investigation_html,
    run_manual_investigation,
)
from awqm.manual_jobs import ManualReservations, ReservationRejected
from awqm.model import Radio
from awqm.operations_shell import operations_shell
from awqm.quality_ledger import QualityLedger
from awqm.rf_quality_policy import RFQualityPolicy
from awqm.storage import Store
from tools.fixtures.https.web_config import WebConfig, cert_expiry, tls_context
from test_diagnostic_web import certificate
from test_manual_jobs import Worker


def _radio(radio_id, ap_id, ap_name, controller, band, channel, observed_at, util=40, interf=5, noise=-94):
    return Radio(
        radio_id,
        ap_id,
        ap_name,
        controller,
        band,
        channel,
        observed_at,
        util,
        interf,
        noise,
        source="aos8-cli-unvalidated",
    )


class S09IncidentsAndManualInvestigationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")
        self.ledger = QualityLedger(self.store)
        self.now = 1_700_050_000
        self.view = DiagnosticView(
            self.store,
            lambda: self.now,
            key=b"s09-manual-inv-key",
            incidents=self.ledger.incidents,
        )
        self.mac1 = "02:00:00:00:09:01"
        self.mac2 = "02:00:00:00:09:02"
        # Save historical samples (NO formal automatic Incidents created!)
        self.samples_r1 = [
            _radio(f"site:{self.mac1}:1", f"site:{self.mac1}", "AP-VOC-1", "WLC-1", "5GHz", 36, self.now - 1800, 58, 14, -89),
            _radio(f"site:{self.mac1}:1", f"site:{self.mac1}", "AP-VOC-1", "WLC-1", "5GHz", 36, self.now - 900, 82, 34, -79),
            _radio(f"site:{self.mac1}:1", f"site:{self.mac1}", "AP-VOC-1", "WLC-1", "5GHz", 36, self.now - 300, 42, 6, -93),
        ]
        # Second radio with missing metrics (must NEVER be classified normal!)
        self.samples_r2 = [
            _radio(f"site:{self.mac2}:0", f"site:{self.mac2}", "=cmd|AP-MISSING", "WLC-2", "2.4GHz", 6, self.now - 600, None, None, None),
        ]
        for s in (*self.samples_r1, *self.samples_r2):
            self.store.save(s)

        self.view.publish(
            {
                "coherent_controllers": 2,
                "expected_controllers": 2,
                "mapped_radios": 2,
                "active_clients": 0,
                "registered_controllers": ["WLC-1", "WLC-2"],
            },
            [
                (self.samples_r1[-1].radio_id, self.now),
                (self.samples_r2[-1].radio_id, self.now),
            ],
        )
        self.r1_token = self.view.token(self.samples_r1[-1].radio_id)
        self.r2_token = self.view.token(self.samples_r2[-1].radio_id)

    def test_three_main_menus_preserve_secondary_routes_without_duplicates(self):
        for desktop, role in ((True, "operator"), (False, "operator"), (False, "admin")):
            html = operations_shell(desktop=desktop, role=role, csrf="fixture-csrf").decode("utf-8")
            navigation = html.split('<nav id="nav"', 1)[1].split("</nav>", 1)[0]
            nav_views = re.findall(r'data-view="([^"]+)"', navigation)
            self.assertEqual(re.findall(r'data-view="([^"]+)"', html),
                             ["overview", "observations", "settings", "noc"])
            self.assertNotIn('data-settings-tab="collection" data-view="operations"', html)
            self.assertEqual(
                re.findall(r'data-settings-tab="([^"]+)"', html),
                ["devices", "collection", "quality", "data", "display"],
            )
            self.assertIn('id="noc-mode" data-view="noc"', html)
            self.assertNotIn('id="quality-incidents"', html)
            self.assertNotIn('id="kiosk-slide-period"', html)
            self.assertIn('id="global-wlc"', html)
            self.assertEqual(re.findall(r'aria-label="([^"]+)"', navigation)[1:], ["현황", "AP 상태", "설정"])
            self.assertIn('<details id="operator-display-settings"', html)
            self.assertIn('<summary>글자, 색상 및 표 설정</summary>', html)
            for removed in ("operator-display-settings-btn", "operator-palette-open", "operator-display-freeze", "operator-apply-update", "refresh"):
                self.assertNotIn(f'id="{removed}"', html)
            self.assertIn('id="operator-collection-control"', html)
            self.assertEqual(
                nav_views,
                ["overview", "observations", "settings"],
            )
            for removed in ("workbench", "history", "radios", "clients", "rf"):
                self.assertNotIn(f'data-view="{removed}"', html)
            self.assertNotIn("장애 관리", navigation)
            self.assertNotIn(">장애 분석<", html)
            self.assertNotIn("장애 및 이력", html)

    def test_manual_investigation_without_automatic_incidents_and_missing_not_normal(self):
        # Confirm 0 formal incidents before investigation
        before = self.view.incident_list(1, "all", self.now - 86400, self.now + 10)
        self.assertEqual(before["total"], 0)

        # Investigate Radio with retained history and 0 formal incidents
        rep = run_manual_investigation(
            self.view,
            policy=RFQualityPolicy(updated_at=self.now-3600),
            target_kind="radio",
            target_id=self.r1_token,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            source="desktop",
            role="operator",
            manual_available=False,
        )
        self.assertEqual(rep["investigation_type"], "manual_reference_analysis")
        self.assertFalse(rep["field_validated"])
        self.assertEqual(rep["service_impact"], "unverified")
        self.assertFalse(rep["formal_incident_created"])
        self.assertFalse(rep["auto_registered"])
        self.assertFalse(rep["extra_ssh_triggered"])
        self.assertFalse(rep["historical_client_data_retained"])
        self.assertTrue(rep["target"]["resolved"])
        self.assertEqual(rep["coverage"]["total_samples"], 3)
        self.assertEqual(rep["related_incidents"], [])
        self.assertEqual(len(rep["findings"]), 1)
        f = rep["findings"][0]
        self.assertEqual(f["status"], "danger")
        self.assertEqual(f["danger_samples"], 1)
        self.assertEqual(f["watch_samples"], 1)
        self.assertEqual(f["normal_samples"], 1)
        self.assertEqual(f["max_utilization"], 82)
        self.assertEqual(f["max_interference"], 34)
        self.assertEqual(f["worst_noise"], -79)
        self.assertEqual({c["code"] for c in f["candidates"]}, {"RF04", "RF07"})
        self.assertTrue(all(c["formal_verdict"] is False for c in f["candidates"]))
        self.assertFalse(f["precision"]["eligible"])
        self.assertEqual(f["precision"]["reason"], "manual_detail_disabled")

        # Confirm NO formal incident was created by manual investigation
        after = self.view.incident_list(1, "all", self.now - 86400, self.now + 10)
        self.assertEqual(after["total"], 0)

        # Missing metrics must NEVER be marked normal_reference
        rep_missing = run_manual_investigation(
            self.view,
            target_kind="radio",
            target_id=self.r2_token,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            manual_available=True,
        )
        f2 = rep_missing["findings"][0]
        self.assertEqual(f2["status"], "incomplete")
        self.assertEqual(f2["incomplete_samples"], 1)
        self.assertEqual(f2["normal_samples"], 0)
        self.assertFalse(f2["precision"]["eligible"])
        self.assertEqual(f2["precision"]["reason"], "current_attested_congestion_required")

    def test_report_time_has_both_sides_without_creating_an_incident(self):
        at = self.now - 600
        q = dict(target_kind="wlc", target_id="WLC-1", controller="WLC-1", source="desktop",
                 start=at-900, end=at+601, report_at=at)
        result = run_manual_investigation(self.view, **q)
        points = result["findings"][0]["report_samples"]
        self.assertEqual([(p["offset"], p["at"], p["utilization"]) for p in points],
                         [("before", at-300, 82), ("after", at+300, 42)])
        self.assertFalse(result["extra_ssh_triggered"] or result["formal_incident_created"])
        self.assertFalse(result["related_incidents"])
        q.update(end=at+300)
        self.assertEqual([p["offset"] for p in run_manual_investigation(self.view, **q)["findings"][0]["report_samples"]],
                         ["before"])
        with self.assertRaises(ValueError):
            run_manual_investigation(self.view, **dict(q, report_at=q["end"]))

    def test_report_time_ap_recent_uses_same_radio_and_owner_or_marks_delay(self):
        ap = "site:" + self.mac1
        at = self.now - 600
        second = _radio(ap+":0", ap, "AP-VOC-1", "WLC-1", "2.4GHz", 6, at, 0, 13, -96)
        now = [_radio(ap+":1", ap, "AP-VOC-1", "WLC-1", "5GHz", 44, self.now, 0, 8, -95),
               _radio(ap+":0", ap, "AP-VOC-1", "WLC-1", "2.4GHz", 11, self.now, 75, 0, -92)]
        for sample in [second, *now]:
            self.store.save(sample)
        self.view.publish({"registered_controllers":["WLC-1"]}, [(s.radio_id, self.now) for s in now])
        args = dict(target_kind="ap", target_id=self.view.token("obs-ap\0"+ap), controller="WLC-1",
                    source="desktop", start=at-900, end=at+450, report_at=at)
        def read():
            return {r["band"]: r for r in run_manual_investigation(self.view, **args)["findings"]}
        rows = read()
        self.assertEqual([p["offset"] for p in rows["5GHz"]["report_samples"]], ["before","after"])
        self.assertEqual(rows["2.4GHz"]["report_samples"][0]["utilization"], 0)
        self.assertEqual(rows["2.4GHz"]["report_samples"][0]["channel"], 6)
        self.assertEqual(rows["2.4GHz"]["recent"]["channel"], 11)
        self.assertEqual(rows["2.4GHz"]["recent"]["interference"], 0)
        self.assertEqual(rows["5GHz"]["recent"]["at"], self.now)
        self.assertEqual(rows["5GHz"]["recent"]["channel"], 44)
        self.assertEqual(rows["5GHz"]["recent"]["utilization"], 0)
        with self.assertRaises(ValueError):
            run_manual_investigation(self.view, **{**args, "controller": "WLC-2"})
        self.now += 300
        inactive = read()["5GHz"]["recent"]
        self.assertEqual(inactive["status"], "delayed")
        self.assertNotIn("utilization", inactive)
        self.assertEqual(inactive["at"], self.now - 300)

    def test_report_keeps_sample_band_and_scoped_radio_count_across_band_changes(self):
        ap = "site:" + self.mac1
        at = self.now - 600
        slot = self.samples_r1[0]
        old = replace(slot, band="2.4GHz", channel=6, observed_at=at, utilization=88, clients=7)
        current = replace(slot, observed_at=self.now, channel=44, clients=0)
        other = replace(current, radio_id=ap+":2", channel=48, clients=11)
        missing = replace(current, radio_id=ap+":3", channel=52, clients=None)
        fallback = replace(current, radio_id=ap+":4", channel=56, clients=3, client_count_basis="active_fallback")
        fresh = [current, other, missing, fallback]
        self.store.save_batch([old, *fresh])
        self.view.publish({"registered_controllers":["WLC-1"]}, [(r.radio_id,self.now) for r in fresh])
        args = dict(target_kind="ap", target_id=self.view.token("obs-ap\0"+ap), controller="WLC-1",
                    source="desktop", start=at-900, end=at+450, report_at=at)
        report = run_manual_investigation(self.view, **args)
        rows = {r["channel"]: r for r in report["findings"]}
        self.assertEqual([(p["band"],p["channel"]) for p in rows[44]["report_samples"]],
                         [("5GHz",36), ("2.4GHz",6), ("5GHz",36)])
        self.assertEqual(rows[44]["period_bands"], ["2.4GHz","5GHz"])
        self.assertEqual(rows[44]["recent"]["band"], "5GHz")
        self.assertEqual(rows[44]["recent"]["clients"], 0)
        self.assertEqual(rows[48]["recent"]["clients"], 11)
        for channel in (52,56):
            self.assertNotIn("clients", rows[channel]["recent"])
        data = manual_investigation_csv(report).decode("utf-8-sig")
        exported = list(csv.reader(data.splitlines()))
        summary = next(row for row in exported if row[2:3] == ["2.4GHz / 5GHz"])
        self.assertEqual(summary[3], "36")
        event = next(row for row in exported if row[3:4] == ["발생 시각"])
        self.assertEqual((event[2], event[5:8]), ("2.4GHz", ["6","7","88"]))
        html = manual_investigation_html(report).decode()
        self.assertIn("<td>2.4GHz / 5GHz</td><td>36</td>", html)
        self.assertIn("<td>2.4GHz</td><td>발생 시각</td>", html)
        self.assertNotIn("<td>5GHz</td><td>발생 시각</td>", html)
        service = run_manual_investigation(self.view, **dict(args,source="service"))
        for item in service["findings"]:
            self.assertNotIn("recent", item)
            for sample in item["report_samples"]:
                self.assertNotIn("clients", sample)
        self.now += 300
        for item in run_manual_investigation(self.view, **args)["findings"]:
            self.assertNotIn("clients", item["recent"])

    def test_controller_scope_precedes_raw_history_limit(self):
        radio_id = self.samples_r1[-1].radio_id
        self.store.save_cycle([
            _radio(radio_id, f"site:{self.mac1}", "OLD-AP", "WLC-2", "5GHz", 36,
                   self.now - 122000 + i * 60, 98) for i in range(2000)
        ])
        params = dict(target_kind="radio", target_id=self.r1_token, controller="WLC-1",
                      start=self.now - 122100, end=self.now + 1)
        result = run_manual_investigation(self.view, **params)
        self.assertTrue(result["coverage"]["has_stored_history"])
        self.assertEqual(result["findings"][0]["max_utilization"], 82)
        self.assertEqual(result["coverage"]["total_samples"], 3)
        direct = run_manual_investigation(self.view, target_kind="wlc", target_id="WLC-1",
                                          start=params["start"], end=params["end"])
        self.assertEqual(direct["coverage"]["total_samples"], 3)

    def test_shared_physical_ap_is_scoped_before_identity_summary_and_drilldown(self):
        from awqm.diagnostic_exports import prepare_export
        from awqm.observations_view import summarize_aps
        from awqm.operations_queries import query_fields, read_query
        from urllib.parse import urlsplit

        alias = _radio(f"site:{self.mac1}:0", f"site:{self.mac1}", "WLC-2-ALIAS",
                       "WLC-2", "2.4GHz", 6, self.now, 98)
        self.store.save(alias)
        self.view.publish({"coherent_controllers": 2, "expected_controllers": 2, "mapped_radios": 2},
                          [(self.samples_r1[-1].radio_id, self.now), (alias.radio_id, self.now)])
        unscoped = summarize_aps(self.view, source="service", query="WLC-2-ALIAS")["rows"][0]
        self.assertEqual(unscoped["radio_count"], 2)
        scoped = summarize_aps(self.view, source="service", controller="WLC-1")["rows"][0]
        self.assertEqual((scoped["ap_name"], scoped["controller"], scoped["radio_count"],
                          scoped["max_utilization"]), ("AP-VOC-1", "WLC-1", 1, 42))
        self.assertEqual(unscoped["id"], scoped["id"])
        path = "/api/observations/ap?" + urlencode({"id": scoped["id"], "controller": "WLC-1"})
        status, detail = read_query(urlsplit(path), self.view, lambda *_: None)
        self.assertEqual(status, 200)
        self.assertEqual(detail["history"]["radio_ids"], [self.r1_token])
        self.assertNotIn("WLC-2-ALIAS", json.dumps(detail))
        query = urlencode({"id": self.r1_token, "page": 1, "controller": "WLC-1"})
        status, radios = read_query(urlsplit("/api/ap-radios?" + query), self.view, lambda *_: None)
        self.assertEqual(status, 200)
        self.assertEqual([r["id"] for r in radios["rows"]], [self.r1_token])
        params = dict(target_kind="ap", target_id=scoped["id"], start=self.now - 3600,
                      end=self.now + 1, controller="WLC-1")
        report = run_manual_investigation(self.view, **params)
        self.assertEqual(report["target"]["ap_name"], "AP-VOC-1")
        self.assertEqual(len(report["findings"]), 1)
        for ext in ("csv", "html"):
            url = "/api/incidents/manual-investigation." + ext + "?" + urlencode(params)
            _, _, render = prepare_export(url, "operator", self.view, query_fields)
            content = render()[2]
            self.assertIn(b"AP-VOC-1", content)
            self.assertNotIn(b"WLC-2-ALIAS", content)

    def test_manual_investigation_and_exports_validate_controller_scope(self):
        from awqm.diagnostic_exports import prepare_export
        from awqm.operations_queries import query_fields
        params = dict(target_kind="radio", target_id=self.r1_token, start=self.now - 3600,
                      end=self.now + 1, controller="WLC-2")
        with self.assertRaises(ValueError):
            run_manual_investigation(self.view, **params)
        for ext in ("csv", "html"):
            path = "/api/incidents/manual-investigation." + ext + "?"
            with self.assertRaises(ValueError):
                prepare_export(path + urlencode(params), "operator", self.view, query_fields)
            _, _, render = prepare_export(path + urlencode(params | {"controller": "WLC-1"}),
                                          "operator", self.view, query_fields)
            content = render()[2]
            self.assertIn(b"WLC-1", content)
            self.assertNotIn(b"WLC-2", content)

    def test_manual_investigation_empty_window_and_expired_client(self):
        # Empty historical window
        rep_empty = run_manual_investigation(
            self.view,
            target_kind="wlc",
            target_id="WLC-1",
            start=self.now - 7200,
            end=self.now - 3600,
            resolution="raw",
            manual_available=False,
        )
        self.assertFalse(rep_empty["coverage"]["has_stored_history"])
        self.assertEqual(rep_empty["coverage"]["total_samples"], 0)
        self.assertEqual(rep_empty["findings"][0]["status"], "unmeasured")
        self.assertTrue(any("저장된 측정값이 없습니다" in m for m in rep_empty["missing_and_limits"]))

        # Expired / unknown temporary client token: never reconstructs historical client metrics
        rep_client = run_manual_investigation(
            self.view,
            target_kind="client",
            target_id="a" * 32,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            manual_available=False,
        )
        self.assertFalse(rep_client["target"]["resolved"])
        self.assertIsNone(rep_client["current_client_snapshot"])
        self.assertFalse(rep_client["historical_client_data_retained"])
        self.assertEqual(rep_client["findings"], [])
        self.assertTrue(any("복원할 수 없습니다" in m for m in rep_client["missing_and_limits"]))

    def test_manual_investigation_csv_and_html_formula_and_xss_safety(self):
        rep = run_manual_investigation(
            self.view,
            target_kind="radio",
            target_id=self.r2_token,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            manual_available=False,
        )
        csv_bytes = manual_investigation_csv(rep)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))
        csv_text = csv_bytes.decode("utf-8-sig")
        self.assertIn("'=cmd|AP-MISSING", csv_text)
        self.assertIn("formal_incident_created,false", csv_text)
        self.assertIn("extra_ssh_triggered,false", csv_text)
        self.assertIn("실제 이용 영향과 원인은 현장에서 확인해야 합니다", csv_text)

        html_text = manual_investigation_html(rep).decode("utf-8")
        self.assertIn("AWQM 시간대별 조회 보고서", html_text)
        self.assertIn("장애 기록을 만들거나 장비에 추가로 접속하지 않았습니다", html_text)
        self.assertIn("실제 이용 영향과 원인은 현장에서 확인해야 합니다", html_text)
        self.assertIn("자료 집계 간격", html_text)
        self.assertNotIn("해상도", html_text)
        self.assertNotIn("미검증(false)", html_text)
        self.assertIn("=cmd|AP-MISSING", html_text)
        self.assertIn("일부 지표 미측정", html_text)

    def test_precision_eligibility_respects_existing_attestation_and_queue_guardrails(self):
        # Unattested radio is denied precision reservation
        rep_unattested = run_manual_investigation(
            self.view,
            target_kind="radio",
            target_id=self.r1_token,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            manual_available=True,
        )
        self.assertFalse(rep_unattested["findings"][0]["precision"]["eligible"])
        self.assertEqual(rep_unattested["findings"][0]["precision"]["reason"], "current_attested_congestion_required")

        # Publish attested PERSISTENT congested Radio (utilization >= 75%)
        hot_radio = _radio(f"site:{self.mac1}:1", f"site:{self.mac1}", "AP-VOC-1", "WLC-1", "5GHz", 36, self.now, 88, 12, -88)
        self.store.save(hot_radio)
        self.view.publish(
            {"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1, "active_clients": 0},
            [(hot_radio.radio_id, self.now)],
            quality={
                hot_radio.radio_id: {
                    "observed_at": self.now,
                    "status": "PERSISTENT",
                    "score": 42,
                    "valid_until": self.now + 3600,
                }
            },
        )
        r_tok = self.view.token(hot_radio.radio_id)
        rep_ok = run_manual_investigation(
            self.view,
            target_kind="radio",
            target_id=r_tok,
            start=self.now - 3600,
            end=self.now + 60,
            resolution="raw",
            manual_available=True,
        )
        self.assertTrue(rep_ok["findings"][0]["precision"]["eligible"])
        self.assertEqual(rep_ok["findings"][0]["precision"]["reason"], "eligible")

        # Existing ManualReservations enforces idempotent request_id + approval expiry + ownership
        clock = lambda: self.now
        worker = Worker(clock)
        worker.client_approval = ClientApproval("tag", self.now - 100, self.now + 3600, False)
        worker.field_approval = Approval("WLC-1", "192.0.2.1", "model", "8.10.0.24", "key", self.now - 100, self.now + 3600, "tag")
        audit_q = AuditLog(self.root / "audit_q.db", clock)
        stop = threading.Event()
        broker = ManualReservations(self.view, {"WLC-1": worker}, audit_q, stop, clock)
        first = broker.reserve("op", broker.epoch, "request-0000000001", r_tok)
        self.assertEqual(first["status"], "queued")
        dup = broker.reserve("op", broker.epoch, "request-0000000001", r_tok)
        self.assertEqual(dup["receipt_id"], first["receipt_id"])
        self.assertEqual(len(worker.jobs.list(self.now)), 1)
        # Disabling manual_detail policy blocks new reservations immediately
        worker.manual_detail = False
        with self.assertRaises(ReservationRejected):
            broker.reserve("op", broker.epoch, "request-0000000002", r_tok)

    def test_service_https_and_desktop_operations_manual_investigation_and_audit(self):
        # 1) DesktopOperations path
        profiles = SimpleNamespace(
            root=self.root,
            list=lambda: [
                SimpleNamespace(id="WLC-1", host="192.0.2.11"),
                SimpleNamespace(id="WLC-2", host="192.0.2.12"),
            ],
        )
        monitor = SimpleNamespace(tray_metadata=lambda ids: [], state=lambda slot: None)
        devices = SimpleNamespace(
            profiles=profiles,
            monitor=monitor,
            lock=threading.RLock(),
            _registered_ids=("WLC-1", "WLC-2"),
            closed=False,
            handoff_pending=False,
            _ownership=lambda: "active",
            captures=SimpleNamespace(evidence_status=lambda *a, **kw: "missing"),
        )
        diagnostics = Mock(spec=["view", "status", "capture_evidence", "manual_jobs"])
        diagnostics.view.return_value = self.view
        diagnostics.status.return_value = {"mode": "diagnostic", "writable": True}
        diagnostics.manual_jobs.return_value = {"enabled": False, "epoch": None, "rows": [], "total": 0}
        ops = DesktopOperations(devices, diagnostics)

        qs = urlencode({
            "target_kind": "wlc",
            "target_id": "WLC-1",
            "start": str(self.now - 3600),
            "end": str(self.now + 60),
            "resolution": "raw",
        })
        st, data = ops.dispatch({"source": f"/api/incidents/manual-investigation?{qs}"})
        self.assertEqual(st, 200)
        self.assertEqual(data["source"], "desktop")
        self.assertFalse(data["formal_incident_created"])
        self.assertFalse(data["findings"][0]["precision"]["eligible"])
        self.assertEqual(data["findings"][0]["precision"]["reason"], "manual_detail_disabled")

        st_csv, payload_csv = ops.dispatch({"source": f"/api/incidents/manual-investigation.csv?{qs}"})
        self.assertEqual(st_csv, 200)
        self.assertIsInstance(payload_csv, tuple)
        self.assertEqual(payload_csv[1], "awqm-manual-investigation.csv")
        self.assertIn(b"AP-VOC-1", payload_csv[2])

        st_html, payload_html = ops.dispatch({"source": f"/api/incidents/manual-investigation.html?{qs}"})
        self.assertEqual(st_html, 200)
        self.assertEqual(payload_html[1], "awqm-manual-investigation.html")
        self.assertIn("AWQM 시간대별 조회 보고서".encode("utf-8"), payload_html[2])
        self.assertGreaterEqual(ops.audit_log().summary()["events"], 3)

        # 2) Service HTTPS path (direct GET + queued /api/report-jobs + 400/401/503 fail-closed)
        cert, key = certificate(self.root)
        svc_audit = AuditLog(self.root / "svc_audit.db")
        auth = Auth({"op": "operator", "admin": "admin"}, lambda u, pw: pw == "fixture", audit_sink=svc_audit.auth_event)
        cfg = WebConfig("127.0.0.1", "127.0.0.1:0", 0, (IPv4Network("127.0.0.1/32"),), "WLC-1", cert, key, {}, cert_expiry(cert, "127.0.0.1"))
        proxy = SimpleNamespace(**vars(cfg))
        handler = handler_for(self.view, auth, svc_audit, proxy, manual=None)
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
                sc = resp.getheader("Set-Cookie")
                conn.close()
                return resp.status, raw, sc

            # Unauthenticated rejected
            st, _, _ = req("GET", f"/api/incidents/manual-investigation?{qs}")
            self.assertEqual(st, 401)

            st, _, sc = req("POST", "/auth/login", urlencode({"username": "op", "password": "fixture"}).encode())
            self.assertEqual(st, 303)
            cookie = sc.split(";", 1)[0]

            # Extract CSRF from shell HTML
            st, shell_html, _ = req("GET", "/", cookie=cookie)
            self.assertEqual(st, 200)
            m = re.search(r'name="csrf" value="([^"]+)"', shell_html.decode("utf-8"))
            self.assertIsNotNone(m)
            csrf = m.group(1)

            # Valid manual investigation JSON
            st, raw, _ = req("GET", f"/api/incidents/manual-investigation?{qs}", cookie=cookie)
            self.assertEqual(st, 200)
            body = json.loads(raw)
            self.assertEqual(body["source"], "service")
            self.assertEqual(body["role"], "operator")
            self.assertEqual(body["coverage"]["total_samples"], 3)

            # Direct CSV & HTML downloads
            st, csv_raw, _ = req("GET", f"/api/incidents/manual-investigation.csv?{qs}", cookie=cookie)
            self.assertEqual(st, 200)
            self.assertIn(b"AP-VOC-1", csv_raw)

            st, html_raw, _ = req("GET", f"/api/incidents/manual-investigation.html?{qs}", cookie=cookie)
            self.assertEqual(st, 200)
            self.assertIn("AWQM 시간대별 조회 보고서".encode("utf-8"), html_raw)

            # Queued /api/report-jobs export
            st, job_raw, _ = req(
                "POST",
                "/api/report-jobs",
                urlencode({"csrf": csrf, "source": f"/api/incidents/manual-investigation.csv?{qs}"}).encode(),
                cookie=cookie,
            )
            self.assertEqual(st, 202)
            job_id = json.loads(job_raw)["id"]
            for _ in range(40):
                st, st_raw, _ = req("GET", f"/api/report-jobs/status?id={job_id}", cookie=cookie)
                self.assertEqual(st, 200)
                if json.loads(st_raw)["state"] == "ready":
                    break
                threading.Event().wait(0.05)
            st, dl_raw, _ = req("GET", f"/api/report-jobs/download?id={job_id}", cookie=cookie)
            self.assertEqual(st, 200)
            self.assertIn(b"AP-VOC-1", dl_raw)

            # Invalid window (> 7d for raw) & invalid target rejected with 400
            bad_qs = urlencode({
                "target_kind": "wlc",
                "target_id": "WLC-1",
                "start": str(self.now - 8 * 86400),
                "end": str(self.now),
                "resolution": "raw",
            })
            st, _, _ = req("GET", f"/api/incidents/manual-investigation?{bad_qs}", cookie=cookie)
            self.assertEqual(st, 400)

            bad_id = urlencode({
                "target_kind": "radio",
                "target_id": "not-32-hex",
                "start": str(self.now - 3600),
                "end": str(self.now),
                "resolution": "raw",
            })
            st, _, _ = req("GET", f"/api/incidents/manual-investigation?{bad_id}", cookie=cookie)
            self.assertEqual(st, 400)

            # Verify audit events recorded in SQLite
            conn = sqlite3.connect(svc_audit.path)
            try:
                events = {row[0] for row in conn.execute("SELECT event FROM audit").fetchall()}
            finally:
                conn.close()
            self.assertTrue({"manual_investigation", "manual_investigation_csv", "manual_investigation_html"}.issubset(events))

            # Fail-closed when audit storage fails
            orig_record = svc_audit.record

            def fail_audit(*args, **kwargs):
                raise sqlite3.OperationalError("audit disk full")

            svc_audit.record = fail_audit
            try:
                st, _, _ = req("GET", f"/api/incidents/manual-investigation?{qs}", cookie=cookie)
                self.assertEqual(st, 503)
                st, _, _ = req("GET", f"/api/incidents/manual-investigation.csv?{qs}", cookie=cookie)
                self.assertEqual(st, 503)
            finally:
                svc_audit.record = orig_record
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
