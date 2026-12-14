"""Planned-maintenance interval for one WLC with optional restart persistence (UI-019, V141-06).

This object is not a collection switch: it never controls a session, command,
poll interval, CPU protection, or persistence of the underlying observations.
Callers must own the existing registered WLC before reading or changing it.
"""
from hmac import compare_digest
import json
from math import floor, isfinite
from pathlib import Path
from secrets import token_hex
from threading import Lock
import time

from .fs_safe import atomic_write_text
from .service_config import safe_path

_DURATIONS = {"off": 0, "1h": 3600, "4h": 14400}
UNDO_AUDIT_EVENT = "wlc_planned_maintenance_undo"
AUDIT_EVENTS = {choice: f"wlc_planned_maintenance_{choice}" for choice in _DURATIONS}
MAINTENANCE_STATE_FILE = "config/planned-maintenance.json"


def reported_remaining_seconds(value):
    """Only a bounded integer from a collector belongs in the status model."""
    return value if type(value) is int and 0 <= value <= _DURATIONS["4h"] else None


def format_maintenance_remaining_ko(seconds: int | None) -> str:
    if seconds is None or seconds < 0:
        return "종료 시각 미확인"
    if seconds == 0:
        return "정상 운영"
    if seconds < 60:
        return "1분 미만"
    minutes = (seconds + 59) // 60 if seconds < 3600 else seconds // 60
    if minutes < 60:
        return f"{minutes}분 남음"
    hours, rem_m = divmod(minutes, 60)
    return f"{hours}시간 {rem_m}분 남음" if rem_m else f"{hours}시간 남음"


class PersistentMaintenanceStore:
    """Atomic JSON persistence for WLC planned maintenance windows across restarts (V141-06).

    Never stores one-time undo receipts: restarts cleanly restore remaining time
    (or auto-expire past deadlines) without enabling stale undo replays.
    """

    def __init__(self, state_root: Path | str):
        self.root = Path(state_root)
        self.path = safe_path(self.root, MAINTENANCE_STATE_FILE)
        self._lock = Lock()

    def _read_all_locked(self) -> tuple[dict, bool]:
        if not self.path.exists():
            return {}, False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("controllers"), dict):
                return {}, True
            return dict(data["controllers"]), False
        except (OSError, ValueError):
            return {}, True

    def load_entry(self, wlc_id: str) -> tuple[dict | None, bool]:
        """Return (entry_or_none, corrupted_flag)."""
        with self._lock:
            entries, corrupted = self._read_all_locked()
            if corrupted:
                return None, True
            entry = entries.get(str(wlc_id))
            if entry is None:
                return None, False
            if not isinstance(entry, dict) or type(entry.get("end_utc")) is not int:
                return None, True
            return dict(entry), False

    def save_entry(self, wlc_id: str, entry: dict | None):
        with self._lock:
            entries, _ = self._read_all_locked()
            key = str(wlc_id)
            if entry is None:
                entries.pop(key, None)
            else:
                entries[key] = dict(entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                self.path,
                json.dumps({"version": 1, "controllers": entries}, ensure_ascii=False, indent=2),
            )


