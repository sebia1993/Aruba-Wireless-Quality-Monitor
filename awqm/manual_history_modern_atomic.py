"""Internal modern RF selected-day transaction primitive.

Not a route or a writer capability. A future trusted native coordinator must
hold the exact current-owner lease, independently verify backup binding and
other stores, and consume the user's explicit one-time selection approval.
"""
from pathlib import Path
from time import monotonic
import sqlite3

from .manual_history_modern_evidence import ModernEvidence, _FILE, _PARTITIONS, _schema, _windows, _validate_boundaries
from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected, _canonical_root
from .storage import day_start


def _delete_modern_selected(db, root, evidence, *, active, protect):
    """Mutate just four exact modern RF partitions, atomically or not at all.

    Both callbacks are private held coordinator checks, never HTTP input.
    This primitive deliberately cannot attach or operate on other files.
    """
    if (type(db) is not sqlite3.Connection or db.in_transaction
            or type(evidence) is not ModernEvidence or active() is not True):
        raise PlanRejected("modern writer not isolated")
    root,root_identity=_canonical_root(Path(root))
    path=root/_FILE
    found=db.execute("PRAGMA database_list").fetchall()
    if (len(found)!=1 or found[0][1]!="main" or Path(found[0][2]).resolve(strict=True)!=path
            or _closed_file(path)!=evidence.live_stamp):
        raise PlanRejected("modern reviewed writer changed")
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA journal_mode").fetchone()!=("delete",):
        raise PlanRejected("modern writer requires rollback journal")
    db.execute("PRAGMA synchronous=FULL")
    if db.execute("PRAGMA synchronous").fetchone()!=(2,):
        raise PlanRejected("modern writer durability unavailable")
    tracked=dict(_PARTITIONS)
    selected=[]
    if (not evidence.days or len(evidence.days)>31 or tuple(sorted(set(evidence.days)))!=evidence.days
            or tuple(day for day,_ in evidence.counts)!=evidence.days):
        raise PlanRejected("modern selection evidence unavailable")
    for day,counts in evidence.counts:
        if tuple(t for t,_ in counts)!=tuple(tracked):
            raise PlanRejected("modern partitions not fully reviewed")
        start=day_start(day)
        for table,count in counts:
            if type(count) is not int or count<0:
                raise PlanRejected("invalid modern selected rows")
            selected.append((table,tracked[table],start,count))
    if not 0<sum(r[-1] for r in selected)<=250000:
        raise PlanRejected("modern selected row limit")
    def permitted():
        return active() is True and _canonical_root(root)==(root,root_identity)
    def count(item):
        table,column,start,_=item
        return db.execute(f"SELECT count(*) FROM {table} WHERE {column}>=? AND {column}<?",
                          (start,start+86400)).fetchone()[0]
    deadline=monotonic()+15
    db.set_progress_handler(lambda: monotonic()>=deadline or active() is not True,1000)
    def authorizer(op,table,column,schema,trigger):
        return sqlite3.SQLITE_OK if (schema=="main" and trigger is None and table in tracked
            and (op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_READ and column==tracked[table])) else sqlite3.SQLITE_DENY
    try:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        _validate_boundaries(db,_windows(evidence.days))
        if not permitted() or any(count(item)!=item[-1] for item in selected):
            raise PlanRejected("modern selection changed before deletion")
        if protect() is not True or not permitted():
            return "protected"
        db.set_authorizer(authorizer)
        try:
            for table,column,start,expected in selected:
                if not permitted():
                    raise PlanRejected("modern deletion authority changed")
                cursor=db.execute(f"DELETE FROM {table} WHERE {column}>=? AND {column}<?",(start,start+86400))
                if cursor.rowcount!=expected:
                    raise PlanRejected("modern selected count changed")
        finally:
            db.set_authorizer(None)
        if not permitted() or any(count(item)!=0 for item in selected):
            raise PlanRejected("modern deletion verification failed")
        try:
            db.commit()
        except (OSError,sqlite3.Error):
            return "unconfirmed"
        return "completed"
    finally:
        db.set_progress_handler(None,0)
        if db.in_transaction:
            db.rollback()
