from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.tray_icon import ICON_KEYS, TrayIcon, tray_asset_dir
from awqm.tray_status import TrayPresentation


class TrayPaletteTest(unittest.TestCase):
    def test_tray_has_four_operational_colors(self):
        self.assertEqual(ICON_KEYS, ("idle", "ok", "warning", "error"))


class FakeTrayBackend:
    def __init__(self):
        self.calls = []
        self.loaded_files = []
        self.destroyed = []
        self.stock_loads = 0
        self.next_handle = 1000
        self.stock_handle = 9999
        self.fail_add = False
        self.fail_modify = False
        self.fail_load = set()

    def load_icon_file(self, path: Path) -> int:
        self.loaded_files.append(path.name)
        if path.name in self.fail_load:
            raise OSError("simulated icon load failure")
        self.next_handle += 1
        return self.next_handle

    def load_stock_icon(self) -> int:
        self.stock_loads += 1
        return self.stock_handle

    def destroy_icon(self, handle: int) -> None:
        self.destroyed.append(handle)

    def notify_add(self, hwnd, icon_id, callback_message, hicon, tooltip):
        self.calls.append(("add", hwnd, icon_id, callback_message, hicon, tooltip))
        if self.fail_add:
            raise OSError("simulated NIM_ADD failure")

    def notify_modify(self, hwnd, icon_id, callback_message, hicon, tooltip):
        self.calls.append(("modify", hwnd, icon_id, callback_message, hicon, tooltip))
        if self.fail_modify:
            raise OSError("simulated NIM_MODIFY failure")

    def notify_balloon(self, hwnd, icon_id, title, text, timeout_ms, info_flags):
        self.calls.append(("balloon", hwnd, icon_id, title, text, timeout_ms, info_flags))

    def notify_delete(self, hwnd, icon_id):
        self.calls.append(("delete", hwnd, icon_id))


def _pres(phase, icon_key, tooltip):
    return TrayPresentation(
        phase=phase,
        icon_key=icon_key,
        tooltip=tooltip,
        summary=tooltip,
        healthy_count=0,
        target_count=0,
        reason_code=phase.lower(),
    )


