"""Process-local evidence joining connection review and explicit device registration."""
from dataclasses import dataclass
import hmac
import json
import re
import secrets
from threading import Event, RLock
from time import monotonic

from .collector import DENIED, UNSUPPORTED, HostKeyUnapproved
from .device_profiles import (DeviceProfile, DeviceShellDisconnected, DeviceShellUnavailable,
                              Profiles, RegistrationInput, _validate_password, open_session)
from .registration_review_hold import ReviewSessionHold


_AUTHENTICATED = {"verified_mm", "verified_wlc", "identified_mm", "identified_wlc", "role_unknown"}
# AOS 8 product classes, not roles or authority. Exact model field only.
# HPE AOS 8 Monitoring Tasks (§Sync) and Mobility Controller/Conductor Platforms.
_MM_PLATFORMS = frozenset({
    "ArubaMM-VA", "MM-HW-1K", "MM-HW-5K", "MM-HW-10K",
    "ArubaMM-HW-1K", "ArubaMM-HW-5K", "ArubaMM-HW-10K",
})
_WLC_PLATFORMS = frozenset({"ArubaMC-VA", "Aruba7205", "Aruba7210", "Aruba7220",
                           "Aruba7240", "Aruba7240XM", "Aruba7280"})
_OTHER = {"not_attempted", "auth_failed", "trust_required", "role_blocked",
          "unreachable", "close_failed", "connection_failed"}
_RECEIPT = re.compile(r"[0-9a-f]{48}")


@dataclass(frozen=True, slots=True, repr=False)
class _Review:
    owner: str
    intent: bytes
    receipt: str
    expires: float
    entries: tuple
    hold: ReviewSessionHold | None


