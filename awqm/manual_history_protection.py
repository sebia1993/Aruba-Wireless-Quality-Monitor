"""Conservative, exact saved-point and operator/incident exclusion evidence.

Only one closed monthly aggregate is considered. Unknown data layouts or any
unclassified dependency fail closed. This read-only proof is not an HTTP grant
and does not replace holding stabilized native evidence throughout a mutation.
"""
from dataclasses import dataclass,field
from time import monotonic,time
from hashlib import sha256
from pathlib import Path
import json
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
# These are independent, retained operator/presentation metadata. They are
# never deletion targets, and existing files become deny-write/delete pins.
# The three temporal operator ledgers remain mandatory native proof members.
_PINNABLE_METADATA=frozenset(("interests.db","maintenance.json","hourly-rf-v2.db","association.db","investigation-history-v1.db"))
_CONTROL_LEDGER="control/control-ledger.db"
_CONTROL_TABLES=frozenset(("control_meta","control_journal","control_actions",
                          "control_locks","control_audit_mirror"))


def _dependency_path(state,live,name):
    # The only non-collection member is a fixed relative constant.
    return state/_CONTROL_LEDGER if name==_CONTROL_LEDGER else live/name


def _control_members(state, facts):
    expected={"control-ledger.db"} if _CONTROL_LEDGER in dict(facts) else set()
    return {path.name for path in (state/"control").iterdir()}==expected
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


def _disjoint_modern_history(db,name,days):
    """A parallel store may be pinned unchanged only if none of the selected
    dates intersects its actual evidence. Do not claim deletion of its rows.
    """
    if type(days) is not tuple or not 1<=len(days)<=31:
        raise PlanRejected("modern history selection unavailable")
    windows=tuple((day_start(day),day_start(day)+86400) for day in days)
    if name=="association.db":
        if _tables(db)!={"association_segments"}:
            raise PlanRejected("unknown association history schema")
        bad=db.execute("SELECT 1 FROM association_segments WHERE typeof(first_at)!='integer' OR "
                       "typeof(last_at)!='integer' OR first_at<0 OR last_at<first_at LIMIT 1").fetchone()
        if bad or any(db.execute("SELECT 1 FROM association_segments WHERE first_at<? AND last_at>=? LIMIT 1",
                                  (end,start)).fetchone() for start,end in windows):
            raise PlanRejected("selected dates intersect association history")
        return
    tables={"rf_hourly_meta","rf_hourly_v2","rf_5m_v2","rf_seen_samples_v2","rf_frame_stats_v2"}
    if (_tables(db)!=tables or db.execute("SELECT value FROM rf_hourly_meta WHERE key='schema_version'").fetchone()!=("2",)):
        raise PlanRejected("unknown hourly RF history schema")
    fields={
        "rf_hourly_v2":(("hour_start","day_start"),("first_valid_at","last_valid_at","cur_streak_start","cur_streak_last")),
        "rf_5m_v2":(("bucket_start",),()),
        "rf_seen_samples_v2":(("observed_at",),()),
        "rf_frame_stats_v2":(("hour_start","frame_ts"),()),
    }
    for table,(required,optional) in fields.items():
        # Fixed schema identifiers, never selected from caller, and SQLite
        # progress handler bounds malformed/large scans.
        for field in required+optional:
            malformed=f"typeof({field})!='integer' OR {field}<0"
            if field in optional:
                malformed=f"{field} IS NOT NULL AND ({malformed})"
            if db.execute(f"SELECT 1 FROM {table} WHERE {malformed} LIMIT 1").fetchone():
                raise PlanRejected("unverified modern history timestamp")
            if any(db.execute(f"SELECT 1 FROM {table} WHERE {field}>=? AND {field}<? LIMIT 1",
                              bounds).fetchone() for bounds in windows):
                raise PlanRejected("selected dates intersect modern RF history")
        if table=="rf_hourly_v2":
            for first,last in (("first_valid_at","last_valid_at"),("cur_streak_start","cur_streak_last")):
                if db.execute(f"SELECT 1 FROM {table} WHERE ({first} IS NULL)!=({last} IS NULL) OR {last}<{first} LIMIT 1").fetchone():
                    raise PlanRejected("unverified modern history interval")
                if any(db.execute(f"SELECT 1 FROM {table} WHERE {first}<? AND {last}>=? LIMIT 1",
                                  (end,start)).fetchone() for start,end in windows):
                    raise PlanRejected("selected dates intersect modern RF interval")


