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

    def test_public_radio_token_is_searchable_and_internal_identifiers_are_private(self):
        token = self.view.page()["rows"][0]["id"]
        self.assertEqual(self.view.page(token)["total"], 1)
        for query in ("02:00:00:00", "private-marker"):
            self.assertEqual(self.view.page(query)["total"], 0)
            self.assertEqual(self.view.clients_page(query)["total"], 0)
