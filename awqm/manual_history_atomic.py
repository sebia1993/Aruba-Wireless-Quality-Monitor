"""Single exact monthly aggregate edit under a held operator/native lease.

The browser still cannot construct a writer or protection resolver. This
adapter is the atomic execution primitive for one known monthly aggregate,
never a raw/mixed database, with no automatic discovery/retry.
"""
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from .manual_history_execution import (
    AggregateDayResult,_MONTHLY,_PARTITION,_LIMIT,_approved,_schema,
)
from .manual_history_plan import ManualHistoryPlanner,PlanRejected,_canonical_root,_stamp
from .storage import day_start


@dataclass(frozen=True,slots=True)
class _Date:
    day: str
    start: int
    rows: int


def _count(db,item):
    return db.execute("SELECT COUNT(*) FROM radio_aggregate WHERE bucket>=? AND bucket<?",
                      (item.start,item.start+86400)).fetchone()[0]


def _delete_selected(db,selected,active,protect):
    if type(db) is not sqlite3.Connection or db.in_transaction or active() is not True:
        raise PlanRejected("history writer not isolated")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA synchronous=FULL")
    if db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
        raise PlanRejected("aggregate writer requires standalone rollback journal")
    remaining=_LIMIT
    def bound():
        nonlocal remaining
        remaining-=1
        return remaining<=0 or active() is not True
    db.set_progress_handler(bound,1000)

    def delete_authorizer(op,table,column,schema,trigger):
        if schema=="main" and trigger is None and table==_PARTITION and (
                op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_READ and column=="bucket"):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    try:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        if any(_count(db,item)!=item.rows for item in selected):
            raise PlanRejected("reviewed aggregate count changed")
        if active() is not True or not all(_approved(protect(item)) for item in selected):
            return "protected"
        db.set_authorizer(delete_authorizer)
        try:
            for item in selected:
                if active() is not True:
                    raise PlanRejected("aggregate authority changed")
                result=db.execute("DELETE FROM radio_aggregate WHERE bucket>=? AND bucket<?",
                                  (item.start,item.start+86400))
                if result.rowcount!=item.rows:
                    raise PlanRejected("reviewed aggregate count changed")
        finally:
            db.set_authorizer(None)
        if active() is not True or any(_count(db,item)!=0 for item in selected):
            raise PlanRejected("aggregate deletion verification failed")
        try:
            db.commit()
        except (OSError,sqlite3.Error):
            return "unconfirmed"
        return "completed"
    finally:
        db.set_progress_handler(None,0)
        if db.in_transaction:
            db.rollback()


def execute_atomic_aggregate_selection(planner,receipt,days,kinds,*,owner,quiescent,
                                       approved,guard,protection):
    """Require every selected day to pass before any change in one transaction.

    `guard` returns a trusted held writer (e.g. Windows Desktop aggregate
    lease) and `protection` evaluates independent current evidence. Neither
    is accepted from HTTP fields.
    """
    if (type(planner) is not ManualHistoryPlanner
            or not all(callable(x) for x in (owner,quiescent,guard,protection))):
        raise PlanRejected("aggregate execution guard unavailable")
    plan,manifest,identity=planner._consume_for_execution(
        receipt,days,kinds,owner=owner,quiescent=quiescent,approved=approved)
    if (len(plan.kinds)!=1 or plan.kinds[0] not in _MONTHLY
            or len({day[:6] for day in plan.days})!=1):
        raise PlanRejected("one kind and one monthly aggregate required")
    kind=plan.kinds[0]
    month=plan.days[0][:6]
    file=f"radio_{_MONTHLY[kind]}_{month}.db"
    root,root_identity=_canonical_root(planner._root)
    expected_root,inventory,counts=manifest
    if (root_identity!=expected_root or len(inventory)!=1
            or inventory[0][0]!=file or inventory[0][1] is None):
        raise PlanRejected("reviewed monthly aggregate missing")
    expected=inventory[0][1]
    path=root/file
    selected=tuple(_Date(row.day,day_start(row.day),getattr(row,kind+"_rows")) for row in counts)
    if not selected or any(type(item.rows) is not int or not 1<=item.rows<=250000 for item in selected):
        raise PlanRejected("no confirmed rows for one or more selected days")

    def report(status):
        return tuple(AggregateDayResult(item.day,kind,status,
            item.rows if status=="completed" else None if status=="unconfirmed" else 0) for item in selected)

    observed="not_started"
    try:
        with guard(root,identity,file_name=file) as lease:
            def active():
                return (lease.active() is True and owner()==identity and quiescent() is True
                        and _canonical_root(planner._root)==(root,root_identity)
                        and _stamp(path)[:2]==expected[:2])

            def protect(item):
                return protection(plan,item.day,kind,rows=item.rows)

            if not active() or planner._read(plan.days,plan.kinds)[1]!=manifest:
                raise PlanRejected("reviewed aggregate changed")
            if not all(_approved(protect(item)) for item in selected):
                return report("protected")
            if not active() or _stamp(path)!=expected or any(
                _stamp(path.with_name(path.name+suffix)) is not None for suffix in ("-wal","-shm","-journal")):
                raise PlanRejected("reviewed aggregate changed")
            with lease.connect(root,file,day=selected[0].day) as db:
                found=db.execute("PRAGMA database_list").fetchall()
                if (len(found)!=1 or found[0][1]!="main"
                        or Path(found[0][2]).resolve(strict=True)!=path):
                    raise PlanRejected("incorrect SQLite writer")
                observed=_delete_selected(db,selected,active,protect)
            if observed=="completed" and not active():
                return report("unconfirmed")
        return report(observed)
    except (OSError,PlanRejected,sqlite3.Error):
        return report("unconfirmed" if observed in ("completed","unconfirmed") else "failed")


