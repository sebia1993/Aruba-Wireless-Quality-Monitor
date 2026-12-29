"""Windows first-run dashboard and tray controls."""
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import secrets
import re
import sqlite3
import sys
import threading
import time
import webbrowser

from . import __version__
from .desktop_endpoint import legacy_installation_notice
from .data_reset_fence import RecoveryRequired, require_startup_clear, reset_failure_dialog_title
from .desktop_browser import DesktopBrowser
from .desktop_panels import DesktopPanels
from . import desktop_preferences
from .desktop_web import desktop_server
from .desktop_reset_handoff import DesktopResetHandoff
from .internal_diagnostics import install_runtime_crash_guards, record_suppressed_exception
from .tray_icon import TrayIcon, tray_asset_dir
from .watchdog import ThreadWatchdog
from .tray_status import LocalTraySnapshot, TrayInput, TrayPresentation, derive_tray_presentation


TITLE = "Aruba Wireless Quality Monitor"
WINDOW_CLASS = "AWQM.Desktop"
TRAY_RETRY_DELAYS = (1.0, 2.0, 5.0, 10.0, 30.0)
SNAPSHOT_UNAVAILABLE_LIMIT = 5.0
SHUTDOWN_JOIN_TIMEOUT = 3.0
TRAY_HELP_TEXT = (
    "시계 옆 ∧에서 AWQM 아이콘을 바깥으로 끌어 놓으세요.\n"
    "또는 Windows 설정 → 개인 설정 → 작업 표시줄 → 다른 시스템 트레이 아이콘에서 "
    "AWQM 표시를 켜세요. 표시 이름은 설치된 앱에 따라 확인하세요.\n\n"
    "아이콘 상태 안내\n"
    "• 초록(✓): 정기 수집의 기본 항목 갱신 완료\n"
    "• 노랑(!): 일부 명령 실패·갱신 지연·CPU 보호·상태 미확인\n"
    "• 빨강(×): 전체 대상 수집 실패 또는 로컬 기능 오류\n"
    "• 파랑(i): 첫 관측 대기\n"
    "• 회색(■): 실행 중 · 정기 수집 중지 또는 종료 중\n\n"
    "창 닫기(X)와 브라우저 닫기는 로컬 수집을 유지합니다.\n"
    "AWQM 종료를 선택하면 데스크톱 앱과 로컬 수집이 종료되고 트레이 아이콘이 제거됩니다."
)


def startup_error_message(error):
    """Do not suggest changing ports for a failed DB or filesystem write."""
    seen = set()
    port_busy = False
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if (getattr(error, "errno", None) == errno.ENOSPC
                or getattr(error, "winerror", None) in (39, 112)
                or (getattr(error, "sqlite_errorcode", 0) & 255) == sqlite3.SQLITE_FULL):
            return "저장 공간이 부족합니다. AWQM 데이터가 저장된 드라이브에 여유 공간을 확보한 뒤 다시 여세요."
        port_busy |= (getattr(error, "errno", None) == errno.EADDRINUSE
                      or getattr(error, "winerror", None) in (10013, 10048))
        error = error.__cause__ or error.__context__
    if port_busy:
        return "고정 포트를 사용 중입니다. 다른 포트나 자동(0)을 저장하세요."
    return "대시보드를 열 수 없습니다. 저장 폴더의 여유 공간과 쓰기 권한을 확인한 뒤 다시 여세요."


class Dashboard:
    def __init__(self):
        self.resources = ExitStack()
        self._profiles = None
        self.local_port = None
        self.settings_token = secrets.token_urlsafe(32)
        self.devices = None
        self.server_thread = None
        self._listener_watch = None
        self.local_web_error = None
        self._closed = False
        self._lifecycle = "running"
        self._close_lock = threading.Lock()
        self._reset_handoff = DesktopResetHandoff()
        self._reset_post_drained = False
        self._reset_drained = False

    def __enter__(self):
        return self

    @property
    def profiles(self):
        if self._profiles is None:
            from . import device_web
            self._profiles = device_web.Profiles()
        return self._profiles

    def request_shutdown(self):
        """Publish only native, explicit exit, never an OS shutdown query."""
        with self._close_lock:
            if not self._closed and self._lifecycle == "running":
                self._lifecycle = "shutdown_requested"
                self._reset_handoff.explicit_exit()
                request = getattr(self.devices, "request_shutdown", None)
                if request:
                    request()

    def abandon_pending_reset(self):
        self._reset_handoff.abandon()

    def finish_pending_reset(self, *, reconfirm=None):
        return self._reset_handoff.finish(drained=self._reset_drained,reconfirm=reconfirm)

    def lifecycle(self):
        with self._close_lock:
            return self._lifecycle

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        # Do not hold the admission lock during socket and writer drain.
        # Context exit can be concurrent after the bounded OS grace expires.
        try:
            self.resources.close()
            self._reset_drained = self._reset_post_drained
        except BaseException:
            with self._close_lock:
                self._lifecycle = "shutdown_failed"
            raise
        else:
            with self._close_lock:
                if self._lifecycle == "shutdown_requested":
                    self._lifecycle = "shutdown_complete"
        finally:
            self.server_thread = None

    def __exit__(self, *exc):
        self.close()

    def _close_devices(self, *, require_confirmation=False):
        result = self.devices.close()
        if result is False or (require_confirmation and result is not True):
            raise RuntimeError("수집 또는 저장소 종료 확인 실패")

    def local_web_alive(self):
        if self._closed or self.local_web_error == "local_web_start_failed":
            return False
        if self.local_port is None:
            return True
        alive = self.server_thread is not None and self.server_thread.is_alive()
        state = self._listener_watch.state(alive=alive) if self._listener_watch is not None else (
            "healthy" if alive else "dead")
        self.local_web_error = {"dead": "local_web_stopped", "stale": "local_web_stalled"}.get(state)
        return state == "healthy"

    def select(self):
        if self.local_port is None:
            try:
                from .device_web import DeviceWeb
                profiles = self.profiles
                require_startup_clear(profiles.root)
                from .manual_history_raw_candidate import require_raw_candidate_startup_clear
                require_raw_candidate_startup_clear(profiles.root)
                port = profiles.dashboard_port()
                with ExitStack() as startup:
                    server = startup.enter_context(desktop_server(
                        port, fixed=bool(port), settings_token=self.settings_token, devices=None,
                        lifecycle=self.lifecycle))
                    devices = DeviceWeb(profiles=profiles)
                    self.devices = devices
                    devices.operations.reset_handoff = self._reset_handoff
                    server.devices = devices
                    self._listener_watch = ThreadWatchdog()
                    server.service_actions = self._listener_watch.heartbeat
                    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
                    try:
                        thread.start()
                    except BaseException:
                        self._close_devices()
                        raise
                    def stop_listener():
                        server.shutdown()
                        thread.join()

                    def close_local_runtime():
                        cancel = getattr(devices, "cancel_for_shutdown", None)
                        if cancel and self.lifecycle() == "shutdown_requested":
                            try:
                                cancel()
                            except Exception as exc:
                                record_suppressed_exception("desktop_app.cancel_pending", exc)
                        if self._reset_handoff.needs_drained_exit():
                            # No HTTP work is allowed to outlive the approved
                            # reset handoff, including a request admitted before
                            # the exit transition. Wait only a bounded period.
                            try:
                                stop_listener()
                                post_drained = server.post_gate.drain(timeout=5.0)
                            finally:
                                self._close_devices(require_confirmation=True)
                            background = devices._ap_thread
                            if background is not None:
                                background.join(timeout=2.0)
                            self._reset_post_drained = bool(
                                post_drained and (background is None or not background.is_alive()))
                        elif self.lifecycle() == "shutdown_requested":
                            # Keep the authenticated listener usable during explicit drain.
                            # Closing the owner while an admitted save/readback
                            # runs on a daemon HTTP thread can report successful
                            # shutdown before the durable response. The native
                            # coordinator continues to report progress throughout.
                            try:
                                server.post_gate.drain(timeout=None)
                                self._close_devices()
                            finally:
                                stop_listener()
                        else:
                            # Stop new work before releasing the owner. The
                            # cleanup worker may outlive the session grace.
                            try:
                                stop_listener()
                                server.post_gate.drain(timeout=None)
                            finally:
                                self._close_devices()

                    startup.callback(close_local_runtime)
                    self.resources.enter_context(startup.pop_all())
                    self.server_thread = thread
                    self.local_port = server.server_port
                self.local_web_error = None
            except Exception:
                self.local_web_error = "local_web_start_failed"
                raise
        return f"http://127.0.0.1:{self.local_port}/"

    def browser_url(self, url, *, first_controller=False):
        if (first_controller and self.local_port is not None
                and url == f"http://127.0.0.1:{self.local_port}/"):
            url = self.local_devices()
        if self.local_port is not None and url in (
                f"http://127.0.0.1:{self.local_port}/", f"http://127.0.0.1:{self.local_port}/devices"):
            return url + "#settings=" + self.settings_token
        return url

    def local_devices(self):
        return f"http://127.0.0.1:{self.local_port}/devices" if self.local_port is not None else None


