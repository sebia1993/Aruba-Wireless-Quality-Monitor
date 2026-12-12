"""Additive tables in the v1.0.39 core DB. Existing schema versions stay valid."""

SCHEMA = (
    """CREATE TABLE hang_ap_state(
        ap_key TEXT PRIMARY KEY, owner_wlc_ip TEXT NOT NULL, cluster_group TEXT NOT NULL,
        session_gen TEXT NOT NULL, observation_quality TEXT NOT NULL, stage TEXT,
        service_impact TEXT NOT NULL, active_incident_id TEXT, last_valid_run_id TEXT,
        last_valid_utc REAL, latest_revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL
        CHECK(length(CAST(snapshot_json AS BLOB))<=65536), updated_utc REAL NOT NULL,
        last_sample_utc REAL)""",
    "CREATE INDEX hang_ap_owner ON hang_ap_state(owner_wlc_ip,stage)",
    "CREATE INDEX hang_ap_open ON hang_ap_state(active_incident_id)",
    """CREATE TABLE hang_incidents(
        incident_id TEXT PRIMARY KEY, ap_key TEXT NOT NULL, owner_wlc_ip TEXT NOT NULL,
        cluster_group TEXT NOT NULL, symptom_flags TEXT NOT NULL, entry_reason TEXT NOT NULL,
        diag_class TEXT NOT NULL, stage TEXT NOT NULL, service_impact TEXT NOT NULL,
        close_reason TEXT, first_auto_utc REAL, first_report_utc REAL, recovered_utc REAL,
        closed_utc REAL, current_revision INTEGER NOT NULL, updated_utc REAL NOT NULL,
        first_observed_utc REAL, first_registered_utc REAL, service_recovered_utc REAL)""",
    "CREATE INDEX hang_incident_ap ON hang_incidents(ap_key,closed_utc)",
    "CREATE UNIQUE INDEX hang_incident_open ON hang_incidents(ap_key) WHERE closed_utc IS NULL",
    "CREATE INDEX hang_incident_stage ON hang_incidents(stage,updated_utc)",
    "CREATE INDEX hang_incident_owner ON hang_incidents(owner_wlc_ip,stage)",
    """CREATE TABLE hang_events(
        event_id INTEGER PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES hang_incidents,
        revision INTEGER NOT NULL, ap_key TEXT NOT NULL, radio_id TEXT NOT NULL,
        event_type TEXT NOT NULL, source_cmd TEXT NOT NULL, run_id TEXT NOT NULL,
        observed_utc REAL, device_ts_utc REAL, evidence_json TEXT NOT NULL,
        raw_expired INTEGER NOT NULL DEFAULT 0 CHECK(raw_expired IN (0,1)),
        dedupe_key TEXT NOT NULL UNIQUE, created_utc REAL NOT NULL,
        UNIQUE(incident_id,revision))""",
    "CREATE INDEX hang_event_ap_time ON hang_events(ap_key,observed_utc)",
    """CREATE TABLE hang_operator_actions(
        action_id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
        incident_id TEXT NOT NULL REFERENCES hang_incidents, base_revision INTEGER,
        action_type TEXT NOT NULL, symptom_type TEXT, bssid TEXT, last_ok_step TEXT,
        first_fail_step TEXT, neighbor_check TEXT, actor TEXT NOT NULL, note TEXT,
        action_utc REAL, created_utc REAL NOT NULL, revision INTEGER NOT NULL,
        retest_result TEXT, original_ap INTEGER, request_hash TEXT NOT NULL)""",
    "CREATE INDEX hang_action_incident ON hang_operator_actions(incident_id,action_utc)",
)
