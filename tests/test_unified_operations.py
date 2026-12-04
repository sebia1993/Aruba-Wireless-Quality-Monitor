import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from awqm.aos8 import ControllerSnapshot
from awqm.desktop_operations import DesktopOperations
from awqm.desktop_web import desktop_server
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operations_overview import _confirmed_links
from awqm.operations_capacity import Capacity, REFERENCE_BYTES
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store


class UnifiedOperationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "data", mode="diagnostic")
        self.ledger = QualityLedger(self.store)
        self.now = 2000
        self.radio = Radio("site:02:00:00:00:00:01:0", "site:02:00:00:00:00:01",
                           "fixture", "WLC-1", "5GHz", 44, self.now, 90, 5, -94,
                           source="aos8-cli-unvalidated")
        self.view = DiagnosticView(self.store, lambda: self.now, key=b"fixture", incidents=self.ledger.incidents)
        self.monitor = Mock(spec=["tray_metadata"])
        self.monitor.tray_metadata.return_value = ()
        self.devices = SimpleNamespace(profiles=SimpleNamespace(root=self.root), monitor=self.monitor,
                                       lock=threading.RLock(), _registered_ids=("WLC-1",), closed=False,
                                       handoff_pending=False, captures=Mock(spec=["evidence_status"]))
        self.diagnostics = Mock(spec=["view", "status", "capture_evidence"])
        self.diagnostics.view.return_value = self.view
        self.diagnostics.status.return_value = {}
        self.ops = self.devices.operations = DesktopOperations(self.devices, self.diagnostics)

    def populate(self):
        r = self.radio
        for at in (self.now - 360, self.now - 180, self.now):
            r = replace(r, observed_at=at)
            self.store.save(r)
            snap = ControllerSnapshot(r.controller, at, [], [], [], field_tag="fixture",
                                      field_until=self.now+1000, field_connection="test", field_profile="safe")
            quality = self.ledger.evaluate([r], [snap], at, {r.radio_id: at})
        self.view.publish({"coherent_controllers":1, "expected_controllers":1, "mapped_radios":1},
                          [(r.radio_id, r.observed_at)], quality=quality)
        return r

    def test_three_reference_scores_do_not_enter_official_attention_or_incident_history(self):
        for at in (self.now - 60, self.now - 30, self.now):
            radio = replace(self.radio, utilization=78, observed_at=at)
            self.store.save(radio)
            snapshot = ControllerSnapshot(radio.controller, at, [], [], [])
            quality = self.ledger.evaluate([radio], [snapshot], at, {radio.radio_id: at})
            self.assertEqual(quality, {})
            self.view.publish({"coherent_controllers": 1, "expected_controllers": 1, "mapped_radios": 1,
                               "rf_approvals": {radio.controller: {"status": "unconfigured", "sample_max_age": 90}}},
                              [(radio.radio_id, at)], quality=quality)
            row = self.view.page(token=self.view.token(radio.radio_id))["rows"][0]
            self.assertEqual((row["rf_assessment"]["mode"], row["rf_assessment"]["score"]), ("reference", 50))
            self.assertEqual((row["quality_score"], row["risk_status"], row["incident_id"]), (None, "UNKNOWN", None))
        self.assertEqual(self.view.page(risk_status="attention")["rows"], [])
        self.assertEqual(self.ops.overview(self.view, {})["attention"], [])
        with self.store._db(self.store.root / "core.db") as db:
            for table in ("radio_quality_latest", "radio_quality_events", "rf_incidents"):
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_aggregation_masks_unobserved_and_expired_values(self):
        self.view.publish({"coherent_controllers":0, "mapped_radios":0, "expected_controllers":1})
        empty = self.ops.overview(self.view, {})
        self.assertIsNone(empty["kpis"]["radios"])
        self.assertIsNone(empty["kpis"]["clients"])
        self.populate()
        full = self.ops.overview(self.view, {})
        self.assertEqual(full["kpis"]["radios"], 1)
        self.assertEqual(full["kpis"]["aps"], 1)
        self.assertEqual(full["rf"]["channels"], [{"band":"5GHz", "channel":44, "count":1}])
        self.assertEqual(self.ops.overview(self.view, {"band":"2.4GHz"})["rf"]["bands"], [])
        self.now += 21
        stale = self.ops.overview(self.view, {})
        self.assertIsNone(stale["kpis"]["radios"])
        self.assertEqual(stale["attention"], [])
        self.assertIsNone(stale["trend_radio"])

    def test_channel_percent_uses_only_current_identified_radios_in_the_selected_band(self):
        # Collect different bands using the same channel number and a second WLC.
        def radio(index, utilization, *, band="5GHz", at=None, controller="WLC-1"):
            ap = f"site:02:00:00:00:01:{index:02x}"
            return replace(self.radio, ap_id=ap, radio_id=ap + ":0", band=band, channel=5,
                           controller=controller, utilization=utilization,
                           observed_at=self.now if at is None else at)
        radios = [radio(1, 0), radio(2, 80), radio(3, None), radio(4, 90, at=self.now-91),
                  radio(5, 100, band="6GHz"), radio(6, 100, controller="WLC-2"),
                  radio(7, 80, at=self.now+1), radio(8, 90)]
        self.store.save_batch(radios)
        self.view.publish({"coherent_controllers":2,"expected_controllers":2,"mapped_radios":8},
                          [(r.radio_id, r.observed_at) for r in radios[:-1]])
        board = self.ops.overview(self.view, {"controller":"WLC-1"})
        self.assertEqual(board["rf"]["channel_utilization"], [
            {"band":"5GHz","channel":5,"observed":5,"samples":2,"percent":40.0},
            {"band":"6GHz","channel":5,"observed":1,"samples":1,"percent":100.0}])
        self.assertEqual(board["rf"]["states"], {"UNKNOWN":6, "stale_or_unconfirmed":1})
        scoped = self.ops.overview(self.view, {"band":"6GHz"})
        self.assertEqual(scoped["rf"]["channel_utilization"], [board["rf"]["channel_utilization"][1]])
        self.now += 21
        self.assertEqual(self.ops.overview(self.view, {})["rf"]["channel_utilization"], [])

    def test_board_trend_averages_each_radio_once_per_bucket_with_historical_scope(self):
        self.now = 86400
        r = self.radio
        peer = replace(r, ap_id="site:02:00:00:00:00:02", radio_id="site:02:00:00:00:00:02:0")
        start = self.now - 120
        rows = [replace(r, observed_at=start, utilization=0, interference=None),
                replace(r, observed_at=start+1, utilization=20, interference=None),
                replace(peer, observed_at=start, utilization=70, interference=0),
                replace(peer, observed_at=start+2, utilization=100, interference=100, band="6GHz"),
                replace(peer, observed_at=start+3, utilization=100, interference=100, controller="WLC-2"),
                replace(r, observed_at=self.now, utilization=None, interference=15),
                replace(peer, observed_at=self.now, band="6GHz", controller="WLC-2")]
        self.store.save_batch(rows)
        self.view.publish({"coherent_controllers":2, "expected_controllers":2},
                          [(r.radio_id, self.now), (peer.radio_id, self.now)])
        source = "/api/operations/rf-trend?minutes=15&controller=WLC-1&band=5GHz"
        status, trend = self.ops.dispatch({"source":source})
        self.assertEqual(status, 200)
        self.assertEqual(trend["bucket_seconds"], 60)
        self.assertEqual(trend["rows"], [
            {"bucket":start, "utilization_avg":40.0, "interference_avg":0.0,
             "utilization_radios":2, "interference_radios":1},
            {"bucket":self.now, "utilization_avg":None, "interference_avg":15.0,
             "utilization_radios":0, "interference_radios":1}])
        self.assertNotIn(r.radio_id, json.dumps(trend))
        self.assertEqual(self.ops.dispatch({"source":source+"&risk_status=WATCH"})[1]["rows"], [])
        with self.assertRaises(ValueError):
            self.ops.dispatch({"source":source.replace("minutes=15", "minutes=999")})

    def test_board_trend_rejects_a_write_between_daily_snapshot_pins(self):
        from awqm.local_diagnostics import _ReadStore

        self.populate()
        reader = _ReadStore(self.store.root)
        self.view.store = reader
        original = reader._db

        @contextmanager
        def write_before_raw_snapshot(path):
            if path.name.startswith("radio_"):
                self.store.save(replace(self.radio, observed_at=self.now-1))
            with original(path) as db:
                yield db

        reader._db = write_before_raw_snapshot
        with self.assertRaisesRegex(RuntimeError, "storage changed"):
            self.ops.dispatch({"source":"/api/operations/rf-trend?minutes=15"})

    def test_radio_ap_and_attention_kpis_match_their_scoped_list_totals(self):
        r = self.populate()
        peer = replace(r, radio_id=r.ap_id + ":1", band="6GHz")
        old_ap = "site:02:00:00:00:00:ff"
        stale = replace(r, ap_id=old_ap, radio_id=old_ap + ":0")
        self.store.save_batch([peer, stale])
        snap = ControllerSnapshot(r.controller, self.now, [], [], [], field_tag="fixture",
                                  field_until=self.now+1000, field_connection="test", field_profile="safe")
        quality = self.ledger.evaluate([r], [snap], self.now, {r.radio_id:self.now})
        self.view.publish({"coherent_controllers":1,"expected_controllers":1,"mapped_radios":2,
                           "association_coverage":1,"active_clients":27},
                          [(r.radio_id,self.now), (peer.radio_id,self.now)], quality=quality)
        board = self.ops.overview(self.view, {})
        self.assertEqual(board["kpis"], {"wlcs":1,"aps":1,"radios":2,"clients":27,"attention":1})
        for kpi, args in (("radios",{"freshness":"observed"}),
                          ("aps",{"grain":"ap","freshness":"observed"}),
                          ("attention",{"risk_status":"attention"})):
            with self.subTest(kpi=kpi):
                self.assertEqual(self.view.page(**args)["total"], board["kpis"][kpi])
        attention = self.ops.overview(self.view, {"risk_status":"attention"})
        self.assertEqual(attention["kpis"]["radios"], board["kpis"]["attention"])
        self.assertIsNone(attention["kpis"]["clients"])

    def test_store_capacity_respects_measurement_scope_and_incomplete_coverage(self):
        directory = self.root / "measured"
        directory.mkdir()
        (directory/"core.db").write_bytes(b"fixture")
        (directory/"backup.zip").write_bytes(b"excluded")
        capacity = Capacity(directory)
        self.assertIsNone(capacity.report(None, show_path=False)["path"])
        estimate = capacity.report(4_000, show_path=True)
        self.assertEqual(estimate["used_bytes"], 7)
        self.assertGreater(estimate["free_bytes"], 0)
        self.assertEqual(estimate["estimated_bytes"], REFERENCE_BYTES)
        self.assertEqual(estimate["path"], str(directory))
        self.view.publish({"coherent_controllers":1,"expected_controllers":2,"mapped_radios":4_000})
        self.assertIsNone(self.ops.overview(self.view, {})["storage"]["estimated_bytes"])

    def test_links_require_fresh_aligned_reciprocal_evidence(self):
        nodes = [{"controller":i, "state":"connected_observed", "observed_at":100} for i in ("a", "b")]
        fwd = {"from":"a", "to":"b", "state":"CONNECTED", "observed_at":100}
        rev = {**fwd, "from":"b", "to":"a"}
        def links(edges, at=120):
            return _confirmed_links({"nodes":nodes, "links":edges}, at, {"a","b"})
        self.assertEqual(links([fwd]), [])
        self.assertEqual(len(links([fwd, rev])), 1)
        self.assertEqual(links([fwd, {**rev, "observed_at":65}]), [])
        self.assertEqual(links([fwd, rev], 221), [])
        self.assertEqual(links([fwd, {**rev, "state":"DISCONNECTED"}]), [])

    def test_incident_evidence_rechecks_the_selected_revision_identity_and_memory(self):
        r = self.populate()
        ident = self.view.incident_list(1, "all", 0, self.now+1)["rows"][0]["incident_id"]
        detail = self.view.incident_detail(ident)
        observed = detail["evidence"]["observed_at"]
        scope = self.ledger.incidents.capture_scope(ident, detail["revision"])
        binding = {"scope":"radio", "slot_id":r.controller, "command":"show ap radio-summary",
                   "run_id":"fixture-run", "snapshot_id":"fixture-shot", "captured_at":observed,
                   "radio_id":r.radio_id, "epoch":r.epoch, "identity_epoch":3, "observed_at":observed,
                   "context":scope["context"]}
        source = "/api/incident/evidence?id=" + ident
        self.devices.captures.evidence_status.return_value = "available"
        self.diagnostics.capture_evidence.return_value = binding
        status, receipt = self.ops.dispatch({"source":source})
        self.assertEqual(status, 200)
        self.assertTrue(receipt["available"])
        self.assertNotIn(r.radio_id, json.dumps(receipt))
        for change in ({"slot_id":"WLC-2"}, {"observed_at":observed-1}, {"scope":"ap"},
                       {"command":"show ap active details"}, {"radio_id":"wrong"}, {"context":"other"},
                       {"epoch":"other"}):
            self.diagnostics.capture_evidence.return_value = {**binding, **change}
            self.assertFalse(self.ops.dispatch({"source":source})[1]["available"])
        self.diagnostics.capture_evidence.return_value = binding
        self.devices.captures.evidence_status.return_value = "capture_replaced"
        self.assertEqual(self.ops.dispatch({"source":source})[1]["reason"], "capture_replaced")
        self.assertFalse(self.ops.dispatch({"source":source+"&revision=900"})[1]["available"])
        older = self.view.incident_detail(ident)["timeline"][0]
        if older["evidence"]["observed_at"] != observed:
            self.assertFalse(self.ops.dispatch({"source":source+"&revision="+str(older["revision"])})[1]["available"])

    def test_drawer_evidence_matches_published_radio_and_committed_capture(self):
        r = self.populate()
        source = f"/api/radio/evidence?id={self.view.token(r.radio_id)}&at={r.observed_at}"
        binding = dict(scope="radio", slot_id=r.controller, command="show ap radio-summary",
                       run_id="test-run", snapshot_id="test-snapshot", captured_at=r.observed_at,
                       radio_id=r.radio_id, identity_epoch=2, observed_at=r.observed_at)
        self.devices.captures.evidence_status.return_value = "available"
        self.diagnostics.capture_evidence.return_value = binding
        code, receipt = self.ops.dispatch({"source":source})
        self.assertEqual(code, 200)
        self.assertTrue(receipt["available"])
        self.assertNotIn(r.radio_id, str(receipt))
        for field, bad in (("slot_id","WLC-2"), ("radio_id","other"), ("command","show ap bss-table"),
                           ("observed_at",r.observed_at-1)):
            self.diagnostics.capture_evidence.return_value = {**binding, field:bad}
            self.assertFalse(self.ops.dispatch({"source":source})[1]["available"])
        self.diagnostics.capture_evidence.return_value = binding
        self.assertFalse(self.ops.dispatch({"source":source.replace("at=2000","at=1999")})[1]["available"])
        self.devices.captures.evidence_status.return_value = "capture_replaced"
        self.assertEqual(self.ops.dispatch({"source":source})[1]["reason"], "capture_replaced")

    def test_risk_sort_uses_only_the_public_policy_state_before_pagination(self):
        risky = self.populate()
        self.store.save(replace(risky, ap_name="aaa", ap_id="site:02:00:00:00:00:02",
                                radio_id="site:02:00:00:00:00:02:0"))
        snap = ControllerSnapshot(risky.controller, self.now, [], [], [], field_tag="fixture",
                                  field_until=self.now+1000, field_connection="test", field_profile="safe")
        quality = self.ledger.evaluate([risky], [snap], self.now, {risky.radio_id:self.now})
        self.view.publish({}, [(risky.radio_id,self.now)], quality=quality)
        self.assertEqual(self.view.page(sort="risk",size=1)["rows"][0]["ap_name"], risky.ap_name)
        self.now += 21
        first = self.view.page(sort="risk",size=1)["rows"][0]
        self.assertEqual((first["ap_name"],first["risk_status"]), ("aaa","UNKNOWN"))

    def test_desktop_http_origin_token_role_exports_and_no_navigation_collection(self):
        r = self.populate()
        token = self.view.token(r.radio_id)
        source = f"/api/history.csv?id={token}&start=1000&end=2001"
        with desktop_server(0, settings_token="fixture-session", devices=self.devices) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                def request(path, body=None, **headers):
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    try:
                        client.request("GET" if body is None else "POST", path,
                                       None if body is None else json.dumps(body), headers)
                        response = client.getresponse()
                        return response.status, response.getheaders(), response.read()
                    finally:
                        client.close()
                path = "/api/desktop/analysis"
                body = {"source":source}
                headers = {"Content-Type":"application/json", "Origin":base, "X-AWQM-Settings":"fixture-session"}
                self.assertEqual(request(path, body, **{**headers,"Origin":"https://example.invalid"})[0], 403)
                self.assertEqual(request(path, body, **{**headers,"X-AWQM-Settings":"invalid"})[0], 403)
                self.assertEqual(request("/api/history.csv")[0], 404)
                self.assertEqual(request(path, {"source":"/api/admin/collection"}, **headers)[0], 403)
                self.assertEqual(request(path, {"source":"https://example.invalid/"}, **headers)[0], 400)
                for suffix in ("csv", "html"):
                    status, received, content = request(path, {"source":source.replace(".csv", "."+suffix)}, **headers)
                    self.assertEqual(status, 200)
                    self.assertIn("attachment;", dict(received)["Content-Disposition"])
                    self.assertIn(b"fixture", content)
                    self.assertNotIn(r.radio_id.encode(), content)
                self.assertEqual(request(path, {"source":"/api/operations/overview"}, **headers)[0], 200)
                self.assertEqual(self.monitor.method_calls, [unittest.mock.call.tray_metadata(("WLC-1",))])
            finally:
                server.shutdown()
                thread.join()
