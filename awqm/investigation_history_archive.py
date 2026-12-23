"""Portable read-only Hang history, structurally separate from dispatch authority.

Only typed anonymous observations and terminal state/time relationships leave
the source. No operator text, network identifier, commands, approval, or raw
payload is projected. Never use this database to populate the live queue.
"""
from contextlib import closing, contextmanager
from pathlib import Path
from datetime import datetime
from hashlib import sha256
import re
import os
import sqlite3
from time import monotonic

from .hang_investigation import SYMPTOM_TYPES, TERMINAL_JOB_STATES

ARCHIVE_NAME="investigation-history-v1.db"
_MAX_ROWS=100000
_MAX_SECONDS=120
_MAX_TIMESTAMP=253402214399
_INC_COLUMNS=("incident_id","physical_ap_id","ap_name","owner_wlc_id","owner_wlc_ip","origin",
    "channel","symptom_type","suspect_level","state","ap_up","first_auto_utc","first_report_utc",
    "recorded_at","updated_at","observed_recovered_at","service_recovered_at",
    "service_impact_confirmed","passive_quality","note","evidence_json")
_JOB_COLUMNS=("job_id","approval_id","idempotency_key","incident_id","physical_ap_id","ap_name",
    "owner_wlc_id","owner_wlc_ip","commands_json","actor","state","approved_at","queue_deadline",
    "exec_limit_seconds","started_at","finished_at","reason","result_json")
_PASSIVE=frozenset(("UNKNOWN","OBSERVED","SUSPECTED","STRONG_SUSPECTED","UNOBSERVABLE"))
_INC_STATE=frozenset(("OPEN","OPEN_MANUAL","RECOVERED_CONFIRMED"))
_SCHEMA={
    "history_point":("version","created_at","binding_sha256"),
    "historical_incidents":("no","origin","symptom_type","state","ap_up","first_auto_utc",
        "recorded_at","updated_at","observed_recovered_at","service_recovered_at",
        "service_impact_confirmed","passive_quality"),
    "historical_jobs":("no","incident_no","state","started_at","finished_at"),
}


def _guard(allowed):
    when=monotonic()+_MAX_SECONDS
    def check():
        if allowed() is not True or monotonic()>when:
            raise PermissionError("investigation point owner or deadline changed")
    return check


