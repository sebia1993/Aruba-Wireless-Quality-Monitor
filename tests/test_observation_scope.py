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
from awqm.observation_scope import bind_scope
from awqm.operations_queries import ap_pin_view, query_fields, read_query, scoped_interests
from awqm.user_interests import InterestRejected
from awqm.operations_overview import summarize
from awqm.rf_store import RFStore
from awqm.storage import Store
from awqm.v15_api import V15Services, read_raw_samples_from_store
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

    def test_hourly_and_area_grids_use_confirmed_membership_before_paging(self):
        svc = V15Services(self.view.store.root.parent, self.view.store.root, clock=lambda: self.now)
        self.addCleanup(svc.close)

        def read(path):
            return svc.read_rf(urlsplit("/api/v15/"+path), self.view, self.ctx)

        records = [dict(physical_ap_id=r.ap_id, radio_id=r.radio_id, ap_name=r.ap_name,
                        band=r.band, observed_at=self.now, owner_wlc_id=r.controller,
                        utilization=40, interference=8, noise=-91, clients=3) for r in self.rows]
        svc.hourly_rf.ingest_samples(records, now=self.now)
        for path in ("hourly-rf", "area-heatmap", "ap-heatmap"):
            with self.assertRaises(ValueError):
                read(path+"?cluster_group=B&cluster_group=A")
            self.assertFalse(read(path+"?cluster_group=A&controller=B1")["available"])
            self.assertEqual(read(path+"?cluster_group=A&day_start=-86400")["reason"], "membership_unconfirmed")
            self.assertEqual(read(path+"?service_scope=standalone")["reason"], "membership_unconfirmed")
        self.assertEqual(read("hourly-rf?cluster_group=A")["hours"][10]["zone"]["N"], 4)
        self.assertEqual(read("area-heatmap?cluster_group=B")["areas"][0]["hours"][10]["zone"]["N"], 2)
        pages = [read("ap-heatmap?cluster_group=A&size=2&page="+str(page)) for page in (1, 2)]
        self.assertEqual([p["total_aps"] for p in pages], [4, 4])
        self.assertEqual({ap["owner_wlc_id"] for p in pages for ap in p["aps"]}, set(A))
        self.assertEqual(read("ap-heatmap?cluster_group=A&controller=A1")["total_aps"], 1)

        # Same AP/radio moved in one hour. Neither a mixed bucket nor an
        # observation predating membership is attributable to the new owner.
        svc.hourly_rf.ingest_samples([
            {**records[0], "owner_wlc_id": "B1", "observed_at": self.now-1},
            {**records[1], "observed_at": self.now-60},
        ], now=self.now)
        self.assertEqual(read("ap-heatmap?cluster_group=A")["total_aps"], 2)
        self.assertEqual(read("ap-heatmap?cluster_group=B")["total_aps"], 2)
        prior = (("A1", 4800, 5100), ("A2", 4801, 5100), ("B1", 4800, 5100))
        buckets = svc.hourly_rf.query_5m_window(start_utc=4800, end_utc=5100, history_windows=prior)
        self.assertEqual([row["owner_wlc_id"] for row in buckets], ["B1"])
        self.assertEqual(buckets[0]["physical_ap_id"], self.rows[4].ap_id)

    def test_comparison_and_files_apply_membership_to_raw_and_fallback(self):
        svc = V15Services(self.view.store.root.parent, self.view.store.root, clock=lambda: self.now)
        self.addCleanup(svc.close)

        def query(kind="", filters="", idx=0):
            path = "/api/v15/comparison"+kind+"?cluster_group=A&scope=ap&physical_ap_id="
            return svc.read_rf(urlsplit(path+self.rows[idx].ap_id+"&"+filters), self.view, self.ctx)

        first = read_raw_samples_from_store(
            self.view.store.root, start_utc=4900, end_utc=5001, limit=1,
            history_windows=(("A1", 4990, 5001),))
        self.assertEqual([(r["owner_wlc_id"], r["observed_at"]) for r in first], [("A1", 5000)])
        data = query(filters="t_utc=5000")
        self.assertEqual(data["metrics"]["utilization"]["before"]["valid_count"], 0)
        self.assertEqual(data["metrics"]["utilization"]["after"]["valid_count"], 1)
        self.assertEqual(data["nearest_sample"]["owner_wlc_id"], "A1")
        self.assertIsNone(query(filters="t_utc=5000", idx=4)["nearest_sample"])
        self.assertEqual(query(filters="t_utc=3000")["reason"], "membership_unconfirmed")
        for kind in ("/export.xlsx", "/export.html"):
            with self.assertRaises(ValueError):
                query(kind, "controller=B1&t_utc=5000")
            with self.assertRaises(ValueError):
                query(kind, "t_utc=3000")
            _, _, content = query(kind, "t_utc=5000")
            if kind.endswith("xlsx"):
                with ZipFile(BytesIO(content)) as book:
                    content = b"".join(book.read(n) for n in book.namelist() if n.endswith(".xml"))
            self.assertIn(b"0/10", content)
            self.assertNotIn(b"past-outside", content)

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

    def test_alternating_registered_groups_keeps_each_requested_slice(self):
        """Read legitimate equal-sized groups without sharing a response cache."""
        # Restrict the visible registration to two members from each cluster.
        # Cluster proof remains the same; only the selectable cohort is reduced.
        self.ctx["registered_controllers"] = A[:2] + B
        for turn in range(200):
            group, expected = ("A", A[:2]) if turn % 2 == 0 else ("B", B)
            data = self.read(f"/api/observations/aps?cluster_group={group}&size=2")
            self.assertEqual(data["total"], 2)
            self.assertEqual({row["controller"] for row in data["rows"]}, set(expected))

    def test_batch_pin_rechecks_membership_and_does_not_fall_back_to_all(self):
        anchors = {r["controller"]:r["id"] for r in self.view.rows}
        fields = {"service_scope":"all", "rf_group":self.observed["A"]}
        def pin(slot, **params):
            return ap_pin_view(self.view, self.ctx, anchors[slot], params)
        self.assertIs(pin("A1"), self.view)
        selected = pin("A1", **fields)
        self.assertEqual({r["controller"] for r in selected.rows}, set(A))
        self.assertIsNone(selected.physical_interest_target(anchors["B1"]))
        self.assertEqual(pin("A1", **fields, controller="A1").registered_controllers, ("A1",))
        for slot, params in (("B1",fields), ("A1",{**fields,"controller":"A2"}),
                             ("A1",{**fields,"controller":"B1"}), ("A1",{**fields,"rf_group":"missing"}),
                             ("B1",{"service_scope":"all","cluster_group":"A"})):
            with self.assertRaisesRegex(InterestRejected, "ap_scope_changed"):
                pin(slot, **params)
        for params in ({"rf_group":self.observed["A"]}, {**fields,"unknown":"B"}, {**fields,"controller":""}):
            with self.assertRaises(ValueError):
                pin("A1", **params)
        self.ctx["registered_controllers"] = B
        with self.assertRaisesRegex(InterestRejected, "ap_scope_changed"):
            pin("A1", **fields)

    def test_interests_keep_management_list_and_restrict_both_kinds_by_owner(self):
        all_rows = [{"kind": "aps", "id": slot, "controller": slot} for slot in self.slots]
        all_rows.append({"kind": "aps", "id": "past", "controller": None})
        all_rows.extend({"kind": "radios", "id": row["id"]} for row in self.view.rows)
        account = {"rows": all_rows, "limit": 20, "total": len(all_rows)}

        def read(query, load=lambda: account):
            return scoped_interests(urlsplit("/api/interests"+query), self.view, self.ctx, load)

        self.assertEqual(read(""), account)
        rows = read("?service_scope=all&cluster_group=A")["rows"]
        self.assertEqual(len(rows), 8)
        self.assertEqual({row["controller"] for row in rows}, set(A))
        self.assertEqual({row["kind"] for row in rows}, {"aps","radios"})
        self.assertEqual(read("?service_scope=all&cluster_group=A&controller=B1")["rows"], [])
        self.assertEqual(read("?service_scope=standalone")["total"], 2)
        self.ctx["management_areas"] = {"A1": "ma-one", "B1": "ma-one"}
        q = "?service_scope=all&management_area=ma-one&rf_group=" + self.observed["A"]
        self.assertEqual({r["controller"] for r in read(q)["rows"]}, {"A1"})
        self.assertEqual(read(q + "&controller=B1")["rows"], [])
        catalog = read("?service_scope=standalone&scope_only=1", lambda: self.fail("unexpected account read"))
        self.assertNotIn("rows", catalog)
        self.assertEqual(catalog["observation_scope"]["controllers"], ["Solo"])
        for query in ("?controller=A1", "?service_scope=all&service_scope=all",
                      "?service_scope=all&scope_only=", "?service_scope=all&unexpected=1"):
            with self.assertRaises(ValueError):
                read(query)
        self.ctx["management_areas"]={"A1":"ma-one","B1":"ma-other"}
        active = read("?service_scope=all&management_area=ma-one")
        self.assertEqual(active["observation_scope"]["controllers"], ["A1"])
        self.assertEqual({row["controller"] for row in active["rows"]}, {"A1"})
        self.assertEqual({row["kind"] for row in active["rows"]}, {"aps","radios"})
        for bad in ("management_area=ma-missing", "management_area=ma-one&controller=B1"):
            scoped=read("?service_scope=all&"+bad, lambda: self.fail("unverified scope read account"))
            self.assertEqual(scoped["rows"], [])
            self.assertTrue(scoped["observation_scope"]["problem"])
        self.now += 121
        self.assertEqual(read("?service_scope=standalone")["rows"], [])

    def test_observed_cluster_catalog_is_independent_of_manual_groups(self):
        self.ctx["display_groups"] = {}
        result = self.read("/api/observations/aps?service_scope=all")["observation_scope"]
        self.assertEqual(result["groups"], [])
        groups = result["observed_groups"]
        self.assertEqual({frozenset(g["controllers"]) for g in groups},
                         {frozenset(A), frozenset(B)})
        self.assertEqual(result["standalone_controllers"], ["Solo"])
        self.assertEqual(result["unconfirmed_controllers"], ["Unknown"])
        unknown = self.read("/api/observations/aps?service_scope=unconfirmed")
        self.assertEqual(unknown["registered_controllers"], ["Unknown"])
        self.assertEqual(self.read("/api/observations/aps?service_scope=unconfirmed&controller=A1")["rows"], [])
        self.now += 3600
        stale = self.read("/api/observations/aps?service_scope=all")["observation_scope"]
        self.assertEqual(stale["observed_groups"], [])
        self.assertEqual({g["id"] for g in stale["retained_groups"]}, set(self.observed.values()))
        expired = self.read("/api/observations/aps?rf_group="+self.observed["A"])
        self.assertFalse(expired["available"])
        self.assertEqual(expired["observation_scope"]["choices"], list(A))

    def test_cluster_review_is_one_scoped_cohort_before_status_and_paging(self):
        path = "/api/observations/aps?service_scope=all&review=review&clusters=1&size=3&sort=severity&page=1"
        data = self.read(path)
        groups = {r["id"]:r for r in data["cluster_summary"]}
        self.assertEqual(data["rows"], [])  # None of the eight APs has a review reason.
        self.assertEqual(data["review_summary"]["all"], 8)
        for key, members in (("rf:"+self.observed["A"], A), ("rf:"+self.observed["B"], B),
                             ("group:A", A), ("group:B", B), ("standalone", ("Solo",)),
                             ("unconfirmed", ("Unknown",))):
            row = groups[key]
            self.assertEqual(set(row["controllers"]), set(members))
            self.assertNotIn("Manager", row["controllers"])
            self.assertEqual((row["collected"], row["controller_count"]), (len(members), len(members)))
            self.assertEqual(row["unknown"], row["all"])  # No connection evidence.
            self.assertEqual(row["all"], len(members))
            self.assertEqual(row["normal"]+row["review"]+row["unknown"],row["all"])
        self.assertEqual(groups["group:A"]["kind"], "manual")
        self.assertEqual(groups["rf:"+self.observed["A"]]["kind"], "observed")
        for extra in ("&rf_group="+self.observed["A"], "&controller=A1", "&q=same"):
            with self.assertRaises(ValueError):
                self.read(path+extra)
        denied = read_query(urlsplit(path), self.view, lambda *_:None, role="viewer", rf_context=self.ctx)
        self.assertEqual(denied, (403, {"error":"access_denied"}))
        blocked = read_query(urlsplit(path+"&rf_group=unknown"), self.view, lambda *_:None,
                             role="viewer", rf_context=self.ctx)
        self.assertEqual(blocked, denied)
        self.now += 3600
        stale = self.read(path)["cluster_summary"]
        self.assertTrue(all(r["stale"] and not r["collected"] and not r["complete"]
                            for r in stale if r["kind"]=="observed"))

    def test_one_paused_wlc_preserves_cluster_coverage_and_verified_last_measurement(self):
        def get(path):
            status, data=read_query(urlsplit(path), self.view, lambda *_:None, source="desktop",
                incident_context={"paused_controllers":{"A1"}}, rf_context=self.ctx)
            self.assertEqual(status,200)
            return data
        data=get("/api/observations/aps?service_scope=all&review=review&clusters=1&size=3&sort=severity")
        groups={g["id"]:g for g in data["cluster_summary"]}
        first = groups["rf:"+self.observed["A"]]
        self.assertEqual((first["collected"],first["controller_count"],first["all"]), (3,4,4))
        self.assertEqual(groups["rf:"+self.observed["B"]]["collected"],2)
        scope="&rf_group="+self.observed["A"]
        selected=get("/api/observations/aps?review=all"+scope)
        self.assertEqual(selected["review_summary"]["all"],first["all"])
        paused=next(row for row in selected["rows"] if row["controller"]=="A1")
        self.assertEqual(paused["review"]["collection_state"], "paused")
        self.assertEqual(paused["review"]["last_measurement"]["observed_at"],self.now)
        detail=get("/api/observations/ap?id="+paused["id"]+scope)
        self.assertEqual(detail["review"]["last_measurement"],paused["review"]["last_measurement"])
        self.assertEqual(detail["review"]["status"], "unknown")
        self.assertIsNone(detail["operator_reading"]["total_clients"])

        # A receipt predating the WLC's verified membership must not be
        # presented as this cluster's previous reading.
        next(row for row in self.view.rows if row["controller"]=="A1")["observed_at"]=self.now-60
        detail=get("/api/observations/ap?id="+paused["id"]+scope)
        self.assertIsNone(detail["review"]["last_measurement"])

    def test_duplicate_name_uses_authorized_scope_before_status_and_page(self):
        path="/api/observations/aps?review=all&size=1&q=same&"
        all_rows=self.read(path+"service_scope=all")
        self.assertEqual(all_rows["total"],2)
        self.assertTrue(all_rows["rows"][0]["duplicate_name"])
        for group in self.observed.values():
            selected=self.read(path+"rf_group="+group)
            self.assertEqual(selected["total"],1)
            self.assertFalse(selected["rows"][0]["duplicate_name"])

    def test_observed_scope_uses_only_exact_cluster_client_aggregate(self):
        self.view.client_count_state = {
            "expected_controllers": len(A+B),
            "controllers": {slot: {"active_clients": 4, "snapshot": {
                "connected": True, "status": "success", "generation": 1,
                "last_success_generation": 1, "last_success_at": self.now,
            }} for slot in A+B},
            "cohort_controllers": A+B, "cohort_active_clients": 21,
            "cohort_observed_at": self.now, "cohort_newest_observed_at": self.now,
            "cluster_cohorts": ({"members": B, "observed_members": B, "active": 5, "conflicts": 1,
                                 "observed_at": self.now, "newest_at": self.now},),
        }
        path = "/api/radios?q=&page=1&service_scope=all&rf_group="
        west = self.read(path+self.observed["B"])["client_count"]
        self.assertEqual((west["mode"], west["full"]["active_clients"]), ("full", 5))
        self.assertEqual(west["full"]["conflicting_clients"], 1)
        self.assertNotIn("cluster_cohorts", west)
        east = self.read(path+self.observed["A"])["client_count"]
        self.assertIsNone(east["full"]["active_clients"])
        self.assertIsNone(east["full"]["conflicting_clients"])
        single = self.read(path+self.observed["B"]+"&controller=B1")["client_count"]
        self.assertEqual(single["scope"]["active_clients"], 4)

    def test_cluster_hang_routes_exclude_other_owners_and_pre_membership_incidents(self):
        from awqm.hang_web import read
        from awqm.hang_store import HangStore
        from test_hang_store import sample
        ledger = HangStore(self.view.store)
        owners = {"192.0.2.1": "A1", "192.0.2.5": "B1"}
        inside = ledger.record_observation(sample(at=self.now-5, owner_wlc_ip="192.0.2.5"))
        outside = ledger.record_observation(sample(run="a", at=self.now-4, owner_wlc_ip="192.0.2.1",
                                               ap_key="lab:02:00:00:00:00:12"))
        before = ledger.record_observation(sample(run="older", at=self.now-20, owner_wlc_ip="192.0.2.5",
                                              ap_key="lab:02:00:00:00:00:13"))
        query = "scope_rf_group="+self.observed["B"]
        def call(endpoint, extra=""):
            return read(urlsplit("/api/hang/"+endpoint+"?"+query+extra), self.view,
                        lambda _: None, owners=owners, scope_context=self.ctx)
        self.assertEqual(call("incidents")[0], 409)  # B2 owner mapping is required.
        owners["192.0.2.6"] = "B2"
        self.assertEqual([r["incident_id"] for r in call("incidents")[1]["rows"]], [inside])
        self.assertEqual(call("detail","&id="+inside)[1]["owner_label"],"B1")
        self.assertTrue(call("export","&id="+inside)[1]["masked"])
        for other in (outside,before):
            self.assertEqual(call("detail","&id="+other)[0],404)
            self.assertEqual(call("export","&id="+other)[0],404)
        self.assertEqual(call("incidents","&scope_controller=A1")[0],409)

    def test_observed_scope_limits_collection_diagnostics(self):
        path = "/api/observations/diagnostics?rf_group="+self.observed["B"]
        result = self.read(path)
        self.assertEqual({row["controller"] for row in result["controllers"]}, set(B))
        unavailable = self.read(path+"&controller=A1")
        self.assertEqual(unavailable["observation_scope"]["problem"], "controller_outside_scope")

    def test_observed_scope_filters_wlc_table_before_paging(self):
        path = "/api/observations/wlcs?rf_group="+self.observed["B"]
        result = self.read(path)
        self.assertEqual({r["id"] for r in result["rows"]}, set(B))
        self.assertEqual(self.read(path+"&controller=A1")["rows"], [])
        self.assertEqual([r["id"] for r in self.read(path+"&controller=B1")["rows"]], ["B1"])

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

    def test_incident_workspaces_receive_pre_filtered_view_and_group_proof(self):
        for route in ("/api/incidents/targets", "/api/incidents/cases"):
            path, view, scope = bind_scope(urlsplit(route+"?cluster_group=A&controller=A2"), self.view, self.ctx)
            self.assertEqual(path.query, "controller=A2")
            self.assertEqual(view.registered_controllers, ("A2",))
            self.assertEqual({s for s, _, _ in view.history_windows}, {"A2"})
            self.assertEqual(scope.slots, {"A2"})
            status, result = read_query(urlsplit(route+"?cluster_group=unknown"), self.view,
                                        lambda *_: None, role="viewer", rf_context=self.ctx)
            self.assertEqual(status, 403)
            self.assertNotIn("observation_scope", result)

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
        self.ctx["management_areas"] = {"A1": "ma-one", "A2": "ma-one", "B1": "ma-two"}
        url = "/api/incidents?start=4000&end=5001&management_area=ma-one&size=1&page=1&status=all"
        self.assertEqual(self.read(url)["total"], 0)
        self.ctx["management_area_windows"] = lambda *_: (("A1", 4990, 5001), ("A2", 4990, 5001))
        data = self.read(url)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["rows"][0]["incident_id"], ids["A1"])
        with self.assertRaises(ValueError):
            self.read("/api/incident?management_area=ma-one&id="+ids["B1"])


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

    def test_management_area_uses_own_namespace_and_never_converts_present_into_history(self):
        self.ctx["management_areas"] = {"A1": "ma-one", "A2": "ma-one", "B1": "ma-two"}
        path = lambda route, query: urlsplit(route + "?" + query)
        for route in ("/api/observations/aps", "/api/radios", "/api/observations/ssids",
                      "/api/observations/clients", "/api/operations/overview"):
            with self.subTest(route=route):
                stripped, view, scope = bind_scope(path(route, "management_area=ma-one"), self.view, self.ctx)
                self.assertEqual(stripped.query, "")
                self.assertEqual(scope.slots, {"A1", "A2"})
                self.assertEqual(scope.public()["management_area"], "ma-one")
        for query in ("management_area=ma-missing", "management_area=ma-one&controller=B1"):
            _, _, scope = bind_scope(path("/api/radios", query), self.view, self.ctx)
            self.assertFalse(scope.slots)
        _, view, scope = bind_scope(path("/api/incidents", "management_area=ma-one"), self.view, self.ctx)
        self.assertEqual(view.history_windows, ())
        self.assertEqual(view.history_basis, "membership_unconfirmed")
        self.ctx["management_area_windows"] = lambda *_: (
            ("A1", 4990, 5001), ("B1", 4990, 5001), ("A2", 4000, 5100))
        _, view, _ = bind_scope(path("/api/incidents", "management_area=ma-one"), self.view, self.ctx)
        self.assertEqual(view.history_windows, (("A1", 4990, 5001),))
        self.assertEqual(view.history_basis, "confirmed_intervals")

    def test_private_ap_usage_strips_selectors_and_enforces_cluster_mm_intersection(self):
        self.ctx["management_areas"] = {"A1":"ma-one","B1":"ma-one"}
        usage="/api/ap-client-usage"
        for selector in ("cluster_group=A", f"rf_group={self.observed['A']}"):
            with self.subTest(selector=selector):
                query=f"management_area=ma-one&{selector}&service_scope=all"
                path,_,scope=bind_scope(urlsplit(usage+"?"+query+"&id=ap&view=view"),self.view,self.ctx)
                self.assertEqual(path.query,"id=ap&view=view")
                self.assertEqual(scope.slots,{"A1"})
                path,_,scope=bind_scope(urlsplit(usage+"/start?"+query+"&controller=A2"),self.view,self.ctx)
                self.assertEqual(path.query,"")
                self.assertEqual(scope.problem,"controller_outside_scope")
                self.assertFalse(scope.slots)

    def test_management_and_observed_cluster_have_independent_current_and_history_proof(self):
        self.ctx["management_areas"] = {"A1": "ma-one", "A2": "ma-one",
                                         "B1": "ma-one", "Manager": "ma-one"}
        self.ctx["management_area_windows"] = lambda *_: (
            ("A1", 4900, 4995), ("A2", 4997, 5001), ("B1", 4900, 5001))
        group = self.observed["A"]
        query = f"management_area=ma-one&rf_group={group}"
        _, scoped, scope = bind_scope(urlsplit("/api/incidents?" + query), self.view, self.ctx)
        self.assertEqual(scope.slots, {"A1", "A2"})
        self.assertEqual(scope.public()["management_area"], "ma-one")
        self.assertEqual(scope.public()["rf_group"], group)
        self.assertEqual(scoped.history_windows, (("A1", 4990, 4995), ("A2", 4997, 5001)))
        self.assertEqual(scoped.history_basis, "confirmed_intervals")
        from awqm.hang_web import history_scope
        hosts = {slot: f"192.0.2.{n}" for n, slot in enumerate(A+B, 1)}
        q = f"/api/hang/incidents?scope_management_area=ma-one&scope_rf_group={group}"
        owners = {host: slot for slot, host in hosts.items()}
        _, _, allowed = history_scope(urlsplit(q), self.view, self.ctx, owners)
        self.assertEqual(allowed, ((hosts["A1"], 4990, 4995), (hosts["A2"], 4997, 5001)))
        _, _, no_local_evidence = history_scope(urlsplit(q), self.view,
                                                {"registered_controllers": A+B}, owners)
        self.assertEqual(no_local_evidence, ())
        _, configured, _ = bind_scope(urlsplit("/api/incidents?management_area=ma-one&cluster_group=A"),
                                       self.view, self.ctx)
        self.assertEqual(configured.history_windows, scoped.history_windows)
        _, _, outside = bind_scope(urlsplit("/api/observations/wlcs?" + query + "&controller=B1"),
                                   self.view, self.ctx)
        self.assertFalse(outside.slots)
        self.assertEqual(outside.problem, "controller_outside_scope")
        _, unknown, _ = bind_scope(urlsplit("/api/incidents?management_area=ma-one&service_scope=unconfirmed"),
                                   self.view, self.ctx)
        self.assertEqual(unknown.history_windows, ())
