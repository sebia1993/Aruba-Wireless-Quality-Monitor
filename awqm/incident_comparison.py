"""UI-018 Incident Before/After RF Comparison Engine + Pure-Stdlib XLSX/HTML Exports.

Implements Plan §15D (UI-018) with strict mathematical & operational guarantees:
- Reference time T priority: actual_report > first_valid_anomaly > auto_candidate > manual KST
  (never claims report time is outage start).
- Comparison widths W in {300, 600, 1800} (5m, 10m default, 30m):
  before = [T-W, T), after = [T, T+W) (sample at exact T belongs ONCE to after).
- Nearest actual sample to T provided separately from interval averages.
- Same physical AP/Radio/band or common APs in a zone with equal AP weights.
- Uses raw samples when retained; when raw expired and only 5m rollups remain and
  T % 300 != 0, NEVER interpolates — returns snap_5m_required with floor/ceil 5m choices.
  NEVER slices 1-hour aggregates into 5m/10m/30m numbers.
- Applies FIX-01: NF delta uses grading NF (dB) while exposing raw NF mean (dBm) and
  simultaneous-0% excluded counts.
- Enforces min_valid_pct (80%) and detects <4 scheduled samples (e.g. 120s off-hours with W=5m)
  with 10m/30m expansion guidance while preserving actual observed values (never 0-substituting).
- Pure-stdlib XLSX and HTML exports with exact UI parity, formula-injection safety, and 0 SSH.
"""
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from io import BytesIO
from math import isfinite
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from .collection_policy import (
    CollectionPolicy,
    DEFAULT_POLICY,
    active_base_interval,
    kst_day_start,
)
from .rf_quality_policy import (
    DEFAULT_RF_POLICY,
    RFQualityPolicy,
    classify_sample,
)

KST = timezone(timedelta(hours=9))
VALID_WIDTHS = (300, 600, 1800)
DEFAULT_WIDTH = 600
VALID_BANDS = frozenset(("2.4GHz", "5GHz", "6GHz"))
MIN_SCHEDULED_SAMPLES = 4

T_SOURCE_LABELS = {
    "actual_report": "실제 신고 시각",
    "first_valid_anomaly": "최초 유효 이상 관측",
    "auto_candidate": "자동 후보 시각",
    "manual": "운영자 직접 지정",
}

SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOCREL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKGREL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def format_kst(ts: int | None) -> str:
    if ts is None or not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return "미확인"
    return datetime.fromtimestamp(int(ts), KST).strftime("%Y-%m-%d %H:%M:%S KST")


def _clean_num(val, digits: int = 2):
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)) or not isfinite(val):
        return None
    r = round(float(val), digits)
    return int(r) if r.is_integer() else r


def _fmt_value(val, unit: str) -> str:
    cleaned = _clean_num(val)
    if cleaned is None:
        return "미측정"
    if unit in ("%", "대"):
        return f"{cleaned}{unit}"
    return f"{cleaned} {unit}"


def _fmt_delta(val, delta_unit: str) -> str:
    cleaned = _clean_num(val)
    if cleaned is None:
        return "—"
    sign = "+" if cleaned > 0 else ""
    if delta_unit in ("%p", "대"):
        return f"{sign}{cleaned}{delta_unit}"
    return f"{sign}{cleaned} {delta_unit}"


def _safe_text(val: str) -> str:
    text = "".join(
        ch if ord(ch) in (9, 10, 13) or 32 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD
        or 0x10000 <= ord(ch) <= 0x10FFFF else "\ufffd"
        for ch in str(val)
    )
    if text.lstrip().startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def resolve_reference_time(
    *,
    actual_report_at: int | None = None,
    first_valid_anomaly_at: int | None = None,
    auto_candidate_at: int | None = None,
    manual_kst_at: int | None = None,
    preferred_source: str | None = None,
) -> dict:
    """Resolve comparison anchor T following §15D.1 priority order."""
    ordered = (
        ("actual_report", actual_report_at),
        ("first_valid_anomaly", first_valid_anomaly_at),
        ("auto_candidate", auto_candidate_at),
        ("manual", manual_kst_at),
    )
    candidates = []
    by_source = {}
    for src, ts in ordered:
        if isinstance(ts, int) and not isinstance(ts, bool) and ts > 0:
            item = {
                "source": src,
                "source_label": T_SOURCE_LABELS[src],
                "t_utc": ts,
                "t_kst": format_kst(ts),
            }
            candidates.append(item)
            by_source[src] = item

    chosen = None
    if preferred_source and preferred_source in by_source:
        chosen = by_source[preferred_source]
    elif candidates:
        chosen = candidates[0]

    if chosen is None:
        return {
            "t_utc": None,
            "t_kst": None,
            "source": "required",
            "source_label": "기준 시각 입력 필요",
            "candidates": [],
            "requires_manual_input": True,
            "disclaimer": "기록된 기준 시각이 없어 운영자 직접 지정이 필요합니다.",
        }

    disclaimer = (
        "신고 시각을 실제 장애 시작 시각으로 단정하지 않습니다."
        if chosen["source"] == "actual_report"
        else "기준 시각은 선택한 기록 출처 기준이며 변화량만으로 원인을 확정하지 않습니다."
    )
    return {
        **chosen,
        "candidates": candidates,
        "requires_manual_input": False,
        "disclaimer": disclaimer,
    }


def expected_opportunities_for_window(
    start_utc: int,
    end_utc: int,
    collection_policy: CollectionPolicy = DEFAULT_POLICY,
    *,
    interval_override: int | None = None,
    now: int | None = None,
) -> dict:
    """Count scheduled collection opportunities across [start_utc, end_utc) respecting KST transitions."""
    start = int(start_utc)
    end = int(end_utc)
    if end <= start:
        return {"total": 0, "elapsed": 0, "intervals_seen": [], "cadence_changed": False}
    limit = end if now is None else min(end, int(now))
    total = 0
    elapsed = 0
    intervals = []
    cur = start
    while cur < end:
        step = int(interval_override) if interval_override and interval_override > 0 else int(
            active_base_interval(cur, collection_policy)
        )
        step = max(10, step)
        if not intervals or intervals[-1] != step:
            intervals.append(step)
        total += 1
        if cur < limit:
            elapsed += 1
        cur += step
    return {
        "total": total,
        "elapsed": elapsed,
        "intervals_seen": intervals,
        "cadence_changed": len(set(intervals)) > 1,
    }