def execute_windows_desktop_atomic_aggregate(planner,receipt,days,kinds,*,state,owner,expected_sid,
                                            quiescent,approved,protection):
    """Bind the atomic executor to required Windows Desktop native locks.

    Caller still needs a real complete protection resolver independently of
    the route. This function is not itself authorization or a default writer.
    """
    from .windows_manual_history_lease import windows_desktop_aggregate_lease

    def guard(root,identity,*,file_name):
        return windows_desktop_aggregate_lease(state,root,expected_sid,
            file_names=(file_name,),authorized=lambda:owner()==identity,quiescent=quiescent)

    return execute_atomic_aggregate_selection(planner,receipt,days,kinds,owner=owner,
        quiescent=quiescent,approved=approved,guard=guard,protection=protection)


# SQLite's default maximum is ten attached databases. Bound the total below
# it so every operation is one disk-backed rollback-journal transaction.
_MULTI_SHARDS = 10
_MULTI_ROWS = 500000


@dataclass(frozen=True,slots=True)
class _ShardDay:
    day: str
    kind: str
    name: str
    start: int
    rows: int


def _aggregate_members(days,kinds):
    if not kinds or any(kind not in _MONTHLY for kind in kinds):
        raise PlanRejected("selected raw or unknown history is not an aggregate")
    names=tuple(sorted({f"radio_{_MONTHLY[kind]}_{day[:6]}.db" for day in days for kind in kinds}))
    if not 1<=len(names)<=_MULTI_SHARDS:
        raise PlanRejected("too many monthly aggregate shards")
    return names


def _delete_across_shards(db,root,names,selected,active,protect):
    if type(db) is not sqlite3.Connection or db.in_transaction or active() is not True:
        raise PlanRejected("history writer not isolated")
    if len(db.execute("PRAGMA database_list").fetchall())!=1:
        raise PlanRejected("pre-attached aggregate writer")
    schemas={name:("main" if i==0 else f"rf{i}") for i,name in enumerate(names)}
    db.execute("PRAGMA trusted_schema=OFF")
    for name,schema in tuple(schemas.items())[1:]:
        if active() is not True:
            raise PlanRejected("aggregate authority changed")
        db.execute(f"ATTACH DATABASE ? AS {schema}",((root/name).as_uri()+"?mode=rw",))
    found=db.execute("PRAGMA database_list").fetchall()
    if {schema:Path(file).resolve(strict=True) for _,schema,file in found if file} != {
        shape:root/name for name,shape in schemas.items()
    } or len(found)!=len(names):
        raise PlanRejected("unreviewed attached writer membership")
    # SQLite guarantees atomic changes across ATTACHed databases when main
    # lives on disk and participants use durable rollback journals, not WAL.
    for schema in schemas.values():
        if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()!=("delete",):
            raise PlanRejected("all aggregate shards require DELETE journals")
        db.execute(f"PRAGMA {schema}.synchronous=FULL")
        if db.execute(f"PRAGMA {schema}.synchronous").fetchone()!=(2,):
            raise PlanRejected("aggregate durability mode unavailable")
    remaining=_LIMIT
    def bound():
        nonlocal remaining
        remaining-=1
        return remaining<=0 or active() is not True

    def count(item):
        table=f'{schemas[item.name]}.radio_aggregate'
        return db.execute(f"SELECT COUNT(*) FROM {table} WHERE bucket>=? AND bucket<?",
                          (item.start,item.start+86400)).fetchone()[0]

    allowed_schemas=frozenset(schemas.values())
    def authorizer(op,table,column,schema,trigger):
        allowed=(schema in allowed_schemas and trigger is None and table==_PARTITION
                 and (op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_READ and column=="bucket"))
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

    db.set_progress_handler(bound,1000)
    try:
        db.execute("BEGIN IMMEDIATE")
        for schema in schemas.values():
            _schema(db,schema)
        if any(count(day)!=day.rows for day in selected):
            raise PlanRejected("reviewed aggregate count changed")
        if active() is not True or not all(_approved(protect(item)) for item in selected):
            return "protected"
        db.set_authorizer(authorizer)
        try:
            for item in selected:
                if active() is not True:
                    raise PlanRejected("aggregate authority changed")
                table=f'{schemas[item.name]}.radio_aggregate'
                result=db.execute(f"DELETE FROM {table} WHERE bucket>=? AND bucket<?",
                                  (item.start,item.start+86400))
                if result.rowcount!=item.rows:
                    raise PlanRejected("reviewed aggregate count changed")
        finally:
            db.set_authorizer(None)
        if any(count(item)!=0 for item in selected) or active() is not True:
            raise PlanRejected("aggregate deletion verification failed")
        try:
            db.commit()
        except (OSError,sqlite3.Error):
            return "unconfirmed"
        return "completed"
    finally:
        db.set_progress_handler(None,0)
        if db.in_transaction:
            db.rollback()


