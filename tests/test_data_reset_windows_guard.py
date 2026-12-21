"""Isolated Windows reset admission contracts; never query or alter real SCM."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm import data_reset_quiescence as gate
from awqm.collection_owner import CollectionBusy
from awqm.data_reset import Mode, StalePlan, preview
from awqm.uninstall_scope import RESET_MARKER


class WindowsGuard(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.desktop = base / "Local" / "AWQM" / "desktop"
        self.service = base / "ProgramData" / "AWQM"
        self.desktop.mkdir(parents=True)
        self.service.mkdir(parents=True)
        self.events = []
        self.state = "stopped"
        self.permitted = True
        self.enterContext(patch.object(gate, "_is_windows", return_value=True, create=True))
        self.enterContext(patch.object(gate, "_native_scope_root",
                                       side_effect=lambda scope: getattr(self, scope), create=True))
        self.enterContext(patch.object(gate, "collection_lease",
                                       side_effect=self.lease, create=True))
        self.enterContext(patch.object(gate, "settings_restore_guard", side_effect=self.control))
        self.enterContext(patch.object(gate, "_desktop_scm_state",
                                       side_effect=lambda: self.state, create=True))
        self.enterContext(patch.object(gate, "_native_registered_service",
                                       side_effect=self.scm, create=True))

    @contextmanager
    def lease(self):
        self.events.append("machine acquired")
        try:
            yield
        finally:
            self.events.append("machine released")

    @contextmanager
    def control(self, root, *, strict_global):
        self.assertTrue(strict_global)
        self.events.append("control acquired")
        try:
            yield
        finally:
            self.events.append("control released")

    @contextmanager
    def scm(self, root):
        self.assertEqual(root, self.service)
        self.events.append("scm opened")
        def revalidate():
            self.events.append("scm checked")
            if self.state != "stopped":
                raise CollectionBusy(reason="service_active")
        revalidate()
        try:
            yield revalidate
        finally:
            self.events.append("scm closed")

    def test_desktop_refuses_unknown_or_active_service_before_control(self):
        plan = preview(self.desktop, "desktop", Mode.HISTORY)
        for state in ("unknown", "running", "start_pending"):
            self.state = state
            self.events.clear()
            with self.assertRaises(CollectionBusy), gate.windows_reset_guard(plan, authorized=lambda: True):
                self.fail("Desktop allowed while SCM state was uncertain")
            self.assertEqual(self.events, ["machine acquired", "machine released"])
        self.assertFalse((self.desktop / RESET_MARKER).exists())

    def test_wrong_root_never_reaches_native_locks(self):
        another = self.desktop.parents[2] / "Other" / "AWQM" / "desktop"
        another.mkdir(parents=True)
        with self.assertRaises(StalePlan), gate.windows_reset_guard(
                preview(another, "desktop", Mode.HISTORY), authorized=lambda: True):
            self.fail("other user's path accepted")
        self.assertEqual(self.events, [])

    def test_service_rechecks_scm_and_authorization_while_holding_both_locks(self):
        plan = preview(self.service, "service", Mode.HISTORY)
        with gate.windows_reset_guard(plan, authorized=lambda: self.permitted) as revalidate:
            self.assertEqual(self.events, ["machine acquired", "scm opened", "scm checked",
                                          "control acquired", "scm checked"])
            self.state = "running"
            with self.assertRaises(CollectionBusy):
                revalidate()
            self.state = "stopped"
            self.permitted = False
            with self.assertRaises(StalePlan):
                revalidate()
        self.assertEqual(self.events[-3:], ["control released", "scm closed", "machine released"])
        self.assertFalse((self.service / RESET_MARKER).exists())

    def test_desktop_revalidates_guarded_inventory_and_leaves_original(self):
        data = self.desktop / "devices.sqlite3"
        data.write_bytes(b"fixture")
        plan = preview(self.desktop, "desktop", Mode.HISTORY)
        with gate.windows_reset_guard(plan, authorized=lambda: True) as revalidate:
            data.write_bytes(b"synthetic changed identity")
            with self.assertRaises(StalePlan):
                revalidate()
        self.assertEqual(data.read_bytes(), b"synthetic changed identity")
        self.assertFalse((self.desktop / RESET_MARKER).exists())


class StrictGlobalControlMutex(unittest.TestCase):
    def native(self, status, *, open_handle):
        import ctypes
        from types import SimpleNamespace
        from unittest.mock import Mock

        kernel = SimpleNamespace(
            CreateMutexW=Mock(return_value=None), OpenMutexW=Mock(return_value=open_handle),
            WaitForSingleObject=Mock(return_value=status), CloseHandle=Mock(return_value=True),
            ReleaseMutex=Mock(return_value=True), LocalFree=Mock())
        advapi = SimpleNamespace(ConvertStringSecurityDescriptorToSecurityDescriptorW=Mock(return_value=True))
        self.enterContext(patch.object(ctypes, "WinDLL", side_effect=lambda dll, **_: (
            kernel if dll == "kernel32" else advapi), create=True))
        self.enterContext(patch.object(ctypes, "get_last_error", return_value=5, create=True))
        return kernel

    def test_access_denied_only_attempts_same_namespace_with_minimal_rights(self):
        from awqm.control_ledger import _acquire_win32_global_mutex
        k = self.native(0, open_handle=83)
        name = r"Global\AWQM-synthetic-reset"
        self.assertEqual(_acquire_win32_global_mutex(name, timeout=0.1, strict_global=True), 83)
        self.assertEqual(k.CreateMutexW.call_count, 1)
        k.OpenMutexW.assert_called_once_with(0x00100001, False, name)

    def test_unopened_or_abandoned_global_mutex_does_not_grant_scope(self):
        from awqm.control_ledger import ControlLedgerError, _acquire_win32_global_mutex
        name = r"Global\AWQM-synthetic-reset"
        k = self.native(0x80, open_handle=None)
        with self.assertRaises(ControlLedgerError):
            _acquire_win32_global_mutex(name, timeout=0.1, strict_global=True)
        self.assertEqual(k.CreateMutexW.call_count, 1)
        k.WaitForSingleObject.assert_not_called()
        k.OpenMutexW.return_value = 83
        with self.assertRaises(ControlLedgerError):
            _acquire_win32_global_mutex(name, timeout=0.1, strict_global=True)
        k.ReleaseMutex.assert_called_once_with(83)
        k.CloseHandle.assert_called_once_with(83)
