"""Persistent incremental hourly and 5-minute RF aggregation store (UI-006, UI-008, FIX-01, V141-04).

Replaces the 20,000-row in-memory cap of OperatorHourlyRF for scalable 2,000-10,000 AP
deployments while surviving process restarts (P-07). Stored in <data_dir>/hourly-rf-v2.db.

Key guarantees:
- Keyed by physical AP ID + radio_id + band + KST hour_start (never double-counts
  Active/Standby, duplicate publishes, or WLC owner transitions).
- Preserves raw NF sum/count/max alongside FIX-01 separated grading NF sum/count/max
  and simultaneous 0% exclusion counts.
- Tracks opportunity-level planned-maintenance exclusions (V141-06).
- Tracks exact transient/sustained risk streaks (>=3 samples & >=180s) broken cleanly
  on gaps, owner changes, policy changes, or UI-015 excluded samples.
- Tracks frame-aligned simultaneous-peak risk ratios with strict >=80% frame coverage.
- Zero extra SSH queries on any read, heatmap, or drilldown.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import threading
import time

from .collection_policy import (
    CollectionPolicy,
    DEFAULT_POLICY,
    expected_opportunities_for_hour,
    is_kst_business_hour,
    kst_day_start,
)
from .rf_quality_policy import (
    DEFAULT_RF_POLICY,
    RFQualityPolicy,
    classify_sample,
    evaluate_ap_hourly_grade,
    evaluate_zone_hourly_grade,
)

HOURLY_RF_DB = "hourly-rf-v2.db"
HOURLY_RF_SCHEMA_VERSION = 2
VALID_BANDS = frozenset(("2.4GHz", "5GHz", "6GHz"))
DEFAULT_FRAME_ALIGNMENT_TOLERANCE = 90  # seconds; aligned within one cadence window


def _restrict_hours(where, params, windows):
    # Do not assign a partially overlapping hour to the last observed owner.
    if windows is not None:
        where.append("""EXISTS (SELECT 1 FROM json_each(?) w
            WHERE owner_wlc_id = json_extract(w.value, '$[0]')
              AND COALESCE(first_valid_at, hour_start) >= json_extract(w.value, '$[1]')
              AND COALESCE(last_valid_at, hour_start + 3599) < json_extract(w.value, '$[2]'))""")
        params.append(json.dumps(windows))


class HourlyRFStore:
    """SQLite-backed incremental hourly & 5-minute RF store supporting 10,000+ AP scale."""

    def __init__(self, data_dir: Path | str, *, clock=time.time):
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / HOURLY_RF_DB
        self.clock = clock
        self._lock = threading.RLock()
        self._conn = None
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._conn = conn
        return self._conn

    def close(self):
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def _init_db(self):
        with self._lock:
            db = self._connect()
            db.execute("BEGIN IMMEDIATE")
            try:
                for stmt in (
                    """CREATE TABLE IF NOT EXISTS rf_hourly_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )""",
                    """CREATE TABLE IF NOT EXISTS rf_hourly_v2 (
                        site TEXT NOT NULL,
                        physical_ap_id TEXT NOT NULL,
                        radio_id TEXT NOT NULL,
                        band TEXT NOT NULL,
                        hour_start INTEGER NOT NULL,
                        day_start INTEGER NOT NULL,
                        ap_name TEXT NOT NULL,
                        owner_wlc_id TEXT NOT NULL,
                        area_id TEXT NOT NULL DEFAULT '',
                        area_label TEXT NOT NULL DEFAULT '',
                        policy_version TEXT NOT NULL DEFAULT '',
                        collection_policy_version TEXT NOT NULL DEFAULT '',
                        first_valid_at INTEGER,
                        last_valid_at INTEGER,
                        util_sum REAL NOT NULL DEFAULT 0.0,
                        util_count INTEGER NOT NULL DEFAULT 0,
                        util_max REAL,
                        interf_sum REAL NOT NULL DEFAULT 0.0,
                        interf_count INTEGER NOT NULL DEFAULT 0,
                        interf_max REAL,
                        raw_nf_sum REAL NOT NULL DEFAULT 0.0,
                        raw_nf_count INTEGER NOT NULL DEFAULT 0,
                        raw_nf_max REAL,
                        grade_nf_sum REAL NOT NULL DEFAULT 0.0,
                        grade_nf_count INTEGER NOT NULL DEFAULT 0,
                        grade_nf_max REAL,
                        zero_zero_nf_excluded INTEGER NOT NULL DEFAULT 0,
                        clients_sum REAL NOT NULL DEFAULT 0.0,
                        clients_count INTEGER NOT NULL DEFAULT 0,
                        clients_max INTEGER,
                        scheduled_opportunities INTEGER NOT NULL DEFAULT 0,
                        maintenance_excluded_opportunities INTEGER NOT NULL DEFAULT 0,
                        risk_sample_count INTEGER NOT NULL DEFAULT 0,
                        transient_risk_flag INTEGER NOT NULL DEFAULT 0,
                        sustained_risk_flag INTEGER NOT NULL DEFAULT 0,
                        long_sustained_flag INTEGER NOT NULL DEFAULT 0,
                        risk_episode_count INTEGER NOT NULL DEFAULT 0,
                        max_streak_samples INTEGER NOT NULL DEFAULT 0,
                        max_streak_seconds INTEGER NOT NULL DEFAULT 0,
                        cur_streak_samples INTEGER NOT NULL DEFAULT 0,
                        cur_streak_start INTEGER,
                        cur_streak_last INTEGER,
                        cur_streak_owner TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (site, physical_ap_id, radio_id, band, hour_start)
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_rf_hourly_day_band ON rf_hourly_v2(day_start, band, hour_start)",
                    "CREATE INDEX IF NOT EXISTS idx_rf_hourly_area ON rf_hourly_v2(day_start, area_id, band)",
                    "CREATE INDEX IF NOT EXISTS idx_rf_hourly_ap ON rf_hourly_v2(physical_ap_id, day_start, band)",
                    """CREATE TABLE IF NOT EXISTS rf_5m_v2 (
                        site TEXT NOT NULL,
                        physical_ap_id TEXT NOT NULL,
                        radio_id TEXT NOT NULL,
                        band TEXT NOT NULL,
                        bucket_start INTEGER NOT NULL,
                        ap_name TEXT NOT NULL,
                        owner_wlc_id TEXT NOT NULL,
                        area_id TEXT NOT NULL DEFAULT '',
                        policy_version TEXT NOT NULL DEFAULT '',
                        util_sum REAL NOT NULL DEFAULT 0.0,
                        util_count INTEGER NOT NULL DEFAULT 0,
                        util_max REAL,
                        interf_sum REAL NOT NULL DEFAULT 0.0,
                        interf_count INTEGER NOT NULL DEFAULT 0,
                        interf_max REAL,
                        raw_nf_sum REAL NOT NULL DEFAULT 0.0,
                        raw_nf_count INTEGER NOT NULL DEFAULT 0,
                        raw_nf_max REAL,
                        grade_nf_sum REAL NOT NULL DEFAULT 0.0,
                        grade_nf_count INTEGER NOT NULL DEFAULT 0,
                        grade_nf_max REAL,
                        zero_zero_nf_excluded INTEGER NOT NULL DEFAULT 0,
                        clients_sum REAL NOT NULL DEFAULT 0.0,
                        clients_count INTEGER NOT NULL DEFAULT 0,
                        clients_max INTEGER,
                        scheduled_opportunities INTEGER NOT NULL DEFAULT 0,
                        maintenance_excluded_opportunities INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (site, physical_ap_id, radio_id, band, bucket_start)
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_rf_5m_ap_bucket ON rf_5m_v2(physical_ap_id, band, bucket_start)",
                    "CREATE INDEX IF NOT EXISTS idx_rf_5m_area_bucket ON rf_5m_v2(area_id, band, bucket_start)",
                    """CREATE TABLE IF NOT EXISTS rf_seen_samples_v2 (
                        dedup_key TEXT PRIMARY KEY,
                        observed_at INTEGER NOT NULL
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_rf_seen_obs ON rf_seen_samples_v2(observed_at)",
                    """CREATE TABLE IF NOT EXISTS rf_frame_stats_v2 (
                        scope_key TEXT NOT NULL,
                        band TEXT NOT NULL,
                        hour_start INTEGER NOT NULL,
                        frame_ts INTEGER NOT NULL,
                        expected_aps INTEGER NOT NULL,
                        evaluable_aps INTEGER NOT NULL,
                        risky_aps INTEGER NOT NULL,
                        measurement_check_aps INTEGER NOT NULL DEFAULT 0,
                        maintenance_excluded_aps INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (scope_key, band, frame_ts)
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_rf_frame_hour ON rf_frame_stats_v2(scope_key, band, hour_start)",
                ):
                    db.execute(stmt)
                db.execute(
                    "INSERT OR IGNORE INTO rf_hourly_meta(key, value) VALUES('schema_version', ?)",
                    (str(HOURLY_RF_SCHEMA_VERSION),),
                )
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def ingest_samples(
        self,
        samples: list,
        *,
        policy: RFQualityPolicy = DEFAULT_RF_POLICY,
        collection_policy: CollectionPolicy = DEFAULT_POLICY,
        expected_interval_seconds: int = 60,
        frame_expected_aps: dict | None = None,
        preserve_ingested_seen: bool = False,
        now: int | None = None,
    ) -> dict:
        """Incrementally ingest a batch of physical Radio observations into hourly & 5m tables.

        Each sample dict supports:
          site, physical_ap_id, radio_id, band, observed_at, ap_name, owner_wlc_id,
          utilization, interference, noise, clients (optional), area_id, area_label,
          planned_maintenance (bool, V141-06 opportunity-level), schedule_id (optional),
          opportunity_increment (default 1; set 0 for extra ad-hoc probes so denominator isn't inflated).
        """
        if not samples:
            return {"accepted": 0, "duplicates": 0, "skipped": 0}
        now_ts = int(self.clock()) if now is None else int(now)
        accepted = duplicates = skipped = 0
        prune_before = now_ts - 48 * 3600
        # Track frame-level AP states within this batch for simultaneous-peak computation.
        # key: (scope_key, band, hour_start, frame_ts) -> {ap_id: state_flags}
        frame_aps: dict[tuple, dict] = {}
        max_gap = max(int(expected_interval_seconds) * 2 + 30, 150)

        with self._lock:
            db = self._connect()
            db.execute("BEGIN IMMEDIATE")
            try:
                for row in samples:
                    if not isinstance(row, dict):
                        skipped += 1
                        continue
                    band = row.get("band")
                    if band not in VALID_BANDS:
                        skipped += 1
                        continue
                    obs_at = row.get("observed_at")
                    if type(obs_at) is not int or obs_at < 0 or obs_at > now_ts + 120:
                        skipped += 1
                        continue
                    if preserve_ingested_seen:
                        # A staged, old frame may have to retry after this RF
                        # commit and before its pending receipt is deleted.
                        # Keep that timestamp until a later ingest advances.
                        prune_before = min(prune_before, obs_at)
                    phys_id = str(row.get("physical_ap_id") or "").strip()
                    radio_id = str(row.get("radio_id") or "").strip()
                    if not phys_id or not radio_id:
                        skipped += 1
                        continue
                    site = str(row.get("site") or (phys_id.split(":", 1)[0] if ":" in phys_id else "default"))
                    ap_name = str(row.get("ap_name") or phys_id)[:128]
                    owner_wlc = str(row.get("owner_wlc_id") or row.get("controller") or "")[:128]
                    area_id = str(row.get("area_id") or "")
                    area_label = str(row.get("area_label") or "")
                    planned_maint = bool(row.get("planned_maintenance", False))
                    opp_inc = int(row.get("opportunity_increment", 1))
                    if opp_inc < 0:
                        opp_inc = 0

                    # Deduplicate by (site, physical_ap_id, radio_id, band, schedule_id or observed_at).
                    sched_tok = row.get("schedule_id") or str(obs_at)
                    dedup_key = f"{site}|{phys_id}|{radio_id}|{band}|{sched_tok}"
                    cur = db.execute(
                        "INSERT OR IGNORE INTO rf_seen_samples_v2(dedup_key, observed_at) VALUES(?, ?)",
                        (dedup_key, obs_at),
                    )
                    if cur.rowcount == 0:
                        duplicates += 1
                        continue

                    day_start = kst_day_start(obs_at)
                    hour_start = day_start + ((obs_at - day_start) // 3600) * 3600
                    bucket_5m = (obs_at // 300) * 300

                    cls = classify_sample(
                        row.get("utilization"),
                        row.get("interference"),
                        row.get("noise"),
                        policy=policy,
                    )
                    clients_val = row.get("clients")
                    clients_ok = (type(clients_val) is int and 0 <= clients_val <= 100000)

                    # V141-06: if planned maintenance active at this opportunity, exclude from
                    # scheduled_opportunities and grading numerators while recording maint exclusion.
                    sched_add = 0 if planned_maint else opp_inc
                    maint_add = opp_inc if planned_maint else 0

                    # Fetch existing hourly row to update streak accurately.
                    existing = db.execute(
                        """SELECT * FROM rf_hourly_v2
                           WHERE site=? AND physical_ap_id=? AND radio_id=? AND band=? AND hour_start=?""",
                        (site, phys_id, radio_id, band, hour_start),
                    ).fetchone()

                    u_val, i_val = cls["util"], cls["interf"]
                    raw_nf, grade_nf = cls["raw_nf"], cls["grade_nf"]
                    zero_excl_add = 1 if (not planned_maint and cls["simultaneous_zero_nf_excluded"]) else 0

                    if existing is None:
                        u_sum = u_val if (not planned_maint and u_val is not None) else 0.0
                        u_cnt = 1 if (not planned_maint and u_val is not None) else 0
                        u_max = u_val if (not planned_maint and u_val is not None) else None

                        i_sum = i_val if (not planned_maint and i_val is not None) else 0.0
                        i_cnt = 1 if (not planned_maint and i_val is not None) else 0
                        i_max = i_val if (not planned_maint and i_val is not None) else None

                        rnf_sum = raw_nf if (not planned_maint and raw_nf is not None) else 0.0
                        rnf_cnt = 1 if (not planned_maint and raw_nf is not None) else 0
                        rnf_max = raw_nf if (not planned_maint and raw_nf is not None) else None

                        gnf_sum = grade_nf if (not planned_maint and grade_nf is not None) else 0.0
                        gnf_cnt = 1 if (not planned_maint and grade_nf is not None) else 0
                        gnf_max = grade_nf if (not planned_maint and grade_nf is not None) else None

                        c_sum = float(clients_val) if (not planned_maint and clients_ok) else 0.0
                        c_cnt = 1 if (not planned_maint and clients_ok) else 0
                        c_max = clients_val if (not planned_maint and clients_ok) else None

                        is_risk = (not planned_maint and cls["is_risk"])
                        risk_cnt = 1 if is_risk else 0
                        transient = 1 if is_risk else 0
                        sustained = 0
                        long_sust = 0
                        episodes = 1 if is_risk else 0
                        cur_samples = 1 if is_risk else 0
                        cur_start = obs_at if is_risk else None
                        cur_last = obs_at if is_risk else None
                        cur_owner = owner_wlc if is_risk else ""
                        max_streak_s = cur_samples
                        max_streak_sec = 0
                        has_any = any(x is not None for x in (u_val, i_val, raw_nf)) or clients_ok
                        first_v = obs_at if has_any else None
                        last_v = obs_at if has_any else None

                        db.execute(
                            """INSERT INTO rf_hourly_v2(
                                site, physical_ap_id, radio_id, band, hour_start, day_start,
                                ap_name, owner_wlc_id, area_id, area_label,
                                policy_version, collection_policy_version, first_valid_at, last_valid_at,
                                util_sum, util_count, util_max,
                                interf_sum, interf_count, interf_max,
                                raw_nf_sum, raw_nf_count, raw_nf_max,
                                grade_nf_sum, grade_nf_count, grade_nf_max, zero_zero_nf_excluded,
                                clients_sum, clients_count, clients_max,
                                scheduled_opportunities, maintenance_excluded_opportunities,
                                risk_sample_count, transient_risk_flag, sustained_risk_flag, long_sustained_flag,
                                risk_episode_count, max_streak_samples, max_streak_seconds,
                                cur_streak_samples, cur_streak_start, cur_streak_last, cur_streak_owner
                            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                site, phys_id, radio_id, band, hour_start, day_start,
                                ap_name, owner_wlc, area_id, area_label,
                                policy.policy_version, collection_policy.policy_version, first_v, last_v,
                                u_sum, u_cnt, u_max,
                                i_sum, i_cnt, i_max,
                                rnf_sum, rnf_cnt, rnf_max,
                                gnf_sum, gnf_cnt, gnf_max, zero_excl_add,
                                c_sum, c_cnt, c_max,
                                sched_add, maint_add,
                                risk_cnt, transient, sustained, long_sust,
                                episodes, max_streak_s, max_streak_sec,
                                cur_samples, cur_start, cur_last, cur_owner,
                            ),
                        )
                    else:
                        u_sum = existing["util_sum"] + (u_val if (not planned_maint and u_val is not None) else 0.0)
                        u_cnt = existing["util_count"] + (1 if (not planned_maint and u_val is not None) else 0)
                        u_max = existing["util_max"]
                        if not planned_maint and u_val is not None:
                            u_max = u_val if u_max is None else max(u_max, u_val)

                        i_sum = existing["interf_sum"] + (i_val if (not planned_maint and i_val is not None) else 0.0)
                        i_cnt = existing["interf_count"] + (1 if (not planned_maint and i_val is not None) else 0)
                        i_max = existing["interf_max"]
                        if not planned_maint and i_val is not None:
                            i_max = i_val if i_max is None else max(i_max, i_val)

                        rnf_sum = existing["raw_nf_sum"] + (raw_nf if (not planned_maint and raw_nf is not None) else 0.0)
                        rnf_cnt = existing["raw_nf_count"] + (1 if (not planned_maint and raw_nf is not None) else 0)
                        rnf_max = existing["raw_nf_max"]
                        if not planned_maint and raw_nf is not None:
                            rnf_max = raw_nf if rnf_max is None else max(rnf_max, raw_nf)

                        gnf_sum = existing["grade_nf_sum"] + (grade_nf if (not planned_maint and grade_nf is not None) else 0.0)
                        gnf_cnt = existing["grade_nf_count"] + (1 if (not planned_maint and grade_nf is not None) else 0)
                        gnf_max = existing["grade_nf_max"]
                        if not planned_maint and grade_nf is not None:
                            gnf_max = grade_nf if gnf_max is None else max(gnf_max, grade_nf)

                        c_sum = existing["clients_sum"] + (float(clients_val) if (not planned_maint and clients_ok) else 0.0)
                        c_cnt = existing["clients_count"] + (1 if (not planned_maint and clients_ok) else 0)
                        c_max = existing["clients_max"]
                        if not planned_maint and clients_ok:
                            c_max = clients_val if c_max is None else max(c_max, clients_val)

                        # Continuity / streak calculation (UI-006 §7.2.7 + FIX-01):
                        # UI-015 excluded sample, policy change, owner change, or time gap breaks streak!
                        is_risk = (not planned_maint and cls["is_risk"])
                        risk_cnt = existing["risk_sample_count"] + (1 if is_risk else 0)
                        transient = 1 if (existing["transient_risk_flag"] or is_risk) else 0
                        sustained = existing["sustained_risk_flag"]
                        long_sust = existing["long_sustained_flag"]
                        episodes = existing["risk_episode_count"]
                        cur_samples = existing["cur_streak_samples"]
                        cur_start = existing["cur_streak_start"]
                        cur_last = existing["cur_streak_last"]
                        cur_owner = existing["cur_streak_owner"]
                        max_streak_s = existing["max_streak_samples"]
                        max_streak_sec = existing["max_streak_seconds"]
                        same_policy = (existing["policy_version"] == policy.policy_version)

                        if is_risk:
                            continuous = (
                                cur_samples > 0
                                and cur_last is not None
                                and 0 < (obs_at - cur_last) <= max_gap
                                and cur_owner == owner_wlc
                                and same_policy
                            )
                            if continuous:
                                cur_samples += 1
                                cur_last = obs_at
                            else:
                                episodes += 1
                                cur_samples = 1
                                cur_start = obs_at
                                cur_last = obs_at
                                cur_owner = owner_wlc
                            elapsed = (cur_last - cur_start) if (cur_start is not None and cur_last is not None) else 0
                            if cur_samples > max_streak_s:
                                max_streak_s = cur_samples
                            if elapsed > max_streak_sec:
                                max_streak_sec = elapsed
                            if cur_samples >= policy.sustained_min_samples and elapsed >= policy.sustained_min_seconds:
                                sustained = 1
                            if cur_samples >= policy.sustained_min_samples and elapsed >= policy.long_sustained_seconds:
                                long_sust = 1
                        else:
                            # Non-risk, UI-015 simultaneous 0% excluded sample, or maintenance breaks active streak.
                            cur_samples = 0
                            cur_start = None
                            cur_last = None
                            cur_owner = ""

                        has_any = any(x is not None for x in (u_val, i_val, raw_nf)) or clients_ok
                        first_v = existing["first_valid_at"]
                        last_v = existing["last_valid_at"]
                        if has_any:
                            first_v = obs_at if first_v is None else min(first_v, obs_at)
                            last_v = obs_at if last_v is None else max(last_v, obs_at)

                        db.execute(
                            """UPDATE rf_hourly_v2 SET
                                ap_name=?, owner_wlc_id=?,
                                area_id=CASE WHEN ?!='' THEN ? ELSE area_id END,
                                area_label=CASE WHEN ?!='' THEN ? ELSE area_label END,
                                policy_version=?, collection_policy_version=?,
                                first_valid_at=?, last_valid_at=?,
                                util_sum=?, util_count=?, util_max=?,
                                interf_sum=?, interf_count=?, interf_max=?,
                                raw_nf_sum=?, raw_nf_count=?, raw_nf_max=?,
                                grade_nf_sum=?, grade_nf_count=?, grade_nf_max=?,
                                zero_zero_nf_excluded=zero_zero_nf_excluded+?,
                                clients_sum=?, clients_count=?, clients_max=?,
                                scheduled_opportunities=scheduled_opportunities+?,
                                maintenance_excluded_opportunities=maintenance_excluded_opportunities+?,
                                risk_sample_count=?, transient_risk_flag=?, sustained_risk_flag=?,
                                long_sustained_flag=?, risk_episode_count=?,
                                max_streak_samples=?, max_streak_seconds=?,
                                cur_streak_samples=?, cur_streak_start=?, cur_streak_last=?, cur_streak_owner=?
                               WHERE site=? AND physical_ap_id=? AND radio_id=? AND band=? AND hour_start=?""",
                            (
                                # A mixed-owner aggregate cannot be split safely for scoped reads.
                                ap_name, owner_wlc if existing["owner_wlc_id"] == owner_wlc else "",
                                area_id, area_id,
                                area_label, area_label,
                                policy.policy_version, collection_policy.policy_version,
                                first_v, last_v,
                                u_sum, u_cnt, u_max,
                                i_sum, i_cnt, i_max,
                                rnf_sum, rnf_cnt, rnf_max,
                                gnf_sum, gnf_cnt, gnf_max,
                                zero_excl_add,
                                c_sum, c_cnt, c_max,
                                sched_add, maint_add,
                                risk_cnt, transient, sustained,
                                long_sust, episodes,
                                max_streak_s, max_streak_sec,
                                cur_samples, cur_start, cur_last, cur_owner,
                                site, phys_id, radio_id, band, hour_start,
                            ),
                        )

                    # Also maintain 5-minute incremental rollup (UI-018 raw-expired fallback).
                    db.execute(
                        """INSERT INTO rf_5m_v2(
                            site, physical_ap_id, radio_id, band, bucket_start,
                            ap_name, owner_wlc_id, area_id, policy_version,
                            util_sum, util_count, util_max,
                            interf_sum, interf_count, interf_max,
                            raw_nf_sum, raw_nf_count, raw_nf_max,
                            grade_nf_sum, grade_nf_count, grade_nf_max, zero_zero_nf_excluded,
                            clients_sum, clients_count, clients_max,
                            scheduled_opportunities, maintenance_excluded_opportunities
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(site, physical_ap_id, radio_id, band, bucket_start) DO UPDATE SET
                            ap_name=excluded.ap_name,
                            owner_wlc_id=CASE WHEN rf_5m_v2.owner_wlc_id=excluded.owner_wlc_id
                                              THEN excluded.owner_wlc_id ELSE '' END,
                            area_id=CASE WHEN excluded.area_id!='' THEN excluded.area_id ELSE rf_5m_v2.area_id END,
                            util_sum=rf_5m_v2.util_sum + excluded.util_sum,
                            util_count=rf_5m_v2.util_count + excluded.util_count,
                            util_max=CASE WHEN excluded.util_max IS NULL THEN rf_5m_v2.util_max
                                          WHEN rf_5m_v2.util_max IS NULL THEN excluded.util_max
                                          ELSE MAX(rf_5m_v2.util_max, excluded.util_max) END,
                            interf_sum=rf_5m_v2.interf_sum + excluded.interf_sum,
                            interf_count=rf_5m_v2.interf_count + excluded.interf_count,
                            interf_max=CASE WHEN excluded.interf_max IS NULL THEN rf_5m_v2.interf_max
                                            WHEN rf_5m_v2.interf_max IS NULL THEN excluded.interf_max
                                            ELSE MAX(rf_5m_v2.interf_max, excluded.interf_max) END,
                            raw_nf_sum=rf_5m_v2.raw_nf_sum + excluded.raw_nf_sum,
                            raw_nf_count=rf_5m_v2.raw_nf_count + excluded.raw_nf_count,
                            raw_nf_max=CASE WHEN excluded.raw_nf_max IS NULL THEN rf_5m_v2.raw_nf_max
                                            WHEN rf_5m_v2.raw_nf_max IS NULL THEN excluded.raw_nf_max
                                            ELSE MAX(rf_5m_v2.raw_nf_max, excluded.raw_nf_max) END,
                            grade_nf_sum=rf_5m_v2.grade_nf_sum + excluded.grade_nf_sum,
                            grade_nf_count=rf_5m_v2.grade_nf_count + excluded.grade_nf_count,
                            grade_nf_max=CASE WHEN excluded.grade_nf_max IS NULL THEN rf_5m_v2.grade_nf_max
                                              WHEN rf_5m_v2.grade_nf_max IS NULL THEN excluded.grade_nf_max
                                              ELSE MAX(rf_5m_v2.grade_nf_max, excluded.grade_nf_max) END,
                            zero_zero_nf_excluded=rf_5m_v2.zero_zero_nf_excluded + excluded.zero_zero_nf_excluded,
                            clients_sum=rf_5m_v2.clients_sum + excluded.clients_sum,
                            clients_count=rf_5m_v2.clients_count + excluded.clients_count,
                            clients_max=CASE WHEN excluded.clients_max IS NULL THEN rf_5m_v2.clients_max
                                             WHEN rf_5m_v2.clients_max IS NULL THEN excluded.clients_max
                                             ELSE MAX(rf_5m_v2.clients_max, excluded.clients_max) END,
                            scheduled_opportunities=rf_5m_v2.scheduled_opportunities + excluded.scheduled_opportunities,
                            maintenance_excluded_opportunities=rf_5m_v2.maintenance_excluded_opportunities + excluded.maintenance_excluded_opportunities""",
                        (
                            site, phys_id, radio_id, band, bucket_5m,
                            ap_name, owner_wlc, area_id, policy.policy_version,
                            u_val if (not planned_maint and u_val is not None) else 0.0,
                            1 if (not planned_maint and u_val is not None) else 0,
                            u_val if (not planned_maint and u_val is not None) else None,
                            i_val if (not planned_maint and i_val is not None) else 0.0,
                            1 if (not planned_maint and i_val is not None) else 0,
                            i_val if (not planned_maint and i_val is not None) else None,
                            raw_nf if (not planned_maint and raw_nf is not None) else 0.0,
                            1 if (not planned_maint and raw_nf is not None) else 0,
                            raw_nf if (not planned_maint and raw_nf is not None) else None,
                            grade_nf if (not planned_maint and grade_nf is not None) else 0.0,
                            1 if (not planned_maint and grade_nf is not None) else 0,
                            grade_nf if (not planned_maint and grade_nf is not None) else None,
                            zero_excl_add,
                            float(clients_val) if (not planned_maint and clients_ok) else 0.0,
                            1 if (not planned_maint and clients_ok) else 0,
                            clients_val if (not planned_maint and clients_ok) else None,
                            sched_add, maint_add,
                        ),
                    )

                    # Frame-aligned simultaneous-peak aggregation (UI-006 §7.2.8).
                    frame_ts = int(row.get("frame_ts") or obs_at)
                    for scope_key in (
                        "all",
                        f"wlc:{owner_wlc}" if owner_wlc else None,
                        f"area:{area_id}" if area_id else None,
                    ):
                        if not scope_key:
                            continue
                        fkey = (scope_key, band, hour_start, frame_ts)
                        ap_map = frame_aps.setdefault(fkey, {})
                        st = ap_map.setdefault(phys_id, {"evaluable": False, "risky": False, "mcheck": False, "maint": True})
                        if not planned_maint:
                            st["maint"] = False
                            if cls["simultaneous_zero_nf_excluded"]:
                                st["mcheck"] = True
                            elif cls["status"] in ("normal_reference", "watch", "danger"):
                                st["evaluable"] = True
                                if cls["is_risk"]:
                                    st["risky"] = True

                    accepted += 1

                # Commit frame stats for this batch.
                for (scope_key, band, hour_start, frame_ts), ap_map in frame_aps.items():
                    maint_aps = sum(1 for v in ap_map.values() if v["maint"])
                    non_maint = [v for v in ap_map.values() if not v["maint"]]
                    eval_aps = sum(1 for v in non_maint if v["evaluable"])
                    risky_aps = sum(1 for v in non_maint if v["risky"])
                    mcheck_aps = sum(1 for v in non_maint if v["mcheck"] and not v["evaluable"])
                    expected_total = (
                        int(frame_expected_aps.get(scope_key, len(non_maint)))
                        if frame_expected_aps else len(non_maint)
                    )
                    db.execute(
                        """INSERT INTO rf_frame_stats_v2(
                            scope_key, band, hour_start, frame_ts,
                            expected_aps, evaluable_aps, risky_aps, measurement_check_aps, maintenance_excluded_aps
                        ) VALUES(?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(scope_key, band, frame_ts) DO UPDATE SET
                            expected_aps=MAX(rf_frame_stats_v2.expected_aps, excluded.expected_aps),
                            evaluable_aps=MAX(rf_frame_stats_v2.evaluable_aps, excluded.evaluable_aps),
                            risky_aps=MAX(rf_frame_stats_v2.risky_aps, excluded.risky_aps),
                            measurement_check_aps=MAX(rf_frame_stats_v2.measurement_check_aps, excluded.measurement_check_aps),
                            maintenance_excluded_aps=MAX(rf_frame_stats_v2.maintenance_excluded_aps, excluded.maintenance_excluded_aps)""",
                        (scope_key, band, hour_start, frame_ts, expected_total, eval_aps, risky_aps, mcheck_aps, maint_aps),
                    )

                # Prune dedup keys older than 48h to bound DB size.
                db.execute("DELETE FROM rf_seen_samples_v2 WHERE observed_at < ?", (prune_before,))
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

        return {"accepted": accepted, "duplicates": duplicates, "skipped": skipped}

    def query_day_24h(
        self,
        day_start: int,
        *,
        band: str = "5GHz",
        controllers: set | list | None = None,
        history_windows=None,
        area_id: str | None = None,
        physical_ap_id: str | None = None,
        business_hours: bool = False,
        policy: RFQualityPolicy = DEFAULT_RF_POLICY,
        collection_policy: CollectionPolicy = DEFAULT_POLICY,
        now: int | None = None,
        expected_hour_opportunities_override: dict | None = None,
    ) -> dict:
        """Query KST 24-hour RF quality summaries directly from incremental hourly rollups (0 SSH)."""
        day_zero = kst_day_start(day_start)
        now_ts = int(self.clock()) if now is None else int(now)
        today_zero = kst_day_start(now_ts)
        current_hour = (now_ts - today_zero) // 3600 if day_zero == today_zero else (24 if day_zero < today_zero else -1)

        where = ["day_start = ?"]
        params: list = [day_zero]
        if band and band != "all":
            where.append("band = ?")
            params.append(band)
        if area_id:
            where.append("area_id = ?")
            params.append(area_id)
        if physical_ap_id:
            where.append("physical_ap_id = ?")
            params.append(physical_ap_id)
        if controllers:
            placeholders = ",".join("?" for _ in controllers)
            where.append(f"owner_wlc_id IN ({placeholders})")
            params.extend(sorted(controllers))
        _restrict_hours(where, params, history_windows)

        sql = f"SELECT * FROM rf_hourly_v2 WHERE {' AND '.join(where)}"
        scope_key = (
            f"area:{area_id}" if area_id else (
                f"wlc:{next(iter(controllers))}" if controllers and len(controllers) == 1 else "all"
            )
        )
        with self._lock:
            db = self._connect()
            rows = [dict(r) for r in db.execute(sql, params).fetchall()]
            # Global and area peaks cannot be decomposed into member WLCs.
            frame_rows = [] if history_windows is not None and not scope_key.startswith("wlc:") else [
                dict(r) for r in db.execute(
                    "SELECT * FROM rf_frame_stats_v2 WHERE scope_key=? AND (?='all' OR band=?) AND hour_start >= ? AND hour_start < ?",
                    (scope_key, band or "all", band or "5GHz", day_zero, day_zero + 86400),
                ).fetchall()
            ]

        by_hour_ap: dict[int, dict[str, list]] = {}
        for r in rows:
            h = (r["hour_start"] - day_zero) // 3600
            if 0 <= h < 24:
                by_hour_ap.setdefault(h, {}).setdefault(r["physical_ap_id"], []).append(r)

        frames_by_hour: dict[int, list] = {}
        for fr in frame_rows:
            if history_windows is not None and not any(
                scope_key == f"wlc:{owner}" and lo <= fr["hour_start"] and fr["hour_start"]+3600 <= hi
                for owner, lo, hi in history_windows
            ):
                continue
            h = (fr["hour_start"] - day_zero) // 3600
            if 0 <= h < 24:
                frames_by_hour.setdefault(h, []).append(fr)

        hours_out = []
        for h in range(24):
            h_start = day_zero + h * 3600
            is_biz = is_kst_business_hour(day_zero, h, collection_policy)
            if business_hours and not is_biz:
                hours_out.append({
                    "hour": h, "start": h_start, "end": h_start + 3600,
                    "state": "excluded", "in_progress": False, "business_hour": False,
                    "zone": None, "cumulative_risk_ratio": None, "simultaneous_peak": None,
                })
                continue
            if h > current_hour:
                hours_out.append({
                    "hour": h, "start": h_start, "end": h_start + 3600,
                    "state": "future", "in_progress": False, "business_hour": is_biz,
                    "zone": None, "cumulative_risk_ratio": None, "simultaneous_peak": None,
                })
                continue

            ap_map = by_hour_ap.get(h, {})
            in_prog = (day_zero == today_zero and h == current_hour)
            if not ap_map:
                hours_out.append({
                    "hour": h, "start": h_start, "end": h_start + 3600,
                    "state": "in_progress" if in_prog else "unmeasured",
                    "in_progress": in_prog, "business_hour": is_biz,
                    "zone": None, "cumulative_risk_ratio": None, "simultaneous_peak": None,
                })
                continue

            ap_grades = []
            observed_aps = 0
            risk_aps_cumulative = 0
            for ap_id, rlist in ap_map.items():
                if expected_hour_opportunities_override and h in expected_hour_opportunities_override:
                    adjusted = [dict(r, scheduled_opportunities=expected_hour_opportunities_override[h]) for r in rlist]
                else:
                    adjusted = rlist
                ag = evaluate_ap_hourly_grade(adjusted, policy=policy)
                ag["physical_ap_id"] = ap_id
                ag["ap_name"] = rlist[0]["ap_name"]
                ap_grades.append(ag)
                if ag["grade"] != "maintenance_excluded":
                    observed_aps += 1
                    if ag["transient_risk"]:
                        risk_aps_cumulative += 1

            zone_eval = evaluate_zone_hourly_grade(ap_grades, policy=policy)
            cum_ratio = (risk_aps_cumulative / observed_aps * 100.0) if observed_aps > 0 else None

            # Simultaneous peak risk ratio: requires >=80% frame coverage (evaluable_aps / expected_aps).
            peak_info = {"status": "unavailable", "ratio_pct": None, "reason": "no_aligned_frames"}
            best_peak = None
            for fr in frames_by_hour.get(h, ()):
                exp_n = fr["expected_aps"]
                ev_n = fr["evaluable_aps"]
                if exp_n <= 0 or (ev_n / exp_n * 100.0) < policy.zone_min_valid_pct:
                    continue
                ratio = (fr["risky_aps"] / ev_n * 100.0) if ev_n > 0 else 0.0
                if best_peak is None or ratio > best_peak["ratio_pct"]:
                    best_peak = {
                        "status": "ok",
                        "ratio_pct": ratio,
                        "frame_ts": fr["frame_ts"],
                        "risky_aps": fr["risky_aps"],
                        "evaluable_aps": ev_n,
                        "expected_aps": exp_n,
                        "frame_coverage_pct": ev_n / exp_n * 100.0,
                    }
            if best_peak is not None:
                peak_info = best_peak
            elif frames_by_hour.get(h):
                peak_info = {"status": "unavailable", "ratio_pct": None, "reason": "frame_coverage_below_80pct"}

            hours_out.append({
                "hour": h,
                "start": h_start,
                "end": h_start + 3600,
                "state": "in_progress" if in_prog else zone_eval["grade"],
                "in_progress": in_prog,
                "business_hour": is_biz,
                "expected_opportunities_policy": expected_opportunities_for_hour(h_start, 60, collection_policy),
                "zone": zone_eval,
                "cumulative_risk_aps": risk_aps_cumulative,
                "observed_aps": observed_aps,
                "cumulative_risk_ratio": cum_ratio,
                "simultaneous_peak": peak_info,
            })

        return {
            "day_start": day_zero,
            "band": band,
            "business_hours": business_hours,
            "policy_version": policy.policy_version,
            "collection_policy_version": collection_policy.policy_version,
            "basis": "persistent_incremental_hourly_rf_v2",
            "hours": hours_out,
        }

    def query_area_24h_heatmap(
        self,
        day_start: int,
        *,
        band: str = "5GHz",
        controllers: set | list | None = None,
        history_windows=None,
        business_hours: bool = False,
        area_resolver=None,
        policy: RFQualityPolicy = DEFAULT_RF_POLICY,
        collection_policy: CollectionPolicy = DEFAULT_POLICY,
        now: int | None = None,
        page: int = 1,
        size: int = 50,
        search: str = "",
    ) -> dict:
        """Build UI-007 Area x 24h heatmap with historical area attribution and full pagination."""
        day_zero = kst_day_start(day_start)
        now_ts = int(self.clock()) if now is None else int(now)
        today_zero = kst_day_start(now_ts)
        current_hour = (now_ts - today_zero) // 3600 if day_zero == today_zero else (24 if day_zero < today_zero else -1)

        where = ["day_start = ?"]
        params: list = [day_zero]
        if band and band != "all":
            where.append("band = ?")
            params.append(band)
        if controllers:
            placeholders = ",".join("?" for _ in controllers)
            where.append(f"owner_wlc_id IN ({placeholders})")
            params.extend(sorted(controllers))
        _restrict_hours(where, params, history_windows)

        with self._lock:
            db = self._connect()
            raw_rows = db.execute(
                f"""SELECT hour_start, physical_ap_id, ap_name, area_id, area_label,
                           util_sum, util_count,
                           interf_sum, interf_count,
                           raw_nf_sum, raw_nf_count,
                           grade_nf_sum, grade_nf_count,
                           zero_zero_nf_excluded, clients_sum, clients_count,
                           scheduled_opportunities, maintenance_excluded_opportunities,
                           risk_sample_count, transient_risk_flag, sustained_risk_flag
                    FROM rf_hourly_v2 WHERE {' AND '.join(where)}""",
                params,
            ).fetchall()

        # Group by (area_id, hour, physical_ap_id) using compact raw tuples (zero dict overhead).
        area_meta: dict[str, dict] = {}
        area_hour_aps: dict[str, dict[int, dict[str, list]]] = {}
        has_resolver = callable(area_resolver)
        for r in raw_rows:
            h_start_val = r[0]
            h = (h_start_val - day_zero) // 3600
            if not 0 <= h < 24:
                continue
            pid = r[1]
            aid = r[3] or "unconfirmed"
            alabel = r[4] or ("구역 미확인" if aid == "unconfirmed" else aid)
            reclassified = False
            if has_resolver:
                resolved = area_resolver(pid, r[2], h_start_val)
                if resolved is not None:
                    aid = resolved["area_id"]
                    alabel = resolved["label"]
                    reclassified = bool(resolved.get("reclassified_by_current_area", False))
            meta = area_meta.get(aid)
            if meta is None:
                meta = {
                    "area_id": aid, "label": alabel, "aps": set(), "reclassified_by_current_area": False
                }
                area_meta[aid] = meta
            meta["aps"].add(pid)
            if reclassified:
                meta["reclassified_by_current_area"] = True
            ah = area_hour_aps.get(aid)
            if ah is None:
                ah = {}
                area_hour_aps[aid] = ah
            hb = ah.get(h)
            if hb is None:
                hb = {}
                ah[h] = hb
            ap_list = hb.get(pid)
            if ap_list is None:
                hb[pid] = [r]
            else:
                ap_list.append(r)

        # Precompute KST business-hour flags and policy constants once per query.
        is_biz_hour = [is_kst_business_hour(day_zero, h, collection_policy) for h in range(24)]
        uw, ud = policy.util_watch, policy.util_danger
        iw, id_ = policy.interf_watch, policy.interf_danger
        nw, nd = policy.noise_watch, policy.noise_danger
        ap_min_pct = policy.ap_min_valid_pct
        z_min_pct = policy.zone_min_valid_pct
        z_danger_pct = policy.zone_danger_pct
        z_watch_pct = policy.zone_watch_pct
        z_comb_pct = policy.zone_combined_watch_pct
        p_ver = policy.policy_version

        def _eval_zone_fast(ap_map: dict[str, list]) -> dict:
            maint_excl_aps = 0
            n_total = 0
            v_valid = 0
            d_cnt = 0
            w_cnt = 0
            ok_cnt = 0
            mcheck_cnt = 0
            trans_cnt = 0
            sust_cnt = 0
            u_sum = i_sum = rnf_sum = gnf_sum = c_sum = 0.0
            u_cnt = i_cnt = rnf_cnt = gnf_cnt = c_cnt = 0

            for rlist in ap_map.values():
                # Evaluate AP across its same-band radio tuples (exact match to evaluate_ap_hourly_grade).
                ap_all_maint = True
                ap_has_held = False
                ap_any_mcheck = False
                ap_any_trans = False
                ap_any_sust = False
                best_sev = -1
                best_key = None
                best_means = None
                first_non_maint_means = None

                for r in rlist:
                    uc = r[6] or 0
                    ic = r[8] or 0
                    rnc = r[10] or 0
                    gnc = r[12] or 0
                    zex = r[13] or 0
                    cc = r[15] or 0
                    sched = r[16] or 0
                    maint = r[17] or 0
                    if r[19] or (r[18] or 0) > 0:
                        ap_any_trans = True
                    if r[20]:
                        ap_any_sust = True

                    um = (r[5] / uc) if uc > 0 else None
                    im = (r[7] / ic) if ic > 0 else None
                    rnm = (r[9] / rnc) if rnc > 0 else None
                    gnm = (r[11] / gnc) if gnc > 0 else None
                    cm = (r[14] / cc) if cc > 0 else None

                    if sched <= 0:
                        if maint > 0:
                            continue
                        ap_all_maint = False
                        ap_has_held = True
                        if first_non_maint_means is None:
                            first_non_maint_means = (um, im, rnm, gnm, cm)
                        continue

                    ap_all_maint = False
                    if first_non_maint_means is None:
                        first_non_maint_means = (um, im, rnm, gnm, cm)

                    u_pct = uc * 100.0 / sched
                    i_pct = ic * 100.0 / sched
                    gn_pct = gnc * 100.0 / sched
                    if um is None or im is None or gnm is None or u_pct < ap_min_pct or i_pct < ap_min_pct or gn_pct < ap_min_pct:
                        ap_has_held = True
                        if (gnc == 0 and zex > 0) or (zex > 0 and gn_pct < ap_min_pct):
                            ap_any_mcheck = True
                        continue

                    # Graded radio: severity 2=danger, 1=watch, 0=normal_reference
                    sev = 0
                    if um >= ud or im >= id_ or gnm > nd:
                        sev = 2
                    elif um >= uw or im >= iw or gnm > nw:
                        sev = 1
                    key = (sev, um, im, gnm)
                    if best_key is None or key > best_key:
                        best_key = key
                        best_sev = sev
                        best_means = (um, im, rnm, gnm, cm)

                if ap_all_maint:
                    maint_excl_aps += 1
                    continue
                n_total += 1
                if ap_any_trans:
                    trans_cnt += 1
                if ap_any_sust:
                    sust_cnt += 1
                if ap_has_held:
                    if ap_any_mcheck:
                        mcheck_cnt += 1
                    means = best_means if best_means is not None else first_non_maint_means
                else:
                    v_valid += 1
                    if best_sev == 2:
                        d_cnt += 1
                    elif best_sev == 1:
                        w_cnt += 1
                    else:
                        ok_cnt += 1
                    means = best_means
                if means is not None:
                    um, im, rnm, gnm, cm = means
                    if um is not None:
                        u_sum += um; u_cnt += 1
                    if im is not None:
                        i_sum += im; i_cnt += 1
                    if rnm is not None:
                        rnf_sum += rnm; rnf_cnt += 1
                    if gnm is not None:
                        gnf_sum += gnm; gnf_cnt += 1
                    if cm is not None:
                        c_sum += cm; c_cnt += 1

            held_cnt = n_total - v_valid
            cov_pct = (v_valid / n_total * 100.0) if n_total > 0 else None
            d_pct = (d_cnt / v_valid * 100.0) if v_valid > 0 else None
            comb_pct = ((w_cnt + d_cnt) / v_valid * 100.0) if v_valid > 0 else None

            if n_total == 0:
                grade, reason = (
                    ("maintenance_excluded", "all_aps_in_planned_maintenance")
                    if maint_excl_aps else ("held", "no_eligible_aps")
                )
            elif v_valid == 0 or cov_pct < z_min_pct:
                grade, reason = "held", "zone_coverage_below_threshold"
            elif d_pct >= z_danger_pct:
                grade, reason = "danger", "danger_ratio_exceeded"
            elif d_pct >= z_watch_pct or comb_pct >= z_comb_pct:
                grade = "watch"
                reason = "watch_danger_ratio_exceeded" if d_pct >= z_watch_pct else "combined_ratio_exceeded"
            else:
                grade, reason = "normal_reference", "within_zone_reference_thresholds"

            return {
                "N": n_total,
                "V": v_valid,
                "D": d_cnt,
                "W": w_cnt,
                "normal_reference": ok_cnt,
                "held_count": held_cnt,
                "measurement_check_count": mcheck_cnt,
                "maintenance_excluded_aps": maint_excl_aps,
                "transient_risk_aps": trans_cnt,
                "sustained_risk_aps": sust_cnt,
                "coverage_pct": cov_pct,
                "danger_pct": d_pct,
                "combined_watch_danger_pct": comb_pct,
                "reference_averages": {
                    "util_mean": (u_sum / u_cnt) if u_cnt else None,
                    "interf_mean": (i_sum / i_cnt) if i_cnt else None,
                    "raw_nf_mean": (rnf_sum / rnf_cnt) if rnf_cnt else None,
                    "grade_nf_mean": (gnf_sum / gnf_cnt) if gnf_cnt else None,
                    "clients_mean": (c_sum / c_cnt) if c_cnt else None,
                },
                "policy_version": p_ver,
                "inventory_verified": True,
                "grade": grade,
                "reason": reason,
            }

        needle = search.strip().casefold()
        area_rows = []
        for aid, meta in area_meta.items():
            if needle and needle not in meta["label"].casefold() and needle not in aid.casefold():
                continue
            cells = []
            danger_hours = watch_hours = 0
            max_danger_pct = -1.0
            area_hours = area_hour_aps.get(aid, {})
            for h in range(24):
                h_start = day_zero + h * 3600
                if business_hours and not is_biz_hour[h]:
                    cells.append({"hour": h, "start": h_start, "state": "excluded", "zone": None})
                    continue
                if h > current_hour:
                    cells.append({"hour": h, "start": h_start, "state": "future", "zone": None})
                    continue
                ap_map = area_hours.get(h)
                if not ap_map:
                    cells.append({"hour": h, "start": h_start, "state": "unmeasured", "zone": None})
                    continue
                z = _eval_zone_fast(ap_map)
                if z["grade"] == "danger":
                    danger_hours += 1
                elif z["grade"] == "watch":
                    watch_hours += 1
                if z["danger_pct"] is not None and z["danger_pct"] > max_danger_pct:
                    max_danger_pct = z["danger_pct"]
                cells.append({
                    "hour": h,
                    "start": h_start,
                    "state": z["grade"],
                    "in_progress": day_zero == today_zero and h == current_hour,
                    "zone": z,
                })
            area_rows.append({
                "area_id": aid,
                "label": meta["label"],
                "ap_count": len(meta["aps"]),
                "reclassified_by_current_area": meta["reclassified_by_current_area"],
                "danger_hours": danger_hours,
                "watch_hours": watch_hours,
                "max_danger_pct": max_danger_pct if max_danger_pct >= 0 else None,
                "hours": cells,
            })

        # Rank worst areas first, keeping unconfirmed area visible without ever dropping areas.
        area_rows.sort(key=lambda a: (
            a["area_id"] == "unconfirmed",
            -a["danger_hours"],
            -(a["max_danger_pct"] or 0.0),
            -a["watch_hours"],
            a["label"].casefold(),
        ))
        total = len(area_rows)
        page = max(1, int(page))
        size = max(1, min(500, int(size)))
        start_idx = (page - 1) * size
        return {
            "day_start": day_zero,
            "band": band,
            "business_hours": business_hours,
            "policy_version": policy.policy_version,
            "total_areas": total,
            "page": page,
            "size": size,
            "areas": area_rows[start_idx:start_idx + size],
        }

    def query_ap_24h_heatmap(
        self,
        day_start: int,
        *,
        area_id: str | None = None,
        band: str = "5GHz",
        controllers: set | list | None = None,
        history_windows=None,
        business_hours: bool = False,
        area_resolver=None,
        policy: RFQualityPolicy = DEFAULT_RF_POLICY,
        collection_policy: CollectionPolicy = DEFAULT_POLICY,
        now: int | None = None,
        page: int = 1,
        size: int = 100,
    ) -> dict:
        """Build UI-007 AP x 24h heatmap for a selected area matching area totals exactly."""
        day_zero = kst_day_start(day_start)
        now_ts = int(self.clock()) if now is None else int(now)
        today_zero = kst_day_start(now_ts)
        current_hour = (now_ts - today_zero) // 3600 if day_zero == today_zero else (24 if day_zero < today_zero else -1)

        where = ["day_start = ?"]
        params: list = [day_zero]
        if band and band != "all":
            where.append("band = ?")
            params.append(band)
        if area_id and not callable(area_resolver):
            where.append("area_id = ?" if area_id != "unconfirmed" else "(area_id = '' OR area_id = 'unconfirmed')")
            if area_id != "unconfirmed":
                params.append(area_id)
        if controllers:
            placeholders = ",".join("?" for _ in controllers)
            where.append(f"owner_wlc_id IN ({placeholders})")
            params.extend(sorted(controllers))
        _restrict_hours(where, params, history_windows)

        with self._lock:
            db = self._connect()
            rows = [dict(r) for r in db.execute(f"SELECT * FROM rf_hourly_v2 WHERE {' AND '.join(where)}", params).fetchall()]

        ap_meta: dict[str, dict] = {}
        ap_hours: dict[str, dict[int, list]] = {}
        for r in rows:
            h = (r["hour_start"] - day_zero) // 3600
            if not 0 <= h < 24:
                continue
            aid = r["area_id"] or "unconfirmed"
            if callable(area_resolver):
                resolved = area_resolver(r["physical_ap_id"], r["ap_name"], r["hour_start"])
                if resolved is not None:
                    aid = resolved["area_id"]
            if area_id and aid != area_id:
                continue
            pid = r["physical_ap_id"]
            ap_meta[pid] = {"physical_ap_id": pid, "ap_name": r["ap_name"], "owner_wlc_id": r["owner_wlc_id"], "area_id": aid}
            ap_hours.setdefault(pid, {}).setdefault(h, []).append(r)

        items = []
        for pid, meta in ap_meta.items():
            cells = []
            d_cnt = w_cnt = 0
            for h in range(24):
                h_start = day_zero + h * 3600
                is_biz = is_kst_business_hour(day_zero, h, collection_policy)
                if business_hours and not is_biz:
                    cells.append({"hour": h, "start": h_start, "state": "excluded", "eval": None})
                    continue
                if h > current_hour:
                    cells.append({"hour": h, "start": h_start, "state": "future", "eval": None})
                    continue
                rlist = ap_hours.get(pid, {}).get(h, [])
                if not rlist:
                    cells.append({"hour": h, "start": h_start, "state": "unmeasured", "eval": None})
                    continue
                ev = evaluate_ap_hourly_grade(rlist, policy=policy)
                if ev["grade"] == "danger":
                    d_cnt += 1
                elif ev["grade"] == "watch":
                    w_cnt += 1
                cells.append({
                    "hour": h,
                    "start": h_start,
                    "state": ev["grade"],
                    "in_progress": day_zero == today_zero and h == current_hour,
                    "eval": ev,
                })
            items.append({**meta, "danger_hours": d_cnt, "watch_hours": w_cnt, "hours": cells})

        items.sort(key=lambda a: (-a["danger_hours"], -a["watch_hours"], a["ap_name"].casefold()))
        total = len(items)
        page = max(1, int(page))
        size = max(1, min(500, int(size)))
        start_idx = (page - 1) * size
        return {
            "day_start": day_zero,
            "area_id": area_id,
            "band": band,
            "policy_version": policy.policy_version,
            "total_aps": total,
            "page": page,
            "size": size,
            "aps": items[start_idx:start_idx + size],
        }

    def query_5m_window(
        self,
        *,
        start_utc: int,
        end_utc: int,
        band: str = "5GHz",
        physical_ap_id: str | None = None,
        area_id: str | None = None,
        history_windows=None,
    ) -> list:
        """Read 5-minute rollup buckets in [start_utc, end_utc) for UI-018 raw-expired fallback."""
        where = ["bucket_start >= ?", "bucket_start < ?"]
        params: list = [int(start_utc), int(end_utc)]
        if history_windows is not None:
            # 5-minute buckets do not retain individual sample timestamps.
            where.append("""EXISTS (SELECT 1 FROM json_each(?) w
                WHERE owner_wlc_id = json_extract(w.value, '$[0]')
                  AND bucket_start >= json_extract(w.value, '$[1]')
                  AND bucket_start + 300 <= json_extract(w.value, '$[2]'))""")
            params.append(json.dumps(history_windows))
        if band and band != "all":
            where.append("band = ?")
            params.append(band)
        if physical_ap_id:
            where.append("physical_ap_id = ?")
            params.append(physical_ap_id)
        if area_id:
            where.append("area_id = ?")
            params.append(area_id)
        with self._lock:
            db = self._connect()
            return [dict(r) for r in db.execute(
                f"SELECT * FROM rf_5m_v2 WHERE {' AND '.join(where)} ORDER BY bucket_start ASC", params
            ).fetchall()]
