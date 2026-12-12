from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import socket
import unittest

from awqm.engine import Engine
from awqm.service_collection_watch import ServiceCollectionWatch
from awqm.ssh_shell import ShellSession
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_worker import Clock, Session


class StalledShell(ShellSession):
    def __init__(self):
        self.alive = True
        self.fd = 7
        self.entered = Event()
        self.finish_read = Event()
        self.transport_closed = Event()
        socket = SimpleNamespace(fileno=lambda: self.fd)
        transport = SimpleNamespace(sock=socket, is_active=lambda: self.alive, is_alive=lambda: self.alive)
        super().__init__(SimpleNamespace(client=SimpleNamespace(get_transport=lambda: transport)))

    def open(self):
        pass

    def run_response(self, name, **options):
        self.entered.set()
        if not self.finish_read.wait(5):
            raise AssertionError("fixture did not release its worker")
        raise TimeoutError("fixture timed out")

    def close(self):
        self.transport_closed.set()


class ServiceRecoveryTests(unittest.TestCase):
    def test_startup_stalls_signal_exact_sockets_and_preserve_peer_progress(self):
        class OpeningShell(StalledShell):
            def __init__(self):
                super().__init__()
                self.shutdowns = []
                self.cooperative = False
                self.transport.client.get_transport().sock.shutdown = self.shutdown

            def shutdown(self, how):
                self.shutdowns.append(how)
                if self.cooperative:
                    self.finish_read.set()

            def open(self):
                self.entered.set()
                if not self.finish_read.wait(10):
                    raise AssertionError("fixture did not release shell open")
                raise TimeoutError("synthetic stalled startup")

        shells = [OpeningShell() for _ in range(4)]
        clock = Clock()
        peers = [ControllerWorker(f"C{n}", lambda shell=shell:shell, clock.now, clock.now)
                 for n, shell in enumerate(shells)]
        healthy = Session({"show cpuload":"user 10%, system 10%, idle 80%"})
        peers.append(ControllerWorker("healthy", lambda:healthy, clock.now, clock.now))
        with TemporaryDirectory() as root:
            engine = Engine(peers, Store(root, mode="diagnostic"), clock=clock.now, wall=clock.now)
            try:
                engine.pulse()
                for shell in shells:
                    self.assertTrue(shell.entered.wait(2))
                first = dict(engine.inflight)
                self.assertFalse(first["healthy"].running())
                clock.t = 3600
                shells[-1].cooperative = True
                engine.pulse()
                for index, shell in enumerate(shells):
                    self.assertTrue(shell._cancel.is_set())
                    self.assertEqual(shell.shutdowns, [socket.SHUT_RDWR])
                    self.assertEqual(engine.last_result["collection_recovery"][f"C{index}"]["events"][-1]["state"],
                                     "shell_open_cancel_requested")
                first["healthy"].result(2)
                self.assertEqual(healthy.calls, ["show cpuload"])
                clock.t += 120
                engine.pulse()
                for index in range(3):
                    self.assertIs(engine.inflight[f"C{index}"], first[f"C{index}"])
                self.assertNotIn("C3", engine.inflight)
                self.assertTrue(shells[-1].transport_closed.is_set())
            finally:
                for shell in shells:
                    shell.finish_read.set()
                engine.close()

    def test_opaque_connect_reports_without_interrupting_authentication(self):
        entered, release = Event(), Event()
        sessions = []
        def connect():
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture did not release authentication")
            sessions.append(Session({"show cpuload":"user 10%, system 10%, idle 80%"}))
            return sessions[-1]
        clock = Clock()
        worker = ControllerWorker("C", connect, clock.now, clock.now)
        with TemporaryDirectory() as root:
            engine = Engine([worker], Store(root, mode="diagnostic"), clock=clock.now, wall=clock.now)
            try:
                engine.pulse()
                active = engine.inflight["C"]
                self.assertTrue(entered.wait(2))
                clock.t = 3600
                for _ in range(3):
                    engine.pulse()
                status = engine.last_result["collection_recovery"]["C"]
                self.assertEqual([row["state"] for row in status["events"]], ["connect_stalled"])
                self.assertEqual(status["attempts"], 0)
                self.assertIs(active, engine.inflight["C"])
                release.set()
                active.result(2)
                self.assertEqual(len(sessions), 1)
                self.assertEqual(sessions[0].calls, ["show cpuload"])
                self.assertEqual(worker.service_collection_watch.status()["events"][-1]["state"], "connect_returned")
            finally:
                release.set()
                engine.close()

    def test_stable_budget_requires_three_spaced_radio_cycles_with_fresh_cpu(self):
        clock = Clock()
        watch = ServiceCollectionWatch(clock.now, clock.now)
        watch.attempts = 2
        for moment in (0, 5, 10, 60, 119):
            clock.t = moment
            watch.cycle("show cpuload", "success", 30)
            watch.cycle("show ap radio-summary", "success", 60)
        self.assertEqual(watch.attempts, 2)
        clock.t = 120
        watch.cycle("show ap radio-summary", "success", 60)
        self.assertEqual(watch.attempts, 2)
        watch.cycle("show cpuload", "success", 30)
        watch.cycle("show ap radio-summary", "success", 60)
        self.assertEqual(watch.attempts, 0)
        self.assertEqual(watch.status()["events"][-1]["state"], "stable_cycles")

    def test_only_stale_controller_resumes_after_future_transport_socket_and_writer(self):
        clock = Clock()
        shell = StalledShell()
        sessions = []
        def connect():
            session = shell if not sessions else Session({"show cpuload":"user 10%, system 10%, idle 80%"})
            sessions.append(session)
            return session
        peer = Session({"show cpuload":"user 10%, system 10%, idle 80%"})
        worker = ControllerWorker("A", connect, clock.now, clock.now)
        other = ControllerWorker("B", lambda:peer, clock.now, clock.now)
        with TemporaryDirectory() as root:
            engine = Engine([worker, other], Store(root, mode="diagnostic"), clock=clock.now, wall=clock.now)
            try:
                engine.pulse()
                first = engine.inflight["A"]
                self.assertTrue(shell.entered.wait(2))
                engine.inflight["B"].result(2)
                clock.t = 89
                engine.pulse()
                self.assertFalse(shell._cancel.is_set())
                clock.t = 90
                engine.pulse()
                self.assertTrue(shell._cancel.is_set())
                self.assertIs(first, engine.inflight["A"])
                self.assertTrue(peer.calls)
                shell.finish_read.set()
                first.result(2)
                self.assertTrue(shell.transport_closed.is_set())
                clock.t = 120
                engine.pulse()
                self.assertNotIn("A", engine.inflight)
                self.assertEqual(len(sessions), 1)
                shell.alive = False
                engine.pulse()
                self.assertNotIn("A", engine.inflight)
                shell.fd = -1
                engine.selected_pending["A"] = object()
                engine.pulse()
                self.assertNotIn("A", engine.inflight)
                engine.selected_pending.clear()
                engine.pulse()
                engine.inflight["A"].result(2)
                self.assertEqual(len(sessions), 2)
                self.assertEqual(sessions[-1].calls, ["show cpuload"])
                states = engine.last_result["collection_recovery"]["A"]
                self.assertEqual(states["attempts"], 1)
                self.assertEqual([row["state"] for row in states["events"]], ["cancel_requested","resources_released"])
            finally:
                shell.finish_read.set()
                engine.close()

    def test_blocked_work_is_untouched_and_three_attempts_limit_recovery(self):
        clock = Clock()
        watch = ServiceCollectionWatch(clock.now, clock.now)
        worker = SimpleNamespace(session=None)
        for delay in watch.delays:
            session = StalledShell()
            with self.assertRaises(TimeoutError), watch.command(session, 1, 1):
                clock.t += 3
                self.assertFalse(watch.hold(worker, inflight=True, committed=True, eligible=False))
                self.assertFalse(session._cancel.is_set())
                self.assertTrue(watch.hold(worker, inflight=True, committed=True, eligible=True))
            session.alive, session.fd = False, -1
            self.assertTrue(watch.hold(worker, inflight=False, committed=True, eligible=True))
            clock.t += delay
            self.assertFalse(watch.hold(worker, inflight=False, committed=True, eligible=True))
        session = StalledShell()
        with self.assertRaises(TimeoutError), watch.command(session, 1, 1):
            clock.t += 3
            self.assertTrue(watch.hold(worker, inflight=True, committed=True, eligible=True))
        self.assertTrue(session._cancel.is_set())
        self.assertEqual(watch.status()["events"][-1]["state"], "retry_limit")