def _schema(db,columns):
    db.execute("PRAGMA trusted_schema=OFF")
    objects=db.execute("SELECT type,name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall()
    if {n for t,n in objects if t=="table"}!=set(columns) or any(t not in ("table","index") for t,n in objects):
        raise ValueError("unrecognized investigation schema")
    for table,fields in columns.items():
        if tuple(r[1] for r in db.execute("PRAGMA table_xinfo("+table+")"))!=fields:
            raise ValueError("unrecognized investigation fields")


def _stamp(path):
    from .storage_locations import _data_stat
    try:return _data_stat(path.lstat())[0]
    except FileNotFoundError:return None


def _when(value,nullable=True):
    if value is None and nullable:return
    if type(value) is not int or not 0<=value<_MAX_TIMESTAMP:
        raise ValueError("invalid investigation timestamp")


def _inc(row):
    no,origin,symptom,state,up,auto,recorded,updated,observed,recovered,impact,passive=row
    if (type(no) is not int or no<1 or origin not in ("auto","manual") or symptom not in SYMPTOM_TYPES
            or state not in _INC_STATE or (up is not None and (type(up) is not int or up not in (0,1)))
            or type(impact) is not int or impact not in (0,1) or passive not in _PASSIVE):
        raise ValueError("unknown investigation observation")
    for v in (auto,observed,recovered):_when(v)
    _when(recorded,False);_when(updated,False)


def _job(row):
    no,incident,state,started,finished=row
    if type(no) is not int or no<1 or type(incident) is not int or incident<1 or state not in TERMINAL_JOB_STATES:
        raise ValueError("active or unknown investigation job")
    _when(started);_when(finished)


class _Capture:
    def __init__(self,source,check,identity,db,version):
        self.source,self.check,self.identity,self.db,self.version=source,check,identity,db,version
        self.written=False

    def stable(self):
        self.check()
        if (_stamp(self.source)!=self.identity or self.identity is None and any(
                os.path.lexists(str(self.source)+leaf) for leaf in ("-wal","-shm","-journal"))):
            raise ValueError("investigation source changed")
        if self.db is not None and self.db.execute("PRAGMA data_version").fetchone()!=(self.version,):
            raise ValueError("investigation changed during backup point")

    def write(self,destination,*,created_at,binding):
        point=_point(created_at,binding)
        if self.written:raise ValueError("investigation projection already written")
        self.stable()
        if self.db is None:
            self.written=True
            return False
        target=Path(destination)
        # Caller owns a fresh private stage. No overwrite or original write.
        with os.fdopen(os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb"):pass
        try:
            with closing(sqlite3.connect(target)) as out:
                out.executescript("""
                    PRAGMA trusted_schema=OFF;
                    PRAGMA foreign_keys=ON;
                    PRAGMA synchronous=FULL;
                    CREATE TABLE history_point(version INTEGER NOT NULL,created_at TEXT NOT NULL,binding_sha256 TEXT NOT NULL);
                    CREATE TABLE historical_incidents(no INTEGER PRIMARY KEY, origin TEXT NOT NULL,
                     symptom_type TEXT NOT NULL,state TEXT NOT NULL,ap_up INTEGER,first_auto_utc INTEGER,
                     recorded_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,observed_recovered_at INTEGER,
                     service_recovered_at INTEGER,service_impact_confirmed INTEGER NOT NULL,passive_quality TEXT NOT NULL);
                    CREATE TABLE historical_jobs(no INTEGER PRIMARY KEY,incident_no INTEGER NOT NULL
                     REFERENCES historical_incidents(no),state TEXT NOT NULL,started_at INTEGER,finished_at INTEGER);
                """)
                out.execute("INSERT INTO history_point VALUES(?,?,?)",point)
                # Identifiers used solely to connect source rows in memory;
                # exported keys are anonymous and meaningful only in this point.
                links={}
                for ix,row in enumerate(self.db.execute("""SELECT incident_id,origin,symptom_type,state,ap_up,
                        first_auto_utc,recorded_at,updated_at,observed_recovered_at,service_recovered_at,
                        service_impact_confirmed,passive_quality FROM hang_incidents_v15
                        ORDER BY recorded_at,incident_id"""),1):
                    if ix>_MAX_ROWS:raise ValueError("investigation point row bound")
                    self.check()
                    if not isinstance(row[0],str) or not 1<=len(row[0])<=128:raise ValueError("invalid source link")
                    links[row[0]]=ix; value=(ix,*row[1:]);_inc(value)
                    out.execute("INSERT INTO historical_incidents VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",value)
                for ix,row in enumerate(self.db.execute("""SELECT incident_id,state,started_at,finished_at
                        FROM hang_investigations ORDER BY approved_at,job_id"""),1):
                    if ix>_MAX_ROWS:raise ValueError("investigation point row bound")
                    self.check()
                    if row[0] not in links:raise ValueError("unresolved investigation relationship")
                    value=(ix,links[row[0]],*row[1:]);_job(value)
                    out.execute("INSERT INTO historical_jobs VALUES(?,?,?,?,?)",value)
                out.commit()
            self.stable()
            verify_investigation_projection(target,allowed=lambda:(self.check() is None),created_at=created_at,binding=binding)
            self.written=True
            return True
        except Exception:
            target.unlink(missing_ok=True)
            raise


@contextmanager
def capture_investigation_projection(source,*,allowed):
    source=Path(source).absolute()
    check=_guard(allowed);check()
    identity=_stamp(source)
    if identity is None:
        if any(os.path.lexists(str(source)+leaf) for leaf in ("-wal","-shm","-journal")):
            raise ValueError("investigation sidecar without source")
        cap=_Capture(source,check,None,None,None)
        yield cap
        cap.stable()
        return
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.set_progress_handler(lambda:0 if (check() is None) else 1,65536)
        version=db.execute("PRAGMA data_version").fetchone()[0]
        # A stable committed snapshot; concurrent writes are detected on the
        # same connection before and after the core snapshot and projection.
        _schema(db,{"hang_incidents_v15":_INC_COLUMNS,"hang_investigations":_JOB_COLUMNS})
        if db.execute("SELECT 1 FROM hang_investigations WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
            raise ValueError("active investigation blocks portable point")
        cap=_Capture(source,check,identity,db,version)
        cap.stable()
        yield cap
        cap.stable()


def _point(created_at,binding):
    if (type(created_at) is not str or not 1<=len(created_at)<=48 or
            type(binding) is not str or not re.fullmatch(r"(desktop|service)-v1:[0-9a-f]{64}",binding)):
        raise ValueError("invalid investigation point binding")
    stamp=datetime.fromisoformat(created_at)
    if stamp.utcoffset() is None or not 0<stamp.timestamp()<_MAX_TIMESTAMP:
        raise ValueError("invalid investigation point timestamp")
    return (1,created_at,sha256(binding.encode("ascii")).hexdigest())


def verify_investigation_projection(path,*,allowed,created_at=None,binding=None,include_rows=False):
    path=Path(path).absolute();check=_guard(allowed);check()
    from .storage_locations import _data_stat
    before=_data_stat(path.lstat())
    if before[1]>64*1024*1024 or any(os.path.lexists(str(path)+leaf)
            for leaf in ("-journal","-wal","-shm")):
        raise ValueError("investigation archive size or closure invalid")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        db.set_progress_handler(lambda:0 if (check() is None) else 1,65536)
        _schema(db,_SCHEMA)
        rows=db.execute("SELECT version,created_at,binding_sha256 FROM history_point LIMIT 2").fetchall()
        if len(rows)!=1:raise ValueError("investigation point metadata unavailable")
        version,stamp,digest=rows[0]
        if (type(version) is not int or version!=1 or type(stamp) is not str or not 1<=len(stamp)<=48
                or type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}",digest)):
            raise ValueError("investigation point metadata invalid")
        at=datetime.fromisoformat(stamp)
        if at.utcoffset() is None or not 0<at.timestamp()<_MAX_TIMESTAMP:
            raise ValueError("investigation point timestamp invalid")
        if binding is not None or created_at is not None:
            if binding is None or _point(created_at or stamp,binding)!=rows[0]:
                raise ValueError("investigation point ownership mismatch")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
            raise ValueError("investigation point integrity invalid")
        counts={"created_at":stamp}
        for table,verify,key in (("historical_incidents",_inc,"incidents"),("historical_jobs",_job,"terminal_jobs")):
            count=0
            for count,row in enumerate(db.execute("SELECT * FROM "+table+" ORDER BY no"),1):
                if count>_MAX_ROWS or row[0]!=count:raise ValueError("investigation archive row bound")
                check();verify(row)
            counts[key]=count
        if db.execute("""SELECT 1 FROM historical_jobs j LEFT JOIN historical_incidents i
                      ON i.no=j.incident_no WHERE i.no IS NULL LIMIT 1""").fetchone():
            raise ValueError("unresolved historical relationship")
        if include_rows is True:
            # A bounded, sanitized display-only sample. These anonymous
            # keys never address the live AP/incident or investigation API.
            counts["recent_incidents"]=[dict(zip(("number","origin","symptom_type","state","ap_up",
                "updated_at","service_impact_confirmed","passive_quality","terminal_jobs"),row))
                for row in db.execute("""WITH recent AS MATERIALIZED (
                    SELECT * FROM historical_incidents ORDER BY updated_at DESC,no DESC LIMIT 20)
                    SELECT i.no,i.origin,i.symptom_type,i.state,i.ap_up,i.updated_at,
                    i.service_impact_confirmed,i.passive_quality,
                    (SELECT COUNT(*) FROM historical_jobs j WHERE j.incident_no=i.no)
                    FROM recent i ORDER BY i.updated_at DESC,i.no DESC""")]
            counts["recent_jobs"]=[dict(zip(("number","incident_number","state","started_at","finished_at"),row))
                for row in db.execute("""SELECT no,incident_no,state,started_at,finished_at FROM historical_jobs
                    ORDER BY finished_at DESC,no DESC LIMIT 20""")]
    check()
    if _data_stat(path.lstat())!=before:raise ValueError("investigation archive changed")
    return counts
