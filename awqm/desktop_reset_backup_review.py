"""Read-only backup coverage and destination review for local Desktop reset.

This controller receives no destructive capability. Explicit consent is
consumed and reports not queued until a full pre-intent backup receipt can
be bound to restart-safe reset execution.
"""
from dataclasses import dataclass
from pathlib import PureWindowsPath
import re
from threading import Lock
from secrets import token_urlsafe
from time import monotonic

from .data_reset import ResetPlan, StalePlan
from .data_reset_fence import RecoveryRequired
from .reset_backup_logical import review_reset_backup_coverage
from .windows_reset_backup import WindowsResetBackupReview, review_windows_desktop_reset_backup

_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z")


def parse_local_destination(value):
    if (type(value) is not str or not 4<=len(value)<=260 or value!=value.strip()
            or not re.match(r"^[A-Za-z]:\\",value)):
        raise RecoveryRequired()
    segments=value[3:].split("\\")
    if not 2<=len(segments)<=31 or any(
        not part or part in (".","..") or part.endswith((" ",".")) or _RESERVED.fullmatch(part)
        or any(ord(ch)<32 or ch in '/<>:"|?*' for ch in part) for part in segments
    ):
        raise RecoveryRequired()
    return PureWindowsPath(value)


@dataclass(frozen=True,slots=True,repr=False)
class _Offer:
    owner: str
    reset_receipt: str
    consent: str
    native: WindowsResetBackupReview
    plan: ResetPlan
    deadline: float


class DesktopResetBackupReview:
    def __init__(self, *, probe=review_windows_desktop_reset_backup, clock=monotonic):
        self._probe=probe
        self._clock=clock
        self._lock=Lock()
        self._offer=None

    @staticmethod
    def _key(owner, receipt):
        if type(owner) is not str or not owner or type(receipt) is not str or len(receipt)!=32:
            raise StalePlan("reset backup review no longer applies")

    def review(self, plan, destination, *, owner, reset_receipt, authorized):
        self._key(owner,reset_receipt)
        if not callable(authorized) or authorized() is not True:
            raise StalePlan("reset backup review no longer applies")
        coverage=review_reset_backup_coverage(plan)
        with self._lock:
            self._clear(owner)
            result={"coverage":coverage.public(),"destination_verified":False,"can_queue":False}
            if not coverage.selected or coverage.credentials or coverage.unsupported:
                return {**result,"backup_hold":"unsupported_coverage"}
            native=self._probe(plan,destination,authorized=authorized)
            if (type(native) is not WindowsResetBackupReview or native.plan_signature!=plan.signature
                    or native.destination!=destination or authorized() is not True):
                raise RecoveryRequired()
            # Stage only from verified source/destination. The actual user
            # acknowledgement happens in acknowledge(), never by routing here.
            token=token_urlsafe(24)
            self._offer=_Offer(owner,reset_receipt,token,native,plan,self._clock()+90)
            return {**result,"destination_verified":True,"backup_receipt":token,
                    "backup_hold":"transaction_not_connected"}

    def acknowledge(self, plan, *, owner, reset_receipt, backup_receipt, acknowledged, authorized):
        self._key(owner,reset_receipt)
        if acknowledged is not True or not callable(authorized) or authorized() is not True:
            raise StalePlan("reset backup acknowledgement required")
        with self._lock:
            offer=self._offer
            if (offer is None or (offer.owner,offer.reset_receipt,offer.consent)!=(owner,reset_receipt,backup_receipt)
                    or offer.plan!=plan or offer.deadline<=self._clock()):
                raise StalePlan("reset backup review no longer applies")
            self._offer=None
            fresh=self._probe(plan,offer.native.destination,authorized=authorized)
            if (type(fresh) is not WindowsResetBackupReview or fresh.plan_signature!=offer.native.plan_signature
                    or fresh.owner!=offer.native.owner or fresh.root!=offer.native.root
                    or fresh.destination!=offer.native.destination
                    or fresh.destination_identity!=offer.native.destination_identity
                    or authorized() is not True):
                raise StalePlan("reset backup destination changed")
            return {"state":"approved_not_queued","can_queue":False}

    def _clear(self,owner):
        if self._offer is None or self._offer.owner!=owner:
            return False
        self._offer=None
        return True

    def cancel(self, owner, reset_receipt):
        with self._lock:
            if self._offer is None or self._offer.reset_receipt!=reset_receipt:
                return False
            return self._clear(owner)
