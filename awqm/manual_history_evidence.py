"""Read-only, independently derived aggregate protection observations.

The caller must already hold owner and quiescence gates. These facts are not
a writer token; non-Radio ledgers and production native pinning remain outside
this narrow observation boundary.
"""
from contextlib import closing
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from time import monotonic
import json
import sqlite3

from .maintenance import verify
from .manual_history_execution import _schema
from .manual_history_plan import PlanRejected, _canonical_root, _date, _stamp
from .retention import EVIDENCE_TABLES, _has_tables, _incident_evidence
from .storage import AGG_COLUMNS, DAY, MONTH, day_start

_BACKUP_MAX_FILES = 256
_BACKUP_MAX_BYTES = 256 * 1024**2
_MANIFEST_MAX = 256 * 1024


@dataclass(frozen=True, slots=True)
class AggregateProtectionObservations:
    exact_backup: bool = False
    no_pending: bool = False
    no_rebuild: bool = False
    no_rf_dependency: bool = False
    # Not a DayProtection: this narrow evidence must never stand in for
    # absence of dependencies in AP Hang, focus history and control ledgers.


def _unique(pairs):
    values=dict(pairs)
    if len(values)!=len(pairs):
        raise PlanRejected("duplicate backup manifest keys")
    return values


def _closed_file(path):
    if any(_stamp(path.with_name(path.name+suffix)) is not None for suffix in ("-wal","-shm","-journal")):
        raise PlanRejected("unconfirmed SQLite snapshot")
    return _stamp(path)


def _bundle(root, required, authorized):
    if authorized() is not True:
        raise PlanRejected("inspection authorization changed")
    manifest=root/"manifest.json"
    first=_stamp(manifest)
    if first is None or not 0<first[2]<=_MANIFEST_MAX:
        raise PlanRejected("backup manifest unavailable")
    with manifest.open("rb") as f:
        raw=f.read(_MANIFEST_MAX+1)
    if len(raw)!=first[2]:
        raise PlanRejected("backup manifest changed")
    document=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique)
    if type(document) is not dict or document.get("include_aggregates") is not True:
        raise PlanRejected("aggregate backup unavailable")
    names=document.get("files")
    if (type(names) is not list or not 1<=len(names)<=_BACKUP_MAX_FILES
            or any(type(n) is not str or not (n in ("core.db","interests.db","web-audit.db","hourly-rf-v2.db","investigation-history-v1.db")
                    or DAY.fullmatch(n) or MONTH.fullmatch(n)) for n in names)
            or len(set(names))!=len(names) or not {"core.db",required}<=set(names)):
        raise PlanRejected("unreviewed aggregate backup members")
    stamps=tuple((name,_closed_file(root/name)) for name in names)
    if any(stamp is None for _,stamp in stamps) or sum(stamp[2] for _,stamp in stamps)>_BACKUP_MAX_BYTES:
        raise PlanRejected("backup readback exceeds bounded review")
    if _stamp(manifest)!=first or authorized() is not True or verify(root)!=document:
        raise PlanRejected("backup verification changed")
    return first,stamps


def _read(path, deadline, authorized):
    db=sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True,timeout=0)
    db.set_progress_handler(lambda: monotonic()>=deadline or authorized() is not True,1000)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
    except BaseException:
        db.close()
        raise
    return closing(db)


def _retired(core,day):
    row=core.execute("SELECT revision,completed_revision,raw_count,retired FROM aggregate_manifest WHERE day=?",
                     (day,)).fetchone()
    if (row is None or len(row)!=4 or any(type(item) is not int for item in row)
            or row[0]!=row[1] or row[2]<0 or row[3]!=1):
        return None
    return row


def exact_empty_raw_fact(raw,deadline,authorized):
    """Recognize only a closed, empty, exact-schema retired raw shard."""
    from .manual_history_raw_review import _raw_schema
    before=_closed_file(raw)
    if before is None:return None
    with _read(raw,deadline,authorized) as db:
        if _raw_schema(db) and db.execute("SELECT 1 FROM radio_client_basis_v1 LIMIT 1").fetchone():
            return None
        if db.execute("SELECT 1 FROM radio_raw LIMIT 1").fetchone() is not None:
            raise PlanRejected("retired raw shard is not empty")
    if authorized() is not True or monotonic()>=deadline or _closed_file(raw)!=before:
        raise PlanRejected("retired raw evidence changed")
    return before


