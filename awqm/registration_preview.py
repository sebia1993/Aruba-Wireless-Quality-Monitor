"""Process-local evidence joining connection review and explicit device registration."""
from dataclasses import dataclass
import hmac
import json
import re
import secrets
from threading import Event, RLock
from time import monotonic

from .collector import HostKeyUnapproved
from .device_profiles import (DeviceProfile, DeviceShellDisconnected, DeviceShellUnavailable,
                              Profiles, RegistrationInput, _validate_password, open_session)


_AUTHENTICATED = {"verified_mm", "verified_wlc", "role_unknown"}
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

    def _intent(self, revision, account_revision, hosts, username, password, remember):
        if (type(revision) is not int or revision<0 or type(remember) is not bool
                or (account_revision is not None and
                    (type(account_revision) is not bytes or not 1<=len(account_revision)<=64))
                or not isinstance(hosts,(tuple,list)) or not 1<=len(hosts)<=20):
            raise ValueError("invalid registration preview context")
        addresses=tuple(DeviceProfile("WLC-1",host,username).host for host in hosts)
        if tuple(hosts)!=addresses or len(set(addresses))!=len(addresses):
            raise ValueError("invalid registration preview targets")
        _validate_password(password,required=True)
        # Retain a process-private equality tag, not user credentials. Binding
        # includes the ordered canonical targets because AAA can defer later hosts.
        payload=json.dumps((revision,account_revision.hex() if account_revision else None,
                            addresses,username,password,remember),separators=(",",":"))
        return hmac.digest(self._key,payload.encode("utf-8"),"sha256")

    def issue(self, *, owner, revision, account_revision, hosts, username, password, remember, entries):
        if not isinstance(owner,str) or not 1<=len(owner)<=256:
            raise ValueError("invalid registration preview owner")
        intent=self._intent(revision,account_revision,hosts,username,password,remember)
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
        with self._lock:
            receipt=secrets.token_hex(24)
            self._pending=_Review(owner,intent,receipt,self._clock()+self._ttl,tuple(rows))
        return {"receipt":receipt,"statuses":[state for state,_ in rows]}

    def consume(self, *, owner, receipt, revision, account_revision, hosts, username, password, remember):
        with self._lock:
            current=self._pending
            if current is None:
                return None
            if self._clock()>=current.expires:
                self._pending=None
                return None
            if (current.owner!=owner or not isinstance(receipt,str) or not _RECEIPT.fullmatch(receipt)
                    or not hmac.compare_digest(current.receipt,receipt)):
                return None
            # A receipt is spent even when a recognized tab changed its inputs.
            self._pending=None
            try:
                tag=self._intent(revision,account_revision,hosts,username,password,remember)
            except (ValueError,UnicodeError):
                return None
            return current.entries if hmac.compare_digest(current.intent,tag) else None

    def cancel(self, owner):
        with self._lock:
            if self._pending is not None and self._pending.owner==owner:
                self._pending=None

    def invalidate(self):
        """Starting an accepted new review makes every earlier review obsolete."""
        with self._lock:
            self._pending = None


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

    def review(self, owner, revision, intent, *, probe, available):
        if not isinstance(intent, RegistrationInput) or not isinstance(owner, str) or not 1 <= len(owner) <= 256:
            raise ValueError("invalid registration scope")
        bindings = dict(owner=owner, revision=revision, account_revision=intent.account_revision,
                        hosts=intent.hosts, username=intent.username, password=intent.password,
                        remember=intent.remember)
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
                return self._receipts.issue(**bindings, entries=entries)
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
    def __init__(self, stop, deadline):
        self.stop = stop
        self.deadline = deadline

    def is_set(self):
        return self.stop.is_set() or monotonic() >= self.deadline


def inspect_unregistered_connection(profiles, host, username, password, *, stop, timeout, _port=22):
    """Use the standard local trust boundary without admitting or starting a slot.

    First-contact SSH pinning is the existing pre-password security behavior,
    independent of durable account/device registration. The review does not
    persist the password, set any role or start periodic collection. A separate
    read-only identity verifier must prove the device type.
    """
    import paramiko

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
    except paramiko.AuthenticationException:
        return "auth_failed", None
    except DeviceShellDisconnected:
        return "unreachable", None
    except DeviceShellUnavailable:
        return "role_blocked", None
    except (TimeoutError, ConnectionError):
        return "unreachable", None

    try:
        session.close()
    except (OSError, EOFError, RuntimeError, paramiko.SSHException):
        return "close_failed", None
    pin = session.host_key_fingerprint
    if stopped.is_set():
        return ("not_attempted" if stop.is_set() else "unreachable"), None
    if not pin:
        return "trust_required", None
    DeviceProfile(profile.id, host, username, fingerprint=pin)
    return "role_unknown", pin