def _independent_metadata(path, before, *, deadline, authorized, days):
    if path.name=="interests.db":
        from .user_interests import verify_schema
        with _read(path,deadline,authorized) as db:
            tables=_tables(db)
            allowed={"user_interests","interest_key","physical_ap_interests",
                     "physical_ap_aliases","dashboard_versions"}
            if not {"user_interests"}<=tables<=allowed:
                raise PlanRejected("unreviewed independent interest schema")
            verify_schema(db)
            if "dashboard_versions" in tables:
                db.execute("SELECT scope,version FROM dashboard_versions LIMIT 0")
    elif path.name in ("association.db","hourly-rf-v2.db"):
        with _read(path,deadline,authorized) as db:
            _disjoint_modern_history(db,path.name,days)
    elif path.name=="investigation-history-v1.db":
        from .investigation_history_archive import verify_investigation_projection
        verify_investigation_projection(path,allowed=authorized)
        # The read-only selected-point archive is never an implicit deletion
        # target. Hold dates intersecting its evidence; leave source intact.
        with _read(path,deadline,authorized) as db:
            for day in days:
                start=day_start(day);end=start+86400
                for table,fields in (("historical_incidents",("first_auto_utc","recorded_at","updated_at",
                        "observed_recovered_at","service_recovered_at")),("historical_jobs",("started_at","finished_at"))):
                    for field in fields:
                        if db.execute(f"SELECT 1 FROM {table} WHERE {field}>=? AND {field}<? LIMIT 1",
                                      (start,end)).fetchone():
                            raise PlanRejected("selected dates intersect restored investigation archive")
    elif path.name=="maintenance.json":
        if not 0<before[2]<=256*1024 or authorized() is not True:
            raise PlanRejected("maintenance metadata unverified")
        from .manual_history_evidence import _unique
        with path.open("rb") as stream:
            payload=stream.read(256*1024+1)
        document=json.loads(payload.decode("utf-8-sig"),object_pairs_hook=_unique)
        if len(payload)!=before[2] or type(document) is not dict:
            raise PlanRejected("maintenance metadata unverified")
        # Reuse the strict finite serialization boundary from Maintenance.
        json.dumps(document,ensure_ascii=False,allow_nan=False).encode("utf-8")
    else:
        raise PlanRejected("unknown independent metadata")
    if _closed_file(path)!=before or authorized() is not True:
        raise PlanRejected("independent metadata changed")


def _operator_dependencies(db,name,tables):
    if name=="ap-focus.db":
        _empty(db,tables-{"ap_location"})
        # The sole independent AP location table maps a fingerprint to a
        # label, never a date or observation key. Only admit the actual
        # application schema, not an arbitrary table with that name.
        if db.execute("SELECT 1 FROM ap_location LIMIT 1").fetchone():
            columns=db.execute("PRAGMA table_xinfo(ap_location)").fetchall()
            if [c[1:] for c in columns]!=[("fingerprint","TEXT",0,None,1,0),
                                           ("location","TEXT",1,None,0,0)]:
                raise PlanRejected("unknown independent location schema")
        return
    _empty(db,tables)


