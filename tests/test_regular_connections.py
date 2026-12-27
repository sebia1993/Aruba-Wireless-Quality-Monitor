"""Synthetic Desktop inventory, real core.db and authorized list/detail projections."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from urllib.parse import urlsplit
import json
import sys

from awqm.ap_client_surge import SurgeSource
from awqm.ap_incident_review import load_review_context, project_ap_detail
from awqm.ap_stability_api import route
from awqm.desktop_client_cohort import DesktopInventoryIdentity, INVENTORY
from awqm.diagnostic_view import DiagnosticView
from awqm.maintenance import restore_new, verified_backup
from awqm.observations_view import summarize_aps
from awqm.regular_connections import DAY, RegularConnections
from awqm.storage import Store

MAC = "02:00:00:00:00:01"
NOW = 1800000000


class RegularConnectionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = NOW
        self.workers = {slot:NS(instance_id="one", generation=1, session=object(),
                           blocked=False, maintenance_requested=False, schedule=NS(paused=False))
                        for slot in ("A","B")}
        self.open_store("data")

    def open_store(self, name):
        self.store = Store(self.root / name)
        self.addCleanup(self.store.close)
        self.tracker = RegularConnections(self.store, "desktop")
        self.view = DiagnosticView(self.store, lambda: self.now)

    def frame(self, second, state, slot="A", *, key="key", mac=MAC, switch="host-A", interval=600):
        self.now = NOW + second
        worker = self.workers[slot]
        rows = () if not state else (dict(name="Test-AP", mac=mac, status=state,
                                         model="535", switch_ip=switch),)
        receipt = DesktopInventoryIdentity((slot, "host-"+slot, worker.instance_id, worker.generation),
                                          1, str(second), SurgeSource(self.now, rows, {}))
        self.tracker.accept(slot, receipt if state is not None else None, key, interval)
        self.tracker.tick(self.workers, self.now)
        self.view.publish({}, regular_connections=self.tracker.snapshot)

    def row(self, slot="A", **kw):
        result = self.tracker.snapshot.project(self.view, now=self.now, controller=slot, **kw)
        self.assertEqual(len(result["rows"]), 1)
        return result["rows"][0]

    def detail(self, row, owner="A", **params):
        fields = dict(view="detail", ref=row["ref"], expected_controller=owner, window="24h", **params)
        return route(self.store.stability, urlsplit("/api/ap-availability?"+"&".join(
            k+"="+v for k,v in fields.items())), None, admin=True, actor="fixture",
            now=self.now, audit=lambda *_:None, controllers=("A","B"), rf_view=self.view)

    def listing(self, **kwargs):
        context = load_review_context(self.view, dict(owner=True, admin=True, root=self.root,
                                          registered=("A","B")), controller="A")
        return summarize_aps(self.view, source="desktop", controller="A",
                             review_mode="review", review_context=context, **kwargs)

    def test_upgrade_restart_backup_restore_and_rolling_cutoff(self):
        self.store.stability.configure(dict(enabled=True), version=0, now=NOW-300,
                                       reason="synthetic", actor="fixture")
        with self.store.stability.write() as tx:
            tx.add("events", "old", dict(at=NOW-90, kind="STATE_DOWN", uid="desktop:"+MAC))
            tx.put("inspections", "old-note", dict(at=NOW-90, note="keep"))
        self.frame(0,"Up")
        self.frame(600,"Down")
        self.frame(1200,"Down 4d")
        self.assertEqual(self.row()["down_since"], NOW+600)
        self.frame(1800,"Up")
        self.assertEqual(self.row()["occurrences"], 1)
        self.assertFalse(self.listing()["rows"])
        self.store.close()
        self.open_store("data")
        self.frame(20000,"Down")
        self.assertIsNone(self.row()["down_since"])
        self.assertEqual(self.row()["occurrences"], 1)
        self.frame(20600,"Up")
        self.frame(21200,"Down")
        self.frame(21200,"Down")
        self.assertEqual([r["kind"] for r in self.listing()["rows"][0]["review"]["reasons"]],
                         ["down", "repeat"])
        self.frame(21800,"Up")
        self.assertEqual([r["kind"] for r in self.listing()["rows"][0]["review"]["reasons"]], ["repeat"])
        self.assertEqual(self.row()["occurrences"], 2)
        if sys.platform == "darwin":
            # macOS has no production no-replace directory publisher. Verify
            # the same core SQLite backup contents, without patching policy.
            import sqlite3
            from contextlib import closing
            target = self.root / "restored"
            target.mkdir()
            with self.store._read_db(self.store.root / "core.db") as source, closing(
                    sqlite3.connect(target / "core.db")) as destination:
                source.backup(destination)
        else:
            snap = verified_backup(self.store, self.root / "backup")
            restore_new(snap, self.root / "restored")
        self.open_store("restored")
        self.frame(DAY+599,"Up")
        self.assertEqual(self.row()["occurrences"], 2)
        self.now += 1
        self.assertEqual(self.row()["occurrences"], 1)
        with self.store.stability.read() as tx:
            self.assertEqual(tx.get("inspections","old-note")["note"], "keep")
            self.assertEqual(tx.get("events","old")["kind"], "STATE_DOWN")
            self.assertTrue(tx.settings()["enabled"])
            regular = [e for e in tx.rows("events") if e["key"] != "old"]
            self.assertEqual(sum(e["kind"] == "STATE_DOWN" for e in regular), 2)
            for private in (MAC,"host-A","Test-AP",'"key":"key"'):
                self.assertNotIn(private, json.dumps(regular))

    def test_start_gap_inventory_missing_relogin_and_changed_host(self):
        self.frame(0,"Down")
        row = self.row()
        self.assertEqual(row["state"], "disconnected")
        self.assertTrue(row["partial"])
        self.assertIsNone(row["occurrences"])
        self.assertIsNone(row["down_since"])
        self.assertTrue(self.listing()["rows"][0]["review"]["reasons"][0]["onset_unconfirmed"])
        self.frame(100,"Up")
        self.frame(200,None)
        self.assertIsNone(self.view.overview_inventory.read({"A"},self.now))
        self.frame(300,"Down")
        self.assertIsNone(self.row()["occurrences"])
        self.frame(400,"Up")
        self.frame(500,"")
        self.frame(600,"Down")
        self.assertIsNone(self.row()["occurrences"])
        self.frame(700,"Up")
        self.workers["A"].generation += 1
        self.frame(800,"Down")
        self.assertIsNone(self.row()["occurrences"])
        self.frame(900,"Up")
        self.frame(1600,"Down")
        self.assertIsNone(self.row()["occurrences"])
        self.frame(1700,"Up",interval=1200)
        self.frame(2900,"Down",interval=1200)
        self.assertEqual(self.row()["occurrences"], 1)
        self.frame(3000,"Up",key="new-host-key")
        self.assertIsNone(self.row()["occurrences"])
        self.assertEqual(self.detail(row)[0],400)

    def test_complete_zero_missing_radio_and_expired_publication_are_distinct(self):
        self.frame(0,"Up",interval=1200)
        self.assertIsNone(self.row()["occurrences"])
        for second in range(1200,DAY+1,1200):
            self.frame(second,"Up",interval=1200)
        self.assertEqual(self.row()["occurrences"],0)
        self.assertFalse(self.row()["partial"])
        self.assertEqual(self.listing()["review_summary"]["unknown"],1)  # Radio never measured
        self.now += 21
        self.assertIsNone(self.tracker.snapshot.project(self.view, now=self.now)["counts"])

    def test_owner_ip_move_without_new_controller_does_not_create_an_outage(self):
        self.frame(0,"Up")
        self.frame(600,"Down",switch="host-B")
        self.assertEqual(self.row()["state"],"disconnected")
        self.assertIsNone(self.row()["down_since"])
        self.assertIsNone(self.row()["occurrences"])

    def test_independent_hang_notice_and_exact_optional_diagnostic_hold(self):
        from awqm.hang_site_failure import SiteFailureAdapter
        self.store.stability.configure(dict(enabled=True), version=0, now=NOW-300,
                                       reason="old consent", actor="fixture")
        self.frame(0,"Up")
        self.frame(600,"Down")
        self.assertFalse(self.store.stability.enabled)  # no legacy suppression or AP-specific popups
        physical = "desktop:"+MAC
        adapter = NS(site="desktop", store=self.store, approval=lambda owner:NS(key="key"),
                     _target_is_approved=lambda policy, ap:True)
        def allowed(session="one:1", owner="host-A", slot="A", ap=physical):
            return SiteFailureAdapter._target_connection_clear(adapter,owner,slot,session,ap,self.now)
        self.assertFalse(allowed())
        self.assertTrue(allowed(session="one:2"))
        self.assertTrue(allowed(owner="host-B", slot="B"))
        self.assertTrue(allowed(ap="desktop:02:00:00:00:00:03"))
        self.frame(1200,"Up")
        self.assertTrue(allowed())

    def test_peers_deduplicate_and_fail_closed_on_conflict_and_owner_move(self):
        self.frame(0,"Up")
        self.frame(3,"Up","B")
        self.frame(600,"Down")
        self.frame(605,"Down","B")
        both = self.view.overview_inventory.read({"A","B"},self.now)
        self.assertEqual((both["total"],both["down"]), (1,1))
        self.assertEqual(self.row()["occurrences"],1)
        self.assertEqual(self.row("B")["occurrences"],1)
        self.frame(1200,"Up")
        self.frame(1202,"Down","B")
        self.assertEqual(self.row()["state"],"unavailable")
        self.assertEqual(self.view.overview_inventory.read({"A","B"}, self.now)["unknown"],1)
        self.assertFalse(self.listing()["rows"])
        self.frame(1800,"Up")
        self.frame(1802,"Up","B")
        self.frame(2400,"Down",switch="host-B")
        self.frame(2401,"Down","B",switch="host-B")
        self.assertEqual(self.row("B")["occurrences"],1)
        self.assertIsNone(self.row("B")["down_since"])

    def test_scoped_mac_search_without_radio_and_detail_consistency(self):
        self.frame(0,"Up")
        self.frame(600,"Down")
        self.frame(1200,"Up")
        self.frame(1800,"Down")
        row = self.row()
        for q in ("TestAP", "test-ap", MAC, "0200.0000.0001", "Other," + MAC):
            result = self.listing(query=q)
            self.assertEqual(result["total"],1)
            ap = result["rows"][0]
            self.assertTrue(ap["ledger_only"])
            self.assertEqual(ap["review"]["connection_count"], 2)
            self.assertEqual(ap["ledger_ref"], row["ref"])
            self.assertNotIn(MAC,json.dumps(result))
        self.assertEqual(self.listing(query="02:00:00:00:00:02")["total"],0)
        status, detail = self.detail(row)
        self.assertEqual(status,200)
        self.assertEqual(detail["connection_evidence"]["observed_down"],2)
        self.assertEqual([x["kind"] for x in detail["timeline"]],["STATE_DOWN","STATE_UP","STATE_DOWN"])
        self.assertNotIn(MAC,json.dumps(detail))
        self.assertEqual(self.detail(row,"B")[0],400)
        self.assertEqual(self.detail(row,controller="B")[0],400)
        self.assertIsNone(self.row(windows=[("A", NOW+1201,self.now+1)])["occurrences"])
        self.assertEqual(self.row(windows=[("A", NOW+1200,self.now+1)])["occurrences"],1)

    def test_physical_radio_join_and_detail_use_the_same_connection(self):
        from awqm.model import Radio
        pid = "desktop:"+MAC
        self.frame(0,"Up")
        sample = Radio(pid+":0",pid,"Test-AP","A","5GHz",44,NOW,30,2,-95,3,source="aos8-cli-unvalidated")
        self.store.save_batch([sample])
        self.frame(100,"Down")
        listing = self.listing()["rows"]
        self.assertEqual(len(listing),1)
        self.assertFalse(listing[0].get("ledger_only"))
        ctx = load_review_context(self.view, dict(owner=True, admin=True, root=self.root,registered=("A",)))
        row = project_ap_detail(dict(listing[0],published_at=self.now),ctx,maintained=False)
        self.assertEqual(row["review_connection_ref"],listing[0]["review_connection_ref"])
        self.assertEqual(row["review"]["reasons"],listing[0]["review"]["reasons"])
        self.assertEqual(row["review"]["connection_count"],1)

    def test_cold_desktop_overview_time_filters_saved_radios_without_a_writer(self):
        from awqm.model import Radio
        from awqm.local_diagnostics import LocalDiagnostics
        from awqm.operations_overview import summarize
        rows = []
        for i, (slot, age) in enumerate((("A",100),("B",50),("B",-10),("old",10),("mm",5))):
            pid = f"desktop:02:00:00:00:00:{i+1:02x}"
            rows.append(Radio(pid+":0",pid,"Test-AP",slot,"5GHz",44,NOW-age,30,2,-95,3,
                              source="aos8-cli-unvalidated"))
        self.store.save_batch(rows)
        self.store.close()
        desktop = LocalDiagnostics(self.root/"data", profiles=lambda:[])
        view = desktop.view()
        view.clock = lambda:NOW
        def read(**filters):
            result = summarize(view,filters,source="desktop", registered_controllers=("A","B","mm"),
                               controller_status=[dict(id="mm", device_role="mm")])
            self.assertTrue(result["paused"])
            self.assertIsNone(result["trend_radio"])
            return result["last_saved_radio_at"]
        self.assertEqual(read(),NOW-50)
        self.assertEqual(read(controller="A"),NOW-100)
        self.assertEqual(read(controller="B"),NOW-50)
        self.assertIsNone(read(controller="old"))
        self.assertIsNone(read(band="2.4GHz"))
        view.history_windows=(("B",NOW-40,NOW+1),)
        self.assertIsNone(read())
        self.assertFalse(desktop.status()["writer_active"])

    def test_real_desktop_capture_accepts_routine_only_and_withholds_unverified_data(self):
        from awqm.cli_response import CliReply, ReceiveEvidence
        from awqm.device_monitor import DeviceMonitor
        from awqm.field_validation import fingerprint
        from awqm.local_capture import CaptureStore
        from awqm.local_diagnostics import LocalDiagnostics
        from tests.test_device_monitor import Session, profile, until
        import time

        class Shell(Session):
            transport = NS(client=NS(get_transport=lambda:NS(is_authenticated=lambda:True,
                get_remote_server_key=lambda:NS(asbytes=lambda:b"synthetic"))))

            def run_response(self, command, *, target=None, timeout=30, idle_timeout=10, capture=None):
                self.calls.append(command)
                raw = self.responses.get(command,"Unsupported command")
                if capture:
                    capture.receive(command,raw=raw.encode(),normalized=raw,status="complete",
                                    page_transitions=0,prompt_seen=True)
                return CliReply(raw,ReceiveEvidence(command,source="ssh",prompt_status="matched",echo_status="matched"))

        for once, trusted in ((True,True),(False,False),(False,True)):
            with self.subTest(once=once, trusted=trusted):
                target = profile()
                diagnostics = LocalDiagnostics(self.root / f"desktop-{once}-{trusted}" / "data",
                                               profiles=lambda:[target], core_only=True)
                shell = Shell()
                shell.responses[INVENTORY] = shell.responses[INVENTORY].replace("Up 1d","Down ")
                shell.host_key_fingerprint = fingerprint(shell) if trusted else "wrong"
                capture = CaptureStore()
                monitor = DeviceMonitor(lambda *a,**kw:shell, interval=60, diagnostics=diagnostics, captures=capture)
                try:
                    self.assertEqual(monitor.start(target,"fixture",once=once).result(3),"success")
                    until(lambda: monitor.state(target.id).get("observed_at") is not None)
                    if once:
                        until(lambda: monitor.ownership_state()=="idle")
                    current = diagnostics.view().regular_connections.read({target.id}, int(time.time()))
                    if not once and trusted:
                        self.assertEqual(current["down"],1)
                        self.assertFalse(diagnostics._runtime.engine.store.stability.enabled)
                    else:
                        self.assertIsNone(current)
                    self.assertEqual(shell.calls.count(INVENTORY),1)
                finally:
                    monitor.close()
                    capture.close()
