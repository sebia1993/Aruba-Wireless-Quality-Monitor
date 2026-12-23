"""One saved-point proof covering all selected RF shards; no writer."""
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from time import monotonic, time

from .manual_history_atomic import _aggregate_members, _MULTI_ROWS
from .manual_history_evidence import _closed_file, _read, inspect_aggregate_deletion_evidence
from .manual_history_execution import DayProtection, _MONTHLY
from .manual_history_plan import HistoryPreview, PlanRejected, _canonical_root
from .manual_history_protection import _backup_binding, _ledger_evidence, _old, build_history_protection
from .storage import day_start


@dataclass(frozen=True,slots=True,repr=False)
class MultiHistoryProtection:
    plan: HistoryPreview=field(repr=False)
    state: Path=field(repr=False)
    live: Path=field(repr=False)
    backup: Path=field(repr=False)
    root_ids: tuple=field(repr=False)
    binding: tuple=field(repr=False)
    owner_identity: str=field(repr=False)
    owner: object=field(repr=False)
    quiescent: object=field(repr=False)
    wall_clock: object=field(repr=False)
    day_rows: tuple
    file_names: tuple=field(repr=False)

    def public(self):
        return {"days":len(self.plan.days),"kinds":list(self.plan.kinds),"verified_backup":True}

    def _authorized(self):
        return self.owner()==self.owner_identity and self.quiescent() is True

    def check(self,plan,day,kind,*,rows):
        try:
            if (type(plan) is not HistoryPreview or plan!=self.plan or (day,kind,rows) not in self.day_rows
                    or type(rows) is not int or not self._authorized() or not _old(day,self.wall_clock)):
                return None
            if (tuple(_canonical_root(path)[1] for path in (self.state,self.live,self.backup))!=self.root_ids
                    or _backup_binding(self.backup,self.file_names[0],self._authorized,aggregate_state=self.state)!=self.binding[0]
                    or _ledger_evidence(self.state,self.live,self._authorized,days=plan.days,retired_raw=True)!=self.binding[1]):
                return None
            evidence=inspect_aggregate_deletion_evidence(self.live,self.backup,day,kind,
                expected_rows=rows,authorized=self._authorized)
            if (evidence.exact_backup and evidence.no_pending and evidence.no_rebuild
                    and evidence.no_rf_dependency and self._authorized()):
                return DayProtection(True,True,True,True,True)
        except (OSError,ValueError,sqlite3.Error,TypeError,RecursionError):
            pass
        return None


def build_aggregate_selection_protection(state,backup,plan,*,owner,quiescent,wall_clock=time):
    if (type(plan) is not HistoryPreview or type(plan.days) is not tuple or not 1<=len(plan.days)<=31
            or not all(callable(fn) for fn in (owner,quiescent,wall_clock))
            or any(not _old(day,wall_clock) for day in plan.days)):
        raise PlanRejected("unsupported protected aggregate preview")
    names=_aggregate_members(plan.days,plan.kinds)
    if len(names)==1:
        return build_history_protection(state,backup,plan,owner=owner,quiescent=quiescent,wall_clock=wall_clock)
    identity=owner()
    deadline=monotonic()+15
    def allowed():
        return (type(identity) is str and bool(identity) and owner()==identity
                and quiescent() is True and monotonic()<deadline)
    if not allowed():
        raise PlanRejected("history proof owner unconfirmed")
    try:
        state,sid=_canonical_root(Path(state))
        live,lid=_canonical_root(state/"data")
        backup,bid=_canonical_root(Path(backup))
        backup_root,_=_canonical_root(state/"backup")
        if backup.parent!=backup_root or len({sid,lid,bid})!=3:
            raise PlanRejected("backup is outside reviewed Desktop layout")
        saved=_backup_binding(backup,names[0],allowed,aggregate_state=state)
        if not set(names)<=set(name for name,_ in saved[0][1]):
            raise PlanRejected("one or more reviewed shards absent in selected backup")
        ledger=_ledger_evidence(state,live,allowed,days=plan.days,retired_raw=True)
        drafts={}
        for name in names:
            file=live/name
            before=_closed_file(file)
            if before is None or not allowed():
                raise PlanRejected("selected aggregate missing")
            with _read(file,deadline,allowed) as db:
                for kind in plan.kinds:
                    for day in plan.days:
                        if name!=f"radio_{_MONTHLY[kind]}_{day[:6]}.db":
                            continue
                        start=day_start(day)
                        count=db.execute("SELECT COUNT(*) FROM radio_aggregate WHERE bucket>=? AND bucket<?",
                                         (start,start+86400)).fetchone()[0]
                        drafts[day,kind]=count
            if before!=_closed_file(file):
                raise PlanRejected("reviewed aggregate changed")
        rows=tuple((day,kind,drafts[day,kind]) for day in plan.days for kind in plan.kinds)
        if (any(not 0<n<=250000 for _,_,n in rows) or sum(n for _,_,n in rows)>_MULTI_ROWS
                or plan.selected_rows_by_kind!=tuple((kind,sum(drafts[day,kind] for day in plan.days))
                                                      for kind in plan.kinds)):
            raise PlanRejected("reviewed aggregate counts changed")
        proof=MultiHistoryProtection(plan,state,live,backup,(sid,lid,bid),(saved,ledger),
                                     identity,owner,quiescent,wall_clock,rows,names)
        if not all(allowed() and proof.check(plan,day,kind,rows=count) is not None for day,kind,count in rows):
            raise PlanRejected("complete planned backup evidence unavailable")
        return proof
    except (OSError,ValueError,sqlite3.Error,TypeError,RecursionError,KeyError):
        raise PlanRejected("complete planned backup evidence unavailable") from None
