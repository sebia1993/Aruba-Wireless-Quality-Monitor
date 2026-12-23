"""Complete proof for independently selectable modern RF data, read-only.

A selected date with any legacy/raw/core, association or operator evidence
is deliberately not admitted to the standalone modern writer. Mixed dates
require the separately qualified all-store atomic route.
"""
from dataclasses import dataclass,field
from time import monotonic,time
import sqlite3

from .manual_history_modern_evidence import BoundModernEvidence,inspect_bound_modern_rf_selection
from .manual_history_protection import _ledger_evidence,_dependency_path
from .manual_history_evidence import _closed_file,_read
from .manual_history_plan import PlanRejected,_canonical_root
from .storage import DAY,MONTH,day_start

def _exclusive_legacy(bound,authorized,*,mixed=False):
    """Prove selected modern dates are not shared with older stores."""
    from .manual_history_execution import _schema as aggregate_schema
    from .manual_history_raw_review import _raw_schema
    live=bound.live
    windows=tuple((day_start(day),day_start(day)+86400) for day in bound.selection.days)
    deadline=monotonic()+5
    names=tuple(sorted(p.name for p in live.iterdir()))
    facts=[]
    reviewed=[]
    retired_days=set()
    core=live/"core.db"
    stamp=_closed_file(core)
    if stamp is None:raise PlanRejected("core evidence unavailable")
    def no_intersection(db,table,column):
        if db.execute(f"SELECT 1 FROM {table} WHERE typeof({column})!='integer' OR {column}<0 LIMIT 1").fetchone():
            raise PlanRejected("history timestamp unavailable")
        if any(db.execute(f"SELECT 1 FROM {table} WHERE {column}>=? AND {column}<? LIMIT 1",bounds).fetchone()
               for bounds in windows):
            raise PlanRejected("selected modern dates overlap other history")
    with _read(core,deadline,authorized) as db:
        if db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise PlanRejected("pending writes prevent modern history review")
        for day in bound.selection.days:
            if db.execute("SELECT 1 FROM aggregate_manifest WHERE day=? LIMIT 1",(day,)).fetchone():
                from .manual_history_evidence import _retired
                if not mixed or _retired(db,day) is None:
                    raise PlanRejected("selected dates have legacy rebuild evidence")
                retired_days.add(day)
        for table in ("latest","radio_client_provenance_v1","radio_quality_latest","radio_quality_events"):
            no_intersection(db,table,"observed_at")
        if any(db.execute("SELECT 1 FROM rf_incidents WHERE first_at<? AND last_at>=? LIMIT 1",(end,start)).fetchone()
               for start,end in windows):
            raise PlanRejected("selected dates overlap RF incident evidence")
    if _closed_file(core)!=stamp:
        raise PlanRejected("core evidence changed")
    for name in names:
        if not (DAY.fullmatch(name) or MONTH.fullmatch(name)):
            continue
        path=live/name
        before=_closed_file(path)
        if before is None:raise PlanRejected("legacy evidence unavailable")
        with _read(path,deadline,authorized) as db:
            if DAY.fullmatch(name):
                _raw_schema(db);no_intersection(db,"radio_raw","observed_at")
            else:
                aggregate_schema(db)
                if not mixed:
                    no_intersection(db,"radio_aggregate","bucket")
                else:
                    from .manual_history_atomic import _ShardDay
                    from .manual_history_execution import _MONTHLY
                    if db.execute("SELECT 1 FROM radio_aggregate WHERE typeof(bucket)!='integer' OR bucket<0 LIMIT 1").fetchone():
                        raise PlanRejected("legacy history timestamp unavailable")
                    kind=next((k for k,tag in _MONTHLY.items() if name.startswith(f"radio_{tag}_")),None)
                    candidates=[]
                    for day in bound.selection.days:
                        start=day_start(day)
                        count=db.execute("SELECT count(*) FROM radio_aggregate WHERE bucket>=? AND bucket<?",(start,start+86400)).fetchone()[0]
                        if name!=f"radio_{_MONTHLY[kind]}_{day[:6]}.db":
                            if count: raise PlanRejected("foreign legacy month")
                            continue
                        candidates.append(_ShardDay(day,kind,name,start,count))
                    if any(row.rows for row in candidates):
                        reviewed.extend(candidates)
        if _closed_file(path)!=before:
            raise PlanRejected("legacy evidence changed")
        facts.append((name,before))
    if (authorized() is not True or monotonic()>=deadline or
            names!=tuple(sorted(p.name for p in live.iterdir()))):
        raise PlanRejected("legacy review changed")
    if mixed:
        from .manual_history_evidence import inspect_aggregate_deletion_evidence
        positive={row.day for row in reviewed if row.rows}
        if not reviewed or positive!=retired_days:
            raise PlanRejected("mixed legacy retirement evidence differs")
        for row in reviewed:
            if row.rows:
                evidence=inspect_aggregate_deletion_evidence(live,bound.backup,row.day,row.kind,
                     expected_rows=row.rows,authorized=authorized)
                if not (evidence.exact_backup and evidence.no_pending and evidence.no_rebuild and evidence.no_rf_dependency):
                    raise PlanRejected("mixed legacy backup or dependency differs")
        if not authorized() or any(_closed_file(live/name)!=stamp for name,stamp in facts):
            raise PlanRejected("mixed legacy evidence changed")
        return tuple(facts),tuple(reviewed)
    return tuple(facts)

