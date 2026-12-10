"""Bounded recovery budgets for AWQM-owned resources only."""
from time import monotonic


class RecoveryBudget:
    delays = (5, 15, 30)

    def __init__(self, *, clock=monotonic, stable_for=300):
        self._clock = clock
        self._stable_for = stable_for
        self._attempts = 0
        self._ready_at = None

    def mark_ready(self):
        self._ready_at = self._clock()

    def next_delay(self):
        if self._ready_at is not None and self._clock() - self._ready_at >= self._stable_for:
            self._attempts = 0
        self._ready_at = None
        if self._attempts >= len(self.delays):
            return None
        delay = self.delays[self._attempts]
        self._attempts += 1
        return delay


class ThreadWatchdog:
    """Passive liveness check: a stale live owner is never replaced."""

    def __init__(self, *, clock=monotonic, stale_seconds=30):
        self._clock = clock
        self._stale_seconds = stale_seconds
        self._last = clock()

    def heartbeat(self):
        self._last = self._clock()

    def state(self, *, alive):
        if not alive:
            return "dead"
        return "stale" if self._clock() - self._last > self._stale_seconds else "healthy"
