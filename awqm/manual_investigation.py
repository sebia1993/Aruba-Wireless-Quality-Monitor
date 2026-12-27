"""Read-only stored-history manual investigation and privacy-minimized reports (RE-008 / S09).

Allows operators to investigate a WLC, physical AP, Radio, or currently observed
temporary Client across retained historical windows even when no automatic formal
Incident exists. Never triggers SSH, never reconstructs unstored historical client
metrics, never registers a formal Incident, and never weakens precision-job gates.
"""
import csv
import html
import io
import re

from .diagnostic_view import WINDOWS, _BAND_ORDER, _quality_visible
from .incident_reports import CANDIDATES, STATES, line, time_label
from .manual_jobs import ReservationRejected
from .observations_view import _build_physical_ap_groups
from .radio_attention import (
    INTERFERENCE_DANGER as INTERF_DANGER,
    INTERFERENCE_WATCH as INTERF_WATCH,
    NOISE_DANGER,
    NOISE_WATCH,
    UTILIZATION_DANGER as UTIL_DANGER,
    UTILIZATION_WATCH as UTIL_WATCH,
)
from .reporting import cell, timestamp
from .search_filters import validate_filters

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_TARGET_KINDS = frozenset(("wlc", "ap", "radio", "client"))
_MAX_WLC_RADIOS = 50
_PRECISION_REASON_LABELS = {
    "manual_detail_disabled": "수동 정밀 조회(Client Table) 정책이 비활성화되어 있습니다.",
    "observation_unavailable": "현재 최신 게시 관측이 유효하지 않거나 수집이 일시 중지되었습니다.",
    "current_attested_congestion_required": "현재 관측된 지속 혼잡(PERSISTENT · 사용률 75% 이상) Radio만 정밀 조회를 예약할 수 있습니다.",
    "physical_ap_identity_unavailable": "물리 AP 식별자(Wired MAC)를 확인할 수 없어 정밀 조회를 예약할 수 없습니다.",
    "client_attestation_unavailable": "단말 정밀 조회가 비활성화되었거나 현재 연결에서 사용할 수 없습니다.",
    "collection_paused": "대상 WLC 수집이 일시 중지되어 있습니다.",
    "eligible": "현재 관측된 지속 혼잡 조건을 충족합니다 (실제 실행 시 기존 대기열·CPU 보호·쿨다운을 재확인합니다).",
}


def _retention_days(resolution):
    return WINDOWS[resolution] // 86400


def _evaluate_sample(sample, raw):
    u = sample.get("utilization" if raw else "utilization_avg")
    i = sample.get("interference" if raw else "interference_avg")
    n = sample.get("noise" if raw else "noise_avg")
    missing = [k for k, v in (("utilization", u), ("interference", i), ("noise", n)) if v is None]
    danger = (
        (u is not None and u >= UTIL_DANGER)
        or (i is not None and i >= INTERF_DANGER)
        or (n is not None and n > NOISE_DANGER)
    )
    watch = not danger and (
        (u is not None and u >= UTIL_WATCH)
        or (i is not None and i >= INTERF_WATCH)
        or (n is not None and n > NOISE_WATCH)
    )
    return u, i, n, danger, watch, missing


def _check_precision_eligibility(view, radio_token, manual_available):
    if manual_available is False:
        return {
            "eligible": False,
            "reason": "manual_detail_disabled",
            "reason_label": _PRECISION_REASON_LABELS["manual_detail_disabled"],
        }
    try:
        view.manual_target(radio_token)
    except ReservationRejected as exc:
        code = str(exc) or "current_attested_congestion_required"
        return {
            "eligible": False,
            "reason": code,
            "reason_label": _PRECISION_REASON_LABELS.get(code, code),
        }
    return {
        "eligible": True,
        "reason": "eligible",
        "reason_label": _PRECISION_REASON_LABELS["eligible"],
    }


