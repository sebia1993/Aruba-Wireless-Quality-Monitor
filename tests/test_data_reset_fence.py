"""Interrupted reset must stop all ordinary startup before observation state is reopened."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from awqm.data_reset import Mode, preview
from awqm.uninstall_scope import RESET_MARKER


class ResetFenceTests(unittest.TestCase):
    def test_torn_or_unreadable_reset_marker_blocks_even_a_new_reset_preview(self):
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "AWQM" / "desktop"
            require_startup_clear(root)
            self.assertFalse(root.exists())
            root.mkdir(parents=True)
            marker = root / RESET_MARKER
            for payload in (b"", b"{", b"[]", b'{"phase":"complete"}'):
                with self.subTest(payload=payload):
                    marker.write_bytes(payload)
                    with self.assertRaises(RecoveryRequired) as blocked:
                        require_startup_clear(root)
                    self.assertNotIn(str(root), str(blocked.exception))
                    with self.assertRaises(RecoveryRequired):
                        preview(root, "desktop", Mode.FULL)
                    self.assertEqual(marker.read_bytes(), payload)
            with patch.object(Path, "lstat", side_effect=PermissionError("fixture path")):
                with self.assertRaises(RecoveryRequired):
                    require_startup_clear(root)

    @unittest.skipIf(os.name=="nt", "portable symlink fixture; native reparse validation is separate")
    def test_broken_marker_link_blocks_without_following_or_removing_it(self):
        from awqm.data_reset_fence import RecoveryRequired, require_startup_clear
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            outside=root/"not-present"
            marker=root/RESET_MARKER
            marker.symlink_to(outside)
            with self.assertRaises(RecoveryRequired):
                require_startup_clear(root)
            self.assertTrue(marker.is_symlink())
            self.assertFalse(outside.exists())

    def test_desktop_open_is_blocked_before_profiles_writes_and_listener(self):
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.desktop_app import Dashboard
        from awqm.device_profiles import Profiles
        with TemporaryDirectory() as temporary, Dashboard() as desktop:
            root=Path(temporary)
            (root/RESET_MARKER).touch()
            desktop._profiles=Profiles(root)
            with (patch.object(desktop._profiles,"dashboard_port") as read,
                  patch("awqm.desktop_app.desktop_server") as boot,
                  self.assertRaises(RecoveryRequired)):
                desktop.select(None)
            read.assert_not_called()
            boot.assert_not_called()
            self.assertFalse((root/"devices.sqlite3").exists())

    def test_service_open_is_blocked_before_config_or_runtime_recovery(self):
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.service_runtime import run_service
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/RESET_MARKER).touch()
            with (patch("awqm.service_runtime.load_config") as load,
                  patch("awqm.service_runtime.service_lifetime") as lifetime,
                  self.assertRaises(RecoveryRequired)):
                run_service(root, Event())
            load.assert_not_called()
            lifetime.assert_not_called()
            self.assertFalse((root/"logs").exists())

    def test_service_rechecks_after_owner_lease_before_runtime_writes(self):
        from contextlib import contextmanager, nullcontext
        from types import SimpleNamespace
        from awqm.data_reset_fence import RecoveryRequired
        from awqm.service_runtime import run_service
        with TemporaryDirectory() as temporary:
            root=Path(temporary).resolve()

            @contextmanager
            def lock_admission():
                (root/RESET_MARKER).touch()
                yield

            with (patch("awqm.service_runtime.load_config",return_value=SimpleNamespace(root=root,account="fixture")),
                  patch("awqm.service_runtime.check_identity"), patch("awqm.service_runtime.check_layout"),
                  patch("awqm.service_runtime.exclusive",return_value=nullcontext()),
                  patch("awqm.service_runtime.collection_lease",side_effect=lock_admission),
                  patch("awqm.service_runtime.install_runtime_crash_guards") as crash,
                  patch("awqm.service_runtime.service_lifetime") as lifetime,
                  self.assertRaises(RecoveryRequired)):
                run_service(root, Event())
            crash.assert_not_called()
            lifetime.assert_not_called()
            self.assertFalse((root/"logs").exists())
