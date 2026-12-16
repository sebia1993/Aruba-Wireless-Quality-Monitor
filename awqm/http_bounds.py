"""Bound the diagnostic HTTPS request envelope, not application execution.

The normal socket idle timeout is insufficient for a trickling peer.
An independent monotonic timer shuts down an unfinished HTTP connection.
An admitted WebSocket transfers to its existing bounded lifetime.
"""
import http.client,socket,threading,time
from http.server import ThreadingHTTPServer
from socketserver import TCPServer

DEFAULT_LOCAL_MAX_CONNECTIONS = 24
DEFAULT_LOCAL_SOCKET_TIMEOUT = 10.0
_MAX_REJECTION_WORKERS = 4
_REJECTION_TIMEOUT = 0.25
_MAX_REJECTION_DRAIN_BYTES = 16 * 1024
_BUSY_BODY = b'{"error":"too_many_connections"}'
_BUSY_RESPONSE = (
    b"HTTP/1.0 503 Service Unavailable\r\n"
    b"Content-Type: application/json; charset=utf-8\r\n"
    b"Cache-Control: no-store\r\n"
    b"Connection: close\r\n"
    + f"Content-Length: {len(_BUSY_BODY)}\r\n\r\n".encode("ascii") + _BUSY_BODY
)

class ConnectionDeadline:
    def __init__(self,connection,seconds):
        if not 0<seconds<=60:raise ValueError("invalid HTTP lifetime")
        self.connection=connection
        self.end = time.monotonic() + seconds
        self.lock=threading.Lock()
        self.active=True;self.expired=False
        self.timer=threading.Timer(seconds,self._expire)
        self.timer.daemon=True
        self.timer.start()
    def _expire(self):
        with self.lock:
            if not self.active:return
            self.active=False;self.expired=True
            try:self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:pass
    def remaining(self):
        return max(0.0, self.end - time.monotonic())

    def disarm(self):
        """Synchronize handoff so a cancelled timer cannot close a new WSS."""
        with self.lock:
            self.active=False
            self.timer.cancel()
            return not self.expired

class HeaderBudget:
    """Readline adapter for the stdlib HTTP header parser only."""
    def __init__(self,stream,total=32768,line=8192):
        if not 0<line<=total:raise ValueError("invalid header limits")
        self.stream=stream;self.remaining=total;self.line=line
    def readline(self,size=-1):
        allowed=min(self.remaining,self.line)
        if allowed<=0:raise http.client.HTTPException("header budget exhausted")
        data=self.stream.readline(min(allowed+1,size) if size>=0 else allowed+1)
        if len(data)>allowed:raise http.client.LineTooLong("header budget")
        self.remaining-=len(data)
        return data


class NumericLoopbackBind:
    """Do not wait for reverse DNS before serving a loopback dashboard."""

    def server_bind(self):
        if self.server_address[0] != "127.0.0.1":
            return super().server_bind()
        # HTTPServer.server_bind also calls getfqdn, even for numeric loopback.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class AWQMHTTPServer(NumericLoopbackBind, ThreadingHTTPServer):
    """Concurrent desktop and Service HTTP endpoints."""