def execute_atomic_aggregate_shards(planner,receipt,days,kinds,*,owner,quiescent,approved,guard,protection):
    """Spend one approval for all dates, or roll back every reviewed RF shard."""
    if (type(planner) is not ManualHistoryPlanner
            or not all(callable(x) for x in (owner,quiescent,guard,protection))):
        raise PlanRejected("aggregate shard guard unavailable")
    plan,manifest,identity=planner._consume_for_execution(
        receipt,days,kinds,owner=owner,quiescent=quiescent,approved=approved)
    names=_aggregate_members(plan.days,plan.kinds)
    root,root_identity=_canonical_root(planner._root)
    expected_root,inventory,counts=manifest
    expected=dict(inventory)
    if (root_identity!=expected_root or tuple(sorted(expected))!=names
            or len(expected)!=len(inventory) or any(stamp is None for stamp in expected.values())):
        raise PlanRejected("reviewed aggregate shard unavailable")
    selected=tuple(_ShardDay(row.day,kind,f"radio_{_MONTHLY[kind]}_{row.day[:6]}.db",
                            day_start(row.day),getattr(row,kind+"_rows"))
                   for row in counts for kind in plan.kinds)
    if (not selected or any(type(item.rows) is not int or not 0<item.rows<=250000 for item in selected)
            or sum(item.rows for item in selected)>_MULTI_ROWS):
        raise PlanRejected("confirmed aggregate rows unavailable or excessive")

    def report(status):
        return tuple(AggregateDayResult(item.day,item.kind,status,
            item.rows if status=="completed" else None if status=="unconfirmed" else 0) for item in selected)
    def closed():
        return not any(_stamp(root/(name+suffix)) is not None
                       for name in names for suffix in ("-wal","-shm","-journal"))
    outcome="not_started"
    try:
        with guard(root,identity,file_names=names) as lease:
            def active():
                return (lease.active() is True and owner()==identity and quiescent() is True
                        and _canonical_root(planner._root)==(root,root_identity)
                        and all(_stamp(root/name)[:2]==expected[name][:2] for name in names))
            def protect(item):
                return protection(plan,item.day,item.kind,rows=item.rows)

            if not active() or planner._read(plan.days,plan.kinds)[1]!=manifest or not closed():
                raise PlanRejected("reviewed aggregate shards changed")
            if not all(_approved(protect(item)) for item in selected):
                return report("protected")
            if not active() or not closed() or any(_stamp(root/n)!=expected[n] for n in names):
                raise PlanRejected("reviewed aggregate shards changed")
            first=next(item for item in selected if item.name==names[0])
            with lease.connect(root,names[0],day=first.day) as db:
                outcome=_delete_across_shards(db,root,names,selected,active,protect)
            if outcome=="completed" and (not active() or not closed()):
                return report("unconfirmed")
        return report(outcome)
    except (OSError,PlanRejected,sqlite3.Error,TypeError):
        return report("unconfirmed" if outcome in ("completed","unconfirmed") else "failed")
