"""Backup-only logical view of AP Focus observations; never copies notes."""
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from time import monotonic

from .data_reset_fence import RecoveryRequired
from .data_reset_history import _FOCUS_COLUMNS
from .reset_management_capsule import MAX_CAPSULE_BYTES, _json, _MAX_INTERVALS, _MAX_TIME
from .uninstall_scope import _unique_fields

FOCUS_HISTORY="data/ap-focus.db"
_SCOPE="ap_focus_observations_only"
_FORMAT="awqm-observation-capsule-1"
_BANDS={"2.4GHz", "5GHz"}
_SELECTED=("id","fingerprint","band","started","ended","provider_generation","provider_epoch",
           "final_down","final_up","final_at")


def _utc(value):
    return type(value) is int and 0<=value<=_MAX_TIME


def _speed(value):
    return type(value) in (int,float) and math.isfinite(value) and 0<=value<=1e12


def decode_focus_observation_capsule(raw):
    try:
        if type(raw) is not bytes or not 0<len(raw)<=MAX_CAPSULE_BYTES:
            raise RecoveryRequired()
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys()!={"format","scope","restore","observations","sha256"}
                or value["format"]!=_FORMAT or value["scope"]!=_SCOPE
                or value["restore"]!="offline_review_only" or _json(value)!=raw):
            raise RecoveryRequired()
        rows=value["observations"]
        if type(rows) is not list or len(rows)>_MAX_INTERVALS or value["sha256"]!=sha256(_json(rows)).hexdigest():
            raise RecoveryRequired()
        for number,row in enumerate(rows,1):
            if (type(row) is not list or len(row)!=11 or type(row[0]) is not int or row[0]!=number
                    or type(row[1]) is not int or not 1<=row[1]<=_MAX_INTERVALS
                    or type(row[2]) is not str or row[2] not in _BANDS or not _utc(row[3])
                    or row[4] is not None and (not _utc(row[4]) or row[4]<row[3])
                    or row[5] is not None and not _utc(row[5])
                    or row[6] is not None and (type(row[6]) is not int or not 1<=row[6]<=_MAX_INTERVALS)
                    or any(v is not None and not _speed(v) for v in row[7:9])
                    or row[9] is not None and not _utc(row[9]) or type(row[10]) is not bool):
                raise RecoveryRequired()
        return value
    except (ValueError,TypeError,RecursionError):
        raise RecoveryRequired() from None


def _read_focus_observation_rows(path):
    """Read only the approved columns and presence of a linked note."""
    deadline=monotonic()+5
    try:
        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro&immutable=1",uri=True,timeout=0)) as db:
            db.set_progress_handler(lambda:int(monotonic()>=deadline),1000)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            native={row[0]:row[1:] for row in db.execute("""SELECT name,type,ncol FROM pragma_table_list
                        WHERE schema='main' AND name NOT GLOB 'sqlite_*'""")}
            if native!={name:("table",len(cols)) for name,cols in _FOCUS_COLUMNS.items()}:
                raise RecoveryRequired()
            if db.execute("PRAGMA main.user_version").fetchone()!=(0,):
                raise RecoveryRequired()
            if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='trigger'").fetchone():
                raise RecoveryRequired()
            for table,expected in _FOCUS_COLUMNS.items():
                columns=tuple(db.execute("SELECT name,hidden FROM pragma_table_xinfo(?, 'main')",(table,)))
                if frozenset(name for name,hidden in columns if hidden==0)!=expected:
                    raise RecoveryRequired()
            for table in _FOCUS_COLUMNS:
                links=tuple(db.execute("SELECT \"table\",\"from\",\"to\",on_delete FROM pragma_foreign_key_list(?, 'main')",(table,)))
                if links!=((("episode","episode_id","id","CASCADE"),) if table=="note" else ()):
                    raise RecoveryRequired()
            def authorize(op,name,column,schema,trigger):
                if trigger is None and (op==sqlite3.SQLITE_SELECT or
                        op==sqlite3.SQLITE_READ and schema=="main"
                        and (name=="episode" and column in _SELECTED or name=="note" and column=="episode_id")):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            db.set_authorizer(authorize)
            rows=db.execute("SELECT "+",".join(_SELECTED)+
                ",EXISTS(SELECT 1 FROM main.note WHERE note.episode_id=episode.id) "
                "FROM main.episode ORDER BY episode.id LIMIT 20001").fetchall()
        if monotonic()>=deadline or len(rows)>_MAX_INTERVALS:
            raise RecoveryRequired()
        return rows
    except (sqlite3.Error,ValueError,OSError,TypeError,OverflowError):
        raise RecoveryRequired() from None


def render_focus_observation_capsule(path):
    """Capture permitted observation fields plus a boolean operator anchor."""
    rows=_read_focus_observation_rows(path)
    def local_identifier(v):
        return type(v) is str and 0<len(v)<=128 and v.isprintable()
    if (any(type(x[0]) is not int or not local_identifier(x[1])
                   or x[6] is not None and not local_identifier(x[6]) or x[-1] not in (0,1) for x in rows)):
        raise RecoveryRequired()
    aps={v:i for i,v in enumerate(sorted({x[1] for x in rows}),1)}
    epochs={v:i for i,v in enumerate(sorted({x[6] for x in rows if x[6] is not None}),1)}
    result=[[i,aps[r[1]],*r[2:6],epochs.get(r[6]),*r[7:10],bool(r[10])] for i,r in enumerate(rows,1)]
    raw=_json(dict(format=_FORMAT,scope=_SCOPE,restore="offline_review_only",
                   observations=result,sha256=sha256(_json(result)).hexdigest()))
    decode_focus_observation_capsule(raw)
    return raw
