"""Bounded cache and KST windows for explicitly requested historical analyses."""
from collections import OrderedDict
from json import dumps, loads
from threading import Lock
from time import monotonic

from .operator_hourly_rf import kst_day

_TTL_SECONDS = 300
_DAY = 86400
_WINDOW_SECONDS = 900


class HistoryAnalysisBusy(RuntimeError):
    """A bounded analysis is already running or invalidated during the read."""


class LongHistoryCache:
    """Keep only compact result bytes; never cache auth decisions or read errors.

    The caller admits access before every read and keys results by exact scope.
    At most one miss may run at a time per view, without holding the cache lock
    while acquiring SQLite data. Busy does not evict a still valid result.
    """

    def __init__(self, *, clock=monotonic, max_entries=16, max_bytes=256 * 1024):
        if (type(max_entries) is not int or not 1 <= max_entries <= 32
                or type(max_bytes) is not int or not 1 <= max_bytes <= 256 * 1024):
            raise ValueError("Invalid historical analysis cache limits")
        self._clock = clock
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._entries = OrderedDict()
        self._lock = Lock()
        self._running = False
        self._last_check = None
        self._generation = 0

    def _check_clock_locked(self):
        now = self._clock()
        if self._last_check is not None and now < self._last_check:
            self._entries.clear()
            self._generation += 1
        self._last_check = now
        return now

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._generation += 1

    @staticmethod
    def _valid_key(key):
        return (type(key) is tuple and 0 < len(key) <= 16
                and all((type(v) is str and len(v) <= 256) or (type(v) is int and abs(v) <= 2**53 - 1) for v in key))

    def read(self, key, loader):
        if not self._valid_key(key):
            raise ValueError("Invalid historical analysis key")
        with self._lock:
            now = self._check_clock_locked()
            cached = self._entries.pop(key, None)
            if cached is not None and now < cached[0]:
                self._entries[key] = cached
                payload = cached[1]
                generation = None
            elif self._running:
                raise HistoryAnalysisBusy()
            else:
                generation = self._generation
                self._running = True
        if generation is None:
            return loads(payload)
        try:
            result = loader()
            payload = dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(payload) > self._max_bytes:
                raise ValueError("Historical analysis exceeds response limit")
            with self._lock:
                finished = self._check_clock_locked()
                if self._generation != generation:
                    raise HistoryAnalysisBusy()
                self._entries[key] = (finished + _TTL_SECONDS, payload)
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)
            return result
        finally:
            with self._lock:
                self._running = False


def comparison_window(now, *, previous_weekday=False):
    """Half-open KST interval encompassing the inclusive +/-15 minute tolerance."""
    if (type(now) is not int or not 4 * _DAY <= now < 253402268400
            or type(previous_weekday) is not bool):
        raise ValueError("Invalid historical comparison timestamp")
    target = now - _DAY
    if previous_weekday:
        while ((kst_day(target) + 32400) // _DAY + 3) % 7 >= 5:
            target -= _DAY  # Saturday/Sunday; Unix day zero was Thursday.
    return target - _WINDOW_SECONDS, target, target + _WINDOW_SECONDS + 1
