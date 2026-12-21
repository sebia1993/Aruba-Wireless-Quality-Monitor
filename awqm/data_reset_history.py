"""Offline mixed-store history changes; never commit the caller's transaction."""
import json
import re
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


_CORE_HANG_COLUMNS = {
    "hang_ap_state": ("ap_key owner_wlc_ip cluster_group session_gen observation_quality stage service_impact "
                      "active_incident_id last_valid_run_id last_valid_utc latest_revision snapshot_json "
                      "updated_utc last_sample_utc"),
    "hang_incidents": ("incident_id ap_key owner_wlc_ip cluster_group symptom_flags entry_reason diag_class stage "
                       "service_impact close_reason first_auto_utc first_report_utc recovered_utc closed_utc "
                       "current_revision updated_utc first_observed_utc first_registered_utc service_recovered_utc"),
    "hang_events": ("event_id incident_id revision ap_key radio_id event_type source_cmd run_id observed_utc "
                    "device_ts_utc evidence_json raw_expired dedupe_key created_utc"),
    "hang_operator_actions": ("action_id request_id incident_id base_revision action_type symptom_type bssid "
                              "last_ok_step first_fail_step neighbor_check actor note action_utc created_utc "
                              "revision retest_result original_ap request_hash"),
    "hang_alert_cooldown": "incident_id admitted_utc",
}
_RETAINED_ACTION_COLUMNS = "kind request_id scope target action actor note created details"
_HANG_DELETE_ORDER = (
    "hang_alert_cooldown", "hang_ap_state", "hang_events", "hang_operator_actions", "hang_incidents"
)


_CORE_RF_COLUMNS = {
    "rf_incidents": ("incident_id radio_id context ap_name controller band first_at last_at "
                     "persistent_at ended_at state evidence_rev evidence"),
    "rf_incident_events": "incident_id revision at state evidence",
    "rf_incident_reviews": "request_id incident_id evidence_rev username at verdict reason candidate",
    "rf_common_incident_children": "child_id parent_id evidence_rev",
    "rf_common_incidents": "parent_id radio_at window_start window_end evidence",
}
_RF_CHILD_TABLES = {"rf_incidents", "rf_incident_events", "rf_incident_reviews"}
_RF_PARENT_TABLES = {"rf_common_incidents", "rf_common_incident_children"}


def clear_core_hang_history(db):
    """Segregate manual Hang actions; never copy automatic evidence or notifications."""
    links = {
        name: {("hang_incidents", "incident_id", None, "NO ACTION", "NO ACTION")}
        for name in ("hang_events", "hang_operator_actions")
    }
    _clear_incident_partition(
        db, prefixes=("hang_",), columns_by_table=_CORE_HANG_COLUMNS,
        cohorts=(set(_HANG_DELETE_ORDER[1:]),), expected_links=links,
        action_table="hang_operator_actions", delete_order=_HANG_DELETE_ORDER,
        archive_sql="""INSERT INTO main.reset_retained_actions
                    SELECT 'hang',a.request_id,i.owner_wlc_ip,i.ap_key,a.action_type,a.actor,a.note,a.created_utc,
                           json_object('incident_id',a.incident_id,'symptom_type',a.symptom_type,'bssid',a.bssid,
                             'last_ok_step',a.last_ok_step,'first_fail_step',a.first_fail_step,
                             'neighbor_check',a.neighbor_check,'action_utc',a.action_utc,
                             'retest_result',a.retest_result,'original_ap',a.original_ap)
                    FROM main.hang_operator_actions a JOIN main.hang_incidents i
                    ON i.incident_id=a.incident_id""")


