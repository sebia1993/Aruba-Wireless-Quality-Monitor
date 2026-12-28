"""Exact staging, registration safety and sequential review using synthetic fixtures."""
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from awqm.device_profiles import Profiles
from tools.desktop_http_fixture import Monitor, server


class ReviewMonitor(Monitor):
    def inspect_registration(self, profile, password):
        assert password=="fixture-only-password"
        self.requests.append(("review",profile.id))
        answer=Future()
        denied=profile.host.endswith(".4")
        observed={"192.0.2.2":"mm"}.get(profile.host)
        key = "SHA256:"+"A"*43
        if not denied:
            with self.profiles._database() as db:
                db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           (profile.host,key))
        self.states[profile.id]={"profile":profile,"running":False,"registration_fingerprint":key,
            "registration_authenticated":not denied,"role_check":{"observed":observed,
            "reason":"verified" if observed else "mapping_unavailable"}}
        answer.set_result("auth_failed" if denied else "success")
        return answer


class Staging(unittest.TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        fixture=server(self.root,monitor_factory=ReviewMonitor)
        _,_,self.device=fixture.__enter__()
        self.addCleanup(fixture.__exit__,None,None,None)
        self.device.dispatch({"action":"configure","username":"fixture","password":"fixture-only-password",
                              "remember":False,"hosts":["192.0.2.1"]})
        start=self.device.observation_scope_revision
        self.ids=[r["id"] for r in self.device.dispatch({"action":"stage_device_batch",
            "raw":"192.0.2.1\t192.0.2.2,192.0.2.3\n192.0.2.4\n192.0.2.5","revision":start})["added"]]
        self.command={"action":"verify_device_batch","ids":self.ids,"revision":start+1}
        self.assertFalse(self.device.monitor.requests)

    def test_auth_rejection_leaves_rest_untouched_and_reviews_remain_collection_ineligible(self):
        self.device.dispatch(self.command)
        limit=monotonic()+5
        while self.device.batch is not None and monotonic()<limit:sleep(.005)
        self.assertIsNone(self.device.batch)
        results=Profiles(self.root).device_batch_reviews()
        self.assertEqual([results[i]["state"] for i in self.ids],
                         ["verified_mm","role_unknown","auth_failed","not_attempted"])
        self.assertEqual(self.device.monitor.requests,[("review",i) for i in self.ids[:3]])
        for action in ("test_one","preflight_one","retry_collection"):
            with self.assertRaises(ValueError):
                guard = {"selection_token":self.device._selection_guard()} if action!="retry_collection" else {}
                self.device.dispatch({"action":action,"id":self.ids[0],**guard})
        self.device.dispatch({"action":"start_all"})
        self.assertEqual(self.device.monitor.requests[-1],("WLC-1",False))

    def test_reject_wrong_scope_stale_revision_duplicate_and_paused_collection(self):
        for payload in ({**self.command,"ids":["WLC-1"]},
                        {**self.command,"ids":[self.ids[0]]*2},
                        {**self.command,"revision":self.command["revision"]-1}):
            with self.assertRaises(ValueError):
                self.device.dispatch(payload)
        self.device._paused_targets=("WLC-1",)
        with self.assertRaises(ValueError):
            self.device.dispatch(self.command)
        self.assertFalse(self.device.monitor.requests)

    def test_account_revision_compare_and_set(self):
        p=self.device.profiles
        target=p.list()[1]
        guard,_=p.device_batch_credential(target)
        p.configure_shared("fixture","changed-fixture-password",False,[x.host for x in p.list()])
        self.assertFalse(p.record_device_batch_review(target,guard,"verified_mm"))
        self.assertEqual(p.device_batch_reviews()[target.id]["state"],"not_attempted")

    def test_stop_cancels_inflight_and_remaining(self):
        held=Future()
        with patch.object(self.device.monitor,"inspect_registration",return_value=held) as probe:
            self.device.dispatch(self.command)
            self.device.dispatch({"action":"stop_all"})
            held.set_result("success")
            self.assertIsNone(self.device.batch)
            self.assertEqual(probe.call_count,1)
        self.assertTrue(all(r["state"]=="not_attempted" for r in self.device.profiles.device_batch_reviews().values()))

    def test_legacy_verify_start_only_reviews_and_retry_skips_confirmed_devices(self):
        device=self.device
        old=device.profiles.list()[0]
        device.monitor.states[old.id]={"profile":old,"running":True}
        device.dispatch({**self.command,"action":"verify_start_device_batch"})
        limit=monotonic()+5
        while device.batch is not None and monotonic()<limit:sleep(.005)
        self.assertIsNone(device.batch)
        first,unknown,denied,untouched=self.ids
        self.assertEqual(device.monitor.requests,[("review",first),("review",unknown),("review",denied)])
        self.assertTrue(device.monitor.state(old.id)["running"])
        self.assertFalse(device.monitor.state(first)["running"])
        review=device.profiles.device_batch_reviews()
        self.assertEqual([review[k]["state"] for k in self.ids],
                         ["verified_mm","role_unknown","auth_failed","not_attempted"])
        with self.assertRaises(ValueError):
            device.dispatch(self.command)
        device.dispatch({**self.command,"ids":[denied]})
        limit=monotonic()+5
        while device.batch is not None and monotonic()<limit:sleep(.005)
        self.assertEqual(device.monitor.requests,[("review",first),("review",unknown),("review",denied),
                                                  ("review",denied)])

    def test_no_admission_if_authenticated_key_no_longer_enrolled(self):
        p=self.device.profiles
        profile=p.list()[1]
        proof="SHA256:"+"A"*43
        guard,_=p.device_batch_credential(profile)
        self.assertTrue(p.record_device_batch_review(profile,guard,"verified_mm"))
        with p._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                       (profile.host,"SHA256:"+"B"*43))
        self.assertFalse(p.admit_device_batch(profile,guard,"mm",proof))
        self.assertIn(profile.id,p.device_batch_reviews())

    def test_ten_device_batch_starts_only_three_explicitly_selected_verified_devices(self):
        class Ten(Monitor):
            def start(self, profile, password, *, probe=False, preflight=False, startup=None):
                assert password=="fixture-only-password" and not probe
                self.requests.append((profile.id,False))
                self.states[profile.id]={"profile":profile,"running":True,"_startup_id":startup.id,
                                         "_startup_authenticated":True,"_startup_first_at":1700000000}
                result=Future();result.set_result("success")
                return result
            def inspect_registration(self, profile, password):
                self.requests.append(("review",profile.id))
                n=int(profile.host.rsplit(".",1)[1])
                result=Future()
                if n==20:
                    result.set_result("unreachable")
                    return result
                key="SHA256:"+"A"*43
                with self.profiles._database() as db:
                    db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                               (profile.host,key))
                role=None if n==19 else "mm" if n==11 else "wlc"
                self.states[profile.id]={"profile":profile,"running":False,
                    "registration_authenticated":True,"registration_fingerprint":key,
                    "role_check":{"observed":role,"reason":"verified" if role else "mapping_unavailable"}}
                result.set_result("success")
                return result
        with server(self.root/"ten",monitor_factory=Ten) as (_,_,devices):
            devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only-password",
                              "remember":False,"hosts":["192.0.2.1"]})
            ids=[row["id"] for row in devices.dispatch({"action":"stage_device_batch",
                "raw":"\n".join(f"192.0.2.{n}" for n in range(11,21)),
                "revision":devices.observation_scope_revision})["added"]]
            devices.dispatch({"action":"verify_start_device_batch","ids":ids,
                              "revision":devices.observation_scope_revision})
            deadline=monotonic()+5
            while devices.batch is not None and monotonic()<deadline:sleep(.005)
            self.assertIsNone(devices.batch)
            self.assertEqual(len(devices.profiles.list())-1,10)
            self.assertFalse(any(devices.monitor.state(i).get("running") for i in ids))
            request = {"action":"start_selected","ids":ids[:3],"revision":devices.observation_scope_revision}
            self.assertEqual([r["state"] for r in devices.profiles.device_batch_reviews().values()].count("verified_wlc"),7)
            for invalid in ([ids[0],ids[-1]], [ids[0],ids[0]], [], [ids[8]]):
                with self.assertRaises(ValueError):
                    devices.dispatch({**request,"ids":invalid})
            with self.assertRaises(ValueError):
                devices.dispatch({**request,"revision":request["revision"]-1})
            self.assertEqual(devices.dispatch(request)["start_state"],"starting")
            deadline=monotonic()+5
            while (devices.startup.pending() or devices.batch is not None) and monotonic()<deadline:sleep(.005)
            progress=devices.startup.status()["startup"]
            self.assertEqual(progress["phase"],"complete",progress)
            self.assertEqual(progress["first_results"],3)
            self.assertEqual([r["id"] for r in progress["targets"]],ids[:3])
            self.assertEqual([r["role"] for r in progress["targets"]],["mm","wlc","wlc"])
            self.assertEqual([slot for slot in ids if devices.monitor.state(slot).get("running")],ids[:3])
            self.assertEqual(devices.monitor.requests,[("review",i) for i in ids]+[(i,False) for i in ids[:3]])
            self.assertEqual(set(devices.profiles.device_batch_reviews()),set(ids[3:]))
            self.assertEqual([devices.profiles.device_batch_reviews()[slot]["state"] for slot in ids[-2:]],
                             ["role_unknown","unreachable"])
            self.assertNotIn("SHA256",repr(progress))
            self.assertNotIn("fixture-only-password",repr(progress))


