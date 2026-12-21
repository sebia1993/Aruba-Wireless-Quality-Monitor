"""Process-local evidence joining connection review and explicit device registration."""
from dataclasses import dataclass
import hmac
import json
import re
import secrets
from threading import RLock
from time import monotonic

from .device_profiles import DeviceProfile, _validate_password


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
