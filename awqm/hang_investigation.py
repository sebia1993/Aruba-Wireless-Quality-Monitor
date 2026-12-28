"""UI-014 (§15.3–15.5.1, FIX-03, V141-02, V141-09) Manual Hang Report, Alert Dedup & Approved Investigation Manager.

Key invariants:
- Manual VOC/operator report registration works for ANY service AP regardless of auto-candidate presence,
  executes 0 extra SSH commands, and never fabricates ``first_auto_utc``.
- Passive auto-evaluation ``UNKNOWN`` or ``OBSERVED`` never auto-closes a manual incident.
- Approved single-AP investigation requires explicit operator approval bound to
  ``(incident_id, physical_ap_id, owner_wlc_id, allowed_commands, actor, expiry)``.
- Enforces max 1 active investigation per WLC, bounded wait queue (5m wait limit + 5m execution limit),
  re-validates owner/freshness/CPU/recovery before dispatching, and uses
  ``worker.submit_approved_investigation(...)`` so it works without ``runtime-scope.json`` while
  blocking unapproved Path A/B auto-execution.
- Alert deduplication suppresses repeat notifications for the same incident for 30 minutes (configurable)
  without suppressing distinct APs or new incidents.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from .service_config import safe_path

INVESTIGATION_DB = "data/hang-investigations.sqlite3"
DEFAULT_WAIT_LIMIT_SECONDS = 300
DEFAULT_EXEC_LIMIT_SECONDS = 300
DEFAULT_ALERT_COOLDOWN_SECONDS = 1800
MAX_QUEUE_PER_WLC = 16
MAX_QUEUE_GLOBAL = 64

SYMPTOM_TYPES = frozenset((
    "comm_stall",        # 연결 유지·통신 정체
    "join_fail",         # 신규 접속 실패
    "ap_drop",           # AP 관측 소실
    "radio_bss_loss",    # Radio/BSSID 소실
    "client_drop",       # 단말 활동 급감
    "other",
))

REPORT_CHANNELS = frozenset(("voc", "operator", "auto"))

# Strictly single-AP read-only commands allowed under single-AP operator approval.
# Bulk commands (e.g. WLC-wide failure table) and control/reboot commands are explicitly excluded.
APPROVED_SINGLE_AP_COMMANDS = frozenset((
    "show ap debug client-table",
    "show ap debug radio-stats",
    "show ap debug port-status",
    "show ap debug crash-info",
    "show ap debug association-failure-ap",
))

FORBIDDEN_INVESTIGATION_TOKENS = ("apboot", "reload", "reboot", "write", "configure", "clear ", " all")

ACTIVE_JOB_STATES = frozenset(("QUEUED", "RUNNING"))
TERMINAL_JOB_STATES = frozenset((
    "COMPLETED",
    "PARTIAL",
    "DEFERRED",
    "CANCELLED",
    "EXPIRED",
    "FAILED",
    "UNSUPPORTED",
    "PERMISSION_DENIED",
    "HOLD_OWNER_CHANGED",
))


def validate_single_ap_commands(commands) -> tuple[str, ...]:
    if not commands or not isinstance(commands, (list, tuple)):
        raise ValueError("조사 명령 범위를 1개 이상 선택하세요.")
    cleaned = []
    seen = set()
    for raw in commands:
        if not isinstance(raw, str):
            raise ValueError("잘못된 조사 명령 형식입니다.")
        cmd = " ".join(raw.strip().split())
        low = cmd.lower()
        if any(tok in low for tok in FORBIDDEN_INVESTIGATION_TOKENS):
            raise ValueError(f"허용되지 않는 제어·일괄 명령입니다: {cmd}")
        if cmd not in APPROVED_SINGLE_AP_COMMANDS:
            raise ValueError(f"단일 AP 승인 범위에 포함되지 않는 명령입니다: {cmd}")
        if cmd not in seen:
            seen.add(cmd)
            cleaned.append(cmd)
    return tuple(cleaned)


class HangAlertDeduplicator:
    """Per-incident duplicate notification suppressor (default 30 min) with burst protection."""

    def __init__(self, *, cooldown_seconds: int = DEFAULT_ALERT_COOLDOWN_SECONDS, max_entries: int = 512, clock=time.time):
        self.cooldown_seconds = max(60, int(cooldown_seconds))
        self.max_entries = max(32, int(max_entries))
        self.clock = clock
        self._lock = threading.RLock()
        self._last_sent: dict[str, int] = {}

    def should_notify(self, incident_id: str, *, now: int | None = None, force: bool = False) -> tuple[bool, str]:
        if not isinstance(incident_id, str) or not incident_id.strip():
            raise ValueError("invalid incident_id")
        ts = int(self.clock()) if now is None else int(now)
        with self._lock:
            prev = self._last_sent.get(incident_id)
            if not force and prev is not None and 0 <= ts - prev < self.cooldown_seconds:
                remaining = self.cooldown_seconds - (ts - prev)
                return False, f"cooldown_active_{remaining}s"
            self._last_sent[incident_id] = ts
            if len(self._last_sent) > self.max_entries:
                oldest = sorted(self._last_sent.items(), key=lambda kv: kv[1])[: len(self._last_sent) - self.max_entries]
                for k, _ in oldest:
                    self._last_sent.pop(k, None)
            return True, "notify"

    def clear_incident(self, incident_id: str) -> None:
        with self._lock:
            self._last_sent.pop(incident_id, None)


def build_hang_balloon_payload(incident: dict) -> dict:
    """Format a safe tray balloon notification & read-only deep-link payload (V141-09).

    Clicking the notification navigates to the AP detail / incident view only —
    it NEVER triggers CLI investigation or AP reboot.
    """
    ap_name = str(incident.get("ap_name") or incident.get("physical_ap_id") or "AP 미확인")
    wlc = str(incident.get("owner_wlc_id") or "WLC 미확인")
    ap_up = incident.get("ap_up")
    up_label = "Up" if ap_up is True else ("Down" if ap_up is False else "상태 미확인")
    stage = str(incident.get("suspect_level") or incident.get("stage") or "Hang 의심")
    reason = str(incident.get("evidence_summary") or incident.get("symptom_type") or "관측 이상")
    inc_id = str(incident.get("incident_id") or "")
    ap_id = str(incident.get("physical_ap_id") or "")
    title = f"AWQM {stage} · {ap_name}"
    text = f"{wlc} · {ap_name} ({up_label}) · {reason[:80]}"
    if incident.get("masked_tray") is True:
        # The shell notification can appear on the lock screen. The exact
        # AP is resolved only in the existing access-controlled dashboard.
        ap_name, wlc, ap_id = "대상 AP 1대", "", ""
        if len(inc_id) != 32 or any(ch not in "0123456789abcdef" for ch in inc_id):
            inc_id = ""
        title = "AWQM AP 이상 의심"
        reason = {
            "join_fail": "신규 접속 실패",
            "comm_stall": "기존 단말 송수신 정체",
            "ap_drop": "AP 관측 소실",
            "radio_bss_loss": "Radio/BSSID 관측 소실",
            "client_drop": "단말 수 급감",
            "radio_error": "Radio 오류 증가",
        }.get(str(incident.get("symptom_type","")), "관측 이상")
        count, observed = incident.get("observed_clients"), incident.get("observed_at")
        detail = (f" · 정체 관측 {count}대" if incident.get("symptom_type") == "comm_stall"
                  and type(count) is int and 0 < count <= 10000 else "")
        timestamp = (datetime.fromtimestamp(observed, timezone(timedelta(hours=9))).strftime("%m-%d %H:%M KST")
                     if type(observed) is int and 0 < observed < 4_102_444_800 else "시각 미확인")
        text = f"{ap_name} · {reason}{detail} · {timestamp}. 누르면 근거를 확인합니다."
    # Strictly sanitized read-only fragment for AP detail deep-link (0 CLI side effects)
    safe_inc = "".join(ch for ch in inc_id if ch.isalnum() or ch in ("-", "_"))[:64]
    safe_ap = "".join(ch for ch in ap_id if ch.isalnum() or ch in ("-", "_", ":"))[:64]
    fragment = f"hang_incident={safe_inc}&ap={safe_ap}" if safe_inc else f"ap={safe_ap}"
    return {
        "title": title[:63],
        "text": text[:200],
        "incident_id": inc_id,
        "physical_ap_id": ap_id,
        "ap_name": ap_name,
        "owner_wlc_id": wlc,
        "ap_up": ap_up,
        "first_detected_utc": incident.get("first_auto_utc") or incident.get("recorded_at"),
        "evidence_summary": reason,
        "deep_link_fragment": fragment,
        "read_only_navigation": True,
    }


@dataclass(frozen=True)
class InvestigationApproval:
    approval_id: str
    incident_id: str
    physical_ap_id: str
    ap_name: str
    owner_wlc_id: str
    owner_wlc_ip: str
    commands: tuple[str, ...]
    actor: str
    approved_at: int
    queue_deadline: int
    exec_limit_seconds: int


class HangInvestigationManager:
    """Durable store and queue manager for manual Hang incidents (FIX-03) and approved investigations (§15.5)."""

    def __init__(
        self,
        state_root: Path | str,
        *,
        data_root: Path | str | None = None,
        wait_limit_seconds: int = DEFAULT_WAIT_LIMIT_SECONDS,
        exec_limit_seconds: int = DEFAULT_EXEC_LIMIT_SECONDS,
        alert_cooldown_seconds: int = DEFAULT_ALERT_COOLDOWN_SECONDS,
        clock=time.time,
    ):
        self.root = Path(state_root).resolve()
        self.db_path = (safe_path(self.root, INVESTIGATION_DB) if data_root is None
                        else safe_path(data_root, Path(INVESTIGATION_DB).name))
        self.wait_limit_seconds = max(30, min(600, int(wait_limit_seconds)))
        self.exec_limit_seconds = max(30, min(600, int(exec_limit_seconds)))
        self.clock = clock
        self._lock = threading.RLock()
        self.alerts = HangAlertDeduplicator(cooldown_seconds=alert_cooldown_seconds, clock=clock)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.db_path), timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    def _init_schema(self) -> None:
        with self._lock, closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS hang_incidents_v15 (
                    incident_id TEXT PRIMARY KEY,
                    physical_ap_id TEXT NOT NULL,
                    ap_name TEXT NOT NULL,
                    owner_wlc_id TEXT NOT NULL,
                    owner_wlc_ip TEXT NOT NULL DEFAULT '',
                    origin TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    symptom_type TEXT NOT NULL,
                    suspect_level TEXT NOT NULL DEFAULT 'SUSPECTED',
                    state TEXT NOT NULL DEFAULT 'OPEN',
                    ap_up INTEGER,
                    first_auto_utc INTEGER,
                    first_report_utc INTEGER,
                    recorded_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    observed_recovered_at INTEGER,
                    service_recovered_at INTEGER,
                    service_impact_confirmed INTEGER NOT NULL DEFAULT 0,
                    passive_quality TEXT NOT NULL DEFAULT 'UNKNOWN',
                    note TEXT NOT NULL DEFAULT '',
                    evidence_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_hang_inc_ap ON hang_incidents_v15(physical_ap_id, state);
                CREATE TABLE IF NOT EXISTS hang_investigations (
                    job_id TEXT PRIMARY KEY,
                    approval_id TEXT NOT NULL UNIQUE,
                    idempotency_key TEXT UNIQUE,
                    incident_id TEXT NOT NULL,
                    physical_ap_id TEXT NOT NULL,
                    ap_name TEXT NOT NULL,
                    owner_wlc_id TEXT NOT NULL,
                    owner_wlc_ip TEXT NOT NULL DEFAULT '',
                    commands_json TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    state TEXT NOT NULL,
                    approved_at INTEGER NOT NULL,
                    queue_deadline INTEGER NOT NULL,
                    exec_limit_seconds INTEGER NOT NULL,
                    started_at INTEGER,
                    finished_at INTEGER,
                    reason TEXT NOT NULL DEFAULT '',
                    result_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_hang_jobs_wlc ON hang_investigations(owner_wlc_id, state);
                CREATE INDEX IF NOT EXISTS idx_hang_jobs_inc ON hang_investigations(incident_id, state);
            """)
            db.commit()

    def _row_to_incident(self, row) -> dict:
        d = dict(row)
        d["ap_up"] = None if d["ap_up"] is None else bool(d["ap_up"])
        d["service_impact_confirmed"] = bool(d["service_impact_confirmed"])
        d["evidence"] = json.loads(d.pop("evidence_json", "{}"))
        d["first_report_unrecorded"] = d["first_report_utc"] is None
        return d

    def _row_to_job(self, row) -> dict:
        d = dict(row)
        d["commands"] = json.loads(d.pop("commands_json", "[]"))
        d["result"] = json.loads(d.pop("result_json", "{}"))
        return d

    # ── FIX-03: Manual VOC / Operator Report Registration (0 extra CLI) ──

    def register_manual_report(
        self,
        *,
        physical_ap_id: str,
        ap_name: str,
        owner_wlc_id: str,
        owner_wlc_ip: str = "",
        symptom_type: str = "comm_stall",
        channel: str = "voc",
        actual_report_utc: int | None = None,
        ap_up: bool | None = True,
        note: str = "",
        actor: str = "operator",
        evidence: dict | None = None,
    ) -> dict:
        """Register manual VOC or operator observation for ANY service AP (0 extra CLI, FIX-03).

        Links to an existing open incident for the same (physical_ap_id, owner_wlc_id, symptom_type) if present;
        otherwise allocates a manual incident ID without fabricating first_auto_utc.
        """
        if not physical_ap_id or not isinstance(physical_ap_id, str):
            raise ValueError("물리 AP ID가 필요합니다.")
        if symptom_type not in SYMPTOM_TYPES:
            raise ValueError(f"지원하지 않는 증상 유형입니다: {symptom_type}")
        if channel not in ("voc", "operator"):
            raise ValueError("접수 경로는 voc 또는 operator여야 합니다.")
        if actual_report_utc is not None:
            actual_report_utc = int(actual_report_utc)
            if actual_report_utc <= 0:
                raise ValueError("실제 신고 시각이 올바르지 않습니다.")
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            existing = db.execute(
                """SELECT * FROM hang_incidents_v15
                   WHERE physical_ap_id=? AND owner_wlc_id=? AND symptom_type=? AND state IN ('OPEN','OPEN_MANUAL')
                   ORDER BY recorded_at DESC LIMIT 1""",
                (physical_ap_id.strip(), owner_wlc_id, symptom_type),
            ).fetchone()
            if existing is not None:
                inc_id = existing["incident_id"]
                ev = json.loads(existing["evidence_json"] or "{}")
                reports = list(ev.get("manual_reports") or [])
                reports.append({
                    "channel": channel,
                    "actor": actor,
                    "recorded_at": now,
                    "actual_report_utc": actual_report_utc,
                    "note": str(note or "")[:500],
                })
                ev["manual_reports"] = reports[-20:]
                if evidence:
                    ev.update(evidence)
                first_rep = existing["first_report_utc"]
                if actual_report_utc is not None and (first_rep is None or actual_report_utc < first_rep):
                    first_rep = actual_report_utc
                db.execute(
                    """UPDATE hang_incidents_v15
                       SET first_report_utc=?, updated_at=?, note=?, evidence_json=?
                       WHERE incident_id=?""",
                    (first_rep, now, (note or existing["note"])[:500], json.dumps(ev, ensure_ascii=False), inc_id),
                )
                db.commit()
                row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (inc_id,)).fetchone()
                out = self._row_to_incident(row)
                out["linked_existing"] = True
                return out

            inc_id = f"hang-manual-{uuid.uuid4().hex[:10]}"
            ev = dict(evidence or {})
            ev["manual_reports"] = [{
                "channel": channel,
                "actor": actor,
                "recorded_at": now,
                "actual_report_utc": actual_report_utc,
                "note": str(note or "")[:500],
            }]
            db.execute(
                """INSERT INTO hang_incidents_v15(
                    incident_id, physical_ap_id, ap_name, owner_wlc_id, owner_wlc_ip,
                    origin, channel, symptom_type, suspect_level, state, ap_up,
                    first_auto_utc, first_report_utc, recorded_at, updated_at,
                    note, evidence_json
                ) VALUES(?, ?, ?, ?, ?, 'manual', ?, ?, 'MANUAL_REPORTED', 'OPEN_MANUAL', ?, NULL, ?, ?, ?, ?, ?)""",
                (
                    inc_id, physical_ap_id.strip(), str(ap_name or physical_ap_id)[:128],
                    str(owner_wlc_id or "")[:128], str(owner_wlc_ip or "")[:64],
                    channel, symptom_type,
                    None if ap_up is None else (1 if ap_up else 0),
                    actual_report_utc, now, now,
                    str(note or "")[:500], json.dumps(ev, ensure_ascii=False),
                ),
            )
            db.commit()
            row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (inc_id,)).fetchone()
            out = self._row_to_incident(row)
            out["linked_existing"] = False
            return out

    def record_auto_candidate(
        self,
        *,
        physical_ap_id: str,
        ap_name: str,
        owner_wlc_id: str,
        owner_wlc_ip: str = "",
        symptom_type: str = "ap_drop",
        suspect_level: str = "SUSPECTED",
        ap_up: bool | None = True,
        detected_utc: int | None = None,
        evidence: dict | None = None,
    ) -> tuple[dict, bool, str]:
        """Record or update an auto-detected Hang candidate and evaluate 30m alert dedup."""
        now = int(self.clock()) if detected_utc is None else int(detected_utc)
        with self._lock, closing(self._connect()) as db:
            existing = db.execute(
                """SELECT * FROM hang_incidents_v15
                   WHERE physical_ap_id=? AND state IN ('OPEN','OPEN_MANUAL')
                   ORDER BY recorded_at DESC LIMIT 1""",
                (physical_ap_id.strip(),),
            ).fetchone()
            if existing is not None:
                inc_id = existing["incident_id"]
                ev = json.loads(existing["evidence_json"] or "{}")
                if evidence:
                    ev.update(evidence)
                first_auto = existing["first_auto_utc"] if existing["first_auto_utc"] is not None else now
                db.execute(
                    """UPDATE hang_incidents_v15
                       SET suspect_level=?, first_auto_utc=?, updated_at=?, evidence_json=?
                       WHERE incident_id=?""",
                    (suspect_level, first_auto, now, json.dumps(ev, ensure_ascii=False), inc_id),
                )
                db.commit()
                row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (inc_id,)).fetchone()
            else:
                inc_id = f"hang-auto-{uuid.uuid4().hex[:10]}"
                db.execute(
                    """INSERT INTO hang_incidents_v15(
                        incident_id, physical_ap_id, ap_name, owner_wlc_id, owner_wlc_ip,
                        origin, channel, symptom_type, suspect_level, state, ap_up,
                        first_auto_utc, first_report_utc, recorded_at, updated_at,
                        note, evidence_json
                    ) VALUES(?, ?, ?, ?, ?, 'auto', 'auto', ?, ?, 'OPEN', ?, ?, NULL, ?, ?, '', ?)""",
                    (
                        inc_id, physical_ap_id.strip(), str(ap_name or physical_ap_id)[:128],
                        str(owner_wlc_id or "")[:128], str(owner_wlc_ip or "")[:64],
                        symptom_type, suspect_level,
                        None if ap_up is None else (1 if ap_up else 0),
                        now, now, now, json.dumps(evidence or {}, ensure_ascii=False),
                    ),
                )
                db.commit()
                row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (inc_id,)).fetchone()
        inc = self._row_to_incident(row)
        notify, reason = self.alerts.should_notify(inc["incident_id"], now=now)
        return inc, notify, reason

    def apply_passive_observation(self, incident_id: str, quality: str) -> dict | None:
        """Update passive observation quality.

        FIX-03 rule: passive UNKNOWN or OBSERVED (이상 미관측/판단 불가) MUST NOT auto-close
        a manual incident or cancel its queued investigation!
        """
        if quality not in ("UNKNOWN", "OBSERVED", "SUSPECTED", "STRONG_SUSPECTED", "UNOBSERVABLE"):
            raise ValueError("invalid passive observation quality")
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
            if row is None:
                return None
            # Never auto-close manual incidents based on passive UNKNOWN/OBSERVED
            db.execute(
                "UPDATE hang_incidents_v15 SET passive_quality=?, updated_at=? WHERE incident_id=?",
                (quality, now, incident_id),
            )
            db.commit()
            updated = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
            return self._row_to_incident(updated)

    def record_recovery(
        self,
        incident_id: str,
        *,
        source: str = "operator_confirmed",
        actor: str = "operator",
        reason: str = "",
    ) -> dict:
        """Record observed recovery or field service recovery, cancelling any queued investigation (FIX-03)."""
        if source not in ("observed", "operator_confirmed"):
            raise ValueError("source must be observed or operator_confirmed")
        now = int(self.clock())
        cancelled_jobs = []
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
            if row is None:
                raise KeyError(incident_id)
            if source == "operator_confirmed":
                db.execute(
                    """UPDATE hang_incidents_v15
                       SET service_recovered_at=?, state='RECOVERED_CONFIRMED', updated_at=?
                       WHERE incident_id=?""",
                    (now, now, incident_id),
                )
            else:
                # Keep observed recovery distinct from operator service recovery confirmation
                db.execute(
                    """UPDATE hang_incidents_v15
                       SET observed_recovered_at=?, updated_at=?
                       WHERE incident_id=?""",
                    (now, now, incident_id),
                )
            # Cancel any queued investigation so 0 extra CLI commands are sent after recovery
            queued = db.execute(
                "SELECT job_id FROM hang_investigations WHERE incident_id=? AND state='QUEUED'",
                (incident_id,),
            ).fetchall()
            for q in queued:
                db.execute(
                    """UPDATE hang_investigations
                       SET state='CANCELLED', finished_at=?, reason=?
                       WHERE job_id=?""",
                    (now, reason or f"recovered_{source}", q["job_id"]),
                )
                cancelled_jobs.append(q["job_id"])
            db.commit()
            updated = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
        out = self._row_to_incident(updated)
        out["cancelled_jobs"] = cancelled_jobs
        return out

    def get_incident(self, incident_id: str) -> dict | None:
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
            return self._row_to_incident(row) if row is not None else None

    def list_incidents(self, *, physical_ap_id: str | None = None, state: str | None = None, limit: int = 100) -> list[dict]:
        clauses = []
        args = []
        if physical_ap_id:
            clauses.append("physical_ap_id=?")
            args.append(physical_ap_id)
        if state:
            clauses.append("state=?")
            args.append(state)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(max(1, min(500, int(limit))))
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                f"SELECT * FROM hang_incidents_v15{where} ORDER BY updated_at DESC LIMIT ?",
                args,
            ).fetchall()
            return [self._row_to_incident(r) for r in rows]

    def ap_history_page(self, physical_ap_id: str, owner_wlc_id: str, offset: int, *, radio_tokens=()) -> dict:
        """A display-only page. Private notes, evidence and owner IP never leave this path."""
        if type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("invalid incident offset")
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                """SELECT incident_id, symptom_type, state, recorded_at, channel
                   FROM hang_incidents_v15
                   WHERE physical_ap_id IN (SELECT value FROM json_each(?)) AND owner_wlc_id=?
                   ORDER BY updated_at DESC, incident_id DESC LIMIT 9 OFFSET ?""",
                (json.dumps([physical_ap_id, *radio_tokens]), owner_wlc_id, offset),
            ).fetchall()
        return {"source": "physical_ap_incidents", "rows": [dict(row) for row in rows[:8]],
                "offset": offset, "has_next": len(rows) > 8 and offset + 8 <= 10000}

    # ── §15.5: User-Approved Single-AP Investigation Queue & Execution Gate ──

    def approve_and_queue(
        self,
        incident_id: str,
        *,
        physical_ap_id: str,
        ap_name: str,
        owner_wlc_id: str,
        owner_wlc_ip: str = "",
        commands: list[str] | tuple[str, ...] = ("show ap debug client-table",),
        actor: str = "operator",
        idempotency_key: str | None = None,
    ) -> dict:
        """Bind explicit operator approval to (incident, AP, owner WLC, commands, expiry) and enqueue."""
        validated_cmds = validate_single_ap_commands(commands)
        if not owner_wlc_id or not physical_ap_id:
            raise ValueError("대상 AP와 현재 owner WLC가 확인되어야 조사를 승인할 수 있습니다.")
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            inc = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (incident_id,)).fetchone()
            if inc is None:
                raise KeyError(incident_id)
            if inc["physical_ap_id"] != physical_ap_id:
                raise ValueError("승인 대상 AP가 사건의 물리 AP와 일치하지 않습니다.")
            if inc["state"] == "RECOVERED_CONFIRMED" or inc["service_recovered_at"] is not None:
                raise ValueError("이미 서비스 복구가 확인된 사건에는 상세 조사를 시작할 수 없습니다.")
            if idempotency_key:
                if db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' "
                              "AND name='reset_hang_investigation_archive'").fetchone() and db.execute(
                        "SELECT 1 FROM main.reset_hang_investigation_archive "
                        "WHERE kind='approval' AND request_key=?", (idempotency_key,)).fetchone():
                    raise ValueError("초기화 전 승인입니다. 새로 확인하고 요청하세요.")
                dup = db.execute(
                    "SELECT * FROM hang_investigations WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
                if dup is not None:
                    d = self._row_to_job(dup)
                    d["idempotent_replay"] = True
                    return d
            # Prevent duplicate active job for the same incident
            active_inc = db.execute(
                "SELECT * FROM hang_investigations WHERE incident_id=? AND state IN ('QUEUED','RUNNING') LIMIT 1",
                (incident_id,),
            ).fetchone()
            if active_inc is not None:
                d = self._row_to_job(active_inc)
                d["already_active"] = True
                return d
            # Enforce bounded wait queues
            wlc_q = db.execute(
                "SELECT COUNT(*) FROM hang_investigations WHERE owner_wlc_id=? AND state='QUEUED'",
                (owner_wlc_id,),
            ).fetchone()[0]
            global_q = db.execute(
                "SELECT COUNT(*) FROM hang_investigations WHERE state='QUEUED'",
            ).fetchone()[0]
            if wlc_q >= MAX_QUEUE_PER_WLC or global_q >= MAX_QUEUE_GLOBAL:
                raise ValueError("승인형 조사 대기열 상한에 도달했습니다. 기존 조사가 끝난 뒤 다시 요청하세요.")

            approval_id = f"appr-{uuid.uuid4().hex[:12]}"
            job_id = f"hang-approved-{uuid.uuid4().hex[:12]}"
            db.execute(
                """INSERT INTO hang_investigations(
                    job_id, approval_id, idempotency_key, incident_id, physical_ap_id, ap_name,
                    owner_wlc_id, owner_wlc_ip, commands_json, actor, state,
                    approved_at, queue_deadline, exec_limit_seconds, reason, result_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED', ?, ?, ?, '', '{}')""",
                (
                    job_id, approval_id, idempotency_key, incident_id, physical_ap_id,
                    str(ap_name or physical_ap_id)[:128], owner_wlc_id, owner_wlc_ip,
                    json.dumps(list(validated_cmds)), str(actor or "operator")[:128],
                    now, now + self.wait_limit_seconds, self.exec_limit_seconds,
                ),
            )
            db.commit()
            row = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
            return self._row_to_job(row)

    def dequeue_for_wlc(
        self,
        owner_wlc_id: str,
        *,
        current_owners: dict[str, str] | None = None,
        cpu_allowed: bool = True,
        freshness_ok: bool = True,
        session_ready: bool = True,
        worker=None,
    ) -> dict:
        """Select at most ONE queued approved job for ``owner_wlc_id`` and dispatch if safe.

        Enforces:
        - Max 1 RUNNING investigation per WLC
        - Queue wait deadline expiry (5m)
        - Recovery cancellation before dispatch
        - Owner WLC consistency check (prevents stale approval dispatch after AP failover)
        - CPU protection / freshness / session readiness priority
        - Uses ``worker.submit_approved_investigation(...)`` (works with ``core_only=True``, V141-02)
        """
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            # First expire any timed-out RUNNING job on this WLC
            running = db.execute(
                "SELECT * FROM hang_investigations WHERE owner_wlc_id=? AND state='RUNNING'",
                (owner_wlc_id,),
            ).fetchall()
            still_running = False
            for r in running:
                started = r["started_at"] or r["approved_at"]
                if now - started >= r["exec_limit_seconds"]:
                    db.execute(
                        "UPDATE hang_investigations SET state='EXPIRED', finished_at=?, reason='exec_limit_exceeded' WHERE job_id=?",
                        (now, r["job_id"]),
                    )
                else:
                    still_running = True
            db.commit()
            if still_running:
                return {"dispatched": False, "reason": "wlc_concurrency_limit_1"}

            # Inspect queued jobs in FIFO order
            queued = db.execute(
                "SELECT * FROM hang_investigations WHERE owner_wlc_id=? AND state='QUEUED' ORDER BY approved_at ASC",
                (owner_wlc_id,),
            ).fetchall()
            for q in queued:
                job_id = q["job_id"]
                if now > q["queue_deadline"]:
                    db.execute(
                        "UPDATE hang_investigations SET state='EXPIRED', finished_at=?, reason='queue_wait_expired' WHERE job_id=?",
                        (now, job_id),
                    )
                    db.commit()
                    continue
                inc = db.execute("SELECT * FROM hang_incidents_v15 WHERE incident_id=?", (q["incident_id"],)).fetchone()
                if inc is None or inc["state"] == "RECOVERED_CONFIRMED" or inc["observed_recovered_at"] is not None:
                    db.execute(
                        "UPDATE hang_investigations SET state='CANCELLED', finished_at=?, reason='recovered_before_execution' WHERE job_id=?",
                        (now, job_id),
                    )
                    db.commit()
                    continue
                if current_owners is not None:
                    live_owner = current_owners.get(q["physical_ap_id"])
                    if live_owner and live_owner != q["owner_wlc_id"]:
                        db.execute(
                            "UPDATE hang_investigations SET state='HOLD_OWNER_CHANGED', finished_at=?, reason=? WHERE job_id=?",
                            (now, f"owner_changed_to_{live_owner}", job_id),
                        )
                        db.commit()
                        continue
                # Routine collection / CPU / freshness protection has strict priority
                if not cpu_allowed:
                    return {"dispatched": False, "reason": "cpu_protection_deferred", "pending_job_id": job_id}
                if not freshness_ok:
                    return {"dispatched": False, "reason": "stale_data_deferred", "pending_job_id": job_id}
                if not session_ready:
                    return {"dispatched": False, "reason": "session_not_ready", "pending_job_id": job_id}

                # Dispatch single-AP approved job
                cmds = json.loads(q["commands_json"] or "[]")
                submitted = []
                if worker is not None:
                    for idx, cmd in enumerate(cmds):
                        req_id = f"{job_id}-{idx}"
                        try:
                            worker.submit_approved_investigation(
                                req_id,
                                cmd,
                                q["ap_name"],
                                approval_id=q["approval_id"],
                                ttl=q["exec_limit_seconds"],
                            )
                            submitted.append({"command": cmd, "request_id": req_id, "status": "submitted"})
                        except ValueError as exc:
                            submitted.append({"command": cmd, "request_id": req_id, "status": "unsupported", "reason": str(exc)})
                db.execute(
                    "UPDATE hang_investigations SET state='RUNNING', started_at=?, result_json=? WHERE job_id=?",
                    (now, json.dumps({"submitted": submitted}, ensure_ascii=False), job_id),
                )
                db.commit()
                updated = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
                return {"dispatched": True, "job": self._row_to_job(updated), "submitted": submitted}
        return {"dispatched": False, "reason": "queue_empty"}

    def cancel_investigation(self, job_id: str, *, actor: str = "operator", reason: str = "user_cancelled") -> dict:
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["state"] in TERMINAL_JOB_STATES:
                return self._row_to_job(row)
            db.execute(
                "UPDATE hang_investigations SET state='CANCELLED', finished_at=?, reason=? WHERE job_id=?",
                (now, str(reason or "user_cancelled")[:128], job_id),
            )
            db.commit()
            updated = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
            return self._row_to_job(updated)

    def complete_investigation(
        self,
        job_id: str,
        *,
        state: str = "COMPLETED",
        result: dict | None = None,
        reason: str = "",
    ) -> dict:
        if state not in TERMINAL_JOB_STATES:
            raise ValueError(f"invalid terminal investigation state: {state}")
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            merged = json.loads(row["result_json"] or "{}")
            if result:
                merged.update(result)
            # Never claim 100% join success when failure-table denominator is unavailable
            if "join_attempts" not in merged:
                merged.setdefault("join_success_note", "접속 시도 분모 미확인 — 성공률 미산출")
            db.execute(
                "UPDATE hang_investigations SET state=?, finished_at=?, reason=?, result_json=? WHERE job_id=?",
                (state, now, str(reason or "")[:128], json.dumps(merged, ensure_ascii=False), job_id),
            )
            db.commit()
            updated = db.execute("SELECT * FROM hang_investigations WHERE job_id=?", (job_id,)).fetchone()
            return self._row_to_job(updated)

    def list_investigations(self, *, owner_wlc_id: str | None = None, state: str | None = None, limit: int = 100) -> list[dict]:
        clauses, args = [], []
        if owner_wlc_id:
            clauses.append("owner_wlc_id=?")
            args.append(owner_wlc_id)
        if state:
            clauses.append("state=?")
            args.append(state)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(max(1, min(500, int(limit))))
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                f"SELECT * FROM hang_investigations{where} ORDER BY approved_at DESC LIMIT ?",
                args,
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def queue_stats(self) -> dict:
        now = int(self.clock())
        with self._lock, closing(self._connect()) as db:
            rows = db.execute("SELECT approved_at FROM hang_investigations WHERE state='QUEUED'").fetchall()
            running = db.execute("SELECT COUNT(*) FROM hang_investigations WHERE state='RUNNING'").fetchone()[0]
        oldest = max((max(0, now - int(r["approved_at"])) for r in rows), default=0)
        return {
            "queued": len(rows),
            "running": int(running),
            "oldest_wait_seconds": oldest,
        }
