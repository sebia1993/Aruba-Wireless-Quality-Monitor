"""Read-only selected modern RF slice evidence; NOT deletion authorization.

The held writer must separately bind verified backup manifest/owner, exact
native lease, incident/association evidence, and one-time consent. Until that
path exists, this proof alone cannot make a date selectable or mutate a DB.
"""
from dataclasses import dataclass,field
from hashlib import sha256
import json
from itertools import zip_longest
from pathlib import Path
from time import monotonic
import sqlite3

from .manual_history_plan import PlanRejected,_canonical_root,_date
from .manual_history_evidence import _closed_file,_read
from .storage import day_start

_FILE="hourly-rf-v2.db"
_PARTITIONS=(("rf_hourly_v2","hour_start"),("rf_5m_v2","bucket_start"),
             ("rf_seen_samples_v2","observed_at"),("rf_frame_stats_v2","frame_ts"))
_TABLES={"rf_hourly_meta",*(table for table,_ in _PARTITIONS)}
_LIMIT=250000


@dataclass(frozen=True,slots=True)
class ModernEvidence:
    days:tuple
    counts:tuple
    live_stamp:tuple=field(repr=False)
    backup_stamp:tuple=field(repr=False)


def _schema(db):
    objects=db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
    if ({name for kind,name,_,_ in objects if kind=="table"}!=_TABLES
            or any(kind not in ("table","index") or table not in _TABLES for kind,_,table,_ in objects)
            or db.execute("SELECT value FROM rf_hourly_meta WHERE key='schema_version'").fetchone()!=("2",)):
        raise PlanRejected("unsupported modern RF schema")
    # Bind the complete current v2 layout, including bounds, defaults, keys
    # and official indexes. Two matching foreign schemas are not evidence.
    columns={table:db.execute(f"PRAGMA table_info({table})").fetchall() for table in _TABLES}
    signature=sha256(json.dumps([objects,columns],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if signature!="f58802b2023437de24d5971d99d48ee93fa2c412feb2ae0fab8c78c6ae9cd666":
        raise PlanRejected("unsupported modern RF layout")
    return tuple(objects)


def _windows(days):
    result=[]
    for day in days:
        t=day_start(day)
        if result and result[-1][1]==t:
            result[-1]=(result[-1][0],t+86400)
        else:
            result.append((t,t+86400))
    return result


def _validate_boundaries(db,windows):
    required={"rf_hourly_v2":("hour_start","day_start"),"rf_5m_v2":("bucket_start",),
              "rf_seen_samples_v2":("observed_at",),"rf_frame_stats_v2":("frame_ts","hour_start")}
    for table,fields in required.items():
        for field in fields:
            if db.execute(f"SELECT 1 FROM {table} WHERE typeof({field})!='integer' OR {field}<0 LIMIT 1").fetchone():
                raise PlanRejected("invalid modern partition time")
    # Fixed KST partition relationship, including exact cross-day boundaries.
    if (db.execute("SELECT 1 FROM rf_hourly_v2 WHERE hour_start%3600!=0 OR day_start!=hour_start-((hour_start+32400)%86400) LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM rf_5m_v2 WHERE bucket_start%300!=0 LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM rf_frame_stats_v2 WHERE hour_start%3600!=0 OR frame_ts<hour_start OR frame_ts>=hour_start+3600 LIMIT 1").fetchone()):
        raise PlanRejected("inconsistent modern partition boundary")
    # A retained hour may carry a streak extending into a selected day, or
    # a selected hour may carry evidence from an unselected day. Neither is
    # safely removable as an independent day without explicit reconstruction.
    for first,last in (("first_valid_at","last_valid_at"),("cur_streak_start","cur_streak_last")):
        if db.execute(f"SELECT 1 FROM rf_hourly_v2 WHERE ({first} IS NULL)!=({last} IS NULL) OR "
                      f"({first} IS NOT NULL AND (typeof({first})!='integer' OR typeof({last})!='integer' OR {first}<0 OR {last}<{first})) LIMIT 1").fetchone():
            raise PlanRejected("invalid modern evidence interval")
        for start,end in windows:
            if db.execute(f"SELECT 1 FROM rf_hourly_v2 WHERE {first}<? AND {last}>=? AND "
                          f"(hour_start<? OR hour_start>=? OR {first}<? OR {last}>=?) LIMIT 1",
                          (end,start,start,end,start,end)).fetchone():
                raise PlanRejected("modern evidence interval crosses selected dates")


def inspect_modern_rf_selection(live,backup,days,*,authorized):
    """Return only counts and sealed stamps after exact read-only comparison."""
    if (type(days) is not tuple or not 1<=len(days)<=31 or len(set(days))!=len(days)
            or tuple(sorted(days))!=days or not callable(authorized) or authorized() is not True):
        raise PlanRejected("modern evidence scope unavailable")
    for day in days:_date(day)
    live,live_id=_canonical_root(Path(live));backup,backup_id=_canonical_root(Path(backup))
    if live_id==backup_id or live in backup.parents or backup in live.parents:
        raise PlanRejected("independent modern backup unavailable")
    left,right=live/_FILE,backup/_FILE
    stamps=(_closed_file(left),_closed_file(right))
    if any(item is None for item in stamps):
        raise PlanRejected("modern files unavailable")
    deadline=monotonic()+5
    try:
        with _read(left,deadline,authorized) as a,_read(right,deadline,authorized) as b:
            if _schema(a)!=_schema(b):
                raise PlanRejected("modern backup schema changed")
            windows=_windows(days)
            _validate_boundaries(a,windows);_validate_boundaries(b,windows)
            result=[]
            remaining=_LIMIT
            missing=object()
            for day in days:
                start=day_start(day);bounds=(start,start+86400)
                counts=[]
                for table,column in _PARTITIONS:
                    names=a.execute(f"PRAGMA table_info({table})").fetchall()
                    pk=[row[1] for row in sorted((r for r in names if r[-1]),key=lambda r:r[-1])]
                    # Quote column names from verified identical schema, never
                    # interpolate caller-provided strings or accept non-identifiers.
                    if any(not isinstance(n,str) or not n.isascii() or not n.replace("_","").isalnum() for n in pk):
                        raise PlanRejected("modern key unavailable")
                    query=f"SELECT * FROM {table} WHERE {column}>=? AND {column}<? ORDER BY "+",".join(pk)
                    count=0
                    for x,y in zip_longest(a.execute(query,bounds),b.execute(query,bounds),fillvalue=missing):
                        remaining-=1
                        if (x is missing or y is missing or x!=y or remaining<0
                                or monotonic()>=deadline or authorized() is not True):
                            raise PlanRejected("selected modern backup rows differ")
                        count+=1
                    counts.append((table,count))
                result.append((day,tuple(counts)))
        if (not any(count for _,counts in result for _,count in counts)
                or authorized() is not True or monotonic()>=deadline
                or (_closed_file(left),_closed_file(right))!=stamps
                or _canonical_root(live)!=(live,live_id) or _canonical_root(backup)!=(backup,backup_id)):
            raise PlanRejected("modern evidence changed or empty")
        return ModernEvidence(days,tuple(result),*stamps)
    except sqlite3.Error as exc:
        raise PlanRejected("modern evidence unavailable") from exc

@dataclass(frozen=True,slots=True,repr=False)
class BoundModernEvidence:
    selection: ModernEvidence
    state: Path=field(repr=False)
    live: Path=field(repr=False)
    backup: Path=field(repr=False)
    roots: tuple=field(repr=False)
    manifest: tuple=field(repr=False)
    owner_identity: str=field(repr=False)


def inspect_bound_modern_rf_selection(state,backup,days,*,owner,quiescent,wall_clock=None):
    """Bind selected aggregate evidence to the exact Desktop owner and point.

    This is still read-only. Incident/association/core dependencies and
    a native held transaction must be qualified separately before deletion.
    """
    from time import time
    from .manual_history_protection import _backup_binding,_old
    from .storage_locations import desktop_backup_binding
    from .maintenance import verify
    wall_clock=wall_clock or time
    if (type(days) is not tuple or not 1<=len(days)<=31 or not callable(owner)
            or not callable(quiescent) or not callable(wall_clock) or any(not _old(day,wall_clock) for day in days)):
        raise PlanRejected("unsupported modern date selection")
    identity=owner()
    deadline=monotonic()+15
    def allowed():
        return (type(identity) is str and bool(identity) and owner()==identity
                and quiescent() is True and monotonic()<deadline)
    if not allowed():
        raise PlanRejected("modern RF Desktop owner unavailable")
    try:
        state,sid=_canonical_root(Path(state))
        live,lid=_canonical_root(state/"data")
        backup,bid=_canonical_root(Path(backup))
        parent,_=_canonical_root(state/"backup")
        if backup.parent!=parent or len({sid,lid,bid})!=3:
            raise PlanRejected("modern RF backup outside the reviewed Desktop layout")
        marker=desktop_backup_binding(state)
        manifest=_backup_binding(backup,_FILE,allowed)
        verified=verify(backup,authorized=allowed)
        if (verified.get("format")!=2 or verified.get("include_modern_rf") is not True
                or verified.get("desktop_binding")!=marker or "service_binding" in verified):
            raise PlanRejected("modern RF backup owner unavailable")
        selection=inspect_modern_rf_selection(live,backup,days,authorized=allowed)
        if (_backup_binding(backup,_FILE,allowed)!=manifest
                or desktop_backup_binding(state)!=marker
                or tuple(_canonical_root(root)[1] for root in (state,live,backup))!=(sid,lid,bid)
                or not allowed()):
            raise PlanRejected("modern RF review changed")
        return BoundModernEvidence(selection,state,live,backup,(sid,lid,bid),manifest,identity)
    except (OSError,ValueError,sqlite3.Error,TypeError,RecursionError,KeyError) as exc:
        raise PlanRejected("verified Desktop modern RF snapshot unavailable") from exc
