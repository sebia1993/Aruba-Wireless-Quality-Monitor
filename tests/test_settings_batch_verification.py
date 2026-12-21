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
        self.states[profile.id]={"profile":profile,"running":False,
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
                self.device.dispatch({"action":action,"id":self.ids[0]})
        self.device.dispatch({"action":"start_all"})
        self.assertEqual(self.device.monitor.requests[-1],("WLC-1",False))

    def test_reject_wrong_scope_stale_revision_duplicate_and_service_owner(self):
        for payload in ({**self.command,"ids":["WLC-1"]},
                        {**self.command,"ids":[self.ids[0]]*2},
                        {**self.command,"revision":self.command["revision"]-1}):
            with self.assertRaises(ValueError):
                self.device.dispatch(payload)
        self.device.service_status=lambda:"running"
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
