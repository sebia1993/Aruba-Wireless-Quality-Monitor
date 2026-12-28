"""WSGI and HTTPS event regression tests; loopback and synthetic credentials only."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from io import BytesIO
from ipaddress import IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from wsgiref.util import setup_testing_defaults
import json
import ssl
import threading
import time
import unittest
from unittest.mock import patch

from awqm.audit import AuditLog
from tools.fixtures.https.auth import Auth
from awqm.diagnostic_view import DiagnosticView
from tools.fixtures.https.diagnostic_web import RestrictedTLS, diagnostic_wsgi_app, handler_for
from awqm.http_bounds import BoundedWSGIDispatcher, _WSGIJob
from awqm.report_jobs import ReportJobs
from awqm.storage import Store
from tools.fixtures.https.web_config import tls_context
from test_diagnostic_web import certificate


class DiagnosticWsgiSseTests(unittest.TestCase):
    def test_wsgi_policy_uses_peer_not_forwarded_identity_and_keeps_csrf(self):
        authority = "127.0.0.1:8443"
        cfg = SimpleNamespace(authority=authority, expires_at=time.time() + 60,
                              networks=(IPv4Network("127.0.0.1/32"),))
        auth = Auth({"op": "operator"}, lambda u, p: True)
        jobs = ReportJobs()
        self.addCleanup(jobs.close)
        app = diagnostic_wsgi_app(None, auth, None, cfg, report_jobs=jobs)

        def request(**changes):
            env = {}
            setup_testing_defaults(env)
            env.update({"HTTP_HOST": authority, "wsgi.url_scheme": "https",
                        "REMOTE_ADDR": "127.0.0.1", "wsgi.input": BytesIO()})
            env.update(changes)
            result = []
            body = b"".join(app(env, lambda status, headers: result.append((status, dict(headers)))))
            return result[0], body

        self.assertEqual(request(REMOTE_ADDR="192.0.2.7", HTTP_X_FORWARDED_FOR="127.0.0.1")[0][0], "403 Forbidden")
        self.assertEqual(request(**{"wsgi.url_scheme": "http", "HTTP_X_FORWARDED_PROTO": "https"})[0][0], "403 Forbidden")
        self.assertEqual(request(HTTP_HOST="unapproved.invalid")[0][0], "403 Forbidden")
        (status, headers), _ = request(PATH_INFO="/")
        self.assertEqual(status, "200 OK")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(request(REQUEST_METHOD="POST", PATH_INFO="/auth/logout",
                                 HTTP_ORIGIN="https://unapproved.invalid")[0][0], "403 Forbidden")

    def test_waitress_does_not_execute_an_expired_queued_request(self):
        dispatcher = BoundedWSGIDispatcher(workers=1, queued=2)
        entered, release = threading.Event(), threading.Event()
        late = []
        def active():
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture worker was not released")
            return "drained"
        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(dispatcher.run, active, timeout=5)
            try:
                self.assertTrue(entered.wait(1))
                self.assertIsNone(dispatcher.run(lambda: late.append(True), timeout=0.01))
            finally:
                release.set()
            self.assertEqual(first.result(2), "drained")
            self.assertEqual(dispatcher.run(lambda: "ready", timeout=2), "ready")
            self.assertFalse(late)
        dispatcher.close()
        self.assertIsNone(dispatcher.run(lambda: "too late", timeout=1))

    def test_early_wait_timeout_abandons_a_request_without_running_its_callback(self):
        dispatcher = BoundedWSGIDispatcher(workers=1, queued=2)
        self.addCleanup(dispatcher.close)
        entered, release = threading.Event(), threading.Event()
        late = []

        def active():
            entered.set()
            return release.wait(5)

        def early_timeout_job(*args):
            job = _WSGIJob(*args)
            # Emulate Windows wait-clock rounding without a real sleep race.
            job.done.wait = lambda timeout: False
            return job

        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(dispatcher.run, active, timeout=5)
            try:
                self.assertTrue(entered.wait(2))
                with patch("awqm.http_bounds._WSGIJob", side_effect=early_timeout_job):
                    self.assertIsNone(dispatcher.run(lambda: late.append(True), timeout=3))
            finally:
                release.set()
            self.assertTrue(first.result(3))
            self.assertEqual(dispatcher.run(lambda: "ready", timeout=3), "ready")
            self.assertEqual(late, [])

    def test_wsgi_stream_close_releases_slot_before_first_iteration(self):
        cfg = SimpleNamespace(authority="127.0.0.1:8443", expires_at=time.time() + 60,
                              networks=(IPv4Network("127.0.0.1/32"),))
        auth = Auth({"op": "operator"}, lambda u, p: True)
        token = auth.login("op", "synthetic")
        jobs = ReportJobs()
        self.addCleanup(jobs.close)
        app = diagnostic_wsgi_app(
            SimpleNamespace(notification=lambda: {"revision":1, "available":True}), auth,
            None, cfg, report_jobs=jobs,
        )
        env = {}
        setup_testing_defaults(env)
        env.update({"HTTP_HOST": cfg.authority, "wsgi.url_scheme": "https",
                    "REMOTE_ADDR": "127.0.0.1", "PATH_INFO": "/api/events/updates",
                    "HTTP_COOKIE": "__Host-awqm_session=" + token})
        calls = []
        response = lambda status, headers: calls.append(status)
        stream = app(env, response)
        try:
            self.assertEqual(calls[-1], "200 OK")
            app(env, response)
            self.assertEqual(calls[-1], "503 Service Unavailable")
        finally:
            stream.close()
        again = app(env, response)
        try:
            self.assertEqual(calls[-1], "200 OK")
            self.assertEqual(next(again), b"retry: 3000\n\n")
        finally:
            again.close()

    def test_https_sse_signals_without_touching_session_and_shares_slots(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cert, key = certificate(root)
            store = Store(root / "data")
            self.addCleanup(store.close)
            clock = [1000]
            view = DiagnosticView(store, lambda: clock[0])
            auth = Auth({"op": "operator"}, lambda u, p: True,
                        clock=lambda: clock[0], idle=30, absolute=300)
            token = auth.login("op", "synthetic")
            initial = auth.session(token, touch=False)
            cfg = SimpleNamespace(authority="127.0.0.1:0", bind="127.0.0.1", port=0,
                                  networks=(IPv4Network("127.0.0.1/32"),), expires_at=time.time() + 60)
            stop = threading.Event()
            handler = handler_for(view, auth, AuditLog(root/"audit.db"), cfg, stop=stop)
            server = RestrictedTLS(cfg, handler, tls_context(cert, key))
            cfg.authority = f"127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            trust = ssl.create_default_context(cafile=str(cert))
            def connect(**headers):
                conn = HTTPSConnection("127.0.0.1", server.server_port, context=trust, timeout=5)
                conn.request("GET", "/api/events/updates", headers=headers)
                return conn, conn.getresponse()
            lines = None
            try:
                bad, response = connect()
                self.assertEqual(response.status, 401)
                bad.close()
                cookie = "__Host-awqm_session=" + token
                bad, response = connect(Cookie=cookie, Origin="https://unapproved.invalid")
                self.assertEqual(response.status, 403)
                bad.close()
                view.publish({}, available=False)
                lines, stream = connect(Cookie=cookie, **{"Sec-Fetch-Site": "same-origin"})
                self.assertEqual(stream.status, 200)
                self.assertEqual(stream.getheader("Content-Type"), "text/event-stream; charset=utf-8")
                self.assertEqual(stream.readline(), b"retry: 3000\n")
                self.assertEqual(stream.readline(), b"\n")
                self.assertEqual(json.loads(stream.readline()[6:]),
                                 {"type":"publication", "revision":1, "available":False})
                self.assertEqual(stream.readline(), b"\n")
                dup, response = connect(Cookie=cookie)
                self.assertEqual(response.status, 503)
                dup.close()
                view.publish({}, available=True)
                self.assertEqual(json.loads(stream.readline()[6:])["revision"], 2)
                self.assertEqual(auth.session(token, touch=False).touched, initial.touched)
                auth.logout(token, initial.csrf)
                self.assertEqual(stream.readline(), b"\n")
                self.assertEqual(stream.readline(), b"")
                stream.close()
            finally:
                if lines is not None:
                    lines.close()
                stop.set()
                server.shutdown()
                server.server_close()
                thread.join(5)
