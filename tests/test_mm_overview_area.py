"""Desktop management membership, separate from operational LC and history."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from threading import Event
import sqlite3
import unittest
from unittest.mock import patch

from awqm.cli_command_keys import MM_QUERY
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.device_profiles import DeviceProfile, ProfileStorageUnavailable, Profiles
from awqm.mm_collection import Grant, MMCollection, SWITCHES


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
        [superseded]=project_overview_groups(
            group,[{**allowed[0],"mm_live_area_at":None},allowed[1]],now=103)
        self.assertEqual(superseded["state"],"last_confirmed")
        self.assertEqual(superseded["manager_proofs"][0]["wlc_states"],{})
        self.assertNotIn("role",superseded["manager_proofs"][0])
        [late]=project_overview_groups(group,allowed,now=120)
        self.assertNotIn("role",late["manager_proofs"][0])
        [narrow]=project_overview_groups(group,allowed[1:],now=103)
        self.assertEqual((narrow["manager_proofs"],narrow["confirmed_at"]),([],None))

    def test_collector_counts_down_and_proves_only_approved_omission(self):
        def observe(manager, approved, report, stamp):
            header = ["All Switches", "------------", "IP Address          Type          Status",
                      "----------          ----          ------"]
            records = [(manager.host,"conductor","UP"),*report]
            raw = "\n".join([*header, *[f"{ip:20}{role:14}{state}" for ip,role,state in records],
                               f"Total Switches: {len(records)}"])
            response = CliReply(raw, ReceiveEvidence(SWITCHES,source="ssh",sequence=1,received_bytes=len(raw),
                                                    prompt_status="matched",echo_status="matched"))
            calls = []
            def respond(name, **kwargs):
                calls.append((name,kwargs["target"]))
                return response
            mm = MMCollection(records={SWITCHES:{}})
            grant = Grant(SWITCHES,180,tuple(approved),stamp+50,manager.host)
            self.assertFalse(mm.run(grant,SimpleNamespace(run_response=respond),wall=lambda:stamp,clock=lambda:0))
            self.assertEqual(calls, [(SWITCHES,MM_QUERY)])
            self.assertTrue(self.p.record_management_roster(manager,mm.area_roster,Event(),now=stamp+1))

        hosts = [d.host for d in self.wlcs]
        records = [(address,"MD","DOWN" if i==0 else "UP") for i,address in enumerate(hosts)]
        observe(self.a,hosts,records,100)
        observe(self.b,hosts,records,103)
        observe(self.b,hosts[:-1],records[:-2],105)
        [group] = self.p.management_overview_groups(now=107)
        self.assertEqual(group["state"], "conflict")
        self.assertEqual(group["confirmed_at"], 103)
        self.assertIn(self.wlcs[0].id,group["wlc_ids"])
        proofs = {p["id"]:p["wlc_states"] for p in group["manager_proofs"]}
        self.assertEqual(proofs[self.a.id][self.wlcs[0].id], "down")
        self.assertEqual(proofs[self.b.id][self.wlcs[-2].id], "omitted")
        self.assertNotIn(self.wlcs[-1].id, proofs[self.b.id])

    def test_failed_manager_write_rolls_back_assignment_and_live_cache(self):
        from awqm import management_areas as areas
        original = areas.save_overview_manager
        def save_then_fail(db, **fields):
            original(db, **fields)
            raise sqlite3.OperationalError("synthetic writer failure")
        with patch.object(areas, "save_overview_manager", side_effect=save_then_fail):
            with self.assertRaises(ProfileStorageUnavailable):
                self.publish(self.a,100)
        self.assertEqual(self.p.management_areas(), {})
        self.assertEqual(self.p.management_overview_groups(now=102), ())
        self.assertTrue(self.publish(self.a,100))
        self.assertEqual(self.p.management_overview_groups(now=102)[0]["manager_ids"],[self.a.id])

    def test_enrolled_key_replacement_cannot_make_late_collector_capture_current(self):
        hosts = [d.host for d in self.wlcs]
        current = "SHA256:" + "A"*43
        previous = "SHA256:" + "E"*43
        with self.p._database() as db:
            db.execute("INSERT INTO ssh_host_keys VALUES(?,22,?)",(self.a.host,current))
        cap = {"members":hosts,"observed_at":100,"valid_until":120,"source_fingerprint":previous}
        self.assertFalse(self.p.record_management_roster(self.a,cap,Event(),now=102))
        self.assertEqual(self.p.management_areas(),{})
        cap["source_fingerprint"] = current
        self.assertTrue(self.p.record_management_roster(self.a,cap,Event(),now=102))
        self.assertTrue(self.p.management_overview_groups(now=103))
        with self.p._database() as db:
            db.execute("UPDATE ssh_host_keys SET fingerprint=? WHERE host=?", (previous,self.a.host))
        fresh = Profiles(self.root)
        self.assertFalse(fresh.management_overview_groups(now=103))
        self.assertTrue(fresh.management_areas())  # Existing WLC history not rewritten.
        self.assertFalse(self.p.record_management_roster(self.a,{**cap,"observed_at":104},Event(),now=105))
        # An old MM profile cannot claim its slot after it has been reassigned.
        self.p.remove(self.a.id)
        new = DeviceProfile(self.a.id,"192.0.2.90","fixture")
        self.p.save(new,"",False)
        self.p.set_device_role(new,"mm")
        self.assertFalse(self.p.record_management_roster(self.a,cap,Event(),now=106))

    def test_bad_optional_timestamp_does_not_remove_existing_view_scope(self):
        self.publish(self.a,100)
        with self.p._database() as db:
            db.execute("UPDATE management_overview_managers SET observed_at='bad-proof'")
        self.assertFalse(self.p.management_overview_groups(now=105))
        self.assertEqual(set(self.p.management_areas()), {w.id for w in self.wlcs})
