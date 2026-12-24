"""No manifests, no invented attestations. Synthetic AOS 8 and transport only."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from awqm.service_config import Config, Target
from awqm.service_runtime import build_diagnostic_runtime, detail_policy_current
from test_desktop_ap_focus import DesktopFixture, D01


class DefaultRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # LIFO cleanup must release pooled SQLite handles before removing the directory.
        self.stack = self.enterContext(ExitStack())
        self.config = self.root / "config"
        self.config.mkdir()
        target = Target("lab", "192.0.2.1", "fixture", self.root/"unused")
        self.cfg = Config(self.root, "fixture", "lab", self.root/"unused", (target,))
        self.key = "SHA256:"+"A"*43

    def runtime(self, *, core_only=False):
        if not core_only:
            (self.config/"runtime-scope.json").write_text('{"version":1,"extended":true}',encoding="utf8")
        from awqm.storage_locations import resolve_runtime_storage_locations
        topology=resolve_runtime_storage_locations(self.cfg.root,owner="service")
        return build_diagnostic_runtime(self.cfg, self.stack, lambda _: self.fail("unexpected SSH"),
                                        threading.Event(), rf_proof_provider=lambda *_: self.key,
                                        startup_storage=topology)

    def test_initial_runtime_only_schedules_core_and_fences_optional_paths(self):
        runtime=self.runtime(core_only=True)
        worker=runtime.engine.workers["lab"]
        self.assertTrue(worker.core_only)
        self.assertFalse(runtime.manual_enabled)
        self.assertFalse(runtime.retention_enabled)
        self.assertIsNone(runtime.history)
        self.assertIsNone(runtime.engine.live_clients)
        self.assertNotIn("show memory",worker.schedule.polls)
        self.assertNotIn("show ap standby",worker.schedule.polls)
        self.assertIn("show cpuload",worker.schedule.polls)
        self.assertIn("show version",worker.schedule.polls)

    def test_malformed_runtime_scope_fails_closed(self):
        (self.config/"runtime-scope.json").write_text('{"version":1,"extended":true,"extended":true}',encoding="utf8")
        self.assertTrue(self.runtime(core_only=True).engine.workers["lab"].core_only)

    def disable(self, name):
        (self.config/name).write_text('{"version":1,"enabled":false}',encoding="utf8")

    def test_service_defaults_need_current_version_and_pinned_connection(self):
        runtime = self.runtime()
        engine = runtime.engine
        worker = engine.workers["lab"]
        self.assertEqual(worker.schedule.mode, "standard")
        self.assertTrue(worker.manual_detail and runtime.manual_enabled)
        for attr in ("field_approval", "client_approval", "station_approval", "neighbor_approval",
                     "history_approval", "resource_approval", "anchor_approval", "ap_ports", "rf_summary",
                     "arm_history", "radio_stats", "monitor_ap_list", "cluster_peer_obs", "client_trail_obs"):
            self.assertIsNotNone(getattr(worker, attr), attr)
        self.assertTrue(runtime.history and engine.selected_history and engine.live_neighbors)
        self.assertIn("lab", engine.live_clients.correlation.approvals)
        self.assertTrue(engine.live_clients.correlation.approvals["lab"].persist_aggregate)
        self.assertTrue(engine.auto_common_incidents)
        self.assertFalse(runtime.retention_enabled)
        policy = worker.field_approval
        self.assertTrue(policy.tag.startswith("auto:"))
        identity = ("Fixture","8.10.0.0")
        self.assertTrue(policy.permits(identity,self.key,100,110,90))
        for os,key,at in ((identity,"bad",90),(("Fixture","10.1.2.3"),self.key,90),
                          (identity,self.key,101),(identity,None,90)):
            self.assertFalse(policy.permits(os,key,100,110,at))
        self.assertFalse(policy.permits(identity,self.key,800,800,90))
        self.assertFalse([p for p in self.config.iterdir() if p.name!="runtime-scope.json"])
        self.key = "SHA256:"+"B"*43
        self.assertFalse(policy.permits(identity,"SHA256:"+"A"*43,100,110,90))

    def test_manual_and_auto_dispatch_recheck_explicit_restrictions(self):
        w = self.runtime().engine.workers["lab"]
        manual = SimpleNamespace(name=D01,request_id="manual-test")
        auto = SimpleNamespace(name=D01,request_id="auto-test")
        station = SimpleNamespace(name="show ap debug client-stats",request_id="station-test")
        neighbor = SimpleNamespace(name="show ap arm neighbors bssid",request_id="neighbor-test")
        for job in (manual,auto,station,neighbor):
            self.assertTrue(detail_policy_current(self.cfg,w,job))
        self.disable("manual-detail.json")
        self.assertFalse(detail_policy_current(self.cfg,w,manual))
        self.assertTrue(detail_policy_current(self.cfg,w,auto))
        self.disable("station-validation.json")
        self.assertFalse(detail_policy_current(self.cfg,w,station))
        self.disable("client-validation.json")
        self.assertFalse(detail_policy_current(self.cfg,w,auto))
        self.assertTrue(detail_policy_current(self.cfg,w,neighbor))
        (self.config/"radio-validation.json").write_text("{",encoding="utf8")
        self.assertFalse(detail_policy_current(self.cfg,w,neighbor))

    @unittest.skipUnless(sys.platform == "win32", "Windows user DPAPI")
    def test_history_key_is_generated_once_and_is_not_saved_in_cleartext(self):
        from awqm.observed_defaults import history_secret
        key = self.runtime().history.key
        path = self.root/"data/observed-history.dpapi"
        self.assertEqual(len(key),32)
        self.assertNotIn(key,path.read_bytes())
        self.assertEqual(history_secret(self.cfg),key)

    def test_no_file_neighbor_geometry_and_unsupported_width(self):
        a = self.runtime().engine.workers["lab"].neighbor_approval
        self.assertEqual(a.block("5GHz","44+",40).subchannels,(44,48))
        self.assertEqual(a.block("6GHz","1E",80).subchannels,(1,5,9,13))
        self.assertIsNone(a.block("5GHz","44+",80))
        self.assertIsNone(a.block("5GHz","36E+100E",80))
        self.assertIsNone(a.block("5GHz","?",20))

    def test_optional_summary_storage_and_cleanup_are_independent(self):
        self.disable("retention.json")
        self.disable("selected-history.json")
        self.disable("association-history.json")
        runtime = self.runtime()
        self.assertFalse(runtime.retention_enabled)
        self.assertFalse(runtime.engine.auto_common_incidents)
        self.assertFalse(runtime.engine.live_clients.correlation.approvals["lab"].persist_aggregate)
        self.assertIsNone(runtime.engine.selected_history)
        self.assertIsNone(runtime.history)
        self.assertFalse((self.root/"data/observed-history.dpapi").exists())

    def test_explicit_off_does_not_fall_back_to_defaults(self):
        self.disable("radio-validation.json")
        self.disable("manual-detail.json")
        (self.config/"collection.json").write_text('{"version":1,"profile":"safe"}',encoding="utf8")
        runtime = self.runtime()
        worker = runtime.engine.workers["lab"]
        self.assertEqual(worker.schedule.mode, "safe")
        self.assertFalse(runtime.manual_enabled)
        for name in ("field_approval","client_approval","station_approval","ap_ports","history_approval"):
            self.assertIsNone(getattr(worker,name), name)


class DesktopDefaultsTests(DesktopFixture, unittest.TestCase):
    def test_supplemental_path_cannot_repeat_memory_or_ignore_opt_out(self):
        self.configure(self.enterContext(ExitStack()), approvals=False)
        self.web.profiles.set_memory_enabled(self.profile, False)
        self.start()
        self.assertNotIn("show memory", self.worker.schedule.polls)
        self.assertNotIn(("show memory", None), self.shell.calls)

    def test_frame_uses_one_pin_read_and_next_frame_detects_key_change(self):
        self.configure(self.enterContext(ExitStack()), approvals=False)
        self.start()
        build = self.diag._runtime.engine.observation_frame
        with patch.object(self.web.profiles, "host_key_fingerprints",
                          wraps=self.web.profiles.host_key_fingerprints) as pins:
            self.assertTrue(build(self.worker,None)[1].field_tag)
            self.assertEqual(pins.call_count,1)
            with self.web.profiles._database() as db:
                db.execute("DELETE FROM ssh_host_keys")
            self.assertIsNone(build(self.worker,None)[1].field_tag)
            self.assertEqual(pins.call_count,2)

    def test_no_files_runtime_reaches_automatic_observation(self):
        self.configure(self.enterContext(ExitStack()), approvals=False)
        self.start()
        self.assertIn(("show version",None), self.shell.calls)
        self.assertTrue(self.worker.manual_detail)
        self.assertEqual(self.diag.view().page()["rows"][0]["quality"], "aos8_observed")
        self.assertFalse([p for p in self.config.iterdir() if p.name!="runtime-scope.json"])
