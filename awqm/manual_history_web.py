"""Local-only history inventory and owner-bound dated aggregate review."""
from dataclasses import asdict
from threading import Lock
import json

from .manual_history_plan import ManualHistoryPlanner, PlanRejected
from .manual_history_backup_choice import ManualHistoryBackupChoice

ROUTE = "/api/operations/manual-history-review"
_BLOCKER = "verified_backup_protection_and_writer_unavailable"


def _body(value):
    if type(value) is dict and value.keys() == {"payload"}:
        raw = value["payload"]
        if type(raw) is not str or len(raw) > 4096:
            raise ValueError
        def unique(pairs):
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError
            return result
        value = json.loads(raw,object_pairs_hook=unique)
    if type(value) is not dict:
        raise ValueError
    keys = {"inventory":{"action","first","last"},
            "preview":{"action","days","kinds"},
            "cancel":{"action","receipt"},
            "approve":{"action","receipt","days","kinds","approved"},
            "backup_choices":{"action","receipt"},
            "backup_select":{"action","receipt","backup_id"},
            "backup_acknowledge":{"action","receipt","backup_receipt","acknowledged"}}
    action = value.get("action")
    if type(action) is not str or keys.get(action)!=value.keys():
        raise ValueError
    if action in ("cancel","approve","backup_choices","backup_select","backup_acknowledge") and (type(value["receipt"]) is not str or len(value["receipt"])!=43):
        raise ValueError
    if action in ("preview","approve") and not all(type(value[x]) is list for x in ("days","kinds")):
        raise ValueError
    if action=="backup_select" and (type(value["backup_id"]) is not str or len(value["backup_id"])!=32):
        raise ValueError
    if action=="backup_acknowledge" and (type(value["backup_receipt"]) is not str
            or len(value["backup_receipt"])!=32 or value["acknowledged"] is not True):
        raise ValueError
    return value


class ManualHistoryReview:
    def __init__(self, planner, *, state_root=None, candidate=None):
        if type(planner) is not ManualHistoryPlanner:
            raise ValueError("history inventory unavailable")
        self._planner = planner
        self._lock = Lock()
        self._offer = None
        self._backups = None if state_root is None else ManualHistoryBackupChoice(state_root)
        self._candidate=candidate

    def request(self, fields, *, owner, authorized, quiescent):
        if type(owner) is not str or not owner or not callable(authorized) or authorized() is not True:
            return 403, {"state":"access_denied"}
        try:
            value = _body(fields)
        except (ValueError,RecursionError):
            return 400, {"state":"invalid_request"}

        def current():
            return owner if authorized() is True else None

        with self._lock:
            if current()!=owner:
                return 403, {"state":"access_denied"}
            action = value["action"]
            try:
                if action=="inventory":
                    self._clear(owner)
                    result = self._planner.inventory(value["first"],value["last"])
                    if current()!=owner:
                        return 403, {"state":"access_denied"}
                    from .manual_history_coverage import parallel_history_coverage
                    parallel=parallel_history_coverage(self._planner._root,
                        tuple(row.day for row in result.days),authorized=lambda:current()==owner)
                    if current()!=owner:
                        return 403, {"state":"access_denied"}
                    return 200, {**asdict(result),"selected_days":[],"execution_available":False,
                                 "execution_hold":_BLOCKER,"parallel_history":parallel}
                if action=="preview":
                    self._clear(owner)
                    review = self._planner.preview(tuple(value["days"]),tuple(value["kinds"]),
                        owner=current,quiescent=quiescent)
                    self._offer = (owner,review)
                    return 200, {**asdict(review),"execution_available":False,"execution_hold":_BLOCKER}
                if self._offer is None or (self._offer[0],self._offer[1].receipt)!=(owner,value["receipt"]):
                    return 409, {"state":"stale"}
                if action=="cancel":
                    self._clear(owner)
                    return 200, {"state":"cancelled"}
                if action.startswith("backup_"):
                    if self._backups is None or quiescent() is not True:
                        return 409, {"state":"not_ready"}
                    preview=self._planner.inspect(value["receipt"],owner=current,quiescent=quiescent)
                    if action=="backup_choices":
                        return 200,{"backup_choices":self._backups.list(preview,owner,authorized=authorized)}
                    if action=="backup_select":
                        return 200,self._backups.select(preview,value["backup_id"],owner,
                                                        authorized=authorized,quiescent=quiescent)
                    return 200,self._backups.acknowledge(preview,value["backup_receipt"],owner,
                        authorized=authorized,execution_available=self._can_execute(preview))
                offer=self._offer[1]
                if self._can_execute(offer):
                    self._offer=None
                    try:
                        preview=self._planner.inspect(value["receipt"],owner=current,quiescent=quiescent)
                        days,kinds=tuple(value["days"]),tuple(value["kinds"])
                        if value["approved"] is not True or (days,kinds)!=(preview.days,preview.kinds):
                            raise PlanRejected("final approval did not match the exact preview")
                        proof=self._backups.take_approved(preview,owner,authorized=authorized)
                        rows=self._candidate.execute(self._planner,preview.receipt,days,kinds,proof=proof,
                                                     owner=current,quiescent=quiescent,approved=True)
                        if tuple((row.day,row.kind) for row in rows)!=tuple((day,kind) for day in days for kind in kinds):
                            return 409,{"state":"unconfirmed","execution_available":False}
                        if all(row.status=="completed" for row in rows):
                            return 200,{"state":"completed","results":[asdict(row) for row in rows]}
                        state="unconfirmed" if any(row.status=="unconfirmed" for row in rows) else "blocked"
                        return 409,{"state":state,"results":[asdict(row) for row in rows],"execution_available":False}
                    finally:
                        self._planner.cancel(offer.receipt,owner=owner)
                        self._clear_backup()
                self._clear_backup()
                self._offer = None
                self._planner._consume_for_execution(value["receipt"],tuple(value["days"]),tuple(value["kinds"]),
                    owner=current,quiescent=quiescent,approved=value["approved"])
                # No production native pinned writer, backup/protection or raw
                # retirement authority has been installed. The receipt never
                # becomes a job or an automatic-deletion permission.
                return 409, {"state":"blocked","execution_hold":_BLOCKER}
            except PlanRejected:
                if current()!=owner:
                    return 403, {"state":"access_denied"}
                return 409, {"state":"stale" if action=="approve" else "not_ready"}

    def _clear(self, owner):
        if self._offer is not None and self._offer[0]==owner:
            self._planner.cancel(self._offer[1].receipt,owner=owner)
            self._offer = None
            self._clear_backup()

    def _clear_backup(self):
        if self._backups is not None:
            self._backups.clear()

    def _can_execute(self,review):
        return self._backups is not None and self._candidate is not None and self._candidate.available(review) is True
