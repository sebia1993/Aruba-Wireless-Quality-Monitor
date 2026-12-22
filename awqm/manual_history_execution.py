"""Explicit, guarded day-level aggregate deletion; no routes or scheduled callers.

The caller owns exclusive storage/collector quiescence and supplies pinned
connections and fresh evidence for deadline, downstream evidence, no rebuild,
pending work and verified backup. There is deliberately no default writer.
"""
from dataclasses import dataclass
import sqlite3

from .manual_history_plan import ManualHistoryPlanner, PlanRejected, _stamp
from .storage import AGG_COLUMNS, day_start

_MONTHLY = {"five_minute": "5m", "hourly": "1h"}
_SCHEMA = [("index","sqlite_autoindex_radio_aggregate_1","radio_aggregate"),
           ("table","radio_aggregate","radio_aggregate")]
_PARTITION = "radio_aggregate"
_LIMIT = 12000


@dataclass(frozen=True, slots=True)
class DayProtection:
    """Evidence decisions from the caller's held, same-plan protection guard."""
    unprotected: bool
    no_pending: bool
    no_incident_dependency: bool
    exact_backup_verified: bool
    no_rebuild: bool


@dataclass(frozen=True, slots=True)
class AggregateDayResult:
    day: str
    kind: str
    status: str
    deleted_rows: int | None
    reclaim_bytes: int | None = None


def _approved(proof):
    return (type(proof) is DayProtection and proof.unprotected is True
            and proof.no_pending is True and proof.no_incident_dependency is True
            and proof.exact_backup_verified is True and proof.no_rebuild is True)


def _schema(db,schema="main"):
    import re
    if type(schema) is not str or not re.fullmatch(r"main|rf[1-9]",schema):
        raise PlanRejected("unreviewed aggregate alias")
    objects = {tuple(row) for row in db.execute(
        f"SELECT type,name,tbl_name FROM {schema}.sqlite_schema ORDER BY type,name")}
    cols = [tuple(row) for row in db.execute(f"PRAGMA {schema}.table_xinfo(radio_aggregate)")]
    baseline=set(_SCHEMA)
    lookup=("index","idx_aggregate_radio_time","radio_aggregate")
    if (objects not in (baseline,baseline|{lookup}) or tuple(row[1] for row in cols) != AGG_COLUMNS
            or any(row[6] != 0 for row in cols)
            or tuple(row[1] for row in sorted((row for row in cols if row[5]), key=lambda row:row[5]))
               != ("bucket","radio_id","epoch","band","channel","source")):
        raise PlanRejected("unreviewed aggregate schema")
    if lookup in objects:
        columns=tuple(r[2] for r in db.execute(f"PRAGMA {schema}.index_info(idx_aggregate_radio_time)"))
        shape=tuple(tuple(r[2:]) for r in db.execute(f"PRAGMA {schema}.index_list(radio_aggregate)")
                    if r[1]==lookup[1])
        if columns!=("radio_id","bucket") or shape!=((0,"c",0),):
            raise PlanRejected("unreviewed aggregate lookup index")


