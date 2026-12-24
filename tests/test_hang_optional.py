from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import Mock, patch

from awqm.hang_optional import (Approval, FailureEvidence, FailureRow, FailureTable,
                                OptionalSlots, OptionalRuntime, target_timeout_evidence, verified_failure_request)
from awqm.hang_packets import PacketSample, PacketStalls
from awqm.scheduler import Protection
from awqm.service_config import HangPolicy
from awqm.worker import ControllerWorker


OWNER = "192.0.2.1"
AP = "test:02:00:00:00:00:11"
OTHER = "test:02:00:00:00:00:22"
POLICY = HangPolicy(enabled=True, allow_bulk_assoc_failure=True, allow_targeted_detail=True)
GREEN = Approval(OWNER, "fixture-key", "fixture-build", "site-scope", "review-1", 99999,
                 True, True, True, True, True, True, "show ap debug association-failure",
                 "show ap debug association-failure")


def row(ap=AP, client="opaque1", reason="AP_TIMEOUT"):
    return FailureRow(ap, "0", "bss:"+ap[-2:], client, "ssid-test", reason, 3, 1)


class FailureTests(unittest.TestCase):
    def setUp(self):
        self.latches = set()
        self.decoder = FailureEvidence(lambda o, rev: (o, rev) in self.latches,
                                      lambda o, rev, why: self.latches.add((o, rev)))

    def feed(self, at, rows, **opts):
        table = FailureTable(OWNER, "g1", "site-scope", str(at), 1000+at, 2, 10, len(rows), tuple(rows))
        table = replace(table, **opts)
        current = {(r.ap,r.radio,r.bssid):True for r in rows}
        return self.decoder.ingest(GREEN, POLICY, (OWNER,"fixture-key"), "fixture-build", table, current, {AP})

    def test_baseline_non_noise_novelty_and_recurrence(self):
        r = row()
        self.assertEqual(self.feed(0,[r]), [])
        self.assertEqual(self.feed(60,[replace(r, idle=10)]), [])
        observed = self.feed(120,[replace(r, idle=0), row(client="other",reason="STEERING")])
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["stage"], "WATCH")
        self.assertEqual(self.feed(120,[r]), [])
        self.assertEqual(self.feed(180,[]), [])
        self.assertEqual(self.feed(240,[r]), [])
        self.assertEqual(self.feed(300,[row(client="new")])[0]["entry_reason"], "WLC_ASSOC_FAILURE")
        self.assertEqual(self.feed(360,[r], session="after-reconnect"), [])

    def test_h1_counts_failed_clients_and_attempts_separately_per_bssid(self):
        self.feed(0, [])
        attempt = replace(row(client="first"), stable_id="event-1")
        retry = replace(attempt, stable_id="event-2")
        second_client = replace(attempt, stable_id="event-3", client_token="second")
        unrelated = replace(attempt, bssid="second-bssid", stable_id="event-4", client_token="third")
        events = self.feed(60, [attempt, retry, second_client, unrelated])
        # An AP/radio/run is one durable event, with separate anonymous
        # BSSID scopes. No client or BSSID identity escapes to evidence.
        self.assertEqual(len(events),1)
        evidence=events[0]["evidence"]
        self.assertNotIn("failed_attempts",evidence)
        self.assertEqual(evidence["distinct_clients"],3)
        self.assertCountEqual(evidence["attachment_counts"], [
            {"distinct_clients":2,"failed_attempts":3},{"distinct_clients":1,"failed_attempts":1}])
        for token in ("event-","second-bssid","first","second","third"):
            self.assertNotIn(token,repr(events))
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from awqm.storage import Store
        with TemporaryDirectory() as tmp:
            ledger=Store(Path(tmp),recover=False)
            try:
                incident=ledger.hang.record_observations(events)[0]
                saved=ledger.hang.detail(incident)["events"]
                self.assertEqual(len(saved),1)
                self.assertEqual(saved[0]["evidence"]["attachment_counts"],evidence["attachment_counts"])
                public=ledger.hang.export(incident)["events"][0]["evidence"]
                self.assertEqual(public["attachment_counts"],evidence["attachment_counts"])
                later=self.feed(120,[replace(attempt,stable_id="event-5")])
                self.assertEqual(ledger.hang.record_observations(later)[0],incident)
                self.assertEqual(len(ledger.hang.detail(incident)["events"]),2)
                ledger.hang.record_observations(later)
                self.assertEqual(len(ledger.hang.detail(incident)["events"]),2)
            finally:ledger.close()

    def test_h1_mixed_unquantified_attempts_report_no_exact_total(self):
        from awqm.hang_support import public_measurements
        self.feed(0, [])
        known = replace(row(client="first"), stable_id="event-1")
        legacy = row(client="second")
        events = self.feed(60, [known, legacy])
        self.assertEqual(len(events), 1)
        for event in events:
            self.assertEqual(event["evidence"]["distinct_clients"], 2)
            self.assertNotIn("failed_attempts", public_measurements(event["evidence"]))
        next_event = self.feed(120, [replace(known, stable_id="event-2")])[0]
        self.assertEqual(public_measurements(next_event["evidence"])["failed_attempts"], 1)
        self.assertNotIn("event-2", repr(public_measurements(next_event["evidence"])))

    def test_h1_stable_id_does_not_reappear_after_rotation_or_reason_change(self):
        self.feed(0, [])
        attempt = replace(row(), stable_id="event-1")
        duplicate = replace(attempt, reason="RESOURCE")
        self.assertEqual(len(self.feed(60, [attempt, duplicate])), 1)
        self.assertEqual(self.feed(120, []), [])
        self.assertEqual(self.feed(180, [duplicate]), [])
        self.assertEqual(self.feed(240, [replace(attempt, stable_id="event-2")])[0]["evidence"]["failed_attempts"], 1)

    def test_h1_idle_only_has_no_exact_attempt_count_and_counter_reset_stays_unknown(self):
        sample = row()
        self.feed(0, [sample])
        idle = self.feed(60, [replace(sample, idle=1)])
        self.assertNotIn("failed_attempts", idle[0]["evidence"])
        valid = self.feed(120, [replace(sample, idle=1, counter=3)])
        self.assertEqual(valid[0]["evidence"]["failed_attempts"], 2)
        self.assertEqual(self.feed(180, [replace(sample, idle=1, counter=0)]), [])
        ambiguous = self.feed(240, [replace(sample, idle=1, counter=1)])
        self.assertFalse(any("failed_attempts" in e["evidence"] for e in ambiguous))

    def test_common_aaa_and_latched_demotion(self):
        self.feed(0,[])
        result = self.feed(60,[row(reason="AAA"),row(OTHER,"other","AAA")])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["diag_class"], "COMMON_SERVICE")
        self.assertTrue(self.decoder.common_impact(OWNER,AP,"g1",GREEN.binding(),{"ssid-test"},at=1065,now=1070))
        self.assertFalse(self.decoder.common_impact(OWNER,AP,"other",GREEN.binding(),{"ssid-test"},at=1065,now=1070))
        self.assertFalse(self.decoder.common_impact(OWNER,AP,"g1",GREEN.binding(),{"other"},at=1065,now=1070))
        self.assertFalse(self.decoder.common_impact(OWNER,AP,"g1",GREEN.binding(),{"ssid-test"},at=1065,now=1211))
        for i, values in enumerate(({"duration":5.1}, {"byte_count":2097153}, {"row_count":10001},
                                     {"status":"permission_denied"}, {"scope":"other"})):
            self.latches.clear()
            self.assertEqual(self.feed(120+i,[], **values), [])
            self.assertIn((OWNER,"review-1"), self.latches)
            self.assertEqual(self.feed(240+i,[row(client="new")]), [])

    def test_targeted_cannot_open_new_ap_and_no_cross_target_rows(self):
        self.assertEqual(self.feed(0,[],target=AP), [])
        emitted = self.feed(60,[row()],target=AP)
        self.assertEqual(emitted[0]["evidence"]["detection_path"], "PATH_B_TARGETED")
        self.assertEqual(self.feed(120,[row(OTHER)],target=OTHER), [])
        self.assertEqual(self.feed(180,[row(OTHER)],target=AP), [])


