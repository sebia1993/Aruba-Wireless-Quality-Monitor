"""Bounded previous connected-client count, not evidence of service impact."""
from math import isfinite
from threading import Lock
from types import MappingProxyType
from typing import NamedTuple

from .aos8 import MAC


class LossImpact(NamedTuple):
    clients: int | None
    measured_aps: int
    affected_aps: int
    baseline_at: int | float | None
    loss_at: int | float


def _valid_stamp(value):
    return (type(value) is int and value >= 0
            or type(value) is float and value >= 0 and isfinite(value))


def _wired(mac):
    return isinstance(mac, str) and mac == mac.lower() and MAC.fullmatch(mac) is not None


class _FrozenPreLoss(NamedTuple):
    baseline_at: int | float
    loss_at: int | float
    counts: MappingProxyType

    def estimate(self, victims):
        if not _valid_victims(victims):
            return None
        distinct = set(victims)
        overlap = distinct.intersection(self.counts)
        total = sum(self.counts[mac] for mac in overlap) if overlap == distinct else None
        return LossImpact(total, len(overlap), len(distinct),
                          self.baseline_at if overlap else None, self.loss_at)


def _valid_victims(victims):
    return (isinstance(victims, (set, frozenset, tuple, list)) and 0 < len(victims) <= APPreLossCounts.MAX_APS
            and all(_wired(mac) for mac in victims))


class APPreLossCounts:
    """One bounded counted Association epoch for an externally verified scope.

    The caller supplies distinct-station totals already cross-checked with
    Active AP-mode counts and owned Inventory. Never store station identities.
    """

    MAX_GAP = 600
    MAX_APS = 4096
    MAX_CLIENTS = 50_000

    def __init__(self):
        self._lock = Lock()
        self._last = None
        self._frame = None

    def reset(self):
        with self._lock:
            self._frame = None

    def record(self, counts, observed_at, scope):
        if not _valid_stamp(observed_at):
            return False
        with self._lock:
            if self._last is not None and observed_at <= self._last:
                return False
            self._last = observed_at
            self._frame = None
            if (not scope or not isinstance(counts, dict) or len(counts) > self.MAX_APS
                    or any(not _wired(mac) or type(n) is not int or not 0 <= n <= self.MAX_CLIENTS
                           for mac, n in counts.items())
                    or sum(counts.values()) > self.MAX_CLIENTS):
                return False
            self._frame = (scope, observed_at, MappingProxyType(dict(counts)))
            return True

    def freeze(self, loss_at, scope):
        """Pin the last accepted batch before Inventory started, without copying it."""
        if not _valid_stamp(loss_at) or not scope:
            return None
        with self._lock:
            frame = self._frame
            if not frame or frame[0] != scope or not 0 < loss_at - frame[1] <= self.MAX_GAP:
                return None
            return _FrozenPreLoss(frame[1], loss_at, frame[2])

    def estimate(self, victims, loss_at, scope):
        """Freeze a single same-scope pre-loss count; partial sums are withheld."""
        if not _valid_victims(victims) or not _valid_stamp(loss_at) or not scope:
            return None
        capture = self.freeze(loss_at, scope)
        return capture.estimate(victims) if capture else LossImpact(None, 0, len(set(victims)), None, loss_at)