def service_state():
    """Fail closed for legacy installations, including stopped registrations."""
    if sys.platform != "win32":
        return "missing"
    return "registered" if legacy_installation_notice() else "missing"


def hide_own_console():
    """Hide or detach a console created for the packaged EXE while preserving a user terminal."""
    if not getattr(sys, "frozen", False):
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.windll.kernel32
    processes = (wintypes.DWORD * 4)()
    count = kernel.GetConsoleProcessList(processes, len(processes))
    if count != 1 or processes[0] != os.getpid():
        return
    kernel.GetConsoleWindow.restype = wintypes.HWND
    hwnd = kernel.GetConsoleWindow()
    if hwnd:
        ctypes.windll.user32.ShowWindow(wintypes.HWND(hwnd), 0)
    try:
        kernel.FreeConsole()
    except Exception:
        pass


class _ShutdownCoordinator:
    """Bounded graceful shutdown coordinator for explicit exit and Windows session end."""

    def __init__(self, dashboard, *, join_timeout=SHUTDOWN_JOIN_TIMEOUT):
        self.dashboard = dashboard
        self.join_timeout = max(0.0, min(SHUTDOWN_JOIN_TIMEOUT, float(join_timeout)))
        self._lock = threading.Lock()
        self._thread = None
        self._started = False
        self._completed = threading.Event()
        self._finished = threading.Event()
        self._deadline = None
        self.failure_record = None

    @property
    def thread(self):
        with self._lock:
            return self._thread

    @property
    def completed(self):
        return self._completed.is_set()

    @property
    def failed(self):
        return self._finished.is_set() and not self._completed.is_set()

    @property
    def timed_out(self):
        return self._deadline is not None and time.monotonic() >= self._deadline and not self._finished.is_set()

    def start_async(self, *, on_complete=None):
        """Start the shutdown cleanup worker once so it can be joined cleanly."""
        with self._lock:
            if self._started:
                return self._thread
            self._started = True
            self._deadline = time.monotonic() + self.join_timeout

            def cleanup():
                try:
                    self.dashboard.close()
                except Exception as exc:
                    self.failure_record = record_suppressed_exception("desktop_app.shutdown_cleanup", exc)
                else:
                    self._completed.set()
                finally:
                    self._finished.set()
                    if on_complete is not None:
                        try:
                            on_complete()
                        except Exception as exc:
                            record_suppressed_exception("desktop_app.shutdown_post_message", exc)

            worker = threading.Thread(target=cleanup, daemon=False, name="AWQM-shutdown")
            try:
                worker.start()
            except Exception as exc:
                self._finished.set()
                self.failure_record = record_suppressed_exception("desktop_app.shutdown_start", exc)
                return None
            self._thread = worker
            return worker

    def complete_end_session(self, *, timeout=None):
        """Start one drain on confirmed session end; never restart it on timeout."""
        self.start_async()
        self.wait(timeout=timeout)
        return self.completed

    def wait(self, *, timeout=None):
        """Share one deadline across exit paths. The worker retains its resources."""
        with self._lock:
            worker, deadline = self._thread, self._deadline
        if worker is not None and worker is not threading.current_thread():
            remaining = max(0.0, deadline - time.monotonic())
            if timeout is not None:
                remaining = min(remaining, max(0.0, float(timeout)))
            worker.join(timeout=remaining)
            return not worker.is_alive()
        return True


class _TraySyncController:
    """Platform-independent coordinator for tray status sync, and bounded recovery."""

    def __init__(
        self,
        tray_icon: TrayIcon,
        *,
        monotonic=time.monotonic,
        wall=time.time,
        retry_delays=TRAY_RETRY_DELAYS,
        unavailable_limit=SNAPSHOT_UNAVAILABLE_LIMIT,
    ):
        self.tray_icon = tray_icon
        self.monotonic = monotonic
        self.wall = wall
        self.retry_delays = tuple(retry_delays)
        self.unavailable_limit = float(unavailable_limit)
        self.presentation: TrayPresentation = derive_tray_presentation(TrayInput(now=wall()))
        self.last_local_snapshot: LocalTraySnapshot | None = None
        self.unavailable_since: float | None = None
        self.retry_index = 0
        self.next_retry_at: float | None = None
        self.fallback_window_shown = False
        self.last_all_healthy_at: float | None = None
    def evaluate(
        self,
        dashboard,
        *,
        app_stopping: bool,
        local_web_failed: bool,
        snapshot=None,
    ) -> TrayPresentation:
        devices = getattr(dashboard, "devices", None) if dashboard is not None else None
        raw_snapshot = snapshot
        if devices is not None and raw_snapshot is None and not app_stopping:
            raw_snapshot = devices.tray_snapshot(blocking=False)
        # Capture wall time AFTER taking the snapshot so legitimate last_success_at <= now.
        now_wall = self.wall()
        now_mono = self.monotonic()

        if raw_snapshot is not None and not raw_snapshot.available:
            if self.unavailable_since is None:
                self.unavailable_since = now_mono
            if (now_mono - self.unavailable_since < self.unavailable_limit
                    and self.last_local_snapshot is not None):
                effective_local = self.last_local_snapshot
                snapshot_stale = False
            else:
                effective_local = self.last_local_snapshot
                snapshot_stale = True
        else:
            self.unavailable_since = None
            self.last_local_snapshot = raw_snapshot
            effective_local = raw_snapshot
            snapshot_stale = False

        alive = dashboard.local_web_alive() if dashboard is not None and hasattr(dashboard, "local_web_alive") else True
        web_err = getattr(dashboard, "local_web_error", None) if dashboard is not None else None
        if local_web_failed or not alive:
            local_web_ready = False
            local_web_error = web_err or (
                "local_web_stopped" if (dashboard is not None and getattr(dashboard, "local_port", None) is not None)
                else "local_web_start_failed"
            )
        else:
            local_web_ready = True
            local_web_error = None

        pres = derive_tray_presentation(TrayInput(
            app_stopping=app_stopping,
            local_web_ready=local_web_ready,
            local_web_error=local_web_error,
            local=effective_local,
            snapshot_stale=snapshot_stale,
            now=now_wall,
        ))
        self.presentation = pres
        if pres.all_healthy_at is not None:
            self.last_all_healthy_at = pres.all_healthy_at
        return pres

    def schedule_retry(self) -> float:
        delay = self.retry_delays[min(self.retry_index, len(self.retry_delays) - 1)]
        self.retry_index = min(self.retry_index + 1, len(self.retry_delays) - 1)
        self.next_retry_at = self.monotonic() + delay
        return delay

    def reset_retry(self) -> None:
        self.retry_index = 0
        self.next_retry_at = None
        self.fallback_window_shown = False

    def initial_register(self, presentation: TrayPresentation) -> bool:
        self.presentation = presentation
        if self.tray_icon.add(presentation):
            self.reset_retry()
            return True
        self.schedule_retry()
        return False

    def sync(
        self,
        presentation: TrayPresentation,
        *,
        smoke: bool,
        shutting_down: bool,
        is_window_visible,
        ensure_window_accessible,
    ) -> None:
        self.presentation = presentation
        if smoke:
            return
        if self.tray_icon.registered:
            if not self.tray_icon.update(presentation):
                self.schedule_retry()
                if not shutting_down:
                    activate = not self.fallback_window_shown
                    if not is_window_visible() or activate:
                        ensure_window_accessible(activate=activate)
                        self.fallback_window_shown = True
            return
        if shutting_down:
            return
        if self.next_retry_at is not None and self.monotonic() >= self.next_retry_at:
            if self.tray_icon.add(presentation):
                # Background recovery must never hide or minimize an open management window.
                self.reset_retry()
            else:
                self.schedule_retry()
                if not is_window_visible():
                    ensure_window_accessible(activate=False)

    def handle_taskbar_created(
        self,
        presentation: TrayPresentation,
        *,
        smoke: bool,
        shutting_down: bool,
        is_window_visible,
        ensure_window_accessible,
    ) -> bool:
        self.presentation = presentation
        if smoke:
            return False
        self.tray_icon.reset_registration()
        if shutting_down:
            return False
        if self.tray_icon.add(presentation):
            self.reset_retry()
            return True
        self.schedule_retry()
        if not is_window_visible():
            activate = not self.fallback_window_shown
            ensure_window_accessible(activate=activate)
            self.fallback_window_shown = True
        return False