def _delete_day(db, start, expected, active, validate_protection):
    if type(db) is not sqlite3.Connection or db.in_transaction or active() is not True:
        raise PlanRejected("history writer not isolated")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA synchronous=FULL")
    if str(db.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "delete":
        raise PlanRejected("aggregate writer requires standalone rollback journal")
    remaining = _LIMIT

    def bound():
        nonlocal remaining
        remaining -= 1
        return remaining <= 0 or active() is not True or 0

    db.set_progress_handler(bound, 1000)
    try:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        limit = (start,start+86400)
        actual = db.execute("SELECT COUNT(*) FROM radio_aggregate WHERE bucket>=? AND bucket<?",limit).fetchone()[0]
        if actual != expected:
            raise PlanRejected("approved day count changed")
        if not _approved(validate_protection()) or active() is not True:
            db.rollback()
            return "protected",0

        def authorizer(op, tbl, col, schema, triggering):
            if schema == "main" and triggering is None and tbl == _PARTITION:
                if op == sqlite3.SQLITE_READ and col == "bucket" or op == sqlite3.SQLITE_DELETE:
                    return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(authorizer)
        try:
            removed = db.execute("DELETE FROM radio_aggregate WHERE bucket>=? AND bucket<?",limit).rowcount
        finally:
            db.set_authorizer(None)
        if (removed != expected or active() is not True
                or db.execute("SELECT 1 FROM radio_aggregate WHERE bucket>=? AND bucket<? LIMIT 1",limit).fetchone()):
            raise PlanRejected("aggregate deletion verification failed")
        try:
            db.commit()
        except (sqlite3.Error,OSError):
            # Commit failures must not be classified as a definitive rollback.
            return "unconfirmed",None
        return "completed",removed
    finally:
        db.set_progress_handler(None, 0)
        if db.in_transaction:
            db.rollback()


def execute_approved_aggregate_days(planner, receipt, days, kinds, *, owner,
                                   quiescent, approved, guard, connect, protection):
    """Consume exactly one plan and attempt each explicitly selected date/kind.

    The guard must pin exact native files for the complete transaction and
    return a revocation probe. `connect` is a context-managed pinned SQLite
    writer; `protection` returns new evidence while the transaction is held.
    A guard or writer mapping is not built from user request data.
    """
    if (type(planner) is not ManualHistoryPlanner
            or not all(callable(x) for x in (owner,quiescent,guard,connect,protection))):
        raise PlanRejected("history execution guard unavailable")
    plan, manifest, identity = planner._consume_for_execution(
        receipt,days,kinds,owner=owner,quiescent=quiescent,approved=approved)
    if any(kind not in _MONTHLY for kind in plan.kinds):
        raise PlanRejected("raw retirement not supported by aggregate executor")
    root = planner._root
    root_id, files, counts = manifest
    expected = dict(files)
    work = [(row.day, kind, f"radio_{_MONTHLY[kind]}_{row.day[:6]}.db",
             getattr(row,kind+"_rows")) for row in counts for kind in plan.kinds]
    results = []
    touched = set()
    with guard(root,identity,file_names=tuple(sorted(expected))) as pinned:
        def active():
            return (callable(pinned) and pinned() is True and owner()==identity and quiescent() is True
                    and _stamp(root,directory=True)==root_id)

        if not active() or planner._read(plan.days,plan.kinds)[1]!=manifest:
            raise PlanRejected("approved storage changed while acquiring guard")
        for day,kind,name,count in work:
            if not count:
                results.append(AggregateDayResult(day,kind,"empty",0))
                continue
            if name in touched:
                # An ambiguous outcome on a shared DB fences later selections in that file.
                results.append(AggregateDayResult(day,kind,"blocked_prior_failure",0))
                continue
            path = root/name
            maybe_changed = False
            try:
                if not active() or _stamp(path)!=expected[name] or any(
                    _stamp(path.with_name(path.name+suffix)) is not None
                    for suffix in ("-wal","-journal","-shm")):
                    raise PlanRejected("reviewed aggregate file changed")
                with connect(root,name,day=day) as connection:
                    # Ensure a callback cannot point at any unrelated SQLite store.
                    opened = connection.execute("PRAGMA database_list").fetchall()
                    if len(opened)!=1 or opened[0][1]!="main" or opened[0][2]!=str(path):
                        raise PlanRejected("incorrect SQLite writer")
                    status, changed = _delete_day(connection,day_start(day),count,active,
                        lambda:protection(plan,day,kind,rows=count))
                    maybe_changed = status in ("completed","unconfirmed")
                if status=="completed":
                    fresh = _stamp(path)
                    if fresh is None or fresh[:2]!=expected[name][:2] or not active():
                        status,changed="unconfirmed",None
                    else:
                        expected[name]=fresh
                if status=="unconfirmed":
                    touched.add(name)
            except (PlanRejected, OSError, sqlite3.Error):
                status,changed=("unconfirmed",None) if maybe_changed else ("failed",0)
                touched.add(name)
            results.append(AggregateDayResult(day,kind,status,changed))
    return tuple(results)
