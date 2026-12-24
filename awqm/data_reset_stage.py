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


# Derived from authenticated samples, not the configured management areas,
# operator aliases or durable device generation/retirement safety fences.
_RF_COMPLETE = {
    "rf_membership_v1": "controller group_id start_at end_at",
    "rf_group_v1": "id label last_at",
    "rf_raw_v1": "group_id radio controller band channel epoch metric value sample_at sample_key cycle expected_interval source conflict",
    "rf_interference_v1": "radio sample_key value group_id band sample_at conflict",
    "rf_rollup_v1": "group_id band bucket_at step size events profile",
    "rf_rollup_summary_v1": "group_id band bucket_at step size summary",
    "rf_client_cohort_v1": "group_id roster observed_at newest_at clients conflict",
    "rf_discovery_state_v1": "slot state reason unregistered_peers observed_at updated_at",
    "rf_radio_catalog_v1": "group_id radio ap_id ap_name radio_slot last_controller last_at",
    "rf_controller_catalog_v1": "generation slot first_at last_at",
    "selected_detail_pending": "controller receipt_id command received_at payload payload_bytes",
    "selected_detail_receipts": "receipt_id controller command received_at payload payload_bytes",
    "cl02_comparison_receipts": "digest current_end captured_at payload",
}
_RF_FENCES = {"rf_generations_v1", "rf_retired_generations_v1", "rf_retired_raw_v1"}
_RF_TRIGGERS = {
    "rf_prune_interference_v1": {"rf_interference_v1"},
    "rf_rollup_invalidate_delete_v1": {"rf_rollup_v1", "rf_rollup_summary_v1"},
    "rf_rollup_invalidate_update_v1": set(),
    "rf_rollup_invalidate_insert_v1": set(),
}


def _clear_cluster_and_detail_history(db, names):
    targets = names.intersection(_RF_COMPLETE)
    for table in targets:
        columns = tuple((row[0], row[1]) for row in db.execute(
            "SELECT name, hidden FROM pragma_table_xinfo(?, 'main')", (table,)
        ))
        if columns != tuple((name, 0) for name in _RF_COMPLETE[table].split()):
            raise ScopeUnsafe("unrecognized cluster or detail history columns")
    for table in names:
        parents = {tuple(row) for row in db.execute(
            """SELECT "table", "from", "to", on_delete FROM pragma_foreign_key_list(?, 'main')""",
            (table,),
        ) if row[0].casefold() in targets}
        if parents and (table != "rf_membership_v1"
                        or parents != {("rf_group_v1", "group_id", "id", "NO ACTION")}):
            raise ScopeUnsafe("unreviewed dependency on cluster or detail history")
    for trigger, table in db.execute(
        "SELECT name,tbl_name FROM main.sqlite_schema WHERE type='trigger'"
    ):
        if table in targets and (table != "rf_raw_v1" or trigger not in _RF_TRIGGERS):
            raise ScopeUnsafe("unreviewed trigger in cluster or detail history")

    def allowed(op, table, column, schema, trigger):
        if op == sqlite3.SQLITE_SELECT or op == sqlite3.SQLITE_READ and schema == "main":
            return sqlite3.SQLITE_OK
        if op == sqlite3.SQLITE_DELETE and schema == "main" and table in targets:
            if not trigger or table in _RF_TRIGGERS.get(trigger, ()):
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    db.set_authorizer(allowed)
    try:
        for table in _RF_COMPLETE:  # membership before its referenced group
            if table in targets:
                db.execute(f"DELETE FROM {table}")
    finally:
        db.set_authorizer(None)



def _clear_management_history(db):
    # Preserve the verified current layout and the entire registered inventory.
    # Only the historical continuity intervals are derived observation history.
    target = "management_area_windows"
    entries = [tuple(row) for row in db.execute(
        "SELECT name,type FROM main.sqlite_schema WHERE lower(name)=?", (target,))]
    if not entries:
        return
    columns = tuple(tuple(row) for row in db.execute(
        "SELECT name,hidden FROM pragma_table_xinfo(?, 'main')", (target,)))
    if (entries != [(target, "table")]
            or columns != tuple((name, 0) for name in ("area", "slot", "host", "lo", "hi"))):
        raise ScopeUnsafe("unreviewed management area history schema")
    for table, in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'"):
        if any(parent.casefold() == target for parent, in db.execute(
            """SELECT "table" FROM pragma_foreign_key_list(?, 'main')""", (table,)
        )):
            raise ScopeUnsafe("unreviewed dependency on management area history")
    if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='trigger' AND lower(tbl_name)=?",
                  (target,)).fetchone():
        raise ScopeUnsafe("unreviewed trigger on management area history")

    def allowed(op, table, column, schema, trigger):
        if not trigger and schema == "main" and table == target and op in (
                sqlite3.SQLITE_READ, sqlite3.SQLITE_DELETE):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    db.set_authorizer(allowed)
    try:
        db.execute("DELETE FROM management_area_windows")
    finally:
        db.set_authorizer(None)


_CORE_TABLES = frozenset(
    set(history._CORE_RADIO_COLUMNS)
    | set(history._CORE_HANG_COLUMNS)
    | set(history._CORE_RF_COLUMNS)
    | _RF_COMPLETE.keys() | _RF_FENCES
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
    _clear_cluster_and_detail_history(db, names)
    history.clear_core_radio_history(db)
    history.clear_core_hang_history(db)
    history.clear_core_rf_history(db)
    history.clear_protected_job_history(db)
    history.clear_ap_stability_history(db)


_STAGES = {
    "data/core.db": _clear_core,
    "data/ap-focus.db": history.clear_focus_history,
    "data/hang-investigations.sqlite3": history.clear_hang_investigation_history,
    "devices.sqlite3": _clear_management_history,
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
