"""Conservative, exact saved-point and operator/incident exclusion evidence.

Only one closed monthly aggregate is considered. Unknown data layouts or any
unclassified dependency fail closed. This read-only proof is not an HTTP grant
and does not replace holding stabilized native evidence throughout a mutation.
"""
from dataclasses import dataclass,field
from time import monotonic,time
from hashlib import sha256
from pathlib import Path
import sqlite3

from .ap_stability_store import TABLES as STABILITY_TABLES
from .manual_history_evidence import (
    _MANIFEST_MAX,_bundle,_closed_file,_read,inspect_aggregate_deletion_evidence,
)
from .manual_history_execution import DayProtection,_MONTHLY
from .manual_history_plan import HistoryPreview,PlanRejected,_canonical_root,_date,_stamp
from .retention import EVIDENCE_TABLES
from .storage import DAY,MONTH,day_for,day_start

_BASE=frozenset(("metadata","latest","pending","radio_client_provenance_v1","aggregate_manifest",
                 "radio_quality_latest",*EVIDENCE_TABLES))
_OPTIONAL_CORE=frozenset(("rf_common_incidents","rf_common_incident_children","hang_ap_state",
    "hang_incidents","hang_events","hang_operator_actions",
    *("ap_stability_"+name for name in STABILITY_TABLES)))
_OPTIONAL_DATA={
    "ap-focus.db":frozenset(("episode","note","ap_location")),
    "hang-investigations.sqlite3":frozenset(("hang_incidents_v15","hang_investigations")),
    "user-interventions.db":frozenset(("user_interventions",)),
}
_STAMPED_CONTROLS=("control/control-ledger.db",)
# Until aggregate-specific policy/incident references have wider coverage,
# conservatively hold the latest 30 completed KST dates.
_MIN_COMPLETE_DAYS=30


def _tables(db):
    entries=db.execute("SELECT type,name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'").fetchall()
    if any(kind not in ("index","table") for kind,_ in entries):
        raise PlanRejected("unclassified dependency schema")
    return {name for kind,name in entries if kind=="table"}


def _empty(db,tables):
    for table in tables:
        # Table names originate only from the fixed allowlist above.
        if db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
            raise PlanRejected("protected incident or operator records present")


def _ledger_evidence(state,live,authorized):
    deadline=monotonic()+3
    children=tuple(sorted(p.name for p in live.iterdir()))
    if len(children)>10000:
        raise PlanRejected("storage inventory exceeds protection review")
    if any(name!="core.db" and name not in _OPTIONAL_DATA and not DAY.fullmatch(name)
           and not MONTH.fullmatch(name) for name in children):
        raise PlanRejected("unreviewed collection data present")
    # Control ledgers are never edited/read on this narrow path. If present,
    # even an apparently unrelated retained entry must be reviewed elsewhere.
    control=state/"control"
    if control.exists() or control.is_symlink():
        _canonical_root(control)
        if any(control.iterdir()):
            raise PlanRejected("control history or unknown control files present")
    for relative in _STAMPED_CONTROLS:
        if _closed_file(state/relative) is not None:
            raise PlanRejected("control history present")
    core=live/"core.db"
    before=_closed_file(core)
    if before is None or authorized() is not True:
        raise PlanRejected("core protection evidence unavailable")
    observations=[("core.db",before)]
    with _read(core,deadline,authorized) as db:
        tables=_tables(db)
        if (not _BASE<=tables or tables-_BASE-_OPTIONAL_CORE
                or db.execute("PRAGMA user_version").fetchone()!=(1,)
                or db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()!=("diagnostic",)):
            raise PlanRejected("unknown live protection schema")
        _empty(db,tables&_OPTIONAL_CORE)
    for name,tables in _OPTIONAL_DATA.items():
        path=live/name
        before=_closed_file(path)
        observations.append((name,before))
        if before is None:
            continue
        with _read(path,deadline,authorized) as db:
            if _tables(db)!=tables:
                raise PlanRejected("unreviewed operator ledger schema")
            _empty(db,tables)
    facts=tuple(observations)
    if (monotonic()>=deadline or authorized() is not True
            or tuple(sorted(p.name for p in live.iterdir()))!=children
            or any(_closed_file(live/name)!=before for name,before in facts)):
        raise PlanRejected("live protection evidence changed")
    return children,facts


def _backup_binding(backup,name,authorized):
    path=backup/"manifest.json"
    before=_stamp(path)
    if before is None or not 0<before[2]<=_MANIFEST_MAX:
        raise PlanRejected("unreviewed backup manifest")
    with path.open("rb") as stream:
        first=stream.read(_MANIFEST_MAX+1)
    verified=_bundle(backup,name,authorized)
    with path.open("rb") as stream:
        last=stream.read(_MANIFEST_MAX+1)
    if (first!=last or len(first)!=before[2] or _stamp(path)!=before or verified[0]!=before
            or authorized() is not True):
        raise PlanRejected("reviewed backup manifest changed")
    return verified,sha256(first).hexdigest()


