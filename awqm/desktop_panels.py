"""Read-only live desktop views backed by the existing in-memory tray sample."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
import re
import time

from .controller_identity import valid_hostname
from .tray_status import ACTIVE, COMMAND_LABELS, FRESHNESS_GRACE_SECONDS, RADIO, _COMMAND_ISSUE_LABELS, _evaluate_device


_RECOVERY_LABELS = {
    "COLLECTION_STALLED": "수집 진행 지연 확인",
    "COLLECTION_RECOVERY_STARTED": "멈춘 수집 재시작",
    "COLLECTION_RECOVERY_HELD": "기존 작업 정리 확인 대기",
    "COLLECTION_RECOVERY_LIMIT": "자동 복구 횟수 제한 도달",
}


_EVENT_COMMAND_LABELS = {**COMMAND_LABELS, "show memory": "메모리"}
_KST = timezone(timedelta(hours=9))
_ROUND_PURPOSES = {**_EVENT_COMMAND_LABELS, RADIO: "무선 품질"}
_ROUND_STATES = {
    **_COMMAND_ISSUE_LABELS, "ok": "수집 완료", "parsed": "수집 완료",
    "collecting": "수집 중", "waiting_in_round": "이번 회차 대기",
    "scheduled": "예정", "delayed": "갱신 지연", "cpu_protection": "CPU 보호",
    "held": "보류", "failed": "수집 실패", "disabled": "사용 안 함",
    "configuration_unavailable": "설정 확인 필요", "clock": "시각 확인 필요",
}


def _clock_text(at):
    if _number(at):
        try:
            return datetime.fromtimestamp(at, _KST).strftime("%H:%M:%S KST")
        except (OverflowError, OSError, ValueError):
            pass
    return "시각 미확인"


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
    started_at: float | None = None
    commands: tuple = ()

    def summary(self):
        parts = [f"{self.label} ({self.role})", self.status]
        if self.command:
            parts.extend((_ROUND_PURPOSES[self.command], self.command))
        if self.planned is not None:
            parts.append(f"{self.complete}/{self.planned}")
        if self.elapsed is not None:
            parts.append(f"{int(self.elapsed)}초")
        if not self.command and self.next_poll_at is not None:
            parts.append("다음 " + _clock_text(self.next_poll_at))
        return " · ".join(parts)

    def detail(self):
        lines = [self.summary()]
        if self.started_at is not None:
            lines.append("회차 시작 " + _clock_text(self.started_at))
        for index, (command, state, elapsed) in enumerate(self.commands, 1):
            line = f"{index}. {command} · {state}"
            lines.append(line + (f" · {int(elapsed)}초" if elapsed is not None else ""))
        return "\r\n".join(lines)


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
            details = []
            for item in (progress.get("commands") or ())[:20]:
                if not isinstance(item, dict):
                    continue
                name, state, duration = item.get("command"), item.get("state"), item.get("elapsed_seconds")
                if isinstance(name, str) and name in _ROUND_PURPOSES:
                    label_state = _ROUND_STATES.get(state, "상태 미확인") if isinstance(state, str) else "상태 미확인"
                    details.append((name, label_state, duration if _number(duration) else None))
            started = progress.get("started_at")
            next_poll=data.get("next_poll_at")
            rows.append(NativeDeviceRow(slot,label,role,verdict,status,command,done,total,
                                        elapsed if command and _number(elapsed) else None,
                                        next_poll if _number(next_poll) else None,
                                        started if _number(started) else None, tuple(details)))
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
    notes=([snapshot.backup_summary] if local and snapshot.backup_summary else [])
    if local:notes.extend(text for _,text in snapshot.manual_backup_events)
    backup="".join("\r\n"+note for note in notes)
    return (pres.tooltip + "\r\n등록 WLC " + (str(total) + "대" if total is not None else "미측정")
            + " · 수집 이상 " + issues + "\r\n활성 AP 관측 " + ap+backup)


def backup_log_sample(snapshot,previous):
    if snapshot and snapshot.available and not snapshot.closed and type(snapshot.backup_event_at) is int and snapshot.backup_summary:
        sample=(snapshot.backup_event_at,snapshot.backup_summary)
        if sample!=previous:
            return sample
    return None


def panel_frame(kind, work):
    """Fit the popup to its monitor's work area, including negative origins."""
    left, top, right, bottom = work
    preferred_width, preferred_height = (465, 350) if kind == "widget" else (720, 525)
    width = min(preferred_width, max(1, right - left - 16))
    height = min(preferred_height, max(1, bottom - top - 16))
    return max(left, right - width - 16), max(top, bottom - height - 16), width, height


