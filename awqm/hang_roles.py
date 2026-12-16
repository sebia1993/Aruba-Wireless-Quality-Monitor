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
from .cli_command_keys import MM_COMMANDS, MM_QUERY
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
    passive_only: bool = False
    resource_only: bool = False


class _AdmittedSession:
    """All command paths recheck revocation, including deferred detail requests."""
    def __init__(self, shell, gate, ticket, key, *, passive_only=False):
        self._shell = shell
        self._admission = (gate, ticket, key)
        self._passive_only = bool(passive_only)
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
            if not _active_identity(self):
                raise RoleHeld(UNKNOWN, "approval_revoked")
            command = args[0] if args else kwargs.get("name")
            target = args[1] if len(args) > 1 else kwargs.get("target")
            if target is MM_QUERY:
                if command not in MM_COMMANDS or not confirmed_mm(self):
                    raise RoleHeld(UNKNOWN, "approval_revoked")
            elif self._admission[1].resource_only:
                if target is not None or command not in ("show hostname", "show cpuload", "show memory"):
                    raise RoleHeld(MM, "resource_only")
            return operation(*args, **kwargs)
        return guarded


def _active_identity(session):
    gate, ticket, key = session._admission
    with gate.lock:
        if gate.active.get(ticket.slot) == session._receipt:
            return ticket.ip, key
    return None


def confirmed_md(session):
    """Return the active, authenticated MD, including a borrowed desktop shell."""
    if not isinstance(session, _AdmittedSession):
        session = getattr(session, "source", None)
    if isinstance(session, _AdmittedSession) and not session._admission[1].resource_only:
        return _active_identity(session)
    return None


def confirmed_mm(session):
    """Registration alone never attests MM or authorizes optional commands."""
    if (isinstance(session, _AdmittedSession) and session._admission[1].resource_only
            and not session._passive_only):
        return _active_identity(session)
    return None


def attested_mm_context(session):
    """A separate approval must still bind the optional command to this build."""
    pair = confirmed_mm(session)
    if not pair:
        return None
    gate, ticket, key = session._admission
    scope = getattr(gate.probe, "scopes", {}).get(pair)
    if (scope and key in gate.trusted_keys(ticket.slot, ticket.ip)
            and gate.probe.confirms_context(session, *pair)):
        return (*pair, scope.build)
    return None


def registration_check(registered, status):
    """Only a matching, verified journal decision supplies a role suggestion."""
    role = status.get("role")
    reason = status.get("reason")
    observed = {MD: "wlc", MM: "mm"}.get(role) if reason == "verified" else None
    mismatch = bool(observed and observed != registered)
    return {"observed": observed, "mismatch": mismatch,
            "checked_at": status.get("checked_at"),
            "reason": reason if reason in REASONS or reason in (
                "awaiting_role", "key_changed", "trust_required", "context_unverified",
                "role_store_unavailable", "approval_revoked", "probe_interrupted") else "unmapped"}


def confirmed_md_strict(session):
    """Return (management IP, fingerprint) ONLY when full MD role probe/attestation succeeded (not passive-only)."""
    raw = session if isinstance(session, _AdmittedSession) else getattr(session, "source", None)
    if isinstance(raw, _AdmittedSession) and getattr(raw, "_passive_only", False):
        return None
    return confirmed_md(session)


