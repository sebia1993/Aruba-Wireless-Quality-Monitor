"""Explicit, opaque owned backup-point selection for a read-only history review."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_urlsafe
from time import monotonic

from .manual_history_evidence import _MANIFEST_MAX
from .manual_history_plan import HistoryPreview,PlanRejected,_canonical_root,_stamp
from .manual_history_multishard_protection import build_aggregate_selection_protection
from .manual_history_raw_review import build_raw_selection_protection

_POINT=re.compile(r"(?:manual-[a-f0-9]{32}|scheduled-[0-9]{1,12}-[a-f0-9]{12}|aggregate-[0-9]{1,12}-[a-f0-9]{8})\Z")


@dataclass(frozen=True,slots=True)
class _Point:
    folder: Path
    identity: tuple
    manifest: tuple
    created: str
    includes_raw: bool


def _observe(path):
    root,identity=_canonical_root(path)
    marker=root/"manifest.json"
    before=_stamp(marker)
    if before is None or not 0<before[2]<=_MANIFEST_MAX:
        raise PlanRejected("backup list entry metadata unavailable")
    with marker.open("rb") as stream:
        raw=stream.read(_MANIFEST_MAX+1)
    if len(raw)!=before[2] or _stamp(marker)!=before:
        raise PlanRejected("backup list entry changed")
    obj=json.loads(raw)
    if (type(obj) is not dict or type(obj.get("format")) is not int or obj["format"] not in (1,2)
            or obj.get("scope") not in ("radio-core-only","radio-core-audit")
            or obj.get("include_aggregates") is not True):
        raise PlanRejected("unsupported aggregate backup point")
    text=obj.get("created_at")
    if type(text) is not str or not 1<=len(text)<=48:
        raise PlanRejected("invalid backup creation date")
    stamp=datetime.fromisoformat(text)
    if stamp.utcoffset() is None:
        raise PlanRejected("invalid backup creation date")
    return _Point(root,identity,(before,sha256(raw).hexdigest()),stamp.isoformat(timespec="seconds"),obj.get("include_raw") is True)


def build_history_selection_protection(state,backup,plan,*,owner,quiescent):
    if plan.kinds==("modern_rf",):
        from .manual_history_modern_protection import build_modern_selection_protection
        return build_modern_selection_protection(state,backup,plan,owner=owner,quiescent=quiescent)
    if "modern_rf" in plan.kinds:
        from .manual_history_mixed_protection import build_mixed_selection_protection
        return build_mixed_selection_protection(state,backup,plan,owner=owner,quiescent=quiescent)
    if plan.kinds==("raw",):
        return build_raw_selection_protection(state,backup,plan,owner=owner,quiescent=quiescent)
    return build_aggregate_selection_protection(state,backup,plan,owner=owner,quiescent=quiescent)


class ManualHistoryBackupChoice:
    """One current review, no deletion capability or persistent approval."""
    def __init__(self,state,*,prove=build_history_selection_protection,clock=monotonic):
        self._state=Path(state)
        self._prove=prove
        self._clock=clock
        self.clear()

    def clear(self):
        self._offer=None
        self._review=None
        self._approved=None

    def list(self,plan,owner,*,authorized):
        self.clear()
        if type(plan) is not HistoryPreview or type(owner) is not str or not owner or authorized() is not True:
            raise PlanRejected("no current history preview")
        if "raw" in plan.kinds and (plan.kinds!=("raw",) or not 1<=len(plan.days)<=9):
            raise PlanRejected("raw dates require their own bounded approval")
        try:
            root,identity=_canonical_root(self._state/"backup")
            paths=[]
            for index,path in enumerate(root.iterdir()):
                if index>=512:
                    raise PlanRejected("backup list exceeds bounded discovery")
                if _POINT.fullmatch(path.name):
                    paths.append(path)
            points=[]
            for path in paths:
                if authorized() is not True:
                    raise PlanRejected("backup review owner changed")
                try:
                    point=_observe(path)
                    if point.folder.parent==root and (plan.kinds!=("raw",) or point.includes_raw):
                        points.append(point)
                except (OSError,ValueError,TypeError,RecursionError):
                    continue
            if _canonical_root(root)[1]!=identity or authorized() is not True:
                raise PlanRejected("backup list changed")
        except FileNotFoundError:
            points=[]
        except (OSError,ValueError,TypeError,RecursionError):
            raise PlanRejected("backup list unavailable") from None
        mapping={token_urlsafe(24):point for point in sorted(points,key=lambda row:row.created,reverse=True)[:20]}
        self._offer=(plan,owner,mapping,self._clock()+90)
        return [{"id":choice,"created_at":point.created} for choice,point in mapping.items()]

    def select(self,plan,choice,owner,*,authorized,quiescent=lambda:True):
        offer=self._offer
        if (offer is None or offer[:2]!=(plan,owner) or offer[3]<=self._clock()
                or type(choice) is not str or choice not in offer[2] or authorized() is not True
                or quiescent() is not True):
            raise PlanRejected("backup choice no longer applies")
        self._review=None
        self._approved=None
        point=offer[2][choice]
        try:
            if _observe(point.folder)!=point:
                raise PlanRejected("chosen backup changed")
            proof=self._prove(self._state,point.folder,plan,owner=lambda:owner if authorized() is True else None,
                              quiescent=quiescent)
            if _observe(point.folder)!=point or authorized() is not True:
                raise PlanRejected("chosen backup changed")
        except (OSError,ValueError,TypeError,RecursionError):
            raise PlanRejected("chosen backup could not be verified") from None
        receipt=token_urlsafe(24)
        self._review=(plan,owner,receipt,point,proof,self._clock()+90)
        return {**proof.public(),"backup_receipt":receipt,"execution_available":False}

    def acknowledge(self,plan,receipt,owner,*,authorized,execution_available=False):
        review=self._review
        self._approved=None
        if (review is None or review[:3]!=(plan,owner,receipt)
                or review[-1]<=self._clock() or authorized() is not True):
            raise PlanRejected("backup consent expired")
        self._review=None
        try:
            if _observe(review[3].folder)!=review[3] or authorized() is not True:
                raise PlanRejected("chosen backup changed")
        except (OSError,ValueError,TypeError,RecursionError):
            raise PlanRejected("chosen backup changed") from None
        if execution_available is True:
            self._approved=review
        return {"state":"backup_acknowledged_not_queued","execution_available":execution_available is True}

    def take_approved(self,plan,owner,*,authorized):
        consent=self._approved
        self.clear()
        if (consent is None or consent[:2]!=(plan,owner) or self._clock()>=consent[-1]
                or authorized() is not True):
            raise PlanRejected("matching one-use backup consent required")
        try:
            if _observe(consent[3].folder)!=consent[3] or authorized() is not True:
                raise PlanRejected("approved backup manifest changed")
        except (OSError,ValueError,TypeError,RecursionError):
            raise PlanRejected("approved backup cannot be used") from None
        return consent[4]