def run_manual_investigation(
    view,
    *,
    target_kind,
    target_id,
    start,
    end,
    resolution="raw",
    source="service",
    role="operator",
    manual_available=None,
    controller="",
    report_at=None,
):
    """Analyze retained historical Radio data and overlapping Incidents without SSH or DB writes."""
    validate_filters(controller, "")
    if target_kind not in _TARGET_KINDS:
        raise ValueError("invalid target_kind")
    if resolution not in WINDOWS:
        raise ValueError("invalid resolution")
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end
        or end - start > WINDOWS[resolution]
    ):
        raise ValueError("invalid investigation window")
    if report_at is not None and (type(report_at) is not int or not start <= report_at < end or resolution != "raw"):
        raise ValueError("invalid report time")
    if not isinstance(target_id, str) or not target_id:
        raise ValueError("invalid target_id")
    if target_kind == "wlc":
        validate_filters(target_id, "")
        controller = controller or target_id
    elif not _HEX32.fullmatch(target_id):
        raise ValueError("invalid opaque target_id")

    with view.lock:
        now = int(view.clock())
        meta = dict(view.meta)
        available = bool(meta.get("available") and 0 <= now - meta.get("published_at", 0) <= 20)
        pub_state, ctrl_map, _, _, _ = view._radio_observation_context(now, controller=controller)

        target_info = {
            "kind": target_kind,
            "id": target_id,
            "label": target_id,
            "controller": None,
            "ap_name": None,
            "band": None,
            "resolved": False,
        }
        selected_rows = []
        radios_in_scope = 0
        radios_truncated = False
        client_snapshot = None
        client_enabled = bool(view.client_enabled)
        clients_on_target = []

        if target_kind == "wlc":
            matching = [r for r in view.rows if r["controller"] == target_id]
            matching.sort(
                key=lambda r: (
                    -int(r.get("observed_at") or 0),
                    r["ap_name"].casefold(),
                    _BAND_ORDER.get(r["band"], 3),
                    r["id"],
                )
            )
            radios_in_scope = len(matching)
            radios_truncated = radios_in_scope > _MAX_WLC_RADIOS
            selected_rows = matching[:_MAX_WLC_RADIOS]
            reg_ids, _, _ = view.cluster_continuity()
            known_wlc = bool(matching or (reg_ids and target_id in reg_ids))
            target_info.update(
                label=f"WLC {target_id}",
                controller=target_id,
                resolved=known_wlc,
            )
        elif target_kind == "ap":
            records, _, _ = _build_physical_ap_groups(
                view, now, available=available, pub_state=pub_state, ctrl_map=ctrl_map, controller_filter=controller
            )
            ap = next((rec for rec in records if rec["id"] == target_id), None)
            if ap is not None:
                selected_rows = list(ap["_radios"])
                radios_in_scope = len(selected_rows)
                target_info.update(
                    label=f"물리 AP {ap['ap_name']}",
                    controller=ap["controller"],
                    ap_name=ap["ap_name"],
                    resolved=True,
                )
                owners = view.client_ap_owners()
                pairs = {(r["controller"], r["ap_name"]) for r in selected_rows}
                verified = {pair for pair in pairs if owners.get(pair) == ap["physical_id"]}
                clients_on_target = view.clients_page(ap_pairs=verified, size=50)["rows"]
        elif target_kind == "radio":
            row = next((r for r in view.rows if r["id"] == target_id), None)
            if row is not None:
                selected_rows = [row]
                radios_in_scope = 1
                target_info.update(
                    label=f"{row['ap_name']} · {row['band']}",
                    controller=row["controller"],
                    ap_name=row["ap_name"],
                    band=row["band"],
                    resolved=True,
                )
                pair = row["controller"], row["ap_name"]
                owner = view.client_ap_owners().get(pair)
                if owner and owner == view.ap_index.get(row["id"]):
                    clients_on_target = view.clients_page(ap_pairs={pair}, size=50, band=row["band"])["rows"]
        elif target_kind == "client":
            cl_res = view.clients_page(size=1, token=target_id)
            if cl_res.get("rows"):
                client_snapshot = cl_res["rows"][0]
                target_info.update(
                    label=f"임시 단말 {target_id[:16]} ({client_snapshot['ap_name']})",
                    controller=client_snapshot["controller"],
                    ap_name=client_snapshot["ap_name"],
                    band=client_snapshot["band"],
                    resolved=True,
                )
                clients_on_target = [client_snapshot]
                matching = [
                    r for r in view.rows
                    if r["controller"] == client_snapshot["controller"]
                    and r["ap_name"] == client_snapshot["ap_name"]
                ]
                identities = {view.ap_index.get(r["id"]) for r in matching}
                if None in identities or len(identities) != 1:
                    matching = []  # Ambiguous AP names cannot establish a physical target.
                matching.sort(key=lambda r: (_BAND_ORDER.get(r["band"], 3), r["band"], r["id"]))
                radios_in_scope = len(matching)
                selected_rows = matching
            else:
                target_info.update(label=f"임시 단말 {target_id[:16]} (만료/미확인)", resolved=False)

        if controller and target_info["controller"] != controller:
            raise ValueError("target outside controller scope")
        radio_ids = {view.index[r["id"]] for r in selected_rows if r["id"] in view.index}

    # Read retained SQLite history for each resolved Radio (read-only, zero SSH).
    raw = resolution == "raw"
    time_field = "observed_at" if raw else "bucket"
    radio_findings = []
    total_samples = 0
    total_valid_samples = 0
    total_valid_known = not raw
    all_first = []
    all_last = []
    all_sources = set()
    all_contexts = set()
    any_history_truncated = False
    any_incomplete = False
    any_attested_radio = False
    any_observed_radio = False
    precision_targets = []

    for row in selected_rows:
        assessed = _quality_visible(row, not available, now)
        attested_now = assessed and row.get("quality") == "local_operator_attested"
        any_attested_radio |= attested_now
        any_observed_radio |= assessed and row.get("quality") == "aos8_observed"
        hist = view.history(row["id"], start, end, resolution, controller=controller if raw else "",
                            include_radio_clients=source == "desktop" and report_at is not None)
        h_rows = hist["rows"]
        if hist["truncated"]:
            any_history_truncated = True
        cov = hist["coverage"]
        obs_count = cov.get("observed_samples") or 0
        total_samples += obs_count
        if not raw and isinstance(cov.get("valid_samples"), int):
            total_valid_samples += cov["valid_samples"]
        if cov.get("first_at") is not None:
            all_first.append(cov["first_at"])
        if cov.get("last_at") is not None:
            all_last.append(cov["last_at"])

        danger_samples = 0
        watch_samples = 0
        normal_samples = 0
        incomplete_samples = 0
        max_util = None
        max_interf = None
        worst_noise = None
        peak_at = None
        peak_score = -1

        # Project at most three samples per Radio, from the same scoped read
        # as the report. An observation exactly at the report time is distinct.
        nearest = {}
        for sample in h_rows:
            if report_at is not None:
                at = sample["observed_at"]
                side = "before" if at < report_at else "after" if at > report_at else "at"
                if side not in nearest or abs(at-report_at) < abs(nearest[side]["at"]-report_at):
                    nearest[side] = dict(offset=side, at=at, **{
                        key: sample.get(key) for key in ("controller", "channel", "utilization", "interference", "noise")
                    })
                    count = sample.get("clients")
                    if type(count) is int and count >= 0:
                        nearest[side]["clients"] = count
            if sample.get("source"):
                all_sources.add(sample["source"])
            if sample.get("context_id"):
                all_contexts.add(sample["context_id"])
            u, i, n, is_danger, is_watch, missing = _evaluate_sample(sample, raw)
            if missing:
                incomplete_samples += 1
                any_incomplete = True
            if u is not None and (max_util is None or u > max_util):
                max_util = u
            if i is not None and (max_interf is None or i > max_interf):
                max_interf = i
            if n is not None and (worst_noise is None or n > worst_noise):
                worst_noise = n
            if is_danger:
                danger_samples += 1
                score = (u or 0) + (i or 0) * 2
                if score > peak_score:
                    peak_score = score
                    peak_at = sample.get(time_field)
            elif is_watch:
                watch_samples += 1
                if peak_score < 0:
                    peak_at = sample.get(time_field)
            elif not missing:
                normal_samples += 1

        # Build observation-based reference candidates (NEVER formal cause attribution!).
        candidates = []
        withheld = []
        if max_util is not None and max_util >= UTIL_WATCH:
            level = "danger" if max_util >= UTIL_DANGER else "watch"
            candidates.append({
                "code": "RF04",
                "label": CANDIDATES["RF04"],
                "level": level,
                "basis": f"저장 이력 최대 사용률 {round(max_util, 1)}% (기준선 50/75%, 위험 {danger_samples}·주의 {watch_samples}표본)",
                "formal_verdict": False,
                "caveat": "관측 기반 기준선 참고이며 원인 확정·실제 서비스 장애 판정이 아닙니다.",
            })
        if (max_interf is not None and max_interf >= INTERF_WATCH) or (worst_noise is not None and worst_noise > NOISE_WATCH):
            level = "danger" if ((max_interf is not None and max_interf >= INTERF_DANGER) or (worst_noise is not None and worst_noise > NOISE_DANGER)) else "watch"
            parts = []
            if max_interf is not None:
                parts.append(f"최대 간섭률 {round(max_interf, 1)}%")
            if worst_noise is not None:
                parts.append(f"최대 NF {round(worst_noise, 1)} dBm")
            candidates.append({
                "code": "RF07",
                "label": CANDIDATES["RF07"],
                "level": level,
                "basis": "저장 이력 " + " · ".join(parts) + " (기준선 간섭 10/30% · NF >-90/>-80 dBm)",
                "formal_verdict": False,
                "caveat": "인접 Wi-Fi 경합(RF05/RF06) 배제 여부는 별도 Neighbor 관측이 필요하며 원인 확정이 아닙니다.",
            })
        if not h_rows:
            finding_status = "unmeasured"
        elif danger_samples > 0:
            finding_status = "danger"
        elif watch_samples > 0:
            finding_status = "watch"
        elif incomplete_samples > 0:
            finding_status = "incomplete"
            withheld.append("일부 저장 표본의 RF 지표가 누락되어 정상으로 간주하지 않습니다.")
        else:
            finding_status = "normal_reference"

        if not assessed:
            withheld.append("현재 유효한 품질 평가가 없어 이력 표본만 표시합니다.")

        precision = _check_precision_eligibility(view, row["id"], manual_available)
        precision_targets.append({
            "radio_id": row["id"],
            "ap_name": row["ap_name"],
            "controller": row["controller"],
            "band": row["band"],
            **precision,
        })

        radio_findings.append({
            "radio_id": row["id"],
            "ap_name": row["ap_name"],
            "controller": row["controller"],
            "band": row["band"],
            "channel": row.get("channel"),
            "attested_now": attested_now,
            "quality": row["quality"] if assessed else "unvalidated",
            "current_risk_status": row["risk_status"] if assessed else "UNKNOWN",
            "status": finding_status,
            "samples": len(h_rows),
            "observed_samples": obs_count,
            "danger_samples": danger_samples,
            "watch_samples": watch_samples,
            "normal_samples": normal_samples,
            "incomplete_samples": incomplete_samples,
            "max_utilization": round(max_util, 1) if max_util is not None else None,
            "max_interference": round(max_interf, 1) if max_interf is not None else None,
            "worst_noise": round(worst_noise, 1) if worst_noise is not None else None,
            "first_at": cov.get("first_at"),
            "last_at": cov.get("last_at"),
            "peak_at": peak_at,
            **({"report_samples": sorted(nearest.values(), key=lambda p:p["at"])}
               if report_at is not None else {}),
            "truncated": bool(hist["truncated"]),
            "candidates": candidates,
            "withheld": withheld,
            "precision": precision,
        })

    # Query overlapping existing formal Incidents in the same window (without creating any!).
    related_incidents = []
    if view.incidents is not None and target_info["controller"]:
        inc_band = target_info["band"] or ""
        inc_page = view.incident_list(
            1,
            "all",
            start,
            end,
            size=50,
            controller=target_info["controller"],
            band=inc_band,
            radio_ids=None if target_kind=="wlc" else radio_ids,
        )
        for inc in inc_page.get("rows") or ():
            related_incidents.append({
                "incident_id": inc["incident_id"],
                "ap_name": inc["ap_name"],
                "controller": inc["controller"],
                "band": inc["band"],
                "first_at": inc["first_at"],
                "last_at": inc["last_at"],
                "ended_at": inc.get("ended_at"),
                "state": inc["state"],
                "display_state": inc["display_state"],
                "revision": inc["revision"],
                "candidates": [c.get("code") for c in (inc.get("evidence") or {}).get("candidates") or () if isinstance(c, dict)],
                "review": inc.get("review"),
            })

    missing_and_limits = [
        "수동 조사 결과는 저장 이력 기반 참고 분석이며 정식 장애(Incident)로 자동 등록되지 않고 실제 서비스 영향·원인을 확정하지 않습니다.",
        "빈 구간·미수집 구간은 무선 정상 상태나 서비스 복구를 의미하지 않습니다.",
        "과거 단말별 시계열은 DB에 저장하지 않으므로 복원하지 않습니다. 단말별 Airtime도 수집·저장·추정하지 않습니다.",
    ]
    if target_kind == "client" and client_snapshot is None:
        missing_and_limits.insert(
            0,
            "선택한 임시 단말 관측이 만료되었거나 현재 관측 목록에 없습니다. 미저장 과거 단말 데이터는 복원할 수 없습니다.",
        )
    if not target_info["resolved"] and target_kind != "client":
        missing_and_limits.insert(0, "선택한 대상에 해당하는 현재 저장 Radio 관측을 찾을 수 없습니다.")
    if total_samples == 0:
        missing_and_limits.append("지정한 기간과 해상도에 저장된 Radio 이력이 없습니다 (미수집·미집계·보존기간 만료 가능).")
    if not any_attested_radio and not any_observed_radio:
        missing_and_limits.append("현재 유효한 품질 평가가 없어 이력 표본을 기준으로 분석했습니다.")
    if any_incomplete:
        missing_and_limits.append("일부 저장 표본에 사용률·간섭률·Noise 누락이 있으며 정상으로 간주하지 않았습니다.")
    if radios_truncated or any_history_truncated:
        missing_and_limits.append("조회 상한으로 일부 Radio 또는 과거 표본이 생략되었습니다. 대상을 좁히거나 기간을 줄여 확인하세요.")
    if not related_incidents:
        missing_and_limits.append("지정 기간에 자동 기록된 정식 장애 이력이 없습니다 (자동 이력 없이도 보유 자료 기반 수동 분석을 수행함).")
    if controller and not raw:
        missing_and_limits.insert(0, "선택 WLC에 현재 속한 Radio의 집계 이력입니다. 과거 집계에는 WLC 정보가 없어 소속 변경 전 표본도 포함될 수 있습니다.")
    if resolution != "raw":
        missing_and_limits.append("5분/1시간 집계는 완료된 과거 일자의 비무효 집계만 조회합니다.")

    return {
        "investigation_type": "manual_reference_analysis",
        "source": source,
        "role": role,
        "field_validated": False,
        "service_impact": "unverified",
        "formal_incident_created": False,
        "auto_registered": False,
        "extra_ssh_triggered": False,
        "historical_client_data_retained": False,
        "target": target_info,
        "window": {
            "start": start,
            "end": end,
            **({"report_at": report_at} if report_at is not None else {}),
            "start_kst": timestamp(start),
            "end_kst": timestamp(end),
            "resolution": resolution,
            "max_retention_days": _retention_days(resolution),
        },
        "coverage": {
            "radios_in_scope": radios_in_scope,
            "radios_analyzed": len(radio_findings),
            "radios_truncated": radios_truncated,
            "history_truncated": any_history_truncated,
            "total_samples": total_samples,
            "valid_samples": total_valid_samples if total_valid_known else None,
            "first_at": min(all_first) if all_first else None,
            "last_at": max(all_last) if all_last else None,
            "first_at_kst": timestamp(min(all_first)) if all_first else "미확인",
            "last_at_kst": timestamp(max(all_last)) if all_last else "미확인",
            "has_stored_history": total_samples > 0,
            "sources": sorted(all_sources),
            "context_count": len(all_contexts),
            "complete_days_only": not raw,
        },
        "validation_state": {
            "field_quality": ("attested_present" if any_attested_radio else
                              "aos8_observed" if any_observed_radio else "unattested_or_expired"),
            "automatic_incidents_present": bool(related_incidents),
            "client_detail_enabled": client_enabled,
        },
        "findings": radio_findings,
        "related_incidents": related_incidents,
        "current_client_snapshot": client_snapshot,
        "current_clients": clients_on_target[:20],
        "current_attested_clients": [c for c in clients_on_target if c.get("scope") == "locally_attested_client_table"][:20],
        "precision_targets": precision_targets,
        "missing_and_limits": missing_and_limits,
    }


