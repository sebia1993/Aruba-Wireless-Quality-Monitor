"""Read only the resettable continuity partition of the mixed registry DB.

An ordinary capsule contains opaque in-capsule ordinals and time intervals,
never raw registry bytes, device addresses, settings, notes, or authentication
material. It is review-only, not a drop-in device database or a restorable copy.
"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import monotonic

from .data_reset_fence import RecoveryRequired
from .uninstall_scope import _unique_fields

REGISTRY_HISTORY = "devices.sqlite3"
MAX_CAPSULE_BYTES = 2 * 1024 * 1024
_MAX_INTERVALS = 20_000
_MAX_TIME = 2**53 - 1
_TABLE = "management_area_windows"
_COLUMNS = (("area","TEXT",1,1,0),("slot","TEXT",1,2,0),("host","TEXT",1,3,0),
            ("lo","INTEGER",1,4,0),("hi","INTEGER",1,0,0))
_SCOPE = "management_area_continuity_only"
_FORMAT = "awqm-observation-capsule-1"


def _json(value):
    return (json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(",",":"),
                       allow_nan=False)+"\n").encode("ascii")


def decode_management_continuity(raw):
    """Validate schema, canonical encoding and body hash without using SQLite."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_CAPSULE_BYTES:
            raise RecoveryRequired()
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys()!={"format","scope","restore","intervals","sha256"}
                or value["format"]!=_FORMAT or value["scope"]!=_SCOPE or value["restore"]!="offline_review_only"):
            raise RecoveryRequired()
        rows=value["intervals"]
        if (type(rows) is not list or len(rows)>_MAX_INTERVALS
                or any(type(row) is not list or len(row)!=5 or any(type(n) is not int for n in row)
                       or not all(1<=n<=_MAX_INTERVALS for n in row[:3])
                       or not 0<=row[3]<row[4]<=_MAX_TIME for row in rows)
                or rows!=sorted(rows) or len({tuple(row[:4]) for row in rows})!=len(rows)):
            raise RecoveryRequired()
        if value["sha256"]!=sha256(_json(rows)).hexdigest() or _json(value)!=raw:
            raise RecoveryRequired()
        return value
    except (OSError, ValueError, TypeError, RecursionError):
        raise RecoveryRequired() from None


def render_management_continuity(path):
    """Caller must hold exact, quiesced native source and verify its hash."""
    deadline=monotonic()+5
    try:
        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro&immutable=1",uri=True,timeout=0)) as db:
            db.set_progress_handler(lambda: int(monotonic()>=deadline),1000)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            matches=db.execute("SELECT name,type FROM main.sqlite_schema WHERE lower(name)=?",(_TABLE,)).fetchall()
            raw=[]
            if matches:
                if (matches!=[(_TABLE,"table")] or db.execute(
                        "SELECT type,ncol FROM pragma_table_list WHERE schema='main' AND name=?",(_TABLE,)).fetchall()
                        !=[("table",5)]):
                    raise RecoveryRequired()
                columns=tuple(db.execute("SELECT name,type,\"notnull\",pk,hidden FROM pragma_table_xinfo(?, 'main')",(_TABLE,)))
                if columns!=_COLUMNS:
                    raise RecoveryRequired()
                if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='trigger' AND lower(tbl_name)=?",
                              (_TABLE,)).fetchone():
                    raise RecoveryRequired()
                allowed={col[0] for col in _COLUMNS}
                def authorize(op,name,column,schema,trigger):
                    if trigger is None and (op==sqlite3.SQLITE_SELECT or
                            (op==sqlite3.SQLITE_READ and schema=="main" and name==_TABLE and column in allowed)):
                        return sqlite3.SQLITE_OK
                    return sqlite3.SQLITE_DENY
                db.set_authorizer(authorize)
                raw=db.execute("SELECT area,slot,host,lo,hi FROM main.management_area_windows LIMIT 20001").fetchall()
        if (monotonic()>=deadline or len(raw)>_MAX_INTERVALS
                or any(any(type(v) is not str or not 0<len(v)<=128 or not v.isprintable() for v in row[:3])
                       or any(type(v) is not int for v in row[3:])
                       or not 0<=row[3]<row[4]<=_MAX_TIME for row in raw)):
            raise RecoveryRequired()
        areas,slots,endpoints=({value:i for i,value in enumerate(sorted(values),1)}
            for values in ({r[0] for r in raw},{(r[0],r[1]) for r in raw},{r[:3] for r in raw}))
        rows=sorted([areas[a],slots[a,s],endpoints[a,s,h],lo,hi] for a,s,h,lo,hi in raw)
        result=_json(dict(format=_FORMAT,scope=_SCOPE,restore="offline_review_only",
                          intervals=rows,sha256=sha256(_json(rows)).hexdigest()))
        decode_management_continuity(result)
        return result
    except (OSError, ValueError, TypeError, sqlite3.Error):
        raise RecoveryRequired() from None
