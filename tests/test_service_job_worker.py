"""Service worker admission and bounded shutdown use only local synthetic processes."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from awqm.winservice import ServiceWorkerJob, run_job_worker


class FakeContext:
    def __init__(self, log, *, linger=False):
        self.log, self.linger = log, linger

    def Event(self):
        return Event()

    def Process(self, *, target, args, name):
        gate, stop, ready = args[1:]
        ctx = self
        class Process:
            pid = 123
            exitcode = None
            def start(self):
                ctx.log.append(("start", gate.is_set()))
            def is_alive(self):
                return self.exitcode is None
            def join(self, timeout):
                if gate.is_set() and not stop.is_set():
                    ready.set()
                if stop.is_set() and not ctx.linger:
                    self.exitcode = 0
            def terminate(self):
                ctx.log.append(("terminate-spawned-only", self.pid))
                self.exitcode = -1
            def close(self):
                ctx.log.append(("worker-closed", self.pid))
        self.worker = Process()
        self.gate = gate
        return self.worker


class ServiceJobWorkerTests(unittest.TestCase):
    def test_job_uses_a_fresh_unicode_name_for_the_windows_binding(self):
        job_api = Mock(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000)
        job_api.QueryInformationJobObject.side_effect = lambda *args: {
            "BasicLimitInformation": {"LimitFlags": 0}
        }
        def create(security, name):
            if not isinstance(name, str):
                raise TypeError("None is not a valid string in this context")
            return Mock()
        job_api.CreateJobObject.side_effect = create
        with patch.dict(sys.modules, {"win32job": job_api}):
            first, second = ServiceWorkerJob(), ServiceWorkerJob()
            first.close()
            second.close()
        names = [call.args[1] for call in job_api.CreateJobObject.call_args_list]
        self.assertEqual(len(set(names)), 2)
        for name in names:
            self.assertRegex(name, r"^Local\\AWQM-service-[0-9a-f]{32}$")

    def test_worker_starts_collection_only_after_job_assignment(self):
        log = []
        context = FakeContext(log)
        stop = Event()
        job = SimpleNamespace(attach=lambda pid: log.append(("job-attached", pid, context.gate.is_set())),
                              close=lambda: log.append(("job-closed",)))
        def ready():
            log.append(("sgc-ready", context.gate.is_set()))
            stop.set()
        run_job_worker(Path("synthetic"), stop, ready, context=context, job_factory=lambda: job)
        self.assertEqual(log, [("start", False), ("job-attached", 123, False),
                               ("sgc-ready", True), ("job-closed",), ("worker-closed", 123)])

    def test_restarts_only_after_job_reap_and_waits_5_15_30_before_exhaustion(self):
        log = []
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda delay: log.append(("wait", delay)) or False
        class CrashingContext(FakeContext):
            def Process(self, **kwargs):
                worker = super().Process(**kwargs)
                original = worker.join
                calls = [0]
                def join(timeout):
                    calls[0] += 1
                    original(timeout)
                    if calls[0] >= 2:
                        worker.exitcode = 1
                worker.join = join
                return worker
        context = CrashingContext(log)
        job = lambda: SimpleNamespace(attach=lambda pid: log.append(("attach", pid)),
                                      close=lambda: log.append(("job-closed",)))
        ready = Mock()
        with self.assertRaisesRegex(RuntimeError, "recovery exhausted"):
            run_job_worker(Path("synthetic"), stop, ready, context=context, job_factory=job)
        starts = [i for i, e in enumerate(log) if e[0] == "start"]
        self.assertEqual(len(starts), 4)
        self.assertEqual([e[1] for e in log if e[0] == "wait"], [5, 15, 30])
        ready.assert_called_once()
        for index in starts[1:]:
            self.assertEqual(log[index-3][0], "job-closed")
            self.assertEqual(log[index-2][0], "worker-closed")
            self.assertEqual(log[index-1][0], "wait")

    def test_assignment_failure_never_opens_the_collection_gate(self):
        log = []
        context = FakeContext(log)
        def forbidden(pid):
            raise OSError("fixture assignment denied")
        job = SimpleNamespace(attach=forbidden, close=lambda: log.append(("job-closed",)))
        with self.assertRaises(OSError):
            run_job_worker(Path("synthetic"), Event(), self.fail, context=context, job_factory=lambda: job)
        self.assertFalse(context.gate.is_set())
        self.assertEqual(log, [("start", False), ("job-closed",),
                               ("terminate-spawned-only", 123), ("worker-closed", 123)])

    def test_timed_out_child_is_terminated_by_the_job_before_extra_cleanup(self):
        log = []
        context = FakeContext(log, linger=True)
        stop = Event()
        def kill_on_last_handle_close():
            log.append(("job-kill",))
            context.worker.exitcode = -1
        job = SimpleNamespace(attach=lambda pid: None, close=kill_on_last_handle_close)
        with self.assertRaisesRegex(RuntimeError, "worker stop deadline"):
            run_job_worker(Path("synthetic"), stop, stop.set, context=context,
                           job_factory=lambda: job, stop_timeout=0)
        self.assertEqual(log, [("start", False), ("job-kill",), ("worker-closed", 123)])



@unittest.skipUnless(sys.platform == "win32", "native Windows Job Object required")
class NativeServiceJobWorkerTests(unittest.TestCase):
    def test_close_terminates_the_assigned_child(self):
        job = ServiceWorkerJob()
        try:
            with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30); raise SystemExit(73)"]) as child:
                try:
                    job.attach(child.pid)
                    self.assertIsNone(child.poll())
                    job.close()
                    child.wait(timeout=7)
                    # Windows can report 0 after kill-on-close. The bound and
                    # distinct normal exit code prove it did not finish itself.
                    self.assertNotEqual(child.returncode, 73)
                finally:
                    if child.poll() is None:
                        child.terminate()
                        child.wait(timeout=7)
        finally:
            job.close()
