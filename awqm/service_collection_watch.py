"""Cooperative recovery for one service worker's active SSH poll."""
from collections import deque
from contextlib import contextmanager
import socket
from threading import Lock

from .scheduler import CPU_FRESH_SECONDS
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
        self.startup_warned = False
        self.stable_cycles = 0
        self.last_stable = None
        self.last_cpu = None

    @contextmanager
    def command(self, session, timeout, period):
        with self.stage("poll", session, 3 * max(timeout, period)):
            yield

    @contextmanager
    def stage(self, stage, session, budget=90):
        with self.lock:
            self.active = (stage, session, self.clock() + budget)
            self.startup_warned = False
        try:
            yield
        finally:
            with self.lock:
                if stage == "connect" and self.startup_warned:
                    self._record("connect_returned")
                self.active = None
                cancelled = self.retiring is not None
        if cancelled:
            # Handle a command that completed concurrently with cancellation
            # through the same worker-owned close path as a receive timeout.
            raise TimeoutError("service collection watchdog")

    def _record(self, state):
        self.events.append({"at": int(self.wall()), "state": state})

    def cycle(self, command, status, period):
        """Re-arm only after three spaced, parsed Radio cycles with fresh successful CPU polls."""
        with self.lock:
            if not self.attempts or self.exhausted or self.retiring is not None:
                return
            if command == "connection" or status != "success":
                self.last_cpu = None
                self.last_stable = None
                self.stable_cycles = 0
            elif command == "show cpuload":
                self.last_cpu = self.clock()
            elif command == "show ap radio-summary" and self.last_cpu is not None:
                now = self.clock()
                fresh_cpu = 0 <= now - self.last_cpu <= CPU_FRESH_SECONDS
                self.last_cpu = None
                if fresh_cpu and (self.last_stable is None or now - self.last_stable >= period):
                    self.last_stable = now
                    self.stable_cycles += 1
                    if self.stable_cycles >= 3:
                        self.attempts = 0
                        self.stable_cycles = 0
                        self.last_stable = None
                        self._record("stable_cycles")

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
            stage, session, deadline = self.active
            if self.clock() < deadline:
                return False
            if stage == "connect":
                # The credential/authentication gate still owns this call. It has
                # not transferred a session, so only its own return can release it.
                if not self.startup_warned:
                    self.startup_warned = True
                    self._record("connect_stalled")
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
                self._record("shell_open_ownership_unverified" if stage == "shell_open" else "ownership_unverified")
                return True
            self.retiring = (transport, sock)
            self.stable_cycles = 0
            self.last_stable = None
            self.last_cpu = None
            if self.attempts >= len(self.delays):
                self.exhausted = True
                self._record("retry_limit")
            else:
                self.retry_at = self.clock() + self.delays[self.attempts]
                self.attempts += 1
                self._record("shell_open_cancel_requested" if stage == "shell_open" else "cancel_requested")
            try:
                session.cancel()
                if stage == "shell_open" and callable(getattr(sock, "shutdown", None)):
                    # Paramiko may be waiting for a channel/PTY reply before it
                    # can observe the signal. Wake this exact socket without
                    # releasing its descriptor or replacing its owning Future.
                    sock.shutdown(socket.SHUT_RDWR)
            except (OSError, RuntimeError, ValueError):
                self._record("cancel_failed")
            return True

    def status(self):
        with self.lock:
            return {"attempts": self.attempts, "events": list(self.events)} if self.events else None