class RoleGate:
    """Persist sanitized decisions; the probe is supplied only for field-attested grammars.

    An unattended restart never repeats a denied or interrupted probe. The caller
    owns the connection/collection lease. No stored password or device CLI text
    is accepted by the journal.
    """
    def __init__(self, path, *, trusted_keys, probe=None, clock=time.time,
                 allow_passive_unmapped=False, allow_tofu=False):
        self.path = Path(path)
        self.trusted_keys = trusted_keys
        self.probe = probe
        self.clock = clock
        self.allow_passive_unmapped = bool(allow_passive_unmapped)
        self.allow_tofu = bool(allow_tofu)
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

    def readiness_status(self, slot, ip, *, policy_enabled=True):
        """Separate base collection trust from Hang Path C readiness for UI-014 P0."""
        st = self.status(slot, ip)
        role = st["role"]
        reason = st["reason"]
        if not policy_enabled:
            hang_state = "disabled"
        elif role == MM:
            hang_state = "unsupported_mm"
        elif role == UNTRUSTED:
            hang_state = "trust_required"
        elif role == MD:
            hang_state = "observing_path_c"
        elif self.allow_passive_unmapped and reason in ("mapping_unavailable", "awaiting_role"):
            hang_state = "observing_path_c" if slot in self.active else "ready_path_c"
        else:
            hang_state = "unobservable"
        return {**st, "hang_state": hang_state}

    def invalidate(self, slot, ip):
        with self.lock:
            self.active.pop(slot, None)
            with self._transaction(slot) as db:
                self._reset(db, slot, str(ipaddress.ip_address(ip)))
            self.storage_held.discard(slot)

    def revoke_session(self, slot):
        """Cancel in-flight tickets and sessions, retaining verified role and denials."""
        with self.lock:
            self.active.pop(slot, None)
            with self._transaction(slot) as db:
                db.execute("UPDATE controller_role SET epoch=? WHERE slot=?", (secrets.token_hex(16), slot))

    def reject_key(self, slot, ip, epoch=None):
        with self.lock:
            with self._transaction(slot) as db:
                row = self._row(db, slot)
                if row and (row["ip"] != ip or epoch is not None and row["epoch"] != epoch):
                    return
                self._reset(db, slot, ip)
                db.execute("UPDATE controller_role SET role=?,reason='key_changed' WHERE slot=?", (UNTRUSTED,slot))

    def prepare(self, slot, ip, *, resource_only=False):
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
            if self.allow_tofu:
                # Desktop TOFU allows initial connection to register first-seen host key;
                # host-key mismatch is still blocked before password transmission by open_session.
                with self.lock, self._transaction(slot) as db:
                    row = self._row(db, slot)
                    if row is not None and row["ip"] == ip and row["role"] == MM and not resource_only:
                        raise RoleHeld(MM, row["reason"])
                    if row is not None and row["ip"] == ip and row["key"]:
                        raise RoleHeld(UNTRUSTED, "key_changed")
                    if row is not None and row["ip"] == ip and row["role"] == UNTRUSTED and row["reason"] == "key_changed":
                        raise RoleHeld(UNTRUSTED, "key_changed")
                    if getattr(self.probe, "covers_ip", lambda _: False)(ip):
                        # A scoped endpoint must explicitly trust the scoped pin first.
                        raise RoleHeld(UNTRUSTED, "trust_required")
                return None
            raise RoleHeld(UNTRUSTED, "trust_required")
        with self.lock, self._transaction(slot) as db:
            row = self._row(db, slot)
            if row is None or row["ip"] != ip:
                self._reset(db, slot, ip)
                row = self._row(db, slot)
            if row["key"] and row["key"] not in keys:
                self.active.pop(slot, None)
                raise RoleHeld(UNTRUSTED, "key_changed")
            if row["role"] in (MD, MM) and row["role"] != (MM if resource_only else MD):
                self.active.pop(slot, None)
                raise RoleHeld(row["role"], row["reason"])
            if row["role"] not in (PENDING, MD, MM):
                if not (self.allow_passive_unmapped and row["role"] == UNKNOWN and row["reason"] == "mapping_unavailable"):
                    raise RoleHeld(row["role"], row["reason"])
            scoped = (self.probe is not None and
                      (not hasattr(self.probe, "matches") or self.probe.matches(ip, keys)))
            if not scoped:
                if (self.allow_passive_unmapped and hasattr(self.probe, "conflicts")
                        and self.probe.conflicts(ip, keys)):
                    self.active.pop(slot, None)
                    raise RoleHeld(UNTRUSTED, "key_changed")
                if self.allow_passive_unmapped:
                    # Isolate Hang field mapping from base collection: allow read-only WLC collection
                    # and Path C passive observation (0 extra CLI) bound to the trusted host key.
                    return _Ticket(slot, ip, (row["key"],) if row["key"] else keys, row["epoch"],
                                   passive_only=True, resource_only=resource_only)
                self.active.pop(slot, None)
                db.execute("UPDATE controller_role SET role=?,reason='mapping_unavailable',checked_at=? WHERE slot=?",
                           (UNKNOWN, int(self.clock()), slot))
                db.commit()
                raise RoleHeld(UNKNOWN, "mapping_unavailable")
            return _Ticket(slot, ip, (row["key"],) if row["key"] else keys, row["epoch"],
                           resource_only=resource_only)

    def admit_after_tofu(self, shell, slot, ip, *, resource_only=False):
        """Recheck the just-persisted host key before using the same admission path."""
        if not self.allow_tofu:
            return shell
        ip = str(ipaddress.ip_address(ip))
        key = getattr(shell, "host_key_fingerprint", None) or fingerprint(shell)
        ticket = self.prepare(slot, ip, resource_only=resource_only)
        if ticket is None or not key or key not in ticket.keys:
            raise RoleHeld(UNTRUSTED, "trust_required")
        return self.admit(shell, ticket)

    def admit(self, shell, ticket):
        key = getattr(shell, "host_key_fingerprint", None) or fingerprint(shell)
        if key not in ticket.keys:
            self.reject_key(ticket.slot, ticket.ip, ticket.epoch)
            raise RoleHeld(UNTRUSTED, "key_changed")
        with self.lock, self._transaction(ticket.slot) as db:
            row = self._row(db, ticket.slot)
            if not row or row["epoch"] != ticket.epoch:
                raise RoleHeld(UNKNOWN, "approval_revoked")
            expected = MM if ticket.resource_only else MD
            if row["role"] in (MD, MM) and row["role"] != expected:
                raise RoleHeld(row["role"], row["reason"])
            if ticket.passive_only and self.allow_passive_unmapped:
                # Passive Path C observation only; never grants Path A/B or reboot authority.
                return _AdmittedSession(shell, self, ticket, key, passive_only=True)
            # Reuse a prior role only if this new authenticated session still
            # matches the locally attested firmware, account and CLI context.
            if self.probe is None or (hasattr(self.probe,"confirms_context") and
                                      not self.probe.confirms_context(shell,ticket.ip,key)):
                self.active.pop(ticket.slot,None)
                db.execute("UPDATE controller_role SET role=?,reason='context_unverified' WHERE slot=?",
                           (UNKNOWN,ticket.slot))
                db.commit()
                raise RoleHeld(UNKNOWN,"context_unverified")
            if row["role"] == expected and row["key"] == key:
                if hasattr(self.probe, "can_reuse_context") and not self.probe.can_reuse_context(shell,ticket.ip,key):
                    self.active.pop(ticket.slot,None)
                    db.execute("UPDATE controller_role SET role=?,reason='build_unverified' WHERE slot=?", (UNKNOWN,ticket.slot))
                    db.commit()
                    raise RoleHeld(UNKNOWN,"build_unverified")
                return _AdmittedSession(shell,self,ticket,key,passive_only=False)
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
            if role != expected:
                raise RoleHeld(role,reason)
            return _AdmittedSession(shell,self,ticket,key,passive_only=False)
