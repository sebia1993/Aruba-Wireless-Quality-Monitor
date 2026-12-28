"""TLS admission stays capped when session probes overlap dashboard reads."""
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from tools.fixtures.https.diagnostic_web import RestrictedTLS


class TLSBurstTests(unittest.TestCase):
    def setUp(self):
        self.server = RestrictedTLS.__new__(RestrictedTLS)
        self.server.shutdown_request = Mock()
        self.request = object()
        self.address = ("127.0.0.1", 0)

    def test_brief_overlap_can_reuse_a_returning_slot_without_an_extra_worker(self):
        slot = threading.BoundedSemaphore(1)
        slot.acquire()
        # Release the busy worker when the accept loop starts a bounded wait.
        def acquire(blocking=True, timeout=None):
            if blocking and timeout is not None and 0 < timeout <= 0.25:
                slot.release()
            return slot.acquire(blocking=False)
        self.server.capacity = Mock(acquire=acquire)
        with patch.object(ThreadingHTTPServer, "process_request") as start:
            self.server.process_request(self.request, self.address)
            start.assert_called_once_with(self.request, self.address)
        self.server.shutdown_request.assert_not_called()
        self.assertFalse(slot.acquire(blocking=False))
        slot.release()

    def test_sustained_saturation_closes_socket_without_dispatch(self):
        self.server.capacity = Mock()
        self.server.capacity.acquire.return_value = False
        with patch.object(ThreadingHTTPServer, "process_request") as start:
            self.server.process_request(self.request, self.address)
            start.assert_not_called()
        self.server.shutdown_request.assert_called_once_with(self.request)
        self.server.capacity.release.assert_not_called()
        self.server.capacity.acquire.assert_called_once()
        self.assertLessEqual(self.server.capacity.acquire.call_args.kwargs["timeout"], 0.25)

    def test_failed_dispatch_returns_exactly_one_slot(self):
        self.server.capacity = threading.BoundedSemaphore(1)
        with patch.object(ThreadingHTTPServer, "process_request", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.server.process_request(self.request, self.address)
        self.assertTrue(self.server.capacity.acquire(blocking=False))
        self.assertFalse(self.server.capacity.acquire(blocking=False))
