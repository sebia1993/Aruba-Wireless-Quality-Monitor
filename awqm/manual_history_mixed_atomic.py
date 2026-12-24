"""Private joint modern/legacy RF rollback-journal transaction primitive.

No route, backup approval or native lease is created here. The caller must
hold the exact owner, all reviewed files, backup and independent dependencies.
A mixed deletion must not be split into separate commits.
"""
from pathlib import Path
from time import monotonic
import sqlite3

from .manual_history_atomic import _ShardDay, _MULTI_ROWS
from .manual_history_execution import _schema as legacy_schema, _MONTHLY
from .manual_history_modern_evidence import (
    ModernEvidence, _FILE, _PARTITIONS, _schema as modern_schema,
    _windows, _validate_boundaries,
)
from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected, _canonical_root
from .storage import day_start


def delete_mixed_modern_legacy(db, root, modern, *, legacy_stamps, legacy_rows, active, protect):
    """Delete exact reviewed partitions together; rollback all on any drift."""
    if (type(db) is not sqlite3.Connection or db.in_transaction
            or type(modern) is not ModernEvidence or active() is not True
            or type(legacy_rows) is not tuple or not legacy_rows
            or type(legacy_stamps) is not tuple):
        raise PlanRejected("mixed writer not isolated")
    root, root_id = _canonical_root(Path(root))
    if (not modern.days or len(modern.days)>31 or tuple(sorted(set(modern.days)))!=modern.days
            or tuple(day for day, _ in modern.counts)!=modern.days):
        raise PlanRejected("invalid mixed selection")
    legacy = {}
    for row in legacy_rows:
        if (type(row) is not _ShardDay or row.day not in modern.days or row.kind not in _MONTHLY
                or row.name != f"radio_{_MONTHLY[row.kind]}_{row.day[:6]}.db"
                or row.start != day_start(row.day) or type(row.rows) is not int or row.rows<0
                or (row.day,row.kind) in legacy):
            raise PlanRejected("invalid reviewed legacy partition")
        legacy[row.day,row.kind]=row
    names=tuple(sorted({row.name for row in legacy_rows}))
    # Every reviewed file must cover all selected dates in its month,
    # including explicit zero rows. No unnoticed partial-date plan.
    provided={(row.day,row.kind) for row in legacy_rows}
    required={(day,row.kind) for row in legacy_rows for day in modern.days
              if day[:6]==row.day[:6]}
    if provided!=required:
        raise PlanRejected("incomplete reviewed legacy date matrix")
    if (not 1<=len(names)<=9 or tuple(name for name,_ in legacy_stamps)!=names
            or any(stamp is None or _closed_file(root/name)!=stamp for name,stamp in legacy_stamps)
            or _closed_file(root/_FILE)!=modern.live_stamp):
        raise PlanRejected("mixed reviewed files changed")
    found=db.execute("PRAGMA database_list").fetchall()
    if len(found)!=1 or found[0][1]!="main" or Path(found[0][2]).resolve(strict=True)!=root/_FILE:
        raise PlanRejected("mixed primary writer changed")
    schemas={name:f"rf{i}" for i,name in enumerate(names,1)}
    selected=[]
    for day,counts in modern.counts:
        if tuple(t for t,_ in counts)!=tuple(t for t,_ in _PARTITIONS):
            raise PlanRejected("modern partitions not fully reviewed")
        for (table,column),(_,count) in zip(_PARTITIONS,counts):
            if type(count) is not int or count<0:raise PlanRejected("invalid modern count")
            selected.append(("main",table,column,day_start(day),count))
    selected.extend((schemas[r.name],"radio_aggregate","bucket",r.start,r.rows) for r in legacy_rows)
    if (not 0<sum(x[-1] for x in selected)<=_MULTI_ROWS
            or not any(x[-1] for x in selected if x[0]=="main")
            or not any(x[-1] for x in selected if x[0]!="main")):
        raise PlanRejected("mixed selected row limit or missing evidence")
    identities={name:stamp[:2] for name,stamp in ((_FILE,modern.live_stamp),*legacy_stamps)}
    from .manual_history_plan import _stamp
    def permitted():
        return (active() is True and _canonical_root(root)==(root,root_id)
                and all((_stamp(root/name) or ())[:2]==identity for name,identity in identities.items()))
    db.execute("PRAGMA trusted_schema=OFF")
    for name,schema in schemas.items():
        if not permitted():raise PlanRejected("mixed lease changed")
        db.execute(f"ATTACH DATABASE ? AS {schema}",((root/name).as_uri()+"?mode=rw",))
    found=db.execute("PRAGMA database_list").fetchall()
    expected={"main":root/_FILE,**{alias:root/name for name,alias in schemas.items()}}
    if len(found)!=len(expected) or {alias:Path(file).resolve(strict=True) for _,alias,file in found}!=expected:
        raise PlanRejected("mixed writer membership changed")
    for schema in expected:
        if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()!=("delete",):
            raise PlanRejected("all mixed writers require rollback journals")
        db.execute(f"PRAGMA {schema}.synchronous=FULL")
        if db.execute(f"PRAGMA {schema}.synchronous").fetchone()!=(2,):
            raise PlanRejected("mixed writer durability unavailable")
    allowed={(schema,table):column for schema,table,column,_,_ in selected}
    def authorizer(op,table,column,schema,trigger):
        return sqlite3.SQLITE_OK if (trigger is None and (schema,table) in allowed
            and (op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_READ and column==allowed[schema,table])) else sqlite3.SQLITE_DENY
    def count(item):
        schema,table,column,start,_=item
        return db.execute(f"SELECT count(*) FROM {schema}.{table} WHERE {column}>=? AND {column}<?",
                          (start,start+86400)).fetchone()[0]
    deadline=monotonic()+15
    db.set_progress_handler(lambda: monotonic()>=deadline or active() is not True,1000)
    try:
        db.execute("BEGIN IMMEDIATE")
        modern_schema(db);_validate_boundaries(db,_windows(modern.days))
        for schema in schemas.values():legacy_schema(db,schema)
        if not permitted() or any(count(item)!=item[-1] for item in selected):
            raise PlanRejected("mixed reviewed counts changed")
        if protect() is not True or not permitted():return "protected"
        db.set_authorizer(authorizer)
        try:
            for schema,table,column,start,rows in selected:
                if not permitted():raise PlanRejected("mixed lease lost")
                cursor=db.execute(f"DELETE FROM {schema}.{table} WHERE {column}>=? AND {column}<?",
                                  (start,start+86400))
                if cursor.rowcount!=rows:raise PlanRejected("mixed reviewed count changed")
        finally:db.set_authorizer(None)
        if not permitted() or any(count(item)!=0 for item in selected):
            raise PlanRejected("mixed deletion verification failed")
        try:db.commit()
        except (OSError,sqlite3.Error):return "unconfirmed"
        return "completed"
    finally:
        db.set_progress_handler(None,0)
        if db.in_transaction:db.rollback()
