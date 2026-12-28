"""Persistent audit log for user-initiated collection interruptions and config changes.

Separates intentional user interventions (manual stop, per-WLC stop/pause,
configuration changes) from device/network collection failures so diagnostic
views and RF gap tables can label them accurately.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

KST = timezone(timedelta(hours=9))

INTERVENTION_LABELS: dict[str, str] = {
    "stop_all": "전체 정기 수집 중지",
    "stop_wlc": "개별 장비 중지",
    "pause_wlc": "장비 일시정지",
    "pause_all": "전체 수집 일시정지",
    "config_change": "장비·계정 설정 변경",
}


def _kst_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), tz=KST).strftime("%Y-%m-%d %H:%M:%S")


class UserInterventionStore:
    """SQLite-backed log of user-initiated collection pauses/stops/config edits."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self):
        # A sqlite Connection context commits/rolls back, but does not close the handle.
        with closing(sqlite3.connect(str(self.path), timeout=0.25)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_interventions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    target TEXT NOT NULL,
                    targets_json TEXT NOT NULL DEFAULT '[]',
                    resumed_json TEXT NOT NULL DEFAULT '{}',
                    started_at REAL NOT NULL,
                    ended_at REAL,
                    interrupted_commands_json TEXT NOT NULL DEFAULT '[]',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            if "resumed_json" not in {r["name"] for r in conn.execute("PRAGMA table_info(user_interventions)")}:
                conn.execute("ALTER TABLE user_interventions ADD COLUMN resumed_json TEXT NOT NULL DEFAULT '{}'")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ui_started
                ON user_interventions (started_at DESC)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_ui_open
                ON user_interventions (ended_at)
                """
            )

    def record_intervention(
        self,
        *,
        kind: str,
        target: str = "ALL",
        targets: list[str] | tuple[str, ...] | None = None,
        interrupted_commands: list[str] | tuple[str, ...] | None = None,
        detail: str = "",
        started_at: float | None = None,
        instant: bool = False,
    ) -> int:
        now = float(started_at if started_at is not None else time.time())
        target_list = [str(item).strip() for item in (targets or []) if str(item).strip()]
        if not target_list and target and target != "ALL":
            target_list = [str(target).strip()]
        cmd_list = [str(item).strip() for item in (interrupted_commands or []) if str(item).strip()]
        ended_at = now if instant else None
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO user_interventions (
                    kind, target, targets_json, started_at, ended_at,
                    interrupted_commands_json, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(kind),
                    str(target or "ALL"),
                    json.dumps(target_list, ensure_ascii=False),
                    now,
                    ended_at,
                    json.dumps(cmd_list, ensure_ascii=False),
                    str(detail or ""),
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    def close_open(
        self,
        *,
        target: str | None = None,
        kinds: list[str] | tuple[str, ...] | None = None,
        ended_at: float | None = None,
        note: str = "",
    ) -> int:
        now = float(ended_at if ended_at is not None else time.time())
        clauses = ["ended_at IS NULL"]
        params: list[Any] = []
        if target and target != "ALL":
            clauses.append("(target = ? OR target = 'ALL')")
            params.append(str(target))
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(str(k) for k in kinds)
        where = " AND ".join(clauses)
        with self._lock, self._connect() as conn:
            if not target or target == "ALL":
                cur = conn.execute(f"UPDATE user_interventions SET ended_at = ? WHERE {where}", [now, *params])
                return cur.rowcount

            # Keep one stop-all event. Its per-controller windows may end at different times.
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                f"SELECT id, targets_json, resumed_json, detail FROM user_interventions WHERE {where}", params
            ).fetchall()
            changed = 0
            for row in rows:
                members, resumed = self._scope(row)
                if (members and target not in members) or target in resumed:
                    continue
                resumed[target] = now
                end = now if all(m in resumed for m in members) else None
                # A removed controller ends its gap without a successful reconnect.
                detail = " · ".join(filter(None, (row["detail"], note)))
                conn.execute(
                    "UPDATE user_interventions SET ended_at = ?, resumed_json = ?, detail = ? WHERE id = ?",
                    (end, json.dumps(resumed), detail, row["id"]),
                )
                changed += 1
            return changed

    @staticmethod
    def _scope(row):
        targets = json.loads(row["targets_json"])
        resumed = json.loads(row["resumed_json"])
        if (not isinstance(targets, list) or not all(isinstance(t, str) for t in targets)
                or not isinstance(resumed, dict) or not all(type(t) in (int, float) for t in resumed.values())):
            raise ValueError("Invalid intervention scope")
        return targets, resumed

    @classmethod
    def _window(cls, row, controllers):
        """Return scope and end time for the selected members, or None outside this event."""
        targets, resumed = cls._scope(row)
        if not controllers or not targets:
            return targets, row["ended_at"]
        matched = [t for t in targets if t.lower() in controllers]
        if not matched:
            return None
        ends = [resumed.get(t, row["ended_at"]) for t in matched]
        return targets, None if None in ends else max(ends)

    def list_events(
        self,
        *,
        controller: str | None = None,
        kind: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        clauses: list[str] = []
        params: list[Any] = []
        if kind and kind != "all":
            clauses.append("kind = ?")
            params.append(str(kind))
        ctrl_filter = (controller or "").strip().lower()
        controllers = {ctrl_filter} if ctrl_filter and ctrl_filter != "all" else set()
        if controllers:
            # Apply the controller filter before the page limit, including group events.
            clauses.append("(json_array_length(targets_json) = 0 OR "
                           "EXISTS (SELECT 1 FROM json_each(targets_json) WHERE lower(value) = ?))")
            params.append(ctrl_filter)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, kind, target, targets_json, resumed_json, started_at, ended_at,
                   interrupted_commands_json, detail
            FROM user_interventions
            {where}
            ORDER BY started_at DESC, id DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        now = time.time()
        items: list[dict[str, Any]] = []
        for row in rows:
            window = self._window(row, controllers)
            if window is None:
                continue
            targets, ended_at = window
            try:
                commands = json.loads(row["interrupted_commands_json"] or "[]")
            except (TypeError, ValueError):
                commands = []
            target = str(row["target"] or "ALL")
            started_at = float(row["started_at"])
            duration_s = round(max(0.0, (ended_at if ended_at is not None else now) - started_at), 1)
            k = str(row["kind"])
            items.append(
                {
                    "id": int(row["id"]),
                    "kind": k,
                    "kind_label": INTERVENTION_LABELS.get(k, k),
                    "target": target,
                    "targets": targets,
                    "started_at": started_at,
                    "started_kst": _kst_iso(started_at),
                    "ended_at": ended_at,
                    "ended_kst": _kst_iso(ended_at),
                    "ongoing": ended_at is None,
                    "duration_s": duration_s,
                    "interrupted_commands": commands,
                    "detail": str(row["detail"] or ""),
                }
            )
        return items

    def annotate_rf_gaps(
        self,
        gaps: list[dict[str, Any]],
        *,
        controllers: list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Mark RF collection gaps that overlap a user-initiated stop/pause window."""
        if not gaps:
            return gaps
        ctrl_set = {str(c).strip().lower() for c in (controllers or []) if str(c).strip()}
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, kind, target, targets_json, resumed_json, started_at, ended_at, detail
                FROM user_interventions
                WHERE kind IN ('stop_all', 'stop_wlc', 'pause_wlc', 'pause_all', 'config_change')
                ORDER BY started_at DESC
                LIMIT 500
                """
            ).fetchall()
        if not rows:
            return gaps
        now = time.time()
        windows: list[dict[str, Any]] = []
        for row in rows:
            window = self._window(row, ctrl_set)
            if window is None:
                continue
            start_ts = float(row["started_at"])
            end_ts = float(window[1]) if window[1] is not None else now
            windows.append(
                {
                    "kind": str(row["kind"]),
                    "kind_label": INTERVENTION_LABELS.get(str(row["kind"]), str(row["kind"])),
                    "started_at": start_ts,
                    "ended_at": end_ts,
                    "detail": str(row["detail"] or ""),
                }
            )
        if not windows:
            return gaps
        annotated: list[dict[str, Any]] = []
        for gap in gaps:
            item = dict(gap)
            g_start = item.get("start")
            g_end = item.get("end")
            if isinstance(g_start, (int, float)) and isinstance(g_end, (int, float)):
                # Allow small 5-second tolerance around boundary timestamps.
                matched = next(
                    (
                        w
                        for w in windows
                        if w["started_at"] <= float(g_end) + 5.0
                        and w["ended_at"] >= float(g_start) - 5.0
                    ),
                    None,
                )
                if matched is not None:
                    item["reason"] = "user_intervention_stopped"
                    item["user_intervention"] = True
                    item["intervention_kind"] = matched["kind"]
                    item["intervention_label"] = matched["kind_label"]
            annotated.append(item)
        return annotated