class BoundedLocalHTTPServer(AWQMHTTPServer):
    """Loopback ThreadingHTTPServer with bounded concurrency and per-socket timeout."""
    daemon_threads = True
    # Absorb the desktop shell's parallel asset connections on Python 3.12/3.13.
    # Waiting TCP connections do not bypass the worker semaphore or socket timeout.
    request_queue_size = DEFAULT_LOCAL_MAX_CONNECTIONS

    def __init__(
        self,
        server_address,
        RequestHandlerClass,
        *,
        max_connections=DEFAULT_LOCAL_MAX_CONNECTIONS,
        socket_timeout=DEFAULT_LOCAL_SOCKET_TIMEOUT,
    ):
        if type(max_connections) is not int or max_connections < 1:
            raise ValueError("max_connections must be a positive integer")
        if (isinstance(socket_timeout, bool) or not isinstance(socket_timeout, (int, float))
                or not 0 < socket_timeout <= 60):
            raise ValueError("invalid socket_timeout")
        self.max_connections = max_connections
        self.socket_timeout = float(socket_timeout)
        self.capacity = threading.BoundedSemaphore(max_connections)
        # Rejection never borrows capacity from the application handlers.
        self._rejection_capacity = threading.BoundedSemaphore(_MAX_REJECTION_WORKERS)
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            if not self._rejection_capacity.acquire(blocking=False):
                self.close_request(request)
                return
            try:
                threading.Thread(target=self._reject_busy, args=(request,), daemon=True).start()
            except RuntimeError:
                try:
                    self.close_request(request)
                finally:
                    self._rejection_capacity.release()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.capacity.release()
            raise

    def _reject_busy(self, request):
        # The limit is checked before reading HTTP. Closing a socket with
        # unread request bytes can abort delivery of even a successful send.
        # Send 503, half-close the write side, then allow bounded receive drain.
        # Do not wait for slow clients in the accept loop or run their handlers.
        deadline = time.monotonic() + _REJECTION_TIMEOUT
        remaining_bytes = _MAX_REJECTION_DRAIN_BYTES
        try:
            request.settimeout(_REJECTION_TIMEOUT)
            request.sendall(_BUSY_RESPONSE)
            request.shutdown(socket.SHUT_WR)
            while remaining_bytes:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                request.settimeout(remaining)
                data = request.recv(min(4096, remaining_bytes))
                if not data:
                    break
                remaining_bytes -= len(data)
        except OSError:
            pass
        finally:
            try:
                self.close_request(request)
            finally:
                self._rejection_capacity.release()

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(self.socket_timeout)
            self.finish_request(request, client_address)
        except OSError:
            pass
        except Exception as exc:
            from .internal_diagnostics import record_suppressed_exception
            record_suppressed_exception("http_bounds.local_request_thread", exc)
        finally:
            try:
                self.shutdown_request(request)
            finally:
                self.capacity.release()


class _WSGIJob:
    """One bounded application task dispatched independently of the TLS socket."""
    def __init__(self, run, slots, timeout):
        self.run = run
        self.slots = slots
        self.done = threading.Event()
        self.result = None
        self.error = None
        self.expires_at = time.monotonic() + timeout
        self._admission = threading.Lock()
        self._abandoned = False

    def abandon(self):
        # The wait primitive can return before the monotonic deadline on
        # coarse Windows clocks. Explicitly revoke admission to queued work.
        # Only service()/cancel() releases the bounded queue slot.
        with self._admission:
            self._abandoned = True

    def service(self):
        try:
            with self._admission:
                admitted = not self._abandoned and time.monotonic() < self.expires_at
            if admitted:
                self.result = self.run()
        except BaseException as exc:
            self.error = exc
        finally:
            self.slots.release()
            self.done.set()

    def cancel(self):
        self.slots.release()
        self.done.set()


class BoundedWSGIDispatcher:
    """Waitress worker backend under AWQM's existing secure HTTP ingress."""
    def __init__(self, workers=14, queued=10):
        from waitress.task import ThreadedTaskDispatcher

        if not 1 <= workers <= 24 or not 0 <= queued <= 24:
            raise ValueError("invalid WSGI worker limit")
        self._capacity = threading.BoundedSemaphore(workers + queued)
        self._lock = threading.Lock()
        self._closed = False
        self._dispatcher = ThreadedTaskDispatcher()
        self._dispatcher.set_thread_count(workers)

    def run(self, run, *, timeout):
        with self._lock:
            if timeout <= 0 or self._closed or not self._capacity.acquire(blocking=False):
                return None
            job = _WSGIJob(run, self._capacity, timeout)
            self._dispatcher.add_task(job)
        if not job.done.wait(timeout):
            job.abandon()
            return None
        if job.error is not None:
            raise job.error
        return job.result

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        # Request and stream admission have already stopped; give the bounded
        # WSGI workers time to return before cancelling requests still queued.
        self._dispatcher.shutdown(cancel_pending=True, timeout=5)
