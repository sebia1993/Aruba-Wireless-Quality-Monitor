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
import secrets
import sqlite3
from copy import deepcopy
from dataclasses import dataclass, field
from time import monotonic

from .diagnostic_view import WINDOWS, _BAND_ORDER, _quality_visible
from .incident_reports import CANDIDATES, STATES, line, time_label
from .manual_jobs import ReservationRejected
from .observations_view import _UNALIGNED_CLIENT_COUNTS, _build_physical_ap_groups
from .radio_observation_status import classify_radio_row
from .rf_quality_policy import HistoricalRFPolicy, classify_metric_level, investigation_policy
from .reporting import cell, timestamp
from .search_filters import validate_filters

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_TARGET_KINDS = frozenset(("wlc", "ap", "radio", "client"))
_MAX_WLC_RADIOS = 50
_MAX_SNAPSHOTS = 4
_SNAPSHOT_IDLE_SECONDS = 15 * 60
_INTERVALS = {"raw": "원본 측정값", "5m": "5분", "1h": "1시간"}
_RELATED_LIMIT = 50
_PRECISION_REASON_LABELS = {
    "manual_detail_disabled": "설정에서 단말 정보 추가 조회가 꺼져 있습니다.",
    "observation_unavailable": "최근 측정값을 확인할 수 없거나 수집을 일시 중지했습니다.",
    "current_attested_congestion_required": "현재 채널 사용률이 75% 이상이고 혼잡이 지속되는 Radio만 추가 조회를 예약할 수 있습니다.",
    "physical_ap_identity_unavailable": "AP의 유선 MAC 주소를 확인할 수 없어 추가 조회를 예약할 수 없습니다.",
    "client_attestation_unavailable": "단말 정보 추가 조회가 꺼져 있거나 현재 연결에서 지원되지 않습니다.",
    "collection_paused": "이 WLC의 수집을 일시 중지했습니다.",
    "eligible": "승인하면 추가 조회를 예약합니다. 실행 전 대기 순서와 CPU 부하, 재조회 가능 시간을 확인합니다.",
}


def _retention_days(resolution):
    return WINDOWS[resolution] // 86400


_METRICS = {"utilization": ("사용률", "%"), "interference": ("간섭률", "%"), "noise": ("잡음", " dBm")}
_SEVERITY = {"danger": 3, "watch": 2, "normal_reference": 1, None: 0}


def _record_metrics(sample, resolution, timeline, peaks, alerts):
    """Keep the value, time, owner and then-effective grade together.

    A lower value can be more severe under an earlier policy. Preserve the
    strongest warning independently from the absolute maximum in that case.
    """
    raw = resolution == "raw"
    at = sample["observed_at" if raw else "bucket"]
    length = {"raw": 1, "5m": 300, "1h": 3600}[resolution]
    policy = timeline.at(at, length)
    levels = {}
    values = {}
    for key in _METRICS:
        value = values[key] = sample.get(key if raw else key+"_avg")
        if value is None:
            continue
        level = levels[key] = classify_metric_level(key, value, policy=policy) if policy else None
        is_peak = key not in peaks or value > peaks[key]["value"]
        is_alert = level in ("danger", "watch") and (
            key not in alerts or (_SEVERITY[level], value) > (_SEVERITY[alerts[key]["level"]], alerts[key]["value"]))
        if is_peak or is_alert:
            point = dict(value=value, level=level, at=at, controller=sample.get("controller"),
                         band=sample.get("band"), channel=sample.get("channel"))
            if not raw:
                point["end"] = at + length
            if is_peak:
                peaks[key] = point
            if is_alert:
                alerts[key] = point
    return levels, values, policy is None


def _alert_candidates(alerts):
    result = []
    for code, metrics, caveat in (
            ("RF04", ("utilization",), "채널 사용률만으로 실제 이용 영향이나 원인을 판단할 수 없습니다."),
            ("RF07", ("interference", "noise"), "인접 AP의 측정값도 함께 확인하세요.")):
        keys = [key for key in metrics if key in alerts]
        if not keys:
            continue
        parts = []
        for key in keys:
            point = alerts[key]
            name, unit = _METRICS[key]
            when = timestamp(point["at"])
            if "end" in point:
                when += " ~ " + timestamp(point["end"]) + " 평균"
            grade = "위험" if point["level"] == "danger" else "주의"
            owner = point.get("controller") or "당시 소속 확인 불가"
            parts.append(f"{name} {point['value']:g}{unit} · {when} · {owner} · 당시 기준 {grade}")
        result.append(dict(code=code, label=CANDIDATES[code], level=max(
            (alerts[key]["level"] for key in keys), key=_SEVERITY.get), basis=" · ".join(parts),
            formal_verdict=False, caveat=caveat))
    return result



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


