"""Bounded offline-review projections, deliberately not recovery backups."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import monotonic

from .data_reset_fence import RecoveryRequired
from .data_reset_history import _CORE_RADIO_COLUMNS, _INVESTIGATION_TABLES
from .reset_management_capsule import MAX_CAPSULE_BYTES, _MAX_INTERVALS, _MAX_TIME, _json
from .uninstall_scope import _unique_fields

CORE_HISTORY = "data/core.db"
HANG_HISTORY = "data/hang-investigations.sqlite3"
_FIELDS = {
    CORE_HISTORY: {"latest": ("radio_id", "observed_at"), "pending": ("radio_id", "observed_at")},
    HANG_HISTORY: {
        "hang_incidents_v15": ("incident_id", "physical_ap_id", "first_auto_utc"),
        "hang_investigations": ("incident_id", "physical_ap_id", "started_at", "finished_at"),
    },
}
_FORMAT = "awqm-reset-observation-metadata-1"


def _ordinal(value):
    return type(value) is int and 1 <= value <= _MAX_INTERVALS


def _clock(value):
    return value is None or type(value) is int and 0 <= value <= _MAX_TIME


def decode_core_hang_capsule(raw, source):
    try:
        if source not in _FIELDS or type(raw) is not bytes or not 0 < len(raw) <= MAX_CAPSULE_BYTES:
            raise RecoveryRequired()
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys() != {"format", "scope", "restore", "tables", "sha256"}
                or value["format"] != _FORMAT or value["scope"] != source
                or value["restore"] != "offline_review_only" or _json(value) != raw):
            raise RecoveryRequired()
        tables = value["tables"]
        if (type(tables) is not dict or tables.keys() != _FIELDS[source].keys()
                or sha256(_json(tables)).hexdigest() != value["sha256"]):
            raise RecoveryRequired()
        for table, fields in _FIELDS[source].items():
            rows = tables[table]
            n = 2 if table == "hang_incidents_v15" else 1
            width = len(fields) - int(table == "hang_investigations")
            if (type(rows) is not list or len(rows) > _MAX_INTERVALS
                    or any(type(row) is not list or len(row) != width
                           or not all(map(_ordinal, row[:n])) or not all(map(_clock, row[n:]))
                           for row in rows)):
                raise RecoveryRequired()
        if source == HANG_HISTORY:
            incidents = [row[0] for row in tables["hang_incidents_v15"]]
            if (incidents != list(range(1, len(incidents)+1))
                    or any(row[0] > len(incidents) for row in tables["hang_investigations"])):
                raise RecoveryRequired()
        return value
    except (KeyError, ValueError, TypeError, RecursionError):
        raise RecoveryRequired() from None


def render_core_hang_capsule(path, source):
    if source not in _FIELDS:
        raise RecoveryRequired()
    deadline = monotonic()+5
    fields = _FIELDS[source]
    expected = (_CORE_RADIO_COLUMNS if source == CORE_HISTORY
                else {table: tuple(cols.split()) for table,cols in _INVESTIGATION_TABLES.items()})
    try:
        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=ro&immutable=1",
                                     uri=True, timeout=0)) as db:
            db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA main.user_version").fetchone() != (int(source == CORE_HISTORY),):
                raise RecoveryRequired()
            shapes = {row[0]: row[1:] for row in db.execute(
                "SELECT name,type,ncol FROM pragma_table_list WHERE schema='main' AND name NOT GLOB 'sqlite_*'")}
            if (not fields.keys() <= shapes.keys()
                    or source == HANG_HISTORY and not shapes.keys() <= expected.keys()):
                raise RecoveryRequired()
            for table in fields:
                columns = expected[table]
                if (shapes[table] != ("table", len(columns))
                        or tuple(db.execute("SELECT name,hidden FROM pragma_table_xinfo(?, 'main')", (table,)))
                        != tuple((column, 0) for column in columns)):
                    raise RecoveryRequired()

            def authorize(op, table, column, schema, trigger):
                if trigger is None and (op == sqlite3.SQLITE_SELECT or op == sqlite3.SQLITE_READ
                        and schema == "main" and column in fields.get(table, ())):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            db.set_authorizer(authorize)
            found = {table: list(db.execute("SELECT "+",".join(cols)+" FROM main."+table+
                " ORDER BY "+",".join(cols)+" LIMIT ?", (_MAX_INTERVALS+1,)))
                for table, cols in fields.items()}
        if monotonic() >= deadline or any(len(rows) > _MAX_INTERVALS for rows in found.values()):
            raise RecoveryRequired()

        def ordinal_map(keys):
            if any(type(v) is not str or not 0 < len(v) <= 256 or not v.isprintable() for v in keys):
                raise RecoveryRequired()
            return {key: num for num,key in enumerate(sorted(set(keys)), 1)}

        if source == CORE_HISTORY:
            radios = ordinal_map([row[0] for rows in found.values() for row in rows])
            projected = {table: [[radios[radio], observed] for radio,observed in rows]
                         for table,rows in found.items()}
        else:
            incidents = found["hang_incidents_v15"]
            jobs = found["hang_investigations"]
            aps = ordinal_map([row[1] for row in incidents])
            ordinal_map([row[0] for row in incidents])
            matched = {(incident, ap): i for i,(incident,ap,_) in enumerate(incidents, 1)}
            if any((incident,ap) not in matched for incident,ap,*_ in jobs):
                raise RecoveryRequired()
            projected = {"hang_incidents_v15": [[i, aps[ap], stamp]
                         for i,(_,ap,stamp) in enumerate(incidents,1)],
                         "hang_investigations": [[matched[incident,ap], start, end]
                         for incident,ap,start,end in jobs]}
        raw = _json(dict(format=_FORMAT, scope=source, restore="offline_review_only",
                         tables=projected, sha256=sha256(_json(projected)).hexdigest()))
        decode_core_hang_capsule(raw, source)
        return raw
    except (sqlite3.Error, KeyError, ValueError, OSError, TypeError, OverflowError):
        raise RecoveryRequired() from None
