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
        self._timer = timer_factory(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        self.close()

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


class _HeldSession:
    def __init__(self, session, signal, host, pin, role):
        self._session = session
        self.signal = signal
        self.binding = (host, pin, role)
        self.taken = False

    def __getattr__(self, name):
        return getattr(self._session, name)


class DeferredReviewSessionHold(ReviewSessionHold):
    """Keep the monitor reservation between preview and confirmation requests.

    The request must always call probe_finished() after its last transport
    attempt returns, even on error. Expiry stops the probes but cannot release
    the owner while an in-flight transport is still unwinding.
    """
    def __init__(self, owner, *, release, stop, **options):
        self._lease_lock = Lock()
        self._release = release
        self._request_drained = False
        self._hold_closed = False
        self._claimed = False
        self._expired = False
        self._reservation_stop = stop
        super().__init__(owner, stop=stop, **options)

    def _finish(self, *, probe=False, closed=False):
        with self._lease_lock:
            self._request_drained |= probe
            self._hold_closed |= closed
            if not (self._request_drained and self._hold_closed):
                return
            release, self._release = self._release, None
        if release is not None:
            release()

    def retain_live(self, host, pin, role, session, signal):
        if not signal.park(self._reservation_stop):
            return False
        return self.retain(host, pin, role, _HeldSession(session, signal, host, pin, role))

    def close_unadopted(self, session):
        """An exact taken handle that the collector refused remains our responsibility."""
        try:
            session.close()
        except Exception:
            self._unconfirmed(session)

    def probe_finished(self):
        self._finish(probe=True)

    def close(self):
        self._reservation_stop.set()
        try:
            super().close()
        finally:
            self._finish(closed=True)

    def _expire(self):
        with self._lease_lock:
            if self._claimed:
                return
            self._expired = True
        self.close()

    def take(self, owner, committed):
        with self._lease_lock:
            if not self._request_drained or self._expired:
                return None
            # Serialize a late timeout with the exact in-process transfer.
            sessions = super().take(owner, committed)
            if sessions is not None:
                self._claimed = True
                for session in sessions.values():
                    if isinstance(session, _HeldSession):
                        session.taken = True
            return sessions