class DesktopWindow:
    OPEN, REFRESH, CLOSE = 100, 101, 105
    SETTINGS, HIDE, UPDATE, SHOW = range(106, 110)
    TRAY_MESSAGE = 0x8000 + 42
    SHUTDOWN_DONE_MESSAGE = 0x8000 + 43
    BROWSER_DONE_MESSAGE = 0x8000 + 44
    STATUS, MODE, ADDRESS, NOTICE = range(110, 114)
    TRAY_HELP, TRAY_SUMMARY = 114, 115
    KEEP_WAITING, FORCE_EXIT = 130, 131
    PAUSE_ACTIVE = 116
    PAUSE, LOG, WIDGET, AUTOSTART, PORT, PORT_LABEL, SAVE_PORT = range(117, 124)
    COPY_ADDRESS, VERSION, FALLBACK, AUTOSTART_ON, AUTOSTART_OFF = range(124, 129)

    def __init__(self, dashboard, *, installed, smoke=False, tray_backend=None, tray_asset_dir=None):
        import win32api
        import win32con as c
        import win32gui as g
        self.dashboard = dashboard
        self.browser = DesktopBrowser()
        self._browser_pending = False
        self.panels = None
        self.installed = installed
        self.smoke = smoke
        self.taskbar_message = g.RegisterWindowMessage("TaskbarCreated")
        self.url = None
        self._local_web_failed = False
        self._shutting_down = False
        self._loop_running = False
        self._shutdown = _ShutdownCoordinator(dashboard)
        self._shutdown_phase = None
        self._confirming_exit = False
        self._status_reader = None
        self._status_data = None
        self._cached_snapshot = None
        self._notice_priority = 0
        self.controls = {}
        self.instance = win32api.GetModuleHandle(None)
        self.class_name = WINDOW_CLASS + (".Smoke" if smoke else "")
        wc = g.WNDCLASS()
        wc.hInstance = self.instance
        wc.lpszClassName = self.class_name
        wc.lpfnWndProc = self.message
        wc.hCursor = g.LoadCursor(0, c.IDC_ARROW)
        wc.hbrBackground = c.COLOR_BTNFACE + 1
        g.RegisterClass(wc)
        self.hwnd = None
        self.tray_icon = None
        self._tray_sync = None
        self._window_icons = []
        try:
            self.hwnd = g.CreateWindowEx(c.WS_EX_CONTROLPARENT, self.class_name, TITLE,
                c.WS_CAPTION | c.WS_SYSMENU | c.WS_MINIMIZEBOX, c.CW_USEDEFAULT, c.CW_USEDEFAULT,
                580, 240, 0, 0, self.instance, None)
            self._apply_window_app_icons()
            self.tray_icon = TrayIcon(
                self.hwnd,
                self.TRAY_MESSAGE,
                icon_id=1,
                backend=tray_backend,
                asset_dir=tray_asset_dir,
            )
            self._tray_sync = _TraySyncController(
                self.tray_icon,
            )

            def child(kind, control, text, x, y, w, h, style=0):
                handle = g.CreateWindowEx(0, kind, text, c.WS_CHILD | c.WS_VISIBLE | style,
                    x, y, w, h, self.hwnd, control, self.instance, None)
                g.SendMessage(handle, c.WM_SETFONT, g.GetStockObject(17), True)
                self.controls[control] = handle

            child("STATIC", self.MODE, "접속 주소", 18, 8, 515, 22)
            child("EDIT", self.ADDRESS, "", 18, 32, 443, 24, c.ES_READONLY | c.ES_AUTOHSCROLL | c.WS_BORDER | c.WS_TABSTOP)
            child("BUTTON", self.COPY_ADDRESS, "복사", 468, 30, 83, 27, c.WS_TABSTOP)
            child("STATIC", self.PORT_LABEL, "로컬 포트 (0 = 자동)", 18, 66, 180, 23)
            try:
                profiles = getattr(dashboard, "profiles", None)
                port = profiles.dashboard_port() if profiles else 0
            except (OSError, RuntimeError, sqlite3.Error):
                port = 0
            child("EDIT", self.PORT, str(port), 204, 62, 90, 25, c.ES_NUMBER | c.WS_BORDER | c.WS_TABSTOP)
            child("BUTTON", self.SAVE_PORT, "저장", 302, 60, 83, 27, c.WS_TABSTOP)
            child("STATIC", self.VERSION, f"현재 실행 버전  {__version__}", 18, 99, 240, 23)
            child("BUTTON", self.UPDATE, "최신 릴리스 보기", 265, 93, 154, 27, c.WS_TABSTOP)
            child("STATIC", self.NOTICE, "", 18, 129, 533, 40)
            child("BUTTON", self.FALLBACK, "실행·관리 메뉴", 18, 173, 150, 27, c.WS_TABSTOP)
            child("BUTTON", self.HIDE, "창 숨기기", 468, 173, 83, 27, c.WS_TABSTOP)
            g.EnableWindow(self.controls[self.COPY_ADDRESS], False)
            child("BUTTON", self.KEEP_WAITING, "계속 기다리기", 266, 149, 137, 32, c.WS_TABSTOP)
            child("BUTTON", self.FORCE_EXIT, "강제 종료…", 414, 149, 137, 32, c.WS_TABSTOP)
            for ident in (self.KEEP_WAITING, self.FORCE_EXIT):
                g.ShowWindow(self.controls[ident], c.SW_HIDE)
            self.panels = DesktopPanels(self.hwnd, self.instance, self.open)
        except Exception:
            self.close()
            raise

    def _apply_window_app_icons(self):
        """Set the native window/taskbar icon without altering status tray icons."""
        import pywintypes
        import win32api
        import win32con as c
        import win32gui as g
        path = tray_asset_dir().parent / "app.ico"
        # A missing icon is cosmetic: retain Windows defaults rather than block launch.
        if not path.is_file():
            return
        for kind, mx, my, fallback in ((1, c.SM_CXICON, c.SM_CYICON, 32),
                                      (0, c.SM_CXSMICON, c.SM_CYSMICON, 16)):
            try:
                handle = g.LoadImage(0, str(path), c.IMAGE_ICON,
                                     win32api.GetSystemMetrics(mx) or fallback,
                                     win32api.GetSystemMetrics(my) or fallback,
                                     c.LR_LOADFROMFILE)
                if handle:
                    self._window_icons.append(handle)
                    g.SendMessage(self.hwnd, c.WM_SETICON, kind, handle)
            except (OSError, pywintypes.error):
                pass

    @property
    def tray(self):
        return bool(self.tray_icon and self.tray_icon.registered)

    @property
    def presentation(self):
        return self._tray_sync.presentation if self._tray_sync is not None else None

    def close(self):
        import win32gui as g
        self.browser.closed.set()
        if self.panels is not None:
            self.panels.close()
            self.panels = None
        if self.tray_icon is not None:
            self.tray_icon.close()
        if self.hwnd and g.IsWindow(self.hwnd):
            g.DestroyWindow(self.hwnd)
        for handle in set(self._window_icons):
            try:
                g.DestroyIcon(handle)
            except OSError:
                pass
        self._window_icons.clear()
        try:
            g.UnregisterClass(self.class_name, self.instance)
        except Exception as exc:
            record_suppressed_exception("desktop_app.unregister_class", exc)

    def _is_window_visible(self):
        import win32gui as g
        return bool(self.hwnd and g.IsWindow(self.hwnd) and g.IsWindowVisible(self.hwnd))

    def _ensure_window_accessible(self, *, activate=False):
        import win32con as c
        import win32gui as g
        if not self.hwnd or not g.IsWindow(self.hwnd):
            return
        if activate:
            g.ShowWindow(self.hwnd, c.SW_SHOWNORMAL)
        else:
            g.ShowWindow(self.hwnd, c.SW_SHOWNOACTIVATE)

    def _evaluate_tray(self):
        if self._shutting_down:
            status = "failed" if self._shutdown.failed else "delayed" if self._shutdown.timed_out else None
            stopping = derive_tray_presentation(TrayInput(app_stopping=True, shutdown_status=status))
            if self._tray_sync is not None:
                self._tray_sync.presentation = stopping
            return stopping
        return self._tray_sync.evaluate(
            self.dashboard,
            app_stopping=self._shutting_down,
            local_web_failed=self._local_web_failed,
            snapshot=getattr(self, "_cached_snapshot", None),
        )

    def _sync_tray(self):
        if self._tray_sync is None:
            return
        pres = self._evaluate_tray()
        if self.panels:
            self.panels.update(pres, self._tray_sync.last_local_snapshot)
        self._tray_sync.sync(
            pres,
            smoke=self.smoke,
            shutting_down=self._shutting_down,
            is_window_visible=self._is_window_visible,
            ensure_window_accessible=self._ensure_window_accessible,
        )
        self._sync_fallback_menu()

    def add_tray(self):
        if not self.hwnd or self.smoke or self._tray_sync is None:
            return False
        pres = self._evaluate_tray()
        registered = self._tray_sync.initial_register(pres)
        self._sync_fallback_menu()
        return registered

    def remove_tray(self):
        if self.tray_icon is not None:
            self.tray_icon.remove()

    def hide_to_tray(self):
        import win32con as c
        import win32gui as g
        if self._shutting_down:
            g.ShowWindow(self.hwnd, c.SW_MINIMIZE)
        elif self.tray or self.add_tray():
            g.ShowWindow(self.hwnd, c.SW_HIDE)
        else:
            g.ShowWindow(self.hwnd, c.SW_MINIMIZE)

    def show_window(self):
        import win32con as c
        import win32gui as g
        g.ShowWindow(self.hwnd, c.SW_RESTORE)
        try:
            g.SetForegroundWindow(self.hwnd)
        except Exception as exc:
            record_suppressed_exception("desktop_app.show_window_foreground", exc)
            g.FlashWindow(self.hwnd, True)

    def show_tray_help(self):
        import win32con as c
        import win32gui as g
        g.MessageBox(self.hwnd, TRAY_HELP_TEXT, "AWQM 트레이 표시 안내", c.MB_ICONINFORMATION)

    def _sync_fallback_menu(self):
        import win32con as c
        import win32gui as g
        handle = self.controls.get(self.FALLBACK)
        if handle:
            g.ShowWindow(handle, c.SW_HIDE if self.tray or self._shutting_down else c.SW_SHOW)

    def management_menu_items(self):
        """The tray and the visible no-tray fallback expose the same controls."""
        startup_available = bool(desktop_preferences.startup_command())
        try:
            startup_enabled = desktop_preferences.startup_enabled() if startup_available else False
        except OSError:
            startup_enabled, startup_available = None, False
        startup = (
            (self.TRAY_SUMMARY, "Windows 로그인 시 AWQM 실행 · " + {True: "켜짐", False: "꺼짐", None: "확인 불가"}[startup_enabled], False),
            (self.AUTOSTART, "장비 수집은 직접 시작하세요.", False),
            (self.AUTOSTART_ON, "Windows 로그인 시 AWQM 실행 켜기", startup_available and not startup_enabled),
            (self.AUTOSTART_OFF, "Windows 로그인 시 AWQM 실행 끄기", startup_available and startup_enabled),
        )
        return (startup,)

    @staticmethod
    def collection_menu_action(local):
        """Choose an explicit action from the snapshot displayed to the operator."""
        if local is None or not local.available or local.closed:
            return None, "정기 수집 상태 확인 중"
        if local.handoff_pending or local.ownership in ("draining","close_unconfirmed"):
            return None, "수집 연결 종료 중" if local.ownership!="close_unconfirmed" else "연결 종료 확인 필요"
        if local.paused:
            return "resume", f"일시정지한 {len(local.paused_ids)}대 수집 재개"
        count=len(set(local.monitored_ids+local.pending_monitor_ids))
        if count:
            return "pause", f"정기 수집 대상 {count}대 모두 일시정지"
        if not local.registered_count:
            return "register","장비 등록하기"
        return "targets","현황에서 수집 대상 선택"

    def tray_collection_action(self, action, snapshot):
        if self._shutting_down or not action:
            return
        if action=="register":
            self.show_settings()
            return
        if action in ("pause","resume"):
            try:
                self.dashboard.devices.toggle_collection_pause(expected=snapshot, action=action)
                self._sync_tray()
                return
            except (RuntimeError, ValueError, OSError) as exc:
                record_suppressed_exception("desktop_app.collection_review",exc)
                self._sync_tray()
                # Never turn a stale pause into a resume (or the reverse).
        self.open(collection_targets=True)

    def tray_menu(self, *, from_window=False):
        import win32con as c
        import win32gui as g
        pres = self._evaluate_tray()
        menu = g.CreatePopupMenu()
        try:
            g.AppendMenu(menu, c.MF_STRING, self.OPEN, "대시보드 열기")
            g.AppendMenu(menu, c.MF_STRING, self.SETTINGS, "장비 및 계정 설정 열기")
            for label, items in zip(("시작 옵션",), self.management_menu_items()):
                submenu = g.CreatePopupMenu()
                g.AppendMenu(menu, c.MF_POPUP, submenu, label)
                for ident, caption, enabled in items:
                    g.AppendMenu(submenu, c.MF_STRING | (0 if enabled else c.MF_GRAYED), ident, caption)
            local = self._tray_sync.last_local_snapshot
            collection_action,collection_label = self.collection_menu_action(local)
            g.AppendMenu(menu, c.MF_STRING | (0 if collection_action else c.MF_GRAYED),
                         self.PAUSE, collection_label)
            if collection_action == "resume":
                active = len(set(local.monitored_ids + local.pending_monitor_ids))
                if active:
                    g.AppendMenu(menu, c.MF_STRING, self.PAUSE_ACTIVE, f"수집 중인 {active}대 일시정지")
            g.AppendMenu(menu, c.MF_STRING, self.LOG, "실시간 로그 보기")
            g.AppendMenu(menu, c.MF_STRING, self.WIDGET, "미니 상태 위젯")
            g.AppendMenu(menu, c.MF_STRING, self.SHOW, "대시보드 주소·포트와 버전")
            g.AppendMenu(menu, c.MF_STRING | c.MF_GRAYED, self.TRAY_SUMMARY, pres.summary)
            g.AppendMenu(menu, c.MF_STRING, self.CLOSE, "AWQM 종료")
            if from_window:
                left, _, _, bottom = g.GetWindowRect(self.controls[self.FALLBACK])
                x, y = left, bottom
            else:
                x, y = g.GetCursorPos()
            try:
                g.SetForegroundWindow(self.hwnd)
            except Exception as exc:
                record_suppressed_exception("desktop_app.tray_menu_foreground", exc)
            action = g.TrackPopupMenu(menu, c.TPM_RETURNCMD | c.TPM_RIGHTBUTTON, x, y, 0, self.hwnd, None)
            if action == self.CLOSE:
                self.begin_shutdown()
                return
            if action == self.PAUSE_ACTIVE:
                self.tray_collection_action("pause", local)
            elif action == self.PAUSE:
                self.tray_collection_action(collection_action, local)
            elif action and action != self.TRAY_SUMMARY:
                g.PostMessage(self.hwnd, c.WM_COMMAND, action, 0)
            g.PostMessage(self.hwnd, c.WM_NULL, 0, 0)
        finally:
            g.DestroyMenu(menu)

    def show_settings(self):
        import win32gui as g
        try:
            if self._shutting_down:
                return
            url = self.dashboard.local_devices()
            if url is None or not self.dashboard.local_web_alive():
                g.SetWindowText(self.controls[self.NOTICE], "대시보드에서 설정을 여세요. 별도 로컬 서버를 열지 않습니다.")
                return
            self._local_web_failed = False
            if not webbrowser.open(self.dashboard.browser_url(url)):
                g.SetWindowText(self.controls[self.NOTICE], "브라우저를 열 수 없습니다. 대시보드 주소를 확인하세요.")
        except (OSError, RuntimeError, ValueError, webbrowser.Error):
            self._local_web_failed = not self.dashboard.local_web_alive()
            g.SetWindowText(self.controls[self.NOTICE], "장비 및 계정 설정을 열 수 없습니다.")
        self._sync_tray()

    def _set_notice(self, text, *, priority=0):
        import win32gui as g
        if priority >= self._notice_priority:
            self._notice_priority = priority
            g.SetWindowText(self.controls[self.NOTICE], text)

    def refresh(self):
        import win32gui as g
        self._first_controller = False
        try:
            self.url = self.dashboard.select()
            self._local_web_failed = False
            if self.url:
                devices = self.dashboard.devices
                registered = getattr(devices, "has_registered_devices", None)
                if registered is None:
                    registered = not self.smoke and bool(devices.profiles.list())
                self._first_controller = not self.smoke and not registered
                mode = "실제 장비 · 로컬 웹 관제" if registered else "장비 및 계정 설정 · WLC 등록 필요"
            else:
                mode = "로컬 대시보드를 시작할 수 없습니다."
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            self.url = None
            self._local_web_failed = True
            mode = startup_error_message(exc)
        g.SetWindowText(self.controls[self.MODE], "접속 주소 · " + (
            "이 PC 전용" if self.url else "사용할 수 없음"))
        g.SetWindowText(self.controls[self.ADDRESS], desktop_preferences.base_display_address(self.url))
        g.EnableWindow(self.controls[self.COPY_ADDRESS], bool(self.url))
        if not self.url:
            self._set_notice(mode)
        self._sync_tray()

    def open(self, *, hang_incident=None, collection_targets=False):
        import pywintypes
        import win32gui as g
        if self._browser_pending or self._shutting_down:
            return
        self.refresh()
        if not self.url:
            self.show_window()
            return
        url = self.dashboard.browser_url(self.url, first_controller=self._first_controller)
        if collection_targets and not self._first_controller and "#settings=" in url:
            url += "&collection=targets"
        if hang_incident is not None:
            if (self._first_controller or "#settings=" not in url
                    or not isinstance(hang_incident,str) or not re.fullmatch(r"[a-f0-9]{32}",hang_incident)):
                self.show_window()
                self._set_notice("이 사건 근거는 현재 PC의 로컬 대시보드에서만 확인할 수 있습니다.")
                return
            url += "&hang_incident=" + hang_incident
        self._browser_pending = True
        def launch():
            try:
                opened = self.browser.open(url)
            except (OSError, RuntimeError, pywintypes.error, webbrowser.Error):
                opened = False
            if not self.browser.closed.is_set() and g.IsWindow(self.hwnd):
                g.PostMessage(self.hwnd, self.BROWSER_DONE_MESSAGE, int(opened), 0)
        threading.Thread(target=launch, name="AWQM-dashboard-open", daemon=True).start()

    def browser_result(self, opened):
        import win32gui as g
        self._browser_pending = False
        if self._shutting_down:
            return
        note = ("브라우저를 닫아도 수집은 유지됩니다. AWQM 종료 시 로컬 수집이 중단됩니다.")
        if not opened:
            note = "브라우저를 열 수 없습니다. 기본 브라우저를 확인한 뒤 다시 시도하세요."
        self._set_notice(note)

    def quick_action(self, control):
        import win32con as c
        import win32gui as g
        if control in (self.SAVE_PORT, self.AUTOSTART_ON, self.AUTOSTART_OFF, self.COPY_ADDRESS):
            self._notice_priority = 0
        try:
            if control in (self.WIDGET, self.LOG):
                self.panels.show("widget" if control == self.WIDGET else "log")
            elif control in (self.AUTOSTART_ON, self.AUTOSTART_OFF):
                enabled = control == self.AUTOSTART_ON
                desktop_preferences.set_startup(enabled)
                if desktop_preferences.startup_enabled() != enabled:
                    raise OSError("자동 실행 값 확인 실패")
                g.SetWindowText(self.controls[self.NOTICE], "자동 실행 설정을 저장했습니다. 장비 수집은 직접 시작하세요.")
            elif control == self.COPY_ADDRESS:
                address = desktop_preferences.base_display_address(self.url)
                if not address:
                    return
                desktop_preferences.copy_text(self.hwnd, address)
                hint = " 같은 PC에서 이용하려면 대시보드 열기를 선택하세요."
                g.SetWindowText(self.controls[self.NOTICE], "접속 주소를 복사했습니다." + hint)
            elif control == self.SAVE_PORT:
                raw = g.GetWindowText(self.controls[self.PORT])
                self.dashboard.profiles.set_dashboard_port(desktop_preferences.parse_dashboard_port(raw))
                if not self.url:
                    self.refresh()
                if self.url:
                    g.SetWindowText(self.controls[self.NOTICE], "다음 AWQM 실행에 적용할 포트 설정을 저장했습니다.")
            self._sync_tray()
        except (RuntimeError, ValueError, OSError):
            message = {
                self.SAVE_PORT: "0에서 65535 사이의 포트와 설정 저장 권한을 확인하세요.",
                self.AUTOSTART_ON: "자동 실행을 저장하지 못했습니다. 메뉴에서 현재 설정을 확인하세요.",
                self.AUTOSTART_OFF: "자동 실행을 저장하지 못했습니다. 메뉴에서 현재 설정을 확인하세요.",
                self.COPY_ADDRESS: "접속 주소를 복사할 수 없습니다. 다시 시도하세요.",
            }.get(control, "작업을 마치지 못했습니다. 설정과 수집 상태를 확인하세요.")
            self._set_notice(message, priority=1)

    def show_alert(self, event):
        if self.tray_icon is None or not self.tray:
            return
        # NIF_INFO with an informational/warning balloon. Windows may suppress
        # it during focus assist; the local web log retains the event.
        if isinstance(event, dict) and event.get("kind") == "hang_suspect":
            from .hang_investigation import build_hang_balloon_payload
            payload = build_hang_balloon_payload(event)
            accepted = self.tray_icon.show_alert(payload["title"], payload["text"], timeout_ms=10000, info_flags=2)
            if accepted is True:
                self._last_balloon_fragment = payload["deep_link_fragment"]
            return
        if event.get("kind") == "ap_stability":
            # A stale Down/recovery event must not hide the current Hang link.
            return
        elif event.get("kind") == "storage_warning":
            title,text = "AWQM 저장 공간 주의",event["status"]
        elif event.get("kind") == "scheduled_backup":
            title,text = "AWQM 예약 백업",event["status"]
        else:
            title, text = "AWQM 수집 알림", event["id"] + " · " + event["status"] + " (수집 상태)"
        if self.tray_icon.show_alert(title, text, timeout_ms=10000, info_flags=2) is True:
            self._last_balloon_fragment = None

    def _open_balloon_deep_link(self):
        """Open read-only dashboard deep-link when the user clicks a Hang balloon (0 CLI/reboot)."""
        frag = getattr(self, "_last_balloon_fragment", None)
        self._last_balloon_fragment = None
        ident = re.match(r"hang_incident=([a-f0-9]{32})(?:&|$)", frag or "")
        if ident:
            self.open(hang_incident=ident[1])
        else:
            self.open()

    def show_shutdown_diagnostics(self):
        import win32con as c
        import win32gui as g
        record=self._shutdown.failure_record or {}
        when=time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(record.get("last_at",time.time())))
        g.MessageBox(self.hwnd,
            "장비 연결 종료 또는 데이터 저장이 끝났는지 확인하지 못했습니다.\n"
            "새 수집과 자동 재시작을 중단했습니다. 이 기록을 남기고 관리자에게 문의하세요.\n\n"
            f"발생 시각(이 PC)  {when}\n단계  AWQM 종료\n오류 유형  {record.get('exception_type','미확인')}",
            "AWQM 종료 진단 기록", c.MB_OK|c.MB_ICONWARNING)

    def _render_shutdown(self, phase):
        """Reuse the native singleton window, without exposing address controls."""
        import win32con as c
        import win32gui as g
        title, notice = {
            "waiting": ("AWQM 종료 중", "새 수집을 중지했습니다. 진행 중인 저장과 장비 연결 종료를 기다리고 있습니다."),
            "delayed": ("AWQM 종료가 지연되고 있습니다", "저장과 연결 종료를 기다리는 중입니다. 완료되면 자동으로 닫힙니다."),
            "failed": ("AWQM 종료 확인 실패", "데이터 저장 또는 장비 연결 종료를 확인하지 못했습니다. 진단 기록을 확인할 수 있습니다."),
        }[phase]
        visible = {self.MODE, self.NOTICE}
        if phase != "waiting":
            visible.update((self.KEEP_WAITING, self.FORCE_EXIT))
        if phase == "failed":
            visible.add(self.UPDATE)
            g.SetWindowText(self.controls[self.UPDATE], "종료 진단 기록 보기")
            g.MoveWindow(self.controls[self.UPDATE], 18, 149, 185, 32, True)
        for ident, handle in self.controls.items():
            g.ShowWindow(handle, c.SW_SHOW if ident in visible else c.SW_HIDE)
        g.SetWindowText(self.controls[self.MODE], title)
        g.MoveWindow(self.controls[self.NOTICE], 18, 43, 525, 92, True)
        self._set_notice(notice, priority=3)
        self.show_window()
        if phase != "waiting":
            g.SetFocus(self.controls[self.KEEP_WAITING])

    def _check_shutdown(self, *, restore=False):
        """The posted message is an optimization. The timer also reconciles the result."""
        import win32gui as g
        if not self._shutting_down or not self.hwnd or not g.IsWindow(self.hwnd):
            return
        if self._shutdown.completed:
            if not getattr(self, "_confirming_exit", False):
                g.DestroyWindow(self.hwnd)
            return
        phase = "failed" if self._shutdown.failed else "delayed" if self._shutdown.timed_out else "waiting"
        if phase == getattr(self, "_shutdown_phase", None) and not restore:
            return
        try:
            self._render_shutdown(phase)
            self._shutdown_phase = phase
        except Exception as exc:
            record_suppressed_exception("desktop_app.shutdown_display", exc)
        try:
            if self.tray_icon is not None and self.tray_icon.registered:
                self.tray_icon.update(self._evaluate_tray())
        except Exception as exc:
            record_suppressed_exception("desktop_app.shutdown_tray", exc)

    def _confirm_force_exit(self):
        import win32gui as g
        from .desktop_exit import confirm_loss, force_current
        if (self._confirming_exit or not self._shutting_down
                or not (self._shutdown.failed or self._shutdown.timed_out)):
            return
        self._confirming_exit = True
        try:
            if confirm_loss(self.hwnd) and not self._shutdown.completed:
                if not force_current(self._shutdown, self.remove_tray):
                    if not self._shutdown.completed:
                        g.MessageBox(self.hwnd, "저장소 작업을 확인 중입니다. 잠시 후 다시 시도하세요.", TITLE, 0)
        finally:
            self._confirming_exit = False
            self._check_shutdown()

    def begin_shutdown(self):
        import win32gui as g
        if self._shutting_down:
            self._check_shutdown(restore=True)
            return
        self._shutting_down = True
        self.browser.closed.set()
        request = getattr(self.dashboard, "request_shutdown", None)
        if request:
            request()
        if self._tray_sync is not None:
            self._tray_sync.next_retry_at = None
        if self.smoke or not self._loop_running:
            if self._shutdown.complete_end_session() and self.hwnd and g.IsWindow(self.hwnd):
                g.DestroyWindow(self.hwnd)
            return
        hwnd = self.hwnd

        def notify_done():
            if hwnd and g.IsWindow(hwnd):
                g.PostMessage(hwnd, self.SHUTDOWN_DONE_MESSAGE, 0, 0)

        self._shutdown.start_async(on_complete=notify_done)
        self._check_shutdown()

    def _read_status(self, devices, after):
        # Timer callbacks run on the native message pump. A slow DB, backup
        # receipt or device lock must not prevent a user from choosing Exit.
        try:
            events = devices.poll_alerts()
            recovery = getattr(getattr(devices, "monitor", None), "recovery_log", None)
            records = recovery(after=after) if after is not None and callable(recovery) else None
            self._status_data = events, records, devices.tray_snapshot(blocking=False)
        except Exception as exc:
            self._status_data = (), None, LocalTraySnapshot(available=False)
            record_suppressed_exception("desktop_app.read_status", exc)

    def tick(self):
        if self._shutting_down:
            self._check_shutdown()
            return
        devices = self.dashboard.devices
        if devices is not None:
            if getattr(self, "_loop_running", False):
                reader = self._status_reader
                if reader is not None and reader.is_alive():
                    self._cached_snapshot = LocalTraySnapshot(available=False)
                    self._sync_tray()
                    return
                events, records, self._cached_snapshot = self._status_data or ((), None, LocalTraySnapshot(available=False))
                if self.panels and records is not None:
                    self.panels.recovery(records)
                self._status_reader = threading.Thread(
                    target=self._read_status, args=(devices, self.panels.recovery_seq if self.panels else None),
                    daemon=True, name="AWQM-status")
                self._status_reader.start()
            else:
                events = devices.poll_alerts()
                recovery = getattr(getattr(devices, "monitor", None), "recovery_log", None)
                if self.panels and callable(recovery):
                    self.panels.recovery(recovery(after=self.panels.recovery_seq))
            for event in events:
                if self.panels:
                    self.panels.record_hang_notice(event)
                self.show_alert(event)
        self._sync_tray()

    def message(self, hwnd, msg, wparam, lparam):
        import win32con as c
        import win32gui as g
        if msg == c.WM_COMMAND:
            control = wparam & 0xffff
            if self._shutting_down:
                if control == self.UPDATE and self._shutdown.failed:
                    self.show_shutdown_diagnostics()
                elif control == self.FORCE_EXIT:
                    self._confirm_force_exit()
                elif control in (self.KEEP_WAITING, c.IDCANCEL):
                    g.ShowWindow(hwnd, c.SW_MINIMIZE)
                elif control in (self.CLOSE, self.OPEN, self.LOG, self.SHOW):
                    self._check_shutdown(restore=True)
                return 0
            if control == self.OPEN:
                self.open()
            elif control in (self.LOG, self.WIDGET, self.AUTOSTART_ON, self.AUTOSTART_OFF,
                             self.COPY_ADDRESS, self.SAVE_PORT):
                self.quick_action(control)
            elif control == self.FALLBACK:
                self.tray_menu(from_window=True)
            elif control == self.SETTINGS:
                self.show_settings()
            elif control == self.HIDE:
                self.hide_to_tray()
            elif control == self.SHOW:
                self.refresh()
                self.show_window()
            elif control == self.TRAY_HELP:
                self.show_tray_help()
            elif control == self.UPDATE:
                g.SetWindowText(self.controls[self.NOTICE], "편집한 내용을 저장한 뒤 새 AWQM.exe를 실행하세요. 종료가 지연되면 기다리거나 직접 강제 종료를 선택할 수 있습니다.")
                webbrowser.open("https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest")
            elif control == self.REFRESH:
                self.refresh()
            elif control == self.CLOSE:
                self.begin_shutdown()
            elif control == c.IDCANCEL:
                self.hide_to_tray()
            return 0
        if msg == self.SHUTDOWN_DONE_MESSAGE:
            self._check_shutdown()
            return 0
        if msg == self.BROWSER_DONE_MESSAGE:
            if not self._shutting_down:
                self.browser_result(bool(wparam))
            return 0
        if msg == self.TRAY_MESSAGE:
            if self._shutting_down:
                if lparam in (c.WM_RBUTTONUP, c.WM_LBUTTONDBLCLK):
                    self._check_shutdown(restore=True)
                return 0
            if lparam == c.WM_LBUTTONDBLCLK:
                self.open()
            elif lparam == c.WM_RBUTTONUP:
                self.tray_menu()
            elif lparam == 0x0405:  # NIN_BALLOONUSERCLICK (V141-09 read-only deep-link)
                self._open_balloon_deep_link()
            return 0
        if msg == self.taskbar_message:
            if self._tray_sync is not None:
                pres = self._evaluate_tray()
                self._tray_sync.handle_taskbar_created(
                    pres,
                    smoke=self.smoke,
                    shutting_down=self._shutting_down,
                    is_window_visible=self._is_window_visible,
                    ensure_window_accessible=self._ensure_window_accessible,
                )
            self._sync_fallback_menu()
            return 0
        if msg == c.WM_CLOSE:
            # An unavailable notification area uses the existing minimize fallback.
            self.hide_to_tray()
            return 0
        if msg == c.WM_QUERYENDSESSION:
            # Another app may veto logoff. Only drain on confirmed WM_ENDSESSION.
            return 1
        if msg == c.WM_ENDSESSION:
            if wparam:
                abandon = getattr(self.dashboard, "abandon_pending_reset", None)
                if abandon:
                    abandon()
                self._shutting_down = True
                confirmed = self._shutdown.complete_end_session(timeout=SHUTDOWN_JOIN_TIMEOUT)
                if not confirmed and self._shutdown.timed_out:
                    record_suppressed_exception("desktop_app.endsession_grace", TimeoutError("shutdown still draining"))
                if hwnd and g.IsWindow(hwnd):
                    g.DestroyWindow(hwnd)
            return 0
        if msg == c.WM_TIMER:
            self.tick()
            return 0
        if msg == c.WM_DESTROY:
            try:
                self.remove_tray()
            finally:
                if not self.smoke:
                    g.PostQuitMessage(0)
            return 0
        return g.DefWindowProc(hwnd, msg, wparam, lparam)

    def run(self, *, start_in_tray=False, show_log=False):
        import ctypes
        from ctypes import wintypes
        import win32con as c
        import win32gui as g
        if self.add_tray():
            g.ShowWindow(self.hwnd, c.SW_HIDE)
        else:
            g.ShowWindow(self.hwnd, c.SW_SHOWNORMAL)
            if self._tray_sync is not None:
                self._tray_sync.fallback_window_shown = True
        if start_in_tray or show_log:
            self.refresh()
            if show_log:
                self.quick_action(self.LOG)
        else:
            self.open()
        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(self.hwnd)
        user32.SetTimer(hwnd, 1, 1000, None)
        message = wintypes.MSG()
        self._loop_running = True
        self._cached_snapshot = self._tray_sync.last_local_snapshot or LocalTraySnapshot(available=False)
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if (message.message == c.WM_KEYDOWN and message.wParam == c.VK_ESCAPE
                        and (message.hWnd == self.hwnd or
                             (message.hWnd and g.IsChild(self.hwnd, message.hWnd)))):
                    self.hide_to_tray()
                    continue
                panel = self.panels.dialog_window(message.hWnd) if self.panels else None
                if panel and message.message == c.WM_KEYDOWN and message.wParam == c.VK_ESCAPE:
                    g.ShowWindow(panel, c.SW_HIDE)
                    continue
                if not user32.IsDialogMessageW(wintypes.HWND(panel) if panel else hwnd, ctypes.byref(message)):
                    user32.TranslateMessage(ctypes.byref(message))
                    user32.DispatchMessageW(ctypes.byref(message))
        finally:
            self._loop_running = False
            try:
                user32.KillTimer(hwnd, 1)
            except Exception as exc:
                record_suppressed_exception("desktop_app.kill_timer", exc)
            self._shutdown.wait(timeout=SHUTDOWN_JOIN_TIMEOUT)


