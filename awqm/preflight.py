"""Read-only preflight inspection for scattered AWQM field-approval and service config manifests.

Inspects local configuration files only. Never initiates SSH/network connections,
never mutates state, and never emits credentials, host keys, certificate contents,
or controller IP addresses.
"""
import argparse
import json
from pathlib import Path
import sys
import time

from .ap_anchors import load_anchor_approvals
from .association_history import load_history_approvals
from .cause_candidates import load_cause_input_approvals
from .controller_resources import load_resource_approvals
from .field_validation import load_approvals
from .live_clients import load_client_approvals
from .live_ap_ports import load_port_approvals
from .live_arm_history import load_arm_approvals
from .live_client_trail import load_client_trail_approvals
from .live_cluster_peer import load_cluster_peer_approvals
from .live_monitor_ap import load_monitor_approvals
from .live_rf_summary import load_rf_approvals
from .live_neighbors import load_neighbor_approvals
from .live_radio_stats import load_stats_approvals
from .manual_jobs import load_manual_policy
from .retention import load_retention
from .service_config import default_root, load_config as load_service_config, safe_path
from .station_validation import load_station_approvals
from .web_config import load_web_config


EXPIRING_SOON_DAYS = 14
WEB_CERT_EXPIRING_DAYS = 30


def _read_raw_manifest(root: Path, rel_path: str):
    """Safely check file presence and top-level enabled flag without exposing values."""
    try:
        path = safe_path(root, rel_path)
    except (OSError, ValueError):
        return False, None, "unsafe_path"
    if not path.exists():
        return False, None, None
    try:
        if path.stat().st_size > 256_000:
            return True, None, "manifest_too_large"
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, None, "invalid_json"
    if not isinstance(doc, dict):
        return True, None, "invalid_manifest"
    return True, doc, None


def _is_explicitly_disabled(doc) -> bool:
    return isinstance(doc, dict) and doc == {"version": 1, "enabled": False}


def _safe_error_detail(exc: Exception) -> str:
    """Return a concise, path-free, secret-free description of a validation error."""
    if isinstance(exc, ValueError):
        msg = str(exc).strip().splitlines()[0][:120] if str(exc) else "invalid manifest"
        return msg
    return type(exc).__name__


def _automatic_entry(base, ready):
    # Missing optional policy describes a runtime default, never verified device evidence.
    if ready:
        base.update(status="automatic", detail="인증된 AOS 8에서 관측 조건 충족 시 자동 적용 · 현장 미검증")
        if base["id"] == "association_history":
            base["detail"] += " · 보호된 이력 키 필요"
    else:
        base.update(status="disabled", disabled_reason="dependency_inactive",
                    detail="선행 수집 설정에 따라 비활성")
    return base