def _radio_order(row):
    return (-int(row.get("observed_at") or 0), row["ap_name"].casefold(),
            _BAND_ORDER.get(row["band"], 3), row["id"])


def _ap_token(view, row):
    physical = view.ap_index.get(row["id"])
    return view.token("obs-ap\0" + physical) if physical else None


def _comparison_values(row, *, include_clients):
    """The same slot may have changed bands. Keep every field tied to this observation."""
    values = {key: row.get(key) for key in ("controller", "band", "channel", "utilization", "interference", "noise")}
    count = row.get("clients")
    if include_clients and type(count) is int and 0 <= count <= (1 << 53) - 1:
        if row.get("client_count_basis") in _UNALIGNED_CLIENT_COUNTS:
            values["client_count_unconfirmed"] = True
        else:
            values["clients"] = count
    return values


def _recent_ap_measurement(row, *, available, paused, conflict, now):
    """Project only the current, identity-checked Radio. Never use a period maximum."""
    stamp = row.get("observed_at")
    if conflict:
        return {"status": "owner_unconfirmed"}
    if type(stamp) is not int or not 0 < stamp <= now:
        return {"status": "unmeasured"}
    if paused or not available or not row.get("display_fresh"):
        return {"status": "paused" if paused else "delayed", "at": stamp}
    return dict(status="observed", at=stamp, **_comparison_values(row, include_clients=True))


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
    _batch_rows=None,
    _related=None,
    _contexts=None,
    _all_wlcs=False,
    policy=None,
):
    """Analyze retained historical Radio data and overlapping Incidents without SSH or DB writes."""
    validate_filters(controller, "")
    if role not in ("operator", "admin"):
        raise ValueError("unauthorized investigation")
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
        recent = {}
        radios_in_scope = 0
        radios_truncated = False
        client_snapshot = None
        client_enabled = bool(view.client_enabled)
        clients_on_target = []

        if target_kind == "wlc":
            matching = (_batch_rows if _batch_rows is not None else
                        sorted((r for r in view.rows if r["controller"] == target_id), key=_radio_order))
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
                if source == "desktop" and report_at is not None:
                    # Use the same scoped snapshot and freshness rules as AP detail.
                    # A name match, or a reading from another WLC, is insufficient.
                    recent = {
                        row["id"]: _recent_ap_measurement(
                            row, available=available, paused=meta.get("paused"), now=now,
                            conflict=ap.get("_client_owner_conflict") or row["controller"] != ap["controller"],
                        )
                        for row in selected_rows if _ap_token(view, row) == target_id
                    }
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
        physical_tokens = {row["id"]: _ap_token(view, row) for row in selected_rows}
        physical_ids = {r["id"]: view.ap_index.get(r["id"]) for r in selected_rows}
        if source == "desktop" and target_kind == "wlc" and report_at is not None:
            owners = {}
            for r in view.rows:
                if r["freshness"] == "observed":
                    owners.setdefault(view.ap_index.get(r["id"]), set()).add(r["controller"])
            for row in selected_rows:
                identity = physical_ids[row["id"]]
                if not identity:
                    continue
                state = classify_radio_row(
                    row, now=now, strict_fresh=available and row["freshness"] == "observed",
                    publication_state=pub_state, controller_state=ctrl_map.get(row["controller"]),
                    attested=_quality_visible(row, not available, now))
                recent[row["id"]] = _recent_ap_measurement(
                    {**row, **state}, available=available, paused=meta.get("paused"), now=now,
                    conflict=identity in getattr(view, "outside_owner_conflicts", ()) or
                    bool(owners.get(identity, set()) - {row["controller"]}))

    # Read retained SQLite history for each resolved Radio (read-only, zero SSH).
    raw = resolution == "raw"
    timeline = HistoricalRFPolicy(policy)
    time_field = "observed_at" if raw else "bucket"
    radio_findings = []
    total_samples = 0
    total_valid_samples = 0
    total_valid_known = not raw
    all_first = []
    all_last = []
    all_sources = set()
    all_contexts = set() if _contexts is None else _contexts
    history_basis = getattr(view, "history_basis", "recorded_controller" if raw else "current_membership")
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
        physical = physical_ids[row["id"]]
        multi_owner = bool(physical and getattr(view, "history_windows", None) is not None
                           and (_all_wlcs or (target_kind == "ap" and not controller)))
        history_controller = "" if multi_owner else row["controller"] if recent else controller
        hist = view.history(row["id"], start, end, resolution, controller=history_controller if raw else "",
                            expected_physical=physical if multi_owner or source == "desktop" else None,
                            include_radio_clients=source == "desktop" and report_at is not None)
        h_rows = hist["rows"]
        if hist.get("history_basis") == "membership_unconfirmed":
            history_basis = "membership_unconfirmed"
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
        peaks, alerts = {}, {}
        period_owners = set()
        period_bands = set()
        period_names = {}
        current_name_in_period = False
        policy_unknown = 0
        peak_at = None
        peak_score = -1

        # Project at most three samples per Radio, from the same scoped read
        # as the report. An observation exactly at the report time is distinct.
        nearest = {}
        for sample in h_rows:
            levels, values, unknown = _record_metrics(sample, resolution, timeline, peaks, alerts)
            # Only names from the authorized raw window and this verified
            # physical AP can describe a rename. Never infer one from rollups.
            if raw and physical and source == "desktop" and sample.get("ap_name"):
                name = sample["ap_name"]
                if name == row["ap_name"]:
                    current_name_in_period = True
                else:
                    period_names[name] = sample["observed_at"]
                    for point in (*peaks.values(), *alerts.values()):
                        if point["at"] == sample["observed_at"]:
                            point["ap_name"] = name
            policy_unknown += int(unknown)
            if raw and sample.get("controller"):
                period_owners.add(sample["controller"])
            if sample.get("band"):
                period_bands.add(sample["band"])
            if report_at is not None:
                at = sample["observed_at"]
                side = "before" if at < report_at else "after" if at > report_at else "at"
                if side not in nearest or abs(at-report_at) < abs(nearest[side]["at"]-report_at):
                    nearest[side] = dict(offset=side, at=at, levels=levels, policy_unknown=unknown,
                                         **_comparison_values(sample, include_clients=source == "desktop"))
                    if sample.get("ap_name") in period_names:
                        nearest[side]["ap_name"] = sample["ap_name"]
                    current = recent.get(row["id"])
                    if current and current.get("status") == "observed" and current["at"] == at:
                        # One timestamp cannot be stronger evidence in one row
                        # than the other (including legacy/mismatched receipts).
                        if nearest[side].get("client_count_unconfirmed") or current.get("client_count_unconfirmed"):
                            for point in (nearest[side],current):
                                point.pop("clients",None)
                                point["client_count_unconfirmed"] = True
            if sample.get("source"):
                all_sources.add(sample["source"])
            if sample.get("context_id"):
                all_contexts.add(sample["context_id"])
            missing = len(levels) != len(_METRICS)
            if missing:
                incomplete_samples += 1
                any_incomplete = True
            if "danger" in levels.values():
                danger_samples += 1
                score = (values["utilization"] or 0) + (values["interference"] or 0) * 2
                if score > peak_score:
                    peak_score = score
                    peak_at = sample.get(time_field)
            elif "watch" in levels.values():
                watch_samples += 1
                if peak_score < 0:
                    peak_at = sample.get(time_field)
            elif not missing and not unknown:
                normal_samples += 1

        candidates = _alert_candidates(alerts)
        withheld = []
        if policy_unknown:
            withheld.append("일부 측정값은 당시 기준 미확인으로 판정에서 제외했습니다.")
        if hist.get("identity_mismatch"):
            withheld.append("당시 물리 AP를 확인할 수 없는 기록은 제외했습니다.")
        if not h_rows:
            finding_status = "unmeasured"
        elif danger_samples > 0:
            finding_status = "danger"
        elif watch_samples > 0:
            finding_status = "watch"
        elif incomplete_samples > 0:
            finding_status = "incomplete"
            withheld.append("일부 무선 지표를 측정하지 못해 전체 상태를 판단할 수 없습니다.")
        elif policy_unknown:
            finding_status = "policy_unconfirmed"
        elif hist.get("identity_mismatch") or hist["truncated"]:
            finding_status = "partial"
        else:
            finding_status = "normal_reference"

        if not assessed:
            withheld.append("현재 품질을 평가할 수 없어 저장된 측정값만 표시합니다.")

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
            "physical_ap_id": physical_tokens[row["id"]],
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
            "max_utilization": peaks.get("utilization", {}).get("value"),
            "max_interference": peaks.get("interference", {}).get("value"),
            "worst_noise": peaks.get("noise", {}).get("value"),
            "metric_peaks": peaks,
            "metric_alerts": alerts,
            "period_controllers": sorted(period_owners),
            "period_bands": sorted(period_bands),
            **({"previous_ap_names": sorted(period_names, key=period_names.get, reverse=True)[:3],
                "more_ap_names": len(period_names) > 3,
                "multiple_period_names": current_name_in_period or len(period_names) > 1} if period_names else {}),
            # Keep the export's latest channel inside this authorized window.
            "period_latest_channel": h_rows[-1].get("channel") if h_rows else None,
            "policy_unknown_samples": policy_unknown,
            "identity_mismatch": bool(hist.get("identity_mismatch")),
            "history_basis": hist.get("history_basis", history_basis),
            "first_at": cov.get("first_at"),
            "last_at": cov.get("last_at"),
            "peak_at": peak_at,
            **({"report_samples": sorted(nearest.values(), key=lambda p:p["at"])}
               if report_at is not None else {}),
            **({"recent": recent[row["id"]]} if row["id"] in recent else {}),
            "truncated": bool(hist["truncated"]),
            "candidates": candidates,
            "withheld": withheld,
            "precision": precision,
        })

    # This is a separate, WLC-wide query even when history is read in batches.
    related_incidents, related_total = [], None
    if _related is not None:
        related_incidents, related_total = _related
    elif view.incidents is not None and target_info["controller"] and (target_kind == "wlc" or radio_ids):
        try:
            inc_page = view.incident_list(
                1, "all", start, end, size=_RELATED_LIMIT,
                controller=target_info["controller"], band=target_info["band"] or "",
                radio_ids=None if target_kind == "wlc" else radio_ids,
            )
        except (sqlite3.Error, OSError, RuntimeError):
            # Missing RF records must not prevent viewing real historical measurements.
            inc_page = {}
        if getattr(view, "history_basis", None) != "membership_unconfirmed":
            related_total = inc_page.get("total")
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

    report = {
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
            "radios_with_history": sum(item["observed_samples"] > 0 for item in radio_findings),
            "history_basis": history_basis,
            "related_incidents_total": related_total,
            "related_incidents_truncated": related_total is not None and related_total > len(related_incidents),
            "incomplete_metrics": any_incomplete,
            "policy_unconfirmed": any(f["policy_unknown_samples"] for f in radio_findings),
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
    }
    report["missing_and_limits"] = _limitations(report)
    return report


