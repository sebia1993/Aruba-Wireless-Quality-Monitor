"""Single-use AP client-table requests for the existing authenticated Desktop slot.

The request contains an opaque published AP token. Only the collecting slot can
resolve it to a CLI target. Neither the journal nor an export sees station rows.
"""
from dataclasses import dataclass, field
import sqlite3

from .ap_detail_receipts import ReadScope
from .cli_response import ParseContext, receive_reply
from .client import client_table
from .collector import DENIED, UNSUPPORTED
from .diagnostic import _detail_ready
from .field_validation import load_approvals
from .hang_roles import RoleHeld, confirmed_md_strict
from .jobs import TERMINAL
from .live_clients import load_client_approvals
from .manual_jobs import COMMAND, HEX, PRESETS, load_manual_policy
from .scheduler import Poll

POLL = Poll(COMMAND, 60, 10, 3, True)
ACTIVE = "show ap active details"
INVENTORY = "show ap database long"
RADIO = "show ap radio-summary"
RESERVATION = PRESETS["ap_diagnose"].reservation_seconds
DISPLAY_SECONDS = 60
ROW_LIMIT = 256


def _result(status, reason=None, scope=None):
    return dict(status=status, reason=reason, controller=scope.controller if scope else None,
                ap_name=scope.name if scope else None, requested_at=None, observed_at=None,
                expires_at=None, command_count=0, rows=[], truncated=False)


@dataclass(repr=False)
class _Request:
    owner: str
    valid: object
    token: str
    scope: ReadScope
    requested: int
    expires: int
    status: str = "pending"
    reason: str | None = "awaiting_round"
    sent: int = 0
    observed: int | None = None
    rows: tuple = field(default=(), repr=False)
    truncated: bool = False

    def response(self):
        return {**_result(self.status, self.reason, self.scope), "requested_at": self.requested,
                "expires_at": self.expires, "observed_at": self.observed, "command_count": self.sent,
                "rows": [dict(row) for row in self.rows], "truncated": self.truncated}

    def cancel(self, reason):
        self.status, self.reason = "cancelled", reason
        self.observed, self.rows, self.truncated = None, (), False


def _valid(callback):
    try:
        return callback() is True
    except Exception:
        return False


def _protection(worker):
    policy = worker.schedule.protection
    now = worker.clock()
    if policy.effective(now) != "normal" or policy.last_cpu is None or not 0 <= policy.last_cpu < 70:
        return "cpu_protection"
    if not policy.allowed(POLL, now):
        return "budget_deferred"
    return None


def _parse(reply):
    ev = reply.evidence
    if (ev.command_key != COMMAND or ev.source != "ssh" or ev.prompt_status != "matched"
            or ev.echo_status == "mismatch" or ev.sequence is None or len(reply.text) > 512_000):
        return "parse_error", (), False
    if DENIED.search(reply.text):
        return "permission_denied", (), False
    if UNSUPPORTED.search(reply.text):
        return "unsupported", (), False
    context = ParseContext.from_reply(reply)
    rows = client_table(reply.text, context=context)
    if context.diagnostics.batch_complete is not True or context.diagnostics.dropped_row_count:
        return "parse_error", (), False
    masked = tuple({"masked_mac":"**:**:**:**:" + row["client_mac"][-5:],
                    **{name: row.get(name) for name in ("health", "ack_snr", "tx_rate", "rx_rate", "phy")}}
                   for row in rows[:ROW_LIMIT])
    return None, masked, len(rows) > ROW_LIMIT


