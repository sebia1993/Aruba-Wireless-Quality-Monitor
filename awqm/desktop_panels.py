"""Read-only live desktop views backed by the existing in-memory tray sample."""
from collections import deque
import time

from .tray_status import ACTIVE, FRESHNESS_GRACE_SECONDS


_RECOVERY_LABELS = {
    "COLLECTION_STALLED": "수집 진행 지연 확인",
    "COLLECTION_RECOVERY_STARTED": "멈춘 수집 재시작",
    "COLLECTION_RECOVERY_HELD": "기존 작업 정리 확인 대기",
    "COLLECTION_RECOVERY_LIMIT": "자동 복구 횟수 제한 도달",
}


def widget_text(pres, snapshot):
    local = snapshot and snapshot.available and not snapshot.closed
    total = snapshot.registered_count if local else None
    observed = []
    if local and pres.phase in ("OK", "WARNING", "ERROR") and not snapshot.paused:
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
    backup=("\r\n"+snapshot.backup_summary) if local and snapshot.backup_summary else ""
    return (pres.tooltip + "\r\n등록 WLC " + (str(total) + "대" if total is not None else "미측정")
            + " · 수집 이상 " + issues + "\r\n활성 AP 관측 " + ap+backup)


def backup_log_sample(snapshot,previous):
    if snapshot and snapshot.available and not snapshot.closed and type(snapshot.backup_event_at) is int and snapshot.backup_summary:
        sample=(snapshot.backup_event_at,snapshot.backup_summary)
        if sample!=previous:
            return sample
    return None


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
        self.last_backup_sample=None
        self.recovery_seq = 0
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
            width, height = (365, 184) if widget else (540, 335)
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
                self.controls[kind] = child("STATIC", "", 0, 10, 7, 338, 96, 3)
                child("BUTTON", "대시보드 열기", c.WS_TABSTOP, 10, 108, 120, 25, 1)
                pin = child("BUTTON", "항상 위", c.BS_AUTOCHECKBOX | c.WS_TABSTOP, 144, 108, 90, 25, 2)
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
        if signature != self.last_sample:
            self.last_sample = signature
            self.record(pres.tooltip)
        backup=backup_log_sample(snapshot,self.last_backup_sample)
        if backup is not None:
            self.last_backup_sample=backup
            self.record(backup[1],backup[0])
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
