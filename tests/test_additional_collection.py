import sqlite3
from types import SimpleNamespace
import math
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor, _Slot
from awqm.maintenance import Maintenance, verify as verify_backup
from awqm.retention import RawHistoryChoice
from awqm.storage import day_start
from test_device_monitor import Session, profile, until
from test_retention import DAY, prepare, sample


class RawHistoryChoiceTests(unittest.TestCase):
    @staticmethod
    def roomy_disk(_path):
        # Test the retention choice, not the host temporary filesystem's space.
        return SimpleNamespace(total=100 * 2**30, used=20 * 2**30, free=80 * 2**30)

    def test_legacy_window_does_not_authorize_periodic_raw_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root)
            choice = RawHistoryChoice(root)
            maint = Maintenance(store, root / "backup", clock=lambda: day_start("20261118"),
                                core_only=True, raw_history_choice=choice, usage=self.roomy_disk)
            raw = store.root / f"radio_{DAY}.db"
            self.assertIsNone(choice.get())
            maint.tick(force=True)
            self.assertTrue(raw.exists())
            for days in (30, None, 14):
                choice.set(days)
                self.assertEqual(RawHistoryChoice(root).get(), days)
                maint.tick(force=True)
                self.assertTrue(raw.exists())
            with closing(sqlite3.connect(store.root / "core.db")) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertTrue(list(store.root.glob("radio_5m_*.db")))
            self.assertFalse(list((root / "backup").glob("aggregate-*")))
            store.close()

    def test_held_day_cools_down_without_blocking_next_day_or_changed_window(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root, open_incident=True)
            next_day = "20261102"
            now = day_start("20261118")
            store.save(sample(day_start(next_day) + 3600))
            store.aggregate_day(next_day, now)
            choice = RawHistoryChoice(root)
            choice.set(7)
            maint = Maintenance(store, root / "backup", clock=lambda: now, core_only=True, raw_history_choice=choice, usage=self.roomy_disk)
            with patch("awqm.maintenance.verify", wraps=verify_backup) as verify:
                self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "open_incident_evidence")
                self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "retired")
                self.assertFalse((store.root / f"radio_{next_day}.db").exists())
                self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "cooldown")
                self.assertEqual(verify.call_count, 0)  # Creation already checked and hashed the copies.
                choice.set(14)
                self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "open_incident_evidence")
                now += 86401
                self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "open_incident_evidence")
                self.assertEqual(verify.call_count, 1)
                self.assertTrue((store.root / f"radio_{DAY}.db").exists())
            store.close()

    def test_changed_backup_refuses_deletion_and_rate_limits_full_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root, open_incident=True)
            now = day_start("20261210")
            choice = RawHistoryChoice(root)
            maint = Maintenance(store, root / "backup", clock=lambda: now, core_only=True, raw_history_choice=choice, usage=self.roomy_disk)
            choice.set(7)
            self.assertEqual(maint._selected_raw_history(now, choice.get(), "normal"), "open_incident_evidence")
            backup = root / "backup" / maint.state["raw_history_backup"]
            with (backup / "core.db").open("ab") as output:
                output.write(b"fixture corruption")
            with patch("awqm.maintenance.verify", wraps=verify_backup) as verify:
                for days in (14, 30):
                    choice.set(days)
                    with self.assertRaises(ValueError):
                        maint._selected_raw_history(now, choice.get(), "normal")
                self.assertEqual(verify.call_count, 1)
            self.assertTrue((store.root / f"radio_{DAY}.db").exists())
            store.close()

    def test_open_incident_and_disk_protection_hold_the_expired_day(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root, open_incident=True)
            choice = RawHistoryChoice(root)
            choice.set(7)
            maint = Maintenance(store, root / "backup", clock=lambda: day_start("20261118"),
                                core_only=True, raw_history_choice=choice, usage=self.roomy_disk)
            result = maint._selected_raw_history(day_start("20261118"), 7, "normal")
            self.assertEqual(result, "open_incident_evidence")
            self.assertTrue((store.root / f"radio_{DAY}.db").exists())
            self.assertEqual(maint._selected_raw_history(day_start("20261118"), 7, "critical"), "disk_protection")
            with self.assertRaises(ValueError):
                choice.set(True)
            store.close()


