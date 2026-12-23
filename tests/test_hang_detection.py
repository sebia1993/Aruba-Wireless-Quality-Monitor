import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.hang_detection import CLIENT_DROP, MISSING, RADIO_MISSING, PassiveMonitor, PassiveRules
from awqm.hang_observations import ACTIVE, ASSOC, BSS, INVENTORY, RADIO, AP, Frame, _identity_window, source_frame
from awqm.collection_policy import CollectionPolicy, KST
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

    def test_client_drop_uses_five_previous_samples_despite_scheduled_jitter(self):
        for period, gap in ((300, 300.001), (600, 720.1)):
            for reference, count, expected in ((10, 2, True), (5, 1, True), (10, 3, False), (4, 1, False)):
                with self.subTest(period=period, reference=reference, count=count):
                    self.rules = PassiveRules()
                    for i in range(5):
                        self.assertNotIn("entry_reason", self.count(i * gap, reference, period=period)[0])
                    first, = self.count(5 * gap, count, period=period)
                    self.assertEqual(first["evidence"]["baseline_samples"], 5)
                    if expected:
                        self.assertEqual((first["stage"], first["evidence"]["baseline"]), ("WATCH", reference))
                        self.assertEqual(self.count(6 * gap, count, period=period)[0]["stage"], "WATCH")
                        self.assertEqual(self.count(7 * gap, count, period=period)[0]["stage"], "SUSTAINED")
                    else:
                        self.assertNotIn("entry_reason", first)

    def test_client_drop_does_not_bridge_unavailable_or_moved_observations(self):
        for options, at in (({}, 3000), ({"session": "different"}, 1500),
                            ({"owner": PEER}, 1500), ({"complete": False}, 1500)):
            with self.subTest(options=options, at=at):
                self.rules = PassiveRules()
                for i in range(5):
                    self.count(i * 300, 10, period=300)
                rows = self.count(at, 2, period=300, **options)
                self.assertFalse(any("entry_reason" in row for row in rows))
                if not options.get("complete", True):
                    self.assertNotIn("entry_reason", self.count(at + 300, 2, period=300)[0])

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

    def test_corrupt_target_approval_never_interrupts_passive_collection(self):
        from awqm.hang_site_failure import SiteFailureAdapter, MANIFEST
        from awqm.hang_optional import OptionalRuntime
        import json
        wall=[1000]
        worker=ControllerWorker("W1",Mock(),clock=lambda:wall[0],wall=lambda:wall[0],mode="standard")
        worker.session=Mock()
        inv,active,radio,_=sample()
        fields=["Name","bssid","mac","auth","assoc","essid","Flags"]
        policy=HangPolicy(enabled=True,allow_targeted_detail=True)
        with TemporaryDirectory() as tmp, patch("awqm.hang_roles.confirmed_md",return_value=(OWNER,"fixture")):
            root=Path(tmp)
            (root/"config").mkdir()
            from test_hang_site_failure import profile
            import time
            bad=profile(int(time.time()));bad["approved_target_aps"]=["*"]
            (root/MANIFEST).write_text(json.dumps({"version":2,"nodes":[bad]}))
            store=Store(root/"data",recover=False)
            adapter=SiteFailureAdapter(root,store,"test",{"W1":OWNER},lambda:policy)
            runtime=OptionalRuntime(adapter,lambda:policy)
            engine=Engine([worker],store,site="test",clock=lambda:wall[0],wall=lambda:wall[0],
                          hang_detector=PassiveMonitor(store,{"W1":OWNER},lambda:policy,optional=runtime))
            try:
                for n in [10,10,10,10,10,2]:
                    wall[0]+=120
                    data=[[ "DEMO-AP","02:00:00:00:00:11",f"02:00:00:00:01:{i:02x}","y","y","demo","A"] for i in range(n)]
                    assoc=table("Association Table",fields,data,f"Num Clients:{n}")
                    for cmd,raw in ((INVENTORY,inv),(ACTIVE,active),(RADIO,radio),(ASSOC,assoc)):
                        reply=CliReply(raw,ReceiveEvidence(cmd,source="ssh",sequence=wall[0],prompt_status="matched"))
                        ctx=ParseContext.from_reply(reply)
                        parsed=PARSERS[cmd](raw,context=ctx)
                        last=worker._record(cmd,"success",parsed,diagnostics=ctx.diagnostics.to_dict(),run_id=str(wall[0]))
                    engine._accept_frame("W1",engine.observation_frame(worker,last))
                self.assertFalse(engine.hang_errors)
                events=store.hang.list_incidents()
                self.assertEqual([(e["ap_key"],e["entry_reason"]) for e in events],[(AP_KEY,CLIENT_DROP)])
                snap=store.hang.ap_summary(AP_KEY)["snapshot"]
                self.assertEqual(snap["investigation_wait_reason"],"TARGET_SCOPE_UNVERIFIED")
                self.assertIsNone(adapter.approval(OWNER))
                worker.session.run_response.assert_not_called()
                worker.session_factory.assert_not_called()
            finally:
                engine.close();store.close()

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

    def test_identity_anchors_follow_desktop_assigned_cadence_without_accepting_expiry(self):
        worker = ControllerWorker("W1", Mock(), clock=lambda: 2000, wall=lambda: 2000, mode="standard")
        for cmd, text in zip((INVENTORY, ACTIVE, RADIO, ASSOC), sample()):
            ctx = ParseContext.from_reply(CliReply(text, ReceiveEvidence(
                cmd, source="ssh", sequence=7, prompt_status="matched")))
            worker._record(cmd, "success", PARSERS[cmd](text, context=ctx),
                           diagnostics=ctx.diagnostics.to_dict(), run_id="one")
        worker.outcomes[INVENTORY] = replace(worker.outcomes[INVENTORY], observed_at=900)
        worker.outcomes[ACTIVE] = replace(worker.outcomes[ACTIVE], observed_at=1790)
        worker.sync_desktop_observation(schedule={
            INVENTORY: {"interval": 1200, "scheduled_at": 2100},
            ACTIVE: {"interval": 240, "scheduled_at": 2030},
            ASSOC: {"interval": 600, "scheduled_at": 2600},
        })
        assoc = worker.outcomes[ASSOC]
        self.assertTrue(source_frame("test", OWNER, worker, assoc, POLICY, 2000, None).complete)
        # A rolling next retry must not revive an expired anchor.
        worker.desktop_schedule[ACTIVE]["next_due_at"] = 5000
        self.assertFalse(source_frame("test", OWNER, worker, assoc, POLICY, 2200, None).complete)
        future = replace(worker.outcomes[ACTIVE], observed_at=2001)
        worker.outcomes[ACTIVE] = future
        self.assertFalse(source_frame("test", OWNER, worker, assoc, POLICY, 2000, None).complete)
        worker.outcomes[ACTIVE] = replace(future, observed_at=1790, generation=worker.generation - 1)
        self.assertFalse(source_frame("test", OWNER, worker, assoc, POLICY, 2000, None).complete)
        worker.session_factory.assert_not_called()

    def test_service_identity_window_holidays_custom_cadence_and_transitions(self):
        def epoch(value):
            return int(datetime.fromisoformat(value).replace(tzinfo=KST).timestamp())

        default = CollectionPolicy(holidays=("2026-12-18",))
        for name, before, after, policy, active, inventory in (
            ("daytime", "2026-12-16 09:00", "2026-12-16 09:02", default, 150, 660),
            ("evening", "2026-12-16 16:59", "2026-12-16 17:02", default, 270, 1260),
            ("morning", "2026-12-16 07:59", "2026-12-16 08:02", default, 270, 1260),
            ("holiday", "2026-12-18 09:00", "2026-12-18 09:03", default, 270, 1260),
            ("weekend", "2026-12-19 09:00", "2026-12-19 09:03", default, 270, 1260),
            ("custom", "2026-12-19 09:00", "2026-12-19 09:03",
             CollectionPolicy(business_interval=90, offhours_interval=180), 390, 1860),
        ):
            with self.subTest(name=name):
                reading = SimpleNamespace(observed_at=epoch(before))
                worker = ControllerWorker("W1", Mock(), clock=lambda: 2000, wall=lambda: epoch(after),
                                          mode="standard", collection_policy=policy)
                for command, expected in ((ACTIVE, active), (INVENTORY, inventory)):
                    self.assertEqual(_identity_window(worker, command, reading, epoch(after)), expected)
                worker.session_factory.assert_not_called()

    def test_inventory_ap505_is_excluded_even_in_normal_group(self):
        worker = ControllerWorker("W1", Mock(), clock=lambda: 100, wall=lambda: 100, mode="standard")
        for cmd, text in zip((INVENTORY, ACTIVE, RADIO, ASSOC), sample()):
            ctx = ParseContext.from_reply(CliReply(text, ReceiveEvidence(
                cmd, source="ssh", sequence=7, prompt_status="matched")))
            worker._record(cmd, "success", PARSERS[cmd](text, context=ctx),
                           diagnostics=ctx.diagnostics.to_dict(), run_id="one")
        inventory = worker.outcomes[INVENTORY]
        for model, excluded in (("505", True), (" AP-505 ", True), ("ap-505", True), ("AP-535", False)):
            with self.subTest(model=model):
                worker.outcomes[INVENTORY] = replace(
                    inventory, data=[dict(row, model=model) for row in inventory.data])
                for cmd in (ACTIVE, RADIO, ASSOC):
                    frame = source_frame("test", OWNER, worker, worker.outcomes[cmd], POLICY, 100, None)
                    self.assertTrue(frame.complete)
                    self.assertEqual(frame.aps[AP_KEY].excluded, excluded)
        worker.session_factory.assert_not_called()

    def test_reclassified_ap_requires_new_radio_observations_before_badge_returns(self):
        rules = PassiveRules()
        wall = [10000]
        both = frozenset({("0", ""), ("1", "")})
        one = frozenset({("0", "")})
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp), recover=False)
            store.hang.clock = lambda: wall[0]
            try:
                def send(at, aps, cmd=RADIO):
                    wall[0] = 10000 + at
                    rows = rules.evaluate(frame(cmd, at, {AP_KEY: aps}), POLICY)
                    for row in rows:
                        store.hang.record_observation(row)
                    return store.hang.page_status([AP_KEY], now=wall[0])[AP_KEY]["badge"]

                for at, members in ((0, both), (120, both), (240, one), (360, one), (480, one)):
                    badge = send(at, AP(SLOTS, members))
                self.assertEqual(badge, "SUSTAINED")
                incident = store.hang.list_incidents()[0]
                self.assertIsNone(send(600, AP(SLOTS, excluded=True), ACTIVE))
                self.assertEqual(store.hang.list_incidents()[0]["incident_id"], incident["incident_id"])
                self.assertIsNone(send(720, AP(SLOTS), ACTIVE))
                self.assertIsNone(send(840, AP(SLOTS, one)))
                self.assertEqual(store.hang.ap_summary(AP_KEY)["snapshot"]["passive_signals"], [])
                rules.restore(store.hang.open_states())
                for at, members in ((960, both), (1080, both), (1200, one), (1320, one)):
                    self.assertIsNone(send(at, AP(SLOTS, members)))
                self.assertEqual(send(1440, AP(SLOTS, one)), "SUSTAINED")
            finally:
                store.close()

    def test_disabled_or_unverified_never_opens_store(self):
        store = Mock()
        worker = SimpleNamespace(session=None, blocked=False, maintenance_requested=False)
        engine = SimpleNamespace(workers={"W1": worker}, paused=False)
        for opts in (HangPolicy(), POLICY):
            detector = PassiveMonitor(store, {"W1": OWNER}, lambda: opts)
            detector.accept(engine, "W1")
        self.assertEqual(store.mock_calls, [])
