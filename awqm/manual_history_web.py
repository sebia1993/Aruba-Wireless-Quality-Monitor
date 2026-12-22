"""Local-only history inventory and deliberately no-write review endpoint."""
from dataclasses import asdict
from threading import Lock
import json

from .manual_history_plan import ManualHistoryPlanner, PlanRejected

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
            "approve":{"action","receipt","days","kinds","approved"}}
    action = value.get("action")
    if type(action) is not str or keys.get(action)!=value.keys():
        raise ValueError
    if action in ("cancel","approve") and (type(value["receipt"]) is not str or len(value["receipt"])!=43):
        raise ValueError
    if action in ("preview","approve") and not all(type(value[x]) is list for x in ("days","kinds")):
        raise ValueError
    return value


class ManualHistoryReview:
    def __init__(self, planner):
        if type(planner) is not ManualHistoryPlanner:
            raise ValueError("history inventory unavailable")
        self._planner = planner
        self._lock = Lock()
        self._offer = None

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
                    return 200, {**asdict(result),"selected_days":[],"execution_available":False,
                                 "execution_hold":_BLOCKER}
                if action=="preview":
                    self._clear(owner)
                    review = self._planner.preview(tuple(value["days"]),tuple(value["kinds"]),
                        owner=current,quiescent=quiescent)
                    self._offer = (owner,review.receipt)
                    return 200, {**asdict(review),"execution_available":False,"execution_hold":_BLOCKER}
                if self._offer!=(owner,value["receipt"]):
                    return 409, {"state":"stale"}
                if action=="cancel":
                    self._clear(owner)
                    return 200, {"state":"cancelled"}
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
            self._planner.cancel(self._offer[1],owner=owner)
            self._offer = None