class CollectionRecoveryTests(unittest.TestCase):
    def exercise_stall(self, *, manual_stop=False, unconfirmed=False, release_states=None):
        log = []
        first_poll = threading.Event()
        closing = threading.Event()
        allow_close = threading.Event()
        recovered = threading.Event()
        releases = iter(release_states or ["released"])
        release_reads = []

        class StalledSession(Session):
            def close(self):
                closing.set()
                if not allow_close.wait(3):
                    raise RuntimeError("fixture teardown timed out")
                if unconfirmed:
                    raise RuntimeError("synthetic close failure")
                log.append("ssh-released")
                super().close()

        @contextmanager
        def owner():
            log.append("lease-acquired")
            try:
                yield
            finally:
                log.append("lease-released")

        class Diagnostics:
            def open_writer(self, device): log.append("writer-open")
            def close_writer(self): log.append("writer-closed")
            def disconnect(self, dev_id, session): log.append("db-detached")
            def check_ready(self): pass
            def recovery_state(self, dev_id):
                assert "db-detached" in log
                release_reads.append(dev_id)
                return next(releases)
            def status(self): return {"storage_error": None}

        def factory(*args, **kwargs):
            first = "connected" not in log
            log.append("connected")
            return StalledSession() if first else Session()

        def poll(device, session, stopped, *args, **kwargs):
            (first_poll if isinstance(session, StalledSession) else recovered).set()
            stopped.wait(4)
            return {}

        monitor = DeviceMonitor(factory, diagnostics=Diagnostics(), owner_factory=owner)
        with patch.object(monitor, "_poll", side_effect=poll), patch("awqm.device_monitor.RECOVERY_DRAIN_RECHECKS", (0.01, 0.02)):
            try:
                monitor.start(profile(), "fixture").result(3)
                self.assertTrue(first_poll.wait(3))
                with monitor._changed:
                    slot = monitor._slots[profile().id]
                    self.assertEqual(monitor._find_stalled_locked(slot.poll_progress + 179), [])
                    self.assertEqual(len(monitor._find_stalled_locked(slot.poll_progress + 180)), 1)
                    slot.recovery_due = time.monotonic()
                self.assertTrue(closing.wait(3))
                self.assertEqual(log.count("connected"), 1)
                if manual_stop:
                    monitor.stop(profile().id)
                allow_close.set()
                if manual_stop or unconfirmed or (release_states and release_states[-1] != "released"):
                    until(lambda: not monitor._slots)
                    self.assertEqual(log.count("connected"), 1)
                    if manual_stop:
                        self.assertEqual(monitor.state(profile().id)["status"], "중지됨")
                    if release_states:
                        self.assertEqual(monitor.recovery_log()[-1]["code"], "COLLECTION_RECOVERY_HELD")
                        self.assertEqual(len(release_reads), len(release_states))
                else:
                    self.assertTrue(recovered.wait(3))
                    self.assertEqual(log[:9], ["lease-acquired", "writer-open", "connected", "ssh-released",
                                               "db-detached", "writer-closed", "lease-released",
                                               "lease-acquired", "writer-open"])
                    self.assertEqual(log.count("connected"), 2)
            finally:
                allow_close.set()
                monitor.close()

    def test_stalled_collection_waits_for_ssh_writer_and_lease(self):
        self.exercise_stall()

    def test_only_shared_transient_writes_get_a_bounded_recheck(self):
        self.exercise_stall(release_states=["pending_writes", "released"])
        self.exercise_stall(release_states=["pending_writes"] * 3)
        self.exercise_stall(release_states=["unconfirmed"])

    def test_operator_stop_cancels_pending_recovery(self):
        self.exercise_stall(manual_stop=True)

    def test_unconfirmed_ssh_close_prevents_recovery(self):
        self.exercise_stall(unconfirmed=True)

    def test_retry_delays_limit_and_scheduled_work(self):
        monitor = DeviceMonitor(session_factory=lambda *_: None)
        slot = _Slot()
        monitor._slots["fixture"] = slot
        monitor._states["fixture"] = {}
        with monitor._changed:
            slot.poll_progress = 0
            slot.scheduled_until = 600
            monitor._find_stalled_locked(400)
            self.assertFalse(slot.stopped.is_set())
            slot.waiting_for_capacity = True
            monitor._find_stalled_locked(900)
            self.assertFalse(slot.stopped.is_set())
            slot.waiting_for_capacity = False
            for delay in (5, 15, 30, None):
                slot.stopped.clear()
                slot.poll_progress = 0
                monitor._find_stalled_locked(900)
                self.assertTrue(slot.stopped.is_set())
                self.assertEqual(slot.recovery_due, None if delay is None else 900 + delay)
        events = monitor.recovery_log()
        self.assertEqual([event["attempt"] for event in events], [1, 2, 3, 3])
        self.assertEqual(monitor.recovery_log(3)[0]["code"], "COLLECTION_RECOVERY_LIMIT")

    def test_retry_budget_only_resets_after_sustained_good_rounds(self):
        slot = _Slot(recovery_attempts=2)
        for now in (0, 1, 2):
            slot.observe_recovery(True, now, 60)
        self.assertEqual(slot.recovery_attempts, 2)
        slot.observe_recovery(False, 120, 60)
        for now in (180, 240, 300):
            slot.observe_recovery(True, now, 60)
        self.assertEqual(slot.recovery_attempts, 2)
        slot.observe_recovery(True, 360, 60)
        self.assertEqual(slot.recovery_attempts, 0)

    def test_stop_starts_at_exact_deadline_with_fractional_monotonic_origin(self):
        monitor = DeviceMonitor(session_factory=lambda *_: None)
        slot = _Slot(poll_progress=76.4, session=object())
        monitor._slots["fixture"] = slot
        monitor._states["fixture"] = {}
        deadline = slot.poll_progress + 180
        with monitor._changed:
            self.assertEqual(monitor._find_stalled_locked(math.nextafter(deadline, -math.inf)), [])
            self.assertEqual(monitor._find_stalled_locked(deadline), [slot.session])