def panel_layout(kind, width, height):
    """Keep fixed-height actions and give the remaining space to scrolling areas."""
    margin = 8
    inside = max(0, width - 2 * margin)
    # Button rows retain their height even when the scrolling panes shrink.
    def actions(y, labels):
        edges = [margin + inside * index // len(labels) for index in range(len(labels) + 1)]
        return {key: (left, y, max(0, right - left - 4), 26)
                for key, left, right in zip(labels, edges, edges[1:])}

    if kind == "widget":
        button_y = height - margin - 26
        header_height = min(112, max(0, button_y - 2 * margin - 24))
        return {
            3: (margin, margin, inside, header_height),
            4: (margin, 2 * margin + header_height, inside,
                max(0, button_y - 3 * margin - header_height)),
            **actions(button_y, (1, 2, 9)),
        }
    header_height = min(48, max(0, height - 26 - 6 * margin - 3 * 45))
    pane_space = max(0, height - header_height - 26 - 6 * margin)
    first, second = pane_space // 3, pane_space // 3
    detail_y = 3 * margin + header_height + first
    button_y = detail_y + second + margin
    event_y = button_y + 26 + margin
    return {
        8: (margin, margin, inside, header_height),
        4: (margin, 2 * margin + header_height, inside, first),
        5: (margin, detail_y, inside, second),
        3: (margin, event_y, inside, pane_space - first - second),
        **actions(button_y, (6, 9, 7)),
    }


def manual_backup_log_samples(snapshot,previous):
    if not snapshot or not snapshot.available or snapshot.closed:return ()
    return tuple(sample for sample in snapshot.manual_backup_events if sample not in previous)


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
        self.lists = {}
        self.list_ids = {}
        self.list_lines = {}
        self.device_rows = NativeDeviceRows()
        self.detail_control = None
        self.widget_caption = ""
        self.summary_caption = ""
        self.show_all_events = False
        self.last_sample = None
        self.last_backup_sample=None
        self.last_manual_backup_samples=()
        self.recovery_seq = 0
        self.collection_delays = CollectionDelayEvents()
        self.log = deque(maxlen=200)
        self.hang_log_keys = deque(maxlen=200)
        self.latest_hang = None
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
        if msg == c.WM_COMMAND and (wparam & 0xffff) == 4 and (wparam >> 16) == c.LBN_SELCHANGE:
            kind = next((name for name, handle in self.windows.items()
                         if handle == hwnd and self.lists.get(name) == lparam), None)
            if kind is not None:
                pos = g.SendMessage(lparam, c.LB_GETCURSEL, 0, 0)
                ids = self.list_ids.get(kind, ())
                if 0 <= pos < len(ids):
                    found = self.device_rows.select(ids[pos])
                    if kind == "widget":
                        self.show("log")
                    self._render_rows("log", reveal=kind == "widget" and found)
                    if kind == "widget":
                        g.SetFocus(self.lists["log"])
                return 0
        if (msg == c.WM_COMMAND and (wparam & 0xffff) == 7 and hwnd == self.windows.get("log")
                and lparam == self.controls.get("log-toggle")):
            self.show_all_events = not self.show_all_events
            self._show_events()
            return 0
        if msg == c.WM_COMMAND and (wparam & 0xffff) == 9 and (wparam >> 16) == c.BN_CLICKED:
            if (lparam and any(hwnd == self.windows.get(kind) and lparam == self.controls.get(kind+"-hang")
                               for kind in ("widget","log"))):
                if self.latest_hang is not None:
                    self.open_dashboard(hang_incident=self.latest_hang[1])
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
            x, y, width, height = panel_frame(kind, work)
            hwnd = g.CreateWindowEx(c.WS_EX_CONTROLPARENT | c.WS_EX_TOOLWINDOW | (c.WS_EX_TOPMOST if widget else 0),
                                    self.class_name, "AWQM 미니 상태" if widget else "AWQM 실시간 로그",
                                    c.WS_CAPTION | c.WS_SYSMENU, x, y,
                                    width, height, 0, 0, self.instance, None)
            self.windows[kind] = hwnd
            _, _, client_width, client_height = g.GetClientRect(hwnd)
            layout = panel_layout(kind, client_width, client_height)

            def child(cls, text, style, id):
                x, y, w, h = layout[id]
                ctl = g.CreateWindowEx(0, cls, text, c.WS_VISIBLE | c.WS_CHILD | style,
                                       x,y,w,h,hwnd,id,self.instance,None)
                g.SendMessage(ctl,c.WM_SETFONT,g.GetStockObject(17),True)
                return ctl
            list_style = c.LBS_NOTIFY | c.LBS_NOINTEGRALHEIGHT | c.WS_VSCROLL | c.WS_HSCROLL | c.WS_TABSTOP | c.WS_BORDER
            if widget:
                self.controls[kind] = child("STATIC", self.widget_caption, 0, 3)
                self.lists[kind] = child("LISTBOX", "", list_style, 4)
                child("BUTTON", "대시보드 열기", c.WS_TABSTOP, 1)
                pin = child("BUTTON", "항상 위", c.BS_AUTOCHECKBOX | c.WS_TABSTOP, 2)
                g.SendMessage(pin, c.BM_SETCHECK, c.BST_CHECKED, 0)
                self.controls["widget-hang"] = child("BUTTON", "최근 AP 사건 근거", c.WS_TABSTOP, 9)
            else:
                self.controls["log-summary"] = child("STATIC", self.summary_caption, 0, 8)
                self.lists[kind] = child("LISTBOX", "", list_style, 4)
                read_only = (c.ES_MULTILINE | c.ES_READONLY | c.WS_VSCROLL
                             | c.ES_AUTOVSCROLL | c.WS_TABSTOP | c.WS_BORDER)
                self.detail_control = child("EDIT", "", read_only, 5)
                self.controls["log-title"] = child("STATIC", "최근 로그", 0, 6)
                self.controls["log-hang"] = child("BUTTON", "최근 AP 사건 근거", c.WS_TABSTOP, 9)
                self.controls["log-toggle"] = child("BUTTON", "전체 보기", c.WS_TABSTOP, 7)
                self.controls[kind] = child("EDIT", "", read_only, 3)
        if kind == "widget" and g.GetWindowText(self.controls[kind]) != self.widget_caption:
            g.SetWindowText(self.controls[kind], self.widget_caption)
        if kind == "log":
            if g.GetWindowText(self.controls["log-summary"]) != self.summary_caption:
                g.SetWindowText(self.controls["log-summary"], self.summary_caption)
            self._show_events()
        self._render_rows(kind)
        self._sync_hang_actions()
        g.ShowWindow(self.windows[kind], c.SW_SHOWNORMAL)
        try:
            g.SetForegroundWindow(self.windows[kind])
        except (OSError, pywintypes.error):
            g.FlashWindow(self.windows[kind], True)

    def _render_rows(self, kind, *, reveal=False):
        import win32con as c
        import win32gui as g
        control = self.lists.get(kind)
        if not control:
            return
        rows = self.device_rows.rows
        ids = tuple(row.id for row in rows)
        selected = self.device_rows.selected
        index = ids.index(selected.id) if selected is not None else -1
        lines = tuple(f"{row.label} ({row.role}) · {row.status}" if kind == "widget" else row.summary()
                      for row in rows)
        old_ids = self.list_ids.get(kind, ())
        if ids != old_ids or lines != self.list_lines.get(kind):
            # Refresh behind one redraw and restore the same top device rather
            # than shifting the viewport by old row number after a reorder.
            saved_top = g.SendMessage(control, c.LB_GETTOPINDEX, 0, 0)
            top_id = old_ids[saved_top] if 0 <= saved_top < len(old_ids) else None
            g.SendMessage(control, c.WM_SETREDRAW, 0, 0)
            try:
                g.SendMessage(control, c.LB_RESETCONTENT, 0, 0)
                # If Windows cannot insert an entry, the offsets are no longer
                # reliable. Clear the entire visible mapping rather than route
                # a click to the wrong device.
                for pos, line in enumerate(lines):
                    if g.SendMessage(control, c.LB_ADDSTRING, 0, line) != pos:
                        g.SendMessage(control, c.LB_RESETCONTENT, 0, 0)
                        self.list_ids[kind], self.list_lines[kind] = (), ()
                        break
                else:
                    g.SendMessage(control, c.LB_SETHORIZONTALEXTENT, max((len(line) for line in lines), default=0)*12, 0)
                    self.list_ids[kind], self.list_lines[kind] = ids, lines
                    g.SendMessage(control, c.LB_SETCURSEL, index, 0)
                    if ids and not reveal:
                        top = ids.index(top_id) if top_id in ids else min(max(saved_top, 0), len(ids)-1)
                        g.SendMessage(control, c.LB_SETTOPINDEX, top, 0)
            finally:
                g.SendMessage(control, c.WM_SETREDRAW, 1, 0)
                g.InvalidateRect(control, None, True)
        elif reveal or index != g.SendMessage(control, c.LB_GETCURSEL, 0, 0):
            g.SendMessage(control, c.LB_SETCURSEL, index, 0)
        if kind == "log" and self.detail_control is not None:
            caption = (selected.detail() if selected is not None else
                       self.device_rows.hint or "장비를 선택하면 명령 상세를 볼 수 있습니다.")
            self._update_text(self.detail_control, caption)

    @staticmethod
    def _update_text(control, caption, *, follow_end=False):
        import win32con as c
        import win32gui as g
        before = g.GetWindowText(control)
        if caption == before:
            return
        top = g.SendMessage(control, c.EM_GETFIRSTVISIBLELINE, 0, 0)
        sel = g.SendMessage(control, c.EM_GETSEL, 0, 0)
        start, end = sel & 0xffff, (sel >> 16) & 0xffff
        line_count = g.SendMessage(control, c.EM_GETLINECOUNT, 0, 0)
        caret_tail = follow_end and (not before or start == end and top >= line_count - 7)
        top_character = None
        offset = 0
        # The event list is bounded (200). When it rolls, anchor to the same
        # event text instead of assuming the old row/UTF-16 offsets still fit.
        if follow_end and before and not caret_tail:
            top_character = g.SendMessage(control, c.EM_LINEINDEX, top, 0)
            prior, upcoming = before.split("\r\n"), caption.split("\r\n")
            for removed in range(len(prior)):
                old_tail = prior[removed:]
                if upcoming[:len(old_tail)] == old_tail:
                    offset = -sum(len((line+"\r\n").encode("utf-16-le"))//2 for line in prior[:removed])
                    break
        length = len(caption.encode("utf-16-le"))//2
        g.SetWindowText(control, caption)
        if caret_tail:
            # EM_SETSEL(-1,-1) merely deselects; it doesn't place the caret at the end.
            g.SendMessage(control, c.EM_SETSEL, length, length)
            g.SendMessage(control, c.EM_SCROLLCARET, 0, 0)
        else:
            def clip(at):
                return min(max(at+offset,0),length)
            g.SendMessage(control, c.EM_SETSEL, clip(start), clip(end))
            if top_character is not None and top_character >= 0:
                top = g.SendMessage(control,c.EM_LINEFROMCHAR,clip(top_character),0)
            current_top = g.SendMessage(control,c.EM_GETFIRSTVISIBLELINE,0,0)
            if top != current_top:
                g.SendMessage(control, c.EM_LINESCROLL, 0, top-current_top)

    def dialog_window(self, hwnd):
        import win32gui as g
        return next((window for window in self.windows.values()
                     if hwnd == window or (hwnd and g.IsChild(window, hwnd))), None)

    def _show_events(self):
        if "log" not in self.controls:
            return
        full = self.show_all_events
        rows = list(self.log) if full else list(self.log)[-12:]
        self._update_text(self.controls["log"], "\r\n".join(rows), follow_end=True)
        if "log-toggle" in self.controls:
            import win32gui as g
            for key, text in (
                ("log-toggle", "접기" if full else "전체 보기"),
                ("log-title", f"{'전체' if full else '최근'} 로그 · {len(rows)}/{len(self.log)}건"),
            ):
                if g.GetWindowText(self.controls[key]) != text:
                    g.SetWindowText(self.controls[key], text)

    def _event_log_visible(self):
        hwnd = self.windows.get("log")
        if not hwnd:
            return False
        import win32gui as g
        return bool(g.IsWindowVisible(hwnd))

    def record(self, message, at=None):
        self.log.append(_clock_text(time.time() if at is None else at) + "  " + message)
        # Keep the bounded in-memory log current while hidden. The native
        # edit box is hydrated once by show(), not on every hidden-window tick.
        if self._event_log_visible():
            self._show_events()

    def _sync_hang_actions(self):
        from win32gui import EnableWindow, GetWindowText, SetWindowText

        latest = self.latest_hang
        label = ("AP 사건 근거 · " + _clock_text(latest[0])[:8]
                 if latest is not None else "최근 AP 사건 근거")
        for kind in ("widget","log"):
            control = self.controls.get(kind+"-hang")
            if control:
                if GetWindowText(control) != label:
                    SetWindowText(control,label)
                EnableWindow(control,latest is not None)

    def record_hang_notice(self, event):
        """Use the local admitted event, independent of Windows popup acceptance."""
        if (not isinstance(event,dict) or event.get("kind") != "hang_suspect"
                or event.get("masked_tray") is not True):
            return
        ident, observed, expiry = (event.get(k) for k in ("incident_id","observed_at","expires_at"))
        now = int(time.time())
        if (not isinstance(ident,str) or not re.fullmatch(r"[a-f0-9]{32}",ident)
                or type(observed) is not int or type(expiry) is not int
                or not 0 <= now-observed <= 210 or not now <= expiry <= now+60):
            return
        key = observed, ident
        if key in self.hang_log_keys:
            return
        self.hang_log_keys.append(key)
        from .hang_investigation import build_hang_balloon_payload

        label = build_hang_balloon_payload(event)["evidence_summary"]
        self.record("AP 이상 의심 · "+label, observed)
        if self.latest_hang is None or observed >= self.latest_hang[0]:
            self.latest_hang=key
            self._sync_hang_actions()

    def record_linked_connection_notice(self,event):
        from .ap_stability_alerts import linked_hang_route

        ident=linked_hang_route(event,int(time.time()))
        if ident is None:
            return
        observed=event["at"]
        key=("down",observed,event["incident_id"])
        if key in self.hang_log_keys:
            return
        self.hang_log_keys.append(key)
        self.record("AP 연결 장애 확인 · 연결된 Hang 근거",observed)
        if self.latest_hang is None or observed >= self.latest_hang[0]:
            self.latest_hang=(observed,ident)
            self._sync_hang_actions()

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
            has_scoped_sources = bool(scoped_log and scoped_log.active)
            if has_scoped_sources and snapshot:
                known = set(scoped_log.active)
                # Never let another healthy or tracked device obscure a
                # stale device for which there is no scoped event.
                for dev in snapshot.devices:
                    key = (dev.get("id"), dev.get("collection_generation"))
                    candidates = [(*key, source.get("command")) for source in dev.get("sources", ())
                                  if source.get("display_state") == "delayed"]
                    if (dev.get("stale") and not any(item[:2] == key for item in known)
                            or any(item not in known for item in candidates)):
                        has_scoped_sources = False
                        break
            if (pres.reason_code != "collection_in_progress"
                    and not (pres.reason_code == "command_stale" and scoped_log and has_scoped_sources)):
                self.record(pres.tooltip)
        backup=backup_log_sample(snapshot,self.last_backup_sample)
        if backup is not None:
            self.last_backup_sample=backup
            self.record(backup[1],backup[0])
        for at,text in manual_backup_log_samples(snapshot,self.last_manual_backup_samples):
            self.record(text,at)
        if snapshot and snapshot.available and not snapshot.closed and snapshot.manual_backup_events:
            self.last_manual_backup_samples=snapshot.manual_backup_events
        model = getattr(self, "device_rows", None)
        if model is not None:
            model.update(snapshot, pres.checked_at)
            counts = {state: sum(row.verdict == state for row in model.rows)
                      for state in ("ok", "starting", "warning", "error", "idle", "held")}
            self.summary_caption = (
                f"등록 장비 {snapshot.registered_count}대 · 정상 {counts['ok']} · 수집/첫 관측 {counts['starting']} · "
                f"이상 {counts['warning']+counts['error']} · 대기/보류 {counts['idle']+counts['held']}"
                if snapshot and snapshot.available and not snapshot.closed else "장비 상태 미확인"
            ) + "\r\n갱신 " + _clock_text(pres.checked_at)
            self.widget_caption = widget_text(pres, snapshot) + "\r\n" + self.summary_caption
            if snapshot and snapshot.available and not snapshot.closed:
                if snapshot.backup_summary:
                    self.summary_caption += "\r\n" + snapshot.backup_summary
                for _, text in snapshot.manual_backup_events:
                    self.summary_caption += "\r\n" + text
            for kind, hwnd in self.windows.items():
                if g.IsWindowVisible(hwnd):
                    key, caption = (("widget", self.widget_caption) if kind == "widget" else
                                    ("log-summary", self.summary_caption))
                    if g.GetWindowText(self.controls[key]) != caption:
                        g.SetWindowText(self.controls[key], caption)
                    self._render_rows(kind)

    def close(self):
        import win32gui as g
        for hwnd in self.windows.values():
            if g.IsWindow(hwnd):
                g.DestroyWindow(hwnd)
        g.UnregisterClass(self.class_name, self.instance)
