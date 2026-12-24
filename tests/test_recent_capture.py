import threading
import unittest

from awqm.local_capture import (
    CaptureMetadata,
    CaptureStore,
    RAW_LIMIT,
    RECENT_MAX_BYTES,
    RECENT_MAX_SNAPSHOTS,
    RECENT_MAX_STAGING,
    TEXT_LIMIT,
    ViewMetadata,
)


RADIO = "show ap radio-summary"
CPU = "show cpuload"
INVENTORY = "show ap database long"
ACTIVE = "show ap active details"
KEY1 = "1" * 64
KEY2 = "2" * 64
KEY3 = "3" * 64
KEY4 = "4" * 64
KEY5 = "5" * 64


class FakeClock:
    def __init__(self, start=1000.0, wall_start=1700000000.0):
        self.mono = start
        self.wall_now = wall_start

    def monotonic(self):
        return self.mono

    def wall(self):
        return self.wall_now

    def advance(self, seconds):
        self.mono += seconds
        self.wall_now += seconds


class RecentCaptureTests(unittest.TestCase):
    def make_store(self, clock=None, **kwargs):
        clock = clock or FakeClock()
        store = CaptureStore(clock=clock.monotonic, wall=clock.wall, **kwargs)
        self.addCleanup(store.close)
        return store, clock

    def stage_command(self, run, command=RADIO, *, raw=b"RAW-A\r\n", normalized="NORM-A",
                      rows=None, diagnostics=None, transport="complete", status="parsed",
                      prompt_seen=True, page_transitions=0, preview_rows=None):
        rows = [["AP-1", "5GHz"]] if rows is None else rows
        diagnostics = {"command_key": command, "source_kind": "ssh", "prompt_status": "matched", "echo_status": "matched"} if diagnostics is None else diagnostics
        run.receive(command, raw=raw, normalized=normalized, status=transport,
                    page_transitions=page_transitions, prompt_seen=prompt_seen)
        run.finish(command, normalized, {"blocks": [{"kind": "selected", "columns": ["Name", "Band"], "rows": rows}]},
                   diagnostics, status=status, preview_rows=preview_rows)

    def test_reason_categories_only_from_exact_issued_receipt_handles(self):
        from dataclasses import replace
        store,clock=self.make_store()
        def publish(owner,key,cmd):
            run=store.begin_recent(owner,store.identity_epoch(owner),key)
            self.stage_command(run,cmd)
            return run,store.publish_recent(run)
        before,older=publish("WLC-1",KEY1,CPU)
        run,current=publish("WLC-1",KEY2,RADIO)
        _,foreign=publish("WLC-2",KEY3,RADIO)
        reason=lambda installed,cmd=RADIO,**extra:store.routine_receipt_reason(run,installed,(cmd,),**extra)
        self.assertEqual(reason(current),"current")
        self.assertTrue(store.matches_routine_receipt(run,current,(RADIO,)))
        self.assertEqual(reason(foreign),"foreign_owner")
        self.assertEqual(reason({RADIO:replace(foreign[RADIO])}),"unverified")
        self.assertEqual(reason(older,CPU),"different_round")
        self.assertEqual(reason(foreign,CPU),"missing")
        self.assertEqual(reason({RADIO:current[RADIO]},max_age=60),"current")
        clock.advance(228)
        self.assertEqual(reason(current,max_age=60),"time_window")
        self.assertFalse(store.matches_routine_receipt(run,foreign,(RADIO,)))

    def test_atomic_publication_waits_for_receive_finish_and_finalize(self):
        store, clock = self.make_store()
        epoch = store.identity_epoch("WLC-1")
        run1 = store.begin_recent("WLC-1", epoch, "tok-1")
        self.stage_command(run1, raw=b"FIRST", normalized="FIRST")
        run1.finalize_diagnostics(RADIO, {"command_key": RADIO, "structure": {"trace": {"stored_rows": 1}}})
        # Not visible before publish_recent.
        self.assertIsNone(store.recent_metadata("WLC-1", RADIO))
        published1 = store.publish_recent(run1)
        self.assertIsInstance(published1[RADIO], CaptureMetadata)
        meta1 = store.recent_metadata("WLC-1", RADIO)
        self.assertEqual((meta1.availability, meta1.relation, meta1.mode), ("available", "same_attempt", "routine"))

        # Begin second round: staging receive+finish must not mutate published latest until publish_recent.
        clock.advance(60)
        run2 = store.begin_recent("WLC-1", epoch, "tok-1")
        run2.receive(RADIO, raw=b"SECOND", normalized="SECOND", status="complete", page_transitions=0, prompt_seen=True)
        self.assertEqual(store.recent_metadata("WLC-1", RADIO).snapshot_id, meta1.snapshot_id)
        run2.finish(RADIO, "SECOND", {"blocks": [{"columns": ["Name"], "rows": [["AP-2"]]}]},
                    {"command_key": RADIO}, status="parse_error")
        self.assertEqual(store.recent_metadata("WLC-1", RADIO).snapshot_id, meta1.snapshot_id)
        run2.finalize_diagnostics(RADIO, {"command_key": RADIO, "reason_code": "TABLE_ROW_COUNT_MISMATCH"})
        self.assertEqual(store.recent_metadata("WLC-1", RADIO).snapshot_id, meta1.snapshot_id)

        # Atomic swap on publish.
        published2 = store.publish_recent(run2)
        meta2 = store.recent_metadata("WLC-1", RADIO)
        self.assertEqual(meta2.snapshot_id, published2[RADIO].snapshot_id)
        self.assertNotEqual(meta2.snapshot_id, meta1.snapshot_id)
        view = store.open_recent("WLC-1", KEY1, meta2.snapshot_id)
        self.assertIsInstance(view, ViewMetadata)
        payload = store.read_recent("WLC-1", KEY1, meta2.snapshot_id, run2.run_id, RADIO)
        self.assertEqual(payload["raw"], "SECOND")
        self.assertEqual(payload["status"], "parse_error")
        self.assertEqual(payload["diagnostics"]["reason_code"], "TABLE_ROW_COUNT_MISMATCH")

    def test_pinned_snapshot_stays_immutable_when_newer_snapshot_publishes(self):
        store, clock = self.make_store()
        epoch = store.identity_epoch("WLC-1")
        run1 = store.begin_recent("WLC-1", epoch, "tok-1")
        self.stage_command(run1, raw=b"SNAP-A", normalized="NORM-A", rows=[["AP-A", "5GHz"]])
        meta_a = store.publish_recent(run1)[RADIO]

        view_a = store.open_recent("WLC-1", KEY1, meta_a.snapshot_id)
        self.assertEqual(view_a.snapshot_id, meta_a.snapshot_id)
        snap_a_before = store.read_recent("WLC-1", KEY1, meta_a.snapshot_id, run1.run_id, RADIO)
        # Mutating returned dict cannot mutate stored snapshot.
        snap_a_before["table"]["blocks"][0]["rows"][0][0] = "MUTATED"

        clock.advance(60)
        run2 = store.begin_recent("WLC-1", epoch, "tok-1")
        self.stage_command(run2, raw=b"SNAP-B", normalized="NORM-B", rows=[["AP-B", "2.4GHz"]])
        meta_b = store.publish_recent(run2)[RADIO]
        self.assertEqual(store.recent_stats()["snapshots"], 2)

        # Pinned snapshot A is still completely intact.
        snap_a_after = store.read_recent("WLC-1", KEY1, meta_a.snapshot_id, run1.run_id, RADIO)
        self.assertEqual((snap_a_after["raw"], snap_a_after["normalized"]), ("SNAP-A", "NORM-A"))
        self.assertEqual(snap_a_after["table"]["blocks"][0]["rows"], [["AP-A", "5GHz"]])

        # Opening B with a new grant reads B; closing A frees orphaned A while keeping B.
        view_b = store.open_recent("WLC-1", KEY2, meta_b.snapshot_id)
        self.assertEqual(view_b.snapshot_id, meta_b.snapshot_id)
        store.discard(KEY1)
        self.assertIsNone(store.read_recent("WLC-1", KEY1, meta_a.snapshot_id, run1.run_id, RADIO))
        self.assertEqual(store.recent_stats()["snapshots"], 1)
        self.assertEqual(store.read_recent("WLC-1", KEY2, meta_b.snapshot_id, run2.run_id, RADIO)["raw"], "SNAP-B")

    def test_close_grant_expiry_and_long_elapsed_time_retain_recent_snapshot_without_sleep(self):
        store, clock = self.make_store()
        epoch = store.identity_epoch("WLC-1")
        run = store.begin_recent("WLC-1", epoch, "tok-1")
        self.stage_command(run, INVENTORY, raw=b"INVENTORY-RAW", normalized="INVENTORY-NORM")
        meta = store.publish_recent(run)[INVENTORY]

        # Open -> read -> close -> reopen with a new key.
        view1 = store.open_recent("WLC-1", KEY1, meta.snapshot_id)
        self.assertIsNotNone(view1)
        self.assertTrue(store.active_recent("WLC-1", KEY1, meta.snapshot_id, run.run_id))
        store.discard(KEY1)
        self.assertFalse(store.active_recent("WLC-1", KEY1, meta.snapshot_id, run.run_id))
        self.assertIsNotNone(store.recent_metadata("WLC-1", INVENTORY))

        # Open -> advance 301s (grant TTL 300s expires) -> grant invalid, snapshot still retained.
        view2 = store.open_recent("WLC-1", KEY2, meta.snapshot_id)
        self.assertIsNotNone(view2)
        clock.advance(301)
        self.assertFalse(store.active_recent("WLC-1", KEY2, meta.snapshot_id, run.run_id))
        self.assertIsNone(store.read_recent("WLC-1", KEY2, meta.snapshot_id, run.run_id, INVENTORY))
        self.assertEqual(store.recent_stats()["grants"], 0)
        self.assertEqual(store.recent_stats()["snapshots"], 1)

        # Advance 600s and 6,000s without sleep -> recent snapshot still openable with fresh grant.
        for elapsed, key in ((600, KEY3), (6000, KEY4)):
            clock.advance(elapsed)
            reopened = store.open_recent("WLC-1", key, meta.snapshot_id)
            self.assertIsNotNone(reopened)
            payload = store.read_recent("WLC-1", key, meta.snapshot_id, run.run_id, INVENTORY)
            self.assertEqual(payload["raw"], "INVENTORY-RAW")
            store.discard(key)

    def test_epoch_invalidation_blocks_late_publish_and_stop_only_cancels_in_flight(self):
        store, clock = self.make_store()
        epoch = store.identity_epoch("WLC-1")
        run1 = store.begin_recent("WLC-1", epoch, "tok-1")
        self.stage_command(run1, raw=b"CONFIRMED", normalized="CONFIRMED")
        meta1 = store.publish_recent(run1)[RADIO]

        # Normal stop cancels only in-flight writer; published recent snapshot remains openable.
        in_flight = store.begin_recent("WLC-1", epoch, "tok-2")
        self.stage_command(in_flight, raw=b"IN-FLIGHT", normalized="IN-FLIGHT")
        store.stop_device("WLC-1")
        self.assertEqual(store.publish_recent(in_flight), {})
        self.assertEqual(store.recent_metadata("WLC-1", RADIO).snapshot_id, meta1.snapshot_id)
        view = store.open_recent("WLC-1", KEY1, meta1.snapshot_id)
        self.assertEqual(store.read_recent("WLC-1", KEY1, meta1.snapshot_id, run1.run_id, RADIO)["raw"], "CONFIRMED")

        # Device/account epoch invalidation discards snapshots, grants, and blocks late publish.
        late = store.begin_recent("WLC-1", epoch, "tok-3")
        self.stage_command(late, raw=b"LATE", normalized="LATE")
        store.invalidate_owner("WLC-1")
        self.assertGreater(store.identity_epoch("WLC-1"), epoch)
        self.assertFalse(store.active_recent("WLC-1", KEY1, meta1.snapshot_id, run1.run_id))
        self.assertIsNone(store.recent_metadata("WLC-1", RADIO))
        self.assertEqual(store.publish_recent(late), {})
        self.assertIsNone(store.open_recent("WLC-1", KEY2, meta1.snapshot_id))

        # Global clear (account change / handoff) bumps all owners' epochs.
        epoch_wlc2 = store.identity_epoch("WLC-2")
        late2 = store.begin_recent("WLC-2", epoch_wlc2, "tok-4")
        self.stage_command(late2, raw=b"LATE2", normalized="LATE2")
        store.clear()
        self.assertGreater(store.identity_epoch("WLC-2"), epoch_wlc2)
        self.assertEqual(store.publish_recent(late2), {})

    def test_passive_observer_isolates_preview_and_staging_exceptions(self):
        store, _ = self.make_store()
        epoch = store.identity_epoch("WLC-1")
        run = store.begin_recent("WLC-1", epoch, "tok-1")

        def broken_preview(_text):
            raise RuntimeError("injected preview failure")

        # Preview exception must not propagate and must still allow snapshot publication.
        self.stage_command(run, RADIO, raw=b"BAD-RADIO", normalized="BAD-RADIO",
                           status="parse_error", preview_rows=broken_preview)
        published = store.publish_recent(run)
        self.assertEqual(published[RADIO].availability, "available")

        # Staging limit (8 concurrent writers) omits excess capture cleanly with capacity_limited metadata.
        active_runs = [store.begin_recent(f"WLC-{i}", store.identity_epoch(f"WLC-{i}"), f"t-{i}")
                       for i in range(RECENT_MAX_STAGING)]
        self.assertEqual(store.recent_stats()["staging"], RECENT_MAX_STAGING)
        overflow = store.begin_recent("WLC-1", epoch, "tok-overflow")
        callback_fired = []
        overflow.on_discard(lambda: callback_fired.append(True))
        self.assertEqual(callback_fired, [True])
        self.stage_command(overflow, CPU, raw=b"CPU-OVERFLOW", normalized="CPU-OVERFLOW")
        overflow_pub = store.publish_recent(overflow)
        self.assertEqual(overflow_pub[CPU].availability, "capacity_limited")
        self.assertIsNone(overflow_pub[CPU].snapshot_id)
        for r in active_runs:
            store.cancel_run(r)
        self.assertEqual(store.recent_stats()["staging"], 0)

    def test_capacity_budgets_deterministic_eviction_and_pinned_protection(self):
        # 1) Snapshot count cap and deterministic (last_accessed, snapshot_id) eviction.
        store, clock = self.make_store(recent_max_snapshots=3, recent_max_bytes=RECENT_MAX_BYTES)
        metas = {}
        for idx, owner in enumerate(("WLC-1", "WLC-2", "WLC-3")):
            clock.advance(10)
            r = store.begin_recent(owner, store.identity_epoch(owner), f"t-{idx}")
            self.stage_command(r, RADIO, raw=f"RAW-{owner}".encode(), normalized=f"NORM-{owner}")
            metas[owner] = store.publish_recent(r)[RADIO]

        # Pin WLC-1 (oldest) so WLC-2 (next oldest unpinned) must be evicted instead.
        view1 = store.open_recent("WLC-1", KEY1, metas["WLC-1"].snapshot_id)
        self.assertIsNotNone(view1)
        clock.advance(10)
        r4 = store.begin_recent("WLC-4", store.identity_epoch("WLC-4"), "t-4")
        self.stage_command(r4, RADIO, raw=b"RAW-WLC-4", normalized="NORM-WLC-4")
        metas["WLC-4"] = store.publish_recent(r4)[RADIO]

        self.assertEqual(store.recent_stats()["snapshots"], 3)
        self.assertEqual(store.recent_metadata("WLC-2", RADIO).availability, "evicted")
        self.assertIsNone(store.recent_metadata("WLC-2", RADIO).snapshot_id)
        self.assertEqual(store.unavailable_reason("WLC-2", metas["WLC-2"].snapshot_id), "evicted")
        self.assertIsNotNone(store.read_recent("WLC-1", KEY1, metas["WLC-1"].snapshot_id, metas["WLC-1"].run_id, RADIO))

        # 2) Same-command replacement frees unpinned previous snapshot first without evicting peers.
        clock.advance(10)
        r4_next = store.begin_recent("WLC-4", store.identity_epoch("WLC-4"), "t-4b")
        self.stage_command(r4_next, RADIO, raw=b"RAW-WLC-4-NEW", normalized="NORM-WLC-4-NEW")
        meta4_new = store.publish_recent(r4_next)[RADIO]
        self.assertEqual(meta4_new.availability, "available")
        self.assertEqual(store.recent_stats()["snapshots"], 3)
        # WLC-3 was NOT evicted because WLC-4's own previous unpinned snapshot was reclaimed first.
        self.assertEqual(store.recent_metadata("WLC-3", RADIO).availability, "available")

        # 3) When all snapshots are pinned, new capture is omitted with capacity_limited
        #    and does NOT pretend the pinned previous snapshot belongs to the new attempt.
        view3 = store.open_recent("WLC-3", KEY2, metas["WLC-3"].snapshot_id)
        view4 = store.open_recent("WLC-4", KEY3, meta4_new.snapshot_id)
        self.assertIsNotNone(view3)
        self.assertIsNotNone(view4)
        # No double-counting when opening a second grant on an already-pinned snapshot.
        view4_b = store.open_recent("WLC-4", KEY4, meta4_new.snapshot_id)
        self.assertIsNotNone(view4_b)
        self.assertEqual(store.recent_stats()["snapshots"], 3)
        self.assertEqual(store.recent_stats()["pinned"], 3)

        clock.advance(10)
        r4_blocked = store.begin_recent("WLC-4", store.identity_epoch("WLC-4"), "t-4c")
        self.stage_command(r4_blocked, RADIO, raw=b"RAW-BLOCKED", normalized="NORM-BLOCKED")
        blocked_meta = store.publish_recent(r4_blocked)[RADIO]
        self.assertEqual(blocked_meta.availability, "capacity_limited")
        self.assertEqual(blocked_meta.relation, "previous_attempt")
        self.assertEqual(blocked_meta.snapshot_id, meta4_new.snapshot_id)
        self.assertEqual(blocked_meta.run_id, meta4_new.run_id)
        self.assertNotEqual(blocked_meta.run_id, r4_blocked.run_id)

        # Max grants = 4 enforced.
        with self.assertRaises(ValueError):
            store.open_recent("WLC-1", KEY5, metas["WLC-1"].snapshot_id)

    def test_byte_budget_and_default_128_snapshot_and_32_mib_constants(self):
        self.assertEqual(RECENT_MAX_BYTES, 32 * 1024 * 1024)
        self.assertEqual(RECENT_MAX_SNAPSHOTS, 128)
        self.assertEqual(RECENT_MAX_STAGING, 8)
        probe_store, _ = self.make_store()
        probe_run = probe_store.begin_recent("WLC-0", 0, "t0")
        self.stage_command(probe_run, RADIO, raw=b"A" * 300, normalized="A" * 300)
        probe_store.publish_recent(probe_run)
        one_size = probe_store.recent_stats()["bytes"]
        budget = one_size + one_size // 2

        store, clock = self.make_store(recent_max_bytes=budget, recent_max_snapshots=10)
        r1 = store.begin_recent("WLC-1", 0, "t1")
        self.stage_command(r1, RADIO, raw=b"A" * 300, normalized="A" * 300)
        m1 = store.publish_recent(r1)[RADIO]
        self.assertEqual(m1.availability, "available")
        clock.advance(5)
        r2 = store.begin_recent("WLC-2", 0, "t2")
        self.stage_command(r2, RADIO, raw=b"B" * 300, normalized="B" * 300)
        m2 = store.publish_recent(r2)[RADIO]
        self.assertEqual(m2.availability, "available")
        # WLC-1 was evicted to fit WLC-2 within logical byte budget.
        self.assertLessEqual(store.recent_stats()["bytes"], budget)
        self.assertEqual(store.recent_metadata("WLC-1", RADIO).availability, "evicted")

        # Single snapshot exceeding entire byte budget fails cleanly without evicting WLC-2.
        r3 = store.begin_recent("WLC-3", 0, "t3")
        self.stage_command(r3, RADIO, raw=b"C" * budget, normalized="C" * budget)
        m3 = store.publish_recent(r3)[RADIO]
        self.assertEqual(m3.availability, "capacity_limited")
        self.assertIsNone(m3.snapshot_id)
        self.assertEqual(store.recent_metadata("WLC-2", RADIO).availability, "available")

    def test_unattributable_keeps_previous_snapshot_with_previous_attempt_relation(self):
        store, clock = self.make_store()
        r1 = store.begin_recent("WLC-1", 0, "t1")
        self.stage_command(r1, RADIO, raw=b"GOOD", normalized="GOOD")
        m1 = store.publish_recent(r1)[RADIO]

        clock.advance(60)
        r2 = store.begin_recent("WLC-1", 0, "t2")
        r2.receive(RADIO, raw=b"", normalized="", status="unavailable", page_transitions=0, prompt_seen=False)
        r2.finish(RADIO, "", {"blocks": []}, {"command_key": RADIO}, status="transport_error")
        m2 = store.publish_recent(r2)[RADIO]
        self.assertEqual(m2.availability, "unattributable")
        self.assertEqual(m2.relation, "previous_attempt")
        self.assertEqual(m2.snapshot_id, m1.snapshot_id)
        self.assertEqual(m2.run_id, m1.run_id)
        # First-ever unattributable has no snapshot_id.
        r3 = store.begin_recent("WLC-2", 0, "t3")
        r3.receive(RADIO, raw=b"", normalized="", status="unavailable", page_transitions=0, prompt_seen=False)
        r3.finish(RADIO, "", {"blocks": []}, {"command_key": RADIO}, status="transport_error")
        m3 = store.publish_recent(r3)[RADIO]
        self.assertEqual((m3.availability, m3.relation, m3.snapshot_id), ("unattributable", "same_attempt", None))

    def test_discard_callbacks_execute_outside_store_lock(self):
        store, _ = self.make_store()
        lock_free = []

        def probe_lock():
            # Acquire store._lock from another thread; succeeds only if caller released it.
            acquired = []
            def worker():
                ok = store._lock.acquire(blocking=False)
                if ok:
                    store._lock.release()
                acquired.append(ok)
            t = threading.Thread(target=worker)
            t.start()
            t.join(timeout=2)
            lock_free.append(acquired == [True])

        detail = store.start("WLC-1", KEY1)
        detail.on_discard(probe_lock)
        store.discard(KEY1)

        recent = store.begin_recent("WLC-1", 0, "t1")
        recent.on_discard(probe_lock)
        store.stop_device("WLC-1")

        recent2 = store.begin_recent("WLC-1", 0, "t2")
        recent2.on_discard(probe_lock)
        store.invalidate_owner("WLC-1")

        self.assertEqual(lock_free, [True, True, True])

    def test_truncation_flag_distinguished_from_parse_status(self):
        store, _ = self.make_store()
        run = store.begin_recent("WLC-1", 0, "t1")
        run.receive(RADIO, raw=b"X" * (RAW_LIMIT + 10), normalized="X" * (TEXT_LIMIT + 10),
                    status="complete", page_transitions=0, prompt_seen=True)
        run.finish(RADIO, "X" * 10, {"blocks": []}, {"command_key": RADIO}, status="parsed")
        meta = store.publish_recent(run)[RADIO]
        self.assertTrue(meta.truncated)
        self.assertEqual(meta.parse_status, "parsed")
        self.assertEqual(meta.availability, "available")

    def test_capture_on_off_identical_cli_calls_and_parsed_results_at_600_radios_and_2000_aps(self):
        from awqm.diagnostic import collect_readings
        from awqm.ssh_shell import ShellSession
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport
        from tools.fixtures.fixture_session import FixtureSession, table

        base = dict(FixtureSession(1).responses)
        radio_rows = [
            [f"한글AP-{i:04d}", "GRP", "535", f"192.0.{i // 250}.{i % 250 + 1}",
             "5" if i % 2 == 0 else "2.4", "AP:44+" if i % 2 == 0 else "AP:6",
             "18/24", "-94/ 32/ 4", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"]
            for i in range(1, 601)
        ]
        inv_rows = [
            [f"AP-{i:04d}", "GRP", "535", f"198.18.{i // 250}.{i % 250 + 1}", "Up 1d",
             "198.51.100.1", "198.51.100.9", f"02:00:{i // 65536:02x}:{(i // 256) % 256:02x}:{i % 256:02x}:01", f"S{i:04d}"]
            for i in range(1, 2001)
        ]
        base[RADIO] = table(
            "APs Radios information",
            ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"],
            radio_rows, "Total Radios:600",
        )
        base[INVENTORY] = table(
            "AP Database",
            ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
            inv_rows, "Total APs:2000",
        )
        prompt = b"(SCALE) [md] # "

        def run_pass(capture_obj):
            script = {"no paging\n": [b"no paging\r\n" + prompt]}
            for cmd, body in base.items():
                encoded = (cmd + "\r\n" + body.replace("\n", "\r\n") + "\r\n").encode("utf-8") + prompt
                if cmd == CPU:
                    # Include ANSI color + bidi control in raw CPU echo test? Keep valid SGR ANSI around text.
                    encoded = b"show cpuload\r\n\x1b[32muser 10%, system 10%, idle 80%\x1b[0m\r\n" + prompt
                script[cmd + "\n"] = [encoded]
            channel = InteractiveChannel([prompt], script)
            clock = Clock()
            shell = ShellSession(Transport(channel), clock.now, clock.sleep)
            shell.open()
            try:
                readings, _, outcomes = collect_readings(
                    shell, clock=clock.now, wall=lambda: 1700000000.0,
                    budget=120, continue_on_denied=True, capture=capture_obj,
                )
            finally:
                shell.close()
            return channel.sent, readings, [(o["command"], o["status"], o.get("rows")) for o in outcomes]

        sent_off, readings_off, summary_off = run_pass(None)
        store, _ = self.make_store()
        recent = store.begin_recent("WLC-1", 0, "tok-parity")
        sent_on, readings_on, summary_on = run_pass(recent)
        published = store.publish_recent(recent)

        self.assertEqual(sent_on, sent_off)
        self.assertEqual(summary_on, summary_off)
        self.assertEqual(readings_on, readings_off)
        self.assertEqual(len(readings_on[RADIO]), 600)
        self.assertEqual(len(readings_on[INVENTORY]), 2000)
        self.assertEqual(published[RADIO].parse_status, "parsed")
        self.assertEqual(published[INVENTORY].parse_status, "parsed")
        self.assertTrue(published[INVENTORY].truncated)
        # Verify ANSI escaped in CPU raw pane and Korean Unicode preserved in Radio.
        cpu_grant = store.open_recent("WLC-1", KEY1, published[CPU].snapshot_id)
        cpu_payload = store.read_recent("WLC-1", KEY1, cpu_grant.snapshot_id, cpu_grant.run_id, CPU)
        self.assertIn("\\x1b[32m", cpu_payload["raw"])
        self.assertNotIn("\x1b", cpu_payload["raw"])
        radio_grant = store.open_recent("WLC-1", KEY2, published[RADIO].snapshot_id)
        radio_payload = store.read_recent("WLC-1", KEY2, radio_grant.snapshot_id, radio_grant.run_id, RADIO)
        self.assertIn("한글AP-0001", radio_payload["raw"])
        self.assertIn("한글AP-0001", radio_payload["normalized"])

    def test_pager_repeat_timeout_and_cancellation_classification(self):
        from awqm.diagnostic import collect_readings
        from awqm.ssh_shell import ShellSession
        from test_cli_response import InteractiveChannel
        from test_scheduler import Clock, Transport

        prompt = b"(PAGER) [md] # "
        # 1) Paged response across 2 pages succeeds and records page_transitions=1.
        page1 = (
            b"show ap radio-summary\r\n"
            b"APs Radios information\r\n"
            b"----------------------\r\n"
            b"Name      Group   AP Type   IP Address   Band   Mode     EIRP/MaxEIRP   NF/U/I\r\n"
            b"----      -----   -------   ----------   ----   ----     ------------   ------\r\n"
            b"AP-1      G       535       192.0.2.1    5      AP:44+   18/24          -94/ 10/ 2\r\n"
            b"--More--"
        )
        erase = b"\b" * 8 + b" " * 8 + b"\b" * 8
        page2 = (
            erase +
            b"AP-2      G       535       192.0.2.2    2.4    AP:6     12/20          -95/ 20/ 3\r\n"
            b"Total Radios:2\r\n" + prompt
        )
        script = {
            "no paging\n": [b"no paging\r\n% Invalid input detected\r\n" + prompt],
            "show cpuload\n": [b"show cpuload\r\nuser 10%, system 5%, idle 85%\r\n" + prompt],
            "show ap radio-summary\n": [page1],
            " ": [page2],
        }
        channel = InteractiveChannel([prompt], script)
        clock = Clock()
        shell = ShellSession(Transport(channel), clock.now, clock.sleep)
        shell.open()
        store, _ = self.make_store()
        run = store.begin_recent("WLC-1", 0, "tok-pager")
        from awqm.diagnostic import COMMANDS
        readings, _, outcomes = collect_readings(
            shell, clock=clock.now, wall=lambda: 1700000000.0,
            commands=COMMANDS[:2], continue_on_denied=True, capture=run,
        )
        shell.close()
        published = store.publish_recent(run)
        self.assertEqual(len(readings[RADIO]), 2)
        grant = store.open_recent("WLC-1", KEY1, published[RADIO].snapshot_id)
        payload = store.read_recent("WLC-1", KEY1, grant.snapshot_id, grant.run_id, RADIO)
        self.assertEqual((payload["transport"], payload["page_transitions"], payload["prompt_seen"]),
                         ("complete", 1, True))
        self.assertFalse(payload["incomplete"])
        store.discard(KEY1)

        # 2) Timeout with attributable partial bytes publishes incomplete timeout snapshot.
        timeout_script = {
            "no paging\n": [b"no paging\r\n" + prompt],
            "show cpuload\n": [b"show cpuload\r\nuser 10%, system 5%, idle 85%\r\n" + prompt],
            "show ap radio-summary\n": [b"show ap radio-summary\r\nAPs Radios information\r\nPARTIAL-TIMEOUT\r\n"],
        }
        ch2 = InteractiveChannel([prompt], timeout_script)
        clock2 = Clock()
        shell2 = ShellSession(Transport(ch2), clock2.now, clock2.sleep)
        shell2.open()
        run2 = store.begin_recent("WLC-2", 0, "tok-timeout")
        _, _, outcomes2 = collect_readings(
            shell2, clock=clock2.now, wall=lambda: 1700000060.0,
            commands=COMMANDS[:2], continue_on_denied=True, capture=run2,
        )
        shell2.close()
        pub2 = store.publish_recent(run2)
        self.assertEqual(outcomes2[-1]["status"], "transport_error")
        g2 = store.open_recent("WLC-2", KEY2, pub2[RADIO].snapshot_id)
        p2 = store.read_recent("WLC-2", KEY2, g2.snapshot_id, g2.run_id, RADIO)
        self.assertEqual((p2["transport"], p2["status"], p2["prompt_seen"], p2["incomplete"]),
                         ("timeout", "transport_error", False, True))
        self.assertIn("PARTIAL-TIMEOUT", p2["raw"])
        store.discard(KEY2)

        # 3) Cancelled run before publish leaves recent cache untouched.
        run3 = store.begin_recent("WLC-2", 0, "tok-cancel")
        self.stage_command(run3, RADIO, raw=b"SHOULD-NOT-PUBLISH", normalized="SHOULD-NOT-PUBLISH")
        self.assertEqual(store.publish_recent(run3, is_cancelled=lambda: True), {})
        self.assertEqual(store.recent_metadata("WLC-2", RADIO).snapshot_id, pub2[RADIO].snapshot_id)


if __name__ == "__main__":
    unittest.main()