@dataclass(frozen=True,slots=True,repr=False)
class ModernHistoryProtection:
    bound:BoundModernEvidence
    inventory:tuple=field(repr=False)
    dependencies:tuple=field(repr=False)
    owner:object=field(repr=False)
    quiescent:object=field(repr=False)
    wall_clock:object=field(repr=False)

    def current(self):
        try:
            fresh=build_modern_history_protection(self.bound.state,self.bound.backup,
                self.bound.selection.days,owner=self.owner,quiescent=self.quiescent,wall_clock=self.wall_clock)
            return (fresh.bound==self.bound and fresh.inventory==self.inventory
                    and fresh.dependencies==self.dependencies)
        except (OSError,ValueError,sqlite3.Error,RuntimeError,TypeError):
            return False

def build_modern_history_protection(state,backup,days,*,owner,quiescent,wall_clock=time):
    bound=inspect_bound_modern_rf_selection(state,backup,days,owner=owner,
                       quiescent=quiescent,wall_clock=wall_clock)
    def allowed():
        return owner()==bound.owner_identity and quiescent() is True
    try:
        inventory,dependencies=_ledger_evidence(bound.state,bound.live,allowed,days=days,modern_target=bound)
        legacy=_exclusive_legacy(bound,allowed)
        combined=tuple(sorted((*dependencies,*legacy)))
        if (not allowed() or _ledger_evidence(bound.state,bound.live,allowed,days=days,modern_target=bound)!=(inventory,dependencies)
            or any(_closed_file(_dependency_path(bound.state,bound.live,name))!=stamp for name,stamp in combined)):
            raise PlanRejected("modern-only protection changed")
        return ModernHistoryProtection(bound,inventory,combined,owner,quiescent,wall_clock)
    except (OSError,ValueError,sqlite3.Error,TypeError,RuntimeError,RecursionError) as exc:
        raise PlanRejected("complete modern-only protection unavailable") from exc

@dataclass(frozen=True,slots=True,repr=False)
class ModernHistorySelectionProof:
    plan:object
    protection:ModernHistoryProtection

    def public(self):
        return {"verified_backup":True,"selected_rows_by_kind":self.plan.selected_rows_by_kind,
                "actual_reclaimed_bytes":None,"modern_only":True}


def build_modern_selection_protection(state,backup,plan,*,owner,quiescent):
    from .manual_history_plan import HistoryPreview
    if type(plan) is not HistoryPreview or plan.kinds!=("modern_rf",):
        raise PlanRejected("exact modern-only plan required")
    protected=build_modern_history_protection(state,backup,plan.days,owner=owner,quiescent=quiescent)
    counts=protected.bound.selection.counts
    total=sum(count for _,rows in counts for _,count in rows)
    if (tuple(day for day,_ in counts)!=plan.days
            or any(not any(count for _,count in rows) for _,rows in counts)
            or plan.selected_rows_by_kind!=(("modern_rf",total),)):
        raise PlanRejected("modern backup differs from reviewed selection")
    return ModernHistorySelectionProof(plan,protected)
