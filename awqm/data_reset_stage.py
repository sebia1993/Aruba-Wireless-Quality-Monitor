"""Atomic preparation of the reviewed HISTORY partitions before a durable reset.

The common reset caller must own the approved local scope, acquire writer and
control quiescence and lock the native paths, and begin every transaction before
calling this module. No route invokes it directly and this module never commits,
opens a file, removes a file, or publishes a reset result. Cross-file commit and
startup recovery are the caller's separate responsibility.
"""
from collections.abc import Mapping
from pathlib import Path
import sqlite3

from .ap_stability_store import TABLES as AP_STABILITY_TABLES
from .data_reset import Mode, ResetPlan, StalePlan, _identity
from . import data_reset_history as history
from .uninstall_scope import ScopeUnsafe, owned_file


_CORE_TABLES = frozenset(
    set(history._CORE_RADIO_COLUMNS)
    | set(history._CORE_HANG_COLUMNS)
    | set(history._CORE_RF_COLUMNS)
    | {"ap_stability_" + suffix for suffix in AP_STABILITY_TABLES}
    | {
        "metadata", "protected_jobs", "protected_job_requests",
        "reset_retained_actions", "reset_ap_stability_archive",
    }
)


def _clear_core(db):
    names = {str(r[0]) for r in db.execute(
        "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    )}
    if not names <= _CORE_TABLES:
        raise ScopeUnsafe("core contains an unclassified history store")
    history.clear_core_radio_history(db)
    history.clear_core_hang_history(db)
    history.clear_core_rf_history(db)
    history.clear_protected_job_history(db)
    history.clear_ap_stability_history(db)


_STAGES = {
    "data/core.db": _clear_core,
    "data/ap-focus.db": history.clear_focus_history,
    "data/hang-investigations.sqlite3": history.clear_hang_investigation_history,
}


def _precheck(db, path):
    if (not isinstance(db, sqlite3.Connection) or not db.in_transaction
            or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1):
        raise ScopeUnsafe("an offline writer transaction is required")
    roots = {name: filename for _, name, filename in db.execute("PRAGMA database_list")}
    if roots.keys() - {"main", "temp"} or not roots.get("main") or Path(roots["main"]) != path:
        raise StalePlan("connection does not address the approved database")
    if db.execute("SELECT 1 FROM temp.sqlite_schema LIMIT 1").fetchone():
        raise ScopeUnsafe("appearance of unapproved temporary database objects")
    _verify(db)


def _verify(db):
    if (tuple(db.execute("PRAGMA main.quick_check(1)").fetchone() or ()) != ("ok",)
            or db.execute("PRAGMA main.foreign_key_check").fetchone() is not None):
        raise ScopeUnsafe("database integrity check failed")


def stage_mixed_history(plan, connections):
    """Run all supported scrubs or roll back all changes made by this stage.

    This does not create an atomic commit across separate SQLite files. It is
    only the all-or-nothing *preparation* step within the existing transactions.
    """
    if not isinstance(plan, ResetPlan) or plan.mode is not Mode.HISTORY:
        raise StalePlan("history confirmation is required")
    targets = set(plan.mixed_databases)
    if (not isinstance(connections, Mapping) or not targets <= _STAGES.keys()
            or len(targets) != len(plan.mixed_databases) or set(connections) != targets
            or len({id(db) for db in connections.values()}) != len(connections)):
        raise StalePlan("prepared databases do not match the history confirmation")
    receipts = dict(plan.identities)
    active = []
    try:
        ordered = [(name, connections[name]) for name in _STAGES if name in targets]
        for name, db in ordered:
            path = owned_file(plan.root, name)
            if path is None or receipts.get(name) != _identity(path):
                raise StalePlan("approved mixed database changed before preparation")
            _precheck(db, path)
        for _, db in ordered:
            db.execute("SAVEPOINT prepare_reset_history")
            active.append(db)
        for name, db in ordered:
            _STAGES[name](db)
            _verify(db)
    except BaseException as error:
        loss = False
        for db in reversed(active):
            try:
                db.execute("ROLLBACK TO prepare_reset_history")
                db.execute("RELEASE prepare_reset_history")
            except sqlite3.Error:
                # A caller cannot continue to commit when staging rollback is
                # uncertain. Do not hide loss of the expected transaction.
                loss = True
        if loss:
            raise ScopeUnsafe("history preparation rollback unconfirmed") from error
        if isinstance(error, (OSError, sqlite3.Error)):
            raise ScopeUnsafe("mixed history preparation failed") from error
        raise
    try:
        for db in reversed(active):
            db.execute("RELEASE prepare_reset_history")
    except sqlite3.Error as error:
        # Any release- or deferred-constraint error leaves the caller obliged
        # to roll back its outer transactions, never to commit a subset.
        raise ScopeUnsafe("history preparation did not finish") from error
    return len(active)