RESET_RECONFIRM_TITLE = "AWQM 초기화 범위 재확인"


def confirm_drained_reset_plan(previous,current):
    """Native one-time review only after the Desktop's explicit drained exit."""
    from .data_reset import Mode, ResetPlan
    if (type(previous) is not ResetPlan or type(current) is not ResetPlan
            or current.scope!="desktop" or previous.scope!=current.scope
            or current.root!=previous.root or current.mode is not previous.mode
            or previous==current):
        return False
    import win32gui as g
    import win32con as c
    old,new=previous.public(),current.public()
    label="전체 초기화" if current.mode is Mode.FULL else "수집 이력 초기화"
    # Counts only; path remains bound to the same current Windows user and
    # verified root. Never use a prior approval for a newly observed plan.
    message=("수집 종료 후 초기화 대상이 변경되었습니다. 아직 삭제하지 않았습니다.\n"
             f"현재 Windows 사용자 · {label} · 백업 없이\n"
             f"대상 파일: {old['file_count']}개 → {new['file_count']}개\n"
             f"예정 용량: {old['reclaim_bytes']:,} → {new['reclaim_bytes']:,}바이트\n"
             f"공유 DB: {old['mixed_database_count']}개 → {new['mixed_database_count']}개\n"
             f"미분류 보존: {new['unclassified_count']}개\n\n"
             "변경된 범위로 초기화를 진행할까요?")
    return g.MessageBox(0,message,RESET_RECONFIRM_TITLE,
                        c.MB_YESNO|c.MB_DEFBUTTON2|c.MB_ICONWARNING)==c.IDYES


