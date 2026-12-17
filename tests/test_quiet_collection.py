"""Deterministic KST settings and synthetic local scheduler coverage."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm import device_monitor as dm
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb


class QuietCollectionTests(unittest.TestCase):
    def test_saved_policy_readback_never_substitutes_defaults_for_invalid_file(self):
        from awqm.collection_policy import CollectionPolicy, POLICY_FILE, read_saved_collection_policy, save_collection_policy
        from json import dumps
        with TemporaryDirectory() as root:
            self.assertIsNone(read_saved_collection_policy(root))
            saved=save_collection_policy(root,CollectionPolicy(business_interval=120),now=123)
            self.assertEqual(read_saved_collection_policy(root),saved)
            file=Path(root)/POLICY_FILE
            for raw in ("{}",dumps(dict(saved.to_dict(),policy_version="forged")),"[]","{"+" "*132000):
                file.write_text(raw,encoding="utf-8")
                self.assertIsNone(read_saved_collection_policy(root))

    def test_kst_weekday_edges_and_full_weekend(self):
        monitor = dm.DeviceMonitor(interval=60)
        try:
            for utc, expected in [
                ("2026-12-11T07:59", 60), ("2026-12-11T08:00", 120),
                ("2026-12-12T03:00", 120), ("2026-12-13T03:00", 120),
                ("2026-12-13T23:00", 60), ("2026-12-13T22:59", 120),
            ]:
                wall = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).timestamp()
                with self.subTest(utc=utc), patch.object(dm.time, "time", return_value=wall):
                    self.assertEqual(monitor.collection_cadence()["effective_seconds"], 60)
                    monitor.configure_quiet_collection(True)
                    self.assertEqual(monitor.collection_cadence()["effective_seconds"], expected)
                    self.assertEqual(monitor.collection_cadence()["base_seconds"], 60)
                    monitor.configure_quiet_collection(False)
        finally:
            monitor.close()

    def test_explicit_choice_persists_and_base_setting_is_independent(self):
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            self.assertFalse(profiles.quiet_collection())
            profiles.set_poll_interval(600)
            profiles.set_quiet_collection(True)
            reopened = Profiles(Path(root))
            self.assertTrue(reopened.quiet_collection())
            self.assertEqual(reopened.poll_interval(), 600)
            with self.assertRaises(ValueError):
                reopened.set_quiet_collection(1)
            reopened.set_quiet_collection(False)
            self.assertFalse(Profiles(Path(root)).quiet_collection())

    def test_manual_request_cannot_bypass_active_quiet_round(self):
        monitor = dm.DeviceMonitor(interval=60)
        slot = dm._Slot()
        p = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        try:
            monitor.configure_quiet_collection(True)
            with monitor._lock:
                monitor._slots[p.id] = slot
                monitor._states[p.id] = dict(dm._initial(p), running=True)
                slot.session = object()
            wall = datetime(2026, 12, 12, 3, tzinfo=timezone.utc).timestamp()
            with patch.object(dm.time, "time", return_value=wall):
                self.assertEqual(monitor.request_poll(p.id), "scheduled")
                self.assertFalse(slot.retry_poll)
                self.assertEqual(monitor.state(p.id)["manual_refresh"]["state"], "quiet_schedule")
        finally:
            with monitor._lock:
                monitor._slots.pop(p.id, None)
            monitor.close()

    def test_settings_api_and_synthetic_worker_use_doubled_round(self):
        from tools.fixtures.fixture_session import FixtureSession
        from test_device_monitor import until
        with TemporaryDirectory() as root:
            profiles = Profiles(Path(root))
            opened = []
            def wire(*args, **kwargs):
                opened.append(True)
                return FixtureSession(1)
            monitor = dm.DeviceMonitor(wire, interval=60)
            web = DeviceWeb(profiles, monitor)
            p = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
            wall = datetime(2026, 12, 12, 3, tzinfo=timezone.utc).timestamp()
            try:
                with patch.object(dm.time, "time", return_value=wall):
                    self.assertEqual(web.dispatch({"action":"quiet_collection","enabled":True}), {"ok":True})
                    read = web.dispatch({"action":"read","id":None,"table":"장비","page":0})
                    self.assertEqual(read["quiet_collection"]["effective_seconds"], 120)
                    self.assertEqual(read["interval"], 60)
                    monitor.start(p, "fixture")
                    until(lambda: monitor.state(p.id).get("next_poll_at") is not None)
                    state = monitor.state(p.id)
                    self.assertAlmostEqual(state["next_poll_at"] - wall, 120, delta=3)
                    self.assertEqual(monitor.request_poll(p.id), "scheduled")
                    self.assertEqual(opened, [True])
            finally:
                monitor.close()

    def test_cadence_read_model_does_not_wait_on_worker_lock(self):
        from threading import Event, Thread
        monitor = dm.DeviceMonitor(interval=60)
        finished = Event()
        values = []
        def read():
            values.append(monitor.collection_cadence()["effective_seconds"])
            finished.set()
        worker = Thread(target=read)
        try:
            with monitor._lock:
                worker.start()
                self.assertTrue(finished.wait(.5), "diagnostics read model needs worker lock")
        finally:
            worker.join(2)
            monitor.close()
        self.assertEqual(values, [60])
