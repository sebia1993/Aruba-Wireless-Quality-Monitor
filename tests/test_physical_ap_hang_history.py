"""The AP detail history is a scoped display, not an investigation action."""
from contextlib import closing
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.parse import urlencode, urlsplit

from awqm.hang_investigation import HangInvestigationManager
from awqm.hang_web import read_physical_incidents, scoped_incident_action


class CachedPublication:
    anchor = "a" * 32
    ap = "b" * 32

    def __init__(self):
        self.lock = threading.RLock()
        self.rows = [{"id": self.anchor, "controller": "WLC-1", "freshness": "observed"}]
        self.ap_index = {self.anchor: "fixture-ap"}
        self.available = True

    def current_physical_alias_target(self, anchor):
        return self.ap_index.get(anchor) if self.available else None

    def token(self, key):
        return self.ap if key == "obs-ap\0fixture-ap" else "f" * 32


class PhysicalHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manager = HangInvestigationManager(self.tmp.name)
        self.view = CachedPublication()
        with closing(self.manager._connect()) as db:
            for key, owner, count in [(self.view.ap,"WLC-1",10), (self.view.ap,"WLC-2",1), ("c"*32,"WLC-1",1)]:
                for n in range(count):
                    db.execute("""INSERT INTO hang_incidents_v15
                        (incident_id,physical_ap_id,ap_name,owner_wlc_id,owner_wlc_ip,origin,channel,symptom_type,recorded_at,updated_at,note)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (f"{owner}/{key[0]}/{n}",key,"same AP name",owner,"192.0.2.1","manual","voc","join_fail",n,n,"private note"))
            db.commit()

    def fetch(self, **kwargs):
        fields = {"anchor":self.view.anchor,"physical_ap_id":self.view.ap,"owner_wlc_id":"WLC-1",**kwargs}
        return read_physical_incidents(urlsplit("/api/v15/hang/incidents?"+urlencode(fields)),self.view,self.manager,
                                       allowed_owners={"WLC-1"})

    def test_pages_and_display_only_projection(self):
        status, page = self.fetch()
        self.assertEqual(status,200)
        self.assertTrue(page["has_next"])
        self.assertEqual(len(page["rows"]),8)
        self.assertEqual(set(page["rows"][0]),{"incident_id","channel","symptom_type","state","recorded_at"})
        self.assertEqual([row["recorded_at"] for row in page["rows"]],list(range(9,1,-1)))
        status, page = self.fetch(offset=8)
        self.assertEqual(status,200)
        self.assertFalse(page["has_next"])
        self.assertEqual([row["recorded_at"] for row in page["rows"]],[1,0])

    def test_old_radio_report_and_current_token_share_only_verified_owner(self):
        sibling = "d" * 32
        self.view.ap_index[sibling] = "fixture-ap"
        self.view.rows.append({"id":sibling, "controller":"WLC-1", "freshness":"observed"})
        def register(key, owner):
            return self.manager.register_manual_report(physical_ap_id=key, owner_wlc_id=owner,
                ap_name="same AP name", note="private report", symptom_type="comm_stall")
        old = register(sibling, "WLC-1")
        outside = register(sibling, "WLC-2")
        other = register("c"*32, "WLC-1")
        self.assertNotEqual(old["incident_id"], outside["incident_id"])
        status, page = self.fetch()
        self.assertEqual(status, 200)
        self.assertEqual(page["rows"][0]["incident_id"], old["incident_id"])
        self.assertNotIn("private report", str(page))
        self.assertNotIn(sibling, str(page))
        self.assertEqual(len(self.fetch(offset=8)[1]["rows"]), 3)

        def action(incident):
            return scoped_incident_action(self.view, self.manager, {
                "anchor":self.view.anchor, "physical_ap_id":self.view.ap, "owner_wlc_id":"WLC-1",
                "incident_id":incident["incident_id"]})
        self.assertEqual(action(old)["physical_ap_id"], sibling)
        self.assertIsNone(action(outside))
        self.assertIsNone(action(other))
        self.view.rows[-1]["controller"] = "WLC-2"
        self.assertIsNone(action(old))
        self.assertEqual(self.fetch()[0], 409)
        self.assertFalse(self.manager.list_investigations())

    def test_current_reading_required(self):
        self.view.available = False
        self.assertEqual(self.fetch()[0],409)

    def test_owner_conflict_returns_no_records(self):
        second = "d" * 32
        self.view.ap_index[second] = "fixture-ap"
        self.view.rows.append({"id":second,"controller":"WLC-2","freshness":"observed"})
        self.assertEqual(self.fetch(),(409,{"error":"hang_ap_scope_unverified"}))
