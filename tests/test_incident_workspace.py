"""Synthetic incident projection. No commands, current snapshots and retained history only."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from awqm.ap_focus_history import APFocusHistory
from awqm.diagnostic_view import DiagnosticView
from awqm.desktop_operations import DesktopOperations
from awqm.hang_investigation import HangInvestigationManager
from awqm.incident_workspace import cases, common_causes, target_page
from awqm.incidents import Incidents
from awqm.manual_investigation import run_manual_investigation
from awqm.model import Radio
from awqm.operations_queries import read_query
from awqm.storage import Store


def synthetic_inventory(root, now, count):
    store = Store(root/"data", mode="diagnostic")
    rows = []
    for i in range(1, count+1):
        ident = f"site:02:00:00:00:{i//256:02x}:{i%256:02x}"
        rows.append(Radio(ident+":0", ident, f"TEST-AP-{i:04}", "WLC-1", "5GHz", 44, now-5, 58,
                          2, -95, 7, source="aos8-cli-unvalidated"))
    for i in range(0,count,1000):
        store.save_batch(rows[i:i+1000])
    view = DiagnosticView(store, lambda: now, incidents=Incidents(store))
    view.publish({"registered_controllers":["WLC-1","WLC-2"]},
                 [(r.radio_id, r.observed_at) for r in rows[:-1]])
    return view


class WorkspaceTests(unittest.TestCase):
    def test_focus_filter_validates_the_interest_store_once_per_read(self):
        from types import SimpleNamespace
        devices = SimpleNamespace(profiles=SimpleNamespace(root=self.root, list=lambda: []), handoff_pending=False)
        desktop = DesktopOperations(devices, None)
        self.addCleanup(desktop.close)
        with patch.object(desktop, "_metadata_path", wraps=desktop._metadata_path) as paths:
            flags = desktop._incident_context()["focus"]({"site:"+str(n) for n in range(2000)})
        self.assertEqual(flags, (set(), set()))
        self.assertEqual(sum(c.args == ("data/interests.db",) for c in paths.call_args_list), 1)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = 1735788840
        self.view = synthetic_inventory(self.root, self.now, 3)
        self.addCleanup(self.view.store.close)
        self.context = {"root":self.root, "owner":True, "admin":True}
        self.pid = self.view.ap_index[self.view.rows[0]["id"]]

    def read(self, **kwargs):
        return cases(self.view, self.context, start=self.now-3600, end=self.now+2, page=1,
                     **{"section":"current", **kwargs})

    def test_retained_ap_paging_and_investigation_beyond_wlc_analysis_limit(self):
        folder = self.root/"large"
        view = synthetic_inventory(folder, self.now, 2000)
        self.addCleanup(view.store.close)
        for page, name, retained in [(2,"TEST-AP-0051",False),(40,"TEST-AP-2000",True)]:
            result = target_page(view, kind="ap", page=page)
            self.assertEqual((result["total"],len(result["rows"])), (2000,50))
            row = result["rows"][0 if page==2 else -1]
            self.assertIn(name,row["label"])
            self.assertIs(row["retained"],retained)
            self.assertNotIn("02:00:",json.dumps(result))
            match = target_page(view, kind="ap", page=1, query=name)
            self.assertEqual(match["rows"],[row])
            self.assertEqual(target_page(view, kind="ap", page=1, wanted=row["id"])["page"], page)
            report = run_manual_investigation(view, target_kind="ap", target_id=row["id"],
                                              start=self.now-3600, end=self.now)
            self.assertEqual(report["coverage"]["total_samples"],1)
        report = run_manual_investigation(view, target_kind="wlc", target_id="WLC-1",
                                          start=self.now-3600, end=self.now)
        self.assertEqual(report["coverage"]["radios_in_scope"],2000)
        self.assertEqual(report["coverage"]["radios_analyzed"],50)
        self.assertEqual(target_page(view, kind="ap",page=1,controller="WLC-2")["total"],0)

    def test_role_scope_expired_client_and_filter_validation(self):
        for url in ("/api/incidents/cases?section=current&page=1&start=1&end=3",
                    "/api/incidents/targets?kind=ap&page=1"):
            self.assertEqual(read_query(urlsplit(url),self.view,None,role="guest")[0],403)
        self.assertFalse(target_page(self.view, kind="client", page=1, wanted="f"*32)["rows"])
        self.assertFalse(target_page(self.view, kind="client", page=1)["rows"])
        with self.assertRaises(ValueError):
            read_query(urlsplit("/api/incidents/targets?kind=ap&page=0"),self.view,None)
        with self.assertRaises(ValueError):
            read_query(urlsplit("/api/incidents/cases?section=current&page=1&start=1&end=3&focus=true"),self.view,None)

    def test_voc_is_not_confirmed_and_recovery_retains_original_identity(self):
        manager = HangInvestigationManager(self.root,clock=lambda:self.now)
        created = manager.register_manual_report(
            physical_ap_id=self.pid, ap_name="TEST-AP-0001", owner_wlc_id="WLC-1",note="private")
        ident = created["incident_id"]
        item = self.read(notes=True)
        self.assertEqual(item["failed"],[])
        self.assertEqual((item["reported"],item["confirmed"],item["suspected"]),(1,0,0))
        self.assertEqual(item["rows"][0]["id"],ident)
        self.assertNotIn("private",json.dumps(item))
        self.assertNotIn(self.pid,json.dumps(item))
        manager.record_recovery(ident,source="observed")
        self.assertEqual(self.read()["rows"][0]["observed_recovery"],self.now)
        manager.record_recovery(ident,source="operator_confirmed")
        self.assertEqual(self.read()["total"],0)
        archived = self.read(section="history")["rows"][0]
        self.assertEqual((archived["id"],archived["ended"],archived["state"]),
                         (ident,self.now,"RECOVERED_CONFIRMED"))
        self.assertEqual(manager.get_incident(ident)["note"],"private")

    def test_source_join_paging_scope_and_partial_failure(self):
        row = {"id":"H1","physical":self.pid,"controller":"WLC-1","started":self.now-35,
               "updated":self.now-5,"state":"INVESTIGATING","impact":True}
        self.enterContext(patch("awqm.incident_workspace._hang",return_value=[dict(row)]))
        self.enterContext(patch("awqm.incident_workspace._v15",return_value=[dict(row,updated=self.now-3)]))
        self.enterContext(patch("awqm.incident_workspace._availability",return_value=[
            dict(row, id="D1", impact=False, updated=self.now, state="open",suspected=True)]))
        result = self.read(size=1)
        self.assertEqual((result["targets"],result["total"],result["confirmed"],result["suspected"]),(1,2,1,1))
        self.assertEqual(result["rows"][0]["id"],"D1")
        self.assertEqual(len(self.read()["rows"][1]["sources"]),2)
        self.assertEqual(self.read(controller="WLC-2")["total"],0)
        with patch("awqm.incident_workspace._v15",side_effect=sqlite3.OperationalError("fixture")):
            result = self.read()
            self.assertFalse(result["complete"])
            self.assertEqual(result["failed"],["hang_v15"])
            self.assertEqual(result["total"],2)
        with patch("awqm.incident_workspace._v15",return_value=[dict(row, started=self.now-66)]):
            self.assertEqual(self.read()["total"],3)

    def test_noc_case_cohort_reprojects_before_paging_and_never_widens(self):
        from urllib.parse import urlsplit
        row={"id":"H1","physical":self.pid,"controller":"WLC-1","started":self.now-35,
             "updated":self.now-5,"state":"INVESTIGATING","impact":True}
        self.enterContext(patch("awqm.incident_workspace._hang",return_value=[row]))
        self.enterContext(patch("awqm.incident_workspace._v15",return_value=[]))
        self.enterContext(patch("awqm.incident_workspace._availability",return_value=[]))
        base=f"/api/incidents/cases?section=current&start={self.now-3600}&end={self.now+1}&page=1&workflow=all"
        def get(extra,role="operator"):
            return read_query(urlsplit(base+extra),self.view,None,role=role,incident_context=self.context)
        status,result=get("&noc_cohort=1&noc_band=5GHz")
        self.assertEqual((status,result["total"],result["workflow_summary"]["impact_confirmed"]),(200,1,1))
        self.assertFalse(result["complete"]) # narrowed NOC scope, not a whole-network claim
        self.assertNotIn("_case_keys",result)
        status,result=get("&noc_cohort=1&noc_band=2.4GHz")
        self.assertEqual((status,result["total"],result["workflow_summary"]["total"]),(200,0,0))
        self.assertEqual(get("&noc_cohort=1&noc_band=5GHz",role="guest")[0],403)
        for invalid in ("&noc_band=5GHz","&noc_cohort=0","&noc_cohort=1&noc_band=invalid"):
            with self.assertRaises(ValueError):get(invalid)

    def test_workflow_summary_priority_and_filter_precede_pagination(self):
        base={"physical":self.pid,"controller":"WLC-1","started":self.now-80,
              "updated":self.now-5,"state":"OPEN"}
        self.enterContext(patch("awqm.incident_workspace._hang",return_value=[
            dict(base,id="H1",impact=True,actual_work=True)]))
        self.enterContext(patch("awqm.incident_workspace._v15",return_value=[
            dict(base,id="H1",impact=True,updated=self.now-1),
            dict(base,id="H2",suspected=True,working=True,action="QUEUED"),
            dict(base,id="H3",observed_recovery=self.now-2)]))
        self.enterContext(patch("awqm.incident_workspace._availability",return_value=[
            dict(base,id="D1",reason="STATE_DOWN",assignee="tech",action="ack",updated=self.now)]))
        self.enterContext(patch("awqm.incident_workspace._rf",return_value=[
            dict(base,id="R1",state="PERSISTENT")]))
        result=self.read(size=1,workflow="all")
        self.assertEqual(result["workflow_summary"],{"total":5,"action_needed":3,
            "working":1,"recovery_pending":1,"held":0,"impact_confirmed":1,
            "confirmed_aps":1,"unidentified_impact":0})
        self.assertEqual(result["rows"][0]["id"],"H1")
        action=self.read(workflow="action_needed")
        self.assertEqual([r["id"] for r in action["rows"]],["D1","H2","R1"])
        self.assertEqual(action["total"],3)
        self.assertEqual(action["workflow_summary"],result["workflow_summary"])
        self.assertEqual(self.read(workflow="recovery_pending")["rows"][0]["id"],"H3")

    def test_closed_follow_up_is_distinct_from_current_and_completed_history(self):
        base={"physical":self.pid,"controller":"WLC-1","started":self.now-80,
              "updated":self.now-5,"state":"RECOVERED"}
        self.enterContext(patch("awqm.incident_workspace._availability",return_value=[
            dict(base,id="open",reason="STATE_DOWN",action="working"),
            dict(base,id="todo",reason="STATE_DOWN",ended=self.now-10,action="working"),
            dict(base,id="done",reason="STATE_DOWN",ended=self.now-11,action="done"),
            dict(base,id="unknown",reason="STATE_DOWN",ended=self.now-12,action=None)]))
        self.assertEqual([r["id"] for r in self.read(workflow="all")["rows"]],["open"])
        follow=self.read(section="history",workflow="follow_up",size=1)
        self.assertEqual(follow["total"],1)
        self.assertEqual(follow["rows"][0]["id"],"todo")
        self.assertTrue(follow["rows"][0]["workflow"]["follow_up"])
        self.assertEqual(self.read(section="history",workflow="follow_up",controller="WLC-2")["total"],0)
        self.assertEqual(self.read(section="history")["total"],4)
        with self.assertRaises(ValueError):
            self.read(workflow="follow_up")

    def test_confirmed_ap_route_filters_authoritative_records_before_page(self):
        item = {"id":"H1","physical":self.pid,"controller":"WLC-1","started":self.now-35,
                "updated":self.now-5,"state":"INVESTIGATING","impact":False}
        self.enterContext(patch("awqm.incident_workspace._hang",return_value=[dict(item)]))
        self.enterContext(patch("awqm.incident_workspace._v15",return_value=[dict(item, impact=True)]))
        self.enterContext(patch("awqm.incident_workspace._availability",return_value=[
            dict(item,id="D1",updated=self.now,suspected=True),
            dict(item,id="D2",controller="WLC-2",updated=self.now,impact=True),
        ]))
        path = "/api/incidents/cases?section=current&page=1&size=1&impact=confirmed&controller=WLC-1"
        path += f"&start={self.now-3600}&end={self.now+2}"
        code,result=read_query(urlsplit(path),self.view,None,role="operator",incident_context=self.context)
        self.assertEqual(code,200)
        self.assertEqual((result["total"],result["confirmed"],result["suspected"]),(1,1,0))
        self.assertEqual([(row["id"],row["impact"]) for row in result["rows"]],[("H1",True)])
        self.assertEqual(len(result["rows"][0]["sources"]),2)
        self.assertEqual(read_query(urlsplit(path),self.view,None,role="guest")[0],403)
        for wrong in (path.replace("impact=confirmed","impact=anything"), path.replace("section=current","section=history")):
            with self.assertRaises(ValueError):
                read_query(urlsplit(wrong),self.view,None,role="operator",incident_context=self.context)

    def test_note_only_and_focus_only_never_add_incidents(self):
        store = APFocusHistory(self.root/"notes.db",lambda:self.now)
        item = store.track("a"*64,"TEST-AP-0001","room","5GHz",controller="WLC-1")
        self.assertFalse(store.list(notes=True)["rows"])
        self.assertEqual(len(store.list()["rows"]),1)
        store.note(item["id"],"fixture")
        self.assertEqual(store.incident_flags(),({"a"*64},{"a"*64}))
        self.assertEqual(len(store.list(notes=True)["rows"]),1)
        self.context["focus"]=lambda _:({self.pid},{self.pid})
        self.assertEqual(self.read(focus=True,notes=True)["total"],0)
        store.finish(item["id"])
        self.assertEqual(store.incident_flags(),(set(),{"a"*64}))
        self.assertEqual(len(store.list(ended=True,start=self.now,end=self.now+1)["rows"]),1)
        self.assertFalse(store.list(ended=True,end=self.now)["rows"])

    def test_real_sqlite_hang_start_order_precedes_identifier_before_paging(self):
        from awqm.hang_store import HangStore
        from types import SimpleNamespace
        from awqm.ap_incident_review import case_priority
        legacy=HangStore(self.view.store,clock=lambda:self.now)
        pids=list(dict.fromkeys(self.view.ap_index.values()))
        earlier="f"*32;later="a"*32
        for ident,physical,started in ((earlier,pids[0],self.now-200.25),(later,pids[1],self.now-100.5)):
            with patch("awqm.hang_store.uuid4",return_value=SimpleNamespace(hex=ident)):
                self.assertEqual(legacy.record_observation(dict(ap_key=physical,owner_wlc_ip="192.0.2.10",
                    observation_quality="OBSERVED",entry_reason="H03_CLIENT_ANOMALY",stage="SUSPECTED",
                    source_cmd="association",run_id="synthetic-"+ident[:1],observed_utc=started)),ident)
        self.context["owners"]={"192.0.2.10":"WLC-1"}
        def read_page(page):
            return cases(self.view,self.context,section="current",start=self.now-3600,end=self.now+1,
                page=page,size=1,kind="hang",workflow="all")["rows"][0]
        first,second=read_page(1),read_page(2)
        self.assertIs(type(first["started"]),float) # SQLite REAL, not mock JSON
        self.assertEqual([first["id"],second["id"]],[earlier,later])
        self.assertEqual([first["started"],second["started"]],[self.now-200.25,self.now-100.5])
        base=dict(source="hang",kind="hang",suspected=True)
        rows=[dict(base,id="z-older",started=100.25),dict(base,id="a-newer",started=100.5),
              dict(base,id="unknown",started=None),dict(base,id="bool",started=True),
              dict(base,id="infinity",started=float("inf")),dict(base,id="nan",started=float("nan"))]
        self.assertEqual([r["id"] for r in sorted(rows,key=case_priority)[:2]],["z-older","a-newer"])

    def test_real_hang_store_and_sent_action_remain_distinct_from_availability(self):
        from awqm.ap_stability_detector import evaluate
        from awqm.hang_store import HangStore

        legacy = HangStore(self.view.store, clock=lambda:self.now)
        legacy.record_observation(dict(
            ap_key=self.pid, owner_wlc_ip="192.0.2.10", observation_quality="OBSERVED",
            entry_reason="H03_CLIENT_ANOMALY", stage="SUSPECTED",source_cmd="association",
            run_id="synthetic-01", observed_utc=self.now-10))
        self.context["owners"] = {"192.0.2.10":"WLC-1"}
        with self.view.store.stability.write() as tx:
            for stamp,state in [(self.now-90,"UP"),(self.now-30,"DOWN")]:
                evaluate(tx, [dict(uid=self.pid, at=stamp, site="site", scope="A",state=state,
                    name="TEST-AP-0001",controller="WLC-1",group="A",deadline=stamp+90,interval=60,
                    db_flags="",active_flags="",uptime_source="database",uptime_verified=True,uptime=None)],stamp)
        result = self.read()
        self.assertEqual(result["failed"],[])
        self.assertEqual((result["targets"],result["total"],result["confirmed"]),(1,2,0))
        self.assertEqual(result["counts"]["availability"],1)
        self.assertEqual(result["counts"]["hang"],1)
        self.assertNotIn("192.0.2.10",json.dumps(result))
        self.assertEqual(self.read(controller="WLC-1")["total"],2)
        with closing(sqlite3.connect(self._action_fixture())) as db, db:
            db.execute("CREATE TABLE control_actions(request_id,owner_wlc_id,ap_name,state,sent_at,resolved_at,ap_mac)")
            db.executemany("INSERT INTO control_actions VALUES (?,?,?,?,?,?,?)",
                (("approved","WLC-1","TEST-AP-0001","APPROVED",None,None,None),
                 ("sent","WLC-1","TEST-AP-0001","OUTCOME_UNCONFIRMED",self.now-10,None,self.pid.split(":",1)[1])))
        history = self.read(section="history")
        self.assertEqual(history["counts"]["reboot"],1)
        self.assertEqual([r["id"] for r in history["rows"] if r["source"]=="reboot"],["sent"])
        self.context["admin"] = False
        self.assertNotIn("reboot",self.read(section="history")["counts"])

    def test_registration_role_and_owner_boundaries_are_applied_without_browser_filter(self):
        manager = HangInvestigationManager(self.root, clock=lambda: self.now)
        for i, slot in enumerate(("WLC-1", "WLC-2", "WLC-9")):
            manager.register_manual_report(physical_ap_id=self.view.ap_index[self.view.rows[i]["id"]],
                                           ap_name="AP-"+slot, owner_wlc_id=slot)
        context = {"registered_controllers": ("WLC-1","WLC-2"), "device_roles": {"WLC-2":"mm"}}
        url = f"/api/incidents/cases?section=current&page=1&start={self.now-3600}&end={self.now+1}"
        _, body = read_query(urlsplit(url), self.view, None, incident_context=self.context, rf_context=context)
        self.assertEqual([r["controller"] for r in body["rows"]], ["WLC-1"])
        _, body = read_query(urlsplit("/api/incidents/targets?kind=wlc&page=1"), self.view, None,
                             incident_context=self.context, rf_context=context)
        self.assertEqual([r["id"] for r in body["rows"]], ["WLC-1"])
        with patch("awqm.incident_workspace._hang", return_value=[dict(
                id="retired", physical=self.pid, controller=None, started=self.now-5, updated=self.now)]):
            self.assertFalse(self.read(controller="WLC-1", query="retired")["rows"])

    def test_real_voc_action_and_availability_with_distinct_site_names(self):
        from awqm.ap_stability_detector import evaluate
        store = self.view.store.stability
        store.configure({"enabled":True,"scopes":[{"site":"East","scope":"A","controllers":["WLC-1"],
                        "skew":30,"uptime_verified":True}]}, version=0, now=self.now-120, actor="test", reason="sample")
        uid = "East:"+self.pid.split(":",1)[1]
        with store.write() as tx:
            for stamp,state in [(self.now-90,"UP"),(self.now-30,"DOWN")]:
                evaluate(tx,[dict(uid=uid, at=stamp, site="East", scope="A", state=state,
                         name="TEST-AP-0001", controller="WLC-1", group="A", deadline=stamp+90, interval=60,
                         db_flags="",active_flags="",uptime_source="database",uptime_verified=True,uptime=None)],stamp)
            item = tx.rows("incidents")[0]
            tx.put("inspections", "assigned", dict(uid=uid, at=self.now-20, state="working",
                   assignee="operator-1", note="private-note", linked=[item["key"]]))
            tx.put("incidents", item["key"], {**item, "inspection":"assigned"})
        manager = HangInvestigationManager(self.root, clock=lambda: self.now)
        # Original AP detail sends an opaque Radio handle.
        handle = self.view.rows[0]["id"]
        report = manager.register_manual_report(physical_ap_id=handle, ap_name="TEST-AP-0001",
                                               owner_wlc_id="WLC-1")
        manager.approve_and_queue(report["incident_id"], physical_ap_id=handle, ap_name="TEST-AP-0001",
                                  owner_wlc_id="WLC-1")
        body = self.read()
        self.assertEqual((body["targets"], body["total"]), (1,2))
        records = {r["source"]:r for r in body["rows"]}
        self.assertEqual(records["hang_v15"]["action"], "QUEUED")
        self.assertTrue(records["hang_v15"]["working"])
        task = self.read(notes=True)["rows"][0]
        self.assertEqual((task["assignee"],task["action"]), ("operator-1","working"))
        self.assertNotIn("private-note",json.dumps(task))
        self.assertNotIn("02:00:",json.dumps(body))
        self.context["admin"]=False
        hidden = self.read(kind="availability")["rows"][0]
        self.assertIsNone(hidden["assignee"])
        self.assertIsNone(hidden["target"])
        self.assertNotIn("TEST-AP",hidden["name"])
        self.assertFalse(self.read(kind="availability",notes=True)["rows"])

    def test_scope_change_does_not_attach_another_wlcs_action_or_note(self):
        manager = HangInvestigationManager(self.root, clock=lambda: self.now)
        manager.register_manual_report(physical_ap_id=self.pid, ap_name="TEST-AP-0001", owner_wlc_id="WLC-1")
        self.context["focus"] = lambda _: ({(self.pid,"WLC-2")}, {(self.pid,"WLC-2")})
        self.assertFalse(self.read(notes=True)["rows"])
        self.assertFalse(self.read(focus=True)["rows"])
        self.context["focus"] = lambda _: ({(self.pid,"WLC-1")}, {(self.pid,"WLC-1")})
        row = self.read(notes=True, focus=True)["rows"][0]
        self.assertTrue(row["noted"])

    def test_sent_action_does_not_reveal_resolution_after_exclusive_end(self):
        with closing(sqlite3.connect(self._action_fixture())) as db, db:
            db.execute("CREATE TABLE control_actions(request_id,owner_wlc_id,ap_name,state,sent_at,resolved_at,ap_mac)")
            db.execute("INSERT INTO control_actions VALUES (?,?,?,?,?,?,?)", (
                "sent","WLC-1","TEST-AP-0001","RESOLVED",self.now-20,self.now+2,self.pid.split(":",1)[1]))
        record = self.read(section="history")["rows"][0]
        self.assertEqual((record["state"], record["updated"], record["ended"]), ("SENT", self.now-20, None))
        self.assertEqual(record["target"], self.view.token("obs-ap\0"+self.pid))
        self.assertNotIn("02:00:", json.dumps(record))

    def test_duplicate_names_do_not_join_other_radios_or_confuse_comparison(self):
        from awqm.v15_api import V15Services
        radio = self.view.rows[0]
        original, other = (self.view.index[r["id"]] for r in self.view.rows[:2])
        with self.view.incidents.transaction() as db:
            for idx in range(53):
                # First 52 rows all match the displayed name but belong to
                # another AP. The selected AP was renamed after its incident.
                db.execute("INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    f"{idx:032x}", original if idx == 52 else other, str(idx),
                    "older-label" if idx==52 else radio["ap_name"], "WLC-1", "5GHz",
                    self.now-90, self.now-idx-5, self.now-89, None, "PERSISTENT", 1, "{}"))
        report = run_manual_investigation(self.view, target_kind="radio", target_id=radio["id"],
                                          start=self.now-3600, end=self.now+1)
        self.assertEqual([r["incident_id"] for r in report["related_incidents"]], [f"{52:032x}"])
        detail = self.view.incident_detail(f"{52:032x}")
        token = self.view.token("obs-ap\0"+self.pid)
        self.assertEqual(detail["comparison_ap"],token)
        self.assertNotIn("02:00:",json.dumps(detail))
        svc = V15Services(self.root, self.view.store.root, clock=lambda:self.now)
        self.addCleanup(svc.close)

        def compare(handle, controller="WLC-1", export=""):
            path = "/api/v15/comparison"+export+"?scope=ap&physical_ap_id="+handle
            return svc.read_rf(urlsplit(path+"&t_utc="+str(self.now-5)+"&controller="+controller),
                               self.view, {"registered_controllers":("WLC-1","WLC-2")})

        result = compare(token)
        self.assertEqual(result["nearest_sample"]["ap_name"],radio["ap_name"])
        self.assertEqual(result["nearest_sample"]["physical_ap_id"],token)
        self.assertNotIn("02:00:",json.dumps(result))
        self.assertNotIn(b"02:00:00:",compare(token, export="/export.html")[2])
        self.assertEqual(compare(token,"WLC-2")["reason"],"target_unavailable")
        self.assertEqual(compare("f"*32)["reason"],"target_unavailable")
        with self.assertRaises(ValueError):
            compare("f"*32,export="/export.xlsx")
        with self.assertRaises(ValueError):
            compare("")

    def test_common_causes_use_full_scoped_index_not_an_unfiltered_first_page(self):
        from awqm.v15_api import V15Services
        svc = V15Services(self.root, self.view.store.root, clock=lambda:self.now)
        self.addCleanup(svc.close)
        for item in self.view.rows[:2]:
            svc.hang_investigations.register_manual_report(physical_ap_id=item["id"], ap_name=item["ap_name"],
                                                           owner_wlc_id="WLC-1")
        svc.hang_investigations.register_manual_report(physical_ap_id=self.view.rows[2]["id"],
                                                       ap_name="other-group",owner_wlc_id="WLC-3")
        # Two Radios belonging to the same AP are a single candidate.
        with self.view.incidents.transaction() as db:
            for idx in range(3):
                pid = self.view.ap_index[self.view.rows[idx//2]["id"]]
                db.execute("INSERT INTO rf_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    f"{idx:032x}", pid+":"+str(idx%2), str(idx), "AP-RF", "WLC-1", "5GHz",
                    self.now-90, self.now-5, self.now-89, None, "PERSISTENT", 1, "{}"))
        ctx = {"registered_controllers":("WLC-1","WLC-2","WLC-3"),
               "display_groups":{s:{"id":"east","type":"cluster"} for s in ("WLC-1","WLC-2")}}
        def read(query):
            return common_causes(urlsplit("/api/v15/common-cause?"+query), self.view, self.context,
                                 ctx, svc.area_store.build_batch_resolver())
        data = read("cluster_group=east")
        self.assertTrue(data["complete"])
        by_kind = {c["symptom_group"]:c for c in data["clusters"] if c["dimension"]=="same_wlc"}
        self.assertEqual(by_kind["rf_quality"]["affected_ap_count"],2)
        self.assertEqual(len(by_kind["rf_quality"]["incident_ids"]),3)
        self.assertEqual(by_kind["access_hang"]["affected_ap_count"],2)
        self.assertNotIn("other-group",json.dumps(data))
        self.assertNotIn("02:00:",json.dumps(data))
        self.assertFalse(read("cluster_group=east&controller=WLC-3")["available"])
        with patch("awqm.incident_workspace._hang", side_effect=sqlite3.OperationalError("fixture")):
            self.assertEqual(read("cluster_group=east")["failed"],["hang"])

    def test_focus_membership_excludes_old_and_unrelated_episodes_before_paging(self):
        clock = [self.now-100]
        store = APFocusHistory(self.root/"focus.db", lambda:clock[0])
        for i in range(55):
            row = store.track(f"{i:064x}", "event-"+str(i), "", "5GHz",
                              controller="WLC-1" if i < 2 else "WLC-2")
            clock[0] += 1
            store.finish(row["id"])
        rows = store.list(ended=True, windows=(("WLC-1", self.now-99,self.now+1),))
        self.assertEqual([r["label"] for r in rows["rows"]],["event-1"])
        self.assertFalse(rows["has_next"])
        self.assertFalse(store.list(ended=True,windows=())["rows"])

    def test_legacy_report_before_hang_observation_has_only_a_current_owner(self):
        from awqm.hang_store import HangStore
        ledger = HangStore(self.view.store,clock=lambda:self.now)
        report = ledger.operator_action({"request_id":"voc","action_type":"REPORT","ap_key":self.pid,
                                         "symptom_type":"DATA_STALL","note":"private-note"},actor="test")
        def read(section, controller):
            url=f"/api/incidents/cases?section={section}&page=1&start={self.now-3600}&end={self.now+1}"
            return read_query(urlsplit(url+"&controller="+controller),self.view,None,
                              incident_context=self.context,
                              rf_context={"registered_controllers":("WLC-1","WLC-2")})[1]
        data = read("current","WLC-1")
        self.assertEqual((data["reported"], data["confirmed"]), (1,0))
        self.assertEqual(data["rows"][0]["owner_basis"], "current_radio")
        self.assertEqual(data["rows"][0]["id"],report["incident_id"])
        self.assertNotIn("private-note",json.dumps(data))
        self.assertFalse(read("history","WLC-1")["rows"])
        self.assertFalse(read("current","WLC-2")["rows"])
        self.view.clock=lambda:self.now+21
        self.assertFalse(read("current","WLC-1")["rows"])

    def _action_fixture(self):
        root = self.root/"control"
        root.mkdir(exist_ok=True)
        return root/"control-ledger.db"
