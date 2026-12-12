"""Cooperative recovery for one service worker's active SSH poll."""
from collections import deque
from contextlib import contextmanager
from threading import Lock

from .ssh_shell import ShellSession


class ServiceCollectionWatch:
    delays = (5, 15, 30)

    def __init__(self, clock, wall):
        self.clock = clock
        self.wall = wall
        self.lock = Lock()
        self.events = deque(maxlen=12)
        self.active = None
        self.retiring = None
        self.retry_at = 0
        self.attempts = 0
        self.exhausted = False

    @contextmanager
    def command(self, session, timeout, period):
        with self.lock:
            self.active = (session, self.clock() + 3 * max(timeout, period))
        try:
            yield
        finally:
            with self.lock:
                self.active = None
                cancelled = self.retiring is not None
        if cancelled:
            # Handle a command that completed concurrently with cancellation
            # through the same worker-owned close path as a receive timeout.
            raise TimeoutError("service collection watchdog")

    def _record(self, state):
        self.events.append({"at": int(self.wall()), "state": state})

    def hold(self, worker, *, inflight, committed, eligible):
        with self.lock:
            if self.exhausted:
                return True
            if self.retiring is not None:
                transport, sock = self.retiring
                if (inflight or not committed or not eligible or self.clock() < self.retry_at
                        or worker.session is not None):
                    return True
                try:
                    released = not transport.is_active() and not transport.is_alive() and sock.fileno() == -1
                except (AttributeError, OSError, ValueError):
                    released = False
                if not released:
                    return True
                self.retiring = None
                self._record("resources_released")
                return False
            if not eligible or not inflight or self.active is None:
                return False
            session, deadline = self.active
            if self.clock() < deadline:
                return False
            if self.attempts >= len(self.delays):
                self.exhausted = True
                self._record("retry_limit")
                return True
            # Capture the specific Paramiko transport and socket *before* the
            # owning worker closes them. A null session field alone is no proof.
            try:
                transport = session.transport.client.get_transport()
                sock = transport.sock
                observed = callable(transport.is_active) and callable(transport.is_alive) and callable(sock.fileno)
            except (AttributeError, OSError, RuntimeError, ValueError):
                observed = False
            if not isinstance(session, ShellSession) or not observed:
                self.exhausted = True
                self._record("ownership_unverified")
                return True
            self.retiring = (transport, sock)
            self.retry_at = self.clock() + self.delays[self.attempts]
            self.attempts += 1
            self._record("cancel_requested")
            # Signals an Event. The original worker owns close.
            try:
                session.cancel()
            except (OSError, RuntimeError):
                self._record("cancel_failed")
            return True

    def status(self):
        with self.lock:
            return {"attempts": self.attempts, "events": list(self.events)} if self.events else None
