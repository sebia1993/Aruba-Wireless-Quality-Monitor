"""Monotonic, process-local planned-maintenance interval for one WLC.

This object is not a collection switch: it never controls a session, command,
poll interval, CPU protection, or persistence of the underlying observations.
Callers must own the existing registered WLC before reading or changing it.
"""
from hmac import compare_digest
from math import floor, isfinite
from secrets import token_hex
from threading import Lock


_DURATIONS = {"off": 0, "1h": 3600, "4h": 14400}
UNDO_AUDIT_EVENT = "wlc_planned_maintenance_undo"
AUDIT_EVENTS = {choice: f"wlc_planned_maintenance_{choice}" for choice in _DURATIONS}


def reported_remaining_seconds(value):
    """Only a bounded integer from a collector belongs in the status model."""
    return value if type(value) is int and 0 <= value <= _DURATIONS["4h"] else None


class ControllerMaintenance:
    def __init__(self):
        self._lock = Lock()
        self._last_change = None
        self._start = None
        self._duration = 0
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

    def _change_locked(self, choice, stamp):
        if self._last_change is not None and stamp < self._last_change:
            return False
        self._last_change = self._start = stamp
        self._duration = _DURATIONS[choice]
        self._undo = None
        return True

    def _validate_change(self, choice, stamp):
        if type(choice) is not str or choice not in _DURATIONS or not self._valid_stamp(stamp):
            raise ValueError("invalid planned maintenance choice or clock")

    def set(self, choice, stamp):
        """Apply an explicit operator change; invalidate any older undo."""
        self._validate_change(choice, stamp)
        with self._lock:
            return self._change_locked(choice, stamp)

    def set_with_undo(self, choice, stamp, owner):
        """Keep at most one short private undo receipt on this exact WLC object."""
        self._validate_change(choice, stamp)
        if not self._valid_owner(owner):
            raise ValueError("invalid maintenance undo owner")
        with self._lock:
            previous = (self._start, self._duration) if self._remaining_locked(stamp) else (None, 0)
            if not self._change_locked(choice, stamp):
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
            start, duration = previous
            if duration and stamp >= start + duration:
                return False
            if before_restore is not None:
                before_restore()
            self._last_change = stamp
            self._start, self._duration = start, duration
            self._undo = None
            return True

    def remaining_at(self, stamp):
        if not self._valid_stamp(stamp):
            return 0
        with self._lock:
            return self._remaining_locked(stamp)

    def active_at(self, stamp):
        return self.remaining_at(stamp) > 0