class TrayIconTests(unittest.TestCase):
    def test_committed_tray_icons_contain_all_five_dpi_sizes(self):
        asset_dir = tray_asset_dir()
        self.assertTrue(asset_dir.is_dir())
        expected_sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (48, 48)]
        for key in ICON_KEYS:
            path = asset_dir / f"{key}.ico"
            with self.subTest(icon=key):
                self.assertTrue(path.is_file(), f"Missing {path}")
                data = path.read_bytes()
                reserved, typ, count = struct.unpack_from("<HHH", data, 0)
                self.assertEqual((reserved, typ), (0, 1))
                sizes = sorted(
                    (w or 256, h or 256)
                    for i in range(count)
                    for w, h in [struct.unpack_from("<BB", data, 6 + i * 16)]
                )
                self.assertEqual(sizes, expected_sizes)

    def test_add_modify_dedup_hicon_caching_and_idempotent_close(self):
        backend = FakeTrayBackend()
        tray = TrayIcon(hwnd=42, callback_message=0x802A, icon_id=1, backend=backend)

        idle = _pres("IDLE", "idle", "AWQM · 실행 중 · 정기 수집 중지")
        ok = _pres("OK", "ok", "AWQM · 수집 정상 1/1")
        warn = _pres("WARNING", "warning", "AWQM · 확인 필요 1/1")

        # Register once.
        self.assertTrue(tray.add(idle))
        self.assertTrue(tray.registered)
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0][0], "add")

        # Unchanged presentation produces ZERO Shell_NotifyIcon calls (via update or repeat add).
        self.assertTrue(tray.update(idle))
        self.assertTrue(tray.add(idle))
        self.assertEqual(len(backend.calls), 1)

        # State change uses NIM_MODIFY, never delete+re-add.
        self.assertTrue(tray.update(ok))
        self.assertEqual(backend.calls[-1][0], "modify")
        self.assertEqual(backend.calls[-1][1], 42)
        self.assertEqual(backend.calls[-1][2], 1)

        # Switching back reuses cached HICON (each .ico file loaded only once).
        self.assertTrue(tray.update(warn))
        self.assertTrue(tray.update(ok))
        self.assertEqual(backend.loaded_files, ["idle.ico", "ok.ico", "warning.ico"])

        # Balloon alert uses the same HWND/uID and registration state.
        self.assertTrue(tray.show_alert("AWQM 수집 알림", "WLC-1 · 연결 끊김"))
        self.assertEqual(backend.calls[-1][:3], ("balloon", 42, 1))

        # Idempotent remove & close: NIM_DELETE once, owned HICONs destroyed once, stock never destroyed.
        tray.close()
        tray.close()
        tray.remove()
        delete_calls = [c for c in backend.calls if c[0] == "delete"]
        self.assertEqual(delete_calls, [("delete", 42, 1)])
        self.assertEqual(len(backend.destroyed), 3)
        self.assertEqual(len(set(backend.destroyed)), 3)
        self.assertNotIn(backend.stock_handle, backend.destroyed)
        self.assertFalse(tray.registered)
        self.assertFalse(tray.show_alert("AWQM", "after close"))

    def test_missing_or_corrupt_icon_falls_back_to_stock_without_destroying_stock(self):
        backend = FakeTrayBackend()
        backend.fail_load.add("ok.ico")
        with TemporaryDirectory() as empty_dir:
            # Put only ok.ico (which fails LoadImage) and leave idle.ico missing.
            (Path(empty_dir) / "ok.ico").write_bytes(b"corrupt")
            tray = TrayIcon(hwnd=77, callback_message=0x802A, backend=backend, asset_dir=empty_dir)
            self.assertTrue(tray.add(_pres("IDLE", "idle", "AWQM · 실행 중")))
            self.assertTrue(tray.update(_pres("OK", "ok", "AWQM · 수집 정상")))
            self.assertIn("idle", tray.asset_errors)
            self.assertIn("ok", tray.asset_errors)
            self.assertEqual(backend.calls[0][4], backend.stock_handle)
            self.assertEqual(backend.calls[1][4], backend.stock_handle)
            self.assertEqual(backend.stock_loads, 1)
            tray.close()
            self.assertEqual(backend.destroyed, [])

    def test_failure_recovery_and_taskbar_created_reset(self):
        backend = FakeTrayBackend()
        backend.fail_add = True
        tray = TrayIcon(hwnd=55, callback_message=0x802A, backend=backend)
        idle = _pres("IDLE", "idle", "AWQM · 실행 중")
        ok = _pres("OK", "ok", "AWQM · 수집 정상")

        self.assertFalse(tray.add(idle))
        self.assertFalse(tray.registered)
        self.assertFalse(tray.update(ok))
        self.assertFalse(tray.show_alert("AWQM", "ignored"))

        # Retry succeeds once shell is available.
        backend.fail_add = False
        self.assertTrue(tray.add(idle))
        self.assertTrue(tray.registered)

        # Modify failure clears registration so caller can schedule bounded recovery.
        backend.fail_modify = True
        self.assertFalse(tray.update(ok))
        self.assertFalse(tray.registered)

        # Recovery re-registers with latest state.
        backend.fail_modify = False
        self.assertTrue(tray.add(ok))
        self.assertTrue(tray.registered)

        # TaskbarCreated resets registration without NIM_DELETE, allowing clean re-add.
        deletes_before = sum(1 for c in backend.calls if c[0] == "delete")
        tray.reset_registration()
        self.assertFalse(tray.registered)
        self.assertEqual(sum(1 for c in backend.calls if c[0] == "delete"), deletes_before)
        self.assertTrue(tray.add(ok))
        self.assertTrue(tray.registered)
        self.assertEqual(backend.calls[-1][0], "add")
        tray.close()

    def test_tray_asset_dir_resolves_frozen_onedir_and_onefile(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Frozen onefile / onedir using _MEIPASS
            meipass_tray = root / "meipass" / "awqm" / "assets" / "tray"
            meipass_tray.mkdir(parents=True)
            exe = root / "app" / "AWQM.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(root / "meipass"), create=True), \
                    patch.object(sys, "executable", str(exe)):
                self.assertEqual(tray_asset_dir().resolve(), meipass_tray.resolve())

            # Frozen onedir fallback via _internal when _MEIPASS absent
            internal_tray = root / "app" / "_internal" / "awqm" / "assets" / "tray"
            internal_tray.mkdir(parents=True)
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", "", create=True), \
                    patch.object(sys, "executable", str(exe)):
                self.assertEqual(tray_asset_dir().resolve(), internal_tray.resolve())


if __name__ == "__main__":
    unittest.main()
