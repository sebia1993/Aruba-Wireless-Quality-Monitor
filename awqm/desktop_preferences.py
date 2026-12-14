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
