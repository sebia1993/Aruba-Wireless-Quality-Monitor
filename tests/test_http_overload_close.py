"""Verify overload sends 503 and closes in the order required to deliver it."""
import socket
from http.server import BaseHTTPRequestHandler
from threading import Event
from unittest import TestCase

from awqm.http_bounds import BoundedLocalHTTPServer, _MAX_REJECTION_WORKERS


class _RejectedSocket:
    def __init__(self, incoming):
        self.incoming = iter(incoming)
        self.events = []
        self.closed = Event()

    def settimeout(self, seconds):
        if not 0 < seconds <= .5:
            raise AssertionError("rejection socket timeout exceeds the bound")

    def sendall(self, data):
        self.events.append(("send", data))

    def shutdown(self, how):
        self.events.append(("shutdown", how))

    def recv(self, count):
        self.events.append(("drain", count))
        return next(self.incoming)

    def close(self):
        self.events.append(("close", None))
        self.closed.set()


class OverloadCloseTests(TestCase):
    def test_rejection_half_closes_then_drains_before_full_close(self):
        peer = _RejectedSocket((b"GET / HTTP/1.0\r\n\r\n", b""))
        with BoundedLocalHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler,
                                    max_connections=1) as server:
            self.assertTrue(server.capacity.acquire(blocking=False))
            server.process_request(peer, ("127.0.0.1", 0))
            self.assertTrue(peer.closed.wait(2))
            self.assertFalse(server.capacity.acquire(blocking=False))

        self.assertEqual([event for event, _ in peer.events],
                         ["send", "shutdown", "drain", "drain", "close"])
        response = peer.events[0][1]
        self.assertTrue(response.startswith(b"HTTP/1.0 503 "))
        self.assertEqual(response.split(b"\r\n\r\n", 1)[1],
                         b'{"error":"too_many_connections"}')
        self.assertEqual(peer.events[1][1], socket.SHUT_WR)

    def test_overload_cannot_create_unbounded_rejection_workers(self):
        peer = _RejectedSocket(())
        with BoundedLocalHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler,
                                    max_connections=1) as server:
            self.assertTrue(server.capacity.acquire(blocking=False))
            for _ in range(_MAX_REJECTION_WORKERS):
                self.assertTrue(server._rejection_capacity.acquire(blocking=False))
            server.process_request(peer, ("127.0.0.1", 0))
            self.assertTrue(peer.closed.wait(2))
            self.assertEqual(peer.events, [("close", None)])
