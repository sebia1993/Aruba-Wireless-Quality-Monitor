import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.hang_detection import CLIENT_DROP, MISSING, RADIO_MISSING, PassiveMonitor, PassiveRules
from awqm.hang_observations import ACTIVE, ASSOC, BSS, INVENTORY, RADIO, AP, Frame, source_frame
from awqm.engine import Engine
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.worker import ControllerWorker, PARSERS
from test_aos8 import sample, table


AP_KEY = "test:02:00:00:00:00:10"
OWNER = "192.0.2.1"
PEER = "192.0.2.2"
SLOTS = (("0", "5GHz", 44), ("1", "2.4GHz", 6))
POLICY = HangPolicy(enabled=True)


def frame(cmd, at, aps=None, **options):
    values = dict(owner=OWNER, peers=(), session="session-a", source=cmd, run=f"run-{at}",
                  utc=10000 + at, mono=at, period=120, complete=True,
                  aps={AP_KEY: AP(SLOTS)} if aps is None else aps)
    return Frame(**{**values, **options})


class PassiveRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules = PassiveRules()

    def count(self, at, n, **options):
        return self.rules.evaluate(frame(ASSOC, at, {AP_KEY: AP(SLOTS, clients=n)}, **options), POLICY)

    def test_five_samples_median_drop_and_measured_recovery(self):
        for at, count in zip(range(0, 600, 120), [10, 10, 11, 100, 9]):
            self.assertNotIn("entry_reason", self.count(at, count)[0])
        event, = self.count(600, 2)
        self.assertEqual((event["entry_reason"], event["stage"], event["evidence"]["baseline"]),
                         (CLIENT_DROP, "WATCH", 10))
        self.assertEqual(event["snapshot"]["packet_stall_quality"], "UNKNOWN")
        self.assertEqual(event["snapshot"]["source_sample_counts"], {"association":6})
        self.assertEqual(self.count(600, 2), [])
        self.assertEqual(self.count(590, 1), [])
        self.assertEqual(self.count(720, 1)[0]["stage"], "WATCH")
        self.assertEqual(self.count(840, 2)[0]["stage"], "SUSTAINED")
        self.assertEqual(self.count(960, 8)[0]["stage"], "RECOVERING")
        self.assertEqual(self.count(1080, 9)[0]["stage"], "RECOVERING")
        end, = self.count(1200, 9)
        self.assertEqual((end["stage"], end["close_reason"]), ("RECOVERED", "RECOVERED_OBSERVED"))

    def test_idle_gap_and_restart(self):
        for t in range(0, 720, 120):
            self.assertNotIn("entry_reason", self.count(t, 4)[0])
        self.assertNotIn("entry_reason", self.count(720, 0)[0])
        for at in range(2000, 2600, 120):
            self.count(at, 10)
        event = self.count(2600, 2)[0]
        self.rules = PassiveRules()
        self.rules.restore([event])
        self.assertEqual(self.count(3100, 5)[0]["stage"], "RECOVERING")
        self.assertEqual(self.count(3500, 3)[0]["evidence"]["consecutive"], 1)

    def test_missing_members_require_two_full_tables_and_preserve_other_radio(self):
        members = frozenset({("0", "b0"), ("1", "b1")})
        for t in (0, 120):
            self.rules.evaluate(frame(BSS, t, {AP_KEY: AP(SLOTS, members)}), POLICY)
        both = self.rules.evaluate(frame(BSS, 240, {AP_KEY: AP(SLOTS, frozenset())}), POLICY)
        self.assertEqual({row["entry_reason"] for row in both}, {RADIO_MISSING})
        self.assertEqual({row["radio_id"] for row in both}, {"0", "1"})
        for t in (360, 480, 600):
            rows = self.rules.evaluate(frame(BSS, t, {AP_KEY: AP(SLOTS, frozenset({("0", "b0")}))}), POLICY)
        self.assertFalse(any(r.get("close_reason") for r in rows))
        self.assertEqual(rows[-1]["stage"], "SUSTAINED")

    def test_partial_gap_is_not_a_missing_table(self):
        for t in (0, 120):
            self.rules.evaluate(frame(ACTIVE, t), POLICY)
        invalid, = self.rules.evaluate(frame(ACTIVE, 240, {}, complete=False), POLICY)
        self.assertEqual(invalid["observation_quality"], "UNKNOWN")
        self.assertEqual(invalid["snapshot"]["source_sample_counts"], {"active":0})
        self.assertEqual(self.rules.evaluate(frame(ACTIVE, 360, {}), POLICY), [])

    def test_peer_grace_transfer_and_missing(self):
        for t in (0, 120):
            self.rules.evaluate(frame(ACTIVE, t, peers=(PEER,)), POLICY)
        waiting = self.rules.evaluate(frame(ACTIVE, 240, {}, peers=(PEER,)), POLICY)
        self.assertEqual(waiting[0]["evidence"]["reason"], "PEER_POLL_PENDING")
        moved = self.rules.evaluate(frame(ACTIVE, 245, owner=PEER, peers=(OWNER,)), POLICY)
        self.assertEqual([r.get("event_type") for r in moved], ["OWNER_CHANGED"])
        self.assertFalse(any(r.get("entry_reason") for r in moved))
        self.rules = PassiveRules()
        for t in (0, 120):
            self.rules.evaluate(frame(ACTIVE, t, peers=(PEER,)), POLICY)
        self.rules.evaluate(frame(ACTIVE, 240, {}, peers=(PEER,)), POLICY)
        result = self.rules.evaluate(frame(ACTIVE, 245, {}, owner=PEER, peers=(OWNER,)), POLICY)
        self.assertEqual(result[0]["entry_reason"], MISSING)

    def test_common_power_domain_abs_threshold_and_unknown_peer_scope(self):
        aps = {f"test:02:00:00:00:{i // 256:02x}:{i % 256:02x}": AP(SLOTS) for i in range(500)}
        for t in (0, 120):
            self.rules.evaluate(frame(ACTIVE, t, aps), POLICY)
        rows = self.rules.evaluate(frame(ACTIVE, 240, dict(list(aps.items())[24:])), POLICY)
        grouped = [r for r in rows if r["evidence"].get("reason") == "COMMON_WLC_IMPACT"]
        self.assertEqual(len(grouped), 24)
        self.assertEqual({r["evidence"]["affected_count"] for r in grouped}, {24})
        self.assertEqual(sum(r.get("entry_reason") == MISSING for r in rows), 1)
        self.assertEqual(len({r["evidence"]["common_group"] for r in grouped}), 1)