class RegistrationPreviewReceipts:
    """Retain one bounded, short-lived batch evidence set per Desktop process."""

    def __init__(self, *, clock=monotonic, ttl=120):
        if not 0 < ttl <= 300:
            raise ValueError("invalid registration preview lifetime")
        self._lock=RLock()
        self._clock=clock
        self._ttl=ttl
        self._key=secrets.token_bytes(32)
        self._pending=None

    def _intent(self, revision, account_revision, hosts, username, password, remember, roster_revision=""):
        if (type(revision) is not int or revision<0 or type(remember) is not bool
                or (account_revision is not None and
                    (type(account_revision) is not bytes or not 1<=len(account_revision)<=64))
                or not isinstance(hosts,(tuple,list)) or not 1<=len(hosts)<=20
                or not isinstance(roster_revision,str)
                or (roster_revision and not re.fullmatch(r"[0-9a-f]{64}",roster_revision))):
            raise ValueError("invalid registration preview context")
        addresses=tuple(DeviceProfile("WLC-1",host,username).host for host in hosts)
        if tuple(hosts)!=addresses or len(set(addresses))!=len(addresses):
            raise ValueError("invalid registration preview targets")
        _validate_password(password,required=True)
        # Retain a process-private equality tag, not user credentials. Binding
        # includes the ordered canonical targets because AAA can defer later hosts.
        payload=json.dumps((revision,account_revision.hex() if account_revision else None,
                            addresses,username,password,remember,roster_revision),separators=(",",":"))
        return hmac.digest(self._key,payload.encode("utf-8"),"sha256")

    def issue(self, *, owner, revision, account_revision, hosts, username, password, remember, entries, hold=None, roster_revision=""):
        if not isinstance(owner,str) or not 1<=len(owner)<=256:
            raise ValueError("invalid registration preview owner")
        intent=self._intent(revision,account_revision,hosts,username,password,remember,roster_revision)
        if not isinstance(entries,(tuple,list)) or len(entries)!=len(hosts):
            raise ValueError("invalid registration preview results")
        rows=[]
        for host,row in zip(hosts,entries,strict=True):
            if not isinstance(row,(tuple,list)) or len(row)!=2 or type(row[0]) is not str:
                raise ValueError("invalid registration preview result")
            state,pin=row
            if state in _AUTHENTICATED:
                if not isinstance(pin,str) or not pin:
                    raise ValueError("authenticated registration proof is missing")
                DeviceProfile("WLC-1",host,username,fingerprint=pin)
            elif state not in _OTHER or pin is not None:
                raise ValueError("invalid registration preview result")
            rows.append((state,pin))
        if hold is not None:
            verified = tuple((host, pin, state) for host, (state, pin) in zip(hosts, rows, strict=True)
                             if state in ("verified_mm", "verified_wlc"))
            if not isinstance(hold, ReviewSessionHold) or not hold.matches(owner, verified):
                raise ValueError("registration hold does not match verified targets")
        with self._lock:
            receipt = secrets.token_hex(24)
            previous = self._pending
            if previous is not None and hold is not None and previous.hold is hold:
                raise ValueError("registration hold is already bound")
            self._pending = _Review(owner, intent, receipt, self._clock() + self._ttl,
                                    tuple(rows), hold)
        self._close(previous)
        retained = sum(state in ("verified_mm","verified_wlc") for state,_ in rows) if hold else 0
        return {"receipt": receipt, "statuses": [state for state, _ in rows],
                "retained": retained if not any(state == "close_failed" for state,_ in rows) else 0}

    def holds(self, owner, receipt, hold):
        with self._lock:
            review = self._pending
            return (review is not None and review.owner == owner
                    and review.receipt == receipt and review.hold is hold)

    @staticmethod
    def _close(review):
        if review is not None and review.hold is not None:
            review.hold.close()

    def _claim(self, *, owner, receipt, revision, account_revision, hosts, username, password, remember, roster_revision=""):
        claimed = False
        with self._lock:
            current = self._pending
            if current is None:
                return None
            if self._clock() >= current.expires:
                self._pending = None
            elif (current.owner != owner or not isinstance(receipt, str) or not _RECEIPT.fullmatch(receipt)
                    or not hmac.compare_digest(current.receipt, receipt)):
                return None
            else:
                # A recognized receipt is one-use even if the submitted input changed.
                self._pending = None
                try:
                    tag = self._intent(revision, account_revision, hosts, username, password, remember, roster_revision)
                    claimed = hmac.compare_digest(current.intent, tag)
                except (ValueError, UnicodeError):
                    pass
        if not claimed:
            self._close(current)
            return None
        return current

    def consume(self, **bindings):
        """Storage-only confirmation must not leave an SSH connection parked."""
        review = self._claim(**bindings)
        self._close(review)
        return review.entries if review is not None else None

    def consume_for_collection(self, **bindings):
        """Exact receipt transfer; caller must close unless normal owner adopts."""
        review = self._claim(**bindings)
        return (review.entries, review.hold) if review is not None else None

    def cancel(self, owner):
        with self._lock:
            pending = self._pending
            if pending is None or pending.owner != owner:
                return
            self._pending = None
        self._close(pending)

    def invalidate(self):
        """Starting an accepted new review makes every earlier review obsolete."""
        with self._lock:
            pending, self._pending = self._pending, None
        self._close(pending)