class BudgetTests(unittest.TestCase):
    def test_parallel_last_steps_hold_two_slots_until_the_wire_returns(self):
        owners = [f"192.0.2.{n}" for n in (1, 2, 3)]
        grants = {owner: replace(GREEN, owner=owner, bulk=False) for owner in owners}
        times = dict.fromkeys(owners, 1000)
        adapter = Mock()
        adapter.approval.side_effect = grants.get
        adapter.verified_build.return_value = GREEN.build
        adapter.is_demoted.return_value = False
        adapter.target_permits.return_value = True
        adapter.verified_ap_name.return_value = "demo-ap"
        runtime = OptionalRuntime(adapter, lambda: POLICY)
        workers = []
        for owner in owners:
            worker = ControllerWorker(owner, Mock(), clock=lambda o=owner: times[o],
                                      wall=lambda o=owner: times[o], mode="standard")
            worker.session = Mock()
            worker.session.proof = (owner, GREEN.key)
            worker.hang_optional = runtime
            for command in worker.schedule.polls:
                worker.schedule.due[command] = float("inf")
            worker.schedule.protection.cpu(15, times[owner])
            runtime.slots.enqueue("incident", owner, AP, worker.instance_id + ":0",
                                  grants[owner].binding(), times[owner], "JOIN",
                                  supported={"targeted_failure"})
            workers.append(worker)

        entered = [Event(), Event(), Event()]
        release = Event()
        def read(worker, step, target, timeout, *, wire_command):
            index = workers.index(worker)
            entered[index].set()
            if index < 2 and not release.wait(10):
                raise AssertionError("timed out waiting for the synthetic reply")
            raise PermissionError("fixture")
        adapter.read_verified.side_effect = read
        with patch("awqm.hang_roles.confirmed_md", side_effect=lambda session: session.proof):
            with ThreadPoolExecutor(max_workers=2) as pool:
                running = [pool.submit(w.tick) for w in workers[:2]]
                try:
                    self.assertTrue(all(event.wait(5) for event in entered[:2]))
                    workers[2].tick()
                    self.assertFalse(entered[2].is_set(), "three concurrent targeted reads")
                finally:
                    release.set()
                for future in running:
                    future.result()
            workers[2].tick()
            self.assertTrue(entered[2].is_set())
            self.assertEqual(adapter.read_verified.call_count, 3)
            for worker in workers:
                worker.session_factory.assert_not_called()

    def test_queue_saturation_under_cpu_protection_and_cancel(self):
        slots, protection = OptionalSlots(), Protection()
        owners = ["md-a", "md-b", "md-c"]
        def reserve(owner, now):
            return slots.reserve(owner, "session", "approval", now, protection, lambda job, step: True)
        for owner in owners:
            for n in range(21):
                queued = slots.enqueue(f"case-{n}", owner, f"ap-{n}", "session", "approval",
                                       0, "DATA", recent_activity=True)
                self.assertEqual(queued, n < 20)
            self.assertIsNone(reserve(owner, 0))
        protection.cpu(70, 1)
        self.assertTrue(all(reserve(owner, 1) is None for owner in owners))
        protection.cpu(15, 60)
        self.assertIsNotNone(reserve(owners[0], 60))
        self.assertIsNotNone(reserve(owners[1], 60))
        self.assertIsNone(reserve(owners[2], 60))
        self.assertIsNone(reserve(owners[0], 119))
        slots.cancel(owners[1])
        self.assertIsNotNone(reserve(owners[2], 119))
        self.assertFalse(slots.queue.get(owners[1]))
        for owner in owners:
            protection.cpu(15, 900)
            self.assertIsNone(reserve(owner, 900))

    def test_only_field_approved_target_syntax(self):
        base = "show ap remote debug association-failure"
        for target in ('name; command', 'name"second', 'a\nnext', '-f', 'a|next', 'a\\b'):
            with self.assertRaises(ValueError):
                verified_failure_request(base, ap_name=target, quoted_names=True)
        self.assertEqual(verified_failure_request(base, ap_name="floor 1",quoted_names=True),
                         base+' ap-name "floor 1"')
        mac = "02:00:00:00:00:11"
        self.assertEqual(verified_failure_request(base,ap_name="unused",wired_mac=mac,mac_syntax=True),
                         base+" wired-mac "+mac)
    def test_ttl_cpu_slots_and_abandoned_revisions(self):
        slots, protection = OptionalSlots(), Protection()
        self.assertTrue(slots.enqueue("i",OWNER,AP,"g","r",0,"DATA",recent_activity=True))
        def reserve(t, cpu=None, revision="r"):
            if cpu is not None:
                protection.cpu(cpu,t)
            return slots.reserve(OWNER,"g",revision,t,protection,lambda job, step: True)
        self.assertIsNone(reserve(0))
        self.assertIsNone(reserve(60,70))
        self.assertEqual(reserve(120,20)[1], "client_table")
        self.assertTrue(slots.enqueue("crash",OWNER,OTHER,"g","r",125,"CRASH"))
        self.assertIsNone(reserve(125,10))
        self.assertEqual(reserve(180,20)[1], "crash_info")
        self.assertEqual(reserve(240,20)[1], "client_table")
        self.assertIsNone(reserve(300,20,revision="replaced"))
        self.assertTrue(slots.enqueue("future",OWNER,AP,"g","r",310,"UPLINK"))
        self.assertIsNone(reserve(1210,20))

    def test_packet_control_requires_both_directions_same_attachment_and_fresh_run(self):
        tracker = PacketStalls()
        initial = PacketSample(OWNER,"g",AP,"1","bss","counter","a",1000,10,
            {("known","attached"):(10,20),("changed","old"):(8,8),("oneway","same"):(1,2)},True,True)
        second = replace(initial, run="b", utc=1060, mono=70,
            totals={("known","attached"):(11,21),("changed","new"):(9,9),("oneway","same"):(2,2)})
        def current(row=second, **change):
            return tracker.activity_control(replace(row,**change),now=1100)
        tracker.observe(initial,1)
        self.assertIsNone(current(initial))
        self.assertIsNone(tracker.observe(second,1))
        self.assertEqual(current(),1)
        for field, value in (("owner","foreign"),("run","a"),("session","changed"),
            ("counter_epoch","new"),("utc",1061),("mono",71),("bssid","other"),("radio","2")):
            self.assertIsNone(current(**{field:value}))
        self.assertIsNone(tracker.activity_control(second,now=1211))
        invalid=replace(second,run="c",utc=1120,mono=130,complete=False)
        tracker.observe(invalid,1)
        self.assertIsNone(current())

    def test_h05_requires_healthy_wlc_and_distinct_eligible_timeouts(self):
        records = [(str(i), at,OWNER,AP,"g",status) for i, (at,status) in enumerate(
            [(0,"TARGET_TIMEOUT"), (20,"TARGET_TIMEOUT"), (70,"CPU_HELD")])]
        self.assertIsNone(target_timeout_evidence(records, OWNER,AP,"g",True,True,True))
        records.append(("4",100,OWNER,AP,"g","TARGET_TIMEOUT"))
        self.assertIsNone(target_timeout_evidence(records, OWNER,AP,"g",True,False,True))
        self.assertEqual(target_timeout_evidence(records, OWNER,AP,"g",True,True,True), "H05_TARGET_TIMEOUT")

    def test_h05_does_not_treat_inventory_or_unmeasured_radio_as_peer_response(self):
        from awqm.hang_observations import ACTIVE, RADIO, AP as APReading, Frame

        adapter = Mock()
        adapter.approval.return_value = GREEN
        adapter.open_targets.return_value = {AP}
        runtime = OptionalRuntime(adapter, lambda: POLICY)
        key = OWNER, AP, "g", GREEN.binding()
        runtime.timeouts[key] = [
            (run, t, OWNER, AP, "g", "TARGET_TIMEOUT") for run,t in (("one",10),("two",80))
        ]
        roster = APReading((("0","5GHz",40),))
        peer = replace(roster, members=frozenset({("0","")}))
        for source, observed, complete in (
                (ACTIVE,roster,True), (RADIO,roster,True),
                (RADIO,replace(peer,members=frozenset()),True),
                (RADIO,replace(peer,excluded=True),True),
                (RADIO,replace(peer,up=False),True),
                (RADIO,replace(peer,held_bands=frozenset({"5GHz"})),True),
                (RADIO,peer,False)):
            frame = Frame(OWNER,"g",source,"fixture-run",1000,100,60,{AP:roster,OTHER:observed},complete)
            with self.subTest(source=source, observed=observed, complete=complete):
                self.assertEqual(runtime.confirm_timeouts(frame), [])
                self.assertIn(key, runtime.timeouts)
        frame = Frame(OWNER,"g",RADIO,"next-run",1005,105,60,{AP:roster,OTHER:peer},True)
        self.assertEqual([r["entry_reason"] for r in runtime.confirm_timeouts(frame)], ["H05_TARGET_TIMEOUT"])
        self.assertEqual(runtime.confirm_timeouts(frame), [])
        adapter.execute.assert_not_called()

    def test_verified_adapter_runs_only_in_idle_worker_and_commits_normalized_evidence(self):
        adapter = Mock()
        adapter.approval.return_value = GREEN
        adapter.is_demoted.return_value = False
        adapter.verified_build.return_value = GREEN.build
        adapter.current_bssids.return_value = {(AP, "0", row().bssid):True}
        now = [1000]
        worker = ControllerWorker("fixture", Mock(),clock=lambda:now[0],wall=lambda:now[0],mode="standard")
        worker.session = Mock()
        worker.session.open.side_effect = AssertionError("must reuse current session")
        worker.hang_optional = OptionalRuntime(adapter, lambda: POLICY)
        for cmd in worker.schedule.polls:
            worker.schedule.due[cmd] = float("inf")
        def response(w, step, target, timeout, *, wire_command):
            self.assertEqual((step,target,timeout),("bulk_failure",None,5))
            self.assertEqual(wire_command, GREEN.bulk_syntax)
            rows = () if now[0] == 1000 else (row(),)
            return FailureTable(OWNER,worker.instance_id+":0","site-scope",str(now[0]),now[0],2,100,len(rows),rows)
        adapter.read_verified.side_effect = response
        with patch("awqm.hang_roles.confirmed_md",return_value=(OWNER,GREEN.key)):
            worker.schedule.protection.cpu(20,now[0])
            self.assertEqual(worker.tick().data, [])
            self.assertIsNone(worker.tick())
            now[0] += 61
            worker.schedule.protection.cpu(20,now[0])
            self.assertEqual(worker.tick().data[0]["ap_key"],AP)
        self.assertEqual(adapter.read_verified.call_count,2)
        worker.session_factory.assert_not_called()


