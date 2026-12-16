"""REQ-11/15: independent synthetic membership, physical identity and Down expectations."""
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit
from zipfile import ZipFile
from io import BytesIO

from awqm.aos8 import ControllerSnapshot
from awqm.ap_stability import APDownDuration
from awqm.incidents import Incidents
from awqm.quality_ledger import QualityLedger
from awqm.diagnostic_exports import prepare_export, ExportDenied
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from xml.etree import ElementTree
from awqm.operations_queries import query_fields, read_query
from awqm.operations_overview import summarize
from awqm.rf_store import RFStore
from awqm.storage import Store
from test_ap_inventory_changes import evidence
from test_rf_cluster_analysis import A, B
import test_rf_store


class ObservationScopeTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        store = Store(Path(root.name) / "data", mode="diagnostic")
        self.addCleanup(store.close)
        self.now = 5000
        self.slots = A + B + ("Solo", "Manager", "Unknown")
        self.view = DiagnosticView(store, lambda: self.now, selected_controllers=self.slots)
        self.ctx = {
            "registered_controllers": self.slots, "device_roles": {"Manager": "mm"},
            "display_groups": {s: {"id": s[0], "type": "cluster", "name": "same"} for s in A+B},
        }
        self.rf = RFStore(store)
        test_rf_store.StoreRFTests()._session(self.rf, self.now - 10)
        self.observed = {r["member_slots"][0][0]: r["group"] for r in self.rf.group_details()}
        def sample(number, slot, at, name):
            ap = "site:02:00:00:00:00:%02d" % number
            return Radio(ap+":0", ap, name, slot, "5GHz", 44, at, 40, 8, -91,
                         source="aos8-cli-unvalidated")
        self.rows = [sample(i, s, self.now, "same" if s in ("A1","B1") else "AP-"+s)
                     for i, s in enumerate(self.slots, 1)]
        store.save(sample(1, "B1", self.now-60, "past-outside"))
        store.save(sample(1, "A1", self.now-30, "before-proof"))
        store.save_batch(self.rows)
        self.view.publish({"mapped_radios":9, "coherent_controllers":9, "cluster": {"nodes": [
            {"controller": s, "observed_at": self.now,
             "membership_affiliation": "standalone" if s == "Solo" else "awaiting" if s == "Unknown" else "confirmed"}
            for s in self.slots]}}, [(r.radio_id, self.now) for r in self.rows])
        self.cache = {
            "slots": {slot: {} for slot in self.slots},
            "bss_rows": [{"controller":s, "ap_name":"same", "ssid":"SSID-"+s, "bssid":"BSS-"+s,
                          "band":"5GHz", "bss_clients":1, "assoc_clients":1} for s in self.slots],
        }

    def read(self, path, source="desktop", status=200):
        code, result = read_query(urlsplit(path), self.view, lambda *_: None, source=source,
                                  desktop_cache=self.cache, rf_context=self.ctx,
                                  overview=lambda view, filters: summarize(view, filters, source=source))
        self.assertEqual(code, status, result)
        return result

    def test_4_plus_2_inventory_scoped_before_identity_totals_and_paging(self):
        for source in ("desktop", "service"):
            for endpoint in ("/api/observations/aps?", "/api/radios?q=&"):
                data = [self.read(endpoint+"cluster_group=A&size=2&page="+str(page), source)
                        for page in (1,2,3)]
                self.assertEqual([page["total"] for page in data], [4, 4, 4])
                self.assertEqual({r["controller"] for p in data for r in p["rows"]}, set(A))
                self.assertEqual(data[0]["registered_controllers"], list(A))
                self.assertEqual(self.read(endpoint+"cluster_group=A&controller=A3&page=1", source)["total"], 1)
            a = self.read("/api/observations/aps?cluster_group=A&q=same", source)
            self.assertEqual(a["total"], 1)
            ident = a["rows"][0]["id"]
            detail = self.read("/api/observations/ap?cluster_group=A&id="+ident, source)
            self.assertEqual(detail["controllers"], ["A1"])
            self.read("/api/observations/ap?cluster_group=B&id="+ident, source, 404)
            ssids = self.read("/api/observations/ssids?cluster_group=A", source)
            if source == "desktop":
                self.assertEqual(ssids["bssid_total"], 4)
                self.assertNotIn("SSID-B1", str(ssids))
            else:
                self.assertFalse(ssids["available"])
        self.assertEqual(self.read("/api/observations/aps")["total"], len(self.slots))
        overview = self.read("/api/operations/overview?cluster_group=A&service_scope=all")
        self.assertEqual({r["id"] for r in overview["controllers"]}, set(A))
        self.assertEqual(overview["kpis"]["aps"], 4)
        self.assertEqual(len(self.view.rows), len(self.slots))

    def test_standalone_mm_unknown_expired_and_wrong_group_never_widen(self):
        path = "/api/observations/aps?"
        all_data = self.read(path+"service_scope=all")
        self.assertNotIn("Manager", all_data["registered_controllers"])
        self.assertEqual(all_data["observation_scope"]["unconfirmed_count"], 1)
        self.assertEqual(self.read(path+"service_scope=standalone")["registered_controllers"], ["Solo"])
        for q in ("cluster_group=A&controller=B1", "cluster_group=unknown", "service_scope=standalone&cluster_group=A",
                  "cluster_group=A&rf_group="+self.observed["B"], "cluster_group=", "rf_group=A"):
            invalid = self.read(path+q)
            self.assertEqual(invalid["rows"], [])
            self.assertTrue(invalid["observation_scope"]["problem"])
        self.assertEqual(self.read(path+"rf_group="+self.observed["B"])["total"], 2)
        self.now += 3600
        for q in ("service_scope=standalone", "rf_group="+self.observed["A"]):
            self.assertFalse(self.read(path+q)["available"])
        for q in ("cluster_group=A&cluster_group=B", "service_scope=wrong", "allowed_slots=A1"):
            with self.assertRaises(ValueError):
                self.read(path+q)

    def test_owner_at_sample_time_and_export_formats(self):
        token = self.view.token(self.rows[0].radio_id)
        query = "?id="+token+"&start=4000&end=5001&cluster_group=A"
        data = self.read("/api/history"+query)
        self.assertEqual([r["ap_name"] for r in data["rows"]], ["same"])
        self.assertEqual(self.read("/api/history"+query.replace("=A","=B"))["count"], 0)
        def render(path):
            return prepare_export(path, "operator", self.view, query_fields, rf_context=self.ctx)[2]()[2]
        for fmt in ("csv", "html"):
            output = render("/api/history."+fmt+query)
            self.assertIn(b"same", output)
            self.assertNotIn(b"outside",output)
            self.assertNotIn(b"before-proof",output)
        group = self.observed["A"]
        for fmt in ("html", "xlsx", "csv"):
            path = "/api/rf/export."+fmt+"?group="+group+"&cluster_group=A&scope=all&controller=A3"
            output = render(path)
            if fmt == "xlsx":
                with ZipFile(BytesIO(output)) as z:
                    output = " ".join(t for n in z.namelist() if n.startswith("xl/worksheets/")
                                      for t in ElementTree.fromstring(z.read(n)).itertext()).encode()
            self.assertIn(b"A3", output)
            self.assertNotIn(b"B2",output)
            with self.assertRaises((ValueError, ExportDenied)):
                render(path.replace("cluster_group=A","cluster_group=B"))
        del self.ctx["display_groups"]["A4"]
        self.assertEqual(self.read("/api/history"+query)["history_basis"], "membership_unconfirmed")

    def test_incident_membership_window_and_detail_filter(self):
        ledger = QualityLedger(self.view.store)
        self.view.incidents = Incidents(self.view.store, clock=self.view.clock)
        ids = {}
        for i, (slot, at) in enumerate((("A1",4999), ("B1",4999), ("A2",4900)), 1):
            ap = f"site:02:00:00:00:01:{i:02x}"
            r = Radio(ap+":0", ap, "same", slot, "5GHz", 44, at, 90, 5, -94,
                      source="aos8-cli-unvalidated")
            self.view.store.save(r)
            snap = ControllerSnapshot(slot, at, [], [], [], field_tag="grant", field_until=6000,
                                      field_connection="fixture")
            ids[slot] = ledger.evaluate([r], [snap], at, {r.radio_id: at})[r.radio_id]["incident_id"]
        for path in ("/api/incidents?start=4000&end=5001", "/api/incidents/as-of?at=5000"):
            data = self.read(path+"&cluster_group=A&size=1&page=1&status=all")
            self.assertEqual(data["total"], 1)
            self.assertEqual(data["rows"][0]["incident_id"], ids["A1"])
        for owner in ("B1", "A2"):
            with self.assertRaises(ValueError):
                self.read("/api/incident?cluster_group=A&id="+ids[owner])
        self.assertEqual(self.read("/api/incident?cluster_group=A&id="+ids["A1"])["controller"], "A1")

    def test_physical_down_counts_before_pagination_and_unavailability(self):
        rows = [{"mac":"02:00:00:00:00:%02d"%i, "name":"item-%02d"%i, "status":"Down", "model":"AP-535"}
                for i in range(1,13)]
        monitor = APDownDuration()
        for stamp in (0,1,1800,3600):
            cohort = rows[:10 if stamp == 0 else 11 if stamp < 3600 else 12]
            monitor.accept(cohort, evidence(len(cohort)), stamp)
        second = APDownDuration()
        second.accept([rows[0]],evidence(1),3600)
        def publication(slot):
            source = {"A1": monitor, "A2": second}.get(slot)
            if source is None:
                return (), self.now
            value = source.identified_publication(3600, self.now)
            return None if value is None else (value[0],value[2])
        self.cache["down_inventory"] = publication
        query = "/api/observations/aps?cluster_group=A&down=current&size=10&page=2"
        all_rows = self.read(query)
        self.assertEqual((all_rows["total"], all_rows["report_count"]), (12, 13))
        self.assertEqual([r["elapsed_seconds"] for r in all_rows["rows"]],[3599,0])
        self.assertNotIn("02:00",json.dumps(all_rows))
        hourly = self.read(query.replace("current","hour"))
        self.assertEqual((hourly["total"], hourly["report_count"]), (10,10))
        self.assertEqual(self.read(query+"&q=item-01")["report_count"],2)
        self.assertEqual(self.read(query+"&q=item-01,item-02")["total"],2)
        self.assertEqual(self.read(query+"&q=0200.0000.0001")["report_count"],2)
        self.assertEqual(self.read(query+"&controller=A2")["total"],1)
        self.assertEqual(self.read(query,"service")["status"],"unsupported")
        second.reset()
        self.assertEqual(self.read(query)["status"],"partial")
        self.assertIsNone(self.read(query+"&controller=A2")["total"])
        monitor.accept([dict(rows[0],status="Up")],evidence(1),3601)
        self.assertEqual(monitor.identified_publication(3601,self.now)[0], ())
        self.assertIsNone(monitor.identified_publication(5402,self.now))