def inspect_aggregate_deletion_evidence(live, backup, day, kind, *, expected_rows, authorized):
    """Verify this exact selected slice and independently check RF dependencies.

    Authorization is a trusted callback from a held caller gate, not supplied
    from HTTP/selection. Failure or churn yields no positive evidence.
    """
    try:
        _date(day)
        if (kind not in ("five_minute","hourly") or type(expected_rows) is not int
                or not 0<expected_rows<=250000 or not callable(authorized) or authorized() is not True):
            return AggregateProtectionObservations()
        live, live_id = _canonical_root(Path(live))
        backup, backup_id = _canonical_root(Path(backup))
        if live_id==backup_id or live in backup.parents or backup in live.parents:
            return AggregateProtectionObservations()
        label="5m" if kind=="five_minute" else "1h"
        file=f"radio_{label}_{day[:6]}.db"
        raw=live/f"radio_{day}.db"
        core_path=live/"core.db"
        data_path=live/file
        protected_paths=(core_path,data_path,raw)
        stamps=tuple(_closed_file(p) for p in protected_paths)
        if any(item is None for item in stamps[:2]):
            return AggregateProtectionObservations()
        backup_manifest, backup_stamps=_bundle(backup,file,authorized)
        deadline=monotonic()+5
        columns=",".join(AGG_COLUMNS)
        query=(f"SELECT {columns} FROM radio_aggregate WHERE bucket>=? AND bucket<? "
               "ORDER BY bucket,radio_id,epoch,band,channel,source")
        start=day_start(day)
        bounds=(start,start+86400)
        with (_read(core_path,deadline,authorized) as core,
              _read(backup/"core.db",deadline,authorized) as saved_core,
              _read(data_path,deadline,authorized) as data,
              _read(backup/file,deadline,authorized) as saved_data):
            _schema(data)
            _schema(saved_data)
            state=_retired(core,day)
            saved_state=_retired(saved_core,day)
            no_pending=(core.execute("SELECT 1 FROM pending LIMIT 1").fetchone() is None)
            no_rebuild=False
            if state is not None:
                no_rebuild=(stamps[-1] is None or
                    exact_empty_raw_fact(raw,deadline,authorized)==stamps[-1])
            count=0
            different=False
            missing=object()
            for left,right in zip_longest(data.execute(query,bounds),saved_data.execute(query,bounds),
                                          fillvalue=missing):
                count+=1
                if (left==missing or right==missing or left!=right or count>expected_rows
                        or monotonic()>=deadline or authorized() is not True):
                    different=True
                    break
            exact=not different and count==expected_rows and state is not None and state==saved_state
            no_rf=False
            if _has_tables(core,EVIDENCE_TABLES) and _has_tables(saved_core,EVIDENCE_TABLES):
                overlaps=core.execute("SELECT 1 FROM rf_incidents WHERE first_at<? AND last_at>=? LIMIT 1",
                                      (bounds[1],bounds[0])).fetchone()
                no_rf=overlaps is None and _incident_evidence(core,saved_core,*bounds) is None
        if (authorized() is not True or monotonic()>=deadline
                or _canonical_root(live)!=(live,live_id) or _canonical_root(backup)!=(backup,backup_id)
                or tuple(_closed_file(p) for p in protected_paths)!=stamps
                or _stamp(backup/"manifest.json")!=backup_manifest
                or tuple((name,_closed_file(backup/name)) for name,_ in backup_stamps)!=backup_stamps):
            return AggregateProtectionObservations()
        return AggregateProtectionObservations(exact,no_pending,no_rebuild,no_rf)
    except (PlanRejected,sqlite3.Error,OSError,ValueError,TypeError,RecursionError):
        return AggregateProtectionObservations()
