"""Desktop management membership, separate from operational LC and history."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from awqm.device_profiles import Profiles


class OverviewArea(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Profiles(self.root)
        self.p.configure_shared("fixture", "fixture-only", False, [f"192.0.2.{n}" for n in range(1,11)])
        self.a,self.b,*self.wlcs = self.p.list()
        for manager in (self.a,self.b):
            self.p.set_device_role(manager,"mm")

    def publish(self, manager, at, included=None):
        hosts = [d.host for d in self.wlcs]
        rows = hosts if included is None else included
        return self.p.record_management_roster(manager,
            {"members":rows,"approved":hosts,"observed_at":at,"valid_until":at+20,
             "states":{k:"UP" for k in rows}},Event(),now=at+1)

    def test_restart_reopens_one_group_with_both_attested_managers(self):
        self.assertTrue(self.publish(self.a,100))
        self.assertTrue(self.publish(self.b,101))
        [live] = self.p.management_overview_groups(now=103)
        self.assertEqual(live["state"], "confirmed")
        [restored] = Profiles(self.root).management_overview_groups(now=103)
        self.assertEqual(restored["id"],live["id"])
        self.assertEqual(set(restored["manager_ids"]),{self.a.id,self.b.id})
        self.assertEqual(set(restored["wlc_ids"]),{w.id for w in self.wlcs})
        self.assertEqual(restored["state"],"last_confirmed")
        self.assertEqual(restored["confirmed_at"],101)

    def test_disagreeing_complete_list_keeps_last_good_area_and_flags_only_omitted_device(self):
        self.publish(self.a,100)
        self.publish(self.b,101)
        self.publish(self.b,103,[d.host for d in self.wlcs[:-1]])
        [group]=self.p.management_overview_groups(now=105)
        self.assertEqual(group["state"],"conflict")
        self.assertEqual(group["confirmed_at"],101)
        proof=next(v for v in group["manager_proofs"] if v["id"]==self.b.id)
        self.assertEqual({k for k,v in proof["wlc_states"].items() if v=="omitted"},{self.wlcs[-1].id})
        self.p.set_device_role(self.b,"wlc")
        [after]=self.p.management_overview_groups(now=105)
        self.assertNotIn(self.b.id, after["manager_ids"])

    def test_legacy_membership_does_not_guess_a_manager_from_area_id(self):
        from awqm.management_areas import write_assignments
        w=self.wlcs[0]
        with self.p._database() as db:
            write_assignments(db,{"ma-"+self.a.id:{w.id}},{w.id:w.host})
        self.assertEqual(self.p.management_areas(),{w.id:"ma-"+self.a.id})
        self.assertEqual(self.p.management_overview_groups(now=100),())

    def test_projection_filters_before_emitting_metadata_and_requires_exact_live_role(self):
        from awqm.management_areas import project_overview_groups
        self.publish(self.a,100)
        self.publish(self.b,101)
        selected=self.wlcs[0].id
        group=self.p.management_overview_groups(now=103)
        allowed=[{"id":self.a.id,"device_role":"mm","ssh_connection":{"status":"connected"},
                  "mm_details":{"show switches":{"observed_at":100,
                     "self_status":{"role":"conductor","valid_until":120}}}},
                 {"id":selected,"device_role":"wlc"}]
        [out]=project_overview_groups(group,allowed,now=103)
        self.assertEqual(out["manager_ids"],[self.a.id])
        self.assertEqual(out["confirmed_at"],100)
        proof=out["manager_proofs"][0]
        self.assertEqual(proof["wlc_states"],{selected:"up"})
        self.assertEqual(proof["role"],"conductor")
        [late]=project_overview_groups(group,allowed,now=120)
        self.assertNotIn("role",late["manager_proofs"][0])
        [narrow]=project_overview_groups(group,allowed[1:],now=103)
        self.assertEqual((narrow["manager_proofs"],narrow["confirmed_at"]),([],None))