def _approval_entry(
    check_id: str,
    label: str,
    rel_path: str,
    root: Path,
    cfg,
    now: int,
    loader,
    *,
    dependency_label: str | None = None,
    dependency_ready: bool = True,
    automatic_ready: bool = True,
):
    present, doc, raw_error = _read_raw_manifest(root, rel_path)
    base = {
        "id": check_id,
        "label": label,
        "file": rel_path,
        "present": present,
        "status": "missing",
        "valid": False,
        "expired": False,
        "disabled_reason": None,
        "detail": "",
        "active_controllers": 0,
        "expired_controllers": 0,
        "nearest_valid_until": None,
        "days_remaining": None,
    }
    if not present and raw_error is None:
        return _automatic_entry(base, automatic_ready), {}
    if raw_error is not None:
        base["status"] = "invalid"
        base["disabled_reason"] = raw_error
        base["detail"] = f"파일 형식 오류 ({raw_error})"
        return base, {}
    if _is_explicitly_disabled(doc):
        base["status"] = "disabled"
        base["valid"] = True
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "명시적으로 비활성화됨 (enabled=false)"
        return base, {}
    if cfg is None:
        base["status"] = "dependency_inactive"
        base["disabled_reason"] = "service_config_unavailable"
        base["detail"] = "service.json 미구성으로 검증 불가"
        return base, {}
    if not dependency_ready:
        base["status"] = "dependency_inactive"
        base["disabled_reason"] = "dependency_inactive"
        base["detail"] = f"선행 설정({dependency_label}) 비활성/만료로 적용 불가"
        return base, {}
    try:
        loaded = loader()
    except Exception as exc:
        base["status"] = "invalid"
        base["disabled_reason"] = "invalid_manifest"
        base["detail"] = f"유효성 검증 실패 ({_safe_error_detail(exc)})"
        return base, {}
    if not loaded:
        base["status"] = "disabled"
        base["valid"] = True
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "적용 대상 없음 (비활성)"
        return base, {}

    active = {}
    expired_count = 0
    active_expiries = []
    all_expiries = []
    for key, approval in loaded.items():
        valid_until = getattr(approval, "valid_until", None)
        if isinstance(valid_until, int):
            all_expiries.append(valid_until)
            if valid_until <= now:
                expired_count += 1
            else:
                active[key] = approval
                active_expiries.append(valid_until)
        else:
            active[key] = approval

    base["active_controllers"] = len(active)
    base["expired_controllers"] = expired_count
    if not active and expired_count > 0:
        nearest = max(all_expiries) if all_expiries else None
        base["status"] = "expired"
        base["valid"] = False
        base["expired"] = True
        base["disabled_reason"] = "expired"
        base["nearest_valid_until"] = nearest
        base["days_remaining"] = 0
        base["detail"] = f"설정 만료됨 (만료 대상 {expired_count}대)"
        return base, {}

    nearest = min(active_expiries) if active_expiries else None
    days_left = max(0, (nearest - now) // 86400) if nearest is not None else None
    base["nearest_valid_until"] = nearest
    base["days_remaining"] = days_left
    base["valid"] = True
    if days_left is not None and days_left <= EXPIRING_SOON_DAYS:
        base["status"] = "expiring_soon"
        base["detail"] = f"유효 (활성 {len(active)}대, 만료 임박 {days_left}일 남음)"
    else:
        base["status"] = "active"
        suffix = f", 만료 {expired_count}대" if expired_count else ""
        remain = f", 최소 잔여 {days_left}일" if days_left is not None else ""
        base["detail"] = f"유효 (활성 {len(active)}대{suffix}{remain})"
    return base, active


def _web_config_entry(root: Path, cfg, now: int):
    rel_path = "config/web.json"
    present, doc, raw_error = _read_raw_manifest(root, rel_path)
    base = {
        "id": "web_config",
        "label": "운영 HTTPS 웹 설정 (web.json)",
        "file": rel_path,
        "present": present,
        "status": "missing",
        "valid": False,
        "expired": False,
        "disabled_reason": None,
        "detail": "",
        "active_controllers": 0,
        "expired_controllers": 0,
        "nearest_valid_until": None,
        "days_remaining": None,
    }
    if not present:
        base["disabled_reason"] = "file_missing"
        base["detail"] = "web.json 없음 (HTTPS 운영 대시보드 비활성)"
        return base
    if raw_error is not None:
        base["status"] = "invalid"
        base["disabled_reason"] = raw_error
        base["detail"] = f"파일 형식 오류 ({raw_error})"
        return base
    if _is_explicitly_disabled(doc):
        base["status"] = "disabled"
        base["valid"] = True
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "명시적으로 비활성화됨 (enabled=false)"
        return base
    if cfg is None:
        base["status"] = "dependency_inactive"
        base["disabled_reason"] = "service_config_unavailable"
        base["detail"] = "service.json 미구성으로 검증 불가"
        return base
    try:
        web_cfg = load_web_config(cfg)
    except Exception as exc:
        base["status"] = "invalid"
        base["disabled_reason"] = "invalid_manifest"
        base["detail"] = f"유효성 검증 실패 ({_safe_error_detail(exc)})"
        return base
    if web_cfg is None:
        base["status"] = "disabled"
        base["valid"] = True
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "비활성"
        return base
    expires_at = web_cfg.expires_at
    base["nearest_valid_until"] = expires_at
    seconds_left = expires_at - now
    days_left = max(0, seconds_left // 86400)
    base["days_remaining"] = days_left
    if seconds_left <= 0:
        base["status"] = "expired"
        base["valid"] = False
        base["expired"] = True
        base["disabled_reason"] = "certificate_expired"
        base["detail"] = "TLS 인증서 만료됨"
        return base
    base["valid"] = True
    if days_left <= WEB_CERT_EXPIRING_DAYS:
        base["status"] = "expiring_soon"
        base["detail"] = f"유효 (TLS 인증서 만료 임박 {days_left}일 남음)"
    else:
        base["status"] = "active"
        base["detail"] = f"유효 (TLS 인증서 잔여 {days_left}일)"
    return base


def _manual_detail_entry(root: Path, cfg, *, automatic_ready):
    rel_path = "config/manual-detail.json"
    present, doc, raw_error = _read_raw_manifest(root, rel_path)
    base = {
        "id": "manual_detail",
        "label": "수동 정밀 조회 정책 (manual-detail.json)",
        "file": rel_path,
        "present": present,
        "status": "missing",
        "valid": False,
        "expired": False,
        "disabled_reason": None,
        "detail": "",
        "active_controllers": 0,
        "expired_controllers": 0,
        "nearest_valid_until": None,
        "days_remaining": None,
    }
    if not present and raw_error is None:
        return _automatic_entry(base, automatic_ready)
    if raw_error is not None:
        base["status"] = "invalid"
        base["disabled_reason"] = raw_error
        base["detail"] = f"파일 형식 오류 ({raw_error})"
        return base
    if _is_explicitly_disabled(doc):
        base["status"] = "disabled"
        base["valid"] = True
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "명시적으로 비활성화됨 (enabled=false)"
        return base
    if cfg is None:
        base["status"] = "dependency_inactive"
        base["disabled_reason"] = "service_config_unavailable"
        base["detail"] = "service.json 미구성으로 검증 불가"
        return base
    try:
        policy = load_manual_policy(cfg)
    except Exception as exc:
        base["status"] = "invalid"
        base["disabled_reason"] = "invalid_manifest"
        base["detail"] = f"유효성 검증 실패 ({_safe_error_detail(exc)})"
        return base
    base["valid"] = True
    if not policy:
        base["status"] = "disabled"
        base["disabled_reason"] = "explicitly_disabled"
        base["detail"] = "비활성"
    else:
        base["status"] = "active"
        base["detail"] = "유효 (수동 정밀 조회 활성)"
    return base


def evaluate_preflight(root, *, now=None) -> dict:
    """Inspect all field-approval & operational config files under ``root``."""
    base_root = Path(root)
    checked_at = int(time.time()) if now is None else int(now)

    service_present, _, service_raw_err = _read_raw_manifest(base_root, "config/service.json")
    cfg = None
    if not service_present:
        service_status = {
            "file": "config/service.json",
            "present": False,
            "status": "missing",
            "valid": False,
            "disabled_reason": "file_missing",
            "controller_count": 0,
            "detail": "service.json 없음 (로컬 데스크톱 단독 모드 또는 미구성)",
        }
    elif service_raw_err is not None:
        service_status = {
            "file": "config/service.json",
            "present": True,
            "status": "invalid",
            "valid": False,
            "disabled_reason": service_raw_err,
            "controller_count": 0,
            "detail": f"service.json 형식 오류 ({service_raw_err})",
        }
    else:
        try:
            cfg = load_service_config(base_root)
            service_status = {
                "file": "config/service.json",
                "present": True,
                "status": "active",
                "valid": True,
                "disabled_reason": None,
                "controller_count": len(cfg.targets),
                "detail": f"유효 (등록 WLC {len(cfg.targets)}대)",
            }
        except Exception as exc:
            service_status = {
                "file": "config/service.json",
                "present": True,
                "status": "invalid",
                "valid": False,
                "disabled_reason": "invalid_manifest",
                "controller_count": 0,
                "detail": f"service.json 유효성 검증 실패 ({_safe_error_detail(exc)})",
            }

    checks = []

    radio_entry, active_radios = _approval_entry(
        "radio_validation",
        "Radio 현장 검증 (FIELD_VALIDATION)",
        "config/radio-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_approvals(cfg, now=checked_at),
    )
    checks.append(radio_entry)
    radios_ready = bool(active_radios)
    radio_available = radios_ready or radio_entry["status"] == "automatic"

    client_entry, active_clients = _approval_entry(
        "client_validation",
        "단말 상세 설정 (client-validation.json)",
        "config/client-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_client_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(client_entry)

    checks.append(_web_config_entry(base_root, cfg, checked_at))

    neighbor_entry, _ = _approval_entry(
        "neighbor_validation",
        "RF 이웃 설정 (neighbor-validation.json)",
        "config/neighbor-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_neighbor_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(neighbor_entry)

    auto_clients = {k: v for k, v in active_clients.items() if getattr(v, "automatic", False)}
    station_entry, _ = _approval_entry(
        "station_validation",
        "Station Stats 설정 (station-validation.json)",
        "config/station-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_station_approvals(cfg, auto_clients, now=checked_at),
        dependency_label="client-validation.json(automatic=true)",
        dependency_ready=bool(auto_clients),
        automatic_ready=bool(auto_clients) or client_entry["status"] == "automatic",
    )
    checks.append(station_entry)

    resource_entry, _ = _approval_entry(
        "resource_validation",
        "컨트롤러 리소스 설정 (resource-validation.json)",
        "config/resource-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_resource_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(resource_entry)

    radio_stats_entry, _ = _approval_entry(
        "radio_stats_validation",
        "Radio Stats 설정 (radio-stats-validation.json)",
        "config/radio-stats-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_stats_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(radio_stats_entry)

    anchor_entry, _ = _approval_entry(
        "ap_anchor_validation",
        "AP 앵커 설정 (ap-anchor-validation.json)",
        "config/ap-anchor-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_anchor_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(anchor_entry)

    cause_entry, _ = _approval_entry(
        "cause_input_validation",
        "원인 후보 입력 설정 (cause-input-validation.json)",
        "config/cause-input-validation.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_cause_input_approvals(cfg, active_radios, now=checked_at),
        dependency_label="radio-validation.json",
        dependency_ready=radios_ready,
        automatic_ready=radio_available,
    )
    checks.append(cause_entry)

    for check_id, label, filename, loader in (
        ("ap_port_validation", "AP 유선 포트", "ap-port", load_port_approvals),
        ("rf_summary_validation", "RF 주변 채널", "rf-summary", load_rf_approvals),
        ("arm_history_validation", "ARM 변경 이력", "arm-history", load_arm_approvals),
        ("monitor_ap_validation", "주변 AP", "monitor-ap", load_monitor_approvals),
        ("cluster_peer_validation", "클러스터 Peer", "cluster-peer", load_cluster_peer_approvals),
        ("client_trail_validation", "단말 Trail", "client-trail", load_client_trail_approvals),
    ):
        entry, _ = _approval_entry(
            check_id, label, f"config/{filename}-validation.json", base_root, cfg, checked_at,
            lambda load=loader: load(cfg, active_radios, now=checked_at),
            dependency_label="radio-validation.json", dependency_ready=radios_ready,
            automatic_ready=radio_available,
        )
        checks.append(entry)

    retention_enabled = False
    if cfg is not None:
        try:
            retention_enabled = bool(load_retention(cfg))
        except Exception:
            retention_enabled = False
    assoc_hist_entry, _ = _approval_entry(
        "association_history",
        "단말 연결 이력 설정 (association-history.json)",
        "config/association-history.json",
        base_root,
        cfg,
        checked_at,
        lambda: load_history_approvals(cfg, active_radios, retention_enabled, now=checked_at),
        dependency_label="radio-validation.json + retention.json",
        dependency_ready=radios_ready and retention_enabled,
        automatic_ready=radio_available,
    )
    checks.append(assoc_hist_entry)

    checks.append(_manual_detail_entry(
        base_root, cfg, automatic_ready=bool(active_clients) or client_entry["status"] == "automatic",
    ))

    counts = {
        status: sum(1 for item in checks if item["status"] == status)
        for status in ("automatic", "active", "expiring_soon", "disabled", "missing", "expired", "invalid", "dependency_inactive")
    }
    has_error = (
        service_status["status"] == "invalid"
        or counts["invalid"] > 0
        or counts["expired"] > 0
        or counts["dependency_inactive"] > 0
    )
    has_warning = counts["expiring_soon"] > 0
    overall = "error" if has_error else ("warning" if has_warning else "ok")

    return {
        "checked_at": checked_at,
        "field_validated": False,
        "summary": {"overall": overall, "total": len(checks), **counts},
        "service_config": service_status,
        "checks": checks,
    }


def format_preflight_text(report: dict) -> str:
    """Format a preflight report as a concise, secret-free Korean summary table."""
    s = report["summary"]
    svc = report["service_config"]
    lines = [
        f"AWQM 수집 설정 프리플라이트 진단 (상태: {s['overall'].upper()})",
        f"- 기본 서비스 설정 [{svc['status']}]: {svc['file']} — {svc['detail']}",
        (
            f"- 수집 설정 요약: 총 {s['total']}개 "
            f"(자동 {s['automatic']}, 활성 {s['active']}, 만료임박 {s['expiring_soon']}, 비활성 {s['disabled']}, "
            f"미구성 {s['missing']}, 만료 {s['expired']}, 오류 {s['invalid']}, 선행비활성 {s['dependency_inactive']})"
        ),
        "",
    ]
    for item in report["checks"]:
        reason = f" [사유: {item['disabled_reason']}]" if item["disabled_reason"] else ""
        lines.append(f"  [{item['status']:<19}] {item['label']} ({item['file']}) — {item['detail']}{reason}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="awqm --preflight",
        description="Inspect local AWQM field-approval and service config manifests without network access.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="AWQM service/data root directory containing config/ (defaults to platform service root)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output",
    )
    args = parser.parse_args(argv)
    target_root = args.root if args.root is not None else default_root()
    report = evaluate_preflight(target_root)
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else format_preflight_text(report)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        payload = (json.dumps(report, ensure_ascii=True, indent=2) if args.as_json else text).encode(
            "utf-8", errors="replace"
        )
        buf = getattr(sys.stdout, "buffer", None)
        if buf is not None:
            buf.write(payload + b"\n")
            buf.flush()
        else:
            sys.stdout.write(payload.decode("ascii", errors="replace") + "\n")
    if report["summary"]["overall"] == "error":
        raise SystemExit(2)
    return 0


if __name__ == "__main__":
    main()