def _limitations(report):
    target, cov = report["target"], report["coverage"]
    notes = []
    if not target["resolved"] and target["kind"] == "client":
        notes.append("현재 확인할 수 없는 단말입니다. 과거 단말별 기록은 복원할 수 없습니다.")
    elif not cov["radios_in_scope"]:
        notes.append("현재 선택한 범위에서 조회할 수 있는 Radio가 없습니다.")
    elif cov["history_basis"] == "membership_unconfirmed":
        notes.append("해당 기간의 WLC 소속을 확인할 수 없어 측정값을 표시하지 않습니다.")
    elif not cov["has_stored_history"]:
        notes.append("조회한 Radio에 이 기간과 자료 집계 간격으로 저장된 측정값이 없습니다. 수집 여부와 보관 기간을 확인하세요.")
    if cov["radios_truncated"]:
        notes.append(f"전체 Radio {cov['radios_in_scope']}개 중 {cov['radios_analyzed']}개를 조회했습니다. 나머지는 개별 AP로 조회하세요.")
    if cov["history_truncated"]:
        notes.append("일부 Radio는 저장값이 조회 한도를 넘어 일부만 표시합니다. 기간을 줄여 다시 조회하세요.")
    if cov["policy_unconfirmed"]:
        notes.append("당시 기준 미확인 · 적용 기준이 남아 있지 않거나 집계 중 기준이 바뀐 값은 판정에서 제외합니다.")
    if cov["incomplete_metrics"]:
        notes.append("일부 지표 미측정은 주의·위험과 동시에 표시될 수 있습니다. 같은 측정값을 중복해서 더하지 마세요.")
    if cov["related_incidents_total"] is None:
        notes.append("같은 기간의 무선 위험 기록 건수를 확인할 수 없습니다.")
    elif cov["related_incidents_truncated"]:
        notes.append(f"같은 기간의 무선 위험 기록 {cov['related_incidents_total']}건 중 {_RELATED_LIMIT}건만 표시합니다. Radio 조회 수와 별개입니다.")
    if cov["complete_days_only"]:
        notes.append("5분·1시간 집계는 하루가 끝난 뒤 집계를 마친 자료만 표시합니다.")
        if target["controller"] and cov["history_basis"] != "membership_unconfirmed":
            notes.append("현재 선택한 WLC의 Radio 기준입니다. 과거 집계에는 WLC 정보가 없어 소속 변경 전 자료가 포함될 수 있습니다.")
    notes.extend((
        "저장된 자료로 분석한 결과입니다. 실제 이용 영향과 원인은 현장에서 확인해야 합니다.",
        "측정값이 없는 구간은 정상 여부나 복구 여부를 판단할 수 없습니다.",
        "과거 단말별 기록과 단말별 무선 사용 시간은 저장하지 않습니다.",
    ))
    return notes


