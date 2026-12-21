"""Bound the lifetime of already-authenticated local review transports.

No authentication or collection is performed here. A future caller may use
this only beneath a reserved monitor lease and after validating the one-time
registration receipt and the durable registration result. Capacity must be
reserved before opening a transport; release the monitor lease only after
every transport is adopted or confirmed closed.
"""
from threading import Event, Lock, Timer
from time import monotonic

from .device_profiles import DeviceProfile


class ReviewSessionHold:
    def __init__(self, owner, *, seconds, capacity, close_unconfirmed,
                 clock=monotonic, timer_factory=Timer, stop=None, hosts=None):
        if (not isinstance(owner, str) or not 1 <= len(owner) <= 256
                or type(seconds) not in (int, float) or not 0 < seconds <= 120
                or type(capacity) is not int or not 1 <= capacity <= 20
                or not callable(close_unconfirmed)):
            raise ValueError("invalid registration transport hold")
        self._owner = owner
        self._lock = Lock()
        self._clock = clock
        self._deadline = clock() + seconds
        self._capacity = capacity
        self._unconfirmed = close_unconfirmed
        self._slots = {}
        self._spent = False
        self._finished = Event()
        self._stop = stop
        self._hosts = None if hosts is None else frozenset(hosts)
        self._timer = timer_factory(seconds, self.close)
        self._timer.daemon = True
        self._timer.start()

    def retain(self, host, pin, role, session):
        """Accept ownership of one reviewed handle, or leave it with its caller."""
        if (role not in ("verified_mm", "verified_wlc") or not pin
                or getattr(session, "host_key_fingerprint", None) != pin
                or not callable(getattr(session, "close", None))):
            return False
        try:
            profile = DeviceProfile("WLC-1", host, "review", fingerprint=pin)
        except ValueError:
            return False
        if profile.host != host:
            return False
        with self._lock:
            if (self._spent or (self._stop is not None and self._stop.is_set())
                    or self._clock() >= self._deadline or host in self._slots
                    or (self._hosts is not None and host not in self._hosts)
                    or len(self._slots) >= self._capacity
                    or any(x[1] is session for x in self._slots.values())):
                return False
            self._slots[host] = ((host, pin, role), session)
            return True

    def _bindings(self, owner, committed):
        if (owner != self._owner or type(committed) is not tuple
                or not 1 <= len(committed) <= self._capacity
                or any(type(e) is not tuple or len(e) != 3
                       or any(type(v) is not str for v in e) for e in committed)):
            return None
        bindings = {entry[0]: entry for entry in committed}
        return bindings if len(bindings) == len(committed) else None

    def _matches_locked(self, bindings):
        return (bindings is not None and not self._spent and self._clock() < self._deadline
                and (self._stop is None or not self._stop.is_set())
                and bindings == {k: v[0] for k, v in self._slots.items()})

    def matches(self, owner, verified):
        """Confirm receipt binding without moving ownership or changing the timer."""
        bindings = self._bindings(owner, verified)
        with self._lock:
            return self._matches_locked(bindings)

    def take(self, owner, committed):
        """One all-or-nothing transfer for the caller's verified committed rows."""
        bindings = self._bindings(owner, committed)
        with self._lock:
            if not self._matches_locked(bindings):
                return None
            self._spent = True
            slots, self._slots = self._slots, {}
        self._timer.cancel()
        self._finished.set()
        return {host: session for host, (_, session) in slots.items()}

    def close(self):
        """Close untransferred sessions and report uncertain closes to the owner."""
        with self._lock:
            if self._spent:
                slots = None
            else:
                self._spent = True
                slots, self._slots = self._slots, {}
        if slots is None:
            # Expiry may be closing on its timer thread. Do not let the
            # enclosing monitor release its owner before close/report ends.
            self._finished.wait()
            return
        try:
            self._timer.cancel()
            uncertain = []
            for _, session in slots.values():
                try:
                    session.close()
                except Exception:
                    uncertain.append(session)
            for session in uncertain:
                self._unconfirmed(session)
        finally:
            self._finished.set()
