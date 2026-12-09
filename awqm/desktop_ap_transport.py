"""One bounded AP focus read on the desktop slot's existing SSH channel."""

from collections.abc import Callable
from math import isfinite

from .aos8 import associations
from .ap_detail_cycle import Packet
from .ap_detail_receipts import ReadScope
from .desktop_ap_receipts import ClientSnapshot
from .cli_response import ParseContext, receive_reply
from .client import bss_table, client_table
from .collector import DENIED, UNSUPPORTED, command
from .field_validation import version_identity
from .scheduler import Poll

_VERSION = "show version"
_ASSOC = "show ap association"
_BSS = "show ap bss-table"
_RADIO = "show ap radio-summary"
_DETAIL = "show ap debug client-table"


def _complete(worker, name, now, max_age):
    """Only reuse a complete typed table, never a preview or a projected count."""
    reading = worker.latest.get(name)
    if (reading is None or worker.outcomes.get(name) is not reading or reading.status != "success"
            or reading.generation != worker.generation or not 0 <= now - reading.observed_at <= max_age
            or not isinstance(reading.data, list)):
        return None
    diag = reading.diagnostics or {}
    stage = (diag.get("structure") or {}).get("stage2") or {}
    if (diag.get("source_kind") != "ssh" or diag.get("prompt_status") != "matched"
            or diag.get("echo_status") == "mismatch" or diag.get("command_key") != name
            or stage.get("batch_complete") is not True or stage.get("dropped_row_count") != 0
            or stage.get("parsed_record_count") != len(reading.data)):
        return None
    return reading


def read_focus(worker, shell, scope: ReadScope, *, valid: Callable[[], bool], deadline: float,
               mapper, direction: str | None, radio_ids: dict[tuple[str, int], str],
               probe_version: bool = False) -> Packet:
    """The slot serializes I/O. The caller rechecks designation, binding and grants via valid."""
    command(_DETAIL, scope.name)  # Validate the eventual target before any supporting reads.
    if worker.controller != scope.controller or not isfinite(deadline):
        raise ValueError("invalid AP focus scope")
    generation = worker.generation
    protection = worker.schedule.protection
    previous_sequence = 0

    def check():
        if (not valid() or shell is None or worker.session is not shell or worker.generation != generation
                or shell.stopped.is_set() or not worker.live_detail or worker.blocked
                or worker.maintenance_requested or worker.schedule.paused or _DETAIL in worker.detail_disabled):
            raise PermissionError("AP focus unavailable")
        now = worker.clock()
        if now >= deadline:
            raise TimeoutError("AP focus deadline elapsed")
        if protection.effective(now) != "normal" or not 0 <= protection.last_cpu < 70:
            raise PermissionError("AP focus CPU protection")
        return now

    def read(name, parse, target=None):
        nonlocal previous_sequence
        start = check()
        poll = Poll(name, 60, 10, 3, True)
        available = min(deadline - start, 10 - protection.budget(start, 60, True),
                        150 - protection.budget(start, 300))
        if available < 1:
            raise TimeoutError("AP focus budget exhausted")
        if (name in worker.disabled or name in worker.detail_disabled or not protection.allowed(poll, start)
                or getattr(worker.outcomes.get(name), "status", None) in ("permission_denied", "unsupported")):
            raise PermissionError("AP focus dispatch withheld")
        try:
            reply = receive_reply(shell, name, target=target, timeout=available, idle_timeout=available)
        except Exception:
            # Only the slot owner may discard or reconnect the real session.
            raise ConnectionError("AP focus transport failed") from None
        finally:
            protection.account(start, worker.clock(), True)
        at = int(worker.wall())
        if check() - start > available:
            raise TimeoutError("AP focus budget elapsed")
        ev = reply.evidence
        if (ev.source != "ssh" or ev.command_key != name or ev.prompt_status != "matched"
                or ev.echo_status == "mismatch" or ev.sequence is None or ev.sequence <= previous_sequence
                or (name == _DETAIL and len(reply.text) > 512_000)):
            raise ValueError("unconfirmed AP focus reply")
        previous_sequence = ev.sequence
        if DENIED.search(reply.text) or UNSUPPORTED.search(reply.text):
            worker.detail_disabled.add(name)
            raise PermissionError("AP focus command unavailable")
        if name == _VERSION:
            # Never save the CLI response or imply that metrics have been attested.
            version_identity(reply.text)
            return at
        ctx = ParseContext.from_reply(reply)
        rows = parse(reply.text, context=ctx)
        if ctx.diagnostics.batch_complete is not True or ctx.diagnostics.dropped_row_count:
            raise ValueError("incomplete AP focus table")
        if name == _DETAIL:
            return ClientSnapshot(scope, at, ev.sequence, tuple(rows))
        return rows, at

    def table(name, parse, max_age):
        current = _complete(worker, name, int(worker.wall()), max_age)
        return (current.data, current.observed_at) if current is not None else read(name, parse)

    check()
    radio = _complete(worker, _RADIO, int(worker.wall()), 90)
    if radio is None:
        raise PermissionError("AP focus radio unavailable")
    if probe_version:
        # Reuse the current slot's AOS 8 poll, never a different connection
        # or a success superseded by a failed/denied version check.
        checked = shell.focus_version_at
        version = worker.outcomes.get(_VERSION)
        if version is not None and version.generation == generation:
            if version.status != "success":
                raise PermissionError("AOS version unavailable")
            if shell.confirmed_version:
                checked = max(checked or 0, version.observed_at)
        if checked is None or not 0 <= int(worker.wall()) - checked < 600:
            shell.focus_version_at = read(_VERSION, None)
    stations, identity_at = table(_ASSOC, associations, 10)
    bsses, bss_at = table(_BSS, bss_table, 60)
    receipt = read(_DETAIL, client_table, scope.name)
    check()
    if not 0 <= receipt.received_at - bss_at <= 60 or not 0 <= receipt.received_at - radio.observed_at <= 90:
        raise ValueError("stale AP focus evidence")
    packet = mapper.packet(scope, receipt, associations=stations, bsses=bsses, radios=radio.data,
                           identity_at=identity_at, direction=direction, radio_ids=radio_ids)
    check()
    return packet