@dataclass(frozen=True,slots=True,repr=False)
class _HistoryProtection:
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
    file_name: str=field(repr=False)

    def public(self):
        return {"days":len(self.day_rows),"kind":self.plan.kinds[0],"verified_backup":True}

    def _authorized(self):
        return self.owner()==self.owner_identity and self.quiescent() is True

    def check(self,plan,day,kind,*,rows):
        try:
            if (type(plan) is not HistoryPreview or plan!=self.plan or (kind,)!=plan.kinds
                    or (day,rows) not in self.day_rows or type(rows) is not int
                    or not self._authorized() or not _old(day,self.wall_clock)):
                return None
            if (tuple(_canonical_root(path)[1] for path in (self.state,self.live,self.backup))!=self.root_ids
                    or _backup_binding(self.backup,self.file_name,self._authorized)!=self.binding[0]
                    or _ledger_evidence(self.state,self.live,self._authorized)!=self.binding[1]):
                return None
            evidence=inspect_aggregate_deletion_evidence(self.live,self.backup,day,kind,
                expected_rows=rows,authorized=self._authorized)
            if (not evidence.exact_backup or not evidence.no_pending or not evidence.no_rebuild
                    or not evidence.no_rf_dependency or not self._authorized()):
                return None
            return DayProtection(True,True,True,True,True)
        except (OSError,ValueError,sqlite3.Error,TypeError,RecursionError):
            return None


def _old(day,wall_clock):
    timestamp=int(wall_clock())
    floor=day_start(day_for(timestamp))-_MIN_COMPLETE_DAYS*86400
    return day_start(day)+86400<=floor


def build_history_protection(state,backup,plan,*,owner,quiescent,wall_clock=time):
    """Bind exact local-owner preview to one reviewed backup and guarded ledger state."""
    if (type(plan) is not HistoryPreview or len(plan.kinds)!=1 or plan.kinds[0] not in _MONTHLY
            or not all(callable(candidate) for candidate in (owner,quiescent,wall_clock))
            or type(plan.days) is not tuple or not 1<=len(plan.days)<=31
            or any(not _old(day,wall_clock) for day in plan.days)
            or len({(_date(day).year,_date(day).month) for day in plan.days})!=1):
        raise PlanRejected("unsupported protected aggregate preview")
    current=owner()
    def allowed():
        return type(current) is str and bool(current) and owner()==current and quiescent() is True
    if not allowed():
        raise PlanRejected("history proof owner unconfirmed")
    try:
        state,sid=_canonical_root(Path(state))
        live,lid=_canonical_root(state/"data")
        backup,bid=_canonical_root(Path(backup))
        # Narrow standard storage layout. The backup must be one existing
        # chosen point directly beneath the separate configured default root.
        backup_root,_=_canonical_root(state/"backup")
        if backup.parent!=backup_root or len({sid,lid,bid})!=3:
            raise PlanRejected("backup is outside the reviewed Desktop storage layout")
        kind=plan.kinds[0]
        name=f"radio_{_MONTHLY[kind]}_{plan.days[0][:6]}.db"
        file=(live/name)
        before=_closed_file(file)
        if before is None:
            raise PlanRejected("selected aggregate missing")
        proof_bundle=_backup_binding(backup,name,allowed)
        ledger=_ledger_evidence(state,live,allowed)
        deadline=monotonic()+4
        with _read(file,deadline,allowed) as db:
            rows=tuple((day,db.execute(
                "SELECT COUNT(*) FROM radio_aggregate WHERE bucket>=? AND bucket<?",
                (day_start(day),day_start(day)+86400)).fetchone()[0]) for day in plan.days)
        if (any(not 0<count<=250000 for _,count in rows)
                or plan.selected_rows_by_kind!=((kind,sum(count for _,count in rows)),)
                or before!=_closed_file(file) or not allowed()):
            raise PlanRejected("reviewed aggregate counts changed")
        proof=_HistoryProtection(plan,state,live,backup,(sid,lid,bid),(proof_bundle,ledger),
                                 current,owner,quiescent,wall_clock,rows,name)
        if not all(proof.check(plan,day,kind,rows=count) is not None for day,count in rows):
            raise PlanRejected("complete backup and protection evidence unavailable")
        return proof
    except (OSError,ValueError,sqlite3.Error,TypeError,RecursionError):
        raise PlanRejected("complete backup and protection evidence unavailable") from None
