"""Uninstall candidate singleton: native lifetime only, never resets data."""
import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch

class UninstallDesktopFence(TestCase):
    def test_fence_name_exact_sid_only(self):
        from awqm.windows_uninstall_desktop_fence import desktop_fence_name
        self.assertEqual(desktop_fence_name("S-1-5-21-123-456-1001"),
                         "Local\\AWQM.Desktop.S-1-5-21-123-456-1001")
        for sid in ("", "S-1-5-21-123/other", "Local\\AWQM", None):
            with self.assertRaises(ValueError):
                desktop_fence_name(sid)

    @skipUnless(sys.platform=="win32","real native singleton")
    def test_fresh_native_handle_blocks_duplicate_and_releases_on_exit(self):
        import win32api, win32event
        from awqm.windows_security import current_sid
        from awqm.windows_uninstall_desktop_fence import desktop_fence_name, hold_fresh_desktop_fence
        name=desktop_fence_name(current_sid())
        with hold_fresh_desktop_fence() as held:
            self.assertTrue(held())
            duplicate=win32event.CreateMutex(None,False,name)
            try:
                self.assertEqual(win32api.GetLastError(),183)
                with self.assertRaises(ValueError):
                    with hold_fresh_desktop_fence():
                        self.fail("must not adopt an existing Desktop mutex")
                self.assertTrue(held())
            finally:
                duplicate.Close()
        self.assertFalse(held())
        with hold_fresh_desktop_fence() as fresh:
            self.assertTrue(fresh())

    @skipUnless(sys.platform!="win32","portable denial")
    def test_no_non_windows_acquisition(self):
        from awqm.windows_uninstall_desktop_fence import hold_fresh_desktop_fence
        with self.assertRaises(ValueError):
            with hold_fresh_desktop_fence():
                self.fail("must not pretend a Windows singleton exists")

    @skipUnless(sys.platform=="win32","native cross-process mutex lifetime")
    def test_disposable_child_keeps_same_mutex_alive_after_creator_closes(self):
        """Fixture-only proof of lifetime inheritance; not an Inno entry point."""
        import ctypes
        from ctypes import wintypes as w
        import subprocess
        import win32api,win32event
        from awqm.windows_uninstall_desktop_fence import desktop_fence_name,hold_fresh_desktop_fence
        from awqm.windows_uninstall_transport import _query_process_token
        from awqm.windows_security import current_sid
        kernel=ctypes.WinDLL("kernel32",use_last_error=True)
        kernel.GetCurrentProcess.argtypes=()
        kernel.GetCurrentProcess.restype=w.HANDLE
        kernel.OpenProcess.argtypes=(w.DWORD,w.BOOL,w.DWORD)
        kernel.OpenProcess.restype=w.HANDLE
        kernel.CloseHandle.argtypes=(w.HANDLE,)
        kernel.CloseHandle.restype=w.BOOL
        kernel.DuplicateHandle.argtypes=(w.HANDLE,w.HANDLE,w.HANDLE,
                                        ctypes.POINTER(w.HANDLE),w.DWORD,w.BOOL,w.DWORD)
        kernel.DuplicateHandle.restype=w.BOOL
        child=subprocess.Popen([sys.executable,"-c","import sys; sys.stdin.buffer.read(1)"],
                               stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        name=desktop_fence_name(current_sid())
        def assert_duplicate():
            duplicate=win32event.CreateMutex(None,False,name)
            try:self.assertEqual(win32api.GetLastError(),183)
            finally:duplicate.Close()
        try:
            with hold_fresh_desktop_fence() as held:
                self.assertTrue(held())
                child_process=kernel.OpenProcess(0x40|0x1000,False,child.pid)
                self.assertTrue(child_process)
                try:
                    self.assertIsNone(child.poll())
                    self.assertEqual(_query_process_token(child_process),_query_process_token(win32api.GetCurrentProcess()))
                    local=win32event.OpenMutex(0x00100000,False,name)
                    try:
                        remote=w.HANDLE()
                        self.assertTrue(kernel.DuplicateHandle(kernel.GetCurrentProcess(),int(local),
                            child_process,ctypes.byref(remote),0,False,2))
                        self.assertTrue(remote.value) # Remote value is owned solely by the child.
                    finally:local.Close()
                finally:kernel.CloseHandle(child_process)
                assert_duplicate()
            self.assertFalse(held())
            self.assertIsNone(child.poll())
            assert_duplicate()  # Creator gone, exact child still holds the same object.
        finally:
            if child.poll() is None:
                child.stdin.close()
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill();child.wait(timeout=10)
        with hold_fresh_desktop_fence() as next_holder:
            self.assertTrue(next_holder())
