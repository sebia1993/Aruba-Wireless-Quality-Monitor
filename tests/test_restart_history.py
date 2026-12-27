"""A restart is not a new measurement. Exercise real stores with synthetic records."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.device_profiles import DeviceProfile
from awqm.local_diagnostics import LocalDiagnostics, restart_collection_gap
from awqm.service_config import Config, Target
from awqm.service_runtime import build_diagnostic_runtime
from awqm.storage import Store
from awqm.storage_locations import resolve_runtime_storage_locations
from test_storage_lifecycle import row, T


class RestartHistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (self.root / "config").mkdir()
        self.resources = self.enterContext(ExitStack())

    def prepare(self, directory):
        with Store(directory) as store:
            store.save(row(T))
            with patch.object(store, "recover", side_effect=RuntimeError("power off")):
                with self.assertRaisesRegex(RuntimeError, "power off"):
                    store.save(row(T+540))
            self.assertEqual(store.pending_count(), 1)

    def verify(self, store, read, owner):
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(store.last_saved_observation(), T+540)
        expected = dict(source=owner, last_at=T, resumed_at=T+600, seconds=600,
                        replayed=1, replayed_last_at=T+540, first_at=None)
        self.assertEqual(read(), expected)
        with patch.object(store, "last_saved_observation", side_effect=AssertionError("new read")):
            read()["last_at"] = 1
            self.assertEqual(read(), expected)
        store.save(row(T+570))  # A late delivery still belongs to the previous run.
        self.assertEqual(read(), expected)
        with patch.object(store, "_recover_latest_chunk", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                store.save(row(T+660))
        self.assertEqual(read(), expected)
        with patch("time.time", return_value=T+720):
            store.recover()
            store.save(row(T+720))
        self.assertEqual(read(), dict(expected, first_at=T+660))

    def test_desktop_replay_is_not_a_new_measurement(self):
        root = self.root / "data"
        self.prepare(root)
        profile = DeviceProfile("w1", "192.0.2.10", "fixture")
        diag = LocalDiagnostics(root, profiles=lambda: (profile,),
                                usage=lambda _: SimpleNamespace(total=500*2**30, free=100*2**30))
        self.resources.callback(diag.close_writer)
        with patch("time.time", return_value=T+600):
            diag.open_writer(profile)
        self.verify(diag._runtime.engine.store, lambda: diag.collector_health()["restart_gap"], "desktop")

    def test_service_replay_is_not_a_new_measurement(self):
        topology = resolve_runtime_storage_locations(self.root, owner="service")
        self.prepare(topology.collection)
        target = Target("w1", "192.0.2.11", "fixture", self.root/"unused")
        cfg = Config(self.root, "fixture", "lab", self.root/"unused", (target,))
        with patch("time.time", return_value=T+600):
            runtime = build_diagnostic_runtime(cfg, self.resources, lambda _: self.fail("SSH"),
                                               Event(), startup_storage=topology)
        store = runtime.engine.store
        self.verify(store, lambda: dict(store.restart_gap), "service")

    def test_long_offhours_interval_and_clock_rollback(self):
        self.assertIsNone(restart_collection_gap(T, T+1200, 1200))
        self.assertEqual(restart_collection_gap(T, T+2400, 1200)["seconds"], 2400)
        self.assertIsNone(restart_collection_gap(T, T-1, 60))

    def test_desktop_normal_quiet_round_crossing_business_start_is_not_a_gap(self):
        from datetime import datetime
        from awqm.collection_policy import CollectionPolicy, KST, save_collection_policy
        from awqm.device_profiles import Profiles
        from awqm.device_web import DeviceWeb
        stamp = int(datetime(2026, 12, 16, 7, 59, tzinfo=KST).timestamp())
        for base in (60, 300):
            with self.subTest(base=base), TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                profiles = Profiles(root)
                profiles.set_poll_interval(base)
                save_collection_policy(root, CollectionPolicy(business_interval=base, offhours_interval=base*2))
                with ExitStack() as cleanup:
                    web = DeviceWeb(profiles)
                    cleanup.callback(web.close)
                    diag = web.operations.diagnostics
                    # This test starts the writer without a monitor session.
                    # Close that writer before removing the profile on Windows.
                    cleanup.callback(diag.close_writer)
                    self.assertEqual(web.collection_policy.offhours_interval, base*2)
                    diag._usage = lambda _: SimpleNamespace(total=500*2**30, free=100*2**30)
                    with Store(diag.root) as store:
                        store.save(row(stamp))
                    profile = DeviceProfile("w1", "192.0.2.10", "fixture")
                    with patch("time.time", return_value=stamp+base*2):
                        diag.open_writer(profile)
                        self.assertNotIn("restart_gap", diag.collector_health())
                        diag.close_writer()
                    with patch("time.time", return_value=stamp+base*4):
                        diag.open_writer(profile)
                        self.assertEqual(diag.collector_health()["restart_gap"]["seconds"], base*4)

    def test_unknown_interval_does_not_prevent_start_or_invent_gap(self):
        root = self.root / "data"
        self.prepare(root)
        profile = DeviceProfile("w1", "192.0.2.10", "fixture")
        diag = LocalDiagnostics(root, profiles=lambda: (profile,),
                                usage=lambda _: SimpleNamespace(total=500*2**30, free=100*2**30))
        self.resources.callback(diag.close_writer)
        with patch.object(diag, "_poll_interval", side_effect=ValueError("unknown cadence")):
            diag.open_writer(profile)
        self.assertNotIn("restart_gap", diag.collector_health())
        self.assertEqual(diag._runtime.engine.store.last_saved_observation(), T+540)

    def test_startup_conflict_preserves_original_queue_and_writer_hook(self):
        from awqm.collection_restart import recover_at_startup
        self.prepare(self.root / "data")
        with Store(self.root / "data", recover=False) as store:
            def fail(_):
                raise RuntimeError("unavailable downstream")
            store.on_radio_recovered = fail
            with self.assertRaisesRegex(RuntimeError, "unavailable downstream"):
                recover_at_startup(store)
            self.assertIs(store.on_radio_recovered, fail)
            self.assertEqual(store.pending_count(), 1)
            self.assertEqual(store.last_saved_observation(), T)
            self.assertIsNone(store.restart_gap)

    def test_no_global_restart_details_in_narrowed_or_mismatched_scope(self):
        from awqm.collection_restart import full_restart_scope
        view = SimpleNamespace(observation_scope=None)
        self.assertTrue(full_restart_scope(view, {"rf_summary":"omit"}))
        self.assertFalse(full_restart_scope(view, {"service_scope":"standalone"}))
        for key in ("controller", "band", "q", "risk_status", "noc_current", "freshness"):
            self.assertFalse(full_restart_scope(view, {key:"1"}))
        view.observation_scope = SimpleNamespace(mode="all", configured="", observed="",
                                                 management_area="", problem=None)
        self.assertTrue(full_restart_scope(view, {}))
        for key in ("problem", "configured", "observed", "mode", "management_area"):
            with patch.object(view.observation_scope, key, "different"):
                self.assertFalse(full_restart_scope(view, {}))