def run_desktop(portable, *, start_in_tray=False, show_log=False):
    import ctypes
    import time
    import win32api
    import win32con as c
    import win32event
    import win32gui as g
    import win32process
    from .windows_security import current_sid
    from .desktop_exit import desktop_active, offer_recovery, responsive
    from .desktop_reset_restart import DesktopResetRestart, capture_desktop_executable
    notice = legacy_installation_notice()
    if notice:
        if not start_in_tray:
            g.MessageBox(0, notice, TITLE, c.MB_ICONWARNING)
        return
    owner = current_sid()
    mutex = win32event.CreateMutex(None, False, "Local\\AWQM.Desktop." + owner)
    restart = None
    restart_status = None
    duplicate = win32api.GetLastError() == 183
    try:
        hide_own_console()
        if duplicate:
            if start_in_tray:
                return
            for _ in range(100):
                existing = g.FindWindow(WINDOW_CLASS, TITLE)
                if existing:
                    pid = win32process.GetWindowThreadProcessId(existing)[1]
                    if not responsive(existing):
                        offer_recovery(owner, pid, original_window=existing)
                        return
                    ctypes.windll.user32.AllowSetForegroundWindow(pid)
                    if g.IsWindowVisible(existing) and g.IsIconic(existing):
                        ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(existing), c.SW_RESTORE)
                    g.PostMessage(existing, c.WM_COMMAND, DesktopWindow.LOG if show_log else DesktopWindow.OPEN, 0)
                    break
                time.sleep(0.1)
            else:
                offer_recovery(owner)
            return
        from .device_profiles import Profiles
        try:
            root = Profiles().root
            restart = DesktopResetRestart(root, owner, capture_desktop_executable())
            try:
                require_startup_clear(root)
            except RecoveryRequired:
                from .desktop_reset_recovery import offer_native_reset_recovery
                # Keep the current-SID Desktop singleton and never create a
                # Dashboard in the process that handles recovery consent.
                if offer_native_reset_recovery(background=start_in_tray):
                    restart_status = "completed"
                return
            from .raw_recovery_startup import native_startup_raw_recovery
            if not native_startup_raw_recovery(root):
                return
            with install_runtime_crash_guards(root / "logs"), desktop_active(owner), Dashboard() as dashboard:
                window = DesktopWindow(dashboard, installed=not portable)
                try:
                    window.run(start_in_tray=start_in_tray, show_log=show_log)
                finally:
                    window.close()
            # Native user exit and all application-owned resources are closed.
            # Keep the Desktop singleton through the reset and final notice.
            status = dashboard.finish_pending_reset(reconfirm=confirm_drained_reset_plan)
            if status == "completed":
                restart_status = status
            elif status in ("not_started", "unconfirmed", "control_pending"):
                notice={"not_started":"초기화를 시작하지 않았습니다. AWQM에서 다시 미리보기를 확인하세요.",
                        "unconfirmed":"초기화 결과를 확인하지 못했습니다.",
                        "control_pending":"초기화를 시작하지 않았습니다. 제어 기록의 진행 중이거나 복구가 필요한 작업을 확인한 뒤 AWQM을 정상 종료하고 다시 미리보기를 확인하세요."}
                g.MessageBox(0, notice[status], TITLE,c.MB_OK | c.MB_ICONWARNING)
        except RecoveryRequired as exc:
            g.MessageBox(0, str(exc), reset_failure_dialog_title(exc), c.MB_OK | c.MB_ICONWARNING)
            raise SystemExit(1) from None
        except Exception:
            raise SystemExit("AWQM desktop stopped. See its local diagnostic log.") from None
    finally:
        mutex.Close()
        # Child launcher uses normal startup and independently checks the
        # same-SID singleton and reset fence; don't race our own handle.
        if restart_status == "completed" and not restart.launch_completed(restart_status):
            g.MessageBox(0, "초기화 처리는 완료됐지만 AWQM을 자동으로 다시 열지 못했습니다. "
                         "초기화를 반복하지 말고 AWQM만 다시 실행하세요.",
                         TITLE, c.MB_OK | c.MB_ICONWARNING)