def _empty_bucket() -> dict:
    return {
        "util_sum": 0.0, "util_count": 0, "util_max": None,
        "interf_sum": 0.0, "interf_count": 0, "interf_max": None,
        "clients_sum": 0.0, "clients_count": 0, "clients_max": None,
        "grade_nf_sum": 0.0, "grade_nf_count": 0, "grade_nf_max": None,
        "raw_nf_sum": 0.0, "raw_nf_count": 0, "raw_nf_max": None,
        "zero_zero_nf_excluded": 0,
        "maintenance_excluded": 0,
        "sample_count": 0,
    }


def _merge_raw_sample(bucket: dict, row: dict, policy: RFQualityPolicy) -> dict:
    """Accumulate one raw radio sample into bucket with FIX-01 NF separation."""
    if row.get("planned_maintenance"):
        bucket["maintenance_excluded"] += 1
        return {"excluded_maintenance": True, "zero_zero_excluded": False}
    cls = classify_sample(row.get("utilization"), row.get("interference"), row.get("noise"), policy=policy)
    bucket["sample_count"] += 1
    u = cls["util"]
    i = cls["interf"]
    raw_nf = cls["raw_nf"]
    grade_nf = cls["grade_nf"]
    if u is not None:
        bucket["util_sum"] += u
        bucket["util_count"] += 1
        bucket["util_max"] = u if bucket["util_max"] is None else max(bucket["util_max"], u)
    if i is not None:
        bucket["interf_sum"] += i
        bucket["interf_count"] += 1
        bucket["interf_max"] = i if bucket["interf_max"] is None else max(bucket["interf_max"], i)
    if raw_nf is not None:
        bucket["raw_nf_sum"] += raw_nf
        bucket["raw_nf_count"] += 1
        bucket["raw_nf_max"] = raw_nf if bucket["raw_nf_max"] is None else max(bucket["raw_nf_max"], raw_nf)
    if grade_nf is not None:
        bucket["grade_nf_sum"] += grade_nf
        bucket["grade_nf_count"] += 1
        bucket["grade_nf_max"] = grade_nf if bucket["grade_nf_max"] is None else max(bucket["grade_nf_max"], grade_nf)
    if cls["simultaneous_zero_nf_excluded"]:
        bucket["zero_zero_nf_excluded"] += 1
    cli = row.get("clients")
    if isinstance(cli, (int, float)) and not isinstance(cli, bool) and isfinite(cli) and cli >= 0:
        cval = int(cli)
        bucket["clients_sum"] += cval
        bucket["clients_count"] += 1
        bucket["clients_max"] = cval if bucket["clients_max"] is None else max(bucket["clients_max"], cval)
    return {"excluded_maintenance": False, "zero_zero_excluded": cls["simultaneous_zero_nf_excluded"]}


def _merge_5m_row(bucket: dict, row: dict):
    """Accumulate one pre-aggregated 5m bucket from HourlyRFStore.rf_5m_v2."""
    bucket["util_sum"] += float(row.get("util_sum") or 0.0)
    bucket["util_count"] += int(row.get("util_count") or 0)
    if row.get("util_max") is not None:
        bucket["util_max"] = float(row["util_max"]) if bucket["util_max"] is None else max(bucket["util_max"], float(row["util_max"]))
    bucket["interf_sum"] += float(row.get("interf_sum") or 0.0)
    bucket["interf_count"] += int(row.get("interf_count") or 0)
    if row.get("interf_max") is not None:
        bucket["interf_max"] = float(row["interf_max"]) if bucket["interf_max"] is None else max(bucket["interf_max"], float(row["interf_max"]))
    bucket["raw_nf_sum"] += float(row.get("raw_nf_sum") or 0.0)
    bucket["raw_nf_count"] += int(row.get("raw_nf_count") or 0)
    if row.get("raw_nf_max") is not None:
        bucket["raw_nf_max"] = float(row["raw_nf_max"]) if bucket["raw_nf_max"] is None else max(bucket["raw_nf_max"], float(row["raw_nf_max"]))
    bucket["grade_nf_sum"] += float(row.get("grade_nf_sum") or 0.0)
    bucket["grade_nf_count"] += int(row.get("grade_nf_count") or 0)
    if row.get("grade_nf_max") is not None:
        bucket["grade_nf_max"] = float(row["grade_nf_max"]) if bucket["grade_nf_max"] is None else max(bucket["grade_nf_max"], float(row["grade_nf_max"]))
    bucket["zero_zero_nf_excluded"] += int(row.get("zero_zero_nf_excluded") or 0)
    bucket["clients_sum"] += float(row.get("clients_sum") or 0.0)
    bucket["clients_count"] += int(row.get("clients_count") or 0)
    if row.get("clients_max") is not None:
        cmax = int(row["clients_max"])
        bucket["clients_max"] = cmax if bucket["clients_max"] is None else max(bucket["clients_max"], cmax)
    bucket["maintenance_excluded"] += int(row.get("maintenance_excluded_opportunities") or 0)
    bucket["sample_count"] += max(int(row.get("util_count") or 0), int(row.get("raw_nf_count") or 0), int(row.get("clients_count") or 0))


def _bucket_means(bucket: dict) -> dict:
    return {
        "utilization": bucket["util_sum"] / bucket["util_count"] if bucket["util_count"] > 0 else None,
        "utilization_max": bucket["util_max"],
        "utilization_count": bucket["util_count"],
        "interference": bucket["interf_sum"] / bucket["interf_count"] if bucket["interf_count"] > 0 else None,
        "interference_max": bucket["interf_max"],
        "interference_count": bucket["interf_count"],
        "clients": bucket["clients_sum"] / bucket["clients_count"] if bucket["clients_count"] > 0 else None,
        "clients_max": bucket["clients_max"],
        "clients_count": bucket["clients_count"],
        "noise": bucket["grade_nf_sum"] / bucket["grade_nf_count"] if bucket["grade_nf_count"] > 0 else None,
        "noise_max": bucket["grade_nf_max"],
        "noise_count": bucket["grade_nf_count"],
        "raw_noise": bucket["raw_nf_sum"] / bucket["raw_nf_count"] if bucket["raw_nf_count"] > 0 else None,
        "raw_noise_max": bucket["raw_nf_max"],
        "raw_noise_count": bucket["raw_nf_count"],
        "zero_zero_nf_excluded": bucket["zero_zero_nf_excluded"],
        "maintenance_excluded": bucket["maintenance_excluded"],
    }


