"""Local durable authentication and diagnostic access audit.

Only fixed event names, approved existing IDs and logical target identifiers
are recorded. No request bodies, tokens, passwords, raw CLI or exception text.
Audit storage errors fail closed for authentication and report access.
"""
import sqlite3,time
from pathlib import Path
from threading import RLock
from contextlib import contextmanager

from .controller_maintenance import AUDIT_EVENTS, UNDO_AUDIT_EVENT

EVENTS=frozenset(("login","denied","logout","collection_reauth","reauth_denied","history","report_download","export_csv","export_html","admin_status","incident_detail","incident_as_of","client_view","incident_summary","incident_csv","incident_html","neighbor_view","ap_radio_view","ap_inventory_search","association_history","selected_history","cl02_history","cl02_csv","cl02_html","manual_job_request","manual_job_cancel","manual_diagnostic_preset","manual_investigation","manual_investigation_csv","manual_investigation_html","interest_list","interest_add","interest_remove","rf_radio_detail","rf_export_xlsx","rf_export_html","rf_export_csv","wlc_pause_requested","wlc_resume_requested")) | frozenset(AUDIT_EVENTS.values())

DESKTOP_SETTINGS_EVENTS = frozenset({
    "desktop_interval_changed", "desktop_quiet_collection_changed", "desktop_alerts_changed",
    "desktop_wlc_metadata_restored", "desktop_rf_policy_changed", "desktop_collection_stopped",
    "desktop_collection_started", "desktop_area_updated", "desktop_backup_restored",
    "desktop_device_role_changed",
})
BACKUP_EVENT = "verified_backup_completed"
EVENTS |= DESKTOP_SETTINGS_EVENTS | {BACKUP_EVENT, UNDO_AUDIT_EVENT, "service_backup_restored"}

SETTINGS_EVENTS = tuple(sorted(set(AUDIT_EVENTS.values()) | DESKTOP_SETTINGS_EVENTS | {
    "wlc_pause_requested", "wlc_resume_requested", BACKUP_EVENT, UNDO_AUDIT_EVENT, "service_backup_restored",
}))
SETTINGS_AUDIT_LIMIT = 50

EVENTS = EVENTS | {
    "hang_detail", "hang_export", "hang_operator_action", "hang_policy",
    "hang_role_recheck", "hang_connection_probe", "hang_host_trust",
    "rf_policy_changed", "area_updated", "ap_reboot_requested", "ap_reboot_executed",
    "ap_reboot_resolved", "control_account_updated", "collection_policy_changed",
    "comparison_export", "ap_availability_detail", "ap_availability_export", "ap_availability_request",
}

class AuditLog:
    def __init__(self,path,clock=time.time):
        self.path=Path(path);self.clock=clock;self.lock=RLock()
        self._wal_initialized=False
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS audit(
                id INTEGER PRIMARY KEY, at INTEGER NOT NULL,
                username TEXT, event TEXT NOT NULL, target TEXT)""")
            c.execute("CREATE INDEX IF NOT EXISTS audit_at ON audit(at)")
            c.execute("CREATE INDEX IF NOT EXISTS audit_event_id ON audit(event,id DESC)")
    @contextmanager
    def _db(self):
        with self.lock:
            needs_wal = (not self._wal_initialized) or (not self.path.exists())
            c=sqlite3.connect(self.path,timeout=5)
            try:
                c.execute("PRAGMA busy_timeout=5000")
                if needs_wal:
                    c.execute("PRAGMA journal_mode=WAL")
                    self._wal_initialized=True
                c.execute("PRAGMA synchronous=FULL")
                with c:yield c
            finally:c.close()
    def record(self,username,event,target=None):
        if event not in EVENTS or username is not None and (not isinstance(username,str) or len(username)>128):
            raise ValueError("invalid audit event")
        if target is not None and (not isinstance(target,str) or len(target)>128):
            raise ValueError("invalid audit target")
        with self._db() as c:
            c.execute("INSERT INTO audit(at,username,event,target) VALUES(?,?,?,?)",
                      (int(self.clock()),username,event,target))
    def auth_event(self,entry):
        self.record(entry["username"],entry["event"])
    def summary(self):
        with self._db() as c:
            n,at=c.execute("SELECT COUNT(*),MAX(at) FROM audit").fetchone()
            return {"events":n,"last_event_at":at}

    def recent_settings(self):
        # Bound each indexed event read, then bind the exposed projection to
        # fixed codes and timestamps. Never SELECT actor, target, or payload.
        with self._db() as c:
            c.execute("BEGIN")
            records = [(index, at, event) for event in SETTINGS_EVENTS
                       for index, at in c.execute(
                           "SELECT id,at FROM audit WHERE event=? ORDER BY id DESC LIMIT ?",
                           (event, SETTINGS_AUDIT_LIMIT))]
        records.sort(reverse=True)
        return [{"at": at, "event": event} for _, at, event in records[:SETTINGS_AUDIT_LIMIT]]