class ClientTables:
    """One volatile request per controller. State transitions use the diagnostics lock."""
    def __init__(self, diagnostics):
        self.host = diagnostics
        self.requests = {}
        self.last_sent = {}

    def clear(self, *, owner=None, controller=None):
        for slot, job in tuple(self.requests.items()):
            if (owner is None or owner == job.owner) and (controller is None or controller == slot):
                self.requests.pop(slot)
        if owner is None and controller is None:
            self.last_sent.clear()

    def prune(self):
        now = int(self.host._view.clock())
        for slot, job in tuple(self.requests.items()):
            if not job.requested <= now < job.expires or not _valid(job.valid):
                self.requests.pop(slot)

    def _select(self, token):
        h = self.host
        if h.core_only:
            return None, "core_only"
        if not h._runtime or h._error or not h._stop or h._stop.is_set():
            return None, "unavailable"
        focus = h.focus_host
        if not focus or not h._runtime.manual_enabled:
            return None, "approval_required"
        try:
            publication = focus._publication(token)
            if not publication:
                return None, "target_unverified"
            slot = publication[1][0]["controller"]
            if not h.focus_enabled(slot):
                return None, "paused"
            worker = h._runtime.engine.workers.get(slot)
            if not worker or not worker.session or worker.blocked:
                return None, "unavailable"
            if worker.maintenance_requested or worker.schedule.paused or worker.session.stopped.is_set():
                return None, "paused"
            identity = confirmed_md_strict(worker.session)
            if not identity or focus.proof(slot, identity[0]) != identity[1]:
                return None, "role_unverified"
            profiles = getattr(h._profiles, "__self__", None)
            if profiles and (profiles.device_role(identity[0]) != "wlc"
                             or identity[1] not in profiles.trusted_role_keys(slot, identity[0])):
                return None, "role_unverified"
            now = int(worker.wall())
            cfg = h._config
            radios = load_approvals(cfg, now)
            clients = load_client_approvals(cfg, radios, now)
            if (not worker.manual_detail or not load_manual_policy(cfg) or not worker.live_detail
                    or not radios.get(slot) or not clients.get(slot) or radios[slot] != worker.field_approval
                    or clients[slot] != worker.client_approval or not worker.session.confirmed_version):
                return None, "approval_required"
            selection = focus._selection(token)
            if not selection or selection.scope.controller != slot:
                return None, "target_unverified"
            scope = selection.scope
            radio = worker.latest[RADIO]
            version = worker.latest.get("show version")
            if (not version or version.status != "success" or worker.outcomes.get(version.command) is not version
                    or version.generation != worker.generation
                    or not radios[slot].permits(version.data, identity[1], radio.observed_at, now, version.observed_at)
                    or not clients[slot].permits(radios[slot].tag, radio.observed_at, now)):
                return None, "approval_required"
            target = next(a for a in worker.latest[INVENTORY].data if a["name"] == scope.name)
            if target.get("switch_ip") != identity[0] or radios[slot].ip != identity[0]:
                return None, "target_unverified"
            return scope, None
        except (OSError, TypeError, AttributeError, KeyError, ValueError, RuntimeError, StopIteration, sqlite3.Error):
            return None, "approval_required"

    def _readiness(self, worker, now):
        if COMMAND in worker.detail_disabled or COMMAND in worker.disabled:
            return "permission_denied"
        reason = _protection(worker)
        if reason:
            return reason
        last = self.last_sent.get(worker.controller)
        if last is not None and now < last + DISPLAY_SECONDS:
            return "busy"
        if self.host.focus_host._cycle.controller_active(worker.controller):
            return "busy"
        try:
            occupied = any(job.name == COMMAND and (job.status not in TERMINAL or
                           job.finished is not None and 0 <= now-job.finished < DISPLAY_SECONDS)
                           for job in worker.jobs.list(now))
        except (OSError, RuntimeError, sqlite3.Error):
            return "unavailable"
        if occupied:
            return "busy"
        return None

    def request(self, action, token, *, owner, valid):
        if (action not in ("status", "request", "cancel") or not isinstance(token, str)
                or not HEX.fullmatch(token) or not isinstance(owner, str) or not owner or len(owner) > 256):
            return _result("blocked", "target_unverified")
        if not _valid(valid):
            self.clear(owner=owner)
            return _result("blocked", "expired")
        now = int(self.host._view.clock())
        current = next((job for job in self.requests.values() if job.owner == owner and job.token == token), None)
        if current:
            if action == "cancel" or not _valid(current.valid):
                current.cancel("cancelled" if action == "cancel" else "expired")
                self.requests.pop(current.scope.controller, None)
                return current.response()
            if action == "request" and current.status == "cancelled" and not current.sent:
                self.requests.pop(current.scope.controller, None)
                current = None
            elif now < current.requested or now >= current.expires:
                current.cancel("expired")
                self.requests.pop(current.scope.controller, None)
                if action == "status":
                    return current.response()
                current = None
        if action == "cancel":
            return _result("cancelled", "cancelled")
        scope, reason = self._select(token)
        if current:
            if scope != current.scope:
                current.cancel(reason if reason and reason != "target_unverified" else "target_changed")
            return current.response()
        if reason:
            return _result("blocked", reason)
        worker = self.host._runtime.engine.workers[scope.controller]
        prior = self.requests.get(scope.controller)
        if prior and prior.status in ("pending", "running") and now < prior.expires and _valid(prior.valid):
            return _result("blocked", "busy", scope)
        if worker.lock.locked():
            return _result("blocked", "busy", scope)
        reason = self._readiness(worker, now)
        if reason or action == "status":
            return _result("blocked" if reason else "ready", reason, scope)
        job = _Request(owner, valid, token, scope, now, now + RESERVATION)
        self.requests[scope.controller] = job
        return job.response()

    def _current(self, worker, shell, job):
        now = int(worker.wall())
        if not _valid(job.valid) or not job.requested <= now < job.expires:
            return "expired"
        if worker.session is not shell or shell.stopped.is_set():
            return "paused"
        scope, reason = self._select(job.token)
        if scope != job.scope:
            return reason if reason and reason != "target_unverified" else "target_changed"
        return None

    def defer(self, slot, reason):
        job = self.requests.get(slot)
        if job and job.status == "pending":
            job.cancel(reason)

    def collect(self, worker, shell, readings, attempted):
        """Called only from LocalDiagnostics.accept on the owning slot, never a browser thread."""
        slot = worker.controller
        with self.host._lock:
            job = self.requests.get(slot)
            if not job or job.status != "pending":
                return False
            reason = self._current(worker, shell, job) or self._readiness(worker, int(worker.wall()))
            if reason:
                job.cancel(reason)
                return False
            attempted_commands = {row["command"] for row in attempted}
            if not {ACTIVE, INVENTORY}.issubset(attempted_commands):
                return False
            if (not _detail_ready(readings, attempted, job.scope.name)
                    or any(worker.latest[name].data is not readings[name] for name in (ACTIVE, INVENTORY))):
                job.cancel("target_changed")
                return False
            if not worker.lock.acquire(blocking=False):
                job.cancel("busy")
                return False
            job.status, job.reason = "running", None

        reason, rows, truncated, lost = None, (), False, False
        try:
            with self.host._lock:
                if self.requests.get(slot) is not job or job.status != "running":
                    return False
                reason = self._current(worker, shell, job) or self._readiness(worker, int(worker.wall()))
                if reason:
                    job.cancel(reason)
                    return False
                start = worker.clock()
                protection = worker.schedule.protection
                available = min(10 - protection.budget(start, 60, True),
                                150 - protection.budget(start, 300), shell.deadline - start, job.expires - worker.wall())
                if available < 1:
                    job.cancel("budget_deferred")
                    return False
                self.last_sent[slot] = int(worker.wall())
                job.sent = 1
            try:
                reply = receive_reply(shell, COMMAND, target=job.scope.name,
                                      timeout=available, idle_timeout=available)
            except RoleHeld:
                reason, job.sent = "role_unverified", 0
            except Exception as exc:
                structure = getattr(getattr(exc, "diagnostics", None), "structure", None) or {}
                reason = "timeout" if (isinstance(exc, TimeoutError) or
                                       structure.get("collection_status") == "timeout") else "transport_error"
                lost = True
            else:
                try:
                    reason, rows, truncated = _parse(reply)
                except (ValueError, TypeError, KeyError, RuntimeError):
                    reason = "parse_error"
                if worker.clock() - start > available:
                    reason, rows, truncated = "timeout", (), False
                if reason in ("permission_denied", "unsupported"):
                    worker.detail_disabled.add(COMMAND)
        finally:
            try:
                if job.sent:
                    protection.account(start, worker.clock(), True)
            finally:
                worker.lock.release()
        with self.host._lock:
            if self.requests.get(slot) is job and job.status == "running":
                revoked = self._current(worker, shell, job)
                if revoked:
                    job.cancel(revoked)
                else:
                    job.status, job.reason = ("failed" if reason else "success"), reason
                    job.observed = int(worker.wall())
                    job.expires = job.observed + DISPLAY_SECONDS
                    job.rows, job.truncated = rows, truncated
        return lost