def desktop_smoke():
    from urllib.request import ProxyHandler, build_opener
    import win32gui
    with Dashboard() as dashboard:
        window = DesktopWindow(dashboard, installed=False, smoke=True)
        try:
            window.refresh()
            # OPEN is a menu command, not a child HWND in the compact settings
            # window. Exercise the actual hidden management layout and ensure
            # the controls still belong to this window.
            required = (window.ADDRESS, window.COPY_ADDRESS, window.PORT, window.SAVE_PORT,
                        window.VERSION, window.UPDATE, window.NOTICE, window.HIDE, window.FALLBACK)
            if (not win32gui.IsWindow(window.hwnd) or win32gui.IsWindowVisible(window.hwnd)
                    or any(not (child := window.controls.get(control))
                           or not win32gui.IsChild(window.hwnd, child) for control in required)
                    or any(not win32gui.IsWindowEnabled(window.controls[control])
                           for control in (window.PORT, window.SAVE_PORT, window.HIDE, window.FALLBACK))):
                raise RuntimeError("Hidden desktop controls failed to initialize")
            opener = build_opener(ProxyHandler({}))
            with opener.open(window.url, timeout=5) as response:
                if 'id="settings"' not in response.read().decode("utf-8"):
                    raise RuntimeError("Local WLC settings did not open")
            return {"native_controls": True, "loopback_dashboard": True}
        finally:
            window.close()
