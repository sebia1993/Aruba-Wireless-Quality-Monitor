"""Isolated Manual Single-AP Reboot Control Engine (UI-014 §15.6–15.6.1, FIX-02, FIX-04, V141-10, Owner Decision 1).

Hard security and operational invariants:
1. Manual single service-AP trigger ONLY — no automatic trigger, no batch/group/all reboot, no scheduler hook.
2. Fixed single command template ONLY: ``apboot wired-mac <verified_wired_mac>``.
   - Rejects arbitrary strings, shell metacharacters, newlines, ``all``, ``ap-group``, or ``apboot ?`` PTY probes (V141-10).
3. Target & Owner Verification:
   - Service AP only (rejects AM/WIPS).
   - Unique wired MAC (rejects duplicates/ambiguity).
   - ``switch_ip`` from fresh ``show ap database long`` MUST match a unique registered Active MD WLC
     (rejects Standby IP, VRRP VIP, MM, unregistered IPs, stale/ambiguous owner; never auto-bypasses to MM).
   - Requires valid operator field attestation bound to ``(wlc_id, management_ip, host_key_fingerprint)``.
4. Separated Control Credentials & Direct Privileged EXEC (Owner Decision 1):
   - Dedicated short-lived control SSH session (never reuses routine read-only collection session/credentials).
   - Login prompt MUST immediately be `#` (Privileged EXEC). On `>` (User EXEC) or `enable` prompt,
     closes session immediately WITHOUT sending `enable` and blocks (`권한 부족(Privileged EXEC 필요)`).
   - On `AuthenticationException`, immediately holds all control logins (0 auto-retries).
5. Serialization & CPU Gate (V141-10):
   - Acquires target WLC routine-collection slot lock and verifies CPU < 70% before sending.
   - Sends command AT MOST ONCE, closes control SSH session immediately in ``finally``.
6. Global Single Lock, Durable Idempotency & FIX-02 Isolation:
   - Persists intent/approval/send/observation/audit in isolated ``<state_root>/control/control-ledger.db``.
   - Never auto-retries on disconnect/timeout (`OUTCOME_UNCONFIRMED` keeps global lock held until explicit operator
     confirmation + audit).
7. FIX-04 Observation Deadline & 3-Condition Early Unlock:
   - Deadline computed ONCE at send time: ``max(sent_at + 600, max(second_poll_at + grace for required commands))``.
   - Early unlock (`OBSERVED_REBOOT_COMPLETE`) ONLY when post-send observations confirm ALL THREE:
     (1) re-registered/Up,
     (2) parsed ``uptime_seconds`` decreased vs prior AND ``<= (observed_at - sent_at + clock_tolerance)``,
     (3) Radio & BSSID re-observed.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time
import uuid

from .control_credentials import ControlCredentialStore
from .control_ledger import ControlLedger, ControlLockBusy, ControlRestoreBlocked

BASE_OBSERVATION_SECONDS = 600
DEFAULT_RESPONSE_GRACE_SECONDS = 30
DEFAULT_CLOCK_TOLERANCE_SECONDS = 60
DEFAULT_APPROVAL_TTL_SECONDS = 120
DEFAULT_MAX_OBSERVATION_AGE_SECONDS = 300
CPU_PROTECTION_THRESHOLD = 70.0

_MAC_COLON = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")
_MAC_HYPHEN = re.compile(r"^[0-9a-f]{2}(?:-[0-9a-f]{2}){5}$")
_FORBIDDEN_CMD_CHARS = re.compile(r"[;&|`$><\r\n?\\]")
_NON_SERVICE_ROLES = frozenset(("am", "wips", "air-monitor", "spectrum"))


class RebootBlockedError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_wired_mac(raw: str) -> str:
    """Strictly validate and normalize wired MAC to lower-case colon format."""
    if not isinstance(raw, str):
        raise RebootBlockedError("invalid_wired_mac", "유효한 AP 유선 MAC 주소가 필요합니다.")
    s = raw.strip().lower()
    if _FORBIDDEN_CMD_CHARS.search(s) or " " in s or "\t" in s:
        raise RebootBlockedError("invalid_wired_mac", "허용되지 않은 문자가 포함된 MAC 주소입니다.")
    if s in ("all", "ap-group", "group"):
        raise RebootBlockedError("bulk_reboot_prohibited", "전체/그룹 재부팅은 금지되어 있습니다.")
    if _MAC_HYPHEN.fullmatch(s):
        s = s.replace("-", ":")
    if not _MAC_COLON.fullmatch(s):
        raise RebootBlockedError("invalid_wired_mac", "정규 유선 MAC 형식(aa:bb:cc:dd:ee:ff)이 아닙니다.")
    return s


def build_apboot_command(wired_mac: str) -> str:
    """Build the ONLY permitted single-AP reboot CLI command."""
    canonical = normalize_wired_mac(wired_mac)
    cmd = f"apboot wired-mac {canonical}"
    assert_no_forbidden_probe(cmd)
    return cmd


def assert_no_forbidden_probe(command: str) -> None:
    """Strictly forbid automatic `apboot ?` PTY probes and arbitrary commands (V141-10)."""
    if not isinstance(command, str) or "?" in command or _FORBIDDEN_CMD_CHARS.search(command):
        raise RebootBlockedError("auto_probe_or_metachar_prohibited", "자동 도움말 프로브(?) 또는 허용되지 않은 제어 명령은 금지됩니다.")
    parts = command.strip().split()
    if len(parts) != 3 or parts[0] != "apboot" or parts[1] != "wired-mac":
        raise RebootBlockedError("unsupported_command_template", "허용된 단일 AP 재부팅 명령(apboot wired-mac <MAC>)만 사용할 수 있습니다.")
    normalize_wired_mac(parts[2])


def compute_observation_deadline(
    sent_at: int,
    required_schedules: list[dict] | None = None,
    *,
    base_seconds: int = BASE_OBSERVATION_SECONDS,
    response_grace: int = DEFAULT_RESPONSE_GRACE_SECONDS,
) -> dict:
    """Compute FIX-04 observation deadline ONCE at send time.

    Ensures at least 2 scheduled routine polls for each required verification command
    (``show ap database long``, ``show ap active details``, ``show ap radio-summary``, ``show ap bss-table``).
    Never repeatedly extends after send.
    """
    sent = int(sent_at)
    base_deadline = sent + max(60, int(base_seconds))
    grace = max(0, int(response_grace))
    max_deadline = base_deadline
    reasons = []
    unschedulable = []
    command_plan = []

    for item in required_schedules or ():
        cmd = str(item.get("command") or "unknown")
        interval = item.get("interval_seconds")
        next_poll = item.get("next_poll_at")
        if interval is None or next_poll is None or int(interval) <= 0:
            unschedulable.append({"command": cmd, "reason": "schedule_unavailable"})
            continue
        iv = int(interval)
        nxt = max(sent, int(next_poll))
        # Ensure first poll strictly after sent_at, then add 1 full interval for the 2nd poll
        if nxt <= sent:
            nxt = sent + iv
        second_poll = nxt + iv
        cmd_deadline = second_poll + grace
        command_plan.append({
            "command": cmd,
            "interval_seconds": iv,
            "first_poll_at": nxt,
            "second_poll_at": second_poll,
            "deadline_at": cmd_deadline,
        })
        if cmd_deadline > max_deadline:
            max_deadline = cmd_deadline
            reasons.append(f"{cmd} 2회차 예정({iv}초 주기) + 응답 기한({grace}초)")

    return {
        "sent_at": sent,
        "base_deadline": base_deadline,
        "observation_deadline": max_deadline,
        "extended": max_deadline > base_deadline,
        "extended_reason": "; ".join(reasons) if reasons else "기본 관찰 기한(10분) 적용",
        "command_plan": command_plan,
        "unschedulable_commands": unschedulable,
    }


@dataclass(frozen=True)
class RebootTargetEvidence:
    physical_ap_id: str
    ap_name: str
    wired_mac: str
    ap_ip: str
    model: str
    ap_status: str
    is_service_ap: bool
    ap_role: str
    switch_ip: str
    standby_ip: str
    owner_wlc_id: str
    owner_management_ip: str
    owner_role: str                  # must be "MD_ACTIVE" / "MD_CONFIRMED"
    owner_host_key_fingerprint: str
    observed_at: int
    observation_generation: str
    duplicate_mac_detected: bool = False
    is_vrrp_or_standby_target: bool = False
    clients_count: int | None = None
    prior_uptime_seconds: int | None = None
    cpu_percent: float | None = None


class APRebootController:
    """End-to-end single-AP manual reboot controller backed by isolated ControlLedger."""

    def __init__(
        self,
        ledger: ControlLedger,
        credentials: ControlCredentialStore,
        *,
        clock=time.time,
        approval_ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
        max_observation_age_seconds: int = DEFAULT_MAX_OBSERVATION_AGE_SECONDS,
        clock_tolerance_seconds: int = DEFAULT_CLOCK_TOLERANCE_SECONDS,
    ):
        self.ledger = ledger
        self.credentials = credentials
        self.clock = clock
        self.approval_ttl_seconds = max(30, min(300, int(approval_ttl_seconds)))
        self.max_observation_age_seconds = max(60, int(max_observation_age_seconds))
        self.clock_tolerance_seconds = max(10, int(clock_tolerance_seconds))
        self._wlc_locks: dict[str, threading.RLock] = {}
        self._lock_guard = threading.Lock()
        self._pending_approvals: dict[str, dict] = {}

    def _slot_lock(self, wlc_id: str, external_lock=None):
        if external_lock is not None:
            return external_lock
        with self._lock_guard:
            lk = self._wlc_locks.get(wlc_id)
            if lk is None:
                lk = threading.RLock()
                self._wlc_locks[wlc_id] = lk
            return lk

    def validate_target(self, target: RebootTargetEvidence, *, now: int | None = None) -> dict:
        """Validate ALL safety prerequisites before allowing approval or execution."""
        ts = int(self.clock()) if now is None else int(now)
        canonical_mac = normalize_wired_mac(target.wired_mac)

        if not target.is_service_ap or str(target.ap_role or "").strip().lower() in _NON_SERVICE_ROLES:
            raise RebootBlockedError("non_service_ap", "AM/WIPS 등 비서비스 AP는 수동 재부팅 대상에서 제외됩니다.")
        if target.duplicate_mac_detected:
            raise RebootBlockedError("duplicate_wired_mac", "동일 유선 MAC이 중복 관측되어 대상을 확정할 수 없습니다.")
        if not target.switch_ip or not target.owner_wlc_id or not target.owner_management_ip:
            raise RebootBlockedError("owner_unconfirmed", "최신 Switch IP와 소속 Active MD WLC를 유일하게 확인할 수 없습니다.")
        if target.is_vrrp_or_standby_target or (target.standby_ip and target.switch_ip == target.standby_ip):
            raise RebootBlockedError("standby_or_vrrp_prohibited", "Standby IP·VRRP VIP 주소로는 AP 재부팅을 실행할 수 없습니다.")
        role_up = str(target.owner_role or "").upper()
        if role_up in ("MM", "MOBILITY_CONDUCTOR", "STANDBY", "UNKNOWN", "UNVERIFIED") or not role_up.startswith("MD"):
            raise RebootBlockedError("non_md_target_prohibited", "확인된 Active MD WLC에서만 직접 실행할 수 있습니다. MM 자동 우회는 금지됩니다.")
        if ts - int(target.observed_at) > self.max_observation_age_seconds:
            raise RebootBlockedError("stale_observation", "관측 자료가 오래되어 최신 owner를 확정할 수 없습니다. 재조회 후 다시 확인하세요.")
        if target.cpu_percent is not None and float(target.cpu_percent) >= CPU_PROTECTION_THRESHOLD:
            raise RebootBlockedError("wlc_cpu_protection", f"대상 WLC CPU 보호 상태({target.cpu_percent:.1f}% ≥ 70%)이므로 재부팅을 보류합니다.")

        # Field attestation check (bound to WLC ID + management IP + trusted host key)
        ok_att, att_reason, att = self.credentials.get_valid_attestation(
            wlc_id=target.owner_wlc_id,
            management_ip=target.owner_management_ip,
            host_key_fingerprint=target.owner_host_key_fingerprint,
        )
        if not ok_att:
            raise RebootBlockedError(att_reason, f"대상 WLC의 현장 지원·권한 증빙이 유효하지 않습니다({att_reason}).")

        # Verify control credentials exist and are not auth-held (without returning password!)
        self.credentials.resolve_credentials()

        # Check ledger integrity & active global reboot lock
        cont = self.ledger.verify_continuity()
        if not cont.get("ok"):
            raise RebootBlockedError("ledger_integrity_failed", "제어 원장 무결성을 확인할 수 없어 재부팅을 차단합니다.")
        active_lock = self.ledger.active_lock()
        if active_lock is not None:
            raise RebootBlockedError(
                "global_reboot_lock_held",
                f"이미 진행 중이거나 결과 미확인인 재부팅 조치({active_lock['request_id']})가 있어 동시 재부팅이 차단됩니다.",
            )

        return {
            "ok": True,
            "canonical_mac": canonical_mac,
            "command": build_apboot_command(canonical_mac),
            "attestation": att,
        }

    def prepare_approval(self, target: RebootTargetEvidence, *, actor: str, request_source: str = "ap_detail_manual") -> dict:
        """Create a short-lived server-bound approval token for the confirmation dialog."""
        if request_source != "ap_detail_manual":
            raise RebootBlockedError("manual_ap_detail_only", "수동 AP 재부팅은 AP 상세 화면의 명시적 사용자 요청으로만 허용됩니다.")
        now = int(self.clock())
        checked = self.validate_target(target, now=now)
        approval_id = f"rb-appr-{uuid.uuid4().hex[:12]}"
        intent_id = f"rb-intent-{uuid.uuid4().hex[:12]}"
        record = {
            "approval_id": approval_id,
            "intent_id": intent_id,
            "physical_ap_id": target.physical_ap_id,
            "ap_name": target.ap_name,
            "wired_mac": checked["canonical_mac"],
            "owner_wlc_id": target.owner_wlc_id,
            "owner_management_ip": target.owner_management_ip,
            "owner_host_key_fingerprint": target.owner_host_key_fingerprint,
            "switch_ip": target.switch_ip,
            "command": checked["command"],
            "observation_generation": target.observation_generation,
            "observed_at": target.observed_at,
            "prior_uptime_seconds": target.prior_uptime_seconds,
            "clients_count": target.clients_count,
            "actor": str(actor or "operator")[:128],
            "approved_at": now,
            "expires_at": now + self.approval_ttl_seconds,
            "consumed": False,
            "warning": "해당 AP의 무선 서비스가 일시 중단됩니다. 연결 단말 수는 전체 서비스 영향과 다를 수 있습니다.",
        }
        self._pending_approvals[approval_id] = record
        return dict(record)

    def execute_reboot(
        self,
        *,
        approval_id: str,
        latest_target: RebootTargetEvidence,
        actor: str,
        idempotency_key: str,
        control_session_factory,
        required_schedules: list[dict] | None = None,
        wlc_slot_lock=None,
    ) -> dict:
        """Execute ONE manual AP reboot after re-validating approval, owner, lock, and `#` Privileged EXEC prompt.

        ``control_session_factory(host, username, password, expected_fingerprint)`` must return an object
        supporting:
          - ``initial_prompt() -> str`` (or attribute ``prompt``)
          - ``send_once(command: str) -> str``
          - ``close() -> None``
        """
        now = int(self.clock())
        # Idempotency check FIRST — replay returns existing durable action with 0 extra SSH
        existing = self.ledger.get_action_by_idempotency(idempotency_key)
        if existing is not None:
            existing["idempotent_replay"] = True
            return existing

        appr = self._pending_approvals.get(approval_id)
        if appr is None:
            raise RebootBlockedError("approval_unknown", "유효한 재부팅 승인을 찾을 수 없습니다.")
        if appr["consumed"]:
            raise RebootBlockedError("approval_already_consumed", "이미 사용된 재부팅 승인입니다. 새 승인이 필요합니다.")
        if now > appr["expires_at"]:
            raise RebootBlockedError("approval_expired", "재부팅 승인 유효시간이 만료되었습니다.")
        if appr["actor"] != str(actor or "operator")[:128]:
            raise RebootBlockedError("approval_actor_mismatch", "승인 요청자와 실행자가 일치하지 않습니다.")

        # Re-validate latest target matches approval binding (prevents AP failover / host-key swap race)
        if (
            latest_target.physical_ap_id != appr["physical_ap_id"]
            or normalize_wired_mac(latest_target.wired_mac) != appr["wired_mac"]
            or latest_target.owner_wlc_id != appr["owner_wlc_id"]
            or latest_target.owner_management_ip != appr["owner_management_ip"]
            or latest_target.owner_host_key_fingerprint != appr["owner_host_key_fingerprint"]
        ):
            raise RebootBlockedError("target_or_owner_changed", "승인 이후 대상 AP 또는 owner WLC·호스트 키가 변경되어 실행을 취소합니다.")

        self.validate_target(latest_target, now=now)
        cmd = build_apboot_command(appr["wired_mac"])
        username, password = self.credentials.resolve_credentials()

        request_id = f"rb-req-{uuid.uuid4().hex[:12]}"
        # Persist intent & acquire cross-session global lock BEFORE opening SSH!
        try:
            self.ledger.record_action(
                request_id=request_id,
                intent_id=appr["intent_id"],
                approval_id=approval_id,
                idempotency_key=idempotency_key,
                ap_mac=appr["wired_mac"],
                ap_name=appr["ap_name"],
                owner_wlc_id=appr["owner_wlc_id"],
                owner_wlc_ip=appr["owner_management_ip"],
                command_scope=cmd,
                actor=appr["actor"],
                state="SENDING",
                approved_at=appr["approved_at"],
                expires_at=appr["expires_at"],
                details={
                    "physical_ap_id": appr["physical_ap_id"],
                    "prior_uptime_seconds": appr["prior_uptime_seconds"],
                    "clients_count": appr["clients_count"],
                },
                acquire_lock=True,
            )
        except (ControlLockBusy, ControlRestoreBlocked) as exc:
            raise RebootBlockedError("control_lock_or_restore_busy", str(exc)) from exc

        appr["consumed"] = True
        sent_command = False
        session = None

        # Serialize with target WLC's routine collection slot (V141-10)
        slot_lock = self._slot_lock(appr["owner_wlc_id"], external_lock=wlc_slot_lock)
        with slot_lock:
            try:
                session = control_session_factory(
                    appr["owner_management_ip"],
                    username,
                    password,
                    appr["owner_host_key_fingerprint"],
                )
                # Owner Decision 1: Verify immediate `#` (Privileged EXEC) prompt without `enable`!
                prompt = str(session.initial_prompt() if callable(getattr(session, "initial_prompt", None)) else getattr(session, "prompt", "")).strip()
                if not prompt.endswith("#") or prompt.endswith(">") or "password" in prompt.lower():
                    return self.ledger.transition_action(
                        request_id,
                        "BLOCKED",
                        actor=appr["actor"],
                        reason="권한 부족(Privileged EXEC 필요)",
                        details_update={"observed_prompt_kind": "user_exec_or_enable_required"},
                        release_lock=True,
                    )

                # Send fixed single command AT MOST ONCE
                sent_at = int(self.clock())
                deadline_info = compute_observation_deadline(sent_at, required_schedules)
                sent_command = True
                reply = str(session.send_once(cmd) or "")

                low_reply = reply.lower()
                if any(err in low_reply for err in ("invalid input", "unknown command", "not authorized", "permission denied", "% error")):
                    return self.ledger.transition_action(
                        request_id,
                        "REJECTED",
                        actor=appr["actor"],
                        reason="wlc_command_rejected",
                        sent_at=sent_at,
                        details_update={"reply_summary": reply[:160]},
                        release_lock=True,
                    )

                return self.ledger.transition_action(
                    request_id,
                    "SENT_OBSERVING",
                    actor=appr["actor"],
                    reason="command_accepted_observing_recovery",
                    sent_at=sent_at,
                    observation_deadline=deadline_info["observation_deadline"],
                    details_update={
                        "deadline_plan": deadline_info,
                        "prior_uptime_seconds": appr["prior_uptime_seconds"],
                    },
                    release_lock=False,
                )
            except Exception as exc:
                cls_name = type(exc).__name__
                is_auth_err = "Authentication" in cls_name or isinstance(exc, PermissionError)
                if is_auth_err and not sent_command:
                    # Immediately hold new control logins on AuthenticationException (0 auto-retries!)
                    self.credentials.record_auth_failure(appr["owner_wlc_id"], cls_name)
                    return self.ledger.transition_action(
                        request_id,
                        "BLOCKED",
                        actor=appr["actor"],
                        reason="control_auth_held",
                        details_update={"error_type": cls_name},
                        release_lock=True,
                    )
                if not sent_command:
                    return self.ledger.transition_action(
                        request_id,
                        "BLOCKED",
                        actor=appr["actor"],
                        reason="pre_send_transport_failed",
                        details_update={"error_type": cls_name},
                        release_lock=True,
                    )
                # Command WAS transmitted (or in-flight) when disconnect/timeout hit -> OUTCOME_UNCONFIRMED, KEEP LOCK HELD!
                return self.ledger.transition_action(
                    request_id,
                    "OUTCOME_UNCONFIRMED",
                    actor=appr["actor"],
                    reason="post_send_disconnect_or_timeout_no_retry",
                    details_update={"error_type": cls_name},
                    release_lock=False,
                )
            finally:
                # Immediately close short-lived control SSH session after response/error
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass

    def evaluate_observation(
        self,
        request_id: str,
        *,
        post_send_obs: dict | None = None,
        now: int | None = None,
    ) -> dict:
        """Evaluate FIX-04 early-unlock conditions or observation deadline expiry.

        Early unlock (`OBSERVED_REBOOT_COMPLETE`) requires ALL THREE post-send (`observed_at > sent_at`):
          1. Re-registered / Up confirmed (`ap_up is True`)
          2. Parsed `uptime_seconds` is not None AND decreased vs prior_uptime_seconds (if prior known)
             AND `uptime_seconds <= (observed_at - sent_at + clock_tolerance)`
          3. Radio & BSSID re-observed (`radio_observed is True and bssid_observed is True`)
        """
        action = self.ledger.get_action(request_id)
        if action is None:
            raise KeyError(request_id)
        if action["state"] != "SENT_OBSERVING":
            return action

        ts = int(self.clock()) if now is None else int(now)
        sent_at = int(action["sent_at"] or action["created_at"])
        deadline = int(action["observation_deadline"] or (sent_at + BASE_OBSERVATION_SECONDS))
        prior_up = (action.get("details") or {}).get("prior_uptime_seconds")

        if post_send_obs and str(post_send_obs.get("wired_mac") or "").lower() == str(action["ap_mac"]).lower():
            obs_at = int(post_send_obs.get("observed_at") or 0)
            if obs_at > sent_at:
                ap_up = bool(post_send_obs.get("ap_up"))
                uptime_s = post_send_obs.get("uptime_seconds")
                radio_ok = bool(post_send_obs.get("radio_observed"))
                bssid_ok = bool(post_send_obs.get("bssid_observed"))
                elapsed = obs_at - sent_at
                uptime_valid = (
                    uptime_s is not None
                    and isinstance(uptime_s, int)
                    and uptime_s >= 0
                    and uptime_s <= elapsed + self.clock_tolerance_seconds
                    and (prior_up is None or uptime_s < int(prior_up))
                )
                if ap_up and uptime_valid and radio_ok and bssid_ok:
                    return self.ledger.transition_action(
                        request_id,
                        "OBSERVED_REBOOT_COMPLETE",
                        actor="system_observer",
                        reason="early_unlock_all_3_criteria_verified",
                        early_completed_at=obs_at,
                        details_update={
                            "verified_observed_at": obs_at,
                            "verified_uptime_seconds": uptime_s,
                            "verified_owner_wlc_id": post_send_obs.get("owner_wlc_id") or action["owner_wlc_id"],
                        },
                        release_lock=True,
                    )

        # If observation deadline reached without all 3 criteria -> OUTCOME_UNCONFIRMED (lock stays HELD!)
        if ts >= deadline:
            return self.ledger.transition_action(
                request_id,
                "OUTCOME_UNCONFIRMED",
                actor="system_observer",
                reason="observation_deadline_expired_insufficient_evidence",
                release_lock=False,
            )

        return action

    def resolve_unconfirmed(self, request_id: str, *, actor: str, confirmation_note: str) -> dict:
        """Explicit operator confirmation + audit to release a held OUTCOME_UNCONFIRMED global lock."""
        if not isinstance(confirmation_note, str) or len(confirmation_note.strip()) < 4:
            raise ValueError("미확인 재부팅 잠금 해제 사유 및 현장 확인 내용을 입력하세요.")
        action = self.ledger.get_action(request_id)
        if action is None:
            raise KeyError(request_id)
        if action["state"] != "OUTCOME_UNCONFIRMED":
            raise ValueError(f"잠금 해제 대상 상태가 아닙니다: {action['state']}")
        return self.ledger.transition_action(
            request_id,
            "RESOLVED_OPERATOR_CONFIRMED",
            actor=str(actor or "operator")[:128],
            reason=confirmation_note.strip()[:200],
            release_lock=True,
        )