class InvestigationChanged(ValueError):
    """A continuation or export can no longer prove the original authorized scope."""


@dataclass
class _Investigation:
    radios: tuple
    pages: dict = field(default_factory=dict)
    contexts: set = field(default_factory=set)

    @property
    def total(self):
        return max(1, (len(self.radios) + _MAX_WLC_RADIOS - 1) // _MAX_WLC_RADIOS)

    def result(self, token, index):
        """Only the requested page goes over the wire. An export uses all completed pages."""
        parts = [self.pages[i] for i in sorted(self.pages)]
        complete = len(parts) == self.total
        if index is None and not complete:
            raise InvestigationChanged
        report = dict(parts[0])
        coverage = [part["coverage"] for part in parts]
        cov = report["coverage"] = dict(coverage[0])
        cov.update(radios_in_scope=len(self.radios), context_count=len(self.contexts),
                   sources=sorted({s for c in coverage for s in c["sources"]}))
        for key in ("total_samples", "valid_samples", "radios_analyzed", "radios_with_history"):
            if cov[key] is not None:
                cov[key] = sum(c[key] for c in coverage)
        for key in ("history_truncated", "has_stored_history", "incomplete_metrics", "policy_unconfirmed"):
            cov[key] = any(c[key] for c in coverage)
        for key, choose in (("first_at", min), ("last_at", max)):
            stamp = cov[key] = choose((c[key] for c in coverage if c[key] is not None), default=None)
            cov[key + "_kst"] = timestamp(stamp) if stamp is not None else "미확인"
        states = {p["validation_state"]["field_quality"] for p in parts}
        quality = next(q for q in ("attested_present", "aos8_observed", "unattested_or_expired") if q in states)
        report["validation_state"] = dict(report["validation_state"], field_quality=quality)
        for key in ("findings", "precision_targets"):
            report[key] = (self.pages[index][key] if index is not None else
                           [item for part in parts for item in part[key]])
        report["missing_and_limits"] = _limitations(report)
        if index is None:
            return report
        report["batch"] = dict(snapshot=token, index=index, total=self.total, complete=complete)
        return deepcopy(report)


@dataclass
class _InvestigationSet:
    """One cache entry per user query, including when it spans many WLCs."""
    binding: tuple
    scans: dict
    policy: object
    expires: float = 0

    def result(self, token, controller, index):
        if index is None and any(len(scan.pages) != scan.total for scan in self.scans.values()):
            raise InvestigationChanged
        report = self.scans[controller].result(token, index)
        if index == 1:
            report["batch"]["controllers"] = sorted(self.scans)
        return report


def _binding(view, args, owner, all_wlcs):
    scope = getattr(view, "observation_scope", None)
    identity = None
    if scope:
        if scope.problem or args["target_id"] not in scope.slots:
            raise InvestigationChanged
        identity = (scope.mode, scope.configured, scope.observed, scope.management_area, scope.slots)
    # A normal collector refresh advances "now". Compare only authorization
    # intervals inside this query's historical window. A multi-WLC token
    # freezes permissions for every member, including when retrying one.
    windows = getattr(view, "history_windows", None)
    start, end = args["start"], args["end"]
    allowed = None if windows is None else tuple(sorted(
        (slot, max(start, lo), min(end, hi)) for slot, lo, hi in windows
        if (all_wlcs or slot == args["target_id"]) and lo < end and start < hi))
    bound = {**args, "target_id": None} if all_wlcs else args
    return owner, identity, allowed, tuple(sorted(bound.items()))


def investigation_query(view, query, *, source, role, manual_available, owner=None, exporting=False, policy_reference=None):
    """Validate the same query for a single read, a WLC continuation, or a report."""
    args = dict(target_kind=query["target_kind"], target_id=query["target_id"],
                controller=query.get("controller", ""), start=int(query["start"]), end=int(query["end"]),
                report_at=int(query["report_at"]) if "report_at" in query else None,
                resolution=query.get("resolution", "raw"), source=source, role=role)
    all_wlcs = "all_wlcs" in query
    if all_wlcs and (query["all_wlcs"] != "1" or args["controller"] or
                     not getattr(view, "observation_scope", None) or
                     ("batch" not in query and "snapshot" not in query)):
        raise ValueError("invalid all-WLC scope")
    policy = (investigation_policy(view.store, policy_reference())
              if callable(policy_reference) and not query.get("snapshot") else None)
    if "batch" not in query and "snapshot" not in query:
        return run_manual_investigation(view, manual_available=manual_available, policy=policy, **args)

    token, number = query.get("snapshot"), query.get("batch")
    if (args["target_kind"] != "wlc" or role not in ("operator", "admin")
            or (token is not None and not _HEX32.fullmatch(token))
            or (number is not None and not re.fullmatch(r"[1-9][0-9]{0,6}", number))
            or exporting != (number is None) or (not token and number != "1")):
        raise ValueError("invalid investigation continuation")
    index = int(number) if number else None
    controller = args["target_id"]
    validate_filters(controller)
    if not controller or (args["controller"] and args["controller"] != controller):
        raise ValueError("invalid investigation controller")
    if all_wlcs and args["resolution"] == "raw" and getattr(view, "history_windows", None) is None:
        # bind_scope creates a request-local copy. Even a default all-WLC
        # request must exclude unregistered controllers from moved APs.
        scope = view.observation_scope
        view.history_windows = tuple((slot, 0, scope.at + 1) for slot in scope.slots)
        view.history_basis = "recorded_controller"
    binding = _binding(view, args, owner, all_wlcs)
    cache = view.investigation_snapshots
    with view.lock:
        for stale in [key for key, entry in cache.items() if entry.expires <= monotonic()]:
            del cache[stale]
        rows = {r["id"]: r for r in view.rows if r["controller"] == controller}
        if token:
            group = cache.get(token)
            if group is None or group.binding != binding or controller not in group.scans:
                raise InvestigationChanged
        else:
            # Never take an unverified controller roster from the browser.
            slots = view.observation_scope.slots if all_wlcs else (controller,)
            by_slot = {slot: [] for slot in slots}
            for row in view.rows:
                if row["controller"] in by_slot:
                    by_slot[row["controller"]].append(row)
            group = _InvestigationSet(binding, {
                slot: _Investigation(tuple(r["id"] for r in sorted(items, key=_radio_order)))
                for slot, items in by_slot.items()
            }, policy)
        scan = group.scans[controller]
        if any(key not in rows for key in scan.radios):
            raise InvestigationChanged
        if exporting or index in scan.pages:
            return group.result(token, controller, index)
        if index > scan.total or (index != 1 and not scan.pages):
            raise ValueError("invalid investigation batch")
        offset = (index - 1) * _MAX_WLC_RADIOS
        selected = [rows[rid] for rid in scan.radios[offset:offset + _MAX_WLC_RADIOS]]
        first = scan.pages.get(1)
        related = (first["related_incidents"], first["coverage"]["related_incidents_total"]) if first else None

    # Do not hold the publication lock during SQLite reads. A failed batch
    # contributes neither rows nor counters, and can be retried independently.
    contexts = set()
    page = run_manual_investigation(view, **args, manual_available=manual_available,
                                    policy=group.policy, _all_wlcs=all_wlcs,
                                    _batch_rows=selected, _related=related, _contexts=contexts)
    with view.lock:
        if token:
            if cache.get(token) is not group:
                raise InvestigationChanged
        else:
            token = secrets.token_hex(16)
            if len(cache) >= _MAX_SNAPSHOTS:
                del cache[min(cache, key=lambda key: cache[key].expires)]
            cache[token] = group
        if index not in scan.pages:
            scan.pages[index] = page
            scan.contexts.update(contexts)
        group.expires = monotonic() + _SNAPSHOT_IDLE_SECONDS
        return group.result(token, controller, index)


_FINDING_STATUS_LABELS = {
    "danger": "위험 기준 도달",
    "watch": "주의 기준 도달",
    "incomplete": "일부 지표 미측정",
    "policy_unconfirmed": "당시 기준 미확인",
    "partial": "일부 기록만 확인",
    "normal_reference": "기준 이내",
    "unmeasured": "저장된 측정값 없음",
}


def _finding_label(item, cov):
    if cov["history_basis"] == "membership_unconfirmed":
        return "당시 WLC 소속 확인 불가"
    label = _FINDING_STATUS_LABELS[item["status"]]
    if item["incomplete_samples"] and item["status"] != "incomplete":
        label += " · 일부 지표 미측정"
    if item["policy_unknown_samples"] and item["status"] != "policy_unconfirmed":
        label += " · 당시 기준 미확인"
    return label


def _related_label(report):
    total = report["coverage"]["related_incidents_total"]
    if total is None:
        return "집계 확인 불가"
    if total > _RELATED_LIMIT:
        return f"총 {total}건 중 {_RELATED_LIMIT}건 표시"
    return f"{total}건"


def _period_ap_label(item, sample=None):
    current = item["ap_name"]
    if sample is not None:
        previous = sample.get("ap_name")
    else:
        previous = " / ".join(item.get("previous_ap_names", ()))
        if item.get("more_ap_names"):
            previous += " 외"
    return f"당시 {previous} · 현재 {current}" if previous else current


def _time_points(report):
    """Project the very same three observations as the screen, never station identities."""
    labels = {"before": "발생 전", "at": "발생 시각", "after": "발생 후"}
    for item in report["findings"]:
        for sample in item.get("report_samples", ()):
            values = [sample.get(k) for k in ("channel", "clients", "utilization", "interference", "noise")]
            if sample.get("client_count_unconfirmed"):
                values[1] = "확인 불가"
            yield (_period_ap_label(item, sample), sample.get("controller") or "미확인", sample.get("band") or "미확인",
                   labels[sample["offset"]], timestamp(sample["at"]),
                   *("미측정" if v is None else v for v in values))


def _peak_text(item, key):
    point = item["metric_peaks"].get(key)
    if not point:
        return "미측정"
    grade = _FINDING_STATUS_LABELS.get(point["level"], "당시 기준 미확인")
    when = timestamp(point["at"])
    if "end" in point:
        when += " ~ " + timestamp(point["end"]) + " 평균"
    owner = point["controller"] or "당시 소속 확인 불가"
    band = point.get("band") or "대역 미확인"
    channel = f" CH {point['channel']}" if point.get("channel") is not None else ""
    name = f" · 당시 {point['ap_name']}" if point.get("ap_name") else ""
    return f"{point['value']:g}{_METRICS[key][1]} · {when} · {band}{channel} · {owner} · {grade}{name}"


def manual_investigation_csv(report):
    out = io.StringIO()
    w = csv.writer(out)
    t = report["target"]
    win = report["window"]
    cov = report["coverage"]
    w.writerow(["section", "field", "value"])
    for k, v in (
        ("notice", "시간대별 조회 · 저장된 자료로 분석한 결과입니다. 실제 이용 영향과 원인은 현장에서 확인해야 합니다."),
        ("target_kind", t["kind"]),
        ("target_label", t["label"]),
        ("controller", t["controller"] or "미확인"),
        ("window_kst", f"{win['start_kst']} ~ {win['end_kst']}"),
        ("resolution", f"{win['resolution']} (최대 보존 {win['max_retention_days']}일)"),
        ("interval_label", _INTERVALS[win["resolution"]]),
        ("radios_analyzed", f"{cov['radios_analyzed']} / {cov['radios_in_scope']}"),
        ("radios_with_history", cov["radios_with_history"]),
        ("related_incidents", _related_label(report)),
        ("total_samples", cov["total_samples"]),
        ("data_range_kst", f"{cov['first_at_kst']} ~ {cov['last_at_kst']}"),
        ("sources", ", ".join(cov["sources"]) or "미확인"),
        ("formal_incident_created", "false"),
        ("historical_client_data_retained", "false"),
        ("extra_ssh_triggered", "false"),
    ):
        w.writerow(["summary", k, cell(v)])
    if "report_at" in win:
        w.writerow(["summary", "report_at_kst", timestamp(win["report_at"])])
    for idx, note in enumerate(report["missing_and_limits"], 1):
        w.writerow(["limits", f"limit_{idx}", cell(note)])

    w.writerow([])
    w.writerow([
        "ap_name", "period_controllers", "band", "latest_channel", "status", "samples",
        "danger_samples", "watch_samples", "incomplete_samples",
        "max_utilization_pct", "max_interference_pct", "worst_noise_dbm",
        "metric_peaks_kst", "reference_candidates", "precision_eligible", "precision_reason",
    ])
    for item in report["findings"]:
        cand_text = " · ".join(f"{c['label']} ({c['basis']})" for c in item["candidates"]) or "해당 없음"
        w.writerow([
            cell(_period_ap_label(item)),
            cell(" / ".join(item["period_controllers"]) or "미확인"),
            cell(" / ".join(item["period_bands"]) or "미확인"),
            cell(item["period_latest_channel"] if item["period_latest_channel"] is not None else "미확인"),
            cell(_finding_label(item, cov)),
            item["samples"],
            item["danger_samples"],
            item["watch_samples"],
            item["incomplete_samples"],
            cell(item["max_utilization"] if item["max_utilization"] is not None else "미측정"),
            cell(item["max_interference"] if item["max_interference"] is not None else "미측정"),
            cell(item["worst_noise"] if item["worst_noise"] is not None else "미측정"),
            cell(" / ".join(f"{name} {_peak_text(item, key)}" for key, (name, _) in _METRICS.items())),
            cell(cand_text),
            "yes" if item["precision"]["eligible"] else "no",
            cell(item["precision"]["reason_label"]),
        ])

    if "report_at" in win:
        w.writerow([])
        w.writerow(["ap_name", "controller", "band", "offset", "at_kst", "channel", "radio_clients",
                    "utilization_pct", "interference_pct", "noise_dbm"])
        for point in _time_points(report):
            w.writerow([cell(v) for v in point])
    w.writerow([])
    w.writerow(["related_incident_id", "ap_name", "controller", "band", "first_at_kst", "last_at_kst", "display_state", "candidates"])
    if not report["related_incidents"]:
        w.writerow(["", "", "", "", "", "", _related_label(report), ""])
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
                _period_ap_label(item),
                " / ".join(item["period_controllers"]) or "미확인",
                " / ".join(item["period_bands"]) or "미확인",
                item["period_latest_channel"] if item["period_latest_channel"] is not None else "미확인",
                _finding_label(item, cov),
                f"{item['samples']} (위험 {item['danger_samples']} / 주의 {item['watch_samples']} / 일부 미측정 {item['incomplete_samples']})",
                *(_peak_text(item, key) for key in _METRICS),
                " · ".join(c["basis"] for c in item["candidates"]) or "해당 없음",
                ("승인 후 예약 가능" if item["precision"]["eligible"] else item["precision"]["reason_label"]),
            )
        )
        + "</tr>"
        for item in report["findings"]
    ) or '<tr><td colspan="11">조회할 Radio가 없습니다.</td></tr>'

    comparison = ""
    if "report_at" in win:
        points = "".join("<tr>" + "".join(f"<td>{e(line(v))}</td>" for v in point) + "</tr>"
                         for point in _time_points(report))
        comparison = (
            f"<h2>발생 시각 {e(timestamp(win['report_at']))} 전후 측정값</h2>"
            "<p>각 Radio에서 발생 시각에 가장 가까운 값입니다. 단말 수는 해당 Radio에서 측정한 수입니다. "
            "확인 불가는 해당 시각의 대역별 단말 수를 확인할 수 없다는 뜻입니다.</p>"
            "<table><thead><tr><th>AP</th><th>WLC</th><th>대역</th><th>구간</th><th>측정 시각 KST</th>"
            "<th>채널</th><th>단말 수</th><th>사용률 %</th><th>간섭률 %</th><th>잡음 dBm</th></tr></thead>"
            f"<tbody>{points}</tbody></table>" if points else
            f"<p>발생 시각 {e(timestamp(win['report_at']))} 전후에 표시할 측정값이 없습니다.</p>"
        )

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
    ) or f'<tr><td colspan="8">{_related_label(report)}</td></tr>'

    return (
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'>"
        "<title>AWQM 시간대별 조회 보고서</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:24px;color:#111;line-height:1.5}"
        "table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}"
        "th,td{border:1px solid #bbb;padding:6px 8px;text-align:left}th{background:#f2f5f7}"
        ".warn{border-left:4px solid #9a5b00;padding:8px 12px;background:#fff8eb}</style></head><body>"
        f"<h1>AWQM 시간대별 조회 보고서 · {e(line(t['label']))}</h1>"
        "<div class='warn'>이 조회로 장애 기록을 만들거나 장비에 추가로 접속하지 않았습니다.</div>"
        "<h2>조회 범위</h2><ul>"
        f"<li>WLC {e(line(t['controller'] or '미확인'))}</li>"
        f"<li>조회 기간 (KST) {e(win['start_kst'])} ~ {e(win['end_kst'])} (종료 시각 제외)</li>"
        f"<li>자료 집계 간격 {_INTERVALS[win['resolution']]} · 최대 보관 {win['max_retention_days']}일</li>"
        f"<li>Radio {cov['radios_in_scope']}개 중 {cov['radios_analyzed']}개 조회 · 저장값이 있는 Radio {cov['radios_with_history']}개</li>"
        f"<li>저장된 측정값 {cov['total_samples']}건 · 측정 기간 {e(cov['first_at_kst'])} ~ {e(cov['last_at_kst'])}</li>"
        f"<li>자료 출처 {e(', '.join(cov['sources']) or '미확인')}</li>"
        f"<li>같은 기간의 무선 위험 기록 {_related_label(report)}</li>"
        "</ul>"
        f"<h2>결과를 읽을 때</h2><ul>{limits_li}</ul>{comparison}"
        "<h2>Radio별 무선 품질</h2>"
        "<table><thead><tr><th>AP</th><th>당시 WLC</th><th>당시 대역</th><th>기간 내 마지막 채널</th><th>무선 지표</th><th>조회한 자료 수</th>"
        "<th>최대 사용률 · KST</th><th>최대 간섭률 · KST</th><th>최대 잡음 · KST</th><th>판단 근거</th><th>단말 정보 추가 조회</th></tr></thead>"
        f"<tbody>{finding_rows}</tbody></table>"
        "<h2>같은 기간의 무선 위험 기록</h2>"
        "<table><thead><tr><th>이력 ID</th><th>AP</th><th>WLC</th><th>대역</th><th>최초 관측</th><th>마지막 관측</th><th>상태</th><th>후보</th></tr></thead>"
        f"<tbody>{inc_rows}</tbody></table></body></html>"
    ).encode("utf-8")