class FirstStaging(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        fixture=server(self.root,monitor_factory=ReviewMonitor)
        _,_,self.device=fixture.__enter__()
        self.addCleanup(fixture.__exit__,None,None,None)
        self.command={"action":"stage_first_device_batch","raw":"192.0.2.2, 192.0.2.3",
                      "revision":self.device.observation_scope_revision,"remember":False,
                      "username":"fixture","password":"fixture-only-password"}

    def test_account_and_pending_rows_are_registered_together_without_implicit_login(self):
        try:
            reply=self.device.dispatch(self.command)
        except ValueError as exc:
            self.fail("First-run registration operation did not accept a new valid batch: "+str(exc))
        self.assertEqual(reply["revision"],self.command["revision"]+1)
        self.assertEqual({r["state"] for r in reply["added"]},{"not_attempted"})
        self.assertNotIn(self.command["password"],repr(reply))
        self.assertFalse(self.device.monitor.requests)
        rows=self.device.profiles.list()
        self.assertEqual([p.host for p in rows],["192.0.2.2","192.0.2.3"])
        self.assertEqual(self.device.profiles.shared_credentials(),("fixture","fixture-only-password",False))
        disk=Profiles(self.root)
        self.assertEqual(disk.shared_credentials(),("fixture","",False))
        self.assertEqual(set(disk.device_batch_reviews()),{p.id for p in rows})
        self.device.dispatch({"action":"start_all"})
        self.assertFalse(self.device.monitor.requests)
        with self.assertRaises(ValueError):
            self.device.dispatch({**self.command,"revision":self.device.observation_scope_revision,
                                  "username":"different"})
        self.assertEqual(self.device.profiles.shared_credentials(),("fixture","fixture-only-password",False))

    def test_invalid_input_paused_collection_and_stale_revision_cannot_prepare_account(self):
        for proposed in ({**self.command,"raw":"192.0.2.2, nowhere"},
                         {**self.command,"password":""},
                         {**self.command,"revision":self.command["revision"]+1}):
            with self.assertRaises(ValueError):
                self.device.dispatch(proposed)
        self.device._paused_targets=("WLC-1",)
        with self.assertRaises(ValueError):
            self.device.dispatch(self.command)
        self.assertEqual(self.device.profiles.shared_credentials(),("","",False))
        self.assertFalse(self.device.profiles.list())
        self.assertFalse(self.device.monitor.requests)

    def test_credential_protection_failure_cannot_persist_profiles_or_account(self):
        from awqm import dpapi
        with patch.object(dpapi,"protect",side_effect=dpapi.DPAPIError("synthetic protection failure")) as protect:
            with self.assertRaises(dpapi.DPAPIError):
                self.device.dispatch(dict(self.command,remember=True))
            self.assertEqual(protect.call_count,1)
        self.assertEqual(self.device.profiles.shared_credentials(),("","",False))
        self.assertFalse(self.device.profiles.list())
        self.assertFalse(self.device.monitor.requests)
        self.assertEqual(self.device.observation_scope_revision,self.command["revision"])

    def test_failed_device_insert_rolls_back_already_written_account(self):

        with self.device.profiles._database() as db:
            db.execute("""CREATE TRIGGER reject_fixture BEFORE INSERT ON profiles
                          WHEN new.host='192.0.2.3'
                          BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END""")
        with self.assertRaisesRegex(ValueError,"이미 등록"):
            self.device.dispatch(self.command)
        self.assertFalse(self.device.profiles.list())
        self.assertFalse(self.device.profiles.device_batch_reviews())
        self.assertEqual(self.device.profiles.shared_credentials(),("","",False))
        self.assertEqual(self.device.observation_scope_revision,self.command["revision"])
        self.assertFalse(self.device.monitor.requests)