def clear_core_rf_history(db):
    """Keep authored RF reviews but not the automatic incident or correlation."""
    _clear_incident_partition(
        db, prefixes=("rf_incident", "rf_common_incident"), columns_by_table=_CORE_RF_COLUMNS,
        cohorts=(_RF_CHILD_TABLES, _RF_PARENT_TABLES), expected_links={},
        action_table="rf_incident_reviews",
        delete_order=("rf_incident_reviews", "rf_common_incident_children", "rf_common_incidents",
                      "rf_incident_events", "rf_incidents"),
        archive_sql="""INSERT INTO main.reset_retained_actions
            SELECT 'rf',r.request_id,i.controller,i.radio_id,r.verdict,r.username,r.reason,r.at,
                   json_object('incident_id',r.incident_id,'evidence_rev',r.evidence_rev,'candidate',r.candidate)
            FROM main.rf_incident_reviews r JOIN main.rf_incidents i ON i.incident_id=r.incident_id""")


def _clear_incident_partition(db, *, prefixes, columns_by_table, cohorts, expected_links,
                              action_table, delete_order, archive_sql):
    """Called only with fixed schema declarations in an outer quiesced transaction."""
    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ScopeUnsafe("a incident transaction is required")
    try:
        if db.execute("PRAGMA main.user_version").fetchone()[0] != 1:
            raise ScopeUnsafe("unsupported incident history schema version")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )}
        targets = {t for t in tables if t.casefold().startswith(prefixes)}
        if not targets:
            return
        if (action_table not in targets or not targets.issubset(columns_by_table)
                or not all(cohort.issubset(targets) for cohort in cohorts if cohort.intersection(targets))):
            raise ScopeUnsafe("unknown incident history store")
        archive = "reset_retained_actions"
        guarded = targets | {archive}
        triggers = db.execute("""SELECT tbl_name FROM main.sqlite_schema WHERE type='trigger'
                        UNION ALL SELECT tbl_name FROM temp.sqlite_schema WHERE type='trigger'""")
        if guarded.intersection(row[0].casefold() for row in triggers):
            raise ScopeUnsafe("unexpected trigger on a incident history table")
        for table in tables:
            links = {tuple(row) for row in db.execute(
                'SELECT "table", "from", "to", on_update, on_delete '
                "FROM pragma_foreign_key_list(?, 'main')", (table,)
            )}
            if table in guarded:
                if links != expected_links.get(table, set()):
                    raise ScopeUnsafe("unexpected incident history references")
            elif guarded.intersection(link[0].casefold() for link in links):
                raise ScopeUnsafe("unreviewed table depends on incident history")
        for table in guarded.intersection(tables):
            columns = tuple((row[0], row[1]) for row in db.execute(
                "SELECT name,hidden FROM pragma_table_xinfo(?, 'main')", (table,)
            ))
            expected = _RETAINED_ACTION_COLUMNS if table == archive else columns_by_table[table]
            if columns != tuple((name, 0) for name in expected.split()):
                raise ScopeUnsafe("unknown incident history columns")
        if db.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
            raise ScopeUnsafe("core history reference check failed")

        # Isolate this stage even if a later database error surprises preflight.
        db.execute("SAVEPOINT reset_incident_partition")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS main.reset_retained_actions(
                kind TEXT NOT NULL, request_id TEXT NOT NULL, scope TEXT NOT NULL,
                target TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                note TEXT, created REAL NOT NULL, details TEXT NOT NULL,
                PRIMARY KEY(kind, request_id))""")
            before = db.execute("SELECT COUNT(*) FROM main.reset_retained_actions").fetchone()[0]
            authored = db.execute("SELECT COUNT(*) FROM main." + action_table).fetchone()[0]

            def authorizer(op, name, column, schema, trigger):
                if not trigger:
                    if op in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION):
                        return sqlite3.SQLITE_OK
                    if schema == "main" and op == sqlite3.SQLITE_READ and name in targets:
                        return sqlite3.SQLITE_OK
                    if schema == "main" and op == sqlite3.SQLITE_INSERT and name == archive:
                        return sqlite3.SQLITE_OK
                    if schema == "main" and op == sqlite3.SQLITE_DELETE and name in targets:
                        return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            db.set_authorizer(authorizer)
            try:
                db.execute(archive_sql)
                for table in delete_order:
                    if table in targets:
                        db.execute("DELETE FROM main." + table)
            finally:
                db.set_authorizer(None)
            after = db.execute("SELECT COUNT(*) FROM main.reset_retained_actions").fetchone()[0]
            if (after != before + authored or db.execute("PRAGMA main.foreign_key_check").fetchone() is not None
                    or any(db.execute("SELECT 1 FROM main." + table + " LIMIT 1").fetchone()
                           for table in targets)):
                raise ScopeUnsafe("incident history preservation check failed")
        except (ScopeUnsafe, sqlite3.Error):
            db.execute("ROLLBACK TO reset_incident_partition")
            raise
        finally:
            db.execute("RELEASE reset_incident_partition")
    except sqlite3.Error as exc:
        raise ScopeUnsafe("incident history cleanup was not safe") from exc


def action_is_retained(db, kind, request_id):
    """Check a spent operator ID without returning any archived record."""
    if not db.execute("""SELECT 1 FROM main.sqlite_schema
                         WHERE type='table' AND name='reset_retained_actions'""").fetchone():
        return False
    return db.execute("""SELECT 1 FROM main.reset_retained_actions WHERE kind=? AND request_id=?
                         LIMIT 1""", (kind, request_id)).fetchone() is not None


def clear_protected_job_history(db):
    """Remove only terminal auto-only journal entries in an offline reset.

    The caller must hold writer quiescence through restart: live queue instances
    retain in-memory journals and must not be allowed to write after cleanup.
    Manual receipts and their canonical jobs/aliases stay byte-for-byte intact.
    """
    from .jobs import DETAIL_COMMANDS, TERMINAL, Job

    schemas = {"protected_jobs": ("scope", "id", "record"),
               "protected_job_requests": ("scope", "request", "job", "receipt")}
    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ScopeUnsafe("an offline protected journal transaction is required")
    try:
        if db.execute("PRAGMA main.user_version").fetchone()[0] != 1:
            raise ScopeUnsafe("unsupported protected journal version")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
        present = tables.intersection(schemas)
        if not present:
            return
        if present != set(schemas):
            raise ScopeUnsafe("incomplete protected journal")
        for table, expected in schemas.items():
            actual = tuple(tuple(r) for r in db.execute(
                "SELECT name,hidden FROM pragma_table_xinfo(?, 'main')", (table,)))
            if actual != tuple((name, 0) for name in expected):
                raise ScopeUnsafe("unrecognized protected journal columns")
        if any(r[0].casefold() in schemas for r in db.execute(
                "SELECT tbl_name FROM main.sqlite_schema WHERE type='trigger' "
                "UNION ALL SELECT tbl_name FROM temp.sqlite_schema WHERE type='trigger'")):
            raise ScopeUnsafe("unreviewed protected journal trigger")
        for table in tables:
            links = tuple(r[0].casefold() for r in db.execute(
                'SELECT "table" FROM pragma_foreign_key_list(?, \'main\')', (table,)))
            if links and (table in schemas or present.intersection(links)):
                raise ScopeUnsafe("unreviewed protected journal reference")

        token = re.compile(r"(?:manual|auto)-[0-9a-f]{64}")
        jobs = {}
        for scope, ident, raw in db.execute("SELECT scope,id,record FROM main.protected_jobs"):
            job = Job(**json.loads(raw))
            if (not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident)
                    or job.job_id != ident or job.target != "" or job.name not in DETAIL_COMMANDS
                    or job.status not in TERMINAL or not token.fullmatch(job.request_id)):
                raise ScopeUnsafe("protected journal contains active or invalid work")
            key = (scope, ident)
            if key in jobs:
                raise ScopeUnsafe("duplicate protected job")
            jobs[key] = (raw, job.request_id)
        aliases = {}
        pinned = set()
        for scope, request, ident, receipt in db.execute(
                "SELECT scope,request,job,receipt FROM main.protected_job_requests"):
            key = (scope, request)
            if (key in aliases or (scope, ident) not in jobs or not token.fullmatch(request)
                    or (receipt is not None and not request.startswith("manual-"))):
                raise ScopeUnsafe("invalid protected journal request")
            aliases[key] = (ident, receipt)
            if request.startswith("manual-"):
                pinned.add((scope, ident))
        for (scope, ident), (_, primary) in jobs.items():
            if aliases.get((scope, primary), (None, None))[0] != ident:
                raise ScopeUnsafe("protected job lost its primary request")
        remove = set(jobs) - pinned
        if not remove:
            return

        def allowed(op, name, column, schema, trigger):
            if schema == "main" and not trigger and name in schemas:
                if op in (sqlite3.SQLITE_READ, sqlite3.SQLITE_DELETE):
                    return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.execute("SAVEPOINT reset_protected_jobs")
        try:
            db.set_authorizer(allowed)
            try:
                db.executemany("DELETE FROM main.protected_job_requests WHERE scope=? AND job=?", remove)
                db.executemany("DELETE FROM main.protected_jobs WHERE scope=? AND id=?", remove)
            finally:
                db.set_authorizer(None)
            remaining_jobs = {(s, i): raw for s, i, raw in db.execute(
                "SELECT scope,id,record FROM main.protected_jobs")}
            remaining_aliases = {(s, r): (i, raw) for s, r, i, raw in db.execute(
                "SELECT scope,request,job,receipt FROM main.protected_job_requests")}
            if (remaining_jobs != {k: jobs[k][0] for k in pinned}
                    or remaining_aliases != {k: v for k, v in aliases.items() if (k[0], v[0]) in pinned}):
                raise ScopeUnsafe("protected receipt preservation failed")
        except (ScopeUnsafe, sqlite3.Error):
            db.execute("ROLLBACK TO reset_protected_jobs")
            raise
        finally:
            db.execute("RELEASE reset_protected_jobs")
    except (sqlite3.Error, TypeError, ValueError) as exc:
        if isinstance(exc, ScopeUnsafe):
            raise
        raise ScopeUnsafe("protected journal cleanup was not safe") from exc


_INVESTIGATION_TABLES = {
    "hang_incidents_v15": """incident_id physical_ap_id ap_name owner_wlc_id owner_wlc_ip origin channel
        symptom_type suspect_level state ap_up first_auto_utc first_report_utc recorded_at updated_at
        observed_recovered_at service_recovered_at service_impact_confirmed passive_quality note evidence_json""",
    "hang_investigations": """job_id approval_id idempotency_key incident_id physical_ap_id ap_name
        owner_wlc_id owner_wlc_ip commands_json actor state approved_at queue_deadline exec_limit_seconds
        started_at finished_at reason result_json""",
    "reset_hang_investigation_archive": "kind ident request_key payload",
}


def clear_hang_investigation_history(db):
    """Preserve operator reports/recoveries/decisions, not automatic evidence or active jobs."""
    from .hang_investigation import TERMINAL_JOB_STATES

    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ScopeUnsafe("an offline investigation transaction is required")
    try:
        source = {"hang_incidents_v15", "hang_investigations"}
        archive = "reset_hang_investigation_archive"
        tables = {r[0] for r in db.execute("SELECT name FROM main.sqlite_schema "
                                          "WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
        if (db.execute("PRAGMA main.user_version").fetchone()[0] != 0
                or not source <= tables or not tables <= set(_INVESTIGATION_TABLES)):
            raise ScopeUnsafe("unrecognized investigation history store")
        if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='trigger' "
                      "UNION ALL SELECT 1 FROM temp.sqlite_schema WHERE type='trigger'").fetchone():
            raise ScopeUnsafe("unreviewed investigation history trigger")
        for table in tables:
            actual = tuple(tuple(r) for r in db.execute(
                "SELECT name,hidden FROM pragma_table_xinfo(?, 'main')", (table,)))
            if (actual != tuple((n,0) for n in _INVESTIGATION_TABLES[table].split())
                    or db.execute("SELECT 1 FROM pragma_foreign_key_list(?, 'main')", (table,)).fetchone()):
                raise ScopeUnsafe("unrecognized investigation history columns or references")

        def read(fields, table):
            return [dict(zip(fields.split(), row, strict=True))
                    for row in db.execute("SELECT "+",".join(fields.split())+" FROM main."+table)]

        approvals = read("""job_id approval_id idempotency_key incident_id physical_ap_id ap_name
                         owner_wlc_id commands_json actor state approved_at started_at finished_at reason""",
                         "hang_investigations")
        linked = {(j["incident_id"],j["physical_ap_id"]) for j in approvals}
        saved, incidents = [], set()
        for row in read("""incident_id physical_ap_id ap_name owner_wlc_id origin channel symptom_type
                        first_report_utc service_recovered_at note evidence_json""", "hang_incidents_v15"):
            key = (row["incident_id"],row["physical_ap_id"])
            incidents.add(key)
            ev = json.loads(row.pop("evidence_json"))
            if not isinstance(ev,dict) or row["origin"] not in ("auto","manual"):
                raise ScopeUnsafe("invalid investigation incident evidence")
            reports = ev.get("manual_reports",[])
            if not isinstance(reports,list) or any(not isinstance(v,dict) for v in reports):
                raise ScopeUnsafe("invalid operator reports")
            if (row["origin"]=="manual" or reports or row["note"] or row["first_report_utc"] is not None
                    or row["service_recovered_at"] is not None or key in linked):
                keys = ("channel","actor","recorded_at","actual_report_utc","note")
                row["manual_reports"] = [{k: report[k] for k in keys if k in report} for report in reports]
                saved.append(("incident",key[0],None,json.dumps(row,ensure_ascii=False,allow_nan=False)))
        if not linked <= incidents or any(job["state"] not in TERMINAL_JOB_STATES for job in approvals):
            raise ScopeUnsafe("investigation still active or approval is missing its incident")
        for job in approvals:
            request = job.pop("idempotency_key")
            job["commands"] = json.loads(job.pop("commands_json"))
            if not isinstance(job["commands"],list) or any(not isinstance(c,str) for c in job["commands"]):
                raise ScopeUnsafe("invalid operator approval details")
            saved.append(("approval",job["job_id"],request,json.dumps(job,ensure_ascii=False,allow_nan=False)))

        db.execute("SAVEPOINT reset_hang_investigations")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS main.reset_hang_investigation_archive(
                kind TEXT NOT NULL, ident TEXT NOT NULL, request_key TEXT UNIQUE, payload TEXT NOT NULL,
                PRIMARY KEY(kind,ident))""")
            before = db.execute("SELECT COUNT(*) FROM main.reset_hang_investigation_archive").fetchone()[0]

            def allowed(op, name, column, schema, trigger):
                if not trigger and schema=="main":
                    if name==archive and op==sqlite3.SQLITE_INSERT:
                        return sqlite3.SQLITE_OK
                    if name in source and op==sqlite3.SQLITE_DELETE:
                        return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            db.set_authorizer(allowed)
            try:
                db.executemany("INSERT INTO main.reset_hang_investigation_archive VALUES(?,?,?,?)", saved)
                db.execute("DELETE FROM main.hang_investigations")
                db.execute("DELETE FROM main.hang_incidents_v15")
            finally:
                db.set_authorizer(None)
            after = db.execute("SELECT COUNT(*) FROM main.reset_hang_investigation_archive").fetchone()[0]
            if (after != before+len(saved) or any(db.execute(
                    "SELECT 1 FROM main."+table+" LIMIT 1").fetchone() for table in source)):
                raise ScopeUnsafe("investigation history preservation failed")
        except (ScopeUnsafe,sqlite3.Error):
            db.execute("ROLLBACK TO reset_hang_investigations")
            raise
        finally:
            db.execute("RELEASE reset_hang_investigations")
    except (TypeError,ValueError,sqlite3.Error) as exc:
        if isinstance(exc,ScopeUnsafe):
            raise
        raise ScopeUnsafe("investigation history cleanup was not safe") from exc


