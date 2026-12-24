"""Transactional AP hang observations and operator evidence in the owning core DB."""
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import time
from uuid import uuid4

from .hang_storage_schema import SCHEMA
from .service_config import safe_path
from .storage import require_backup_space, require_supported_schema


# Evidence observed before a positive policy exclusion stays in history,
# but cannot qualify or veto a current badge for a newly eligible AP.
_POST_EXCLUSION = """e.observed_utc > COALESCE(json_extract(s.snapshot_json,'$.policy_excluded_utc'), -1)"""


_BADGE_ELIGIBLE = f"""s.observation_quality='OBSERVED' AND EXISTS (SELECT 1 FROM hang_incidents i WHERE i.incident_id=s.active_incident_id
                AND i.ap_key=s.ap_key AND i.closed_utc IS NULL)
                    AND (s.stage='SUSPECTED' OR (s.stage='SUSTAINED' AND (
                        s.service_impact='IMPACT_CONFIRMED' OR EXISTS (
                            SELECT 1 FROM hang_events e WHERE e.incident_id=s.active_incident_id AND {_POST_EXCLUSION} AND (
                                e.event_type IN ('H01_AP_MISSING','H02_RADIO_BSSID_MISSING',
                                    'H04_RADIO_ERROR','H05_TARGET_TIMEOUT','WLC_ASSOC_FAILURE')
                                OR (e.source_cmd='verified-client-table' AND e.event_type='H03_CLIENT_ANOMALY'
                                    AND json_extract(e.evidence_json,'$.reason')='RECENT_ACTIVE_BIDIRECTIONAL_STALL'
                                    AND (json_extract(e.evidence_json,'$.independent_radio_error')=1
                                         OR json_extract(e.evidence_json,'$.confirmed_data_failure')=1))
                            )
                        )
                    )))"""

# An OBSERVED ledger row can survive a publisher restart. Use the existing
# outer inventory identity freshness window as a conservative display ceiling.
_BADGE_MAX_AGE = 660


def _badge_freshness(now):
    if now is None:
        return "", ()
    return " AND s.last_valid_utc BETWEEN ? AND ?", (now - _BADGE_MAX_AGE, now)


# H02 is emitted by Radio and BSS independently. AP-wide heartbeat time
# cannot stand in for the source that provided the missing-member evidence.
_RADIO_EVENTS = f"""FROM hang_events e WHERE e.incident_id=s.active_incident_id AND {_POST_EXCLUSION}
    AND e.event_type IN ('H02_RADIO_BSSID_MISSING', 'SOURCE_SUSTAINED')
    AND e.source_cmd IN ('radio', 'show ap radio-summary', 'bss', 'show ap bss-table')"""
_RADIO_EVENT_PATH = """CASE WHEN e.source_cmd IN ('radio', 'show ap radio-summary')
    THEN '$.source_evidence.radio.' ELSE '$.source_evidence.bss.' END"""


_PACKET_EVIDENCE_AGE = 150
_JOIN_EVIDENCE_AGE = 660
_PACKET_EVENTS = f"""FROM hang_events e
    WHERE e.incident_id=s.active_incident_id AND {_POST_EXCLUSION} AND e.source_cmd='verified-client-table'
    AND e.event_type='H03_CLIENT_ANOMALY'
    AND json_extract(e.evidence_json,'$.reason')='RECENT_ACTIVE_BIDIRECTIONAL_STALL'
    AND (json_extract(e.evidence_json,'$.independent_radio_error')=1
        OR json_extract(e.evidence_json,'$.confirmed_data_failure')=1)"""
_OTHER_EVIDENCE = f"""FROM hang_events e
    WHERE e.incident_id=s.active_incident_id AND {_POST_EXCLUSION}
    AND e.event_type IN ('H01_AP_MISSING','H02_RADIO_BSSID_MISSING',
                         'H04_RADIO_ERROR','H05_TARGET_TIMEOUT','WLC_ASSOC_FAILURE')"""
_PACKET_PATH = "$.optional_evidence.packet_stall."


def optional_evidence_max_age(field):
    return _PACKET_EVIDENCE_AGE if field == "packet_stall" else _JOIN_EVIDENCE_AGE

def _badge_eligibility(now):
    fresh, params = _badge_freshness(now)
    stamp = (f" AND json_extract(s.snapshot_json, ({_RADIO_EVENT_PATH}) || 'observed_utc') BETWEEN ? AND ?"
             if params else "")
    packet_stamp = (
        f" AND json_extract(s.snapshot_json, '{_PACKET_PATH}observed_utc') BETWEEN ? AND ?"
        if params else "")
    packet_params = (now - _PACKET_EVIDENCE_AGE, now) if params else ()
    return (f"""{_BADGE_ELIGIBLE}{fresh} AND (
        NOT EXISTS (SELECT 1 {_RADIO_EVENTS}) OR EXISTS (
            SELECT 1 {_RADIO_EVENTS}
            AND json_extract(s.snapshot_json, ({_RADIO_EVENT_PATH}) || 'observation_quality')='OBSERVED'{stamp}
        )) AND (
        NOT EXISTS (SELECT 1 {_PACKET_EVENTS})
        OR EXISTS (SELECT 1 {_OTHER_EVIDENCE})
        OR s.service_impact='IMPACT_CONFIRMED'
        OR (json_extract(s.snapshot_json, '{_PACKET_PATH}incident_id')=s.active_incident_id
            AND json_extract(s.snapshot_json, '{_PACKET_PATH}quality')='SUSPECTED'{packet_stamp})
        ) AND (
        json_extract(s.snapshot_json,'$.policy_excluded_utc') IS NULL OR EXISTS (
            SELECT 1 FROM hang_events e WHERE e.incident_id=s.active_incident_id
                AND {_POST_EXCLUSION}
                AND e.event_type IN ('H01_AP_MISSING','H02_RADIO_BSSID_MISSING','H03_CLIENT_ANOMALY',
                    'H04_RADIO_ERROR','H05_TARGET_TIMEOUT','WLC_ASSOC_FAILURE','SOURCE_SUSTAINED')
        ))""", (*params, *params, *packet_params))


STAGES = {"WATCH", "INVESTIGATING", "SUSPECTED", "SUSTAINED", "RECOVERING", "RECOVERED"}
QUALITIES = {"OBSERVED", "UNKNOWN", "UNSUPPORTED", "SUPPRESSED"}
REASONS = {"H01_AP_MISSING", "H02_RADIO_BSSID_MISSING", "H03_CLIENT_ANOMALY",
           "H04_RADIO_ERROR", "H05_TARGET_TIMEOUT", "WLC_ASSOC_FAILURE", "OPERATOR_REPORT"}
CLOSE = {"RECOVERED_OBSERVED", "OPERATOR_CLOSED", "AP_DISAPPEARED", "OWNER_CHANGED",
         "EXCLUDED_POLICY"}
SYMPTOMS = {"CONNECTION_FAILURE", "DATA_STALL"}
ACTIONS = {"REPORT", "CONFIRM_IMPACT", "MITIGATION", "RETEST", "CLOSE"}
MAC = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
MAX_EVENTS = 50_000
MAX_BYTES = 128 * 1024 * 1024


class HangConflict(ValueError):
    """The evidence changed, the incident closed or a request ID was reused."""


