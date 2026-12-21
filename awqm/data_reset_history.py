"""Offline mixed-store history changes; never commit the caller's transaction."""
import sqlite3

from .uninstall_scope import ScopeUnsafe


_FOCUS_COLUMNS={
    "episode":frozenset(("id fingerprint label location band controller started ended provider_generation "
                         "provider_epoch final_down final_up final_at").split()),
    "note":frozenset("id episode_id text impact created edited".split()),
    "ap_location":frozenset("fingerprint location".split()),
}
_FOCUS_OBSERVED={"provider_generation","provider_epoch","final_down","final_up","final_at"}


def clear_focus_history(db):
    """Retain only the episode anchors needed for operator notes and locations."""
    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0]!=1:
        raise ScopeUnsafe("an exclusive focus history transaction is required")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ScopeUnsafe("focus history reference check failed")
    try:
        tables={row[0] for row in db.execute("""SELECT name FROM sqlite_schema
            WHERE type='table' AND name NOT GLOB 'sqlite_*'""")}
        if tables!=_FOCUS_COLUMNS.keys():
            raise ScopeUnsafe("unrecognized focus history store")
        for table,expected in _FOCUS_COLUMNS.items():
            columns={row[1] for row in db.execute("PRAGMA table_xinfo("+table+")") if row[6]==0}
            if columns!=expected:
                raise ScopeUnsafe("unrecognized focus history schema")
        note_links={(row[2],row[3],row[4],row[6]) for row in db.execute("PRAGMA foreign_key_list(note)")}
        if (note_links!={("episode","episode_id","id","CASCADE")}
                or db.execute("PRAGMA foreign_key_list(episode)").fetchone()
                or db.execute("PRAGMA foreign_key_list(ap_location)").fetchone()):
            raise ScopeUnsafe("unexpected focus history references")
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger'").fetchone():
            raise ScopeUnsafe("focus history has an unreviewed trigger")
        if db.execute("""SELECT 1 FROM episode WHERE
                      typeof(started)<>'integer' OR (ended IS NOT NULL AND typeof(ended)<>'integer') LIMIT 1""").fetchone():
            raise ScopeUnsafe("focus history clock is not valid")
        def allowed(op,name,column,schema,trigger):
            if op in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION):
                return sqlite3.SQLITE_OK
            if schema=="main" and not trigger and name=="episode":
                if op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_UPDATE and column in _FOCUS_OBSERVED|{"ended"}:
                    return sqlite3.SQLITE_OK
            # SQLite compiles the known FK cascade even when the chosen
            # parents have no notes. The fixed DELETE excludes every parent
            # with a linked note; verify the invariant before commit.
            if schema=="main" and not trigger and name=="note" and op==sqlite3.SQLITE_DELETE:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        before=db.execute("SELECT COUNT(*) FROM note").fetchone()[0]
        db.set_authorizer(allowed)
        try:
            db.execute("DELETE FROM episode WHERE NOT EXISTS(SELECT 1 FROM note WHERE episode_id=episode.id)")
            db.execute("""UPDATE episode SET ended=COALESCE(ended,started),provider_generation=NULL,
                            provider_epoch=NULL,final_down=NULL,final_up=NULL,final_at=NULL""")
        finally:
            db.set_authorizer(None)
        if (db.execute("SELECT COUNT(*) FROM note").fetchone()[0]!=before
                or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
            raise ScopeUnsafe("focus history preservation failed")
    except sqlite3.Error as exc:
        raise ScopeUnsafe("focus history cleanup was not safe") from exc


# These are the raw Radio staging and quality observation tables in Store
# and QualityLedger. Incident ledgers and authored policy are separate.
_CORE_RADIO_COLUMNS = {
    "latest": ("radio_id", "observed_at", "payload", "state"),
    "pending": ("radio_id", "observed_at", "payload", "day"),
    "radio_client_provenance_v1": ("radio_id", "observed_at", "payload_hash"),
    "aggregate_manifest": ("day", "revision", "completed_revision", "raw_count", "retired"),
    "radio_quality_latest": ("radio_id", "observed_at", "approval", "context", "state", "score"),
    "radio_quality_events": ("radio_id", "observed_at", "approval", "context", "status", "score"),
}
_CORE_QUALITY = {"radio_quality_latest", "radio_quality_events"}


def clear_core_radio_history(db):
    """Clear basic Radio observations, leaving all other ledgers untouched.

    The caller owns the connection, quiescence, the outer transaction, and
    any other history partitions. This function is not a complete reset.
    """
    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ScopeUnsafe("a core history transaction is required")
    try:
        if db.execute("PRAGMA main.user_version").fetchone()[0] != 1:
            raise ScopeUnsafe("unsupported core history schema version")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )}
        if (not set(_CORE_RADIO_COLUMNS).difference(_CORE_QUALITY).issubset(tables)
                or tables.intersection(_CORE_QUALITY) not in (set(), _CORE_QUALITY)
                or "metadata" not in tables):
            raise ScopeUnsafe("unrecognized core Radio history store")
        targets = tables.intersection(_CORE_RADIO_COLUMNS)
        triggers = db.execute("""SELECT tbl_name FROM main.sqlite_schema WHERE type='trigger'
            UNION ALL SELECT tbl_name FROM temp.sqlite_schema WHERE type='trigger'""")
        if targets.intersection(row[0].casefold() for row in triggers):
            raise ScopeUnsafe("unreviewed trigger in the Radio history partition")
        for table in targets:
            columns = tuple((row[0], row[1]) for row in db.execute(
                "SELECT name, hidden FROM pragma_table_xinfo(?, 'main')", (table,)
            ))
            if columns != tuple((name, 0) for name in _CORE_RADIO_COLUMNS[table]):
                raise ScopeUnsafe("unrecognized core Radio history columns")
        for table in tables:
            parents = tuple(row[0].casefold() for row in db.execute(
                'SELECT "table" FROM pragma_foreign_key_list(?, \'main\')', (table,)
            ))
            if parents and (table in targets or targets.intersection(parents)):
                raise ScopeUnsafe("unreviewed references in the Radio history partition")
        if db.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
            raise ScopeUnsafe("core history reference check failed")

        def authorizer(op, name, column, schema, trigger):
            if trigger is None and schema == "main" and name in targets and op == sqlite3.SQLITE_DELETE:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(authorizer)
        try:
            for table in _CORE_RADIO_COLUMNS:
                if table in targets:
                    db.execute("DELETE FROM main." + table)
        finally:
            db.set_authorizer(None)
        if any(db.execute("SELECT 1 FROM main." + table + " LIMIT 1").fetchone()
               for table in targets):
            raise ScopeUnsafe("core Radio reset verification failed")
    except sqlite3.Error as exc:
        raise ScopeUnsafe("core Radio history cleanup was not safe") from exc
