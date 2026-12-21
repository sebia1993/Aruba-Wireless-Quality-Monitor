"""Read-only live desktop views backed by the existing in-memory tray sample."""
from collections import deque
from dataclasses import dataclass
from math import isfinite
import re
import time

from .controller_identity import valid_hostname
from .tray_status import ACTIVE, COMMAND_LABELS, FRESHNESS_GRACE_SECONDS, _evaluate_device


_RECOVERY_LABELS = {
    "COLLECTION_STALLED": "수집 진행 지연 확인",
    "COLLECTION_RECOVERY_STARTED": "멈춘 수집 재시작",
    "COLLECTION_RECOVERY_HELD": "기존 작업 정리 확인 대기",
    "COLLECTION_RECOVERY_LIMIT": "자동 복구 횟수 제한 도달",
}


_EVENT_COMMAND_LABELS = {**COMMAND_LABELS, "show memory": "메모리"}
_EVENT_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)


def _number(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


@dataclass(frozen=True)
class CollectionDelayEvent:
    kind: str
    device: str
    command: str
    at: float
    duration_seconds: float | None = None

    def label(self):
        label = f"{self.device} · {_EVENT_COMMAND_LABELS[self.command]}"
        if self.kind == "delay":
            return label + " · 갱신 지연"
        return label + f" · 갱신 정상화 (지연 확인 후 {int(self.duration_seconds)}초)"


class CollectionDelayEvents:
    """Process-local, bounded projection of true delays for native live logs."""
    def __init__(self):
        self.active = {}

    def update(self, snapshot, *, mono, now):
        if (not snapshot or not snapshot.available or not _number(mono) or not _number(now)):
            return ()
        if snapshot.closed or snapshot.handoff_pending or snapshot.paused:
            self.active.clear()
            return ()
        events, live, seen = [], {}, set()
        accepted = set(snapshot.monitored_ids)
        for dev in snapshot.devices:
            slot, generation = dev.get("id"), dev.get("collection_generation")
            if (not isinstance(slot, str) or not _EVENT_ID.fullmatch(slot) or slot not in accepted
                    or type(generation) is not int or generation <= 0 or dev.get("running") is not True):
                continue
            for source in dev.get("sources", ()):
                command = source.get("command")
                if not isinstance(command, str) or command not in _EVENT_COMMAND_LABELS:
                    continue
                key = slot, generation, command
                if key in seen:
                    continue
                seen.add(key)
                state = source.get("display_state")
                previous = self.active.get(key)
                if previous is not None:
                    opened, scheduled, prior_success = previous
                    attempt, success = source.get("last_attempt_at"), source.get("last_success_at")
                    # Old/coincident results, unit-filter changes and stopping
                    # never produce a recovery. Use the successful command in
                    # exactly the same owner generation, not aggregate health.
                    recovered = (not dev.get("stale") and state == "ok" and source.get("status") == "parsed"
                                 and source.get("success_in_run") is True and mono >= opened
                                 and _number(attempt) and _number(success)
                                 and attempt >= scheduled and int(attempt) <= success <= now
                                 and success > prior_success)
                    if recovered:
                        events.append(CollectionDelayEvent("recovered",slot,command,success,mono-opened))
                    elif state != "disabled":
                        live[key] = previous
                    continue
                due = source.get("scheduled_at")
                if state == "delayed" and _number(due) and due < now and len(live) < 4096:
                    success = source.get("last_success_at")
                    live[key] = (mono,due,success if _number(success) else -1)
                    events.append(CollectionDelayEvent("delay",slot,command,now))
        self.active = live
        return tuple(events)


@dataclass(frozen=True)
class NativeDeviceRow:
    id: str
    label: str
    role: str
    verdict: str
    status: str
    command: str | None
    complete: int | None
    planned: int | None
    elapsed: float | None
    next_poll_at: float | None


class NativeDeviceRows:
    """Share row identity and selection between the native mini and log windows."""
    def __init__(self):
        self.rows = ()
        self._selected = None
        self.hint = ""

    @property
    def selected(self):
        return next((row for row in self.rows if row.id == self._selected),None)

    def select(self, slot):
        found = any(row.id == slot for row in self.rows)
        self._selected = slot if found else None
        self.hint = "" if found else "현재 목록에서 장비를 찾을 수 없습니다."
        return found

    def update(self, snapshot, now):
        if not snapshot or not snapshot.available:
            return self.rows  # transient busy read is not inventory deletion
        by_id = {row.get("id"):row for row in snapshot.devices
                 if isinstance(row.get("id"),str)}
        inventory = snapshot.registered_ids or tuple(dict.fromkeys(
            (*snapshot.monitored_ids,*snapshot.pending_monitor_ids)))
        pending=set(snapshot.pending_monitor_ids)
        rows=[]
        for slot in (() if snapshot.closed else dict.fromkeys(inventory)):
            if not isinstance(slot,str) or not _EVENT_ID.fullmatch(slot):
                continue
            dev=by_id.get(slot)
            data=dev or {}
            hostname=data.get("hostname")
            label=hostname if valid_hostname(hostname) else slot
            role={"mm":"MM","wlc":"WLC"}.get(data.get("collection_role"),"미확인")
            if snapshot.handoff_pending or snapshot.paused:
                verdict,status="held","소유권 이관 중" if snapshot.handoff_pending else "수집 일시정지"
            elif dev is None and slot not in pending:
                verdict,status="idle","대기"
            else:
                verdict,_,status,_=_evaluate_device(dev,now=now,interval=snapshot.interval,pending=slot in pending)
            progress=data.get("current_round") or {}
            command=progress.get("current_command")
            if not isinstance(command,str) or command not in _EVENT_COMMAND_LABELS:
                command=None
            done,total=progress.get("complete"),progress.get("planned")
            if not (type(done) is int and type(total) is int and 0<=done<=total<=20 and total):
                done,total=None,None
            elapsed=progress.get("elapsed_seconds")
            next_poll=data.get("next_poll_at")
            rows.append(NativeDeviceRow(slot,label,role,verdict,status,command,done,total,
                                        elapsed if command and _number(elapsed) else None,
                                        next_poll if _number(next_poll) else None))
        self.rows=tuple(rows)
        if self._selected and self.selected is None:
            self.select(self._selected)
        return self.rows


def widget_text(pres, snapshot):
    local = snapshot and snapshot.available and not snapshot.closed
    total = snapshot.registered_count if local else None
    observed = []
    eligible_phase = (pres.phase in ("OK", "WARNING", "ERROR")
                      or pres.phase == "STARTING" and pres.reason_code == "collection_in_progress")
    if local and eligible_phase and not snapshot.paused:
        for dev in snapshot.devices:
            src = next((item for item in dev["sources"] if item.get("command") == ACTIVE), {})
            due = src.get("next_due_at")
            if (not dev.get("running") or dev.get("stale") or src.get("status") != "parsed"
                    or type(src.get("rows")) is not int or not isinstance(due, (float, int))
                    or pres.checked_at is None or due + FRESHNESS_GRACE_SECONDS < pres.checked_at):
                break
            observed.append(src["rows"])
    ap = (str(sum(observed)) + "행 (WLC별 합계)" if observed and len(observed) == pres.target_count
          else "미측정")
    issues = str(pres.issue_count) + "대" if pres.issue_count is not None else "미측정"
    return (pres.tooltip + "\r\n등록 WLC " + (str(total) + "대" if total is not None else "미측정")
            + " · 수집 이상 " + issues + "\r\n활성 AP 관측 " + ap)


class DesktopPanels:
    def __init__(self, owner, instance, open_dashboard):
        import win32con as c
        import win32gui as g
        self.owner = owner
        self.instance = instance
        self.open_dashboard = open_dashboard
        self.class_name = "AWQM.QuickView." + str(owner)
        self.windows = {}
        self.controls = {}
        self.last_sample = None
        self.recovery_seq = 0
        self.collection_delays = CollectionDelayEvents()
        self.log = deque(maxlen=200)
        wc = g.WNDCLASS()
        wc.hInstance, wc.lpszClassName, wc.lpfnWndProc = instance, self.class_name, self.message
        wc.hCursor, wc.hbrBackground = g.LoadCursor(0, c.IDC_ARROW), c.COLOR_BTNFACE + 1
        g.RegisterClass(wc)

    def message(self, hwnd, msg, wparam, lparam):
        import win32con as c
        import win32gui as g
        if msg == c.WM_CLOSE:
            g.ShowWindow(hwnd, c.SW_HIDE)
            return 0
        if msg == c.WM_COMMAND and (wparam & 0xffff) == 1:
            self.open_dashboard()
            return 0
        if msg == c.WM_COMMAND and (wparam & 0xffff) == 2:
            enabled = g.SendMessage(lparam, c.BM_GETCHECK, 0, 0) == c.BST_CHECKED
            g.SetWindowPos(hwnd, c.HWND_TOPMOST if enabled else c.HWND_NOTOPMOST, 0, 0, 0, 0,
                           c.SWP_NOMOVE | c.SWP_NOSIZE | c.SWP_NOACTIVATE)
            return 0
        return g.DefWindowProc(hwnd, msg, wparam, lparam)

    def show(self, kind):
        import pywintypes
        import win32api
        import win32con as c
        import win32gui as g
        if kind not in self.windows:
            widget = kind == "widget"
            work = win32api.GetMonitorInfo(win32api.MonitorFromWindow(self.owner, 2))["Work"]
            width, height = (365, 151) if widget else (540, 335)
            hwnd = g.CreateWindowEx(c.WS_EX_TOOLWINDOW | (c.WS_EX_TOPMOST if widget else 0),
                                    self.class_name, "AWQM 미니 상태" if widget else "AWQM 실시간 로그",
                                    c.WS_CAPTION | c.WS_SYSMENU, work[2]-width-16, work[3]-height-16,
                                    width, height, 0, 0, self.instance, None)
            self.windows[kind] = hwnd
            def child(cls, text, style, x, y, w, h, id):
                ctl = g.CreateWindowEx(0, cls, text, c.WS_VISIBLE | c.WS_CHILD | style,
                                       x,y,w,h,hwnd,id,self.instance,None)
                g.SendMessage(ctl,c.WM_SETFONT,g.GetStockObject(17),True)
                return ctl
            if widget:
                self.controls[kind] = child("STATIC", "", 0, 10, 7, 338, 63, 3)
                child("BUTTON", "대시보드 열기", c.WS_TABSTOP, 10, 75, 120, 25, 1)
                pin = child("BUTTON", "항상 위", c.BS_AUTOCHECKBOX | c.WS_TABSTOP, 144, 75, 90, 25, 2)
                g.SendMessage(pin, c.BM_SETCHECK, c.BST_CHECKED, 0)
            else:
                self.controls[kind] = child("EDIT", "\r\n".join(self.log), c.ES_MULTILINE | c.ES_READONLY
                                            | c.WS_VSCROLL | c.ES_AUTOVSCROLL, 6, 6, 514, 282, 3)
        g.ShowWindow(self.windows[kind], c.SW_SHOWNORMAL)
        try:
            g.SetForegroundWindow(self.windows[kind])
        except (OSError, pywintypes.error):
            g.FlashWindow(self.windows[kind], True)

    def record(self, message, at=None):
        import win32con as c
        import win32gui as g
        self.log.append(time.strftime("%H:%M:%S", time.localtime(at)) + "  " + message)
        if "log" in self.controls:
            ctl = self.controls["log"]
            g.SetWindowText(ctl, "\r\n".join(self.log))
            g.SendMessage(ctl, c.EM_SETSEL, -1, -1)
            g.SendMessage(ctl, c.EM_SCROLLCARET, 0, 0)

    def recovery(self, events):
        for event in events:
            seq, code = event.get("seq"), event.get("code")
            if type(seq) is int and seq > self.recovery_seq:
                self.recovery_seq = seq
                if code in _RECOVERY_LABELS:
                    attempt = event.get("attempt")
                    note = f" ({attempt}회)" if type(attempt) is int and attempt > 0 else ""
                    self.record(_RECOVERY_LABELS[code] + note, event.get("at"))

    def update(self, pres, snapshot):
        import win32gui as g
        # Only allowlisted state labels/counters; no device names or raw log text.
        observed = max((dev.get("observed_at") or 0 for dev in snapshot.devices), default=0) if snapshot else 0
        signature = (pres.phase, pres.reason_code, pres.target_count, pres.healthy_count, observed)
        scoped_log = getattr(self, "collection_delays", None)
        if scoped_log:
            for event in scoped_log.update(snapshot, mono=time.monotonic(), now=pres.checked_at):
                self.record(event.label(), event.at)
        if signature != self.last_sample:
            self.last_sample = signature
            has_scoped_sources = any(dev.get("collection_generation") for dev in snapshot.devices) if snapshot else False
            if (pres.reason_code != "collection_in_progress"
                    and not (pres.reason_code == "command_stale" and scoped_log and has_scoped_sources)):
                self.record(pres.tooltip)
        if "widget" in self.controls and g.IsWindowVisible(self.windows["widget"]):
            caption = widget_text(pres, snapshot)
            if g.GetWindowText(self.controls["widget"]) != caption:
                g.SetWindowText(self.controls["widget"], caption)

    def close(self):
        import win32gui as g
        for hwnd in self.windows.values():
            if g.IsWindow(hwnd):
                g.DestroyWindow(hwnd)
        g.UnregisterClass(self.class_name, self.instance)
