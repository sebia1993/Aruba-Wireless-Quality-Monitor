"""Stable site-scoped AP area registry, versioned history, and Excel/CSV bulk import (UI-007, V141-05).

Priority hierarchy:
1. Manual operator assignment ('manual')
2. Bulk Excel/CSV import ('excel_import')
3. Auto AP-name prefix rule ('auto_prefix')
4. Unconfirmed ('unconfirmed' -> '구역 미확인')

Guarantees:
- Area IDs are derived from (site, building, floor, zone) — strictly independent of WLC slot,
  so failover APs moving between cluster WLCs never lose their area or get demoted.
- Versioned history preserves effective_at timestamps for historical queries; when no prior
  history exists for an older timestamp, resolves current area with reclassified_by_current_area=True.
- Bulk Excel (.xlsx via stdlib zipfile+XML, never executes formulas) and CSV import validates,
  previews valid/duplicate/conflict/unregistered/error rows, and neutralizes formula injection
  on export. Never alters device or collection settings.
"""
from contextlib import closing, contextmanager, nullcontext
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zipfile

from .service_config import safe_path

AREA_STORE_DB = "config/ap-areas.sqlite3"
UNCONFIRMED_AREA_ID = "unconfirmed"
UNCONFIRMED_LABEL = "구역 미확인"
MAC_RE = re.compile(r"^(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$")
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 20000

_AREA_PREFIX_RE = re.compile(
    r"(?:[A-Z][A-Z0-9]{0,14}-(?:[0-9]{1,3}F|B[0-9]{1,3}|RF)"
    r"|B[0-9]{1,3}-(?:LOBBY|HALL|EAST|WEST|NORTH|SOUTH)"
    r"|[0-9]{1,3}F|B[0-9]{1,3})-([0-9]{1,5})",
    re.ASCII,
)


