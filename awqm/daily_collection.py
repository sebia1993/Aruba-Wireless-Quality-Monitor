"""Bounded current-process KST rollup of actual scheduled collection attempts."""
from threading import Lock

from .operator_hourly_rf import kst_day

_SUCCESS = frozenset(("success", "parsed"))
_TERMINAL = _SUCCESS | {"partial", "parse_error", "permission_denied", "unsupported", "transport_error"}
_MAX_ELAPSED_MS = 600_000


def _stamp(value):
    return type(value) is int and 0 < value < 253402268400


class DailyCollection:
    """Same-owner scalar attempt counts; one day per command, seven days per WLC."""

    def __init__(self, commands):
        order = tuple(commands)
        if (not 0 < len(order) <= 64
                or not all(isinstance(c, str) and 0 < len(c) <= 96 and c.isascii()
                           and c.isprintable() and c == c.strip() for c in order)
                or len(set(order)) != len(order)):
            raise ValueError("invalid routine command allowlist")
        self._order = order
        self._allowed = frozenset(order)
        self._lock = Lock()
        self._first = self._last = None
        self._counts = {}
        self._days = {}

    def record(self, at, command, status, elapsed_ms=None):
        if (not _stamp(at) or not isinstance(command, str) or command not in self._allowed
                or not isinstance(status, str) or status not in _TERMINAL):
            return False
        measured = status in _SUCCESS and type(elapsed_ms) is int and 0 <= elapsed_ms <= _MAX_ELAPSED_MS
        with self._lock:
            if self._last is not None and at < self._last:
                return False
            day = kst_day(at)
            if self._last is None or day != kst_day(self._last):
                self._counts.clear()
                self._days = {d:total for d,total in self._days.items() if day-6*86400 <= d < day}
                self._first = at
            aggregate = self._days.setdefault(day, [0, 0, 0, 0, at, at])
            aggregate[0] += 1
            aggregate[1] += status in _SUCCESS
            if measured:
                aggregate[2] += 1
                aggregate[3] += elapsed_ms
            aggregate[5] = at
            self._last = at
            row = self._counts.setdefault(command, [0, 0, 0])
            row[0] += 1
            if measured:
                row[1] += 1
                row[2] += elapsed_ms
        return True

    def snapshot(self, now):
        if not _stamp(now):
            return None
        with self._lock:
            if self._last is None or now < self._last or kst_day(now) != kst_day(self._last):
                return None
            first, last = self._first, self._last
            values = [(cmd, *self._counts[cmd]) for cmd in self._order if cmd in self._counts]
        attempts = sum(row[1] for row in values)
        timed = sum(row[2] for row in values)

        def average(n, total):
            return round(total / n, 1) if n else None

        return {"day_start_at": kst_day(last), "first_at": first, "last_at": last,
                "attempts": attempts, "timed": timed,
                "average_ms": average(timed, sum(row[3] for row in values)),
                "commands": [{"command": cmd, "attempts": count, "timed": n, "average_ms": average(n, total)}
                             for cmd, count, n, total in values]}


    def weekly_snapshot(self, now):
        """Seven calendar days of this runtime only, not historical uptime."""
        if not _stamp(now):
            return None
        today = kst_day(now)
        with self._lock:
            if self._last is not None and now < self._last:
                return None
            retained = {day:tuple(row) for day,row in self._days.items()}
        days = []
        for day in range(today-6*86400,today+1,86400):
            row = {"day_start_at":day, "attempts":None, "success":None, "timed":None,
                   "average_ms":None, "success_percent":None, "first_at":None, "last_at":None}
            if day in retained:
                attempts, success, timed, elapsed, first, last = retained[day]
                row.update(attempts=attempts, success=success, timed=timed, first_at=first,last_at=last,
                           average_ms=round(elapsed/timed,1) if timed else None,
                           success_percent=round(success*100/attempts,1))
            days.append(row)
        return {"tz":"KST", "basis":"current_collection_runtime", "day_start_at":today, "days":days}
