"""Shared v1.5 API service layer for Desktop (desktop_operations.py) and Service (diagnostic_web.py).

Owns lazy handles to:
- HourlyRFStore (<data_dir>/hourly-rf-v2.db) — UI-006 / UI-007 / UI-008 persistent incremental rollups
- APAreaStore (<state_root>/config/ap-areas.sqlite3) — UI-007 stable areas & Excel/CSV bulk import
- SelfDiagnosticsStore (<state_root>/logs/awqm-self-diag.json) — UI-021 AWQM self-health
- ControlLedger (<state_root>/control/control-ledger.db) — FIX-02 / UI-014 isolated control ledger
- UI-018 Incident Before/After Comparison + XLSX/HTML export (0 SSH)

Strict guarantees:
- Read endpoints execute 0 SSH commands.
- close_observation_stores() cleanly drains SQLite connections for UI-012 online DB restore.
"""
import base64
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import parse_qsl
import re
import sqlite3
import threading
import time

from .ap_area_store import (
    APAreaRollbackError,
    APAreaStore,
    _clean_text as clean_area_text,
    parse_csv_rows,
    parse_xlsx_rows,
)
from .collection_policy import (
    CollectionPolicy, POLICY_FILE as COLLECTION_POLICY_FILE, active_base_interval,
    load_collection_policy, save_collection_policy,
)
import sys

from .fs_safe import atomic_write_bytes
from .service_config import safe_path
from .control_ledger import ControlLedger, settings_restore_guard
from .hourly_rf_store import HourlyRFStore, kst_day_start
from .observation_scope import SCOPE_KEYS, _history_windows, resolve_scope
from .incident_comparison import (
    DEFAULT_WIDTH,
    VALID_WIDTHS,
    resolve_reference_time,
    compare_incident_windows,
    export_comparison_html,
    export_comparison_xlsx,
)
from .rf_quality_policy import (
    DEFAULT_RF_POLICY,
    MAX_POLICY_BYTES as MAX_RF_POLICY_BYTES,
    RFQualityPolicy,
    RF_POLICY_FILE,
    load_rf_quality_policy,
    save_rf_quality_policy,
)
from .restore_preview_receipts import RestorePreviewError, RestorePreviewReceipts
from .self_diagnostics import SelfDiagnosticsStore
from .internal_diagnostics import record_suppressed_exception
from .storage import day_for


def _opt_int(val) -> int | None:
    if val is None or val == "":
        return None
    return int(val)


def read_raw_samples_from_store(
    data_dir: Path | str,
    *,
    start_utc: int,
    end_utc: int,
    band: str | None = None,
    physical_ap_id: str | None = None,
    radio_id: str | None = None,
    limit: int = 50000,
    history_windows=None,
) -> list[dict]:
    """Read raw Radio samples from radio_YYYYMMDD.db partitions in [start_utc, end_utc) (read-only, 0 SSH)."""
    root = Path(data_dir)
    if end_utc <= start_utc or not root.exists():
        return []
    days = []
    cur = int(start_utc)
    while cur < int(end_utc):
        d = day_for(cur)
        if not days or days[-1] != d:
            days.append(d)
        cur += 43200
    last_d = day_for(int(end_utc) - 1)
    if not days or days[-1] != last_d:
        days.append(last_d)

    out = []
    for day in days:
        path = root / f"radio_{day}.db"
        if not path.is_file():
            continue
        try:
            uri = f"file:{path.as_posix()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as conn:
                where = ["observed_at>=?", "observed_at<?"]
                params = [int(start_utc), int(end_utc)]
                if radio_id:
                    where.append("radio_id=?")
                    params.append(radio_id)
                # Invalid legacy rows are not samples. Guard JSON evaluation explicitly
                # rather than relying on the order in which SQLite evaluates WHERE terms.
                payload = "CASE WHEN json_valid(payload) THEN payload ELSE NULL END"
                where.append(f"json_type({payload}) = 'object'")
                if band and band != "all":
                    where.append(f"json_extract({payload},'$.band')=?")
                    params.append(band)
                if physical_ap_id:
                    where.append(f"""COALESCE(
                        NULLIF(CAST(json_extract({payload},'$.ap_id') AS TEXT),''),
                        CAST(json_extract({payload},'$.physical_ap_id') AS TEXT),'')=?""")
                    params.append(physical_ap_id)
                if history_windows is not None:
                    where.append(f"""EXISTS (SELECT 1 FROM json_each(?) w
                        WHERE json_extract({payload},'$.controller') = json_extract(w.value, '$[0]')
                          AND observed_at >= json_extract(w.value, '$[1]')
                          AND observed_at < json_extract(w.value, '$[2]'))""")
                    params.append(json.dumps(history_windows))
                params.append(limit - len(out))
                rows = conn.execute(
                    f"SELECT payload FROM radio_raw WHERE {' AND '.join(where)} ORDER BY observed_at LIMIT ?",
                    params,
                ).fetchall()
        except sqlite3.Error:
            continue
        for (raw_payload,) in rows:
            try:
                rec = json.loads(raw_payload)
            except (ValueError, TypeError):
                continue
            if not isinstance(rec, dict):
                continue
            if band and band != "all" and rec.get("band") != band:
                continue
            ap_id = str(rec.get("ap_id") or rec.get("physical_ap_id") or "")
            if physical_ap_id and ap_id != physical_ap_id:
                continue
            out.append({
                "site": ap_id.split(":", 1)[0] if ":" in ap_id else "default",
                "physical_ap_id": ap_id,
                "radio_id": str(rec.get("radio_id") or ""),
                "band": rec.get("band"),
                "observed_at": rec.get("observed_at"),
                "ap_name": rec.get("ap_name") or ap_id,
                "owner_wlc_id": rec.get("controller") or "",
                "utilization": rec.get("utilization"),
                "interference": rec.get("interference"),
                "noise": rec.get("noise"),
                "clients": rec.get("clients"),
            })
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