def _equal_ap_average(per_ap_buckets: dict[str, dict], ap_ids: set[str], expected_per_ap: int, min_valid_pct: float) -> dict:
    """Compute equal-weight zone summary across common APs (each AP weighted equally)."""
    metric_specs = (
        ("utilization", "utilization_max", "utilization_count"),
        ("interference", "interference_max", "interference_count"),
        ("clients", "clients_max", "clients_count"),
        ("noise", "noise_max", "noise_count"),
        ("raw_noise", "raw_noise_max", "raw_noise_count"),
    )
    out = {
        "ap_count": len(ap_ids),
        "zero_zero_nf_excluded": 0,
        "maintenance_excluded": 0,
    }
    ap_means = {}
    for pid in sorted(ap_ids):
        b = per_ap_buckets.get(pid)
        if b is None:
            continue
        m = _bucket_means(b)
        ap_means[pid] = m
        out["zero_zero_nf_excluded"] += m["zero_zero_nf_excluded"]
        out["maintenance_excluded"] += m["maintenance_excluded"]

    for mean_k, max_k, cnt_k in metric_specs:
        vals = []
        maxes = []
        valid_aps = 0
        total_samples = 0
        for pid, m in ap_means.items():
            total_samples += m[cnt_k]
            if m[mean_k] is not None:
                vals.append(m[mean_k])
                if m[max_k] is not None:
                    maxes.append(m[max_k])
                eff_exp = max(0, expected_per_ap - m["maintenance_excluded"])
                if eff_exp > 0 and (m[cnt_k] / eff_exp) * 100.0 >= min_valid_pct:
                    valid_aps += 1
        out[mean_k] = (sum(vals) / len(vals)) if vals else None
        out[max_k] = max(maxes) if maxes else None
        out[cnt_k] = total_samples
        out[mean_k + "_valid_aps"] = valid_aps
    return out


