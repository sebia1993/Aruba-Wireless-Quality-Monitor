"""Bound the diagnostic HTTPS request envelope, not application execution.

The normal socket idle timeout is insufficient for a trickling peer.
An independent monotonic timer shuts down an unfinished HTTP connection.
An admitted WebSocket transfers to its existing bounded lifetime.
"""
import http.client,socket,threading
from http.server import ThreadingHTTPServer

DEFAULT_LOCAL_MAX_CONNECTIONS = 24
DEFAULT_LOCAL_SOCKET_TIMEOUT = 10.0

class ConnectionDeadline:
    def __init__(self,connection,seconds):
        if not 0<seconds<=60:raise ValueError("invalid HTTP lifetime")
        self.connection=connection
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


class BoundedLocalHTTPServer(ThreadingHTTPServer):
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
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            try:
                request.settimeout(0.5)
                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Cache-Control: no-store\r\n"
                    b"Connection: close\r\n"
                    b"Content-Length: 32\r\n\r\n"
                    b'{"error":"too_many_connections"}'
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.capacity.release()
            raise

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
