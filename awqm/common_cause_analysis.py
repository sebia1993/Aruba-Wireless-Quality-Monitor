"""UI-020 (REV-10, V141-02, V141-11) Multi-AP Common-Cause Analysis Engine.

Read-only investigative grouping over locally stored observations and incidents (0 extra SSH,
never blocked by ``core_only``):
- 3 explicit symptom groups:
  1. ``disconnect`` (단절군: AP Down / 반복 단절)
  2. ``access_hang`` (접속·Hang군: Hang 의심 / 접속·인증 실패 / 통신 정체 신고)
  3. ``rf_quality`` (RF 품질군: RF 위험 참고 / 간섭·사용률 급증)
- Fixed 5-minute window (300s) anchored at the first valid evidence timestamp (never sliding).
- Deduplicates multi-radio, Active/Standby, retries, and duplicate reports per ``physical_ap_id``.
- Excludes AM/WIPS non-service APs from service AP denominators.
- Common-dimension admission (V141-11):
  - Same WLC (>= 2 unique service APs) -> "WLC 또는 수집 경로"
  - Same verified Area (>= 2 unique service APs) -> "구역 전원, 스위치 또는 업링크"
  - Multi-WLC access/auth failure concentration (``access_hang`` ONLY):
    >= 2 distinct WLCs with >= 2 unique service APs EACH (total >= 4 unique service APs)
    -> "공통 인증·네트워크 서비스"
- Cross-checks collection outages/deferrals/stale/maintenance/owner moves FIRST:
  if evidence is solely a collection gap, separates into ``수집 경로 확인 필요``.
- Never modifies original incidents, alert policies, recovery confirmations, or triggers bulk actions.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib

from . import common_incidents as _legacy_common_incidents  # reuse canonical constants/helpers

WINDOW_SECONDS = 300

SYMPTOM_GROUPS = {
    "disconnect": "단절군 (AP Down · 반복 단절)",
    "access_hang": "접속·Hang군 (Hang 의심 · 접속 실패 · 통신 정체)",
    "rf_quality": "RF 품질군 (RF 위험 참고 · 간섭·사용률 급증)",
}

NON_SERVICE_ROLES = frozenset(("am", "wips", "air-monitor", "spectrum"))
UNCONFIRMED_AREA_LABELS = frozenset(("", "구역 미확인", "미확인", "unknown", "unassigned"))


def classify_symptom_group(raw_symptom: str) -> str:
    s = str(raw_symptom or "").strip().lower()
    if s in SYMPTOM_GROUPS:
        return s
    if any(k in s for k in ("down", "disconnect", "offline", "loss", "drop", "ap_drop")):
        return "disconnect"
    if any(k in s for k in ("hang", "join", "assoc", "auth", "stall", "comm_stall", "access", "client_drop")):
        return "access_hang"
    if any(k in s for k in ("rf", "util", "interf", "noise", "danger", "channel", "quality")):
        return "rf_quality"
    return "access_hang"


def _is_non_service_ap(ev: dict) -> bool:
    role = str(ev.get("ap_role") or ev.get("mode") or "").strip().lower()
    if role in NON_SERVICE_ROLES:
        return True
    if ev.get("is_service_ap") is False:
        return True
    return False


def _cluster_id(symptom_group: str, dimension: str, key: str, window_start: int) -> str:
    raw = f"{symptom_group}|{dimension}|{key}|{window_start}".encode("utf-8")
    return f"cc-{symptom_group[:3]}-{hashlib.sha256(raw).hexdigest()[:10]}"


def analyze_common_causes(
    events: list[dict],
    *,
    wlc_diagnostics: dict[str, dict] | None = None,
    wlc_service_ap_totals: dict[str, int] | None = None,
    area_service_ap_totals: dict[str, int] | None = None,
    window_seconds: int = WINDOW_SECONDS,
) -> dict:
    """Group multi-AP anomaly observations into common-cause candidates without side effects.

    Each item in ``events`` may include:
    - ``physical_ap_id`` (str), ``ap_name`` (str), ``owner_wlc_id`` (str)
    - ``area_id`` (str), ``area_label`` (str), ``model`` (str)
    - ``symptom`` or ``symptom_group`` (str)
    - ``observed_at`` (int epoch) and/or ``reported_at`` (int epoch)
    - ``source`` ("auto" | "manual"), ``incident_id`` (str)
    - ``is_service_ap`` (bool) / ``ap_role`` (str)
    - ``cadence_seconds`` (int, optional — used to detect long-cadence unconfirmed simultaneity)
    - ``collection_gap_only`` (bool, optional)
    - ``maintenance_active`` (bool, optional)
    - ``owner_moved`` (bool, optional)
    - ``auth_or_join_failure`` (bool, optional — required for multi-WLC access concentration)
    """
    wlc_diag = wlc_diagnostics or {}
    wlc_totals = wlc_service_ap_totals or {}
    area_totals = area_service_ap_totals or {}
    win_sec = max(60, int(window_seconds))

    excluded_non_service: set[str] = set()
    by_group: dict[str, list[dict]] = defaultdict(list)

    for raw in events or ():
        if not isinstance(raw, dict):
            continue
        pid = str(raw.get("physical_ap_id") or "").strip()
        if not pid:
            continue
        if _is_non_service_ap(raw):
            excluded_non_service.add(pid)
            continue
        ts = raw.get("observed_at") if raw.get("observed_at") is not None else raw.get("reported_at")
        if ts is None:
            continue
        try:
            ts_int = int(ts)
        except (TypeError, ValueError):
            continue
        sg = classify_symptom_group(raw.get("symptom_group") or raw.get("symptom") or "")
        item = dict(raw)
        item["physical_ap_id"] = pid
        item["symptom_group"] = sg
        item["effective_ts"] = ts_int
        item["owner_wlc_id"] = str(raw.get("owner_wlc_id") or "").strip()
        item["area_id"] = str(raw.get("area_id") or "").strip()
        item["area_label"] = str(raw.get("area_label") or "").strip()
        by_group[sg].append(item)

    clusters: list[dict] = []
    individual: list[dict] = []
    collection_path_notices: list[dict] = []

    for sg in ("disconnect", "access_hang", "rf_quality"):
        items = sorted(by_group.get(sg, []), key=lambda x: x["effective_ts"])
        if not items:
            continue

        # Partition into fixed non-sliding windows anchored at the earliest unprocessed evidence timestamp
        windows: list[tuple[int, int, list[dict], list[dict]]] = []
        idx = 0
        while idx < len(items):
            t0 = items[idx]["effective_ts"]
            t_end = t0 + win_sec
            in_win = []
            while idx < len(items) and items[idx]["effective_ts"] <= t_end:
                in_win.append(items[idx])
                idx += 1
            # Peek immediate post-window events within another 5m as followup references (do not extend t_end!)
            followups = []
            j = idx
            while j < len(items) and items[j]["effective_ts"] <= t_end + win_sec:
                followups.append({
                    "physical_ap_id": items[j]["physical_ap_id"],
                    "ap_name": items[j].get("ap_name") or items[j]["physical_ap_id"],
                    "owner_wlc_id": items[j]["owner_wlc_id"],
                    "observed_at": items[j]["effective_ts"],
                    "incident_id": items[j].get("incident_id"),
                })
                j += 1
            windows.append((t0, t_end, in_win, followups))

        for t0, t_end, win_items, followups in windows:
            # Deduplicate by physical_ap_id inside the window, preserving all timestamps/sources
            ap_records: dict[str, dict] = {}
            for ev in win_items:
                pid = ev["physical_ap_id"]
                rec = ap_records.get(pid)
                if rec is None:
                    rec = {
                        "physical_ap_id": pid,
                        "ap_name": ev.get("ap_name") or pid,
                        "owner_wlc_id": ev["owner_wlc_id"],
                        "area_id": ev["area_id"],
                        "area_label": ev["area_label"],
                        "model": str(ev.get("model") or ""),
                        "first_ts": ev["effective_ts"],
                        "latest_ts": ev["effective_ts"],
                        "auto_timestamps": [],
                        "manual_timestamps": [],
                        "incident_ids": [],
                        "cadence_seconds": ev.get("cadence_seconds"),
                        "collection_gap_only": bool(ev.get("collection_gap_only")),
                        "has_real_evidence": not bool(ev.get("collection_gap_only")),
                        "maintenance_active": bool(ev.get("maintenance_active")),
                        "owner_moved": bool(ev.get("owner_moved")),
                        "auth_or_join_failure": bool(ev.get("auth_or_join_failure")) or sg == "access_hang",
                    }
                    ap_records[pid] = rec
                else:
                    rec["first_ts"] = min(rec["first_ts"], ev["effective_ts"])
                    rec["latest_ts"] = max(rec["latest_ts"], ev["effective_ts"])
                    if not ev.get("collection_gap_only"):
                        rec["has_real_evidence"] = True
                        rec["collection_gap_only"] = False
                    if ev.get("maintenance_active"):
                        rec["maintenance_active"] = True
                    if ev.get("owner_moved"):
                        rec["owner_moved"] = True
                    if ev.get("auth_or_join_failure"):
                        rec["auth_or_join_failure"] = True
                    if ev.get("cadence_seconds") and (
                        rec["cadence_seconds"] is None or ev["cadence_seconds"] > rec["cadence_seconds"]
                    ):
                        rec["cadence_seconds"] = ev["cadence_seconds"]

                src = str(ev.get("source") or "auto").lower()
                if src == "manual":
                    rec["manual_timestamps"].append(ev.get("reported_at") or ev["effective_ts"])
                else:
                    rec["auto_timestamps"].append(ev.get("observed_at") or ev["effective_ts"])
                if ev.get("incident_id") and ev["incident_id"] not in rec["incident_ids"]:
                    rec["incident_ids"].append(ev["incident_id"])

            # Cross-check WLC collection diagnostics FIRST
            for rec in ap_records.values():
                d = wlc_diag.get(rec["owner_wlc_id"]) or {}
                if d.get("collection_outage") or d.get("stale") or d.get("deferred"):
                    rec["wlc_diag_issue"] = d.get("reason") or "collection_gap"
                    if d.get("collection_outage") and not rec["manual_timestamps"] and rec["collection_gap_only"]:
                        rec["has_real_evidence"] = False
                if d.get("maintenance_active"):
                    rec["maintenance_active"] = True
                if d.get("owner_moved"):
                    rec["owner_moved"] = True

            grouped_aps: set[str] = set()

            def _emit_cluster(
                dimension: str,
                dim_key: str,
                dim_label: str,
                member_recs: list[dict],
                primary_candidate: str,
                target_total: int | None,
                extra_unconfirmed: list[str] | None = None,
            ):
                if len(member_recs) < 2:
                    return
                # Check if ALL members are purely collection-gap without real anomaly evidence
                all_collection_gap = all(
                    (not r["has_real_evidence"]) or (
                        bool(r.get("wlc_diag_issue")) and not r["manual_timestamps"] and r["collection_gap_only"]
                    )
                    for r in member_recs
                )
                wlc_dist = defaultdict(int)
                area_dist = defaultdict(int)
                for r in member_recs:
                    wlc_dist[r["owner_wlc_id"] or "WLC 미확인"] += 1
                    area_dist[r["area_label"] or "구역 미확인"] += 1
                maint_overlap = any(r["maintenance_active"] for r in member_recs)
                owner_moves = sum(1 for r in member_recs if r["owner_moved"])
                # Long cadence makes 5-minute simultaneity unconfirmable
                max_cadence = max((r["cadence_seconds"] or 0 for r in member_recs), default=0)
                simultaneity_unconfirmed = max_cadence >= (win_sec // 2) and max_cadence >= 180

                supporting = [
                    f"동일 5분 고정 창 내 고유 서비스 AP {len(member_recs)}대 관측 ({SYMPTOM_GROUPS[sg]})",
                ]
                conflicting = []
                unconfirmed = list(extra_unconfirmed or [])
                if all_collection_gap:
                    primary = "수집 경로 확인 필요"
                    supporting.append("동일 시각 WLC 수집 중단·지연·누락이 확인되며 실제 장비 이상 근거는 미확보")
                else:
                    primary = primary_candidate
                if maint_overlap:
                    conflicting.append("계획 점검 구간과 일부/전체 겹침 (점검 및 실제 이상 동시 표시)")
                if owner_moves:
                    conflicting.append(f"클러스터 owner 이동 감지 {owner_moves}건")
                if simultaneity_unconfirmed:
                    unconfirmed.append(f"수집 주기({max_cadence}초)가 길어 동시성 미확인")
                if target_total is None or target_total < len(member_recs):
                    unconfirmed.append("전체 서비스 AP 인벤토리 미확정으로 영향 비율 미산출")
                    ratio_pct = None
                else:
                    ratio_pct = round(100.0 * len(member_recs) / target_total, 1)

                cid = _cluster_id(sg, dimension, dim_key, t0)
                cluster = {
                    "cluster_id": cid,
                    "symptom_group": sg,
                    "symptom_label": SYMPTOM_GROUPS[sg],
                    "dimension": dimension,
                    "dimension_key": dim_key,
                    "dimension_label": dim_label,
                    "window_start_utc": t0,
                    "window_end_utc": t_end,
                    "first_evidence_utc": min(r["first_ts"] for r in member_recs),
                    "latest_evidence_utc": max(r["latest_ts"] for r in member_recs),
                    "comparison_anchor_utc": min(r["first_ts"] for r in member_recs),
                    "primary_candidate": primary,
                    "collection_path_check_needed": all_collection_gap,
                    "simultaneity_unconfirmed": simultaneity_unconfirmed,
                    "maintenance_overlap": maint_overlap,
                    "owner_move_count": owner_moves,
                    "affected_ap_count": len(member_recs),
                    "target_ap_count": target_total if (target_total is not None and target_total >= len(member_recs)) else None,
                    "affected_ratio_pct": ratio_pct,
                    "missing_observation_count": sum(1 for r in member_recs if r.get("wlc_diag_issue")),
                    "wlc_distribution": dict(sorted(wlc_dist.items())),
                    "area_distribution": dict(sorted(area_dist.items())),
                    "supporting_evidence": supporting,
                    "conflicting_evidence": conflicting,
                    "unconfirmed_items": unconfirmed,
                    "ap_ids": sorted(r["physical_ap_id"] for r in member_recs),
                    "incident_ids": sorted({iid for r in member_recs for iid in r["incident_ids"]}),
                    "auto_sources": sum(1 for r in member_recs if r["auto_timestamps"]),
                    "manual_sources": sum(1 for r in member_recs if r["manual_timestamps"]),
                    "followup_observations": followups[:20],
                    "read_only_view": True,
                    "bulk_action_prohibited": True,
                }
                if all_collection_gap:
                    collection_path_notices.append(cluster)
                else:
                    clusters.append(cluster)
                grouped_aps.update(r["physical_ap_id"] for r in member_recs)

            # 1) Same WLC (>= 2 unique service APs)
            by_wlc: dict[str, list[dict]] = defaultdict(list)
            for rec in ap_records.values():
                if rec["owner_wlc_id"]:
                    by_wlc[rec["owner_wlc_id"]].append(rec)
            for wid, recs in sorted(by_wlc.items()):
                if len(recs) >= 2:
                    _emit_cluster(
                        "same_wlc",
                        wid,
                        f"WLC {wid}",
                        recs,
                        "WLC 또는 수집 경로",
                        wlc_totals.get(wid),
                        extra_unconfirmed=["타 WLC 동시 이상 및 클러스터 재분배 이력 대조 필요"],
                    )

            # 2) Same verified Area (>= 2 unique service APs) — separate view, never summed with WLC scope
            by_area: dict[str, list[dict]] = defaultdict(list)
            for rec in ap_records.values():
                alabel = rec["area_label"]
                aid = rec["area_id"] or alabel
                if alabel.lower() not in UNCONFIRMED_AREA_LABELS and aid:
                    by_area[aid].append(rec)
            for aid, recs in sorted(by_area.items()):
                if len(recs) >= 2:
                    lbl = recs[0]["area_label"] or aid
                    _emit_cluster(
                        "same_area",
                        aid,
                        f"구역 {lbl}",
                        recs,
                        "구역 전원, 스위치 또는 업링크",
                        area_totals.get(aid),
                        extra_unconfirmed=["유선 스위치·전원 장비 직접 근거 미확인"],
                    )

            # 3) Multi-WLC access/auth failure concentration — STRICTLY access_hang ONLY (V141-11):
            #    >= 2 distinct WLCs with >= 2 unique service APs EACH (total >= 4 unique service APs)
            if sg == "access_hang":
                qualifying_wlcs = {
                    wid: [r for r in recs if r["auth_or_join_failure"] and r["has_real_evidence"]]
                    for wid, recs in by_wlc.items()
                }
                qualifying_wlcs = {wid: recs for wid, recs in qualifying_wlcs.items() if len(recs) >= 2}
                if len(qualifying_wlcs) >= 2:
                    combined = [r for recs in qualifying_wlcs.values() for r in recs]
                    total_target = (
                        sum(wlc_totals[w] for w in qualifying_wlcs)
                        if all(w in wlc_totals for w in qualifying_wlcs)
                        else None
                    )
                    _emit_cluster(
                        "multi_wlc_access",
                        ",".join(sorted(qualifying_wlcs.keys())),
                        f"다중 WLC 접속·인증 실패 ({len(qualifying_wlcs)}대 WLC)",
                        combined,
                        "공통 인증·네트워크 서비스",
                        total_target,
                        extra_unconfirmed=["WLC 자료만으로 외부 AAA/DHCP/DNS 장애를 확정할 수 없음"],
                    )

            # Remaining ungrouped APs stay in individual investigation path
            for pid, rec in sorted(ap_records.items()):
                if pid not in grouped_aps:
                    individual.append({
                        "physical_ap_id": pid,
                        "ap_name": rec["ap_name"],
                        "owner_wlc_id": rec["owner_wlc_id"],
                        "area_label": rec["area_label"] or "구역 미확인",
                        "symptom_group": sg,
                        "symptom_label": SYMPTOM_GROUPS[sg],
                        "first_evidence_utc": rec["first_ts"],
                        "latest_evidence_utc": rec["latest_ts"],
                        "primary_candidate": "수집 경로 확인 필요" if not rec["has_real_evidence"] else "해당 AP · 유선 연결 · RF 환경",
                        "incident_ids": rec["incident_ids"],
                        "auto_sources": len(rec["auto_timestamps"]),
                        "manual_sources": len(rec["manual_timestamps"]),
                    })

    return {
        "ok": True,
        "window_seconds": win_sec,
        "clusters": clusters,
        "collection_path_notices": collection_path_notices,
        "individual_incidents": individual,
        "excluded_non_service_aps": len(excluded_non_service),
        "legacy_common_incidents_available": hasattr(_legacy_common_incidents, "CommonIncidentTracker"),
        "note": "공통 원인 분석은 로컬 저장 자료 기반의 조사용 보기입니다. 개별 사건을 종결하거나 일괄 조사·재부팅·추가 SSH를 수행하지 않습니다.",
    }
