import json
import tempfile
import unittest
from threading import Event, Thread
from time import monotonic

from awqm.diagnostic_view import DiagnosticView
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store
from dataclasses import replace
from test_incidents import feed, observation


class GlobalSearchTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(work.name, mode="diagnostic")
        self.ledger = QualityLedger(self.store)
        self.incident = feed(self.store, self.ledger, 1000)["incident_id"]
        self.now = 1000
        self.view = DiagnosticView(self.store, lambda: self.now, incidents=self.ledger.incidents)
        self.client = dict(id="a"*32, ap_name="Demo", controller="w1", band="5GHz",
                           valid_until=1800, observed_at=999, health=80, snr=20, private="private-marker")
        self.publish()

    def publish(self, enabled=True):
        self.view.publish({}, client_views=[self.client], client_enabled=enabled)

    def test_admin_inventory_search_requires_current_anchor_approval_and_exact_values(self):
        from types import SimpleNamespace
        from awqm.aos8 import ControllerSnapshot
        from awqm.search_filters import inventory_search_claims
        ap="site:02:00:00:00:00:02"
        radio=replace(observation(1000),ap_id=ap,radio_id=ap+":0")
        self.store.save(radio)
        addr,group="192.0.2.15","fixture-private-group"
        inventory=dict(ip=addr, group=group, name=radio.ap_name,mac=radio.ap_id.split(":",1)[1])
        summary=dict(name=radio.ap_name,ip=addr,band=radio.band,channel=radio.channel,group=group,service=True)
        snap=ControllerSnapshot("w1",1000,[inventory],[dict(name=radio.ap_name,ip=addr,roles=["A"])],[summary],inventory_at=990,anchor_at=855,
            field_tag="tag",field_until=1700,field_connection="session:1")
        worker=SimpleNamespace(session=object(),instance_id="session",generation=1,
            field_approval=SimpleNamespace(tag="tag",approved_at=850),schedule=SimpleNamespace(paused=False))
        quality={radio.radio_id:dict(observed_at=1000,valid_until=1700,approval="tag")}
        def publish(s):
            claims=inventory_search_claims({"w1":s},{"w1":worker},self.now)
            self.view.publish({},[(radio.radio_id,1000)],quality=quality,inventory_claims=claims)
        publish(snap)
        def lookup(**kwargs):
            return self.view.page(**kwargs)
        result=lookup(inventory_ip=addr,ap_group=group)
        self.assertEqual(result["total"],1)
        self.assertNotIn(addr,json.dumps(result))
        self.assertNotIn(group,json.dumps(result))
        self.assertEqual(lookup(query=addr)["total"],0)
        self.assertEqual(lookup(ap_group=group[:-1])["total"],0)
        self.now=1006
        self.assertEqual(lookup(inventory_ip=addr)["total"],0)
        self.now=1000
        publish(replace(snap,radios=[dict(summary,group="other")]))
        self.assertEqual(lookup(ap_group=group)["total"],0)
        worker.generation=2
        publish(snap)
        self.assertEqual(lookup(inventory_ip=addr)["total"],0)

    def test_exact_client_rechecks_approval_and_publication_before_revealing_fields(self):
        token = self.client["id"]
        def lookup():
            return self.view.clients_page(size=1, token=token)["rows"]
        self.assertEqual(lookup(), self.view.clients_page("dem")["rows"])
        self.assertNotIn("private-marker", json.dumps(lookup()))
        self.assertFalse(self.view.clients_page(size=1, token="b"*32)["rows"])
        self.publish(enabled=False)
        self.assertEqual(lookup(), [])
        self.publish()
        self.now = 1021
        self.assertEqual(lookup(), [])
        self.client["valid_until"] = self.now
        self.publish()
        self.assertEqual(lookup(), [])

    def test_incident_search_uses_public_fields_and_literal_substrings(self):
        for query in ("dEm", "W1", "5GHz", self.incident[:12]):
            with self.subTest(query=query):
                result = self.view.incident_list(1, "all", 0, 1200, query=query)
                self.assertEqual([r["incident_id"] for r in result["rows"]], [self.incident])
        for query in ("02:00:00:00", "%", "_", "private-marker"):
            self.assertEqual(self.view.incident_list(1, "all", 0, 1200, query=query)["total"], 0)

    def test_incident_list_handles_brief_read_contention_but_not_long_writer(self):
        # Exercise an actual lock from another thread rather than reentering
        # the RLock on this thread. No fake database response or lock bypass.
        entered, release = Event(), Event()
        def hold():
            with self.store.lock:
                entered.set()
                release.wait(5)
        worker = Thread(target=hold, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            start = monotonic()
            with self.assertRaisesRegex(RuntimeError, "storage busy"):
                self.view.incident_list(1, "all", 0, 1200, query="Demo")
            self.assertLess(monotonic()-start, 3)
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        # Hold a short-lived competing read; the list must wait for it rather
        # than report an empty result or an immediate storage error.
        entered, release = Event(), Event()
        worker = Thread(target=hold, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            from threading import Timer
            timer = Timer(.05, release.set)
            timer.start()
            try:
                result = self.view.incident_list(1, "all", 0, 1200, query="Demo")
                self.assertEqual([r["incident_id"] for r in result["rows"]], [self.incident])
            finally:
                timer.cancel()
                timer.join()
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_exact_public_filters_apply_before_pagination_and_preserve_privacy(self):
        other = replace(observation(1000), radio_id="other:02:00:00:00:00:02:0",
                        ap_id="other:02:00:00:00:00:02", controller="w10", band="2.4GHz", channel=1)
        self.store.save(other)
        other_client = dict(self.client, id="b"*32, controller="w10", band="2.4GHz")
        self.view.publish({}, client_views=[other_client,self.client], client_enabled=True)
        for fn in (self.view.page,self.view.clients_page):
            with self.subTest(view=fn.__name__):
                result=fn("dem",size=1,controller="w1",band="5GHz")
                self.assertEqual(result["total"],1)
                self.assertEqual(result["rows"][0]["controller"],"w1")
                self.assertEqual(fn("dem",page=2,size=1,controller="w1",band="5GHz")["rows"],[])
                self.assertEqual(fn("",controller="w10",band="2.4GHz")["total"],1)
                self.assertEqual(fn("dem",controller="w1",band="2.4GHz")["total"],0)
                self.assertEqual(fn("dem",controller="w")["total"],0)
                self.assertNotIn("private-marker",json.dumps(result))
        for controller,band,total in (("w1","5GHz",1),("w10","5GHz",0),("w1","2.4GHz",0),("w","",0)):
            result=self.view.incident_list(1,"all",0,1200,query="Demo",size=1,controller=controller,band=band)
            self.assertEqual(result["total"],total)
            self.assertEqual([r["incident_id"] for r in result["rows"]],[self.incident] if total else [])
        for args in ({"controller":"w1' OR 1=1"},{"controller":"w"*65},{"band":"5"},{"band":None}):
            with self.subTest(args=args):
                for fn in (self.view.page,self.view.clients_page):
                    with self.assertRaises(ValueError):fn(**args)
                with self.assertRaises(ValueError):self.view.incident_list(1,"all",0,1200,**args)
        self.now=1021
        self.assertEqual(self.view.clients_page(controller="w1",band="5GHz")["total"],0)
        self.assertEqual(self.view.page(controller="w1",band="5GHz")["rows"][0]["freshness"],"stale_or_unconfirmed")

    def test_radio_freshness_filter_uses_public_state_before_pagination(self):
        original=observation(1000)
        other=replace(original,radio_id="other:02:00:00:00:00:02:0",
                      ap_id="other:02:00:00:00:00:02",controller="w10")
        self.store.save(other)
        self.view.publish({}, [(original.radio_id,1000)])
        recent=self.view.page("dem",size=1,freshness="observed")
        self.assertEqual(recent["total"],1)
        self.assertEqual(recent["rows"][0]["controller"],"w1")
        self.assertEqual(self.view.page("dem",page=2,size=1,freshness="observed")["rows"],[])
        stale=self.view.page("dem",size=1,freshness="stale_or_unconfirmed")
        self.assertEqual(stale["total"],1)
        self.assertEqual(stale["rows"][0]["controller"],"w10")
        self.assertEqual(self.view.page(controller="w1",band="5GHz",freshness="stale_or_unconfirmed")["total"],0)
        self.now=1020
        self.assertEqual(self.view.page(freshness="observed")["total"],1)
        self.now=1021
        self.assertEqual(self.view.page(freshness="observed")["total"],0)
        stale=self.view.page(size=1,freshness="stale_or_unconfirmed")
        self.assertEqual(stale["total"],2)
        self.assertEqual(stale["rows"][0]["risk_status"],"UNKNOWN")
        self.assertEqual(self.view.page(page=2,size=1,freshness="stale_or_unconfirmed")["rows"][0]["freshness"],"stale_or_unconfirmed")
        for invalid in ("down","normal","OBSERVED",None,[]):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                self.view.page(freshness=invalid)

    def test_radio_policy_filter_masks_expired_and_stale_before_pagination(self):
        original=observation(1000)
        other=replace(original,radio_id="other:02:00:00:00:00:02:0",
                      ap_id="other:02:00:00:00:00:02",controller="w10")
        self.store.save(other)
        quality={original.radio_id:dict(observed_at=1000,valid_until=1010,
                    status="PERSISTENT",score=20,approval="test",incident_id=self.incident)}
        self.view.publish({},[(original.radio_id,1000),(other.radio_id,1000)],quality=quality)
        for status in ("NORMAL","WATCH","DETECTED","RECOVERING","RESOLVED"):
            self.assertEqual(self.view.page(risk_status=status)["total"],0)
        result=self.view.page("dem",size=1,controller="w1",band="5GHz",
                              freshness="observed",risk_status="PERSISTENT")
        self.assertEqual(result["total"],1)
        self.assertEqual(result["rows"][0]["risk_status"],"PERSISTENT")
        self.assertEqual(self.view.page(page=2,size=1,risk_status="PERSISTENT")["rows"],[])
        self.assertEqual(self.view.page(risk_status="UNKNOWN")["total"],1)
        self.assertEqual(self.view.page(controller="w10",risk_status="PERSISTENT")["total"],0)
        self.now=1010
        self.assertEqual(self.view.page(risk_status="PERSISTENT")["total"],0)
        masked=self.view.page(controller="w1",freshness="observed",risk_status="UNKNOWN")
        self.assertEqual(masked["total"],1)
        self.assertIsNone(masked["rows"][0]["incident_id"])
        self.assertIsNone(masked["rows"][0]["quality_score"])
        self.assertEqual(masked["rows"][0]["risk_status"],"UNKNOWN")
        self.assertEqual(self.view.page(risk_status="UNKNOWN")["total"],2)
        self.assertEqual(len(self.view.page(page=2,size=1,risk_status="UNKNOWN")["rows"]),1)
        # Publication expiry also masks a previously valid status, even if
        # its separate approval has not expired yet.
        quality[original.radio_id]["valid_until"]=1100
        self.now=1000
        self.view.publish({},[(original.radio_id,1000)],quality=quality)
        self.now=1021
        self.assertEqual(self.view.page(risk_status="PERSISTENT")["total"],0)
        self.assertEqual(self.view.page(freshness="stale_or_unconfirmed",risk_status="UNKNOWN")["total"],2)
        for invalid in ("Down","normal","UNCONFIRMED",None,[]):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                self.view.page(risk_status=invalid)

    def test_incident_lifecycle_filter_is_distinct_from_current_observation(self):
        for at in (1180,1360):feed(self.store,self.ledger,at)
        for at in (1540,1720,1900):feed(self.store,self.ledger,at,20)
        new=feed(self.store,self.ledger,2080)["incident_id"]
        self.now=2080
        for status,ident in (("open",new),("closed",self.incident)):
            result=self.view.incident_list(1,status,0,2200,query="dem",size=1,controller="w1",band="5GHz")
            self.assertEqual(result["total"],1)
            self.assertEqual(result["rows"][0]["incident_id"],ident)
            self.assertFalse(result["rows"][0]["current_observation"])
            if status=="open":
                self.assertEqual(result["rows"][0]["display_state"],"UNCONFIRMED")
            self.assertEqual(self.view.incident_list(2,status,0,2200,size=1,controller="w1",band="5GHz")["rows"],[])

    def test_public_radio_token_is_searchable_and_internal_identifiers_are_private(self):
        token = self.view.page()["rows"][0]["id"]
        self.assertEqual(self.view.page(token)["total"], 1)
        for query in ("02:00:00:00", "private-marker"):
            self.assertEqual(self.view.page(query)["total"], 0)
            self.assertEqual(self.view.clients_page(query)["total"], 0)