class HangCapacityError(RuntimeError):
    """No evidence may be silently discarded to make a new write fit."""


def _text(value, limit=256, *, required=False):
    if value is None or value == "":
        if required:
            raise ValueError("HANG_FIELD_REQUIRED")
        return ""
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("HANG_FIELD_INVALID")
    return value


def _enum(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("HANG_VALUE_INVALID")
    return value


def _ap(value):
    value = _text(value, required=True)
    parts = value.rsplit(":", 6)
    if len(parts) != 7 or not parts[0].strip() or not MAC.fullmatch(":".join(parts[1:])):
        raise ValueError("HANG_PHYSICAL_AP_REQUIRED")
    return parts[0] + ":" + ":".join(parts[1:]).lower()


def _ts(value):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise ValueError()
            value = dt.timestamp()
        except (ValueError, OverflowError, OSError):
            raise ValueError("HANG_UTC_INVALID") from None
    if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value < 253402300800:
        raise ValueError("HANG_UTC_INVALID")
    return value


def _json(value, max_bytes=None):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if max_bytes is not None and len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError("HANG_EVIDENCE_TOO_LARGE")
    return encoded


def _object(value, limit):
    if not isinstance(value, dict):
        raise ValueError("HANG_OBJECT_REQUIRED")
    return _json(value, limit)


def _one(db, sql, args=()):
    cursor = db.execute(sql, args)
    row = cursor.fetchone()
    return dict(zip((col[0] for col in cursor.description), row)) if row is not None else None


def _rows(db, sql, args=()):
    cursor = db.execute(sql, args)
    keys = [col[0] for col in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


_LEAD_FACTS = """SELECT i.first_auto_utc,i.first_report_utc,i.first_registered_utc,
    i.first_observed_utc,i.closed_utc,
    (SELECT e.event_type FROM hang_events e WHERE e.incident_id=i.incident_id AND e.event_type IN
     ('H01_AP_MISSING','H02_RADIO_BSSID_MISSING','H03_CLIENT_ANOMALY','H04_RADIO_ERROR',
      'H05_TARGET_TIMEOUT','WLC_ASSOC_FAILURE') ORDER BY e.revision LIMIT 1) AS auto_reason,
    (SELECT group_concat(DISTINCT a.symptom_type) FROM hang_operator_actions a
     WHERE a.incident_id=i.incident_id AND a.action_type='REPORT'
     AND a.action_utc=i.first_report_utc AND a.created_utc>=a.action_utc) AS first_symptoms
    FROM hang_incidents i"""


def _lead_result(facts):
    auto, report, registered, observed, closed, reason, symptoms = facts
    if auto is None:
        return "REPORT_ONLY", None
    if observed is None or observed > auto or (closed is not None and auto > closed):
        return "TIME_INCONSISTENT", None
    if registered is None and report is None:
        return "NO_REPORT", None
    if report is None:
        return "REPORT_TIME_UNKNOWN", None
    if not symptoms or (closed is not None and report > closed):
        return "TIME_INCONSISTENT", None
    symptom = {"H03_CLIENT_ANOMALY":"DATA_STALL","WLC_ASSOC_FAILURE":"CONNECTION_FAILURE"}.get(reason)
    if not symptom or symptom not in symptoms.split(","):
        return "SYMPTOM_UNMATCHED", None
    seconds = report-auto
    if seconds == 0:
        return "SAME_TIME", seconds
    return ("BEFORE_REPORT" if seconds > 0 else "AFTER_REPORT"), seconds


def _header(db, row):
    if row:
        row["symptom_flags"] = json.loads(row["symptom_flags"])
        facts = db.execute(_LEAD_FACTS+" WHERE i.incident_id=?",(row["incident_id"],)).fetchone()
        row["lead_class"], row["lead_seconds"] = _lead_result(facts)
    return row


def _state(row):
    if row:
        row["snapshot"] = json.loads(row.pop("snapshot_json"))
    return row


def _page(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("HANG_PAGE_INVALID")
    return limit, offset


def _key(*parts):
    return hashlib.sha256(_json(parts).encode()).hexdigest()


def _event(db, incident, *, radio, kind, source, run, observed, device, evidence, now):
    revision = incident["current_revision"] + 1
    db.execute("""INSERT INTO hang_events(incident_id, revision, ap_key, radio_id, event_type,
        source_cmd,run_id,observed_utc,device_ts_utc,evidence_json,dedupe_key,created_utc)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (incident["incident_id"], revision, incident["ap_key"], radio, kind, source, run, observed,
         device, _object(evidence, 2 * 1024 * 1024), _key(incident["ap_key"], radio, source, run, kind), now))
    incident["current_revision"] = revision
    incident["updated_utc"] = now


def _save_header(db, row):
    db.execute("""UPDATE hang_incidents SET owner_wlc_ip=:owner_wlc_ip,cluster_group=:cluster_group,
        symptom_flags=:symptom_flags,diag_class=:diag_class,
        stage=:stage,service_impact=:service_impact,close_reason=:close_reason,first_auto_utc=:first_auto_utc,
        first_report_utc=:first_report_utc,recovered_utc=:recovered_utc,closed_utc=:closed_utc,
        current_revision=:current_revision,updated_utc=:updated_utc,first_observed_utc=:first_observed_utc,
        first_registered_utc=:first_registered_utc,service_recovered_utc=:service_recovered_utc
        WHERE incident_id=:incident_id""", row)


def _new_incident(db, ap, owner, cluster, reason, now):
    ident = uuid4().hex
    db.execute("""INSERT INTO hang_incidents(incident_id,ap_key,owner_wlc_ip,cluster_group,
        symptom_flags,entry_reason,diag_class,stage,service_impact,current_revision,updated_utc)
        VALUES(?,?,?,?,'[]',?,'UNKNOWN','WATCH','UNVERIFIED',0,?)""",
        (ident, ap, owner, cluster, reason, now))
    return _one(db, "SELECT * FROM hang_incidents WHERE incident_id=?", (ident,))


def _save_state(db, row):
    db.execute("""INSERT INTO hang_ap_state(ap_key,owner_wlc_ip,cluster_group,session_gen,
       observation_quality,stage,service_impact,active_incident_id,last_valid_run_id,last_valid_utc,
       latest_revision,snapshot_json,updated_utc,last_sample_utc) VALUES(:ap_key,:owner_wlc_ip,
       :cluster_group,:session_gen,:observation_quality,:stage,:service_impact,:active_incident_id,
       :last_valid_run_id,:last_valid_utc,:latest_revision,:snapshot_json,:updated_utc,:last_sample_utc)
       ON CONFLICT(ap_key) DO UPDATE SET owner_wlc_ip=excluded.owner_wlc_ip,cluster_group=excluded.cluster_group,
       session_gen=excluded.session_gen,observation_quality=excluded.observation_quality,stage=excluded.stage,
       service_impact=excluded.service_impact,active_incident_id=excluded.active_incident_id,
       last_valid_run_id=excluded.last_valid_run_id,last_valid_utc=excluded.last_valid_utc,
       latest_revision=excluded.latest_revision,snapshot_json=excluded.snapshot_json,
       updated_utc=excluded.updated_utc,last_sample_utc=excluded.last_sample_utc""", row)


def _empty_state(ap):
    return dict(ap_key=ap, owner_wlc_ip="", cluster_group="", session_gen="", observation_quality="UNKNOWN",
                stage=None, service_impact="UNVERIFIED", active_incident_id=None, last_valid_run_id=None,
                last_valid_utc=None, latest_revision=0, snapshot_json="{}", updated_utc=0, last_sample_utc=None)


def _sync_state(state, incident):
    state.update(stage=incident["stage"], service_impact=incident["service_impact"],
                 latest_revision=incident["current_revision"],
                 active_incident_id=incident["incident_id"] if incident["closed_utc"] is None else None)


_SAMPLE_SOURCES = {"show ap active details":"active", "show ap radio-summary":"radio",
                   "show ap bss-table":"bss", "show ap association":"association"}


def _snapshot(state, incoming, *, source, quality, observed, same_scope, retain_snapshot=False):
    """Keep the latest valid source-local evidence across unrelated heartbeats."""
    from .hang_support import public_measurements

    if not isinstance(incoming, dict):
        raise ValueError("HANG_OBJECT_REQUIRED")
    old = json.loads(state["snapshot_json"]) if same_scope else {}
    # Passive rules emit a full current set of signals. Only explicitly shared
    # metadata and the four separate source histories cross a partial update.
    merged = dict(old) if retain_snapshot else {k:old[k] for k in ("ap_name", "passive_signals", "investigation_wait_reason",
                                 "detection_path", "packet_stall_quality", "packet_stall_reason",
                                 "new_join_quality", "new_join_reason") if k in old}
    if "optional_evidence" in old:
        merged["optional_evidence"] = old["optional_evidence"]
    if "policy_excluded_utc" in old:
        merged["policy_excluded_utc"] = old["policy_excluded_utc"]
    merged.update((k,v) for k,v in incoming.items() if k not in
                  {"source_evidence", "source_sample_counts", "optional_evidence", "policy_excluded_utc"})
    counts = dict(old.get("source_sample_counts", {}))
    new_counts = incoming.get("source_sample_counts", {})
    if not isinstance(new_counts, dict):
        raise ValueError("HANG_SOURCE_COUNTS_INVALID")
    names = _SAMPLE_SOURCES.values()
    for name, value in new_counts.items():
        name = _SAMPLE_SOURCES.get(name, name)
        if name not in names or type(value) is not int or value < 0:
            raise ValueError("HANG_SOURCE_COUNT_INVALID")
        counts[name] = value
    history = dict(old.get("source_evidence", {}))
    actual = _SAMPLE_SOURCES.get(source, source)
    if actual in names:
        if quality != "OBSERVED":
            counts[actual] = 0
        local = dict(observed_utc=observed, observation_quality=quality)
        local.update(public_measurements(incoming))
        reason = incoming.get("reason")
        if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", reason):
            local["reason"] = reason
        history[actual] = local
    if counts:
        merged["source_sample_counts"] = counts
    if history:
        merged["source_evidence"] = history
    if quality == "SUPPRESSED" and incoming.get("reason") == "EXCLUDED_POLICY":
        merged["policy_excluded_utc"] = observed
        merged.pop("optional_evidence", None)
        merged.pop("source_evidence", None)
        merged.pop("source_sample_counts", None)
    return _object(merged, 65536)


def _optional_evidence(p, *, source, quality, reason, stage, observed, incident):
    """Expose only attested outcome classes, not client identifiers or counters."""
    evidence = p.get("evidence")
    if quality != "OBSERVED" or not incident or not isinstance(evidence, dict):
        return None
    why, clients = evidence.get("reason"), evidence.get("distinct_clients")
    if type(clients) is not int or not 1 <= clients <= 10000:
        return None
    if source == "verified-client-table" and reason == "H03_CLIENT_ANOMALY" and clients >= 3:
        intervals = evidence.get("consecutive_intervals")
        if (why == "RECENT_ACTIVE_BIDIRECTIONAL_STALL" and type(intervals) is int and intervals >= 3
                and stage in {"WATCH", "SUSPECTED"}):
            field = "packet_stall"
            value = ("SUSPECTED" if stage == "SUSPECTED" and (
                evidence.get("independent_radio_error") is True
                or evidence.get("confirmed_data_failure") is True) else "WATCH")
        elif why == "ORIGINAL_ATTACHMENTS_MOVING" and stage in {"RECOVERING", "RECOVERED"}:
            field, value = "packet_stall", stage
        else:
            return None
    elif (source in {"targeted-association-failure", "bulk-association-failure"}
          and reason == "WLC_ASSOC_FAILURE" and stage == "WATCH"
          and why in ("AP_TIMEOUT", "RESOURCE", "UNKNOWN_REJECTION")
          and type(evidence.get("affected_count")) is int and evidence["affected_count"] == 1):
        field, value = "new_join", "OBSERVED"
    else:
        return None
    return field, dict(quality=value, reason=why, observed_utc=observed,
                       incident_id=incident["incident_id"])


_STATE_SQL = """SELECT s.*, i.entry_reason FROM hang_ap_state s LEFT JOIN hang_incidents i
                ON i.incident_id=s.active_incident_id"""


def _checkpoint_backup(db, path, name):
    destination = safe_path(path.parent, name)
    require_backup_space(path, destination)
    if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        raise RuntimeError("HANG_CHECKPOINT_BUSY")
    temp = safe_path(path.parent, name + "." + uuid4().hex + ".tmp")
    try:
        with closing(sqlite3.connect(temp)) as copied:
            db.backup(copied)
            if copied.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise RuntimeError("HANG_BACKUP_VERIFY_FAILED")
            copied.execute("PRAGMA journal_mode=DELETE")
        # Keep every prior backup, including an existing administrator-owned
        # file with the suggested name. Publish a complete copy atomically.
        while True:
            try:
                if os.name == "nt":
                    os.rename(temp, destination)
                else:
                    os.link(temp, destination)
                break
            except FileExistsError:
                destination = safe_path(path.parent, name + "." + uuid4().hex + ".bak")
    finally:
        temp.unlink(missing_ok=True)
    return destination


def backup_before_hang_rollback(data_root, protect=None):
    """Called under the existing stopped-service rollback guard before tree capture."""
    path = safe_path(data_root, "core.db")
    for name in ("core.db","core.db-wal","core.db-shm","core.db-journal"):
        item = safe_path(data_root, name)
        if protect and item.exists():
            protect(item)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as reader:
        if not reader.execute("SELECT 1 FROM sqlite_schema WHERE name='hang_incidents' AND type='table'").fetchone():
            return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)) as writer:
        require_supported_schema(writer)
        saved = _checkpoint_backup(writer, path, "core.db.pre-rollback-v1.5.bak")
    if protect:
        protect(saved)
    return saved


class HangStore:
    def __init__(self, store, *, readonly=False, clock=time.time, raw_retention_days=14):
        self.store = store
        self.path = safe_path(store.root, "core.db")
        self.clock = clock
        self.readonly = readonly
        if type(raw_retention_days) is not int or raw_retention_days < 0:
            raise ValueError("HANG_RETENTION_INVALID")
        self.raw_retention_days = raw_retention_days
        self.next_prune = 0
        if not readonly:
            with store.lock:
                if not getattr(store, "_hang_session_started", False):
                    self._initialize()
                    # Set only after schema and startup invalidation committed.
                    store._hang_session_started = True

    def _initialize(self):
        with self.store.lock, self.store._db(self.path, pooled=False) as db:
            db.execute("PRAGMA busy_timeout=5000")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'hang_*'")}
            if not tables:
                _checkpoint_backup(db, self.path, "core.db.pre-v1.5.bak")
                db.execute("BEGIN IMMEDIATE")
                for statement in SCHEMA:
                    db.execute(statement)
            elif not {"hang_ap_state", "hang_incidents", "hang_events", "hang_operator_actions"} <= tables:
                raise RuntimeError("HANG_SCHEMA_INCOMPLETE")
            db.execute("""CREATE TABLE IF NOT EXISTS hang_alert_cooldown(
                incident_id TEXT PRIMARY KEY, admitted_utc INTEGER NOT NULL)""")
            db.execute("""UPDATE hang_ap_state SET observation_quality='UNKNOWN',
                          snapshot_json=json_remove(snapshot_json, '$.optional_evidence')
                          WHERE observation_quality='OBSERVED'
                          OR json_type(snapshot_json, '$.optional_evidence') IS NOT NULL""")

    def prepare_rollback(self):
        if self.readonly:
            raise PermissionError("HANG_READ_ONLY")
        with self.store.lock, self.store._db(self.path, pooled=False) as db:
            return _checkpoint_backup(db, self.path, "core.db.pre-rollback-v1.5.bak")

    @classmethod
    def resume_if_installed(cls, store):
        # Checking for an optional feature does not migrate a v1.0.39 DB.
        with cls(store, readonly=True)._read() as db:
            installed = db is not None
        return store.hang if installed else None

    def invalidate_owner(self, owner):
        with self._write() as db:
            db.execute("""UPDATE hang_ap_state SET observation_quality='UNKNOWN',
                snapshot_json=json_remove(snapshot_json, '$.optional_evidence')
                WHERE owner_wlc_ip=? AND (observation_quality='OBSERVED'
                OR json_type(snapshot_json, '$.optional_evidence') IS NOT NULL)""", (owner,))

    def record_investigation_stops(self, stops):
        """Append an optional-query interruption without changing the last WLC sample."""
        now = _ts(self.clock())
        with self._write() as db:
            for (owner, ident, session, started, reason), (ap, step) in stops.items():
                incident = _one(db, """SELECT i.* FROM hang_incidents i JOIN hang_ap_state s
                    ON s.active_incident_id=i.incident_id AND s.ap_key=i.ap_key
                    WHERE i.incident_id=? AND s.ap_key=? AND s.owner_wlc_ip=? AND s.session_gen=?
                    AND i.closed_utc IS NULL""", (ident, ap, owner, session))
                if not incident:
                    continue
                run = _key(ident, session, started)
                dedupe = _key(ap, "", step, run, reason)
                if db.execute("SELECT 1 FROM hang_events WHERE dedupe_key=?", (dedupe,)).fetchone():
                    continue
                _event(db, incident, radio="", kind=reason, source=step, run=run, observed=now,
                       device=None, evidence={}, now=now)
                _save_header(db, incident)
                db.execute("UPDATE hang_ap_state SET latest_revision=? WHERE active_incident_id=?",
                           (incident["current_revision"], ident))
            self._limits(db, now)

    @contextmanager
    def _read(self):
        if not self.path.is_file():
            yield None
            return
        with self.store._read_db(self.path) as db:
            db.execute("BEGIN")
            try:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hang_incidents'").fetchone()
                yield db if exists else None
            finally:
                db.rollback()

    @contextmanager
    def _write(self):
        if self.readonly:
            raise PermissionError("HANG_READ_ONLY")
        with self.store.lock, self.store._db(self.path, pooled=False) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def packet_incident_transition(self, owner, ap, session, previous, current, *, require_operator_close=True):
        """Authorize resetting local packet evidence only after a durable close.

        An absent target, owner transfer or stale session is not a close.
        Natural recovery may start a new episode only when the caller has
        no unresolved local packet history. A remap veto needs operator CLOSE.
        """
        with self._read() as db:
            if db is None or not current or type(require_operator_close) is not bool:
                return False
            row = _one(db, """SELECT i.incident_id FROM hang_ap_state s
                JOIN hang_incidents i ON i.incident_id=s.active_incident_id
                WHERE s.ap_key=? AND s.owner_wlc_ip=? AND s.session_gen=?
                  AND s.observation_quality='OBSERVED' AND i.closed_utc IS NULL
                  AND i.incident_id=? AND i.ap_key=? AND i.owner_wlc_ip=?""",
                (ap,owner,session,current,ap,owner))
            if row is None:
                return False
            if previous is None or previous == current:
                return True
            if not require_operator_close and db.execute("""SELECT 1 FROM hang_incidents
                WHERE incident_id=? AND ap_key=? AND owner_wlc_ip=? AND closed_utc IS NOT NULL
                  AND close_reason='RECOVERED_OBSERVED' AND stage='RECOVERED'
                  AND recovered_utc IS NOT NULL
                  AND (symptom_flags='[]' OR service_impact='RECOVERY_CONFIRMED') LIMIT 1""",
                    (previous,ap,owner)).fetchone() is not None:
                return True
            return db.execute("""SELECT 1 FROM hang_incidents i
                JOIN hang_operator_actions a ON a.incident_id=i.incident_id
                WHERE i.incident_id=? AND i.ap_key=? AND i.owner_wlc_ip=?
                  AND i.closed_utc IS NOT NULL AND i.close_reason='OPERATOR_CLOSED'
                  AND a.action_type='CLOSE' LIMIT 1""",(previous,ap,owner)).fetchone() is not None

    def record_observation(self, payload):
        return self.record_observations((payload,))[0]

    def record_observations(self, payloads):
        now = _ts(self.clock())
        with self._write() as db:
            results = [self._observe(db, item, now) for item in payloads]
            self._limits(db, now)
        return results

    def _observe(self, db, p, now):
        key = p.get("ap_key")
        shared = isinstance(key,str) and re.fullmatch(r"service-group:[0-9a-f]{64}",key) is not None
        if shared and not (p.get("diag_class") == "COMMON_SERVICE" and p.get("entry_reason") == "WLC_ASSOC_FAILURE"
                and p.get("observation_quality") == "OBSERVED" and p.get("evidence",{}).get("reason") in {"AAA","DHCP","DNS"}
                and p["evidence"].get("affected_count",0) >= 2):
            raise ValueError("HANG_COMMON_SERVICE_CONTEXT_INVALID")
        ap = key if shared else _ap(key)
        quality = _enum(p.get("observation_quality", "UNKNOWN"), QUALITIES)
        reason = p.get("entry_reason") or None
        if reason:
            _enum(reason, REASONS - {"OPERATOR_REPORT"})
        stage = p.get("stage") or None
        if stage:
            _enum(stage, STAGES)
        close = p.get("close_reason") or None
        if close:
            _enum(close, CLOSE - {"OPERATOR_CLOSED"})
        if stage == "RECOVERED" and close != "RECOVERED_OBSERVED":
            raise ValueError("HANG_RECOVERY_REASON_REQUIRED")
        if close == "RECOVERED_OBSERVED" and (stage != "RECOVERED" or quality != "OBSERVED"):
            raise ValueError("HANG_VALID_RECOVERY_REQUIRED")
        run = _text(p.get("run_id"), required=True)
        source = _text(p.get("source_cmd"), required=True)
        radio = _text(p.get("radio_id"))
        observed = _ts(p.get("observed_utc"))
        if observed is None:
            raise ValueError("HANG_OBSERVATION_TIME_REQUIRED")
        kind = _text(p.get("event_type")) or close or (reason or "STAGE_" + (stage or "WATCH"))
        seen = db.execute("SELECT incident_id FROM hang_events WHERE dedupe_key=?",
                          (_key(ap, radio, source, run, kind),)).fetchone()
        if seen:
            return seen[0]
        state = _one(db, "SELECT * FROM hang_ap_state WHERE ap_key=?", (ap,)) or _empty_state(ap)
        if state["last_sample_utc"] is not None and observed < state["last_sample_utc"]:
            return None
        owner = _text(p.get("owner_wlc_ip")) or state["owner_wlc_ip"]
        cluster = _text(p.get("cluster_group")) or state["cluster_group"]
        session = _text(str(p.get("session_gen", state["session_gen"])))
        same_scope = bool(owner and session and owner == state["owner_wlc_ip"] and session == state["session_gen"])
        incident = _one(db, "SELECT * FROM hang_incidents WHERE ap_key=? AND closed_utc IS NULL", (ap,))
        if not incident and p.get("event_type") in {"UPLINK_COUNTER_STALL", "CRASH_EDGE", "RADIO_COUNTER_CHANGE"} and not reason:
            return None
        owner_changed = bool(incident and owner and incident["owner_wlc_ip"]
                             and owner != incident["owner_wlc_ip"])
        if owner_changed:
            if quality != "OBSERVED" or "OWNER_CHANGED" not in (close, kind):
                return None
            # Never carry the previous owner's streak / recovery into the next context.
            close = kind = "OWNER_CHANGED"
            stage = None
        if quality != "OBSERVED" and close not in {"EXCLUDED_POLICY", "AP_DISAPPEARED"}:
            reason = stage = close = None
        if not incident and reason and not close:
            incident = _new_incident(db, ap, owner, cluster, reason, now)
        if incident:
            if not incident["owner_wlc_ip"] and owner:
                incident.update(owner_wlc_ip=owner, cluster_group=cluster)
            first_source = bool(reason) and not db.execute("""SELECT 1 FROM hang_events
                WHERE incident_id=? AND source_cmd=? AND radio_id=? AND event_type=? LIMIT 1""",
                (incident["incident_id"], source, radio, reason)).fetchone()
            exclusion = json.loads(state["snapshot_json"]).get("policy_excluded_utc") if reason and same_scope else None
            renewed = bool(reason and exclusion is not None and observed > exclusion and not db.execute(
                """SELECT 1 FROM hang_events WHERE incident_id=? AND event_type=? AND source_cmd=?
                   AND radio_id=? AND observed_utc>? LIMIT 1""",
                (incident["incident_id"], kind, source, radio, exclusion)).fetchone())
            changed = bool(close or stage and stage != incident["stage"] or renewed or
                           reason and incident["first_auto_utc"] is None or p.get("event_type") or first_source)
            if changed or shared:
                if reason and incident["first_auto_utc"] is None:
                    incident["first_auto_utc"] = now
                    incident["first_observed_utc"] = observed
                if stage:
                    incident["stage"] = stage
                if p.get("diag_class"):
                    incident["diag_class"] = _enum(p["diag_class"], {"AP03","AP04","AP05","AP06","COMMON_SERVICE","UNKNOWN"})
                if close == "RECOVERED_OBSERVED":
                    incident["recovered_utc"] = observed
                    if incident["symptom_flags"] == "[]" or incident["service_impact"] == "RECOVERY_CONFIRMED":
                        incident.update(close_reason=close, closed_utc=now)
                elif close:
                    incident.update(close_reason=close, closed_utc=now)
                evidence = p.get("evidence", {})
                _event(db, incident, radio=radio, kind=kind, source=source, run=run, observed=observed,
                       device=_ts(p.get("device_ts_utc")), evidence=evidence, now=now)
                _save_header(db, incident)
            _sync_state(state, incident)
        if "snapshot" in p:
            state["snapshot_json"] = _snapshot(state, p["snapshot"], source=source, quality=quality,
                                               observed=observed, same_scope=same_scope)
        elif _SAMPLE_SOURCES.get(source, source) in {"radio", "bss"}:
            state["snapshot_json"] = _snapshot(state, {}, source=source, quality=quality,
                                               observed=observed, same_scope=same_scope, retain_snapshot=True)
        elif not same_scope:
            state["snapshot_json"] = "{}"
        optional = _optional_evidence(p, source=source, quality=quality, reason=reason, stage=stage,
                                      observed=observed, incident=incident)
        if optional and not shared and owner and session:
            field, summary = optional
            snapshot = json.loads(state["snapshot_json"])
            optional_states = snapshot.setdefault("optional_evidence", {})
            prev = optional_states.get(field) or {}
            if observed > prev.get("observed_utc", -1):
                optional_states[field] = summary
                state["snapshot_json"] = _object(snapshot, 65536)
        if not same_scope:
            state.update(last_valid_utc=None, last_valid_run_id=None)
        if shared:
            return incident["incident_id"] if incident else None
        state.update(owner_wlc_ip=owner, cluster_group=cluster, observation_quality=quality,
                     session_gen=session, updated_utc=now, last_sample_utc=observed)
        if quality == "OBSERVED":
            state.update(last_valid_utc=observed, last_valid_run_id=run)
        _save_state(db, state)
        return incident["incident_id"] if incident else None

    def operator_action(self, payload, *, actor):
        p = payload
        kind = _enum(p.get("action_type"), ACTIONS)
        actor = _text(actor, 256, required=True)
        request = _text(p.get("request_id"), 128, required=True)
        digest = _key(actor, p)
        symptom = p.get("symptom_type") or None
        if symptom or kind in {"REPORT", "CONFIRM_IMPACT", "RETEST"}:
            _enum(symptom, SYMPTOMS)
        original = p.get("original_ap")
        if original is not None and type(original) is not bool:
            raise ValueError("HANG_RETEST_TARGET_INVALID")
        result = p.get("retest_result") or None
        if kind == "RETEST":
            _enum(result, {"SUCCESS", "FAILURE", "UNKNOWN"})
        now = _ts(self.clock())
        action_time = _ts(p.get("action_utc"))
        if action_time is not None and action_time > now:
            raise ValueError("HANG_ACTION_IN_FUTURE")
        if kind != "REPORT" and action_time is None:
            action_time = now
        base = p.get("base_revision")
        if base is not None and (type(base) is not int or base < 0):
            raise ValueError("HANG_REVISION_INVALID")
        ident = _text(p.get("incident_id"))
        with self._write() as db:
            from .data_reset_history import action_is_retained
            if action_is_retained(db, "hang", request):
                raise HangConflict("HANG_REQUEST_ID_REUSED")
            replay = _one(db, "SELECT incident_id, request_hash FROM hang_operator_actions WHERE request_id=?", (request,))
            if replay:
                if not hmac.compare_digest(replay["request_hash"], digest):
                    raise HangConflict("HANG_REQUEST_ID_REUSED")
                return _header(db,_one(db, "SELECT * FROM hang_incidents WHERE incident_id=?", (replay["incident_id"],)))
            if ident:
                incident = _one(db, "SELECT * FROM hang_incidents WHERE incident_id=?", (ident,))
                if incident is None:
                    raise KeyError("HANG_INCIDENT_NOT_FOUND")
                if base != incident["current_revision"] or incident["closed_utc"] is not None and kind == "CLOSE":
                    raise HangConflict("HANG_REVISION_CONFLICT")
                ap = incident["ap_key"]
                if ap.startswith("service-group:") and kind not in {"MITIGATION","CLOSE"}:
                    raise HangConflict("HANG_PHYSICAL_AP_REQUIRED")
                if p.get("ap_key") and _ap(p["ap_key"]) != ap:
                    raise HangConflict("HANG_AP_CHANGED")
            else:
                if kind != "REPORT":
                    raise ValueError("HANG_INCIDENT_REQUIRED")
                ap = _ap(p.get("ap_key"))
                if action_time is not None and db.execute("""SELECT 1 FROM hang_incidents WHERE ap_key=?
                        AND closed_utc>=? LIMIT 1""", (ap, action_time)).fetchone():
                    raise HangConflict("HANG_REPORT_CONTEXT_AMBIGUOUS")
                incident = _one(db, "SELECT * FROM hang_incidents WHERE ap_key=? AND closed_utc IS NULL", (ap,))
                if base is not None and (not incident or base != incident["current_revision"]):
                    raise HangConflict("HANG_REVISION_CONFLICT")
            state = _one(db, "SELECT * FROM hang_ap_state WHERE ap_key=?", (ap,)) or _empty_state(ap)
            if not incident:
                incident = _new_incident(db, ap, state["owner_wlc_ip"], state["cluster_group"],
                                         "OPERATOR_REPORT", now)
            revision = incident["current_revision"] + 1
            values = [_text(p.get(key), size) or None for key, size in
                      (("bssid",64),("last_ok_step",128),("first_fail_step",128),
                       ("neighbor_check",512),("note",2048))]
            bssid, last_ok, first_fail, neighbor, note = values
            if bssid and not MAC.fullmatch(bssid):
                raise ValueError("HANG_BSSID_INVALID")
            db.execute("""INSERT INTO hang_operator_actions(request_id,incident_id,base_revision,
                action_type,symptom_type,bssid,last_ok_step,first_fail_step,neighbor_check,actor,note,
                action_utc,created_utc,revision,retest_result,original_ap,request_hash)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (request,incident["incident_id"],base,kind,symptom,bssid,last_ok,first_fail,neighbor,
                 actor,note,action_time,now,revision,result,original,digest))
            symptoms = set(json.loads(incident["symptom_flags"]))
            if kind in {"REPORT", "CONFIRM_IMPACT"}:
                symptoms.add(symptom)
                incident["symptom_flags"] = _json(sorted(symptoms))
            if kind == "REPORT":
                if incident["first_registered_utc"] is None:
                    incident["first_registered_utc"] = now
                if action_time is not None:
                    first = incident["first_report_utc"]
                    incident["first_report_utc"] = min(first, action_time) if first is not None else action_time
            if kind == "CONFIRM_IMPACT":
                incident["service_impact"] = "IMPACT_CONFIRMED"
            if kind == "RETEST" and symptom not in symptoms:
                raise ValueError("HANG_SYMPTOM_NOT_REPORTED")
            if kind in {"REPORT", "CONFIRM_IMPACT", "RETEST"}:
                self._impact(db, incident, symptoms)
                if (incident["stage"] == "RECOVERED" and incident["service_impact"] == "RECOVERY_CONFIRMED"
                        and incident["closed_utc"] is None):
                    incident.update(close_reason="RECOVERED_OBSERVED", closed_utc=now)
            if kind == "CLOSE":
                incident.update(close_reason="OPERATOR_CLOSED", closed_utc=now)
            _event(db, incident, radio="", kind=kind, source="OPERATOR", run=request,
                   observed=action_time, device=None, evidence={"symptom_type":symptom}, now=now)
            _save_header(db, incident)
            if not ap.startswith("service-group:") and (incident["closed_utc"] is None or
                    state["active_incident_id"] == incident["incident_id"]):
                _sync_state(state, incident)
                state["updated_utc"] = now
                _save_state(db, state)
            self._limits(db, now)
            return _header(db,incident)

    @staticmethod
    def _impact(db, incident, symptoms):
        # Replay by the actual test time. Delayed entry of an older test cannot
        # reverse a later failure or claim recovery on the neighboring AP.
        rows = db.execute("""SELECT action_type,symptom_type,retest_result,original_ap,
            COALESCE(action_utc,created_utc) AS tested FROM hang_operator_actions
            WHERE incident_id=? AND action_type IN ('CONFIRM_IMPACT','REPORT','RETEST')
            ORDER BY tested,revision""", (incident["incident_id"],))
        successes = {}
        confirmed = False
        for action, symptom, result, original, tested in rows:
            if action == "RETEST" and not original:
                continue
            if action == "RETEST" and result == "SUCCESS":
                successes[symptom] = tested
            elif action != "RETEST" or result == "FAILURE":
                successes.pop(symptom, None)
                confirmed |= action == "CONFIRM_IMPACT" or result == "FAILURE"
        if symptoms and symptoms <= successes.keys():
            incident.update(service_impact="RECOVERY_CONFIRMED",
                            service_recovered_utc=max(successes[s] for s in symptoms))
        else:
            incident.update(service_impact="IMPACT_CONFIRMED" if confirmed else "UNVERIFIED",
                            service_recovered_utc=None)

    @staticmethod
    def _history_scope(owner_windows):
        if owner_windows is None:
            return "", ()
        windows = tuple(owner_windows)
        if not windows or len(windows) > 256:
            return "0", ()
        at = "COALESCE(first_observed_utc, first_report_utc, first_registered_utc)"
        term = f"(owner_wlc_ip=? AND {at}>=? AND {at}<?)"
        return "(" + " OR ".join([term] * len(windows)) + ")", tuple(
            value for row in windows for value in row)

    def list_incidents(self, *, limit=50, offset=0, ap_key=None, stage=None, cluster_group=None, owner_windows=None):
        _page(limit, offset)
        terms, args = [], []
        for field, value in (("ap_key", ap_key), ("stage", stage), ("cluster_group", cluster_group)):
            if value is not None:
                terms.append(field + "=?")
                args.append(value)
        scoped, binds = self._history_scope(owner_windows)
        if scoped:
            terms.append(scoped)
            args.extend(binds)
        where = " WHERE " + " AND ".join(terms) if terms else ""
        with self._read() as db:
            if db is None:
                return []
            rows = _rows(db, "SELECT * FROM hang_incidents" + where +
                         " ORDER BY updated_utc DESC,incident_id LIMIT ? OFFSET ?", (*args, limit, offset))
            return [_header(db,row) for row in rows]

    def detail(self, incident_id, *, revision=None, limit=100, offset=0, owner_windows=None):
        _page(limit, offset)
        if revision is not None and (type(revision) is not int or revision < 1):
            raise ValueError("HANG_REVISION_INVALID")
        with self._read() as db:
            scoped, binds = self._history_scope(owner_windows)
            row = _one(db, "SELECT * FROM hang_incidents WHERE incident_id=?" +
                       (" AND " + scoped if scoped else ""), (incident_id, *binds)) if db else None
            if not row:
                raise KeyError("HANG_INCIDENT_NOT_FOUND")
            if revision is not None and revision > row["current_revision"]:
                raise KeyError("HANG_REVISION_NOT_FOUND")
            where = " WHERE incident_id=?"
            args = [incident_id]
            if revision is not None:
                where += " AND revision=?"
                args.append(revision)
            row = _header(db,row)
            row["events"] = _rows(db, "SELECT * FROM hang_events" + where +
                                  " ORDER BY revision DESC LIMIT ? OFFSET ?", (*args, limit, offset))
            for event in row["events"]:
                event["evidence"] = json.loads(event.pop("evidence_json"))
            row["actions"] = _rows(db, """SELECT action_id,request_id,incident_id,base_revision,action_type,
                symptom_type,bssid,last_ok_step,first_fail_step,neighbor_check,actor,note,action_utc,
                created_utc,revision,retest_result,original_ap FROM hang_operator_actions""" +
                where + " ORDER BY revision DESC LIMIT ? OFFSET ?", (*args, limit, offset))
            row["ap_state"] = (_state(_one(db, _STATE_SQL + " WHERE s.ap_key=?", (row["ap_key"],)))
                               if owner_windows is None else None)
            return row

    def ap_summary(self, ap_key):
        with self._read() as db:
            return _state(_one(db, _STATE_SQL + " WHERE s.ap_key=?", (_ap(ap_key),))) if db else None

    def page_status(self, ap_keys, *, now=None):
        keys = tuple(dict.fromkeys(ap_keys))
        if not keys:
            return {}
        if len(keys) > 500:
            raise ValueError("HANG_PAGE_INVALID")
        with self._read() as db:
            if db is None:
                return {}
            placeholders = ",".join("?" for _ in keys)
            eligible, params = _badge_eligibility(now)
            rows = _rows(db, f"""SELECT s.ap_key,s.observation_quality AS quality,s.stage,
                s.service_impact,s.last_valid_utc,
                CASE WHEN {eligible} THEN s.stage ELSE NULL END AS badge
                FROM hang_ap_state s WHERE s.ap_key IN ({placeholders})""", (*params, *keys))
            if now is not None:
                for row in rows:
                    at = row["last_valid_utc"]
                    if row["quality"] == "OBSERVED" and (at is None or not 0 <= now - at <= _BADGE_MAX_AGE):
                        row["coverage"] = "stale"
            return {r.pop("ap_key"): r for r in rows}


    def noc_current_rows(self, *, now, owner_windows, review=False):
        """Read a bounded list of current badges for already-proven owner intervals.

        None means the scope, ledger or full result was not available; it must
        not support an all-clear conclusion. Rows are server-internal join keys.
        """
        if (type(now) is not int or not 0 <= now < 2**63
                or type(owner_windows) not in (tuple,list) or not 1 <= len(owner_windows) <= 128):
            return None
        owners = set()
        owner_starts = {}
        for window in owner_windows:
            if type(window) not in (tuple,list) or len(window) != 3:
                return None
            owner, start, end = window
            if (type(owner) is not str or not owner or len(owner) > 128 or "\0" in owner
                    or owner in owners or type(start) is not int or type(end) is not int
                    or not 0 <= start <= now < end < 2**63):
                return None
            owners.add(owner)
            owner_starts[owner] = start
        predicate = " OR ".join(
            ["(s.owner_wlc_ip=? AND s.last_valid_utc>=? AND s.last_valid_utc<?)"] * len(owners))
        owner_params = tuple(value for window in owner_windows for value in window)
        eligible, badge_params = _badge_eligibility(now)
        with self._read() as db:
            if db is None:
                return None
            # Review-only interval joins the exact, still-open incident
            # to its matching physical AP/current owner. Its earliest
            # automatic observation may predate the authorized owner window;
            # that timestamp is then withheld, not clamped or guessed.
            first = (""", (SELECT i.first_observed_utc FROM hang_incidents i
              WHERE i.incident_id=s.active_incident_id AND i.ap_key=s.ap_key
                AND i.owner_wlc_ip=s.owner_wlc_ip AND i.closed_utc IS NULL
                AND i.first_observed_utc>COALESCE(json_extract(s.snapshot_json,'$.policy_excluded_utc'),-1))
                AS first_observed_utc""" if review else "")
            rows = _rows(db, f"""SELECT s.ap_key, s.owner_wlc_ip, s.stage, s.last_valid_utc, s.active_incident_id {first}
                FROM hang_ap_state s WHERE ({predicate}) AND s.ap_key NOT LIKE 'service-group:%' AND {eligible}
                ORDER BY s.last_valid_utc DESC, s.ap_key LIMIT 129""", (*owner_params,*badge_params))
        if review:
            for row in rows:
                lo,last=row.get("first_observed_utc"),row.get("last_valid_utc")
                if (type(lo) not in (int,float) or type(last) not in (int,float)
                        or not math.isfinite(lo) or not math.isfinite(last)
                        or not owner_starts[row["owner_wlc_ip"]] <= lo <= last
                        or lo!=int(lo) or last!=int(last)):
                    row["first_observed_utc"]=None
                else:row["first_observed_utc"]=int(lo)
        return rows if len(rows) <= 128 else None


    def reserve_alert(self, ap, incident, owner, session, now, cooldown):
        """Atomically admit one fresh notice; a restart must not erase the cooldown."""
        eligible, params = _badge_eligibility(now)
        with self._write() as db:
            cursor = db.execute(f"""INSERT INTO hang_alert_cooldown(incident_id,admitted_utc)
                SELECT s.active_incident_id,? FROM hang_ap_state s WHERE s.ap_key=?
                AND s.active_incident_id=? AND s.owner_wlc_ip=? AND s.session_gen=?
                AND {eligible}
                ON CONFLICT(incident_id) DO UPDATE SET admitted_utc=excluded.admitted_utc
                WHERE hang_alert_cooldown.admitted_utc <= excluded.admitted_utc - ?""",
                (now, ap, incident, owner, session, *params, cooldown))
            return cursor.rowcount == 1

    def release_alert(self, incident, admitted_at):
        """Release only this publisher's reservation if its queue rejected it."""
        with self._write() as db:
            db.execute("DELETE FROM hang_alert_cooldown WHERE incident_id=? AND admitted_utc=?",
                       (incident, admitted_at))


    def open_states(self):
        with self._read() as db:
            if db is None:
                return []
            return [_state(r) for r in _rows(db, _STATE_SQL + " WHERE s.active_incident_id IS NOT NULL")]

    def recent_reports(self, owner, session, after, now, limit):
        """Read only committed operator reports attached to this live owner and generation."""
        with self._read() as db:
            if db is None:
                return []
            return _rows(db, """SELECT a.action_id,a.symptom_type,a.incident_id,a.created_utc,s.ap_key
                FROM hang_operator_actions a JOIN hang_ap_state s ON s.active_incident_id=a.incident_id
                WHERE a.action_id>? AND a.action_type='REPORT' AND a.created_utc BETWEEN ? AND ?
                AND s.owner_wlc_ip=? AND s.session_gen=? AND s.observation_quality='OBSERVED'
                ORDER BY a.action_id LIMIT ?""",(after,now-900,now,owner,session,min(32,max(0,limit))))

    def summary(self, *, now=None, owner_windows=None):
        where, owner_params = "", ()
        if owner_windows is not None:
            windows = tuple(owner_windows)
            if not windows or len(windows) > 128:
                return []
            predicate = "(s.owner_wlc_ip=? AND s.last_valid_utc>=? AND s.last_valid_utc<?)"
            where = "WHERE " + " OR ".join([predicate] * len(windows))
            owner_params = tuple(value for window in windows for value in window)
        with self._read() as db:
            if db is None:
                return []
            # Preserve the sustained count drop in its timeline while excluding
            # a normal mass departure from the count of suspected AP hangs.
            fresh, params = _badge_freshness(now)
            eligible, badge_params = _badge_eligibility(now)
            return _rows(db, f"""SELECT s.cluster_group,
                SUM(CASE WHEN observation_quality='OBSERVED'{fresh} THEN 1 ELSE 0 END) AS observed,
                SUM(CASE WHEN {eligible} THEN 1 ELSE 0 END) AS suspected,
                MAX(last_valid_utc) AS last_valid_utc
                FROM hang_ap_state s {where} GROUP BY s.cluster_group ORDER BY s.cluster_group""",
                (*params, *badge_params, *owner_params))

    def lead_counts(self):
        """Count qualifying and excluded incident headers in one read-only pass."""
        with self._read() as db:
            counts = {}
            for facts in db.execute(_LEAD_FACTS+" WHERE i.ap_key NOT LIKE 'service-group:%'") if db is not None else ():
                status,_ = _lead_result(facts)
                counts[status] = counts.get(status,0)+1
            return counts

    def _prune(self, db, now):
        db.execute("""DELETE FROM hang_alert_cooldown WHERE incident_id IN
            (SELECT incident_id FROM hang_incidents WHERE closed_utc IS NOT NULL)""")
        cutoff = now - self.raw_retention_days * 86400
        # Only top-level raw is retained as event-local CLI text. All normalized
        # evidence, open incidents, timestamps and immutable revisions survive.
        return db.execute("""UPDATE hang_events SET evidence_json=json_remove(evidence_json,'$.raw'),
            raw_expired=1 WHERE raw_expired=0 AND json_type(evidence_json,'$.raw') IS NOT NULL
            AND incident_id IN (SELECT incident_id FROM hang_incidents WHERE closed_utc <= ?)""",
            (cutoff,)).rowcount

    def prune_raw(self):
        with self._write() as db:
            return self._prune(db, _ts(self.clock()))

    def _limits(self, db, now):
        if now >= self.next_prune:
            self._prune(db, now)
        if db.execute("SELECT COUNT(*) FROM hang_events").fetchone()[0] > MAX_EVENTS:
            raise HangCapacityError("HANG_EVENT_LIMIT")
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        if db.execute("PRAGMA page_count").fetchone()[0] * page_size > MAX_BYTES:
            # Count only the Hang tables and indexes in the shared core.
            try:
                size = db.execute("""SELECT COALESCE(SUM(pgsize),0) FROM dbstat WHERE name IN
                    (SELECT name FROM sqlite_schema WHERE tbl_name GLOB 'hang_*')""").fetchone()[0]
            except sqlite3.OperationalError as exc:
                if "no such table: dbstat" not in str(exc):
                    raise
                # Some Windows builds lack dbstat. Use a conservative size estimate
                # for the Hang tables without counting unrelated RF history.
                size = self._storage_size(db)
            if size > MAX_BYTES:
                raise HangCapacityError("HANG_STORAGE_LIMIT")
        # Next retry always checks quotas and can re-run pruning explicitly.
        self.next_prune = now + 3600 if now >= self.next_prune else self.next_prune

    @staticmethod
    def _storage_size(db):
        # Conservative accounting on builds without dbstat. Lengths include text
        # and index keys, with per-record/page overhead for the bounded side tables.
        total = 0
        for table in ("hang_events","hang_incidents","hang_ap_state","hang_operator_actions","hang_alert_cooldown"):
            cols = [c[1] for c in db.execute("PRAGMA table_info(" + table + ")")]
            fields = "+".join("COALESCE(length(CAST(" + c + " AS BLOB)),0)" for c in cols)
            total += db.execute("SELECT COALESCE(SUM(" + fields + "+384),0) FROM " + table).fetchone()[0]
        return total

    def export(self, incident_id, *, owner_windows=None):
        """Create one masked TAC dossier. No raw text, device addresses or free text leave it."""
        salt = secrets.token_bytes(32)
        with self._read() as db:
            scoped, binds = self._history_scope(owner_windows)
            row = _one(db, "SELECT * FROM hang_incidents WHERE incident_id=?" +
                       (" AND " + scoped if scoped else ""), (incident_id, *binds)) if db else None
            if row is None:
                raise KeyError("HANG_INCIDENT_NOT_FOUND")
            header = _header(db,row)
            result = {key: header[key] for key in (
                "entry_reason", "diag_class", "stage", "service_impact", "symptom_flags", "close_reason",
                "first_auto_utc", "first_observed_utc", "first_report_utc", "first_registered_utc",
                "recovered_utc", "service_recovered_utc", "closed_utc", "current_revision")}
            result["masked"] = True
            result["events"] = []
            for rev, kind, observed, created, expired, encoded in db.execute("""SELECT revision,event_type,
                observed_utc,created_utc,raw_expired,evidence_json FROM hang_events WHERE incident_id=?
                ORDER BY revision""", (incident_id,)):
                allowed = (REASONS | CLOSE | ACTIONS | {"RADIO_COUNTER_CHANGE","UPLINK_COUNTER_STALL","CRASH_EDGE"}
                           | {"SOURCE_" + s for s in STAGES}
                           | {"STAGE_" + s for s in STAGES})
                item = dict(revision=rev, event_type=kind if kind in allowed else "EVIDENCE",
                            observed_utc=observed, created_utc=created, raw_expired=bool(expired))
                item["evidence"] = _masked_evidence(json.loads(encoded), salt)
                result["events"].append(item)
            result["actions"] = _rows(db, """SELECT revision,action_type,symptom_type,action_utc,
                created_utc,retest_result,original_ap FROM hang_operator_actions WHERE incident_id=?
                ORDER BY revision""", (incident_id,))
            return result


def _masked_evidence(evidence, salt):
    from .hang_support import public_measurements
    normalized = public_measurements(evidence)
    # Keep correlation within this export only. Neither addresses embedded in
    # arbitrary text nor unknown field names are copied to the output.
    clients = []
    macs = evidence.get("client_macs", [])
    if not isinstance(macs, list):
        macs = []
    for candidate in [evidence.get("client_mac"), *macs]:
        if isinstance(candidate, str) and MAC.fullmatch(candidate):
            mac = candidate.lower()
            tail = hmac.new(salt, mac.encode("ascii"), hashlib.sha256).hexdigest()[:6]
            clients.append(mac[:9] + ":".join(tail[i:i+2] for i in (0, 2, 4)))
    if clients:
        normalized["client_macs"] = clients
    return normalized
