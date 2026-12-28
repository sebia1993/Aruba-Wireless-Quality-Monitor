"""Desktop collection must not depend on the optional intervention history."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.user_interventions import UserInterventionStore
from test_device_monitor import until
from tools.fixtures.fixture_session import FixtureSession


class InterventionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "data" / "user-interventions.db"

    def desktop(self, *, configure=True):
        profiles = Profiles(self.root)
        if configure:
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1", "192.0.2.2"])
        monitor = DeviceMonitor(lambda profile, *a, **kw: FixtureSession(int(profile.id[-1])))
        web = DeviceWeb(profiles, monitor)
        self.addCleanup(web.close)
        return web

    def test_connections_close_even_when_sql_fails(self):
        opened = []
        connect = sqlite3.connect

        def track(*args, **kwargs):
            conn = connect(*args, **kwargs)
            opened.append(conn)
            return conn

        with patch("awqm.user_interventions.sqlite3.connect", side_effect=track):
            store = UserInterventionStore(self.db)
            store.record_intervention(kind="stop_all", started_at=1)
            store.close_open(ended_at=2)
            store.list_events()
            store.annotate_rf_gaps([dict(start=1, end=2)])
            self.db.write_bytes(b"invalid fixture" * 100)
            with self.assertRaises(sqlite3.DatabaseError):
                store.list_events()
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_legacy_group_history_survives_upgrade_and_filters_before_limit(self):
        store = UserInterventionStore(self.db)
        store.record_intervention(kind="stop_all", targets=["WLC-1", "WLC-2"], started_at=10)
        store.record_intervention(kind="stop_wlc", target="WLC-3", started_at=11)
        with store._connect() as conn:
            conn.execute("ALTER TABLE user_interventions DROP COLUMN resumed_json")
        store = UserInterventionStore(self.db)
        store.close_open(target="WLC-1", ended_at=20)
        store = UserInterventionStore(self.db)
        self.assertEqual(store.list_events(controller="WLC-1", limit=1)[0]["ended_at"], 20)
        self.assertTrue(store.list_events(controller="WLC-2", limit=1)[0]["ongoing"])
        self.assertTrue(store.list_events(controller="WLC-3", limit=1)[0]["ongoing"])

    def test_unavailable_history_preserves_collection_and_settings(self):
        web = self.desktop()
        self.db.parent.mkdir(exist_ok=True)
        self.db.write_bytes(b"invalid fixture" * 100)
        self.assertTrue(web.dispatch({"action": "start_all"})["ok"])
        until(lambda: web.batch is None)
        self.assertTrue(web.monitor.state("WLC-1")["running"])
        self.assertTrue(web.dispatch({"action": "pause_wlc", "id": "WLC-1"})["ok"])
        self.assertIn("192.0.2.1", web.profiles.paused_hosts())
        self.assertTrue(web.dispatch({"action": "configure", "username": "newfixture",
                                     "password": "fixture", "remember": False,
                                     "hosts": ["192.0.2.1", "192.0.2.2"]})["ok"])
        request = {"source": "/api/user-interventions"}
        self.assertEqual(web.operations.dispatch(request)[0], 503)
        with patch.object(web.operations.diagnostics, "view", return_value=None), \
                patch("awqm.desktop_operations.read_query", return_value=(200, {"gaps": [{"start": 10, "end": 50}]})):
            status, data = web.operations.dispatch({"source": "/api/rf/radio"})
            self.assertEqual(status, 200)
            self.assertEqual(data["gaps"], [{"start": 10, "end": 50}])
        self.db.unlink()
        status, data = web.operations.dispatch(request)
        self.assertEqual(status, 200)
        self.assertTrue(data["history_incomplete"])

    def test_excluded_or_failed_resume_keeps_pause_open(self):
        web = self.desktop()
        web.dispatch({"action": "start_all"})
        until(lambda: web.batch is None)
        web.dispatch({"action": "pause_wlc", "id": "WLC-1"})
        web.dispatch({"action": "stop_all"})
        until(lambda: web.monitor.ownership_state() == "idle")
        web.dispatch({"action": "start_all"})
        until(lambda: web.batch is None)
        self.assertTrue(web.monitor.state("WLC-2")["running"])
        self.assertFalse(web.monitor.state("WLC-1")["running"])
        self.assertTrue(web.operations.interventions.list_events(kind="pause_wlc")[0]["ongoing"])
        self.assertFalse(web.operations.interventions.list_events(kind="stop_all")[0]["ongoing"])
        web.close()
        web = self.desktop(configure=False)
        with self.assertRaises(ValueError):
            web.dispatch({"action": "resume_wlc", "id": "WLC-1"})
        self.assertIn("192.0.2.1", web.profiles.paused_hosts())
        self.assertTrue(web.operations.interventions.list_events(kind="pause_wlc")[0]["ongoing"])

    def test_group_stop_only_closes_for_successful_continuous_logins(self):
        web = self.desktop()
        store = web.operations.interventions
        store.record_intervention(kind="stop_all", targets=["WLC-1", "WLC-2"])
        web.dispatch({"action": "test_one", "id": "WLC-1", "selection_token":web._selection_guard()})
        until(lambda: web.batch is None)
        self.assertTrue(store.list_events(controller="WLC-1")[0]["ongoing"])
        web.dispatch({"action": "retry_collection", "id": "WLC-1"})
        until(lambda: web.batch is None)
        self.assertFalse(store.list_events(controller="WLC-1")[0]["ongoing"])
        self.assertTrue(store.list_events(controller="WLC-2")[0]["ongoing"])
        self.assertFalse(store.list_events(controller="WLC-3"))
        self.assertTrue(store.list_events()[0]["ongoing"])
        web.dispatch({"action": "start_all"})
        until(lambda: web.batch is None)
        self.assertFalse(store.list_events()[0]["ongoing"])

    def test_exception_account_retry_ends_pause_only_after_success(self):
        profiles = Profiles(self.root)
        profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1"])
        profile, = profiles.list()
        candidate, revision = profiles.exception_candidate(profile, "alternate", "fixture")
        profiles.save_verified_exception(profile, candidate, "fixture", False, revision)
        attempts = []
        release_retry = Event()

        def connect(target, *args, **kwargs):
            attempts.append(target)
            if len(attempts) == 1:
                raise ConnectionRefusedError()
            if not release_retry.wait(5):
                raise TimeoutError()
            return FixtureSession(1)

        monitor = DeviceMonitor(connect)
        web = DeviceWeb(profiles, monitor)
        self.addCleanup(web.close)
        self.addCleanup(release_retry.set)
        history = web.operations.interventions
        with patch("awqm.device_monitor.BACKOFF", (.02,)):
            web.dispatch({"action": "pause_wlc", "id": profile.id})
            web.dispatch({"action": "resume_wlc", "id": profile.id})
            until(lambda: web.batch is None)
            self.assertEqual(web.checks[profile.id], "unreachable")
            self.assertTrue(history.list_events(controller=profile.id)[0]["ongoing"])
            release_retry.set()
            until(lambda: monitor.state(profile.id).get("observed_at"))
            self.assertEqual(attempts, [candidate, candidate])
            self.assertFalse(history.list_events(controller=profile.id)[0]["ongoing"])
            self.assertEqual(web.checks[profile.id], "success")

    def assert_retired_slot_closed(self, request):
        web = self.desktop()
        history = web.operations.interventions
        web.dispatch({"action": "start_all"})
        until(lambda: web.batch is None)
        web.dispatch({"action": "stop_all"})
        until(lambda: web.monitor.ownership_state() == "idle")
        self.assertTrue(web.dispatch(request)["ok"])
        removed, = history.list_events(kind="stop_all", controller="WLC-2")
        self.assertFalse(removed["ongoing"])
        self.assertIn("WLC-2 등록 해제로 종료", removed["detail"])
        self.assertNotIn("192.0.2.", removed["detail"])
        self.assertTrue(history.list_events(kind="stop_all", controller="WLC-1")[0]["ongoing"])
        web.dispatch({"action": "retry_collection", "id": "WLC-1"})
        until(lambda: web.batch is None)
        event, = history.list_events(kind="stop_all")
        self.assertFalse(event["ongoing"])
        self.assertIn("WLC-2 등록 해제로 종료", event["detail"])

    def test_remove_ends_only_retired_slot_in_group_stop(self):
        self.assert_retired_slot_closed({"action": "remove", "id": "WLC-2"})

    def test_configure_ends_only_removed_slot_in_group_stop(self):
        self.assert_retired_slot_closed({"action": "configure", "username": "fixture",
                                        "password": "fixture", "remember": False, "hosts": ["192.0.2.1"]})

    def test_configure_ends_old_slot_before_reuse_at_new_address(self):
        self.assert_retired_slot_closed({"action": "configure", "username": "fixture",
                                        "password": "fixture", "remember": False,
                                        "hosts": ["192.0.2.1", "192.0.2.3"]})

    def test_rf_annotations_use_controller_resume_time(self):
        store = UserInterventionStore(self.db)
        store.record_intervention(kind="pause_all", targets=["WLC-1", "WLC-2"], started_at=10)
        store.close_open(target="WLC-1", ended_at=20)
        store.close_open(target="WLC-2", ended_at=80)
        gap = dict(start=50, end=60, reason="collection_gap")
        self.assertEqual(store.annotate_rf_gaps([gap], controllers=["WLC-1"]), [gap])
        self.assertEqual(store.annotate_rf_gaps([gap], controllers=["WLC-3"]), [gap])
        self.assertTrue(store.annotate_rf_gaps([gap], controllers=["WLC-2"])[0]["user_intervention"])
        self.assertEqual(store.list_events(controller="WLC-1")[0]["duration_s"], 10)
        self.assertEqual(store.list_events()[0]["duration_s"], 70)
