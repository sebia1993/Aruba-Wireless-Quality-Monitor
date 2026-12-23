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