class RegistrationPreviewSequence:
    """Run one isolated pre-save review at a time.

    The caller admits an authenticated Desktop owner. The trusted transport must
    honor timeout/stop, close before returning, and only return a fingerprint
    after verified host key and authentication. It must not persist a profile,
    retain login state, or start collection. A cancelled operation retains the
    exclusive review slot until the transport actually returns.
    """
    def __init__(self, receipts, *, clock=monotonic, budget=90, attempt_limit=8):
        if not 0 < attempt_limit <= budget <= 180:
            raise ValueError("invalid registration review timing")
        self._clock = clock
        self._budget = budget
        self._attempt_limit = attempt_limit
        self._receipts = receipts
        self._lock = RLock()
        self._active = None

    def review(self, owner, revision, intent, *, probe, available, hold=None):
        if not isinstance(intent, RegistrationInput) or not isinstance(owner, str) or not 1 <= len(owner) <= 256:
            raise ValueError("invalid registration scope")
        bindings = dict(owner=owner, revision=revision, account_revision=intent.account_revision,
                        hosts=intent.hosts, username=intent.username, password=intent.password,
                        remember=intent.remember, roster_revision=intent.roster_revision)
        self._receipts._intent(**{k: v for k, v in bindings.items() if k != "owner"})
        with self._lock:
            if self._active is not None or not available():
                raise ValueError("진행 중인 연결 확인 또는 수집 소유권을 확인하세요.")
            stop = Event()
            self._receipts.invalidate()
            self._active = (owner, stop)
        entries = [("not_attempted", None)] * len(intent.hosts)
        deadline = self._clock() + self._budget
        try:
            for index, host in enumerate(intent.hosts):
                if stop.is_set() or not available():
                    return None
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                try:
                    state, pin = probe(host, intent.username, intent.password,
                                       stop=stop, timeout=min(remaining, self._attempt_limit))
                except (ValueError, OSError, RuntimeError):
                    # Without a normal transport return we lack a closed-session
                    # proof. Do not release a credential to another target.
                    state, pin = "close_failed", None
                if (state in _AUTHENTICATED and self._clock() >= deadline):
                    state, pin = "unreachable", None
                if state in _AUTHENTICATED:
                    DeviceProfile("WLC-1", host, intent.username, fingerprint=pin)
                    if not pin:
                        raise ValueError("authenticated registration proof is missing")
                elif state not in _OTHER or pin is not None:
                    raise ValueError("invalid registration transport outcome")
                entries[index] = (state, pin)
                if state in ("auth_failed", "close_failed"):
                    break
            with self._lock:
                if stop.is_set() or not available():
                    return None
                verified = tuple((host, pin, state) for host, (state, pin) in
                                 zip(intent.hosts, entries, strict=True)
                                 if state in ("verified_mm", "verified_wlc"))
                transport_hold = hold if hold is not None and hold.matches(owner, verified) else None
                return self._receipts.issue(**bindings, entries=entries, hold=transport_hold)
        finally:
            with self._lock:
                self._active = None

    def cancel(self, owner):
        with self._lock:
            self._receipts.cancel(owner)
            if self._active is None or self._active[0] != owner:
                return False
            self._active[1].set()
            return True


class _AttemptStop:
    """One stop delegate kept by the original socket across ownership changes."""
    def __init__(self, stop, deadline):
        self._lock = RLock()
        self._stop = stop
        self.deadline = deadline
        self._phase = "review"

    def is_set(self):
        with self._lock:
            return (self._stop.is_set()
                    or self._phase == "review" and monotonic() >= self.deadline)

    def park(self, reservation_stop):
        """Use the reserved owner's stop signal while the hold owns the shell."""
        with self._lock:
            if self._phase != "review" or self.is_set() or reservation_stop.is_set():
                return False
            self._phase = "parked"
            self._stop = reservation_stop
            return True

    def parked(self):
        with self._lock:
            return self._phase == "parked"

    def adopt(self, collector_stop, *, reservation_stop=None):
        """Internal only: called after durable, same-owner receipt admission."""
        with self._lock:
            if (self._phase != "parked" or self.is_set() or collector_stop.is_set()
                    or (reservation_stop is not None and reservation_stop is not self._stop)):
                return False
            self._phase = "adopted"
            self._stop = collector_stop
            return True


class _BoundedReviewShell:
    """Expose the existing local SSH session to the unchanged approved role probe."""
    def __init__(self, session, stopped):
        self.session = session
        self.stopped = stopped

    def __getattr__(self, name):
        return getattr(self.session, name)

    def run_response(self, name, *, target=None, timeout=10, idle_timeout=10):
        remaining = self.stopped.deadline - monotonic()
        if remaining <= 0 or self.stopped.is_set():
            raise TimeoutError("registration check expired")
        seconds = min(timeout, remaining)
        reply = self.session.run_response(name, target=target, timeout=seconds,
                                          idle_timeout=min(seconds, idle_timeout))
        ev, raw = reply.evidence, reply.text
        if (ev.command_key != name or ev.source != "ssh" or ev.sequence is None
                or ev.prompt_status != "matched" or ev.echo_status != "matched" or ev.pager_break_offsets
                or type(ev.received_bytes) is not int or not 0 < ev.received_bytes <= 65536
                or not isinstance(raw, str) or not 0 < len(raw) <= 65536 or "\ufffd" in raw):
            from .ssh_shell import ShellError
            raise ShellError("registration identity response incomplete")
        return reply