_FINDING_STATUS_LABELS = {
    "danger": "기준선 위험 참고",
    "watch": "기준선 주의 참고",
    "incomplete": "일부 지표 누락 (정상 아님)",
    "normal_reference": "기준선 이내 (참고)",
    "unmeasured": "저장 표본 없음",
}


def manual_investigation_csv(report):
    out = io.StringIO()
    w = csv.writer(out)
    t = report["target"]
    win = report["window"]
    cov = report["coverage"]
    w.writerow(["section", "field", "value"])
    for k, v in (
        ("notice", "수동 참고 분석 · 정식 장애/원인 확정 아님 · 실제 서비스 영향 미확인 · 현장 미검증(false)"),
        ("target_kind", t["kind"]),
        ("target_label", t["label"]),
        ("controller", t["controller"] or "미확인"),
        ("window_kst", f"{win['start_kst']} ~ {win['end_kst']}"),
        ("resolution", f"{win['resolution']} (최대 보존 {win['max_retention_days']}일)"),
        ("radios_analyzed", f"{cov['radios_analyzed']} / {cov['radios_in_scope']}"),
        ("total_samples", cov["total_samples"]),
        ("data_range_kst", f"{cov['first_at_kst']} ~ {cov['last_at_kst']}"),
        ("sources", ", ".join(cov["sources"]) or "미확인"),
        ("formal_incident_created", "false"),
        ("historical_client_data_retained", "false"),
        ("extra_ssh_triggered", "false"),
    ):
        w.writerow(["summary", k, cell(v)])
    for idx, note in enumerate(report["missing_and_limits"], 1):
        w.writerow(["limits", f"limit_{idx}", cell(note)])

    w.writerow([])
    w.writerow([
        "ap_name", "controller", "band", "channel", "status", "samples",
        "danger_samples", "watch_samples", "incomplete_samples",
        "max_utilization_pct", "max_interference_pct", "worst_noise_dbm",
        "peak_at_kst", "reference_candidates", "precision_eligible", "precision_reason",
    ])
    for item in report["findings"]:
        cand_text = "; ".join(f"{c['code']}({c['label']}): {c['basis']}" for c in item["candidates"]) or "기준선 초과 참고 후보 없음"
        w.writerow([
            cell(item["ap_name"]),
            cell(item["controller"]),
            cell(item["band"]),
            cell(item["channel"]),
            cell(_FINDING_STATUS_LABELS.get(item["status"], item["status"])),
            item["samples"],
            item["danger_samples"],
            item["watch_samples"],
            item["incomplete_samples"],
            cell(item["max_utilization"] if item["max_utilization"] is not None else "미측정"),
            cell(item["max_interference"] if item["max_interference"] is not None else "미측정"),
            cell(item["worst_noise"] if item["worst_noise"] is not None else "미측정"),
            cell(time_label(item["peak_at"])),
            cell(cand_text),
            "yes" if item["precision"]["eligible"] else "no",
            cell(item["precision"]["reason_label"]),
        ])

    w.writerow([])
    w.writerow(["related_incident_id", "ap_name", "controller", "band", "first_at_kst", "last_at_kst", "display_state", "candidates"])
    if not report["related_incidents"]:
        w.writerow(["없음", "", "", "", "", "", "지정 기간 자동 기록 정식 장애 없음", ""])
    else:
        for inc in report["related_incidents"]:
            w.writerow([
                cell(inc["incident_id"]),
                cell(inc["ap_name"]),
                cell(inc["controller"]),
                cell(inc["band"]),
                cell(time_label(inc["first_at"])),
                cell(time_label(inc["last_at"])),
                cell(STATES.get(inc["display_state"], inc["display_state"])),
                cell(", ".join(CANDIDATES.get(c, c) for c in inc["candidates"]) or "원인 미확인"),
            ])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def manual_investigation_html(report):
    e = html.escape
    t = report["target"]
    win = report["window"]
    cov = report["coverage"]
    limits_li = "".join(f"<li>{e(line(msg))}</li>" for msg in report["missing_and_limits"])
    finding_rows = "".join(
        "<tr>"
        + "".join(
            f"<td>{e(line(v))}</td>"
            for v in (
                item["ap_name"],
                item["controller"],
                item["band"],
                item["channel"],
                _FINDING_STATUS_LABELS.get(item["status"], item["status"]),
                f"{item['samples']} (위험 {item['danger_samples']} / 주의 {item['watch_samples']} / 누락 {item['incomplete_samples']})",
                "미측정" if item["max_utilization"] is None else f"{item['max_utilization']}%",
                "미측정" if item["max_interference"] is None else f"{item['max_interference']}%",
                "미측정" if item["worst_noise"] is None else f"{item['worst_noise']} dBm",
                time_label(item["peak_at"]),
                "; ".join(f"{c['code']} {c['basis']}" for c in item["candidates"]) or "참고 후보 없음",
                ("예약 가능" if item["precision"]["eligible"] else "비활성: " + item["precision"]["reason_label"]),
            )
        )
        + "</tr>"
        for item in report["findings"]
    ) or '<tr><td colspan="12">분석 대상 저장 Radio가 없습니다.</td></tr>'

    inc_rows = "".join(
        "<tr>"
        + "".join(
            f"<td>{e(line(v))}</td>"
            for v in (
                inc["incident_id"][:12],
                inc["ap_name"],
                inc["controller"],
                inc["band"],
                time_label(inc["first_at"]),
                time_label(inc["last_at"]),
                STATES.get(inc["display_state"], inc["display_state"]),
                ", ".join(CANDIDATES.get(c, c) for c in inc["candidates"]) or "원인 미확인",
            )
        )
        + "</tr>"
        for inc in report["related_incidents"]
    ) or '<tr><td colspan="8">지정 기간에 자동 기록된 정식 장애 이력이 없습니다.</td></tr>'

    return (
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'>"
        "<title>AWQM 수동 조사 참고 보고서</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:24px;color:#111;line-height:1.5}"
        "table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}"
        "th,td{border:1px solid #bbb;padding:6px 8px;text-align:left}th{background:#f2f5f7}"
        ".warn{border-left:4px solid #9a5b00;padding:8px 12px;background:#fff8eb}</style></head><body>"
        f"<h1>AWQM 수동 조사 참고 보고서 · {e(line(t['label']))}</h1>"
        "<div class='warn'><strong>주의:</strong> 본 보고서는 보유 저장 이력 기반의 참고 분석입니다. "
        "정식 장애(Incident)로 자동 등록되지 않으며, 실제 서비스 영향·근본 원인·현장 품질 승인을 확정하지 않습니다. "
        "과거 단말 시계열과 단말별 Airtime은 저장·복원하지 않습니다. 추가 SSH 실행 0회.</div>"
        "<h2>1. 조사 범위 및 보유 자료</h2><ul>"
        f"<li>대상: {e(line(t['kind']))} · {e(line(t['label']))} (WLC: {e(line(t['controller'] or '미확인'))})</li>"
        f"<li>조회 기간 (KST): {e(win['start_kst'])} ~ {e(win['end_kst'])} · 해상도 {e(win['resolution'])} (최대 보존 {win['max_retention_days']}일)</li>"
        f"<li>분석 Radio: {cov['radios_analyzed']} / {cov['radios_in_scope']} · 저장 표본 {cov['total_samples']}건 · 자료 범위 {e(cov['first_at_kst'])} ~ {e(cov['last_at_kst'])}</li>"
        f"<li>데이터 출처: {e(', '.join(cov['sources']) or '미확인')} · 현장 검증: 미검증(false)</li>"
        "</ul>"
        f"<h2>2. 부족 정보 및 미확인 한계</h2><ul>{limits_li}</ul>"
        "<h2>3. 저장 이력 기반 Radio 참고 분석 및 정밀 조회 가능 여부</h2>"
        "<table><thead><tr><th>AP</th><th>WLC</th><th>대역</th><th>채널</th><th>참고 상태</th><th>표본(위험/주의/누락)</th>"
        "<th>최대 사용률</th><th>최대 간섭률</th><th>최대 NF</th><th>피크 시각 KST</th><th>관측 기반 참고 후보</th><th>정밀 조회(Client Table)</th></tr></thead>"
        f"<tbody>{finding_rows}</tbody></table>"
        "<h2>4. 동일 기간 기존 정식 장애 이력 (참고 연계)</h2>"
        "<table><thead><tr><th>이력 ID</th><th>AP</th><th>WLC</th><th>대역</th><th>최초 관측</th><th>마지막 관측</th><th>상태</th><th>후보</th></tr></thead>"
        f"<tbody>{inc_rows}</tbody></table></body></html>"
    ).encode("utf-8")
