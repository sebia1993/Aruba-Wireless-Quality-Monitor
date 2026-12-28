"""A broken desktop maintenance summary must not block live observations."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from awqm.device_monitor import DeviceMonitor
from awqm.local_diagnostics import DesktopStorageUnavailable, LocalDiagnostics
from awqm.retention import RawHistoryChoice
from awqm.service_config import Config, Target
from awqm.diagnostic_runtime import build_diagnostic_runtime
from awqm.storage import Store
from tests.test_device_monitor import Session, profile, until


class DesktopMaintenanceRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.data = self.root / "data"
        self.path = self.data / "maintenance.json"
        with Store(self.data):
            pass
        self.diag = LocalDiagnostics(self.data, profiles=lambda: [profile()])
        self.addCleanup(self.diag.close_writer)

    def test_invalid_summary_holds_maintenance_and_preserves_bytes(self):
        RawHistoryChoice(self.root).set(7)
        for raw in (b'{"status":', b'[]', b'null', b'\xff', b'{"n":NaN}', b'{"n":1e400}',
                    br'{"n":"\ud800"}'):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                try:
                    self.diag.open_writer(profile())
                except DesktopStorageUnavailable as exc:
                    self.fail(f"Optional state blocked the desktop writer: {exc.reason}")
                history = self.diag.history_storage()
                self.assertFalse(history["suspended"])
                self.assertEqual(history["warning"]["reason"], "maintenance_state_invalid")
                bg = self.diag._runtime.maintenance
                self.assertEqual(bg.maintenance.state.get("status"), "maintenance_state_invalid")
                self.assertEqual(bg.maintenance.tick(force=True)["status"], "maintenance_state_invalid")
                bg.tick()
                bg.finish()
                state = bg.web_status(False, None)
                self.assertEqual(state["status"], "maintenance_state_invalid")
                self.assertFalse(state["retention_enabled"])
                self.diag.close_writer()
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertFalse((self.root / "backup").exists())
        self.path.write_bytes(b'{}')
        self.diag.open_writer(profile())
        self.assertNotIn("warning", self.diag.history_storage())
        self.assertTrue((self.root / "backup").is_dir())

    def test_invalid_summary_still_schedules_passive_checkpoints_when_safe(self):
        self.path.write_bytes(b'{')
        self.diag.open_writer(profile())
        bg = self.diag._runtime.maintenance
        keeper = bg.maintenance
        keeper.clock = lambda: 1000
        keeper.usage = lambda _: SimpleNamespace(total=500 * 10**9, free=100 * 10**9)
        with patch.object(keeper.store, "checkpoint_wal", wraps=keeper.store.checkpoint_wal) as checkpoint:
            bg.tick()
            bg.finish()
            bg.tick()
            bg.finish()
            checkpoint.assert_called_once_with(allow_truncate=False)
            keeper.usage = lambda _: SimpleNamespace(total=500 * 10**9, free=0)
            keeper.tick(force=True)
            keeper.usage = lambda _: SimpleNamespace(total=500 * 10**9, free=100 * 10**9)
            keeper.stop_requested.set()
            keeper.tick(force=True)
            self.assertEqual(checkpoint.call_count, 1)
        self.assertEqual(self.path.read_bytes(), b'{')
        self.assertFalse((self.root / "backup").exists())

    def test_summary_write_denied_holds_maintenance_without_stopping_collection(self):
        previous = b'{"last_core_backup":1234}'
        self.path.write_bytes(previous)
        self.diag.open_writer(profile())
        bg = self.diag._runtime.maintenance
        bg.maintenance.usage = lambda _: SimpleNamespace(total=500 * 10**9, free=100 * 10**9)
        with patch("awqm.maintenance.write_json", side_effect=PermissionError("sensitive-path")) as write:
            self.diag._pulse({})
            bg.finish()
            self.diag._pulse({})
            bg.maintenance.tick(force=True)
            self.assertEqual(write.call_count, 1)
        storage = self.diag.history_storage()
        self.assertFalse(storage["suspended"])
        self.assertNotIn("sensitive-path", str(storage))
        self.assertEqual(storage["warning"]["reason"], "maintenance_state_unwritable")
        self.assertEqual(self.path.read_bytes(), previous)

    def test_real_collection_commits_radio_when_summary_is_truncated(self):
        self.path.write_bytes(b'{')
        monitor = DeviceMonitor(lambda *a, **kw: Session(), diagnostics=self.diag)
        self.addCleanup(monitor.close)
        monitor.start(profile(), "fixture", once=True)
        until(lambda: monitor.ownership_state() == "idle")
        self.assertFalse(self.diag.status()["storage_error"])
        self.assertGreater(LocalDiagnostics(self.data, profiles=lambda: [profile()]).view().page()["total"], 0)
        self.assertEqual(self.path.read_bytes(), b'{')

    def test_valid_utf8_bom_summary_keeps_its_watermark(self):
        self.path.write_text('{"last_core_backup":1234}', encoding="utf-8-sig")
        self.diag.open_writer(profile())
        self.assertEqual(self.diag._runtime.maintenance.maintenance.state["last_core_backup"], 1234)

    def test_unreadable_state_and_broken_policy_still_block_start(self):
        self.path.mkdir()
        with self.assertRaises(DesktopStorageUnavailable):
            self.diag.open_writer(profile())
        self.path.rmdir()
        self.path.write_bytes(b'{')
        config = self.root / "config"
        config.mkdir(exist_ok=True)
        (config / "collection.json").write_bytes(b'{')
        with self.assertRaises(DesktopStorageUnavailable):
            self.diag.open_writer(profile())

    def test_site_label_cannot_switch_to_a_different_storage_owner(self):
        self.path.write_bytes(b'{')
        target = Target("WLC-1", "192.0.2.1", "fixture")
        cfg = Config(self.root, "desktop", "fixture-site", (target,))
        from awqm.storage_locations import resolve_runtime_storage_locations
        topology = resolve_runtime_storage_locations(cfg.root, owner="desktop")
        with ExitStack() as stack:
            runtime = build_diagnostic_runtime(cfg, stack, lambda _: self.fail("unexpected SSH"),
                                               Event(), startup_storage=topology)
            self.assertEqual(runtime.v15_services.owner, "desktop")
            self.assertEqual(runtime.maintenance.maintenance.hold_reason, "maintenance_state_invalid")
            self.assertEqual(self.path.read_bytes(), b'{')