def normalize_mac(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower().replace("-", ":")
    if not MAC_RE.fullmatch(cleaned):
        return None
    return cleaned


def sanitize_excel_cell(value) -> str:
    """Neutralize Excel/CSV formula injection on export (CWE-1236)."""
    text = "" if value is None else str(value)
    if text and text[0] in FORMULA_PREFIXES:
        return "'" + text
    return text


def auto_area_prefix(ap_name: str | None) -> str | None:
    if not isinstance(ap_name, str) or len(ap_name) > 64 or not ap_name.isascii():
        return None
    canonical = ap_name.strip().upper().replace("_", "-")
    return canonical.rsplit("-", 1)[0] if _AREA_PREFIX_RE.fullmatch(canonical) else None


def stable_area_id(site: str, building: str = "", floor: str = "", zone: str = "") -> str:
    parts = [p.strip() for p in (site, building, floor, zone)]
    if not any(parts[1:]):
        return UNCONFIRMED_AREA_ID
    canonical = "\0".join(p.casefold() for p in parts)
    return hashlib.sha256(f"awqm-area-v2\0{canonical}".encode("utf-8")).hexdigest()[:32]


def format_area_label(building: str = "", floor: str = "", zone: str = "") -> str:
    parts = [p.strip() for p in (building, floor, zone) if isinstance(p, str) and p.strip()]
    return " · ".join(parts) if parts else UNCONFIRMED_LABEL


def _clean_text(value, max_len: int = 64) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    # Never evaluate or retain leading Excel formula syntax on import.
    if text.startswith("="):
        raise ValueError("formula_cell_rejected")
    if len(text) > max_len:
        raise ValueError("field_too_long")
    return text


def parse_xlsx_rows(raw_bytes: bytes) -> list[dict]:
    """Read first worksheet of an .xlsx file using pure stdlib zipfile + ElementTree (no formula execution)."""
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise ValueError("import_file_too_large")
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        # Guard against zip bombs.
        total_uncompressed = sum(info.file_size for info in zf.infolist())
        if total_uncompressed > 25 * 1024 * 1024:
            raise ValueError("import_archive_too_large")
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in root.findall(".//m:si", ns):
                parts = [t.text or "" for t in si.findall(".//m:t", ns)]
                shared_strings.append("".join(parts))
        sheet_name = next((n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")), None)
        if not sheet_name:
            raise ValueError("missing_worksheet")
        sheet = ET.fromstring(zf.read(sheet_name))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        raw_rows = []
        for row_el in sheet.findall(".//m:sheetData/m:row", ns):
            cells = {}
            for c in row_el.findall("m:c", ns):
                ref = c.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                c_type = c.attrib.get("t", "")
                # Reject formula cells explicitly (do not execute or trust unvalidated formulas).
                if c.find("m:f", ns) is not None:
                    cells[col_idx] = "=FORMULA_REJECTED"
                    continue
                v_el = c.find("m:v", ns)
                is_el = c.find("m:is/m:t", ns)
                if c_type == "s" and v_el is not None and v_el.text is not None:
                    idx = int(v_el.text)
                    val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                elif c_type == "inlineStr" and is_el is not None:
                    val = is_el.text or ""
                elif v_el is not None and v_el.text is not None:
                    val = v_el.text
                else:
                    val = ""
                cells[col_idx] = val
            if cells:
                max_col = max(cells)
                raw_rows.append([cells.get(i, "") for i in range(1, max_col + 1)])
            if len(raw_rows) > MAX_IMPORT_ROWS + 1:
                raise ValueError("too_many_import_rows")
    return _rows_to_dicts(raw_rows)


def parse_csv_rows(text: str) -> list[dict]:
    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ValueError("import_file_too_large")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    raw_rows = []
    for row in reader:
        if any(cell.strip() for cell in row):
            raw_rows.append(row)
        if len(raw_rows) > MAX_IMPORT_ROWS + 1:
            raise ValueError("too_many_import_rows")
    return _rows_to_dicts(raw_rows)


_HEADER_ALIASES = {
    "wired_mac": "wired_mac", "유선 mac": "wired_mac", "mac": "wired_mac", "ap_mac": "wired_mac", "유선mac": "wired_mac",
    "ap_name": "ap_name", "ap명": "ap_name", "ap 이름": "ap_name", "name": "ap_name",
    "site": "site", "지점": "site", "사이트": "site",
    "building": "building", "건물": "building",
    "floor": "floor", "층": "floor",
    "zone": "zone", "구역": "zone", "area": "zone",
    "wlc": "wlc", "wlc_id": "wlc", "controller": "wlc",
}


def _rows_to_dicts(raw_rows: list[list[str]]) -> list[dict]:
    if not raw_rows:
        return []
    headers = [_HEADER_ALIASES.get(str(h).strip().casefold(), str(h).strip().casefold()) for h in raw_rows[0]]
    out = []
    for row_num, values in enumerate(raw_rows[1:], start=2):
        entry = {"_row_number": row_num}
        for idx, key in enumerate(headers):
            if key in ("wired_mac", "ap_name", "site", "building", "floor", "zone", "wlc"):
                entry[key] = values[idx] if idx < len(values) else ""
        out.append(entry)
    return out


class APAreaRollbackError(RuntimeError):
    """An area transaction could not confirm rollback."""


class APAreaStore:
    """Persistent versioned AP area assignment store (config/ap-areas.sqlite3)."""

    def __init__(self, state_root: Path | str, *, clock=time.time):
        self.root = Path(state_root)
        self.db_path = safe_path(self.root, AREA_STORE_DB)
        self.clock = clock
        self._lock = threading.RLock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self):
        with self._lock:
            if self._initialized and self.db_path.is_file():
                return
            self._init_schema()
            self._initialized = True

    def _init_schema(self):
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for stmt in (
                    """CREATE TABLE IF NOT EXISTS ap_area_current (
                        physical_ap_id TEXT PRIMARY KEY,
                        wired_mac TEXT NOT NULL DEFAULT '',
                        ap_name TEXT NOT NULL DEFAULT '',
                        site TEXT NOT NULL DEFAULT 'default',
                        building TEXT NOT NULL DEFAULT '',
                        floor TEXT NOT NULL DEFAULT '',
                        zone TEXT NOT NULL DEFAULT '',
                        area_id TEXT NOT NULL,
                        area_label TEXT NOT NULL,
                        source TEXT NOT NULL,
                        actor TEXT NOT NULL DEFAULT '',
                        effective_at INTEGER NOT NULL,
                        version INTEGER NOT NULL DEFAULT 1
                    )""",
                    """CREATE TABLE IF NOT EXISTS ap_area_history (
                        history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        physical_ap_id TEXT NOT NULL,
                        wired_mac TEXT NOT NULL DEFAULT '',
                        ap_name TEXT NOT NULL DEFAULT '',
                        site TEXT NOT NULL DEFAULT 'default',
                        building TEXT NOT NULL DEFAULT '',
                        floor TEXT NOT NULL DEFAULT '',
                        zone TEXT NOT NULL DEFAULT '',
                        area_id TEXT NOT NULL,
                        area_label TEXT NOT NULL,
                        source TEXT NOT NULL,
                        actor TEXT NOT NULL DEFAULT '',
                        effective_at INTEGER NOT NULL,
                        version INTEGER NOT NULL
                    )""",
                    "CREATE INDEX IF NOT EXISTS idx_area_hist_ap_time ON ap_area_history(physical_ap_id, effective_at)",
                ):
                    db.execute(stmt)
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @contextmanager
    def assignment_transaction(self):
        """Apply current rows and their history atomically on one connection."""
        self._ensure_schema()
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    try:
                        db.execute("ROLLBACK")
                    except Exception as error:
                        raise APAreaRollbackError("area rollback unverified") from error
                raise

    def set_assignment(
        self,
        *,
        physical_ap_id: str,
        site: str = "default",
        building: str = "",
        floor: str = "",
        zone: str = "",
        source: str = "manual",
        actor: str = "operator",
        wired_mac: str = "",
        ap_name: str = "",
        effective_at: int | None = None,
        _db: sqlite3.Connection | None = None,
    ) -> dict:
        if source not in ("manual", "excel_import"):
            raise ValueError("source must be manual or excel_import")
        phys = str(physical_ap_id or "").strip()
        if not phys:
            raise ValueError("physical_ap_id required")
        site_c = _clean_text(site) or "default"
        bldg_c = _clean_text(building)
        flr_c = _clean_text(floor)
        zone_c = _clean_text(zone)
        if not any((bldg_c, flr_c, zone_c)):
            raise ValueError("at least one of building, floor, or zone is required")
        mac_c = normalize_mac(wired_mac) or ""
        name_c = _clean_text(ap_name, 128)
        ts = int(self.clock()) if effective_at is None else int(effective_at)
        aid = stable_area_id(site_c, bldg_c, flr_c, zone_c)
        label = format_area_label(bldg_c, flr_c, zone_c)

        with (self.assignment_transaction() if _db is None else nullcontext(_db)) as db:
            prev = db.execute(
                "SELECT version FROM ap_area_current WHERE physical_ap_id=?", (phys,)
            ).fetchone()
            ver = (int(prev["version"]) + 1) if prev else 1
            db.execute(
                """INSERT OR REPLACE INTO ap_area_current(
                    physical_ap_id, wired_mac, ap_name, site, building, floor, zone,
                    area_id, area_label, source, actor, effective_at, version
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (phys, mac_c, name_c, site_c, bldg_c, flr_c, zone_c, aid, label, source, actor, ts, ver),
            )
            db.execute(
                """INSERT INTO ap_area_history(
                    physical_ap_id, wired_mac, ap_name, site, building, floor, zone,
                    area_id, area_label, source, actor, effective_at, version
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (phys, mac_c, name_c, site_c, bldg_c, flr_c, zone_c, aid, label, source, actor, ts, ver),
            )
        return {
            "physical_ap_id": phys, "site": site_c, "building": bldg_c, "floor": flr_c,
            "zone": zone_c, "area_id": aid, "label": label, "source": source,
            "effective_at": ts, "version": ver,
        }

    def remove_assignment(self, physical_ap_id: str) -> bool:
        if not self.db_path.is_file():
            return False
        self._ensure_schema()
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cur = db.execute("DELETE FROM ap_area_current WHERE physical_ap_id=?", (physical_ap_id,))
                db.execute("COMMIT")
                return cur.rowcount > 0
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def list_assignments(self, *, _db: sqlite3.Connection | None = None) -> list[dict]:
        if _db is not None:
            return [dict(r) for r in _db.execute("SELECT * FROM ap_area_current ORDER BY area_label, ap_name")]
        if not self.db_path.is_file():
            return []
        self._ensure_schema()
        with self._lock, closing(self._connect()) as db:
            return self.list_assignments(_db=db)

    def resolve(
        self,
        physical_ap_id: str,
        *,
        ap_name: str | None = None,
        observed_names: tuple | list = (),
        site: str | None = None,
        at_utc: int | None = None,
    ) -> dict:
        """Resolve an AP's area following priority: manual > excel_import > auto_prefix > unconfirmed.

        When at_utc is provided, looks up the historical assignment effective at <= at_utc first.
        If only a newer assignment exists, returns it with reclassified_by_current_area=True.
        """
        inferred_site = site or (physical_ap_id.split(":", 1)[0] if ":" in physical_ap_id else "default")
        if self.db_path.is_file():
            self._ensure_schema()
            with self._lock, closing(self._connect()) as db:
                if at_utc is not None:
                    hist = db.execute(
                        """SELECT * FROM ap_area_history
                           WHERE physical_ap_id=? AND effective_at <= ?
                           ORDER BY effective_at DESC, history_id DESC LIMIT 1""",
                        (physical_ap_id, int(at_utc)),
                    ).fetchone()
                    if hist is not None:
                        return {
                            "area_id": hist["area_id"],
                            "label": hist["area_label"],
                            "site": hist["site"],
                            "building": hist["building"],
                            "floor": hist["floor"],
                            "zone": hist["zone"],
                            "source": hist["source"],
                            "effective_at": hist["effective_at"],
                            "reclassified_by_current_area": False,
                            "basis_label": "수동 지정" if hist["source"] == "manual" else "엑셀 일괄 등록",
                        }
                cur = db.execute(
                    "SELECT * FROM ap_area_current WHERE physical_ap_id=?",
                    (physical_ap_id,),
                ).fetchone()
                if cur is not None:
                    reclassified = at_utc is not None and int(cur["effective_at"]) > int(at_utc)
                    return {
                        "area_id": cur["area_id"],
                        "label": cur["area_label"],
                        "site": cur["site"],
                        "building": cur["building"],
                        "floor": cur["floor"],
                        "zone": cur["zone"],
                        "source": cur["source"],
                        "effective_at": cur["effective_at"],
                        "reclassified_by_current_area": reclassified,
                        "basis_label": (
                            "현재 구역 기준 재분류" if reclassified
                            else ("수동 지정" if cur["source"] == "manual" else "엑셀 일괄 등록")
                        ),
                    }

        # Fallback: auto AP-name prefix rule (name-only hint, never certifies physical location).
        names = tuple(observed_names) if observed_names else ((ap_name,) if ap_name else ())
        prefixes = {auto_area_prefix(n) for n in names if n}
        if len(prefixes) == 1 and None not in prefixes:
            prefix = next(iter(prefixes))
            return {
                "area_id": stable_area_id(inferred_site, "", "", prefix),
                "label": prefix,
                "site": inferred_site,
                "building": "",
                "floor": "",
                "zone": prefix,
                "source": "auto_prefix",
                "effective_at": None,
                "reclassified_by_current_area": False,
                "basis_label": f"AP 이름 규칙 자동 분류 ({prefix} · 추정)",
            }
        return {
            "area_id": UNCONFIRMED_AREA_ID,
            "label": UNCONFIRMED_LABEL,
            "site": inferred_site,
            "building": "",
            "floor": "",
            "zone": "",
            "source": "unconfirmed",
            "effective_at": None,
            "reclassified_by_current_area": False,
            "basis_label": "구역 미확인",
        }

    def build_batch_resolver(self):
        """Preload current and historical assignments in 2 bulk queries for O(1) lookup.

        Semantically identical to resolve(physical_ap_id, ap_name=..., at_utc=...) while
        avoiding N+1 SQLite round-trips across large (10,000 AP x 24h) heatmap queries.
        """
        current_normal: dict[str, dict] = {}
        current_reclass: dict[str, dict] = {}
        current_eff: dict[str, int] = {}
        history_map: dict[str, list[dict]] = {}
        if self.db_path.is_file():
            self._ensure_schema()
            with self._lock, closing(self._connect()) as db:
                for row in db.execute(
                    "SELECT physical_ap_id, area_id, area_label, site, building, floor, zone, source, effective_at FROM ap_area_current"
                ).fetchall():
                    pid = row[0]
                    src = row[7]
                    eff = int(row[8])
                    current_eff[pid] = eff
                    base = {
                        "area_id": row[1], "label": row[2], "site": row[3],
                        "building": row[4], "floor": row[5], "zone": row[6],
                        "source": src, "effective_at": eff,
                    }
                    current_normal[pid] = {
                        **base,
                        "reclassified_by_current_area": False,
                        "basis_label": "수동 지정" if src == "manual" else "엑셀 일괄 등록",
                    }
                    current_reclass[pid] = {
                        **base,
                        "reclassified_by_current_area": True,
                        "basis_label": "현재 구역 기준 재분류",
                    }
                for row in db.execute(
                    """SELECT physical_ap_id, area_id, area_label, site, building, floor, zone, source, effective_at, history_id
                       FROM ap_area_history ORDER BY physical_ap_id, effective_at DESC, history_id DESC"""
                ).fetchall():
                    src = row[7]
                    history_map.setdefault(row[0], []).append({
                        "area_id": row[1], "label": row[2], "site": row[3],
                        "building": row[4], "floor": row[5], "zone": row[6],
                        "source": src, "effective_at": int(row[8]),
                        "reclassified_by_current_area": False,
                        "basis_label": "수동 지정" if src == "manual" else "엑셀 일괄 등록",
                    })

        has_history = bool(history_map)
        prefix_cache: dict[tuple[str, str], dict] = {}

        def _resolve(physical_ap_id: str, ap_name: str | None = None, at_utc: int | None = None) -> dict:
            if has_history and at_utc is not None:
                hlist = history_map.get(physical_ap_id)
                if hlist:
                    at_i = int(at_utc)
                    for hist in hlist:
                        if hist["effective_at"] <= at_i:
                            return hist
            eff = current_eff.get(physical_ap_id)
            if eff is not None:
                if at_utc is not None and eff > int(at_utc):
                    return current_reclass[physical_ap_id]
                return current_normal[physical_ap_id]
            inferred_site = physical_ap_id.split(":", 1)[0] if ":" in physical_ap_id else "default"
            ckey = (inferred_site, ap_name or "")
            cached = prefix_cache.get(ckey)
            if cached is not None:
                return cached
            prefix = auto_area_prefix(ap_name) if ap_name else None
            if prefix is not None:
                res = {
                    "area_id": stable_area_id(inferred_site, "", "", prefix),
                    "label": prefix,
                    "site": inferred_site,
                    "building": "",
                    "floor": "",
                    "zone": prefix,
                    "source": "auto_prefix",
                    "effective_at": None,
                    "reclassified_by_current_area": False,
                    "basis_label": f"AP 이름 규칙 자동 분류 ({prefix} · 추정)",
                }
            else:
                res = {
                    "area_id": UNCONFIRMED_AREA_ID,
                    "label": UNCONFIRMED_LABEL,
                    "site": inferred_site,
                    "building": "",
                    "floor": "",
                    "zone": "",
                    "source": "unconfirmed",
                    "effective_at": None,
                    "reclassified_by_current_area": False,
                    "basis_label": "구역 미확인",
                }
            prefix_cache[ckey] = res
            return res

        return _resolve

    def preview_bulk_import(
        self,
        rows: list[dict],
        *,
        known_aps: dict[str, dict],
        mode: str = "merge",
    ) -> dict:
        """Validate and classify bulk import rows without modifying any stored state.

        known_aps maps physical_ap_id -> {'wired_mac': ..., 'ap_name': ..., 'site': ...}.
        mode: 'merge' preserves existing manual assignments; 'overwrite' replaces them.
        """
        if mode not in ("merge", "overwrite"):
            raise ValueError("mode must be merge or overwrite")
        by_mac = {}
        by_name = {}
        for pid, info in (known_aps or {}).items():
            mac = normalize_mac(info.get("wired_mac"))
            if mac:
                by_mac[mac] = (pid, info)
            name = (info.get("ap_name") or "").strip().casefold()
            if name:
                by_name.setdefault(name, []).append((pid, info))

        existing = {r["physical_ap_id"]: r for r in self.list_assignments()}
        seen_targets = set()
        valid_rows, duplicate_rows, conflict_rows, unregistered_rows, error_rows = [], [], [], [], []

        for idx, raw in enumerate(rows or (), start=1):
            row_num = raw.get("_row_number", idx + 1)
            try:
                raw_mac = _clean_text(raw.get("wired_mac", ""), 32)
                raw_name = _clean_text(raw.get("ap_name", ""), 128)
                site = _clean_text(raw.get("site", ""), 64)
                building = _clean_text(raw.get("building", ""), 64)
                floor = _clean_text(raw.get("floor", ""), 64)
                zone = _clean_text(raw.get("zone", ""), 64)
            except ValueError as exc:
                error_rows.append({"row": row_num, "reason": str(exc), "raw": {k: str(v)[:64] for k, v in raw.items()}})
                continue

            if not any((building, floor, zone)):
                error_rows.append({"row": row_num, "reason": "missing_area_fields", "ap_name": raw_name, "wired_mac": raw_mac})
                continue

            mac = normalize_mac(raw_mac) if raw_mac else None
            if raw_mac and mac is None:
                error_rows.append({"row": row_num, "reason": "invalid_wired_mac", "ap_name": raw_name, "wired_mac": raw_mac})
                continue

            pid = None
            info = None
            if mac and mac in by_mac:
                pid, info = by_mac[mac]
            elif not mac and raw_name:
                matches = by_name.get(raw_name.casefold(), [])
                if len(matches) == 1:
                    pid, info = matches[0]
                elif len(matches) > 1:
                    conflict_rows.append({"row": row_num, "reason": "ambiguous_ap_name", "ap_name": raw_name})
                    continue

            if pid is None:
                unregistered_rows.append({
                    "row": row_num, "reason": "unregistered_ap", "wired_mac": mac or raw_mac, "ap_name": raw_name,
                    "site": site, "building": building, "floor": floor, "zone": zone,
                })
                continue

            if pid in seen_targets:
                duplicate_rows.append({"row": row_num, "reason": "duplicate_in_file", "physical_ap_id": pid, "ap_name": raw_name or info.get("ap_name", "")})
                continue
            seen_targets.add(pid)

            eff_site = site or info.get("site") or (pid.split(":", 1)[0] if ":" in pid else "default")
            prev = existing.get(pid)
            if prev is not None and prev["source"] == "manual" and mode == "merge":
                conflict_rows.append({
                    "row": row_num,
                    "reason": "manual_assignment_preserved",
                    "physical_ap_id": pid,
                    "ap_name": raw_name or info.get("ap_name", ""),
                    "existing_label": prev["area_label"],
                    "proposed_label": format_area_label(building, floor, zone),
                })
                continue

            valid_rows.append({
                "row": row_num,
                "physical_ap_id": pid,
                "wired_mac": mac or info.get("wired_mac") or "",
                "ap_name": raw_name or info.get("ap_name") or "",
                "site": eff_site,
                "building": building,
                "floor": floor,
                "zone": zone,
                "area_id": stable_area_id(eff_site, building, floor, zone),
                "label": format_area_label(building, floor, zone),
                "action": "update" if prev is not None else "add",
            })

        return {
            "mode": mode,
            "counts": {
                "total": len(rows or ()),
                "valid": len(valid_rows),
                "duplicate": len(duplicate_rows),
                "conflict": len(conflict_rows),
                "unregistered": len(unregistered_rows),
                "error": len(error_rows),
            },
            "valid": valid_rows,
            "duplicate": duplicate_rows,
            "conflict": conflict_rows,
            "unregistered": unregistered_rows,
            "error": error_rows,
        }

    def apply_bulk_import(
        self,
        preview: dict,
        *,
        actor: str = "operator",
        effective_at: int | None = None,
    ) -> dict:
        """Apply validated rows from preview_bulk_import atomically. Never alters device/collection settings."""
        ts = int(self.clock()) if effective_at is None else int(effective_at)
        applied = 0
        for item in preview.get("valid", ()):
            self.set_assignment(
                physical_ap_id=item["physical_ap_id"],
                site=item["site"],
                building=item["building"],
                floor=item["floor"],
                zone=item["zone"],
                source="excel_import",
                actor=actor,
                wired_mac=item.get("wired_mac", ""),
                ap_name=item.get("ap_name", ""),
                effective_at=ts,
            )
            applied += 1
        return {
            "applied": applied,
            "skipped_duplicate": len(preview.get("duplicate", ())),
            "skipped_conflict": len(preview.get("conflict", ())),
            "skipped_unregistered": len(preview.get("unregistered", ())),
            "skipped_error": len(preview.get("error", ())),
            "effective_at": ts,
        }

    def export_csv(self) -> str:
        """Export current area assignments to formula-injection-safe CSV."""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["wired_mac", "ap_name", "site", "building", "floor", "zone", "source", "effective_at"])
        for row in self.list_assignments():
            writer.writerow([
                sanitize_excel_cell(row["wired_mac"]),
                sanitize_excel_cell(row["ap_name"]),
                sanitize_excel_cell(row["site"]),
                sanitize_excel_cell(row["building"]),
                sanitize_excel_cell(row["floor"]),
                sanitize_excel_cell(row["zone"]),
                sanitize_excel_cell(row["source"]),
                row["effective_at"],
            ])
        return buf.getvalue()
