"""Independent peer identity can veto a mapping without adding RF coverage."""
import tempfile
import unittest

from awqm.engine import Engine
from awqm.storage import Store
from awqm.worker import ClusterWorkers, ControllerWorker
from tools.fixtures.fixture_session import FixtureSession


INVENTORY = "show ap database long"
ACTIVE = "show ap active details"
RADIO = "show ap radio-summary"


class IncompletePeerTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.peer_time = self.now
        clock = lambda: self.now
        self.owner = ControllerWorker("w1", lambda: FixtureSession(1), clock, clock)
        self.peer = ControllerWorker("w2", lambda: FixtureSession(2), clock, lambda: self.peer_time)
        for worker in (self.owner, self.peer):
            for _ in worker.schedule.polls:
                self.assertEqual(worker.tick().status, "success")
        self.first = self.owner.snapshot()
        self.peer._record(RADIO, "partial", [])
        self.assertIsNone(self.peer.snapshot())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(tmp.name, mode="diagnostic")
        self.engine = Engine([self.owner, self.peer], self.store, clock=clock, wall=clock)
        self.addCleanup(self.engine.close)
        self.engine.next_tick = {"w1": 2000, "w2": 2000}
        self.engine.snapshots = {"w1": self.first, "w2": None}

    def assert_result(self, mapped):
        result = self.engine.pulse()
        self.assertEqual((result["mapped_radios"], result["unresolved_radios"]), (mapped, 2 - mapped))
        self.assertEqual((result["coherent_controllers"], result["expected_controllers"]), (1, 2))
        self.assertEqual(len(self.engine.published_radios), mapped)

    def test_inventory_alone_withdraws_current_radios_and_preserves_history(self):
        self.assert_result(2)
        wrong = dict(self.first.inventory[0], name="OTHER-NAME")
        self.peer._record(ACTIVE, "parse_error")
        self.peer._record(INVENTORY, "success", [wrong])
        self.assert_result(0)
        self.assertEqual(len(self.store.snapshot()["radios"]), 2)
        cluster = ClusterWorkers([self.owner, self.peer]).coherent()
        self.assertEqual((cluster["radios"], cluster["coverage"]), ([], 1))
        self.peer._record(INVENTORY, "success", self.first.inventory)
        self.assert_result(2)

    def test_cluster_radio_skew_excludes_peer_rf_but_keeps_fresh_peer_inventory(self):
        self.peer_time = self.now - 46
        self.peer._record(RADIO, "success", self.peer.latest[RADIO].data)
        self.peer_time = self.now
        self.peer._record(INVENTORY, "success", [dict(self.first.inventory[0], name="RENAMED")])
        self.assertIsNotNone(self.peer.snapshot())
        result = ClusterWorkers([self.owner, self.peer]).coherent()
        self.assertEqual((len(result["radios"]), len(result["unresolved"])), (0, 2))
        self.assertEqual((result["coverage"], result["expected"]), (1, 2))

    def test_independent_aac_veto_expires_or_clears_with_its_own_reading(self):
        self.peer._record(INVENTORY, "partial", self.first.inventory)
        for age, mapped in ((151, 2), (150, 0), (-1, 2), (0, 0)):
            with self.subTest(age=age):
                self.peer_time = self.now - age
                self.peer._record(ACTIVE, "success", self.first.active)
                self.assert_result(mapped)
        self.peer._record(ACTIVE, "partial", self.first.active)
        self.assert_result(2)
        self.peer._record(ACTIVE, "success", [dict(self.first.active[0], roles=["SA"])])
        self.assert_result(2)

    def test_inventory_clock_connection_and_maintenance_boundaries(self):
        wrong = dict(self.first.inventory[0], ip="192.0.2.78")
        for age, mapped in ((661, 2), (660, 0), (-1, 2), (0, 0)):
            with self.subTest(age=age):
                self.peer_time = self.now - age
                self.peer._record(INVENTORY, "success", [wrong])
                self.assert_result(mapped)
        self.peer.maintenance_requested = True
        self.assert_result(2)
        self.peer.maintenance_requested = False
        self.peer.generation += 1
        self.assert_result(2)
        self.peer._record(INVENTORY, "success", [wrong])
        self.assert_result(0)
        self.peer.close()
        self.assert_result(2)

    def test_desktop_assigned_slots_never_shorten_peer_identity_veto(self):
        self.peer._record(ACTIVE, "parse_error")
        for age, seconds in ((640, 600), (810, 1200)):
            with self.subTest(age=age):
                self.peer_time = self.now - age
                self.peer._record(INVENTORY, "success", [dict(self.first.inventory[0], name="OTHER")])
                self.peer.sync_desktop_observation(schedule={
                    INVENTORY: {"interval": seconds, "scheduled_at": self.peer_time + seconds}
                })
                result = self.engine.pulse(external_frames={})
                self.assertEqual(result["mapped_radios"], 0)
                self.assertEqual(self.store.snapshot()["radios"], [])
