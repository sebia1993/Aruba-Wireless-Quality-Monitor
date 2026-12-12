"""Per-management-endpoint role admission for the opt-in AP hang pilot."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import wraps
import ipaddress
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from .field_validation import fingerprint
from .service_config import safe_path

PENDING = "ROLE_PENDING"
MD = "MD_CONFIRMED"
MM = "MM_EXCLUDED"
UNKNOWN = "ROLE_UNKNOWN"
UNTRUSTED = "HOSTKEY_UNTRUSTED"
REASONS = frozenset(("verified", "mapping_unavailable", "unmapped", "truncated", "permission_denied",
                     "unsupported", "conflict", "transport_error", "incomplete", "parse_error", "build_unverified"))


class RoleHeld(RuntimeError):
    def __init__(self, role, reason):
        super().__init__(reason)
        self.role = role
        self.reason = reason


@dataclass(frozen=True)
class _Ticket:
    slot: str
    ip: str
    keys: tuple
    epoch: str


class _AdmittedSession:
    """All command paths recheck revocation, including deferred detail requests."""
    def __init__(self, shell, gate, ticket, key):
        self._shell = shell
        self._admission = (gate, ticket, key)
        self._receipt = (ticket.ip,ticket.epoch,key,object())
        gate.active[ticket.slot] = self._receipt

    def close(self):
        gate,ticket,_ = self._admission
        with gate.lock:
            if gate.active.get(ticket.slot) == self._receipt:
                gate.active.pop(ticket.slot, None)
        return self._shell.close()

    @property
    def __class__(self):
        # Preserve the engine's real-SSH vs legacy-fixture provenance check.
        return self._shell.__class__

    def __getattr__(self, name):
        operation = getattr(self._shell, name)
        if name not in ("run", "run_response"):
            return operation
        @wraps(operation)
        def guarded(*args, **kwargs):
            if not confirmed_md(self):
                raise RoleHeld(UNKNOWN, "approval_revoked")
            return operation(*args, **kwargs)
        return guarded


def confirmed_md(session):
    """Return the active, authenticated (management IP, fingerprint), including a borrowed desktop shell."""
    if not isinstance(session, _AdmittedSession):
        session = getattr(session, "source", None)
    if not isinstance(session, _AdmittedSession):
        return None
    gate, ticket, key = session._admission
    with gate.lock:
        if gate.active.get(ticket.slot) == session._receipt:
            return ticket.ip, key
    return None


class RoleGate:
    """Persist sanitized decisions; the probe is supplied only for field-attested grammars.

    An unattended restart never repeats a denied or interrupted probe. The caller
    owns the connection/collection lease. No stored password or device CLI text
    is accepted by the journal.
    """
    def __init__(self, path, *, trusted_keys, probe=None, clock=time.time):
        self.path = Path(path)
        self.trusted_keys = trusted_keys
        self.probe = probe
        self.clock = clock
        self.lock = threading.RLock()
        self.active = {}
        self.storage_held = set()

    def _db(self):
        path = safe_path(self.path.parent, self.path.name)
        connection = sqlite3.connect(path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("""CREATE TABLE IF NOT EXISTS controller_role (
                slot TEXT PRIMARY KEY, ip TEXT NOT NULL, key TEXT NOT NULL, epoch TEXT NOT NULL,
                role TEXT NOT NULL, reason TEXT NOT NULL, checked_at INTEGER)""")
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def _transaction(self, slot):
        # Caller owns the role lock. Never retry a possibly committed probe
        # after a journal failure, and keep unrelated active receipts valid.
        try:
            with closing(self._db()) as db, db:
                yield db
        except (OSError, ValueError, sqlite3.Error):
            self.active.pop(slot,None)
            self.storage_held.add(slot)
            raise RoleHeld(UNKNOWN,"role_store_unavailable") from None

    @staticmethod
    def _row(db, slot):
        return db.execute("SELECT * FROM controller_role WHERE slot=?", (slot,)).fetchone()

    def _reset(self, db, slot, ip):
        self.active.pop(slot, None)
        db.execute("""INSERT OR REPLACE INTO controller_role VALUES (?, ?, '', ?, ?, 'awaiting_role', NULL)""",
                   (slot, ip, secrets.token_hex(16), PENDING))

    def status(self, slot, ip):
        ip = str(ipaddress.ip_address(ip))
        with self.lock:
            try:
                if slot in self.storage_held:
                    return dict(role=UNKNOWN, reason="role_store_unavailable", checked_at=None)
                if not self.trusted_keys(slot, ip):
                    return dict(role=UNTRUSTED, reason="trust_required", checked_at=None)
                if self.path.exists():
                    with closing(self._db()) as db:
                        row = self._row(db, slot)
                    if row is not None and row["ip"] == ip:
                        if row["key"] and row["key"] not in self.trusted_keys(slot, ip):
                            return dict(role=UNTRUSTED, reason="key_changed", checked_at=None)
                        return {k: row[k] for k in ("role", "reason", "checked_at")}
                return dict(role=PENDING, reason="awaiting_role", checked_at=None)
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                return dict(role=UNKNOWN, reason="role_store_unavailable", checked_at=None)

    def invalidate(self, slot, ip):
        with self.lock:
            self.active.pop(slot, None)
            with self._transaction(slot) as db:
                self._reset(db, slot, str(ipaddress.ip_address(ip)))
            self.storage_held.discard(slot)

    def reject_key(self, slot, ip, epoch=None):
        with self.lock:
            with self._transaction(slot) as db:
                row = self._row(db, slot)
                if row and (row["ip"] != ip or epoch is not None and row["epoch"] != epoch):
                    return
                self._reset(db, slot, ip)
                db.execute("UPDATE controller_role SET role=?,reason='key_changed' WHERE slot=?", (UNTRUSTED,slot))

    def prepare(self, slot, ip):
        ip = str(ipaddress.ip_address(ip))
        with self.lock:
            if slot in self.storage_held:
                raise RoleHeld(UNKNOWN,"role_store_unavailable")
        try:
            keys = tuple(self.trusted_keys(slot, ip))
        except (ValueError, RuntimeError, OSError):
            keys = ()
        if not keys:
            with self.lock:
                previous = self.active.get(slot)
                if previous and previous[0] == ip:
                    self.active.pop(slot,None)
            raise RoleHeld(UNTRUSTED, "trust_required")
        with self.lock, self._transaction(slot) as db:
            row = self._row(db, slot)
            if row is None or row["ip"] != ip:
                self._reset(db, slot, ip)
                row = self._row(db, slot)
            if row["key"] and row["key"] not in keys:
                self.active.pop(slot, None)
                raise RoleHeld(UNTRUSTED, "key_changed")
            if row["role"] not in (PENDING, MD):
                raise RoleHeld(row["role"], row["reason"])
            scoped = (self.probe is not None and
                      (not hasattr(self.probe, "matches") or self.probe.matches(ip, keys)))
            if not scoped:
                self.active.pop(slot, None)
                db.execute("UPDATE controller_role SET role=?,reason='mapping_unavailable',checked_at=? WHERE slot=?",
                           (UNKNOWN, int(self.clock()), slot))
                db.commit()
                raise RoleHeld(UNKNOWN, "mapping_unavailable")
            return _Ticket(slot, ip, (row["key"],) if row["key"] else keys, row["epoch"])

    def admit(self, shell, ticket):
        key = getattr(shell, "host_key_fingerprint", None) or fingerprint(shell)
        if key not in ticket.keys:
            self.reject_key(ticket.slot, ticket.ip, ticket.epoch)
            raise RoleHeld(UNTRUSTED, "key_changed")
        with self.lock, self._transaction(ticket.slot) as db:
            row = self._row(db, ticket.slot)
            if not row or row["epoch"] != ticket.epoch:
                raise RoleHeld(UNKNOWN, "approval_revoked")
            # Reuse a prior role only if this new authenticated session still
            # matches the locally attested firmware, account and CLI context.
            if self.probe is None or (hasattr(self.probe,"confirms_context") and
                                      not self.probe.confirms_context(shell,ticket.ip,key)):
                self.active.pop(ticket.slot,None)
                db.execute("UPDATE controller_role SET role=?,reason='context_unverified' WHERE slot=?",
                           (UNKNOWN,ticket.slot))
                db.commit()
                raise RoleHeld(UNKNOWN,"context_unverified")
            if row["role"] == MD and row["key"] == key:
                if hasattr(self.probe, "can_reuse_context") and not self.probe.can_reuse_context(shell,ticket.ip,key):
                    self.active.pop(ticket.slot,None)
                    db.execute("UPDATE controller_role SET role=?,reason='build_unverified' WHERE slot=?", (UNKNOWN,ticket.slot))
                    db.commit()
                    raise RoleHeld(UNKNOWN,"build_unverified")
                return _AdmittedSession(shell,self,ticket,key)
            if row["role"] != PENDING:
                raise RoleHeld(row["role"], row["reason"])
            # Persist a hold before issuing the sole role request. A crash cannot
            # turn this into an automatic retry or reuse the previous approval.
            db.execute("UPDATE controller_role SET role=?,key=?,reason='probe_interrupted' WHERE slot=?",
                       (UNKNOWN,key,ticket.slot))
        try:
            role, reason = self.probe(shell, ticket.ip)
            if role not in (MD, MM, UNKNOWN) or reason not in REASONS:
                role, reason = UNKNOWN, "unmapped"
        except Exception:
            role, reason = UNKNOWN, "transport_error"
        with self.lock, self._transaction(ticket.slot) as db:
            row = self._row(db,ticket.slot)
            if (row is None or row["epoch"] != ticket.epoch or key not in self.trusted_keys(ticket.slot,ticket.ip)):
                raise RoleHeld(UNKNOWN,"approval_revoked")
            db.execute("UPDATE controller_role SET role=?,reason=?,checked_at=? WHERE slot=?",
                       (role,reason,int(self.clock()),ticket.slot))
            db.commit()
            if role != MD:
                raise RoleHeld(role,reason)
            return _AdmittedSession(shell,self,ticket,key)
