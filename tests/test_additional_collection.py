import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor, _Slot
from awqm.maintenance import Maintenance
from awqm.retention import RawHistoryChoice
from awqm.storage import day_start
from test_device_monitor import Session, profile, until
from test_retention import DAY, prepare


class RawHistoryChoiceTests(unittest.TestCase):
    def test_existing_data_is_retained_until_an_explicit_choice_expires(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root)
            choice = RawHistoryChoice(root)
            maint = Maintenance(store, root / "backup", clock=lambda: day_start("20261118"),
                                core_only=True, raw_history_choice=choice)
            raw = store.root / f"radio_{DAY}.db"
            self.assertIsNone(choice.get())
            maint.tick(force=True)
            self.assertTrue(raw.exists())
            for days in (30, None, 14):
                choice.set(days)
                self.assertEqual(RawHistoryChoice(root).get(), days)
                maint.tick(force=True)
                self.assertEqual(raw.exists(), days != 14)
            with closing(sqlite3.connect(store.root / "core.db")) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertTrue(list(store.root.glob("radio_5m_*.db")))
            self.assertTrue(list((root / "backup").glob("aggregate-*")))
            store.close()

    def test_open_incident_and_disk_protection_hold_the_expired_day(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store, _ = prepare(root, open_incident=True)
            choice = RawHistoryChoice(root)
            choice.set(7)
            maint = Maintenance(store, root / "backup", clock=lambda: day_start("20261118"),
                                core_only=True, raw_history_choice=choice)
            result = maint.tick(force=True)
            self.assertEqual(result["retention"], "open_incident_evidence")
            self.assertTrue((store.root / f"radio_{DAY}.db").exists())
            self.assertEqual(maint._selected_raw_history(day_start("20261118"), 7, "critical"), "disk_protection")
            with self.assertRaises(ValueError):
                choice.set(True)
            store.close()


class CollectionRecoveryTests(unittest.TestCase):
    def exercise_stall(self, *, manual_stop=False, unconfirmed=False):
        log = []
        first_poll = threading.Event()
        closing = threading.Event()
        allow_close = threading.Event()
        recovered = threading.Event()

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
            def recovery_released(self, dev_id): return "db-detached" in log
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
        with patch.object(monitor, "_poll", side_effect=poll):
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
                if manual_stop or unconfirmed:
                    until(lambda: not monitor._slots)
                    self.assertEqual(log.count("connected"), 1)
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
