"""Shared v1.5 API service layer for Desktop (desktop_operations.py) and Service (diagnostic_web.py).

Owns lazy handles to:
- HourlyRFStore (<data_dir>/hourly-rf-v2.db) — UI-006 / UI-007 / UI-008 persistent incremental rollups
- APAreaStore (<state_root>/config/ap-areas.sqlite3) — UI-007 stable areas & Excel/CSV bulk import
- SelfDiagnosticsStore (<state_root>/logs/awqm-self-diag.json) — UI-021 AWQM self-health
- ControlLedger (<state_root>/control/control-ledger.db) — FIX-02 / UI-014 isolated control ledger

Strict guarantees:
- Read endpoints execute 0 SSH commands.
- close() cleanly drains SQLite connections for UI-012 online DB restore.
"""
import base64
from pathlib import Path
import threading
import time

from .ap_area_store import (
    APAreaStore,
    parse_csv_rows,
    parse_xlsx_rows,
)
from .collection_policy import CollectionPolicy, load_collection_policy, save_collection_policy
from .control_ledger import ControlLedger
from .hourly_rf_store import HourlyRFStore
from .rf_quality_policy import (
    RFQualityPolicy,
    load_rf_quality_policy,
    save_rf_quality_policy,
)
from .self_diagnostics import SelfDiagnosticsStore


class V15Services:
    """Thread-safe container of v1.5 read/write stores for one AWQM state root."""

    def __init__(self, state_root: Path | str, data_dir: Path | str | None = None, *, owner: str = "desktop", clock=time.time):
        self.root = Path(state_root)
        self.data_dir = Path(data_dir) if data_dir is not None else (self.root / "data")
        self.owner = owner
        self.clock = clock
        self._lock = threading.RLock()
        self._hourly_rf: HourlyRFStore | None = None
        self._area_store: APAreaStore | None = None
        self._self_diag: SelfDiagnosticsStore | None = None
        self._control_ledger: ControlLedger | None = None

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
                self._self_diag = SelfDiagnosticsStore(self.root, owner=self.owner, clock=self.clock)
            return self._self_diag

    @property
    def control_ledger(self) -> ControlLedger:
        with self._lock:
            if self._control_ledger is None:
                self._control_ledger = ControlLedger(self.root, clock=self.clock)
            return self._control_ledger

    def close_observation_stores(self):
        """Release observation SQLite pools (HourlyRFStore) for UI-012 online restore without touching control/."""
        with self._lock:
            if self._hourly_rf is not None:
                self._hourly_rf.close()
                self._hourly_rf = None

    def close(self):
        self.close_observation_stores()

    def rf_policy(self) -> RFQualityPolicy:
        return load_rf_quality_policy(self.root)

    def update_rf_policy(self, payload: dict, *, actor: str = "operator") -> dict:
        pol = RFQualityPolicy.from_dict(payload)
        saved = save_rf_quality_policy(self.root, pol, actor=actor, now=int(self.clock()))
        return {"ok": True, "policy": saved.to_dict()}

    def collection_policy(self) -> CollectionPolicy:
        return load_collection_policy(self.root)

    def update_collection_policy(self, payload: dict) -> dict:
        data = dict(payload)
        data["updated_at"] = int(self.clock())
        pol = CollectionPolicy.from_dict(data)
        save_collection_policy(self.root, pol)
        return {"ok": True, "policy": pol.to_dict()}

    def query_hourly_rf(self, params: dict) -> dict:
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
            controllers=controllers,
            area_id=area_id,
            physical_ap_id=ap_id,
            business_hours=biz,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
        )

    def query_area_heatmap(self, params: dict) -> dict:
        now = int(self.clock())
        day_start = int(params.get("day_start") or now)
        band = str(params.get("band") or "5GHz")
        ctrl = params.get("controller") or None
        controllers = {ctrl} if ctrl else None
        biz = str(params.get("business_hours", "")).lower() in ("1", "true", "yes")
        page = int(params.get("page") or 1)
        size = int(params.get("size") or 50)
        search = str(params.get("search") or "")
        store = self.area_store

        def resolver(pid, ap_name, at_utc):
            return store.resolve(pid, ap_name=ap_name, at_utc=at_utc)

        return self.hourly_rf.query_area_24h_heatmap(
            day_start,
            band=band,
            controllers=controllers,
            business_hours=biz,
            area_resolver=resolver,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
            page=page,
            size=size,
            search=search,
        )

    def query_ap_heatmap(self, params: dict) -> dict:
        now = int(self.clock())
        day_start = int(params.get("day_start") or now)
        band = str(params.get("band") or "5GHz")
        area_id = params.get("area_id") or None
        ctrl = params.get("controller") or None
        controllers = {ctrl} if ctrl else None
        biz = str(params.get("business_hours", "")).lower() in ("1", "true", "yes")
        page = int(params.get("page") or 1)
        size = int(params.get("size") or 100)
        store = self.area_store

        def resolver(pid, ap_name, at_utc):
            return store.resolve(pid, ap_name=ap_name, at_utc=at_utc)

        return self.hourly_rf.query_ap_24h_heatmap(
            day_start,
            area_id=area_id,
            band=band,
            controllers=controllers,
            business_hours=biz,
            area_resolver=resolver,
            policy=self.rf_policy(),
            collection_policy=self.collection_policy(),
            now=now,
            page=page,
            size=size,
        )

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

    def apply_area_import(self, payload: dict, *, known_aps: dict, actor: str = "operator") -> dict:
        preview = self.preview_area_import(payload, known_aps=known_aps)
        result = self.area_store.apply_bulk_import(preview, actor=actor)
        return {"ok": True, "preview": preview["counts"], **result}