def _deduplicate_raw(samples: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for row in samples:
        if not isinstance(row, dict):
            continue
        obs = row.get("observed_at")
        if type(obs) is not int or obs < 0:
            continue
        phys = str(row.get("physical_ap_id") or row.get("ap_id") or "").strip()
        rid = str(row.get("radio_id") or "").strip()
        band = str(row.get("band") or "").strip()
        site = str(row.get("site") or (phys.split(":", 1)[0] if ":" in phys else "default"))
        sched = row.get("schedule_id") or str(obs)
        key = (site, phys, rid, band, str(sched))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _evaluate_metric(
    *,
    key: str,
    label: str,
    unit: str,
    delta_unit: str,
    before_mean,
    before_max,
    before_count: int,
    before_expected: int,
    after_mean,
    after_max,
    after_count: int,
    after_expected: int,
    after_in_progress: bool,
    width_seconds: int,
    min_valid_pct: float,
    raw_expired_no_data: bool = False,
    extra: dict | None = None,
) -> dict:
    b_pct = round((before_count / before_expected) * 100.0, 2) if before_expected > 0 else None
    a_pct = round((after_count / after_expected) * 100.0, 2) if after_expected > 0 else None

    status = "comparable"
    comparable = True
    reason = ""
    guidance = ""
    suggest_expand = []

    if raw_expired_no_data:
        status = "expired"
        comparable = False
        reason = "보관 기한 경과"
    elif before_expected < MIN_SCHEDULED_SAMPLES or (not after_in_progress and after_expected < MIN_SCHEDULED_SAMPLES):
        status = "insufficient_samples"
        comparable = False
        low_side_exp = before_expected if before_expected < MIN_SCHEDULED_SAMPLES else after_expected
        low_side_cnt = before_count if before_expected < MIN_SCHEDULED_SAMPLES else after_count
        reason = f"표본 수 부족(예정 {low_side_exp}건 · 유효 {low_side_cnt}건)"
        guidance = "10분 또는 30분 구간으로 확장하여 비교하세요. 관측된 실측값은 참고용으로 유지됩니다."
        suggest_expand = [w for w in VALID_WIDTHS if w > width_seconds]
    elif before_mean is None or after_mean is None:
        status = "in_progress" if after_in_progress else "not_comparable"
        comparable = False
        reason = "이후 구간 수집 진행 중" if after_in_progress else "유효 표본 없음"
    elif b_pct is None or b_pct < min_valid_pct:
        status = "not_comparable"
        comparable = False
        reason = f"이전 구간 최소 유효율 미충족 ({b_pct if b_pct is not None else 0}% < {min_valid_pct}%)"
    elif after_in_progress:
        status = "in_progress"
        comparable = False
        reason = "이후 구간 진행 중(잠정)"
    elif a_pct is None or a_pct < min_valid_pct:
        status = "not_comparable"
        comparable = False
        reason = f"이후 구간 최소 유효율 미충족 ({a_pct if a_pct is not None else 0}% < {min_valid_pct}%)"

    delta = None
    provisional_delta = None
    if before_mean is not None and after_mean is not None:
        diff = _clean_num(after_mean - before_mean)
        if comparable:
            delta = diff
        elif status == "in_progress":
            provisional_delta = diff

    result = {
        "key": key,
        "label": label,
        "unit": unit,
        "delta_unit": delta_unit,
        "status": status,
        "comparable": comparable,
        "reason": reason,
        "guidance": guidance,
        "suggest_expand_widths": suggest_expand,
        "before": {
            "mean": _clean_num(before_mean),
            "mean_text": _fmt_value(before_mean, unit),
            "max": _clean_num(before_max),
            "max_text": _fmt_value(before_max, unit),
            "valid_count": before_count,
            "expected_count": before_expected,
            "valid_pct": b_pct,
        },
        "after": {
            "mean": _clean_num(after_mean),
            "mean_text": _fmt_value(after_mean, unit),
            "max": _clean_num(after_max),
            "max_text": _fmt_value(after_max, unit),
            "valid_count": after_count,
            "expected_count": after_expected,
            "valid_pct": a_pct,
            "in_progress": after_in_progress,
        },
        "delta": delta,
        "delta_text": _fmt_delta(delta, delta_unit) if comparable else ("진행 중 " + _fmt_delta(provisional_delta, delta_unit) if provisional_delta is not None else "비교 불가"),
        "provisional_delta": provisional_delta,
    }
    if extra:
        result.update(extra)
    return result


def compare_incident_windows(
    *,
    scope: str,
    band: str,
    width_seconds: int = DEFAULT_WIDTH,
    t_utc: int | None = None,
    actual_report_at: int | None = None,
    first_valid_anomaly_at: int | None = None,
    auto_candidate_at: int | None = None,
    manual_kst_at: int | None = None,
    preferred_t_source: str | None = None,
    physical_ap_id: str | None = None,
    radio_id: str | None = None,
    area_id: str | None = None,
    area_label: str = "",
    target_label: str = "",
    raw_samples: list[dict] | None = None,
    rollup_5m_rows: list[dict] | None = None,
    hourly_rf_store=None,
    history_windows=None,
    area_resolver=None,
    target_ap_ids: set[str] | list[str] | None = None,
    policy: RFQualityPolicy = DEFAULT_RF_POLICY,
    collection_policy: CollectionPolicy = DEFAULT_POLICY,
    interval_override: int | None = None,
    now: int | None = None,
) -> dict:
    """Compute UI-018 Before/After RF comparison for an AP/Radio or Zone."""
    if scope not in ("ap", "radio", "zone"):
        raise ValueError("scope must be 'ap', 'radio', or 'zone'")
    if band not in VALID_BANDS:
        raise ValueError("comparison requires a single explicit band (2.4GHz, 5GHz, or 6GHz)")
    if width_seconds not in VALID_WIDTHS:
        raise ValueError(f"width_seconds must be one of {VALID_WIDTHS}")

    t_info = resolve_reference_time(
        actual_report_at=actual_report_at,
        first_valid_anomaly_at=first_valid_anomaly_at,
        auto_candidate_at=auto_candidate_at,
        manual_kst_at=manual_kst_at if manual_kst_at is not None else t_utc,
        preferred_source=preferred_t_source,
    )
    if t_info["t_utc"] is None:
        return {
            "status": "reference_time_required",
            "scope": scope,
            "band": band,
            "width_seconds": width_seconds,
            "reference": t_info,
            "policy_version": policy.policy_version,
            "metrics": {},
            "note": "기준 시각을 한국 시간으로 입력하거나 사건 기록 시각을 선택하세요.",
        }

    anchor = int(t_info["t_utc"])
    now_ts = int(now) if now is not None else int(datetime.now(timezone.utc).timestamp())
    before_start = anchor - width_seconds
    before_end = anchor
    after_start = anchor
    after_end = anchor + width_seconds
    after_in_progress = now_ts < after_end

    # Filter & deduplicate raw samples in [before_start, after_end)
    dedup_raw = _deduplicate_raw(raw_samples or [])
    matched_raw = []
    reclassified_by_current_area = False
    band_mismatch_count = 0

    for row in dedup_raw:
        obs = row["observed_at"]
        if not (before_start <= obs < after_end):
            continue
        r_band = row.get("band")
        if r_band != band:
            band_mismatch_count += 1
            continue
        r_ap = str(row.get("physical_ap_id") or row.get("ap_id") or "").strip()
        r_radio = str(row.get("radio_id") or "").strip()
        if scope in ("ap", "radio"):
            if physical_ap_id and r_ap != physical_ap_id:
                continue
            if scope == "radio" and radio_id and r_radio != radio_id:
                continue
        elif scope == "zone":
            resolved_aid = row.get("area_id") or "unconfirmed"
            if callable(area_resolver):
                res = area_resolver(r_ap, row.get("ap_name", ""), anchor)
                if res is not None:
                    resolved_aid = res["area_id"]
                    if res.get("reclassified_by_current_area"):
                        reclassified_by_current_area = True
            target_area = area_id or "unconfirmed"
            if resolved_aid != target_area:
                continue
        matched_raw.append(row)

    # Check if raw samples are absent and 5m rollup fallback should be used.
    data_source = "raw"
    rollups_5m = list(rollup_5m_rows or [])
    if not matched_raw and not rollups_5m and hourly_rf_store is not None:
        # Query wider aligned range so we know whether 5m rollups exist around [before_start, after_end)
        q_start = (before_start // 300) * 300
        q_end = ((after_end + 299) // 300) * 300
        rollups_5m = hourly_rf_store.query_5m_window(
            start_utc=q_start,
            **({"history_windows": history_windows} if history_windows is not None else {}),
            end_utc=q_end,
            band=band,
            physical_ap_id=physical_ap_id if scope in ("ap", "radio") else None,
            area_id=(area_id if (scope == "zone" and area_id and area_id != "unconfirmed") else None),
        )
        if scope == "radio" and radio_id:
            rollups_5m = [r for r in rollups_5m if r.get("radio_id") == radio_id]
        if scope == "zone" and (not area_id or area_id == "unconfirmed"):
            rollups_5m = [r for r in rollups_5m if not r.get("area_id") or r.get("area_id") == "unconfirmed"]

    if not matched_raw and rollups_5m:
        if anchor % 300 != 0:
            t_floor = (anchor // 300) * 300
            t_ceil = t_floor + 300
            return {
                "status": "snap_5m_required",
                "reason": "원시 표본 만료(5분 경계 정렬 필요)",
                "scope": scope,
                "band": band,
                "target_label": target_label or area_label or physical_ap_id or area_id or "",
                "width_seconds": width_seconds,
                "reference": t_info,
                "before_window": {"start_utc": before_start, "end_utc": before_end, "start_kst": format_kst(before_start), "end_kst": format_kst(before_end)},
                "after_window": {"start_utc": after_start, "end_utc": after_end, "start_kst": format_kst(after_start), "end_kst": format_kst(after_end), "in_progress": after_in_progress},
                "snap_options": [
                    {"t_utc": t_floor, "t_kst": format_kst(t_floor), "direction": "floor"},
                    {"t_utc": t_ceil, "t_kst": format_kst(t_ceil), "direction": "ceil"},
                ],
                "policy_version": policy.policy_version,
                "data_source": "rollup_5m",
                "metrics": {},
                "note": "임의 보간을 수행하지 않습니다. 가장 가까운 5분 경계로 정렬해 재조회하세요.",
            }
        data_source = "rollup_5m"

    # Expected opportunities for before & after windows
    before_sched = expected_opportunities_for_window(
        before_start, before_end, collection_policy, interval_override=interval_override, now=now_ts
    )
    after_sched = expected_opportunities_for_window(
        after_start, after_end, collection_policy, interval_override=interval_override, now=now_ts
    )

    # Detect context transitions (cadence, owner, policy, midnight KST)
    owners_before, owners_after = set(), set()
    policies_seen = set()
    nearest_sample = None
    nearest_key = None

    before_by_ap: dict[str, dict] = {}
    after_by_ap: dict[str, dict] = {}

    if data_source == "raw":
        for row in matched_raw:
            obs = row["observed_at"]
            ap_id = str(row.get("physical_ap_id") or row.get("ap_id") or "")
            owner = str(row.get("owner_wlc_id") or row.get("controller") or "")
            pver = str(row.get("policy_version") or "")
            if pver:
                policies_seen.add(pver)
            # Nearest actual sample to T (tie prefers >= T)
            cand_key = (abs(obs - anchor), 0 if obs >= anchor else 1)
            if nearest_key is None or cand_key < nearest_key:
                nearest_key = cand_key
                cls_n = classify_sample(row.get("utilization"), row.get("interference"), row.get("noise"), policy=policy)
                nearest_sample = {
                    "observed_at": obs,
                    "observed_kst": format_kst(obs),
                    "offset_seconds": obs - anchor,
                    "physical_ap_id": ap_id,
                    "ap_name": str(row.get("ap_name") or ap_id),
                    "owner_wlc_id": owner,
                    "utilization": _clean_num(cls_n["util"]),
                    "interference": _clean_num(cls_n["interf"]),
                    "noise": _clean_num(cls_n["raw_nf"]),
                    "grading_noise": _clean_num(cls_n["grade_nf"]),
                    "clients": int(row["clients"]) if isinstance(row.get("clients"), (int, float)) and not isinstance(row.get("clients"), bool) and row["clients"] >= 0 else None,
                    "zero_zero_excluded": cls_n["simultaneous_zero_nf_excluded"],
                    "note": "기준 시각과 가장 가까운 측정값 (구간 평균과 구분)",
                }
            if before_start <= obs < before_end:
                if owner:
                    owners_before.add(owner)
                b = before_by_ap.setdefault(ap_id, _empty_bucket())
                _merge_raw_sample(b, row, policy)
            elif after_start <= obs < after_end:
                if owner:
                    owners_after.add(owner)
                b = after_by_ap.setdefault(ap_id, _empty_bucket())
                _merge_raw_sample(b, row, policy)
    else:
        for row in rollups_5m:
            bstart = int(row["bucket_start"])
            ap_id = str(row.get("physical_ap_id") or "")
            owner = str(row.get("owner_wlc_id") or "")
            pver = str(row.get("policy_version") or "")
            if pver:
                policies_seen.add(pver)
            if before_start <= bstart < before_end:
                if owner:
                    owners_before.add(owner)
                b = before_by_ap.setdefault(ap_id, _empty_bucket())
                _merge_5m_row(b, row)
            elif after_start <= bstart < after_end:
                if owner:
                    owners_after.add(owner)
                b = after_by_ap.setdefault(ap_id, _empty_bucket())
                _merge_5m_row(b, row)

    transitions = []
    if (
        before_sched["cadence_changed"]
        or after_sched["cadence_changed"]
        or (before_sched["intervals_seen"] and after_sched["intervals_seen"]
            and set(before_sched["intervals_seen"]) != set(after_sched["intervals_seen"]))
    ):
        transitions.append({
            "kind": "cadence_change",
            "label": "수집 주기 전환 구간 포함",
            "before_intervals": before_sched["intervals_seen"],
            "after_intervals": after_sched["intervals_seen"],
        })
    if owners_before and owners_after and owners_before != owners_after:
        transitions.append({
            "kind": "owner_change",
            "label": "소유 WLC 변경 관측",
            "before_owners": sorted(owners_before),
            "after_owners": sorted(owners_after),
        })
    if len(policies_seen) > 1:
        transitions.append({
            "kind": "policy_change",
            "label": "품질 정책 버전 변경 구간 포함",
            "versions": sorted(policies_seen),
        })
    if kst_day_start(before_start) != kst_day_start(after_end - 1):
        transitions.append({
            "kind": "midnight_kst",
            "label": "KST 자정 경계 포함",
        })

    # Compute window aggregates and evaluate metrics
    ap_counts = None
    overall_status = "ok"
    no_data = not before_by_ap and not after_by_ap

    if scope == "zone":
        before_aps = set(before_by_ap.keys())
        after_aps = set(after_by_ap.keys())
        common_aps = before_aps & after_aps
        added_aps = after_aps - before_aps
        departed_aps = before_aps - after_aps
        all_targets = set(target_ap_ids) if target_ap_ids else (before_aps | after_aps)
        ungraded_aps = all_targets - common_aps
        ap_counts = {
            "total_target": len(all_targets),
            "common": len(common_aps),
            "added": len(added_aps),
            "departed": len(departed_aps),
            "ungraded": len(ungraded_aps),
            "unconfirmed_area": (area_id in (None, "", "unconfirmed")),
            "reclassified_by_current_area": reclassified_by_current_area,
        }
        if not common_aps:
            overall_status = "no_common_targets" if not no_data else "expired"
            metrics = {}
            for key, label, unit, dunit in (
                ("utilization", "채널 사용률", "%", "%p"),
                ("interference", "간섭률", "%", "%p"),
                ("clients", "연결 단말 수 (관측된 접속 수)", "대", "대"),
                ("noise", "NF (등급용)", "dBm", "dB"),
            ):
                metrics[key] = _evaluate_metric(
                    key=key, label=label, unit=unit, delta_unit=dunit,
                    before_mean=None, before_max=None, before_count=0, before_expected=before_sched["total"],
                    after_mean=None, after_max=None, after_count=0, after_expected=after_sched["elapsed"] if after_in_progress else after_sched["total"],
                    after_in_progress=after_in_progress, width_seconds=width_seconds,
                    min_valid_pct=policy.ap_min_valid_pct, raw_expired_no_data=no_data,
                )
        else:
            b_zone = _equal_ap_average(before_by_ap, common_aps, before_sched["total"], policy.ap_min_valid_pct)
            a_exp_per_ap = after_sched["elapsed"] if after_in_progress else after_sched["total"]
            a_zone = _equal_ap_average(after_by_ap, common_aps, a_exp_per_ap, policy.ap_min_valid_pct)
            # For zone validity, check both per-AP scheduled opportunities and common AP coverage.
            b_exp_total = max(0, len(common_aps) * before_sched["total"] - b_zone["maintenance_excluded"])
            a_exp_total = max(0, len(common_aps) * a_exp_per_ap - a_zone["maintenance_excluded"])
            # For <4 scheduled samples check, use per-AP scheduled opportunities!
            b_eff_exp = before_sched["total"] if before_sched["total"] < MIN_SCHEDULED_SAMPLES else b_exp_total
            a_eff_exp = a_exp_per_ap if (not after_in_progress and a_exp_per_ap < MIN_SCHEDULED_SAMPLES) else a_exp_total
            metrics = {
                "utilization": _evaluate_metric(
                    key="utilization", label="채널 사용률", unit="%", delta_unit="%p",
                    before_mean=b_zone["utilization"], before_max=b_zone["utilization_max"],
                    before_count=b_zone["utilization_count"], before_expected=b_eff_exp,
                    after_mean=a_zone["utilization"], after_max=a_zone["utilization_max"],
                    after_count=a_zone["utilization_count"], after_expected=a_eff_exp,
                    after_in_progress=after_in_progress, width_seconds=width_seconds, min_valid_pct=policy.ap_min_valid_pct,
                ),
                "interference": _evaluate_metric(
                    key="interference", label="간섭률", unit="%", delta_unit="%p",
                    before_mean=b_zone["interference"], before_max=b_zone["interference_max"],
                    before_count=b_zone["interference_count"], before_expected=b_eff_exp,
                    after_mean=a_zone["interference"], after_max=a_zone["interference_max"],
                    after_count=a_zone["interference_count"], after_expected=a_eff_exp,
                    after_in_progress=after_in_progress, width_seconds=width_seconds, min_valid_pct=policy.ap_min_valid_pct,
                ),
                "clients": _evaluate_metric(
                    key="clients", label="연결 단말 수 (관측된 접속 수)", unit="대", delta_unit="대",
                    before_mean=b_zone["clients"], before_max=b_zone["clients_max"],
                    before_count=b_zone["clients_count"], before_expected=b_eff_exp,
                    after_mean=a_zone["clients"], after_max=a_zone["clients_max"],
                    after_count=a_zone["clients_count"], after_expected=a_eff_exp,
                    after_in_progress=after_in_progress, width_seconds=width_seconds, min_valid_pct=policy.ap_min_valid_pct,
                ),
                "noise": _evaluate_metric(
                    key="noise", label="NF (등급용)", unit="dBm", delta_unit="dB",
                    before_mean=b_zone["noise"], before_max=b_zone["noise_max"],
                    before_count=b_zone["noise_count"], before_expected=b_eff_exp,
                    after_mean=a_zone["noise"], after_max=a_zone["noise_max"],
                    after_count=a_zone["noise_count"], after_expected=a_eff_exp,
                    after_in_progress=after_in_progress, width_seconds=width_seconds, min_valid_pct=policy.ap_min_valid_pct,
                    extra={
                        "raw_nf_before_mean": _clean_num(b_zone["raw_noise"]),
                        "raw_nf_after_mean": _clean_num(a_zone["raw_noise"]),
                        "before_zero_zero_excluded": b_zone["zero_zero_nf_excluded"],
                        "after_zero_zero_excluded": a_zone["zero_zero_nf_excluded"],
                    },
                ),
            }
    else:
        # Single physical AP (or single Radio)
        b_bucket = next(iter(before_by_ap.values()), _empty_bucket())
        a_bucket = next(iter(after_by_ap.values()), _empty_bucket())
        b_m = _bucket_means(b_bucket)
        a_m = _bucket_means(a_bucket)
        b_exp = max(0, before_sched["total"] - b_m["maintenance_excluded"])
        a_exp_base = after_sched["elapsed"] if after_in_progress else after_sched["total"]
        a_exp = max(0, a_exp_base - a_m["maintenance_excluded"])
        metrics = {
            "utilization": _evaluate_metric(
                key="utilization", label="채널 사용률", unit="%", delta_unit="%p",
                before_mean=b_m["utilization"], before_max=b_m["utilization_max"],
                before_count=b_m["utilization_count"], before_expected=b_exp,
                after_mean=a_m["utilization"], after_max=a_m["utilization_max"],
                after_count=a_m["utilization_count"], after_expected=a_exp,
                after_in_progress=after_in_progress, width_seconds=width_seconds,
                min_valid_pct=policy.ap_min_valid_pct, raw_expired_no_data=no_data,
            ),
            "interference": _evaluate_metric(
                key="interference", label="간섭률", unit="%", delta_unit="%p",
                before_mean=b_m["interference"], before_max=b_m["interference_max"],
                before_count=b_m["interference_count"], before_expected=b_exp,
                after_mean=a_m["interference"], after_max=a_m["interference_max"],
                after_count=a_m["interference_count"], after_expected=a_exp,
                after_in_progress=after_in_progress, width_seconds=width_seconds,
                min_valid_pct=policy.ap_min_valid_pct, raw_expired_no_data=no_data,
            ),
            "clients": _evaluate_metric(
                key="clients", label="연결 단말 수 (관측된 접속 수)", unit="대", delta_unit="대",
                before_mean=b_m["clients"], before_max=b_m["clients_max"],
                before_count=b_m["clients_count"], before_expected=b_exp,
                after_mean=a_m["clients"], after_max=a_m["clients_max"],
                after_count=a_m["clients_count"], after_expected=a_exp,
                after_in_progress=after_in_progress, width_seconds=width_seconds,
                min_valid_pct=policy.ap_min_valid_pct, raw_expired_no_data=no_data,
            ),
            "noise": _evaluate_metric(
                key="noise", label="NF (등급용)", unit="dBm", delta_unit="dB",
                before_mean=b_m["noise"], before_max=b_m["noise_max"],
                before_count=b_m["noise_count"], before_expected=b_exp,
                after_mean=a_m["noise"], after_max=a_m["noise_max"],
                after_count=a_m["noise_count"], after_expected=a_exp,
                after_in_progress=after_in_progress, width_seconds=width_seconds,
                min_valid_pct=policy.ap_min_valid_pct, raw_expired_no_data=no_data,
                extra={
                    "raw_nf_before_mean": _clean_num(b_m["raw_noise"]),
                    "raw_nf_after_mean": _clean_num(a_m["raw_noise"]),
                    "before_zero_zero_excluded": b_m["zero_zero_nf_excluded"],
                    "after_zero_zero_excluded": a_m["zero_zero_nf_excluded"],
                },
            ),
        }
        if no_data:
            overall_status = "expired"
        elif any(m["status"] == "insufficient_samples" for m in metrics.values()):
            overall_status = "insufficient_samples"
        elif after_in_progress:
            overall_status = "in_progress"

    return {
        "status": overall_status,
        "scope": scope,
        "target_label": target_label or area_label or physical_ap_id or area_id or "미지정",
        "physical_ap_id": physical_ap_id,
        "radio_id": radio_id,
        "area_id": area_id,
        "area_label": area_label,
        "band": band,
        "width_seconds": width_seconds,
        "width_label": f"{width_seconds // 60}분",
        "reference": t_info,
        "before_window": {
            "start_utc": before_start,
            "end_utc": before_end,
            "start_kst": format_kst(before_start),
            "end_kst": format_kst(before_end),
            "expected_opportunities": before_sched["total"],
        },
        "after_window": {
            "start_utc": after_start,
            "end_utc": after_end,
            "start_kst": format_kst(after_start),
            "end_kst": format_kst(after_end),
            "expected_opportunities": after_sched["elapsed"] if after_in_progress else after_sched["total"],
            "full_expected_opportunities": after_sched["total"],
            "in_progress": after_in_progress,
        },
        "nearest_sample": nearest_sample,
        "ap_counts": ap_counts,
        "metrics": metrics,
        "transitions": transitions,
        "data_source": data_source,
        "policy_version": policy.policy_version,
        "collection_policy_version": collection_policy.policy_version,
        "min_valid_pct": policy.ap_min_valid_pct,
        "band_mismatch_excluded": band_mismatch_count,
        "note": "변화량만으로 장애 원인을 확정하지 않습니다. NF 절대값은 dBm, 변화량은 dB이며 등급용 NF(동시 0% 예외 반영) 기준입니다.",
    }


def _col_ref(col_idx: int, row_idx: int) -> str:
    letters = []
    n = col_idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters)) + str(row_idx)


def _xlsx_sheet_xml(rows: list[tuple]) -> bytes:
    root = ET.Element("worksheet", xmlns=SHEET_NS)
    data = ET.SubElement(root, "sheetData")
    for r_idx, row in enumerate(rows, 1):
        rnode = ET.SubElement(data, "row", r=str(r_idx))
        for c_idx, val in enumerate(row):
            cell = ET.SubElement(rnode, "c", r=_col_ref(c_idx, r_idx))
            if isinstance(val, (int, float)) and not isinstance(val, bool) and isfinite(val):
                ET.SubElement(cell, "v").text = str(val)
            else:
                cell.set("t", "inlineStr")
                is_node = ET.SubElement(cell, "is")
                text = "미측정" if val is None else _safe_text(str(val))
                ET.SubElement(is_node, "t", {"xml:space": "preserve"}).text = text
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _comparison_tables(comp: dict) -> list[tuple[str, list[tuple]]]:
    ref = comp.get("reference") or {}
    bw = comp.get("before_window") or {}
    aw = comp.get("after_window") or {}
    meta_rows = [
        ("항목", "값"),
        ("비교 범위", comp.get("scope", "")),
        ("대상", comp.get("target_label", "")),
        ("대역", comp.get("band", "")),
        ("비교 상태", comp.get("status", "")),
        ("기준 시각 (KST)", ref.get("t_kst") or "미확인"),
        ("기준 시각 출처", ref.get("source_label") or "미확인"),
        ("비교 방법", "기준 시각 앞뒤로 같은 길이의 기록을 비교합니다. 기준 시각의 기록은 이후 구간에 포함합니다."),
        ("기준 시각 전후 각각의 비교 시간", comp.get("width_label") or f"{int(comp.get('width_seconds', 600)) // 60}분"),
        ("이전 구간 (시작 시각 포함, 기준 시각 제외)", f"{bw.get('start_kst', '')} ~ {bw.get('end_kst', '')}"),
        ("이후 구간 (기준 시각 포함, 종료 시각 제외)", f"{aw.get('start_kst', '')} ~ {aw.get('end_kst', '')}" + (" (진행 중)" if aw.get("in_progress") else "")),
        ("자료 출처", comp.get("data_source", "raw")),
        ("품질 정책 버전", comp.get("policy_version", "")),
        ("최소 유효율 기준(%)", comp.get("min_valid_pct", 80.0)),
        ("안내", comp.get("note", "")),
    ]
    if comp.get("ap_counts"):
        ac = comp["ap_counts"]
        meta_rows.extend([
            ("구역 전체 대상 AP", ac.get("total_target")),
            ("구역 공통 비교 AP", ac.get("common")),
            ("이후 추가 AP", ac.get("added")),
            ("이후 이탈 AP", ac.get("departed")),
            ("미평가 AP", ac.get("ungraded")),
            ("현재 구역 기준 재분류 여부", "예 (현재 구역 기준 재분류)" if ac.get("reclassified_by_current_area") else "아니오"),
        ])

    metric_rows = [
        ("지표", "단위", "이전 평균", "이전 최대", "이전 유효/예정", "이전 유효율(%)",
         "이후 평균", "이후 최대", "이후 유효/예정", "이후 유효율(%)",
         "변화량", "변화량 단위", "판정 상태", "사유 / 안내", "원본 NF(이전/이후)", "동시 0% 제외(이전/이후)"),
    ]
    metrics = comp.get("metrics") or {}
    for key in ("utilization", "interference", "clients", "noise"):
        m = metrics.get(key)
        if not m:
            continue
        b = m["before"]
        a = m["after"]
        raw_nf_str = (
            f"{m.get('raw_nf_before_mean')} / {m.get('raw_nf_after_mean')} dBm"
            if key == "noise" else "—"
        )
        zz_str = (
            f"{m.get('before_zero_zero_excluded', 0)} / {m.get('after_zero_zero_excluded', 0)}건"
            if key == "noise" else "—"
        )
        metric_rows.append((
            m["label"],
            m["unit"],
            b["mean_text"],
            b["max_text"],
            f"{b['valid_count']}/{b['expected_count']}",
            b["valid_pct"] if b["valid_pct"] is not None else "—",
            a["mean_text"],
            a["max_text"],
            f"{a['valid_count']}/{a['expected_count']}",
            a["valid_pct"] if a["valid_pct"] is not None else "—",
            m["delta_text"],
            m["delta_unit"],
            m["status"],
            " · ".join(x for x in (m.get("reason"), m.get("guidance")) if x) or "정상 비교",
            raw_nf_str,
            zz_str,
        ))

    extra_rows = [("구분", "내용")]
    ns = comp.get("nearest_sample")
    if ns:
        extra_rows.append((
            "기준 시각과 가장 가까운 측정값",
            f"{ns['observed_kst']} (T{ns['offset_seconds']:+d}초) · 사용률 {ns['utilization']}% · 간섭률 {ns['interference']}% · NF {ns['noise']} dBm · 단말 {ns['clients']}대",
        ))
    for tr in comp.get("transitions") or ():
        extra_rows.append(("문맥 전환 경계", tr.get("label", tr.get("kind", ""))))
    if len(extra_rows) == 1:
        extra_rows.append(("문맥 전환 경계", "없음"))

    return [
        ("조회 조건", meta_rows),
        ("전후 비교", metric_rows),
        ("근접 관측 및 경계", extra_rows),
    ]


def export_comparison_xlsx(comparison: dict) -> bytes:
    """Export UI-018 comparison result to a pure-stdlib .xlsx workbook (0 SSH)."""
    sections = _comparison_tables(comparison)
    book = ET.Element("workbook", {"xmlns": SHEET_NS, "xmlns:r": DOCREL_NS})
    sheets = ET.SubElement(book, "sheets")
    types = ET.Element("Types", xmlns=CONTENT_NS)
    rels = ET.Element("Relationships", xmlns=PKGREL_NS)
    rootrels = ET.Element("Relationships", xmlns=PKGREL_NS)
    ET.SubElement(rootrels, "Relationship", Id="rId1", Type=DOCREL_NS + "/officeDocument", Target="xl/workbook.xml")
    for ext, mime in (("rels", "application/vnd.openxmlformats-package.relationships+xml"), ("xml", "application/xml")):
        ET.SubElement(types, "Default", Extension=ext, ContentType=mime)
    prefix = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    ET.SubElement(types, "Override", PartName="/xl/workbook.xml", ContentType=prefix + "sheet.main+xml")
    ET.SubElement(types, "Override", PartName="/xl/styles.xml", ContentType=prefix + "styles+xml")
    ET.SubElement(rels, "Relationship", Id="rIdStyles", Type=DOCREL_NS + "/styles", Target="styles.xml")
    styles = (
        f'<styleSheet xmlns="{SHEET_NS}">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as zf:
        for i, (name, rows) in enumerate(sections, 1):
            rel = f"rId{i}"
            target = f"worksheets/sheet{i}.xml"
            ET.SubElement(sheets, "sheet", name=name[:31], sheetId=str(i), **{"r:id": rel})
            ET.SubElement(rels, "Relationship", Id=rel, Type=DOCREL_NS + "/worksheet", Target=target)
            ET.SubElement(types, "Override", PartName="/xl/" + target, ContentType=prefix + "worksheet+xml")
            zf.writestr("xl/" + target, _xlsx_sheet_xml(rows))
        for path, root in (
            ("[Content_Types].xml", types),
            ("_rels/.rels", rootrels),
            ("xl/workbook.xml", book),
            ("xl/_rels/workbook.xml.rels", rels),
        ):
            zf.writestr(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))
        zf.writestr("xl/styles.xml", styles.encode("utf-8"))
    return output.getvalue()


def export_comparison_html(comparison: dict) -> bytes:
    """Export UI-018 comparison result to self-contained UTF-8 HTML with exact UI parity (0 SSH)."""
    sections = _comparison_tables(comparison)
    parts = [
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">',
        "<title>AWQM 장애 발생 전후 비교</title>",
        "<style>body{font:14px/1.5 system-ui,sans-serif;margin:2rem;color:#142230;background:#fff}"
        "h1{font-size:1.3rem;margin-bottom:.5rem}h2{font-size:1.05rem;margin-top:1.5rem}"
        "table{border-collapse:collapse;width:100%;margin-top:.5rem}"
        "th,td{border:1px solid #cbd5e1;padding:.45rem .6rem;text-align:left;white-space:nowrap}"
        "th{background:#f1f5f9}.note{color:#475569;font-size:.9rem}</style></head><body>",
        "<h1>AWQM 장애 발생 전후 비교 (UI-018)</h1>",
        '<p class="note">' + html_escape(str(comparison.get("note", ""))) + "</p>",
    ]
    for title, rows in sections:
        parts.append("<h2>" + html_escape(title) + "</h2><table>")
        for idx, row in enumerate(rows):
            tag = "th" if idx == 0 else "td"
            cells = "".join(f"<{tag}>" + html_escape("미측정" if v is None else str(v)) + f"</{tag}>" for v in row)
            parts.append("<tr>" + cells + "</tr>")
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts).encode("utf-8")
