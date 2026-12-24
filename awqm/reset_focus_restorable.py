"""Versioned private AP Focus observation backup and isolated restoration.

This format is not a library, active collection or settings importer. The
original hashes identifying APs are sensitive local identifiers, not SSH
trust fingerprints. The source reader cannot see notes, locations or labels.
"""
from hashlib import sha256
import json
import re
import sqlite3

from .data_reset_fence import RecoveryRequired
from .reset_focus_capsule import _BANDS, _read_focus_observation_rows, _speed, _utc
from .reset_management_capsule import MAX_CAPSULE_BYTES, _MAX_INTERVALS, _json
from .uninstall_scope import _unique_fields

_FORMAT = "awqm-private-ap-focus-closed-observations-1"
_FINGERPRINT = re.compile(r"[0-9a-f]{64}", re.ASCII)
_FIELDS = ("episode_id", "ap_fingerprint", "band", "started", "ended", "final_down",
           "final_up", "final_at", "had_operator_note")
_SCHEMA = """CREATE TABLE main.focus_observations(
    episode_id INTEGER PRIMARY KEY, ap_fingerprint TEXT NOT NULL,
    band TEXT NOT NULL, started INTEGER NOT NULL, ended INTEGER NOT NULL,
    final_down REAL, final_up REAL, final_at INTEGER, had_operator_note INTEGER NOT NULL
) STRICT"""


def decode_closed_focus(raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_CAPSULE_BYTES:
            raise RecoveryRequired()
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys() != {"format", "scope", "rows", "sha256"}
                or value["format"] != _FORMAT or value["scope"] != "closed_focus_observations_only"
                or _json(value) != raw):
            raise RecoveryRequired()
        rows = value["rows"]
        if (type(rows) is not list or len(rows) > _MAX_INTERVALS
                or value["sha256"] != sha256(_json(rows)).hexdigest()):
            raise RecoveryRequired()
        previous = 0
        for row in rows:
            if (type(row) is not list or len(row) != len(_FIELDS)
                    or type(row[0]) is not int or not previous < row[0] < 2**63
                    or type(row[1]) is not str or not _FINGERPRINT.fullmatch(row[1])
                    or type(row[2]) is not str or row[2] not in _BANDS
                    or not _utc(row[3]) or not _utc(row[4]) or row[4] < row[3]
                    or (row[5:8] != [None,None,None] and
                        (not all(type(v) is float and _speed(v) for v in row[5:7])
                         or not _utc(row[7]) or not row[3] <= row[7] <= row[4]))
                    or type(row[8]) is not bool):
                raise RecoveryRequired()
            previous = row[0]
        return value
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise RecoveryRequired() from None


def export_closed_focus(path):
    """Export completed observation measurements with exact AP/episode identity."""
    projected = []
    for eid, ap, band, start, end, _generation, _epoch, down, up, measured, anchored in _read_focus_observation_rows(path):
        if end is None:
            continue   # no live-session state can be restored as active work
        if type(anchored) is not int or anchored not in (0,1):
            raise RecoveryRequired()
        projected.append([eid, ap, band, start, end, down, up, measured, bool(anchored)])
    raw = _json(dict(format=_FORMAT, scope="closed_focus_observations_only",
                     rows=projected, sha256=sha256(_json(projected)).hexdigest()))
    decode_closed_focus(raw)
    return raw


def restore_closed_focus(raw, db):
    """Restore to a new unnamed SQLite DB only; return read-back proof."""
    value = decode_closed_focus(raw)
    try:
        if type(db) is not sqlite3.Connection or db.in_transaction:
            raise RecoveryRequired()
        # A named file, attached database, nonempty TEMP, or partial previous restoration
        # is never a target. This deliberately cannot mutate a live AWQM installation.
        catalog = db.execute("PRAGMA database_list").fetchall()
        if ([(row[1], row[2]) for row in catalog] not in ([("main","")],[("main",""),("temp","")])
                or db.execute("SELECT 1 FROM main.sqlite_schema UNION ALL "
                              "SELECT 1 FROM temp.sqlite_schema LIMIT 1").fetchone() is not None):
            raise RecoveryRequired()
        with db:
            db.execute("BEGIN")
            db.execute(_SCHEMA)
            db.executemany("INSERT INTO main.focus_observations VALUES(?,?,?,?,?,?,?,?,?)", value["rows"])
            readback = [[*row[:8],bool(row[8])] for row in db.execute(
                "SELECT "+",".join(_FIELDS)+" FROM main.focus_observations ORDER BY episode_id")]
            digest = sha256(_json(readback)).hexdigest()
            if (readback != value["rows"] or digest != value["sha256"]
                    or db.execute("PRAGMA main.integrity_check").fetchone() != ("ok",)):
                raise RecoveryRequired()
        return {"count":len(readback), "sha256":digest, "scope":value["scope"]}
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        raise RecoveryRequired() from None