def _registration_role(profiles, shell, host, pin):
    """Never assign operational privilege from the display-only platform match."""
    from .aos8 import ParseError
    from .field_validation import version_identity
    from .hang_role_scope import load_field_role_probe
    from .hang_roles import MD, MM
    from .service_config import load_hang_policy

    try:
        policy = load_hang_policy(profiles.root)
        probe = load_field_role_probe(profiles.root, allow_fallback=policy.role_probe_allow_switches_fallback)
    except (ValueError, TypeError, RuntimeError, OSError):
        return "role_blocked"
    if probe is not None and probe.conflicts(host, (pin,)):
        if not probe.matches(host, (pin,)):
            return "role_blocked"
        role, reason = probe(shell, host)
        if reason == "verified":
            return {MD: "verified_wlc", MM: "verified_mm"}.get(role, "role_blocked")
        # Do not use model evidence to override an existing field restriction.
        return "role_unknown" if reason in {"unmapped", "unsupported"} else "role_blocked"

    # Without a field mapping use one already-allowed self command. Never query
    # another host, a topology list, or optional MM/WLC-specific commands.
    raw = shell.run_response("show version").text
    if DENIED.search(raw):
        return "role_blocked"
    if UNSUPPORTED.search(raw):
        return "role_unknown"
    try:
        model, _ = version_identity(raw)
    except ParseError:
        return "role_unknown"
    if model in _MM_PLATFORMS:
        return "identified_mm"
    if model in _WLC_PLATFORMS:
        return "identified_wlc"
    return "role_unknown"


def inspect_unregistered_connection(profiles, host, username, password, *, stop, timeout,
                                    _port=22, retain=None):
    """Use the standard local trust boundary without admitting or starting a slot.

    First-contact SSH pinning is the existing pre-password security behavior,
    independent of durable account/device registration. The review does not
    persist the password, set any role or start periodic collection. The
    default result describes a closed connection; only a reserved internal
    holder can retain an authenticated shell with verified role evidence.
    Neither path authorizes collection.
    """
    import paramiko

    from .ssh_shell import ShellError

    if not isinstance(profiles, Profiles) or not 0 < timeout <= 30:
        raise ValueError("invalid local SSH review arguments")
    if stop.is_set():
        return "not_attempted", None
    stopped = _AttemptStop(stop, monotonic()+timeout)
    profile = DeviceProfile("Registration-Preview", host, username)
    try:
        session = open_session(profile, password, port=_port, stopped=stopped,
                               connect_timeout=max(1, timeout), _pin_store=profiles)
    except (HostKeyUnapproved, paramiko.BadHostKeyException):
        return "trust_required", None
    except paramiko.AuthenticationException as error:
        # Same classification as the existing collector: a lost or timed-out
        # AAA exchange is not proof that the shared password was rejected.
        if str(error) in ("Authentication timeout.", "Authentication failed: transport shut down or saw EOF"):
            return "unreachable", None
        return "auth_failed", None
    except DeviceShellDisconnected:
        return "unreachable", None
    except DeviceShellUnavailable:
        return "role_blocked", None
    except (TimeoutError, ConnectionError):
        return "unreachable", None

    close_failed = False
    retained = False
    state = "unreachable"
    pin = session.host_key_fingerprint
    try:
        if stopped.is_set():
            state = "unreachable"
        elif not pin:
            state = "trust_required"
        else:
            DeviceProfile(profile.id, host, username, fingerprint=pin)
            state = _registration_role(profiles, _BoundedReviewShell(session, stopped), profile.host, pin)
    except (TimeoutError, OSError, EOFError, paramiko.SSHException):
        state = "unreachable"
    except (ShellError, ValueError):
        state = "role_blocked"
    finally:
        try:
            if (retain is not None and state in ("verified_mm", "verified_wlc")
                    and not stopped.is_set()):
                retained = retain(profile.host, pin, state, session, stopped) is True and stopped.parked()
        finally:
            if not retained:
                try:
                    session.close()
                except (OSError, EOFError, RuntimeError, paramiko.SSHException):
                    close_failed = True
    if close_failed:
        return "close_failed", None
    if stop.is_set() or stopped.is_set():
        return ("not_attempted" if stop.is_set() else "unreachable"), None
    return state, pin if state in _AUTHENTICATED else None
