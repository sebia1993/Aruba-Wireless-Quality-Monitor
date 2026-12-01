"""Bounded, session-owned asynchronous exports for the diagnostic web service."""

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from threading import Condition, Thread, current_thread
import time
from uuid import uuid4


Report = tuple[str, str, bytes]


class ReportQueueFull(RuntimeError):
    """Submission is unavailable while the queue is full or closing."""


class ReportNotReady(RuntimeError):
    """The requested export has no downloadable result."""


@dataclass
class _Job:
    owner: str
    expires: float
    render: Callable[[], Report] | None
    state: str = "queued"
    result: Report | None = None


class ReportJobs:
    def __init__(self, *, workers=2, max_jobs=24, per_owner=2, ttl=120,
                 max_result_bytes=4 * 1024**2, max_retained_bytes=16 * 1024**2,
                 clock=time.monotonic):
        limits = (workers, max_jobs, per_owner, max_result_bytes, max_retained_bytes)
        if any(type(value) is not int or value < 1 for value in limits):
            raise ValueError("positive report limits required")
        if workers > 4 or not isfinite(ttl) or ttl <= 0:
            raise ValueError("invalid report worker count or lifetime")
        self._workers = workers
        self._max_jobs = max_jobs
        self._per_owner = per_owner
        self._ttl = ttl
        self._max_result_bytes = max_result_bytes
        self._max_retained_bytes = max_retained_bytes
        self._clock = clock
        self._condition = Condition()
        self._threads = []
        self._jobs: dict[str, _Job] = {}
        self._closed = False

    def _expire(self, now):
        # An expired renderer keeps its worker and quota until it actually exits.
        for job_id, job in list(self._jobs.items()):
            if job.state != "running" and job.expires <= now:
                del self._jobs[job_id]

    def submit(self, owner: str, render: Callable[[], Report]) -> str:
        if not isinstance(owner, str) or not owner or not callable(render):
            raise ValueError("session and report renderer required")
        with self._condition:
            now = self._clock()
            self._expire(now)
            owned = sum(job.owner == owner for job in self._jobs.values())
            if self._closed or len(self._jobs) >= self._max_jobs or owned >= self._per_owner:
                raise ReportQueueFull()
            if len(self._threads) < self._workers:
                thread = Thread(target=self._worker, daemon=True, name="awqm-report")
                thread.start()
                self._threads.append(thread)
            job_id = uuid4().hex
            self._jobs[job_id] = _Job(owner, now + self._ttl, render)
            self._condition.notify()
            return job_id

    def _owned_job(self, owner, job_id):
        now = self._clock()
        self._expire(now)
        job = self._jobs.get(job_id)
        if job is None or job.owner != owner or job.expires <= now:
            raise KeyError("report unavailable")
        return job

    def status(self, owner: str, job_id: str) -> str:
        with self._condition:
            return self._owned_job(owner, job_id).state

    def take(self, owner: str, job_id: str) -> Report:
        with self._condition:
            job = self._owned_job(owner, job_id)
            if job.state == "failed":
                del self._jobs[job_id]
            if job.result is None:
                raise ReportNotReady()
            del self._jobs[job_id]
            return job.result

    def _worker(self):
        while True:
            with self._condition:
                while not self._closed:
                    now = self._clock()
                    self._expire(now)
                    queued = next(((key, job) for key, job in self._jobs.items()
                                   if job.state == "queued"), None)
                    if queued is not None:
                        job_id, job = queued
                        render = job.render
                        job.state, job.render = "running", None
                        break
                    expires = [job.expires for job in self._jobs.values() if job.state != "running"]
                    self._condition.wait(min(expires) - now if expires else None)
                else:
                    return
            self._render(job_id, render)
            # Idle workers should not retain a consumed body or renderer closure.
            del queued, job, render

    def _render(self, job_id, render):
        result = None
        try:
            mime, name, body = render()
            labels = (mime, name)
            if (isinstance(body, bytes) and len(body) <= self._max_result_bytes
                    and all(isinstance(label, str) and 0 < len(label) <= 255
                            and label.isprintable() for label in labels)):
                result = (mime, name, body)
        except Exception:
            pass  # Renderer errors may contain sensitive device or account fields.
        with self._condition:
            now = self._clock()
            self._expire(now)
            job = self._jobs.get(job_id)
            if job is None:
                return
            if job.expires <= now:
                del self._jobs[job_id]
            else:
                used = sum(len(entry.result[2]) for entry in self._jobs.values() if entry.result)
                if result is not None and used + len(result[2]) <= self._max_retained_bytes:
                    job.result, job.state = result, "ready"
                else:
                    job.state = "failed"
                job.expires = now + self._ttl
            self._condition.notify_all()

    def close(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._jobs.clear()
            self._condition.notify_all()
        deadline = time.monotonic() + 0.25
        for thread in self._threads:
            if thread is not current_thread():
                thread.join(max(0, deadline - time.monotonic()))