class V15Services:
    """Thread-safe container of v1.5 read/write stores for one AWQM state root."""

    def __init__(self, state_root: Path | str, data_dir: Path | str | None = None, *, owner: str = "desktop", clock=time.time):
        self.root = Path(state_root)
        self.data_dir = Path(data_dir) if data_dir is not None else (self.root / "data")
        self.owner = owner
        self.clock = clock
        self._lock = threading.RLock()
        self._policy_restore_lock = threading.RLock()
        self._policy_restore_receipts = RestorePreviewReceipts()
        self._hourly_rf: HourlyRFStore | None = None
        self._area_store: APAreaStore | None = None
        self._self_diag: SelfDiagnosticsStore | None = None
        self._control_ledger: ControlLedger | None = None
        self._hang_investigations = None
        self._control_credentials = None
        self._reboot_controller = None

    @property
    def hourly_rf(self) -> HourlyRFStore:
        with self._lock:
            if self._hourly_rf is None:
                self._hourly_rf = HourlyRFStore(self.data_dir, clock=self.clock)
            return self._hourly_rf

    @property
    def area_store(self) -> APAreaStore:
        with self._lock:
            if self._area_store is None:
                self._area_store = APAreaStore(self.root, clock=self.clock)
            return self._area_store

    @property
    def self_diag(self) -> SelfDiagnosticsStore:
        with self._lock:
            if self._self_diag is None:
                self._self_diag = SelfDiagnosticsStore(self.root, collection_root=self.data_dir, owner=self.owner, clock=self.clock)
            return self._self_diag

    @property
    def control_ledger(self) -> ControlLedger:
        with self._lock:
            if self._control_ledger is None:
                if self.owner=="service" and sys.platform=="win32":
                    from .storage_locations import _owner_state_directory
                    from .service_storage_binding import runtime_service_storage_binding
                    root,identity=_owner_state_directory(self.root)
                    binding=runtime_service_storage_binding(root,identity)
                    self._control_ledger=ControlLedger(root,clock=self.clock,service_owner=binding)
                else:
                    self._control_ledger=ControlLedger(self.root,clock=self.clock)
            return self._control_ledger

    @property
    def control_credentials(self):
        with self._lock:
            if self._control_credentials is None:
                from .control_credentials import ControlCredentialStore
                self._control_credentials = ControlCredentialStore(self.root, owner=self.owner, clock=self.clock)
            return self._control_credentials

    @property
    def reboot_controller(self):
        with self._lock:
            if self._reboot_controller is None:
                from .ap_reboot_control import APRebootController
                self._reboot_controller = APRebootController(
                    self.control_ledger,
                    self.control_credentials,
                    clock=self.clock,
                )
            return self._reboot_controller

    @property
    def hang_investigations(self):
        with self._lock:
            if self._hang_investigations is None:
                from .hang_investigation import HangInvestigationManager
                self._hang_investigations = HangInvestigationManager(self.root, data_root=self.data_dir, clock=self.clock)
            return self._hang_investigations

    def close_observation_stores(self):
        """Release observation SQLite pools (HourlyRFStore) for UI-012 online restore without touching control/."""
        with self._lock:
            if self._hourly_rf is not None:
                self._hourly_rf.close()
                self._hourly_rf = None
            self._hang_investigations = None

    def close(self):
        self.close_observation_stores()

    def rf_policy(self) -> RFQualityPolicy:
        return load_rf_quality_policy(self.root)

    _RF_ORDINARY_FIELDS = frozenset({
        "util_watch", "util_danger", "interf_watch", "interf_danger", "noise_watch", "noise_danger",
    })

    _RF_ADVANCED_FIELDS = frozenset({
        "zone_watch_pct", "zone_danger_pct", "zone_combined_watch_pct", "ap_min_valid_pct", "zone_min_valid_pct",
    })

    @classmethod
    def _rf_snapshot(cls, policy: RFQualityPolicy) -> dict:
        values = policy.to_dict()
        revision = sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {"ok": True, "policy": values, "revision": revision,
                "standard_thresholds": {key: getattr(DEFAULT_RF_POLICY, key)
                                        for key in sorted(cls._RF_ORDINARY_FIELDS)}}

    def ap_rf_list_reference(self) -> tuple[RFQualityPolicy | None, str]:
        """One bounded snapshot for an AP list read; invalid data never means standard."""
        def unique(pairs):
            doc = dict(pairs)
            if len(doc) != len(pairs):
                raise ValueError("duplicate RF policy field")
            return doc

        with self._policy_restore_lock:
            try:
                path = safe_path(self.root, RF_POLICY_FILE)
                with path.open("rb") as source:
                    raw = source.read(MAX_RF_POLICY_BYTES + 1)
                if len(raw) > MAX_RF_POLICY_BYTES:
                    return None, "unverified"
                data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
                if not isinstance(data, dict) or not (self._RF_ORDINARY_FIELDS | {"version"}) <= data.keys():
                    return None, "unverified"
                saved = RFQualityPolicy.from_dict(data)
                if data.get("policy_version") != saved.policy_version:
                    return None, "unverified"
                return saved, "saved"
            except FileNotFoundError:
                return DEFAULT_RF_POLICY, "standard"
            except (OSError, ValueError, RecursionError):
                return None, "unverified"

    def rf_policy_snapshot(self) -> dict:
        with self._policy_restore_lock:
            return self._rf_snapshot(self.rf_policy())

    def update_rf_policy(self, payload: dict, *, actor: str = "operator") -> dict:
        if {"threshold_changes", "expected_revision"} & payload.keys():
            changes = payload.get("threshold_changes")
            revision = payload.get("expected_revision")
            if (set(payload) != {"expected_revision", "threshold_changes"}
                    or not isinstance(changes, dict) or not changes
                    or changes.keys() - (self._RF_ORDINARY_FIELDS | self._RF_ADVANCED_FIELDS)
                    or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision)):
                raise ValueError("invalid ordinary RF policy edit")
            with self._policy_restore_lock:
                current = self.rf_policy()
                snapshot = self._rf_snapshot(current)
                if revision != snapshot["revision"]:
                    return {"ok": False, "error": "stale_rf_policy"}
                candidate = replace(current, **changes)
                if candidate == current:
                    return snapshot
                saved = save_rf_quality_policy(self.root, candidate, actor=actor, now=int(self.clock()))
                try:
                    confirmed = self.rf_policy()
                except (OSError, ValueError):
                    return {"ok": False, "error": "rf_policy_readback_unconfirmed"}
                if confirmed != saved or any(getattr(confirmed, key) != value for key, value in changes.items()):
                    return {"ok": False, "error": "rf_policy_readback_unconfirmed"}
                return self._rf_snapshot(confirmed)
        pol = RFQualityPolicy.from_dict(payload)
        with self._policy_restore_lock:
            saved = save_rf_quality_policy(self.root, pol, actor=actor, now=int(self.clock()))
        return {"ok": True, "policy": saved.to_dict()}

    def collection_policy(self) -> CollectionPolicy:
        return load_collection_policy(self.root)

    def update_collection_policy(self, payload: dict) -> dict:
        data = dict(payload)
        data["updated_at"] = int(self.clock())
        pol = CollectionPolicy.from_dict(data)
        with self._policy_restore_lock:
            save_collection_policy(self.root, pol)
        return {"ok": True, "policy": pol.to_dict()}

    def ingest_radios(
        self,
        radios,
        *,
        maintenance_store=None,
        now: int | None = None,
    ) -> dict:
        """Convert Radio dataclass instances/dicts and feed persistent HourlyRFStore."""
        if not radios:
            return {"accepted": 0, "duplicates": 0, "skipped": 0}
        now_ts = int(self.clock()) if now is None else int(now)
        cpol = self.collection_policy()
        rpol = self.rf_policy()
        astore = self.area_store
        maintenance_entries = {}
        samples = []
        for item in radios:
            if isinstance(item, dict):
                ap_id = str(item.get("ap_id") or item.get("physical_ap_id") or "")
                radio_id = str(item.get("radio_id") or "")
                band = item.get("band")
                obs_at = item.get("observed_at")
                ap_name = str(item.get("ap_name") or ap_id)
                ctrl = str(item.get("controller") or item.get("owner_wlc_id") or "")
                util = item.get("utilization")
                interf = item.get("interference")
                noise = item.get("noise")
                clients = item.get("clients")
            else:
                ap_id = str(getattr(item, "ap_id", "") or "")
                radio_id = str(getattr(item, "radio_id", "") or "")
                band = getattr(item, "band", None)
                obs_at = getattr(item, "observed_at", None)
                ap_name = str(getattr(item, "ap_name", "") or ap_id)
                ctrl = str(getattr(item, "controller", "") or "")
                util = getattr(item, "utilization", None)
                interf = getattr(item, "interference", None)
                noise = getattr(item, "noise", None)
                clients = getattr(item, "clients", None)
            if not ap_id or not radio_id or type(obs_at) is not int:
                continue
            site = ap_id.split(":", 1)[0] if ":" in ap_id else "default"
            area = astore.resolve(ap_id, ap_name=ap_name, at_utc=obs_at)
            planned_maint = False
            if maintenance_store is not None and ctrl:
                try:
                    if ctrl not in maintenance_entries:
                        maintenance_entries[ctrl] = maintenance_store.load_entry(ctrl)
                    entry, corrupted = maintenance_entries[ctrl]
                    if not corrupted and entry:
                        start, end = entry.get("start_utc"), entry.get("end_utc")
                        planned_maint = (type(start) is int and type(end) is int
                                         and start <= obs_at < end)
                except Exception:
                    planned_maint = False
            samples.append({
                "site": site,
                "physical_ap_id": ap_id,
                "radio_id": radio_id,
                "band": band,
                "observed_at": obs_at,
                "ap_name": ap_name,
                "owner_wlc_id": ctrl,
                "area_id": area["area_id"],
                "area_label": area["label"],
                "utilization": util,
                "interference": interf,
                "noise": noise,
                "clients": clients,
                "planned_maintenance": planned_maint,
            })
        if not samples:
            return {"accepted": 0, "duplicates": 0, "skipped": 0}
        cadence = active_base_interval(now_ts, cpol)
        return self.hourly_rf.ingest_samples(
            samples,
            policy=rpol,
            collection_policy=cpol,
            expected_interval_seconds=cadence,
            preserve_ingested_seen=True,
            now=now_ts,
        )

    RF_ROUTES = frozenset({
        "/api/v15/hourly-rf", "/api/v15/area-heatmap", "/api/v15/ap-heatmap",
        "/api/v15/comparison", "/api/v15/comparison/export.xlsx", "/api/v15/comparison/export.html",
    })

    def read_rf(self, path, view, context):
        """Use one server-side scope for grids, comparison and both file formats."""
        pairs = parse_qsl(path.query, keep_blank_values=True, max_num_fields=32)
        params = dict(pairs)
        if len(params) != len(pairs):
            raise ValueError("duplicate RF field")
        scope_info = windows = None
        comparison = path.path.startswith("/api/v15/comparison")
        export = path.path.startswith("/api/v15/comparison/export.")
        target = params.get("physical_ap_id", "")
        opaque = comparison and re.fullmatch(r"[0-9a-f]{32}", target)
        if comparison and params.get("scope", "ap") == "ap" and not target:
            raise ValueError("missing AP comparison target")
        if SCOPE_KEYS.intersection(params) or params.get("controller") or opaque:
            current = view() if callable(view) else view
            scope = resolve_scope(current, params, context)
            windows, basis = _history_windows(current, scope)
            if not comparison:
                day = kst_day_start(int(params.get("day_start") or self.clock()))
                windows = tuple(w for w in windows if w[1] < day+86400 and w[2] > day)
            if scope.problem or not windows:
                if export:
                    raise ValueError("RF membership unavailable")
                return {"available": False, "reason": scope.problem or "membership_unconfirmed",
                        "observation_scope": {**scope.public(), "history_basis": "membership_unconfirmed"}}
            scope_info = {**scope.public(), "history_basis": basis}
            if opaque:
                # The browser only knows session handles. Never treat an expired
                # handle as an empty filter or return a private wired MAC.
                with current.lock:
                    matches = {pid for row in current.rows if row["controller"] in scope.slots
                               if (pid := current.ap_index.get(row["id"]))
                               if target in (row["id"], current.token("obs-ap\0"+pid))}
                if len(matches) != 1:
                    if export:
                        raise ValueError("expired AP comparison target")
                    return {"available": False, "reason": "target_unavailable", "observation_scope": scope_info}
                params["physical_ap_id"] = next(iter(matches))
                params["target_label"] = params.get("target_label") or "AP-"+target[:10]
        if export:
            return self.export_comparison(params, fmt=path.path.rsplit(".", 1)[1], history_windows=windows)
        query = {
            "/api/v15/hourly-rf": self.query_hourly_rf, "/api/v15/area-heatmap": self.query_area_heatmap,
            "/api/v15/ap-heatmap": self.query_ap_heatmap, "/api/v15/comparison": self.query_comparison,
        }[path.path]
        result = query(params, history_windows=windows)
        if opaque:
            result["physical_ap_id"] = target
            if sample := result.get("nearest_sample"):
                sample["physical_ap_id"] = target
                if sample.get("ap_name") == params["physical_ap_id"]:
                    sample["ap_name"] = params["target_label"]
        if scope_info:
            if result.get("reason") == "membership_unconfirmed":
                scope_info["history_basis"] = "membership_unconfirmed"
            result["observation_scope"] = scope_info
        return result

    def query_hourly_rf(self, params: dict, *, history_windows=None) -> dict:
        now = int(self.clock())
        day_start = int(params.get("day_start") or now)
        band = str(params.get("band") or "5GHz")
        if band not in ("2.4GHz", "5GHz", "6GHz", "all"):
            raise ValueError("invalid band")
        area_id = params.get("area_id") or None
        ap_id = params.get("physical_ap_id") or None
        ctrl = params.get("controller") or None
        controllers = {ctrl} if ctrl else None
        biz = str(params.get("business_hours", "")).lower() in ("1", "true", "yes")
        return self.hourly_rf.query_day_24h(
            day_start,
            band=band,
            controllers=controllers, history_windows=history_windows,
            area_id=area_id,
            physical_ap_id=ap_id,
            business_hours=biz,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
        )

    def query_area_heatmap(self, params: dict, *, history_windows=None) -> dict:
        now = int(self.clock())
        day_start = int(params.get("day_start") or now)
        band = str(params.get("band") or "5GHz")
        ctrl = params.get("controller") or None
        controllers = {ctrl} if ctrl else None
        biz = str(params.get("business_hours", "")).lower() in ("1", "true", "yes")
        page = int(params.get("page") or 1)
        size = int(params.get("size") or 50)
        search = str(params.get("search") or "")
        resolver = self.area_store.build_batch_resolver()

        return self.hourly_rf.query_area_24h_heatmap(
            day_start,
            band=band,
            controllers=controllers, history_windows=history_windows,
            business_hours=biz,
            area_resolver=resolver,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
            page=page,
            size=size,
            search=search,
        )

    def query_ap_heatmap(self, params: dict, *, history_windows=None) -> dict:
        now = int(self.clock())
        day_start = int(params.get("day_start") or now)
        band = str(params.get("band") or "5GHz")
        area_id = params.get("area_id") or None
        ctrl = params.get("controller") or None
        controllers = {ctrl} if ctrl else None
        biz = str(params.get("business_hours", "")).lower() in ("1", "true", "yes")
        page = int(params.get("page") or 1)
        size = int(params.get("size") or 100)
        resolver = self.area_store.build_batch_resolver()

        return self.hourly_rf.query_ap_24h_heatmap(
            day_start,
            area_id=area_id,
            band=band,
            controllers=controllers, history_windows=history_windows,
            business_hours=biz,
            area_resolver=resolver,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
            page=page,
            size=size,
        )

    def query_comparison(self, params: dict, *, history_windows=None) -> dict:
        """Compute UI-018 before/after comparison from local raw DB or 5m rollup (0 SSH)."""
        now = int(self.clock())
        scope = str(params.get("scope") or "ap")
        band = str(params.get("band") or "5GHz")
        width = int(params.get("width") or params.get("width_seconds") or DEFAULT_WIDTH)
        physical_ap_id = params.get("physical_ap_id") or None
        radio_id = params.get("radio_id") or None
        area_id = params.get("area_id") or None
        target_label = str(params.get("target_label") or "")
        area_label = str(params.get("area_label") or "")
        t_utc = _opt_int(params.get("t_utc"))
        actual_report_at = _opt_int(params.get("actual_report_at"))
        first_valid_anomaly_at = _opt_int(params.get("first_valid_anomaly_at"))
        auto_candidate_at = _opt_int(params.get("auto_candidate_at"))
        manual_kst_at = _opt_int(params.get("manual_kst_at"))
        preferred_source = params.get("t_source") or params.get("preferred_t_source") or None
        interval_override = _opt_int(params.get("interval_override"))

        # Determine anchor window so we only read needed raw partition days
        if width not in VALID_WIDTHS:
            raise ValueError("invalid comparison width")
        probe_t = resolve_reference_time(
            actual_report_at=actual_report_at, first_valid_anomaly_at=first_valid_anomaly_at,
            auto_candidate_at=auto_candidate_at, manual_kst_at=manual_kst_at if manual_kst_at is not None else t_utc,
            preferred_source=preferred_source,
        )["t_utc"]
        if history_windows is not None and probe_t is not None:
            history_windows = tuple(w for w in history_windows if w[1] < probe_t + width and w[2] > probe_t - width)
            if not history_windows:
                return {"available": False, "reason": "membership_unconfirmed"}
        raw_samples = []
        if probe_t is not None and probe_t > 0:
            raw_samples = read_raw_samples_from_store(
                self.data_dir,
                start_utc=max(0, probe_t - width),
                history_windows=history_windows,
                end_utc=probe_t + width,
                band=band,
                physical_ap_id=physical_ap_id if scope in ("ap", "radio") else None,
                radio_id=radio_id if scope == "radio" else None,
            )

        store = self.area_store

        def resolver(pid, ap_name, at_utc):
            return store.resolve(pid, ap_name=ap_name, at_utc=at_utc)

        return compare_incident_windows(
            scope=scope,
            band=band,
            width_seconds=width,
            t_utc=t_utc,
            actual_report_at=actual_report_at,
            first_valid_anomaly_at=first_valid_anomaly_at,
            auto_candidate_at=auto_candidate_at,
            manual_kst_at=manual_kst_at,
            preferred_t_source=preferred_source,
            physical_ap_id=physical_ap_id,
            radio_id=radio_id,
            area_id=area_id,
            area_label=area_label,
            target_label=target_label,
            raw_samples=raw_samples,
            hourly_rf_store=self.hourly_rf,
            history_windows=history_windows,
            area_resolver=resolver,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            interval_override=interval_override,
            now=now,
        )

    def export_comparison(self, params: dict, *, fmt: str = "xlsx", history_windows=None) -> tuple[str, str, bytes]:
        comp = self.query_comparison(params, history_windows=history_windows)
        if comp.get("reason") == "membership_unconfirmed":
            raise ValueError("RF membership unavailable")
        if fmt == "xlsx":
            return (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "awqm-incident-comparison.xlsx",
                export_comparison_xlsx(comp),
            )
        if fmt == "html":
            return (
                "text/html; charset=utf-8",
                "awqm-incident-comparison.html",
                export_comparison_html(comp),
            )
        raise ValueError("unsupported export format")

    def preview_area_import(self, payload: dict, *, known_aps: dict) -> dict:
        mode = str(payload.get("mode") or "merge")
        if "rows" in payload and isinstance(payload["rows"], list):
            rows = payload["rows"]
        elif "csv" in payload and isinstance(payload["csv"], str):
            rows = parse_csv_rows(payload["csv"])
        elif "xlsx_base64" in payload and isinstance(payload["xlsx_base64"], str):
            raw = base64.b64decode(payload["xlsx_base64"], validate=True)
            rows = parse_xlsx_rows(raw)
        else:
            raise ValueError("import payload requires rows, csv, or xlsx_base64")
        return self.area_store.preview_bulk_import(rows, known_aps=known_aps, mode=mode)

    def assign_area(self, **assignment):
        with self._policy_restore_lock:
            return self.area_store.set_assignment(**assignment)

    def remove_area(self, physical_ap_id):
        with self._policy_restore_lock:
            return self.area_store.remove_assignment(physical_ap_id)

    def apply_area_import(self, payload: dict, *, known_aps: dict, actor: str = "operator") -> dict:
        with self._policy_restore_lock:
            preview = self.preview_area_import(payload, known_aps=known_aps)
            result = self.area_store.apply_bulk_import(preview, actor=actor)
            return {"ok": True, "preview": preview["counts"], **result}

    def _current_policy_state(self, wlc_metadata: dict | None = None) -> dict:
        return {
            "collection_policy": self.collection_policy().to_dict(),
            "rf_policy": {k: v for k, v in self.rf_policy().to_dict().items() if k != "policy_version"},
            "areas": [
                {
                    "physical_ap_id": str(a["physical_ap_id"]),
                    "site": str(a.get("site") or "default"),
                    "building": str(a.get("building") or ""),
                    "floor": str(a.get("floor") or ""),
                    "zone": str(a.get("zone") or ""),
                    "ap_name": str(a.get("ap_name") or ""),
                    "source": str(a.get("source") or "manual"),
                }
                for a in self.area_store.list_assignments()
            ],
            "wlc_metadata": wlc_metadata or {},
        }

    def export_policy_bundle(self, *, wlc_metadata: dict | None = None) -> tuple[str, str, bytes]:
        from .portable_settings_backup import encode_device_policy_bundle
        cur = self._current_policy_state(wlc_metadata=wlc_metadata)
        raw = encode_device_policy_bundle(
            collection_policy=cur["collection_policy"],
            rf_policy=cur["rf_policy"],
            areas=cur["areas"],
            wlc_metadata=cur["wlc_metadata"],
            exported_at=int(self.clock()),
        )
        return ("application/json; charset=utf-8", "AWQM-device-policy-backup.json", raw)

    def preview_policy_bundle(self, raw_bytes: bytes, *, mode: str = "merge", selected_sections=None, wlc_metadata=None) -> dict:
        from .portable_settings_backup import preview_device_policy_restore
        cur = self._current_policy_state(wlc_metadata=wlc_metadata)
        return preview_device_policy_restore(cur, raw_bytes, mode=mode, selected_sections=selected_sections)

    @staticmethod
    def _policy_restore_revision(current: dict) -> str:
        state = {**current, "areas": sorted(current["areas"], key=lambda a: a["physical_ap_id"])}
        raw = json.dumps(state, separators=(",", ":"), sort_keys=True, ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
        return sha256(raw).hexdigest()

    def confirmable_policy_preview(self, raw_bytes: bytes, *, mode: str, selected_sections, scope: tuple) -> dict:
        """Build the checklist and confirmation from the same current-state snapshot."""
        from .portable_settings_backup import preview_device_policy_restore
        with self._policy_restore_lock:
            current = self._current_policy_state()
            result = preview_device_policy_restore(current, raw_bytes, mode=mode, selected_sections=selected_sections)
            # The legacy WLC metadata must be restored via the existing WLC path.
            result["sections"].pop("wlc_metadata", None)
            for entry in result["checklist"]:
                if entry["section"] == "wlc_metadata" and entry["selected"]:
                    result["counts"][entry["action"]] -= 1
                    result["counts"]["excluded"] += 1
                    entry.update(action="unsupported", selected=False, requires_overwrite_confirm=False)
            confirmed = list(result["sections"])
            token = (self._policy_restore_receipts.issue(
                scope, raw_bytes, mode, confirmed, self._policy_restore_revision(current)
            ) if confirmed else None)
            return {**result, "confirmed_sections": confirmed, "preview_token": token}

    def policy_restore_request(self, body, *, preview, scope, actor, check_ready,
                               on_applied=None, sync_collection=None, verify_collection=None, rollback_collection=None):
        expected = {"raw", "mode", "selected_sections"}
        if not preview:
            expected.add("preview_token")
        if type(body) is not dict or set(body) != expected:
            raise RestorePreviewError("restore_preview_invalid_input")
        raw, mode, selected = body["raw"], body["mode"], body["selected_sections"]
        if (type(raw) is not str or type(mode) is not str or mode not in ("merge", "replace")
                or selected is not None and (type(selected) is not list or len(selected) > 4
                    or any(type(section) is not str for section in selected)
                    or len(set(selected)) != len(selected))):
            raise RestorePreviewError("restore_preview_invalid_input")
        raw = raw.encode("utf-8")
        if preview:
            check_ready()
            reply = self.confirmable_policy_preview(raw, mode=mode, selected_sections=selected, scope=scope)
            return {key: value for key, value in reply.items() if key != "sections"}
        with settings_restore_guard(self.root,strict_global=self.owner=="service"):
            return self.apply_confirmed_policy(raw, mode=mode, selected_sections=selected, scope=scope,
                                               token=body["preview_token"], actor=actor, check_ready=check_ready,
                                               on_applied=on_applied, sync_collection=sync_collection,
                                               verify_collection=verify_collection, rollback_collection=rollback_collection, report_failures=True)

    def apply_confirmed_policy(self, raw_bytes: bytes, *, mode: str, selected_sections, scope: tuple,
                               token: str, actor: str, check_ready, on_applied=None, sync_collection=None,
                               verify_collection=None, rollback_collection=None, report_failures=False) -> dict:
        """Require confirmation even for merge; caller supplies live access and control checks."""
        def perform():
            return self.apply_policy_bundle(raw_bytes, mode=mode, selected_sections=selected_sections,
                                            actor=actor, sync_collection=sync_collection, on_applied=on_applied,
                                            verify_collection=verify_collection, rollback_collection=rollback_collection,
                                            report_failures=report_failures)

        with self._policy_restore_lock:
            check_ready()
            return self._policy_restore_receipts.apply(
                token, scope=scope, raw=raw_bytes, mode=mode, sections=selected_sections,
                current_revision=lambda: self._policy_restore_revision(self._current_policy_state()),
                perform=perform,
            )

    @staticmethod
    def _policy_file_image(path):
        try:
            with path.open("rb") as stream:
                raw = stream.read(131073)
        except FileNotFoundError:
            return None
        if len(raw) > 131072:
            raise ValueError("policy snapshot exceeds safe limit")
        return raw

    def apply_policy_bundle(self, raw_bytes: bytes, *, mode: str = "merge", selected_sections=None,
                            actor: str = "operator", fail_hook=None, sync_collection=None, on_applied=None,
                            verify_collection=None, rollback_collection=None, report_failures=False) -> dict:
        """Write only selected changes, verify readbacks and isolate rollback failures."""
        preview = self.preview_policy_bundle(raw_bytes, mode=mode, selected_sections=selected_sections)
        allowed = {"collection_policy", "rf_policy", "areas"}
        states = {x["section"]:{"status":"kept" if x["selected"] else "not_selected"}
                  for x in preview["checklist"] if x["section"] in allowed}
        requested = {n:v for n,v in preview["sections"].items() if n in allowed}
        ignored = {x["section"] for x in preview["checklist"] if x["action"] == "unchanged"
                   or (mode == "merge" and x["action"] == "conflict" and x["section"] != "areas")}
        sections = {n:v for n,v in requested.items() if n not in ignored}
        runtime_attempted = False
        attempted, applied = [], []
        previous_areas = {a["physical_ap_id"]: a for a in self.area_store.list_assignments()} if "areas" in sections else {}
        prev_cpol = self.collection_policy() if "collection_policy" in sections else None
        paths = {name:safe_path(self.root, relative) for name,relative in
                 (("collection_policy", COLLECTION_POLICY_FILE), ("rf_policy", RF_POLICY_FILE))
                 if name in sections}
        images = {name:self._policy_file_image(path) for name,path in paths.items()}
        expected_cpol = CollectionPolicy.from_dict(sections["collection_policy"]) if "collection_policy" in sections else None
        expected_rf = RFQualityPolicy.from_dict(sections["rf_policy"]) if "rf_policy" in sections else None
        processing = None

        def values_for(area):
            return dict(site=clean_area_text(area.get("site")) or "default", building=clean_area_text(area.get("building")),
                        floor=clean_area_text(area.get("floor")), zone=clean_area_text(area.get("zone")),
                        source=str(area.get("source") or "manual"), ap_name=clean_area_text(area.get("ap_name"),128))

        planned_areas = []
        for area in sections.get("areas", ()):
            pid = str(area["physical_ap_id"]).strip()
            before = previous_areas.get(pid)
            values = values_for(area)
            if before is not None and (mode == "merge" or all(before[k] == v for k,v in values.items())):
                continue
            values["wired_mac"] = (before or {}).get("wired_mac", "")
            planned_areas.append((pid, values))

        def finish():
            nonlocal processing
            for name in applied:
                states[name] = {"status":"applied"}
            result = {"ok": True, "outcome":"verified", "applied": applied,
                      "counts": preview["counts"], "sections": states}
            if on_applied is not None and applied:
                processing = None
                on_applied(result)
            return result

        try:
            if expected_cpol is not None:
                processing = "collection_policy"
                attempted.append(processing)
                self.update_collection_policy(sections[processing])
                persisted = self.collection_policy()
                if any(persisted.to_dict()[key] != value for key,value in expected_cpol.to_dict().items()
                       if key not in ("updated_at","policy_version")):
                    raise RuntimeError("collection policy readback mismatch")
                if sync_collection is not None:
                    runtime_attempted = True
                    sync_collection(persisted)
                if verify_collection is not None and not verify_collection(persisted):
                    raise RuntimeError("collection runtime readback mismatch")
                applied.append(processing)
            if expected_rf is not None:
                processing = "rf_policy"
                if callable(fail_hook):
                    fail_hook(processing)
                attempted.append(processing)
                self.update_rf_policy(sections[processing], actor=actor)
                persisted_rf = self.rf_policy().to_dict()
                if any(persisted_rf[key] != value for key,value in expected_rf.to_dict().items()
                       if key not in ("updated_at","policy_version","history")):
                    raise RuntimeError("RF policy readback mismatch")
                applied.append(processing)
            if planned_areas:
                processing = "areas"
                if callable(fail_hook):
                    fail_hook(processing)
                attempted.append(processing)
                with self.area_store.assignment_transaction() as db:
                    current = {row["physical_ap_id"]: row for row in self.area_store.list_assignments(_db=db)}
                    if any(current.get(pid) != previous_areas.get(pid) for pid,_ in planned_areas):
                        raise RuntimeError("area assignment changed during restore")
                    for pid, values in planned_areas:
                        self.area_store.set_assignment(physical_ap_id=pid, actor=actor, _db=db, **values)
                    stored = {row["physical_ap_id"]: row for row in self.area_store.list_assignments(_db=db)}
                    if any(pid not in stored or any(stored[pid][k] != v for k,v in values.items())
                           for pid,values in planned_areas):
                        raise RuntimeError("area readback mismatch")
                    applied.append(processing)
                    result = finish()
                return result
            return finish()
        except BaseException as error:
            # Always try all compensations, even if one write or readback fails.
            recovered = {}
            for name in reversed(attempted):
                try:
                    if name in paths:
                        path, image = paths[name], images[name]
                        if self._policy_file_image(path) != image:
                            if image is None:
                                path.unlink(missing_ok=True)
                            else:
                                atomic_write_bytes(path, image)
                        recovered[name] = self._policy_file_image(path) == image
                    else:
                        # Current rows and history share the same transaction.
                        recovered[name] = not isinstance(error, APAreaRollbackError)
                except Exception as rollback_error:
                    recovered[name] = False
                    record_suppressed_exception("settings_restore_compensation", rollback_error)
            if runtime_attempted:
                try:
                    if rollback_collection is not None:
                        if not rollback_collection():
                            recovered["collection_policy"] = False
                    else:
                        sync_collection(prev_cpol)
                        if verify_collection is not None and not verify_collection(prev_cpol):
                            recovered["collection_policy"] = False
                except Exception as rollback_error:
                    recovered["collection_policy"] = False
                    record_suppressed_exception("settings_runtime_restore_compensation", rollback_error)
            if not report_failures or not isinstance(error, Exception):
                raise
            record_suppressed_exception("confirmed_policy_restore", error)
            for name in sections:
                states[name] = {"status":("rolled_back" if recovered[name] else "rollback_unverified")
                                if name in recovered else ("failed" if name == processing else "not_attempted")}
            outcome = ("rollback_verified" if all(recovered.values()) else "rollback_unverified") if recovered else "failed"
            return {"ok":False,"outcome":outcome,"applied":[],"counts":preview["counts"],"sections":states}

    # ── Stage 5: UI-014 Manual Hang Reports, Approved Investigations & UI-020 Common Cause ──

    def register_manual_hang_report(self, body: dict, *, actor: str = "operator") -> dict:
        return self.hang_investigations.register_manual_report(
            physical_ap_id=str(body.get("physical_ap_id") or "").strip(),
            ap_name=str(body.get("ap_name") or "").strip(),
            owner_wlc_id=str(body.get("owner_wlc_id") or "").strip(),
            owner_wlc_ip=str(body.get("owner_wlc_ip") or "").strip(),
            symptom_type=str(body.get("symptom_type") or "comm_stall").strip(),
            channel=str(body.get("channel") or "voc").strip(),
            actual_report_utc=_opt_int(body.get("actual_report_utc")),
            ap_up=body.get("ap_up") if isinstance(body.get("ap_up"), bool) else True,
            note=str(body.get("note") or ""),
            actor=actor,
        )

    def approve_hang_investigation(self, body: dict, *, actor: str = "operator") -> dict:
        cmds = body.get("commands") or ["show ap debug client-table"]
        return self.hang_investigations.approve_and_queue(
            str(body.get("incident_id") or "").strip(),
            physical_ap_id=str(body.get("physical_ap_id") or "").strip(),
            ap_name=str(body.get("ap_name") or "").strip(),
            owner_wlc_id=str(body.get("owner_wlc_id") or "").strip(),
            owner_wlc_ip=str(body.get("owner_wlc_ip") or "").strip(),
            commands=cmds,
            actor=actor,
            idempotency_key=str(body.get("idempotency_key") or "").strip() or None,
        )

    def cancel_hang_investigation(self, body: dict, *, actor: str = "operator") -> dict:
        return self.hang_investigations.cancel_investigation(
            str(body.get("job_id") or "").strip(),
            actor=actor,
            reason=str(body.get("reason") or "user_cancelled"),
        )

    def record_hang_recovery(self, body: dict, *, actor: str = "operator") -> dict:
        return self.hang_investigations.record_recovery(
            str(body.get("incident_id") or "").strip(),
            source=str(body.get("source") or "operator_confirmed"),
            actor=actor,
            reason=str(body.get("reason") or ""),
        )

    def query_common_causes(
        self,
        *,
        store=None,
        events: list[dict] | None = None,
        params: dict | None = None,
        wlc_diagnostics: dict | None = None,
    ) -> dict:
        """Read-only UI-020 multi-AP common-cause analysis over local stored events (0 SSH)."""
        from .common_cause_analysis import analyze_common_causes

        params = params or {}
        collected: list[dict] = list(events or [])
        wlc_totals: dict[str, int] = {}
        area_totals: dict[str, int] = {}

        if not collected:
            area_resolve = self.area_store.build_batch_resolver()
            # Pull open/recent v1.5 Hang incidents (both auto and manual VOC reports)
            for inc in self.hang_investigations.list_incidents(limit=300):
                if inc.get("state") == "RECOVERED_CONFIRMED":
                    continue
                area = area_resolve(inc["physical_ap_id"], ap_name=inc.get("ap_name") or "")
                collected.append({
                    "physical_ap_id": inc["physical_ap_id"],
                    "ap_name": inc.get("ap_name") or inc["physical_ap_id"],
                    "owner_wlc_id": inc.get("owner_wlc_id") or "",
                    "area_id": area.get("area_id") or "",
                    "area_label": area.get("label") or "구역 미확인",
                    "symptom": inc.get("symptom_type") or "comm_stall",
                    "observed_at": inc.get("first_auto_utc") or inc.get("recorded_at"),
                    "reported_at": inc.get("first_report_utc"),
                    "source": inc.get("origin") or "manual",
                    "incident_id": inc["incident_id"],
                    "auth_or_join_failure": inc.get("symptom_type") in ("join_fail", "comm_stall"),
                })
            # Also fold in active RF/incident observations from Store if available
            if store is not None:
                try:
                    snap = store.snapshot()
                    seen_wlc_aps: dict[str, set[str]] = {}
                    seen_area_aps: dict[str, set[str]] = {}
                    seen_ap_areas: dict[str, str] = {}
                    for r in snap.get("radios", ()):
                        ap_id = str(r.get("ap_id") or "")
                        wlc = str(r.get("controller") or "")
                        if ap_id and wlc:
                            seen_wlc_aps.setdefault(wlc, set()).add(ap_id)
                            aid = seen_ap_areas.get(ap_id)
                            if aid is None:
                                area = area_resolve(ap_id, ap_name=str(r.get("ap_name") or ""))
                                aid = area.get("area_id") or ""
                                seen_ap_areas[ap_id] = aid
                            if aid:
                                seen_area_aps.setdefault(aid, set()).add(ap_id)
                    wlc_totals = {k: len(v) for k, v in seen_wlc_aps.items()}
                    area_totals = {k: len(v) for k, v in seen_area_aps.items()}
                    for inc in snap.get("incidents", ()):
                        if inc.get("closed_at") is not None:
                            continue
                        ap_id = str(inc.get("ap_id") or inc.get("radio_id") or "")
                        area = area_resolve(ap_id, ap_name=str(inc.get("ap_name") or ""))
                        collected.append({
                            "physical_ap_id": ap_id,
                            "ap_name": str(inc.get("ap_name") or ap_id),
                            "owner_wlc_id": str(inc.get("controller") or ""),
                            "area_id": area.get("area_id") or "",
                            "area_label": area.get("label") or "구역 미확인",
                            "symptom": str(inc.get("kind") or inc.get("status") or "rf_quality"),
                            "observed_at": inc.get("opened_at") or inc.get("detected_at"),
                            "source": "auto",
                            "incident_id": str(inc.get("id") or ""),
                        })
                except Exception:
                    pass

        ctrl_filter = str(params.get("controller") or "").strip()
        if ctrl_filter:
            collected = [e for e in collected if e.get("owner_wlc_id") == ctrl_filter]

        return analyze_common_causes(
            collected,
            wlc_diagnostics=wlc_diagnostics,
            wlc_service_ap_totals=wlc_totals or None,
            area_service_ap_totals=area_totals or None,
        )

    def control_status(self) -> dict:
        """Read-only status of separated control credentials, field attestations, and isolated control/ ledger."""
        return {
            "ok": True,
            "account": self.control_credentials.status(),
            "attestations": self.control_credentials.list_attestations(),
            "active_lock": self.control_ledger.active_lock(),
            "blocking_actions": self.control_ledger.blocking_actions(),
            "recent_actions": self.control_ledger.list_actions(limit=20),
            "continuity": self.control_ledger.verify_continuity(),
        }