class PacketTests(unittest.TestCase):
    def test_recent_activity_both_directions_stall_and_same_attachment_recovery(self):
        tracker = PacketStalls()
        clients = [("opaque-"+str(n),"assoc-a") for n in range(3)]
        def run(at, count, **opts):
            input = PacketSample(OWNER,"g",AP,"1","bss","boot-counter-epoch",str(at),1000+at,at,
                                 {c:(count,count) for c in clients},True,True)
            return tracker.observe(replace(input,**opts),3,independent_radio_error=True)
        for at,n in ((0,0),(60,2),(120,2),(180,2)):
            self.assertIsNone(run(at,n))
        event = run(240,2)
        self.assertEqual((event["stage"],event["evidence"]["distinct_clients"]),("SUSPECTED",3))
        for at in (300,360,420):
            self.assertEqual(run(at,at)["stage"],"RECOVERING")
        self.assertEqual(run(480,480)["close_reason"],"RECOVERED_OBSERVED")
        for at in (540,600,660,720,780):
            self.assertIsNone(run(at,0,bssid="elsewhere", counter_epoch="after-restart"))

    def test_idle_without_past_activity_and_one_roamer_are_never_three_stalls(self):
        tracker=PacketStalls()
        for i in range(7):
            pairs={("a","current"):(0,0),("b","current"):(1+min(i,1),1),
                   ("c",str(i)):(1,1)}
            sample=PacketSample(OWNER,"g",AP,"0","bss","e",str(i),1000+i*60,i*60,pairs,True,True)
            self.assertIsNone(tracker.observe(sample,3))

    def test_h2_interleaved_bssids_do_not_reset_or_close_each_other(self):
        tracker = PacketStalls()
        def observe(at, bssid, count):
            return tracker.observe(PacketSample(
                OWNER,"g",AP,"1",bssid,"epoch",f"{at}-{bssid}",1000+at,at,
                {(f"client-{n}", "association"):(count,count) for n in range(3)},True,True),
                3, independent_radio_error=True)
        for at, count in ((0,0),(60,1),(120,1),(180,1)):
            self.assertIsNone(observe(at,"one",count))
            self.assertIsNone(observe(at,"two",count))
        self.assertEqual(observe(240,"one",1)["stage"],"SUSPECTED")
        self.assertEqual(observe(240,"two",1)["stage"],"SUSPECTED")
        for at in (300,360,420,480):
            one = observe(at,"one",at)
            two = observe(at,"two",1)
            self.assertIsNone(one)
            self.assertEqual(two["stage"],"SUSPECTED")
        for at in (540,600,660):
            self.assertEqual(observe(at,"two",at)["stage"],"RECOVERING")
        self.assertEqual(observe(720,"two",720)["close_reason"],"RECOVERED_OBSERVED")

    def test_h2_duplicate_association_per_token_cannot_inflate_cohort(self):
        tracker = PacketStalls()
        for i in range(5):
            totals = {("one-client",str(n)):(min(i,1),min(i,1)) for n in range(3)}
            sample = PacketSample(OWNER,"g",AP,"1","bss","ep",str(i),1000+i*60,i*60,totals,True,True)
            self.assertIsNone(tracker.observe(sample,3,independent_radio_error=True))

    def test_h2_invalid_or_mutated_frame_cannot_supply_continuity(self):
        tracker = PacketStalls()
        totals = {("client-"+str(i),"a"):(0,0) for i in range(3)}
        first = PacketSample(OWNER,"g",AP,"1","bss","ep","0",1000,0,totals,True,True)
        self.assertIsNone(tracker.observe(first,3))
        totals.clear()
        for index, value in ((1,1),(2,1),(3,1),(4,1)):
            frame = replace(first, run=str(index),utc=1000+index*60, mono=index*60,
                            totals={("client-"+str(i),"a"):(value,value) for i in range(3)})
            evt = tracker.observe(frame,3,independent_radio_error=True)
            if index<4:
                self.assertIsNone(evt)
            else:
                self.assertEqual(evt["stage"],"SUSPECTED")
        self.assertIsNone(tracker.observe(replace(frame,run="bad",mono=float("nan")),3))


class AttachmentOverflowTests(unittest.TestCase):
    setUp=FailureTests.setUp
    feed=FailureTests.feed
    def test_h1_bounded_attachment_detail_is_explicitly_incomplete_on_overflow(self):
        from awqm.hang_support import public_measurements
        self.feed(0,[])
        def scope_rows(count,offset):
            return [replace(row(client=f"client-{offset+i}"),bssid=f"scope-{i}",stable_id=f"event-{offset+i}")
                for i in range(count)]
        exact=self.feed(60,scope_rows(64,0))[0]["evidence"]
        self.assertEqual(len(exact["attachment_counts"]),64)
        self.assertNotIn("attachment_counts_incomplete",exact)
        overflow=self.feed(120,scope_rows(65,100))[0]["evidence"]
        self.assertEqual(overflow["observed_bssid_count"],65)
        self.assertEqual(overflow["distinct_clients"],65)
        self.assertNotIn("attachment_counts",overflow)
        self.assertTrue(public_measurements(overflow)["attachment_counts_incomplete"])
        self.assertNotIn("scope-",repr(overflow))