_AP_STABILITY_ARCHIVE = "reset_ap_stability_archive"
_AP_STABILITY_RETAINED = {"audit", "maintenance", "retention_runs"}
_AP_STABILITY_MANUAL_FIELDS = {
    "events": "at uid incident controller scope kind state actor reason assignee snooze_until",
    "incidents": "at uid incident controller scope kind actor reason",
    "inspections": (
        "at uid incident scope controller state actor note reason assignee linked "
        "closed_at result snooze_until snooze_kind"
    ),
    "jobs": (
        "at uid incident scope controller mode trigger actor state reason "
        "requested_at started_at ended_at"
    ),
}


def ap_stability_action_was_reset(db, key):
    if not db.execute(
        "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=?", (_AP_STABILITY_ARCHIVE,)
    ).fetchone():
        return False
    return db.execute(
        "SELECT 1 FROM main.reset_ap_stability_archive WHERE kind='request' AND ident=?", (key,)
    ).fetchone() is not None


def clear_ap_stability_history(db):
    """Remove live evidence and alerts after quiescence, preserving operator records."""
    from .ap_stability_store import SCHEMA, TABLES, encode

    if not db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise ScopeUnsafe("a core history transaction is required")
    prefix = "ap_stability_"
    expected = {prefix + name for name in TABLES}
    try:
        if db.execute("PRAGMA main.user_version").fetchone()[0] != 1:
            raise ScopeUnsafe("unsupported core history schema version")
        tables = {name for (name,) in db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )}
        versions = [r[0] for r in db.execute("SELECT value FROM main.metadata WHERE key=?", (SCHEMA,))]
        present = {name for name in tables if name.casefold().startswith(prefix)}
        if not versions and not present and _AP_STABILITY_ARCHIVE not in tables:
            return
        if versions != ["1"] or present != expected:
            raise ScopeUnsafe("unrecognized AP Stability history schema")
        owned = expected | {_AP_STABILITY_ARCHIVE}
        if owned.intersection(r[0].casefold() for r in db.execute(
            "SELECT tbl_name FROM main.sqlite_schema WHERE type='trigger' "
            "UNION ALL SELECT tbl_name FROM temp.sqlite_schema WHERE type='trigger'"
        )):
            raise ScopeUnsafe("unreviewed AP Stability history trigger")
        for table in tables:
            parents = {r[0].casefold() for r in db.execute(
                'SELECT "table" FROM pragma_foreign_key_list(?, \'main\')', (table,))}
            if (table in owned and parents) or (parents & owned):
                raise ScopeUnsafe("unreviewed AP Stability history references")
            if table in owned:
                fields = ("kind ident payload" if table == _AP_STABILITY_ARCHIVE
                          else "key at uid incident state scope payload")
                actual = tuple(tuple(r) for r in db.execute(
                    "SELECT name, hidden FROM pragma_table_xinfo(?, 'main')", (table,)))
                if actual != tuple((name, 0) for name in fields.split()):
                    raise ScopeUnsafe("unrecognized AP Stability history columns")
        if db.execute("SELECT 1 FROM main.ap_stability_retention_runs WHERE state='running'").fetchone():
            raise ScopeUnsafe("AP Stability retention still active")

        def rows(name):
            for key, state, payload in db.execute("SELECT key,state,payload FROM main." + prefix + name):
                row = json.loads(payload)
                if (not isinstance(row, dict) or row.get("key") != key
                        or row.get("state") != state or type(row.get("at")) is not int):
                    raise ScopeUnsafe("invalid AP Stability history record")
                yield key, state, row

        saved = []
        for kind, fields in _AP_STABILITY_MANUAL_FIELDS.items():
            for key, state, row in rows(kind):
                if kind == "jobs":
                    if (state not in {"cancelled", "complete", "partial", "unsupported", "failed"}
                            or row.get("mode") not in {"manual", "auto"}):
                        raise ScopeUnsafe("AP Stability investigation still active or unrecognized")
                    keep = row["mode"] == "manual"
                    if keep and not row.get("actor"):
                        raise ScopeUnsafe("AP Stability manual investigation has no operator")
                else:
                    keep = bool(row.get("actor") or (kind == "inspections"
                                and any(row.get(field) for field in ("note", "assignee", "result"))))
                if keep:
                    saved.append((kind, key, encode({k: row[k] for k in fields.split() if k in row})))

        expired = []
        for key, _, row in rows("receipts"):
            if key.startswith("config:") and "fingerprint" in row:
                continue  # Policy receipt remains valid and contains no observations.
            if key.startswith("http-") and isinstance(row.get("digest"), str):
                saved.append(("request", key, encode({"at": row["at"], "uid": row.get("uid"),
                                                     "digest": row["digest"]})))
            elif not (key.startswith("crash:") and type(row.get("crash")) is bool
                      or key.startswith("unsupported:") and row.get("state") in {"denied", "unsupported"}):
                raise ScopeUnsafe("unrecognized AP Stability receipt")
            expired.append((key,))

        targets = {prefix + name for name in TABLES - _AP_STABILITY_RETAINED - {"receipts"}}
        db.execute("SAVEPOINT reset_ap_stability")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS main.reset_ap_stability_archive(
                kind TEXT NOT NULL, ident TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind,ident))""")
            size = db.execute("SELECT COUNT(*) FROM main.reset_ap_stability_archive").fetchone()[0]
            receipt_count = db.execute("SELECT COUNT(*) FROM main.ap_stability_receipts").fetchone()[0]

            def allowed(op, name, column, schema, trigger):
                if trigger is None and schema == "main":
                    if name == _AP_STABILITY_ARCHIVE and op == sqlite3.SQLITE_INSERT:
                        return sqlite3.SQLITE_OK
                    if op == sqlite3.SQLITE_DELETE and (name in targets or name == prefix + "receipts"):
                        return sqlite3.SQLITE_OK
                    if op == sqlite3.SQLITE_READ and name == prefix + "receipts" and column == "key":
                        return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            db.set_authorizer(allowed)
            try:
                db.executemany("INSERT INTO main.reset_ap_stability_archive VALUES(?,?,?)", saved)
                db.executemany("DELETE FROM main.ap_stability_receipts WHERE key=?", expired)
                for table in sorted(targets):
                    db.execute("DELETE FROM main." + table)
            finally:
                db.set_authorizer(None)
            if (db.execute("SELECT COUNT(*) FROM main.reset_ap_stability_archive").fetchone()[0]
                    != size + len(saved) or db.execute(
                        "SELECT COUNT(*) FROM main.ap_stability_receipts").fetchone()[0]
                    != receipt_count - len(expired)
                    or any(db.execute("SELECT 1 FROM main." + table + " LIMIT 1").fetchone()
                           for table in targets)):
                raise ScopeUnsafe("AP Stability history reset verification failed")
        except BaseException:
            db.execute("ROLLBACK TO reset_ap_stability")
            raise
        finally:
            db.execute("RELEASE reset_ap_stability")
    except (TypeError, ValueError, sqlite3.Error) as exc:
        if isinstance(exc, ScopeUnsafe):
            raise
        raise ScopeUnsafe("AP Stability history cleanup was not safe") from exc
