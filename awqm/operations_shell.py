"""Render the same offline operations shell inside each host's own trust boundary."""
import html
import re
from pathlib import Path

from . import __version__


STATIC = Path(__file__).with_name("static")
APP_ICON = Path(__file__).with_name("assets") / "app.ico"
DESKTOP_SCRIPTS = ("observation-filters.js", "devices.js", "capture-editor.js", "local-capture.js", "offline-analysis.js")


def operations_shell(*, desktop, role, csrf="", preference_scope="", session_view=""):
    page = (STATIC / "diagnostic.html").read_text(encoding="utf8")
    workspace = ""
    styles = ""
    scripts = ""
    if desktop:
        device_page = (STATIC / "devices.html").read_text(encoding="utf8")
        start, end = "<!-- DEVICE WORKSPACE -->", "<!-- END DEVICE WORKSPACE -->"
        if device_page.count(start) != 1 or device_page.count(end) != 1:
            raise ValueError("Missing device workspace in packaged shell")
        workspace = device_page.split(start, 1)[1].split(end, 1)[0]
        styles = '<link rel="stylesheet" href="/devices.css">'
        scripts = "".join(f'<script src="/{name}" defer></script>' for name in DESKTOP_SCRIPTS)
    version = __version__
    valid_version = (isinstance(version, str) and len(version) <= 40 and re.fullmatch(
        r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?", version))
    caption = "v" + version if valid_version else "미확인"
    substitutions = {"APP_VERSION": caption, "SESSION_VIEW": session_view if re.fullmatch("[0-9a-f]{64}", session_view) else "",
                     "PREFERENCE_SCOPE": preference_scope if re.fullmatch("[0-9a-f]{64}", preference_scope) else "",
                     "ROLE": html.escape(role, quote=True),
                     "ROLE_LABEL": {"operator": "운영자", "admin": "관리자", "viewer": "조회 전용"}.get(role, "미확인"),
                     "CSRF": html.escape(csrf, quote=True),
                     "HOST_KIND": "desktop" if desktop else "service", "DEVICE_STYLES": styles,
                     "DEVICE_WORKSPACE": workspace, "DEVICE_SCRIPTS": scripts,
                     "DIAGNOSTIC_SCRIPT_TYPE": 'type="module"' if desktop else ""}
    for key, value in substitutions.items():
        page = page.replace("{{" + key + "}}", value)
    return page.encode("utf8")