class PassiveCollectionTests(unittest.TestCase):
    def test_shared_engine_parsed_samples_to_sqlite_without_ssh(self):
        wall = [1000]
        worker = ControllerWorker("W1", Mock(), clock=lambda:wall[0], wall=lambda:wall[0], mode="standard")
        worker.session = Mock()
        inv, active, radio, _ = sample()
        fields = ["Name","bssid","mac","auth","assoc","essid","Flags"]
        with TemporaryDirectory() as tmp, patch("awqm.hang_roles.confirmed_md",return_value=(OWNER,"fixture")):
            store = Store(Path(tmp), recover=False)
            engine = Engine([worker],store,site="test",clock=lambda:wall[0],wall=lambda:wall[0],
                            hang_detector=PassiveMonitor(store, {"W1":OWNER}, lambda:POLICY))
            try:
                for n in [10,10,10,10,10,2]:
                    wall[0] += 120
                    station_rows = [["DEMO-AP","02:00:00:00:00:11",f"02:00:00:00:01:{i:02x}","y","y","demo","A"]
                                    for i in range(n)]
                    assoc = table("Association Table",fields,station_rows,f"Num Clients:{n}")
                    for cmd, raw in ((INVENTORY,inv),(ACTIVE,active),(RADIO,radio),(ASSOC,assoc)):
                        reply = CliReply(raw,ReceiveEvidence(cmd,source="ssh",sequence=wall[0],prompt_status="matched"))
                        ctx=ParseContext.from_reply(reply)
                        data=PARSERS[cmd](raw,context=ctx)
                        last=worker._record(cmd,"success",data,diagnostics=ctx.diagnostics.to_dict(),run_id=str(wall[0]))
                    engine._accept_frame("W1",engine.observation_frame(worker,last))
                events = store.hang.list_incidents()
                self.assertFalse(engine.hang_errors)
                self.assertEqual([(e["ap_key"],e["entry_reason"]) for e in events],[(AP_KEY, CLIENT_DROP)])
                self.assertEqual(store.hang.ap_summary(AP_KEY)["snapshot"]["packet_stall_quality"],"UNKNOWN")
                worker.session_factory.assert_not_called()
                worker.session.run.assert_not_called()
                self.assertEqual(store.hang.ap_summary(AP_KEY)["observation_quality"],"OBSERVED")
                engine.close()
                self.assertEqual(store.hang.ap_summary(AP_KEY)["observation_quality"],"UNKNOWN")
                self.assertEqual(store.hang.list_incidents()[0]["current_revision"],events[0]["current_revision"])
            finally:
                engine.close()
                store.close()

    def test_parsed_response_to_physical_ap_without_new_cli(self):
        worker = ControllerWorker("W1", Mock(), clock=lambda: 100, wall=lambda: 100, mode="standard")
        raw = sample()
        for cmd, text in zip((INVENTORY, ACTIVE, RADIO, ASSOC), raw):
            reply = CliReply(text, ReceiveEvidence(cmd, source="ssh", sequence=7, prompt_status="matched"))
            ctx = ParseContext.from_reply(reply)
            records = PARSERS[cmd](text, context=ctx)
            worker._record(cmd, "success", records, diagnostics=ctx.diagnostics.to_dict(), run_id="one")
        for cmd in (RADIO, ASSOC):
            observed = source_frame("test", OWNER, worker, worker.outcomes[cmd], POLICY, 100, None)
            self.assertTrue(observed.complete)
            self.assertEqual(observed.aps[AP_KEY].name, "DEMO-AP")
        self.assertEqual(observed.aps[AP_KEY].clients, 1)
        old = worker.outcomes[ASSOC]
        self.assertFalse(source_frame("test", OWNER, worker, replace(old, run_id=None), POLICY, 100, None).complete)
        worker.session_factory.assert_not_called()

    def test_disabled_or_unverified_never_opens_store(self):
        store = Mock()
        worker = SimpleNamespace(session=None, blocked=False, maintenance_requested=False)
        engine = SimpleNamespace(workers={"W1": worker}, paused=False)
        for opts in (HangPolicy(), POLICY):
            detector = PassiveMonitor(store, {"W1": OWNER}, lambda: opts)
            detector.accept(engine, "W1")
        self.assertEqual(store.mock_calls, [])
