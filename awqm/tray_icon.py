"""Windows notification area (tray) icon adapter with cached HICON lifetime."""
from pathlib import Path
import sys

from .tray_status import TOOLTIP_MAX_UTF16, TrayPresentation, truncate_utf16


ICON_KEYS = ("idle", "info", "ok", "warning", "error")


def tray_asset_dir() -> Path:
    """Resolve local tray icon directory for source, frozen onedir, and frozen onefile."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / "awqm" / "assets" / "tray"
            if candidate.is_dir():
                return candidate
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir / "_internal", exe_dir):
            candidate = base / "awqm" / "assets" / "tray"
            if candidate.is_dir():
                return candidate
    return Path(__file__).resolve().parent / "assets" / "tray"


class Win32TrayBackend:
    """Real Win32 Shell_NotifyIcon / LoadImage / DestroyIcon backend (lazy pywin32 imports)."""

    def load_icon_file(self, path: Path) -> int:
        import pywintypes
        import win32api
        import win32con as c
        import win32gui as g

        try:
            cx = win32api.GetSystemMetrics(c.SM_CXSMICON) or 16
            cy = win32api.GetSystemMetrics(c.SM_CYSMICON) or 16
            handle = g.LoadImage(0, str(path), c.IMAGE_ICON, cx, cy, c.LR_LOADFROMFILE)
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Failed to load tray icon {path.name}: {exc}") from exc
        if not handle:
            raise OSError(f"LoadImage returned null handle for {path.name}")
        return int(handle)

    def load_stock_icon(self) -> int:
        import pywintypes
        import win32con as c
        import win32gui as g

        try:
            return int(g.LoadIcon(0, c.IDI_APPLICATION))
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Failed to load stock icon: {exc}") from exc

    def destroy_icon(self, handle: int) -> None:
        import pywintypes
        import win32gui as g

        try:
            g.DestroyIcon(handle)
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"DestroyIcon failed: {exc}") from exc

    def notify_add(self, hwnd: int, icon_id: int, callback_message: int, hicon: int, tooltip: str) -> None:
        import pywintypes
        import win32gui as g

        try:
            result = g.Shell_NotifyIcon(
                g.NIM_ADD,
                (hwnd, icon_id, g.NIF_ICON | g.NIF_MESSAGE | g.NIF_TIP, callback_message, hicon, tooltip),
            )
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Shell_NotifyIcon(NIM_ADD) failed: {exc}") from exc
        if result is False:
            raise OSError("Shell_NotifyIcon(NIM_ADD) returned False")

    def notify_modify(self, hwnd: int, icon_id: int, callback_message: int, hicon: int, tooltip: str) -> None:
        import pywintypes
        import win32gui as g

        try:
            result = g.Shell_NotifyIcon(
                g.NIM_MODIFY,
                (hwnd, icon_id, g.NIF_ICON | g.NIF_MESSAGE | g.NIF_TIP, callback_message, hicon, tooltip),
            )
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Shell_NotifyIcon(NIM_MODIFY) failed: {exc}") from exc
        if result is False:
            raise OSError("Shell_NotifyIcon(NIM_MODIFY) returned False")

    def notify_balloon(
        self, hwnd: int, icon_id: int, title: str, text: str, timeout_ms: int, info_flags: int
    ) -> None:
        import pywintypes
        import win32gui as g

        try:
            result = g.Shell_NotifyIcon(
                g.NIM_MODIFY,
                (hwnd, icon_id, 0x10, 0, 0, "", text, timeout_ms, title, info_flags),
            )
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Shell_NotifyIcon(NIF_INFO) failed: {exc}") from exc
        if result is False:
            raise OSError("Shell_NotifyIcon(NIF_INFO) returned False")

    def notify_delete(self, hwnd: int, icon_id: int) -> None:
        import pywintypes
        import win32gui as g

        try:
            g.Shell_NotifyIcon(g.NIM_DELETE, (hwnd, icon_id))
        except (pywintypes.error, OSError) as exc:
            raise OSError(f"Shell_NotifyIcon(NIM_DELETE) failed: {exc}") from exc


class TrayIcon:
    """Manage one notification-area icon bound to an existing DesktopWindow HWND.

    All methods must be called on the UI thread that owns ``hwnd``.
    """

    def __init__(self, hwnd: int, callback_message: int, *, icon_id: int = 1, backend=None, asset_dir=None):
        self.hwnd = hwnd
        self.callback_message = callback_message
        self.icon_id = icon_id
        self._backend = backend if backend is not None else Win32TrayBackend()
        self._asset_dir = Path(asset_dir) if asset_dir is not None else tray_asset_dir()
        self.registered = False
        self.asset_errors: dict[str, str] = {}
        self._icons: dict[str, tuple[int, bool]] = {}
        self._stock_icon: int | None = None
        self._applied: tuple[str, str] | None = None
        self._closed = False

    def _get_stock_icon(self) -> int:
        if self._stock_icon is None:
            self._stock_icon = self._backend.load_stock_icon()
        return self._stock_icon

    def _resolve_icon(self, key: str) -> int:
        normalized = key if key in ICON_KEYS else "idle"
        cached = self._icons.get(normalized)
        if cached is not None:
            return cached[0]
        path = self._asset_dir / f"{normalized}.ico"
        try:
            if not path.is_file():
                raise FileNotFoundError(f"Missing tray icon asset: {path.name}")
            handle = self._backend.load_icon_file(path)
            self._icons[normalized] = (handle, True)
            return handle
        except OSError as exc:
            self.asset_errors[normalized] = str(exc)
            stock = self._get_stock_icon()
            self._icons[normalized] = (stock, False)
            return stock

    def add(self, presentation: TrayPresentation) -> bool:
        if self._closed or not self.hwnd:
            return False
        if self.registered:
            return self.update(presentation)
        tooltip = truncate_utf16(presentation.tooltip, TOOLTIP_MAX_UTF16)
        try:
            hicon = self._resolve_icon(presentation.icon_key)
            self._backend.notify_add(self.hwnd, self.icon_id, self.callback_message, hicon, tooltip)
        except OSError:
            self.registered = False
            self._applied = None
            return False
        self.registered = True
        self._applied = (presentation.icon_key, tooltip)
        return True

    def update(self, presentation: TrayPresentation) -> bool:
        if self._closed or not self.hwnd or not self.registered:
            return False
        tooltip = truncate_utf16(presentation.tooltip, TOOLTIP_MAX_UTF16)
        desired = (presentation.icon_key, tooltip)
        if self._applied == desired:
            return True
        try:
            hicon = self._resolve_icon(presentation.icon_key)
            self._backend.notify_modify(self.hwnd, self.icon_id, self.callback_message, hicon, tooltip)
        except OSError:
            self.registered = False
            self._applied = None
            return False
        self._applied = desired
        return True

    def reset_registration(self) -> None:
        """Clear shell registration state after TaskbarCreated without calling NIM_DELETE."""
        self.registered = False
        self._applied = None

    def show_alert(self, title: str, text: str, *, timeout_ms: int = 10000, info_flags: int = 2) -> bool:
        if self._closed or not self.hwnd or not self.registered:
            return False
        try:
            self._backend.notify_balloon(self.hwnd, self.icon_id, title, text, timeout_ms, info_flags)
            return True
        except OSError:
            return False

    def remove(self) -> None:
        if self.registered and self.hwnd:
            try:
                self._backend.notify_delete(self.hwnd, self.icon_id)
            except OSError:
                pass
        self.registered = False
        self._applied = None

    def close(self) -> None:
        self.remove()
        self._closed = True
        destroyed = set()
        for handle, owned in self._icons.values():
            if owned and handle not in destroyed:
                destroyed.add(handle)
                try:
                    self._backend.destroy_icon(handle)
                except OSError:
                    pass
        self._icons.clear()
        self._stock_icon = None
