"""Desktop WLC time lookup against synthetic retained measurements, with no collector."""
import csv
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from awqm.diagnostic_exports import ExportDenied, prepare_export
from awqm.manual_investigation import InvestigationChanged
from awqm.model import Radio
from awqm.rf_quality_policy import RFQualityPolicy
from awqm.operations_queries import query_fields, read_query
from test_incident_workspace import synthetic_inventory


class InvestigationBatches(unittest.TestCase):
    path = "/api/incidents/manual-investigation"
    now = 1735788840

    def inventory(self, count):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.view = synthetic_inventory(root, self.now, count)
        self.addCleanup(self.view.store.close)
        self.query = dict(target_kind="wlc", target_id="WLC-1", controller="WLC-1",
                          start=self.now-900, end=self.now+1, report_at=self.now-30)
        self.context = {"registered_controllers": ("WLC-1", "WLC-2")}

    def read(self, *, owner="test", role="operator", **params):
        return read_query(urlsplit(self.path+"?"+urlencode(self.query | params)),
                          self.view, lambda *args: None, source="desktop", investigation_owner=owner,
                          ap_rf_list_reference=lambda: (RFQualityPolicy(updated_at=self.now-3600), "saved"),
                          role=role, rf_context=self.context, manual_available=False)

    def export(self, snapshot, fmt="csv", *, owner="test", role="operator", **params):
        path = self.path + "." + fmt + "?" + urlencode(self.query | dict(snapshot=snapshot) | params)
        _, _, render = prepare_export(path, role, self.view, query_fields, host_source="desktop",
                                      investigation_owner=owner, rf_context=self.context, manual_available=False)
        return render()[2].decode("utf-8-sig")

    def test_reordering_and_retries_preserve_final_radio_and_frozen_exports(self):
        for n in (50, 51, 101, 2000):
            with self.subTest(radios=n):
                self.inventory(n)
                v = self.view
                ids = [row["id"] for row in v.rows]
                last = ids[-1]
                ap = v.ap_index[last]
                name = v.rows[-1]["ap_name"]
                # The final, retained Radio has both a risk and a missing metric.
                for slot, at, usage in (("WLC-1", self.now-30, 98), ("WLC-2", self.now-31, 99)):
                    v.store.save(Radio(v.index[last], ap, name, slot, "5GHz", 44, at, usage, None, -94, 0,
                                       source="aos8-cli-unvalidated"))
                findings = []
                with patch.object(v, "incident_list", wraps=v.incident_list) as incidents:
                    status, result = self.read(batch=1)
                    self.assertEqual(status, 200)
                    token = result["batch"]["snapshot"]
                    self.assertEqual(result["batch"]["total"], (n+49)//50)
                    findings.extend(result["findings"])
                    self.assertEqual(len(findings), 50)
                    self.assertEqual(result["batch"]["complete"], n == 50)
                    if n > 50:
                        with self.assertRaises(InvestigationChanged):
                            self.export(token)
                        # A fresh publication moves the last Radio to the very front.
                        v.rows = [dict(row, observed_at=self.now if row["id"] == last else self.now-5)
                                  for row in reversed(v.rows)]
                    for i in range(2, (n+49)//50 + 1):
                        status, result = self.read(batch=i, snapshot=token)
                        self.assertEqual(status, 200)
                        self.assertEqual(result["batch"]["index"], i)
                        self.assertEqual(result["batch"]["snapshot"], token)
                        self.assertLessEqual(len(result["findings"]), 50)
                        findings.extend(result["findings"])
                        self.assertEqual(result["coverage"]["radios_analyzed"], len(findings))
                    self.assertEqual(incidents.call_count, 1)
                self.assertEqual([row["radio_id"] for row in findings], ids)
                self.assertTrue(result["batch"]["complete"])
                self.assertEqual(result["coverage"]["radios_with_history"], n)
                self.assertEqual(result["coverage"]["total_samples"], n+1)
                self.assertFalse(result["extra_ssh_triggered"] or result["formal_incident_created"])
                self.assertEqual([r["radio_id"] for r in findings if r["status"] == "danger"], [last])
                self.assertEqual(findings[-1]["physical_ap_id"], v.token("obs-ap\0"+ap))
                self.assertEqual(findings[-1]["incomplete_samples"], 1)
                self.assertEqual(findings[-1]["report_samples"][0]["clients"], 0)
                self.assertEqual(findings[-1]["report_samples"][0]["offset"], "at")
                self.assertNotIn(ap, json.dumps(result))
                # Export and retry must use the displayed data, not a new history read.
                with patch.object(v, "history", side_effect=AssertionError("unexpected read")):
                    self.assertEqual(self.read(batch=result["batch"]["index"], snapshot=token)[1], result)
                    csv_text, html = self.export(token), self.export(token, "html")
                rows = list(csv.reader(io.StringIO(csv_text)))
                self.assertEqual(sum(len(row) == 16 and row[0].startswith("TEST-AP-") for row in rows), n)
                self.assertIn(["summary", "radios_analyzed", f"{n} / {n}"], rows)
                for body in (csv_text, html):
                    self.assertIn(name, body)
                    self.assertIn("위험 기준 도달 · 일부 지표 미측정", body)
                    self.assertIn("발생 시각", body)
                    for private in ("WLC-2", token, ap, last):
                        self.assertNotIn(private, body)

    def test_failed_middle_batch_not_counted_retriable_and_distinct_from_no_history(self):
        self.inventory(101)
        self.query.update(end=self.now-10)
        _, first = self.read(batch=1)
        token = first["batch"]["snapshot"]
        self.assertEqual(first["coverage"]["radios_with_history"], 0)
        self.assertEqual(first["coverage"]["radios_analyzed"], 50)
        self.assertEqual(first["findings"][0]["status"], "unmeasured")
        with patch.object(self.view, "history", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaises(sqlite3.OperationalError):
                self.read(batch=2, snapshot=token)
        _, last = self.read(batch=3, snapshot=token)
        self.assertFalse(last["batch"]["complete"])
        self.assertEqual(last["coverage"]["radios_analyzed"], 51)
        with self.assertRaises(InvestigationChanged):
            self.export(token)
        _, done = self.read(batch=2, snapshot=token)
        self.assertTrue(done["batch"]["complete"])
        self.assertEqual(done["coverage"]["radios_analyzed"], 101)
        self.assertEqual(done["coverage"]["radios_with_history"], 0)
        self.assertIn("저장된 측정값 없음", self.export(token))

    def test_changed_scope_role_target_or_session_cannot_continue_or_export(self):
        self.inventory(51)
        _, first = self.read(batch=1)
        token = first["batch"]["snapshot"]
        self.assertEqual(self.read(batch=1, role="guest")[0], 403)
        with self.assertRaises(ExportDenied):
            self.export(token, role="guest")
        for change in (dict(owner="other"), dict(role="admin"), dict(end=self.now),
                       dict(report_at=self.now-25), dict(service_scope="all"),
                       dict(target_id="WLC-2", controller="WLC-2"), dict(cluster_group="unknown")):
            self.assertEqual(self.read(batch=2, snapshot=token, **change)[0], 409)
            with self.assertRaises(InvestigationChanged):
                self.export(token, **change)
        for bad in (dict(batch=0), dict(batch=2), dict(batch=1, target_kind="radio"),
                    dict(snapshot=token), dict(batch=3, snapshot=token), dict(batch=2, snapshot=""),
                    dict(batch=1, report_at=self.query["end"])):
            with self.assertRaises(ValueError):
                self.read(**bad)
        self.assertTrue(self.read(batch=2, snapshot=token)[1]["batch"]["complete"])
        self.context["device_roles"] = {"WLC-1": "mm"}
        self.assertEqual(self.read(batch=2, snapshot=token)[0], 409)
        with self.assertRaises(InvestigationChanged):
            self.export(token)
        self.context.clear()
        self.view.rows[-1]["controller"] = "WLC-2"
        self.assertEqual(self.read(batch=2, snapshot=token)[0], 409)
        with self.assertRaises(InvestigationChanged):
            self.export(token)
        self.view.rows[-1]["controller"] = "WLC-1"
        with patch("awqm.manual_investigation.monotonic", return_value=float("inf")):
            self.assertEqual(self.read(batch=2, snapshot=token)[0], 409)
            with self.assertRaises(InvestigationChanged):
                self.export(token)

    def test_verified_ap_only_and_independent_rf_record_limit(self):
        self.inventory(51)
        v = self.view
        v.rows[0]["ap_name"] = v.rows[1]["ap_name"]
        v.ap_index.pop(v.rows[0]["id"])
        rid = v.index[v.rows[1]["id"]]
        with v.incidents.transaction() as db:
            for i in range(52):
                db.execute("INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    f"{i:032x}", rid, str(i), "old-name", "WLC-1", "5GHz",
                    self.now-90, self.now-i-5, self.now-89, None, "PERSISTENT", 1, "{}"))
        _, first = self.read(batch=1)
        token = first["batch"]["snapshot"]
        _, result = self.read(batch=2, snapshot=token)
        self.assertEqual(result["coverage"]["related_incidents_total"], 52)
        self.assertTrue(result["coverage"]["related_incidents_truncated"])
        self.assertEqual(len(first["related_incidents"]), 50)
        self.assertEqual(first["related_incidents"], result["related_incidents"])
        self.assertIn("52건 중 50건", self.export(token, "html"))
        ids = {r["radio_id"]:r["physical_ap_id"] for r in first["findings"]}
        self.assertIsNone(ids[v.rows[0]["id"]])
        self.assertIsNotNone(ids[v.rows[1]["id"]])
        v.incidents = None
        _, empty = self.read(batch=1, controller="WLC-2", target_id="WLC-2")
        self.assertEqual(empty["coverage"]["radios_in_scope"], 0)
        self.assertTrue(empty["batch"]["complete"])
        self.assertIsNone(empty["coverage"]["related_incidents_total"])
        self.assertIn("집계 확인 불가", self.export(empty["batch"]["snapshot"], target_id="WLC-2", controller="WLC-2"))

    def test_membership_change_and_unverified_period_are_not_empty_measurements(self):
        self.inventory(51)
        self.query["management_area"] = "ma-A"
        self.context.update(management_areas={"WLC-1": "ma-A"},
                            management_area_windows=lambda *args: ())
        _, first = self.read(batch=1)
        token = first["batch"]["snapshot"]
        self.assertEqual(first["coverage"]["history_basis"], "membership_unconfirmed")
        self.assertEqual(first["coverage"]["total_samples"], 0)
        self.assertIsNone(first["coverage"]["related_incidents_total"])
        self.context["management_area_windows"] = lambda *args: (("WLC-1", self.now-100, self.now+1),)
        self.assertEqual(self.read(batch=2, snapshot=token)[0], 409)
        _, current = self.read(batch=1)
        self.assertEqual(current["coverage"]["history_basis"], "confirmed_intervals")
        self.assertEqual(current["coverage"]["total_samples"], 50)

    def test_all_wlcs_share_one_frozen_scan_with_independent_counts_and_exports(self):
        self.inventory(51)
        self.query.pop("controller")
        self.query.update(all_wlcs="1", service_scope="all")
        slots = [f"WLC-{i}" for i in range(1, 8)]
        self.context.update(registered_controllers=slots, device_roles={"WLC-7": "mm"})
        _, first = self.read(batch=1)
        token = first["batch"]["snapshot"]
        self.assertEqual(first["batch"]["controllers"], slots[:-1])
        self.assertEqual(len(first["findings"]), 50)
        self.assertEqual(self.read(batch=1, snapshot=token, target_id=slots[-1])[0], 409)
        for slot in slots[1:-1]:
            status, empty = self.read(batch=1, target_id=slot, snapshot=token)
            self.assertEqual(status, 200)
            self.assertEqual(empty["target"]["id"], slot)
            self.assertEqual(empty["coverage"]["radios_in_scope"], 0)
            self.assertEqual(empty["findings"], [])
        with self.assertRaises(InvestigationChanged):
            self.export(token, target_id=slots[1])
        _, last = self.read(batch=2, snapshot=token)
        self.assertEqual(last["coverage"]["radios_analyzed"], 51)
        self.assertEqual(len(self.view.investigation_snapshots), 1)
        self.assertIn("TEST-AP-0051", self.export(token))
        self.assertNotIn("TEST-AP-0051", self.export(token, target_id=slots[1]))
        self.assertEqual(self.read(batch=1, snapshot=token, owner="other")[0], 409)
        self.assertEqual(self.read(batch=1, snapshot=token, role="admin")[0], 409)
        self.assertEqual(self.read(batch=1, snapshot=token, start=self.now-500)[0], 409)
        self.assertEqual(self.read(batch=1, snapshot=token, target_id=slots[1])[1]["findings"], [])
        self.context["registered_controllers"] = slots[:-2]
        self.assertEqual(self.read(batch=2, snapshot=token)[0], 409)
        with self.assertRaises(InvestigationChanged):
            self.export(token)

    def test_all_wlcs_rejects_incompatible_scopes_and_wrong_tokens(self):
        self.inventory(1)
        with self.assertRaises(ValueError):
            self.read(batch=1, all_wlcs="1")  # A controller is already pinned.
        self.query.pop("controller")
        for params in (dict(all_wlcs="1"), dict(batch=1, all_wlcs="2"),
                       dict(batch=1, all_wlcs="1", target_kind="ap")):
            with self.assertRaises(ValueError):
                self.read(**params)
        _, one = self.read(batch=1)
        _, group = self.read(batch=1, all_wlcs="1")
        self.assertEqual(self.read(batch=1, snapshot=one["batch"]["snapshot"], all_wlcs="1")[0], 409)
        self.assertEqual(self.read(batch=1, snapshot=group["batch"]["snapshot"])[0], 409)
        with patch("awqm.manual_investigation.monotonic", return_value=float("inf")):
            self.assertEqual(self.read(batch=1, snapshot=group["batch"]["snapshot"], all_wlcs="1")[0], 409)

    def test_existing_unbatched_routes_and_retention_boundaries(self):
        self.inventory(51)
        _, legacy = self.read()
        self.assertNotIn("batch", legacy)
        self.assertEqual(legacy["coverage"]["radios_analyzed"], 50)
        self.assertTrue(legacy["coverage"]["radios_truncated"])
        item = legacy["findings"][0]
        for kind, ident in (("radio", item["radio_id"]), ("ap", item["physical_ap_id"])):
            params = dict(target_kind=kind, target_id=ident)
            _, one = self.read(**params)
            self.assertEqual(one["findings"][0]["report_samples"], item["report_samples"])
            for fmt in ("csv", "html"):
                path = self.path + "." + fmt + "?" + urlencode(self.query | params)
                _, _, render = prepare_export(path, "operator", self.view, query_fields, host_source="desktop")
                self.assertIn("발생 후", render()[2].decode("utf-8-sig"))
        del self.query["report_at"]
        for interval, days in (("raw", 7), ("5m", 30), ("1h", 365)):
            start = self.query["end"] - days * 86400
            with self.assertRaises(ValueError):
                self.read(batch=1, resolution=interval, start=start-1)
            _, first = self.read(batch=1, resolution=interval, start=start)
            self.assertEqual(first["window"]["max_retention_days"], days)
            self.assertEqual(first["coverage"]["complete_days_only"], interval != "raw")
