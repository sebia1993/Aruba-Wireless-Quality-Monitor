"""Current-user Windows logon preference for the installed desktop executable."""
from pathlib import Path
import sys


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "AWQM Desktop"


def startup_command():
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    if executable.name.lower() != "awqm.exe":
        return None
    return f'"{executable}" --start-in-tray'


def startup_enabled():
    import winreg
    command = startup_command()
    if command is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, kind = winreg.QueryValueEx(key, VALUE_NAME)
        return kind == winreg.REG_SZ and value == command
    except FileNotFoundError:
        return False


def set_startup(enabled):
    import winreg
    command = startup_command()
    if command is None:
        raise ValueError("설치한 AWQM에서 자동 실행을 설정하세요.")
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
    elif startup_enabled():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)


def parse_dashboard_port(value):
    raw = value.strip()
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 5 or int(raw) > 65535:
        raise ValueError("0에서 65535 사이의 포트를 입력하세요.")
    return int(raw)


def base_display_address(value):
    """Display/copy only the configured navigation address, never launch parameters."""
    if not value:
        return ""
    from urllib.parse import urlsplit, urlunsplit
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username is not None:
        return ""
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", "", ""))


def copy_text(hwnd, text):
    import pywintypes
    import win32clipboard
    import win32con
    try:
        win32clipboard.OpenClipboard(hwnd)
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
    except pywintypes.error as exc:
        raise OSError("Clipboard unavailable") from exc