class ControllerMaintenance:
    def __init__(self, *, persist_store: PersistentMaintenanceStore | None = None, wlc_id: str | None = None, wall=time.time, mono=time.monotonic):
        self._lock = Lock()
        self._persist = persist_store
        self._wlc_id = str(wlc_id) if wlc_id else None
        self._wall = wall
        self._mono = mono
        self._last_change = None
        self._start = None
        self._duration = 0
        self._start_utc = None
        self._end_utc = None
        self._actor = None
        self._source = None
        self._state_unavailable = False
        self._undo = None
        if self._persist is not None and self._wlc_id is not None:
            self._restore_from_disk()

    def _restore_from_disk(self):
        entry, corrupted = self._persist.load_entry(self._wlc_id)
        if corrupted:
            self._state_unavailable = True
            return
        if not entry:
            return
        now_wall = int(self._wall())
        end_utc = entry.get("end_utc")
        start_utc = entry.get("start_utc")
        if end_utc is None or end_utc <= now_wall:
            # Auto-expire past deadlines on restart; never re-enable stale maintenance.
            try:
                self._persist.save_entry(self._wlc_id, None)
            except OSError:
                pass
            return
        remaining = min(_DURATIONS["4h"], max(0, end_utc - now_wall))
        if remaining > 0:
            now_mono = self._mono()
            self._last_change = self._start = now_mono
            self._duration = remaining
            self._start_utc = start_utc if type(start_utc) is int else now_wall
            self._end_utc = end_utc
            self._actor = entry.get("actor")
            self._source = entry.get("source")
            # Never restore one-time undo receipts across process restart (V141-06).
            self._undo = None

    @staticmethod
    def _valid_stamp(stamp):
        return type(stamp) in (int, float) and 0 <= stamp <= 1e15 and isfinite(stamp)

    @staticmethod
    def _valid_owner(owner):
        return isinstance(owner, str) and 0 < len(owner) <= 256

    def _remaining_locked(self, stamp):
        if not self._duration or not self._start <= stamp < self._start + self._duration:
            return 0
        # Calculate from the original duration; rounding the deadline can
        # otherwise report 3601 seconds on activation.
        return max(0, self._duration - floor(stamp - self._start))

    def _persist_locked(self, choice: str | None, actor: str | None = None, source: str | None = None):
        if self._persist is None or self._wlc_id is None:
            return
        if self._duration <= 0 or self._end_utc is None:
            self._persist.save_entry(self._wlc_id, None)
        else:
            self._persist.save_entry(
                self._wlc_id,
                {
                    "wlc_id": self._wlc_id,
                    "choice": choice or "custom",
                    "start_utc": self._start_utc,
                    "end_utc": self._end_utc,
                    "actor": actor or self._actor or "operator",
                    "source": source or self._source or "settings",
                },
            )

    def _change_locked(self, choice, stamp, *, actor=None, source=None):
        if self._last_change is not None and stamp < self._last_change:
            return False
        self._last_change = self._start = stamp
        self._duration = _DURATIONS[choice]
        self._state_unavailable = False
        now_wall = int(self._wall())
        if self._duration > 0:
            self._start_utc = now_wall
            self._end_utc = now_wall + self._duration
            self._actor = actor or "operator"
            self._source = source or choice
        else:
            self._start_utc = None
            self._end_utc = None
            self._actor = actor
            self._source = "off"
        self._undo = None
        self._persist_locked(choice, actor=actor, source=source)
        return True

    def _validate_change(self, choice, stamp):
        if type(choice) is not str or choice not in _DURATIONS or not self._valid_stamp(stamp):
            raise ValueError("invalid planned maintenance choice or clock")

    def set(self, choice, stamp, *, actor=None, source=None):
        """Apply an explicit operator change; invalidate any older undo."""
        self._validate_change(choice, stamp)
        with self._lock:
            return self._change_locked(choice, stamp, actor=actor, source=source)

    def set_with_undo(self, choice, stamp, owner, *, actor=None, source=None):
        """Keep at most one short private undo receipt on this exact WLC object."""
        self._validate_change(choice, stamp)
        if not self._valid_owner(owner):
            raise ValueError("invalid maintenance undo owner")
        with self._lock:
            previous = (
                (self._start, self._duration, self._start_utc, self._end_utc)
                if self._remaining_locked(stamp)
                else (None, 0, None, None)
            )
            if not self._change_locked(choice, stamp, actor=actor or owner, source=source or choice):
                return None
            if self._duration or previous[1]:
                receipt = token_hex(16)
                self._undo = receipt, owner, stamp, previous
                return receipt
            return None

    def undo(self, receipt, stamp, owner, *, before_restore=None):
        if (not isinstance(receipt, str) or len(receipt)!=32 or
                any(char not in "0123456789abcdef" for char in receipt) or
                not self._valid_stamp(stamp) or not self._valid_owner(owner)):
            return False
        with self._lock:
            if self._undo is None:
                return False
            expected, operator, changed, previous = self._undo
            if (owner != operator or not compare_digest(expected, receipt) or
                    not changed <= stamp < changed + 5):
                return False
            start, duration, prev_start_utc, prev_end_utc = previous
            if duration and stamp >= start + duration:
                return False
            if before_restore is not None:
                before_restore()
            self._last_change = stamp
            self._start, self._duration = start, duration
            self._start_utc, self._end_utc = prev_start_utc, prev_end_utc
            self._undo = None
            self._persist_locked("undo", actor=owner, source="undo")
            return True

    def remaining_at(self, stamp):
        if not self._valid_stamp(stamp):
            return 0
        with self._lock:
            return self._remaining_locked(stamp)

    def active_at(self, stamp):
        return self.remaining_at(stamp) > 0

    def status_at(self, stamp, *, wall_now: int | None = None, published_cleared: bool | None = None) -> dict:
        """Return UI-019 status payload without mutating maintenance state."""
        ref_wall = int(self._wall()) if wall_now is None else int(wall_now)
        with self._lock:
            if self._state_unavailable:
                return {
                    "state": "unavailable",
                    "label": "점검 상태 확인 불가",
                    "remaining_seconds": None,
                    "remaining_label": "확인 불가",
                    "start_utc": None,
                    "end_utc": None,
                    "actor": None,
                    "source": None,
                    "reference_at": ref_wall,
                }
            rem = self._remaining_locked(stamp) if self._valid_stamp(stamp) else 0
            if rem > 0:
                rem_label = format_maintenance_remaining_ko(rem)
                return {
                    "state": "active",
                    "label": f"계획 점검 · {rem_label}",
                    "remaining_seconds": rem,
                    "remaining_label": rem_label,
                    "start_utc": self._start_utc,
                    "end_utc": self._end_utc,
                    "actor": self._actor,
                    "source": self._source,
                    "reference_at": ref_wall,
                }
            # Countdown elapsed locally, but collector has not yet published clearance.
            if published_cleared is False and self._end_utc is not None:
                return {
                    "state": "ending_confirm",
                    "label": "종료 확인 중",
                    "remaining_seconds": 0,
                    "remaining_label": "종료 확인 중",
                    "start_utc": self._start_utc,
                    "end_utc": self._end_utc,
                    "actor": self._actor,
                    "source": self._source,
                    "reference_at": ref_wall,
                }
            return {
                "state": "normal",
                "label": "정상 운영",
                "remaining_seconds": 0,
                "remaining_label": "정상 운영",
                "start_utc": None,
                "end_utc": None,
                "actor": None,
                "source": None,
                "reference_at": ref_wall,
            }