def _ledger_evidence(state,live,authorized,*,days=(),modern_target=None,retired_raw=False):
    if modern_target is not None:
        from .manual_history_modern_evidence import BoundModernEvidence
        if (type(modern_target) is not BoundModernEvidence or modern_target.state!=state
                or modern_target.live!=live or modern_target.selection.days!=days
                or modern_target.selection.live_stamp!=_closed_file(live/"hourly-rf-v2.db")):
            raise PlanRejected("modern target evidence mismatch")
    deadline=monotonic()+3
    children=tuple(sorted(p.name for p in live.iterdir()))
    if len(children)>10000:
        raise PlanRejected("storage inventory exceeds protection review")
    if any(name!="core.db" and name not in _OPTIONAL_DATA and name not in _PINNABLE_METADATA and not DAY.fullmatch(name)
           and not MONTH.fullmatch(name) for name in children):
        raise PlanRejected("unreviewed collection data present")
    # An initialized but unused control ledger is not a date dependency.
    # Verify its exact empty genesis and preserve it as a native pinned
    # read-only member. Any action, journal, audit, pending restore or
    # unfamiliar file remains a hard hold.
    control=state/"control"
    control_fact=None
    if control.exists() or control.is_symlink():
        _canonical_root(control)
        members={p.name for p in control.iterdir()}
        if members not in (set(),{"control-ledger.db"}):
            raise PlanRejected("control history or unknown control files present")
        if members:
            path=state/_CONTROL_LEDGER
            stamp=_closed_file(path)
            if stamp is None:
                raise PlanRejected("control proof unavailable")
            from .control_ledger import CONTROL_SCHEMA_VERSION
            with _read(path,deadline,authorized) as db:
                if _tables(db)!=_CONTROL_TABLES:
                    raise PlanRejected("unknown control schema")
                _empty(db,_CONTROL_TABLES-{"control_meta"})
                meta=dict(db.execute("SELECT key,value FROM control_meta"))
                import re
                identity=meta.pop("installation_id",None)
                if (meta!={"schema_version":str(CONTROL_SCHEMA_VERSION),"restore_pending":"0",
                           "last_seq":"0","last_hash":"GENESIS"}
                        or not isinstance(identity,str) or not re.fullmatch("[a-f0-9]{32}",identity)):
                    raise PlanRejected("control history present")
            if _closed_file(path)!=stamp:
                raise PlanRejected("control evidence changed")
            control_fact=(_CONTROL_LEDGER,stamp)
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
        if retired_raw:
            from .manual_history_evidence import _retired,exact_empty_raw_fact
            for day in days:
                name=f"radio_{day}.db"
                raw=live/name
                if _closed_file(raw) is None:continue
                if _retired(db,day) is None:raise PlanRejected("selected raw shard is not retired")
                observations.append((name,exact_empty_raw_fact(raw,deadline,authorized)))
    for name,tables in _OPTIONAL_DATA.items():
        path=live/name
        before=_closed_file(path)
        observations.append((name,before))
        if before is None:
            continue
        with _read(path,deadline,authorized) as db:
            if _tables(db)!=tables:
                raise PlanRejected("unreviewed operator ledger schema")
            _operator_dependencies(db,name,tables)
    for name in sorted(_PINNABLE_METADATA.intersection(children)):
        path=live/name
        before=_closed_file(path)
        if before is None:
            raise PlanRejected("independent metadata missing")
        if name=="hourly-rf-v2.db" and modern_target is not None:
            from .manual_history_modern_evidence import _schema,_windows,_validate_boundaries
            with _read(path,deadline,authorized) as db:
                _schema(db)
                _validate_boundaries(db,_windows(days))
        else:
            _independent_metadata(path,before,deadline=deadline,authorized=authorized,days=days)
        observations.append((name,before))
    if control_fact:
        observations.append(control_fact)
    facts=tuple(observations)
    if (monotonic()>=deadline or authorized() is not True
            or tuple(sorted(p.name for p in live.iterdir()))!=children
            or control.exists() and not _control_members(state,facts)
            or any(_closed_file(_dependency_path(state,live,name))!=before for name,before in facts)):
        raise PlanRejected("live protection evidence changed")
    return children,facts


def _backup_binding(backup,name,authorized,*,aggregate_state=None):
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
    if aggregate_state is not None:
        from .storage_locations import desktop_backup_binding
        manifest=json.loads(first)
        # Legacy unbound snapshots remain subject to the existing exact
        # local-root/ACL/byte proof; never accept an explicitly foreign or
        # Service-owned saved point as if it were the Desktop owner's.
        if ("service_binding" in manifest or "desktop_binding" in manifest
                and manifest["desktop_binding"]!=desktop_backup_binding(aggregate_state)):
            raise PlanRejected("aggregate backup owner changed")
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
                    or _backup_binding(self.backup,self.file_name,self._authorized,aggregate_state=self.state)!=self.binding[0]
                    or _ledger_evidence(self.state,self.live,self._authorized,days=plan.days,retired_raw=True)!=self.binding[1]):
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
        proof_bundle=_backup_binding(backup,name,allowed,aggregate_state=state)
        ledger=_ledger_evidence(state,live,allowed,days=plan.days,retired_raw=True)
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
