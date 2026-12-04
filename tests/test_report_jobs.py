from threading import Event, Thread
import time
import unittest

from awqm.report_jobs import ReportJobs, ReportNotReady, ReportQueueFull


REPORT = ("text/csv; charset=utf-8", "history.csv", b"count\r\n1\r\n")


class ReportJobsTests(unittest.TestCase):
    def queue(self, **options):
        queue = ReportJobs(**options)
        self.addCleanup(queue.close)
        return queue

    def wait_state(self, queue, owner, job, expected):
        deadline = time.monotonic() + 3
        while queue.status(owner, job) != expected:
            self.assertLess(time.monotonic(), deadline, expected)
            time.sleep(.005)

    def blocking(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def render():
            started.set()
            release.wait(4)
            return REPORT
        return render, started, release

    def test_render_unlocks_scheduler_enforces_quotas_and_isolates_sessions(self):
        queue = self.queue(workers=1, max_jobs=2, per_owner=1)
        render, started, release = self.blocking()
        first = queue.submit("session-a", render)
        self.assertTrue(started.wait(1))
        self.assertEqual(queue.status("session-a", first), "running")
        with self.assertRaises(ReportQueueFull):
            queue.submit("session-a", lambda: REPORT)
        second = queue.submit("session-b", lambda: REPORT)
        self.assertEqual(queue.status("session-b", second), "queued")
        with self.assertRaises(ReportQueueFull):
            queue.submit("session-c", lambda: REPORT)
        for method in (queue.status, queue.take):
            with self.assertRaises(KeyError):
                method("session-b", first)
        with self.assertRaises(ReportNotReady):
            queue.take("session-b", second)
        release.set()
        self.wait_state(queue, "session-b", second, "ready")
        self.assertEqual(queue.take("session-a", first), REPORT)
        with self.assertRaises(KeyError):
            queue.take("session-a", first)
        self.assertEqual(queue.take("session-b", second), REPORT)

    def test_failure_is_sanitized_and_does_not_stop_other_jobs(self):
        queue = self.queue(workers=1)

        def broken():
            raise OSError("private diagnostic detail")

        for render in (broken, lambda: ("text/csv", "bad\r\nname", b"a"),
                       lambda: ("text/csv", "name", object())):
            job = queue.submit("viewer", render)
            self.wait_state(queue, "viewer", job, "failed")
            with self.assertRaises(ReportNotReady) as detail:
                queue.take("viewer", job)
            self.assertNotIn("private", str(detail.exception))
        ok = queue.submit("viewer", lambda: REPORT)
        self.wait_state(queue, "viewer", ok, "ready")

    def test_oversized_results_and_global_byte_budget_fail_closed(self):
        queue = self.queue(workers=1, per_owner=5, max_result_bytes=4, max_retained_bytes=6)
        render = lambda: ("text/csv", "a", b"abcd")
        first = queue.submit("a", render)
        self.wait_state(queue, "a", first, "ready")
        second = queue.submit("a", render)
        self.wait_state(queue, "a", second, "failed")
        self.assertEqual(queue.take("a", first)[2], b"abcd")
        large = queue.submit("a", lambda: ("text/csv", "a", b"abcde"))
        self.wait_state(queue, "a", large, "failed")
        again = queue.submit("a", render)
        self.wait_state(queue, "a", again, "ready")

    def test_expiry_covers_queued_running_and_stored_results(self):
        clock = [100.]
        queue = self.queue(workers=1, ttl=10, per_owner=1, clock=lambda:clock[0])
        render, started, release = self.blocking()
        running = queue.submit("a", render)
        self.assertTrue(started.wait(1))
        called = Event()
        queued = queue.submit("b", lambda: called.set())
        clock[0] += 11
        for owner, job in (("a", running), ("b", queued)):
            with self.assertRaises(KeyError):
                queue.status(owner, job)
        with self.assertRaises(ReportQueueFull):
            queue.submit("a", lambda: REPORT)
        fresh = queue.submit("b", lambda: REPORT)
        release.set()
        self.wait_state(queue, "b", fresh, "ready")
        self.assertFalse(called.is_set())
        with self.assertRaises(KeyError):
            queue.take("a", running)
        clock[0] += 11
        with self.assertRaises(KeyError):
            queue.take("b", fresh)

    def test_slow_export_renews_download_lifetime_and_releases_budget_at_boundary(self):
        clock = [100.]
        body = ("text/csv", "history.csv", b"1234")
        queue = self.queue(workers=1, ttl=10, max_result_bytes=4,
                           max_retained_bytes=4, clock=lambda: clock[0])
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def render():
            started.set()
            if not release.wait(3):
                raise RuntimeError("fixture release timed out")
            return body

        slow = queue.submit("a", render)
        self.assertTrue(started.wait(1))
        clock[0] = 109.
        release.set()
        self.wait_state(queue, "a", slow, "ready")
        # A report finished close to the work deadline must still be available
        # for a full download window; the occupied bytes count until expiry.
        clock[0] = 118.5
        self.assertEqual(queue.status("a", slow), "ready")
        blocked = queue.submit("b", lambda: body)
        self.wait_state(queue, "b", blocked, "failed")
        with self.assertRaises(ReportNotReady):
            queue.take("b", blocked)

        clock[0] = 119.
        # No explicit take or status on the expired report is needed to free
        # space for a new export.
        fresh = queue.submit("b", lambda: body)
        self.wait_state(queue, "b", fresh, "ready")
        self.assertEqual(queue.take("b", fresh), body)
        with self.assertRaises(KeyError):
            queue.take("a", slow)

    def test_only_one_reader_can_take_and_worker_close_is_bounded(self):
        queue = self.queue(workers=1)
        job = queue.submit("a", lambda: REPORT)
        self.wait_state(queue, "a", job, "ready")
        taken = []
        def download():
            try:
                taken.append(queue.take("a", job))
            except KeyError:
                pass
        readers = [Thread(target=download) for _ in range(8)]
        for thread in readers:
            thread.start()
        for thread in readers:
            thread.join(1)
        self.assertEqual(taken, [REPORT])
        render, started, release = self.blocking()
        running = queue.submit("a", render)
        self.assertTrue(started.wait(1))
        queued = queue.submit("b", lambda: self.fail("closed work ran"))
        start = time.monotonic()
        queue.close()
        self.assertLess(time.monotonic()-start, 1)
        with self.assertRaises(ReportQueueFull):
            queue.submit("a", lambda: REPORT)
        for owner, job_id in (("a", running), ("b", queued)):
            with self.assertRaises(KeyError):
                queue.status(owner, job_id)
        release.set()
        queue.close()


if __name__ == "__main__":
    unittest.main()
