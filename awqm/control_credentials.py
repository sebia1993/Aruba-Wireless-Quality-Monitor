"""Separated Control Credentials & Operator Field Attestation Store (UI-014 §15.6, Owner Decision 1, V141-09/10).

Strict isolation boundaries:
- Completely separate from routine read-only WLC collection accounts/sessions (`device_profiles.py`).
- Owner Decision 1: ONLY accounts that enter `#` (Privileged EXEC) directly upon SSH login are permitted;
  separate `enable` password input, storage, or escalation is strictly prohibited and rejected.
- Storage policy matches AGENTS.md: default is in-memory session storage (`remember=False`);
  opt-in persistence uses Windows user DPAPI on Desktop or service-account protected storage + ACL on Service.
- Control credentials are NEVER exported in general settings/policy backups and NEVER written to logs/audit.
- AAA lockout guard: any SSH `AuthenticationException` immediately holds all new control logins
  (`auth_held=True`, 0 auto-retries) until operator re-verifies credentials.
- Field Attestations (V141-10): recorded after the operator manually verifies `apboot wired-mac <mac>` support
  and Privileged EXEC in an external SSH terminal (AWQM NEVER sends automatic `apboot ?` PTY probes!).
  Bound to `(wlc_id, management_ip, host_key_fingerprint)` and automatically invalidated if host key or IP changes.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import threading
import time

from .fs_safe import atomic_write_text
from .service_config import safe_path

CONTROL_CRED_DESKTOP = "secrets/control-cred-desktop.json"
CONTROL_CRED_SERVICE = "secrets/control-cred-service.json"
CONTROL_ATTESTATIONS = "config/control-attestations.json"


def _protect_secret(secret: str, *, owner: str) -> tuple[str, str]:
    """Protect control password using Windows DPAPI when available; refuse plaintext on disk."""
    raw = secret.encode("utf-8")
    if os.name == "nt":
        from . import dpapi
        blob = dpapi.protect(raw)
        return "dpapi_service" if owner == "service" else "dpapi_user", base64.b64encode(blob).decode("ascii")
    # Non-Windows synthetic/CI fallback: fail closed for persistent storage unless explicitly allowed via test protector
    raise RuntimeError("dpapi_unavailable_use_session_memory")


def _unprotect_secret(scheme: str, blob_b64: str) -> str:
    raw = base64.b64decode(blob_b64.encode("ascii"))
    if scheme in ("dpapi_user", "dpapi_service") and os.name == "nt":
        from . import dpapi
        return dpapi.unprotect(raw).decode("utf-8")
    raise RuntimeError("dpapi_unavailable")


class ControlCredentialStore:
    """Isolated credential & field-attestation store for single-AP manual reboot control."""

    def __init__(
        self,
        state_root: Path | str,
        *,
        owner: str = "desktop",
        protector=None,
        unprotector=None,
        clock=time.time,
    ):
        self.root = Path(state_root).resolve()
        self.owner = "service" if owner == "service" else "desktop"
        self.clock = clock
        self._protect = protector or (lambda s: _protect_secret(s, owner=self.owner))
        self._unprotect = unprotector or _unprotect_secret
        self._lock = threading.RLock()
        self._cred_path = safe_path(
            self.root,
            CONTROL_CRED_SERVICE if self.owner == "service" else CONTROL_CRED_DESKTOP,
        )
        self._attest_path = safe_path(self.root, CONTROL_ATTESTATIONS)
        # In-memory session state (default storage policy)
        self._session_username: str = ""
        self._session_password: str = ""
        self._remember: bool = False
        self._auth_held: bool = False
        self._auth_held_reason: str = ""
        self._auth_held_at: int | None = None
        self._load_persisted_metadata()

    def _load_persisted_metadata(self) -> None:
        if not self._cred_path.is_file():
            return
        try:
            doc = json.loads(self._cred_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("kind") == "awqm_control_credential":
                self._session_username = str(doc.get("username") or "")
                self._remember = bool(doc.get("remember"))
        except (OSError, ValueError):
            pass

    def configure(
        self,
        *,
        username: str,
        password: str,
        remember: bool = False,
        enable_password=None,
    ) -> dict:
        """Configure separated control account (Owner Decision 1: strictly rejects enable_password)."""
        if enable_password is not None and str(enable_password) != "":
            raise ValueError(
                "별도 enable 비밀번호는 지원하지 않습니다. 로그인 즉시 #(Privileged EXEC) 프롬프트로 진입하는 제어 계정만 등록하세요."
            )
        if not isinstance(username, str) or not username.strip() or len(username.strip()) > 128:
            raise ValueError("제어 전용 계정명을 입력하세요.")
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise ValueError("제어 전용 비밀번호를 입력하세요.")
        if type(remember) is not bool:
            raise ValueError("저장 옵션이 올바르지 않습니다.")
        uname = username.strip()
        with self._lock:
            self._session_username = uname
            self._session_password = password
            self._remember = remember
            # Updating credentials explicitly clears AAA auth hold
            self._auth_held = False
            self._auth_held_reason = ""
            self._auth_held_at = None
            if remember:
                scheme, blob = self._protect(password)
                self._cred_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                doc = {
                    "kind": "awqm_control_credential",
                    "version": 1,
                    "owner": self.owner,
                    "username": uname,
                    "remember": True,
                    "protection_scheme": scheme,
                    "secret_blob": blob,
                    "updated_at": int(self.clock()),
                }
                atomic_write_text(self._cred_path, json.dumps(doc, ensure_ascii=False, sort_keys=True))
                try:
                    os.chmod(self._cred_path, 0o600)
                except OSError:
                    pass
            else:
                # Session-only: remove any previously persisted protected blob
                try:
                    if self._cred_path.exists():
                        self._cred_path.unlink()
                except OSError:
                    pass
            return self.status()

    def clear(self) -> dict:
        with self._lock:
            self._session_username = ""
            self._session_password = ""
            self._remember = False
            self._auth_held = False
            self._auth_held_reason = ""
            self._auth_held_at = None
            try:
                if self._cred_path.exists():
                    self._cred_path.unlink()
            except OSError:
                pass
            return self.status()

    def forget_session(self) -> None:
        with self._lock:
            self._session_password = ""

    def resolve_credentials(self) -> tuple[str, str]:
        """Return (username, password) for short-lived control SSH login ONLY. Never expose to UI/logs."""
        with self._lock:
            if self._auth_held:
                raise PermissionError(
                    "제어 계정 인증 거부로 신규 제어 로그인이 보류되어 있습니다. 계정을 재확인한 뒤 다시 저장하세요."
                )
            if self._session_username and self._session_password:
                return self._session_username, self._session_password
            if self._remember and self._cred_path.is_file():
                doc = json.loads(self._cred_path.read_text(encoding="utf-8"))
                pw = self._unprotect(doc["protection_scheme"], doc["secret_blob"])
                self._session_username = str(doc.get("username") or "")
                self._session_password = pw
                return self._session_username, pw
            raise PermissionError("단일 AP 재부팅용 제어 전용 계정이 등록되지 않았거나 세션 비밀번호가 비어 있습니다.")

    def record_auth_failure(self, wlc_id: str, reason: str = "authentication_failed") -> None:
        """Immediately hold all new control logins on AuthenticationException (0 auto-retries)."""
        with self._lock:
            self._auth_held = True
            self._auth_held_reason = f"{wlc_id}: {reason}"
            self._auth_held_at = int(self.clock())

    def status(self) -> dict:
        """Public metadata-only status (NEVER includes password or DPAPI blob)."""
        with self._lock:
            has_persisted = self._remember and self._cred_path.is_file()
            has_secret = bool(self._session_password) or has_persisted
            scope_note = (
                "Service 계정 보호 저장소 + ACL (세션 보관 기본)"
                if self.owner == "service"
                else "세션 메모리 기본 · 선택 시 Windows 사용자별 DPAPI 보호"
            )
            return {
                "configured": bool(self._session_username) and has_secret,
                "username": self._session_username,
                "has_password": has_secret,
                "remember": self._remember,
                "storage_scope": scope_note,
                "privileged_exec_direct_only": True,
                "enable_password_supported": False,
                "auth_held": self._auth_held,
                "auth_held_reason": self._auth_held_reason,
                "auth_held_at": self._auth_held_at,
                "separate_from_readonly_collection": True,
            }

    # ── Operator Field Attestation Store (V141-10: manual SSH check -> GUI record, 0 auto `apboot ?` probes) ──

    def _read_attestations(self) -> dict:
        if not self._attest_path.is_file():
            return {}
        try:
            doc = json.loads(self._attest_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("attestations"), dict):
                return dict(doc["attestations"])
        except (OSError, ValueError):
            pass
        return {}

    def _write_attestations(self, mapping: dict) -> None:
        self._attest_path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "kind": "awqm_control_attestations",
            "version": 1,
            "updated_at": int(self.clock()),
            "attestations": mapping,
        }
        atomic_write_text(self._attest_path, json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))

    def record_attestation(
        self,
        *,
        wlc_id: str,
        management_ip: str,
        host_key_fingerprint: str,
        apboot_wired_mac_supported: bool,
        privileged_exec_verified: bool,
        attested_by: str,
        firmware: str = "",
        model: str = "",
        note: str = "",
    ) -> dict:
        """Record operator external-SSH verification for a WLC (bound to IP + trusted host key)."""
        if not wlc_id or not management_ip:
            raise ValueError("WLC ID와 관리 IP가 필요합니다.")
        if not host_key_fingerprint or len(host_key_fingerprint.strip()) < 8:
            raise ValueError("신뢰된 SSH 호스트 키 지문이 확인된 WLC만 제어 증빙을 등록할 수 있습니다(V141-09).")
        rec = {
            "wlc_id": str(wlc_id).strip(),
            "management_ip": str(management_ip).strip(),
            "host_key_fingerprint": str(host_key_fingerprint).strip(),
            "apboot_wired_mac_supported": bool(apboot_wired_mac_supported),
            "privileged_exec_verified": bool(privileged_exec_verified),
            "firmware": str(firmware or "")[:64],
            "model": str(model or "")[:64],
            "attested_by": str(attested_by or "operator")[:128],
            "attested_at": int(self.clock()),
            "note": str(note or "")[:300],
            "verification_method": "operator_external_ssh_manual_check",
        }
        with self._lock:
            mapping = self._read_attestations()
            mapping[rec["wlc_id"]] = rec
            self._write_attestations(mapping)
        return rec

    def get_valid_attestation(
        self,
        *,
        wlc_id: str,
        management_ip: str,
        host_key_fingerprint: str,
    ) -> tuple[bool, str, dict | None]:
        """Verify stored field attestation matches current WLC IP and trusted host key."""
        with self._lock:
            rec = self._read_attestations().get(wlc_id)
        if not rec:
            return False, "field_attestation_missing", None
        if rec.get("management_ip") != management_ip:
            return False, "attestation_ip_mismatch", rec
        if not host_key_fingerprint or rec.get("host_key_fingerprint") != host_key_fingerprint:
            return False, "attestation_host_key_mismatch", rec
        if not rec.get("apboot_wired_mac_supported"):
            return False, "apboot_wired_mac_not_supported", rec
        if not rec.get("privileged_exec_verified"):
            return False, "privileged_exec_not_verified", rec
        return True, "ok", rec

    def list_attestations(self) -> list[dict]:
        with self._lock:
            return sorted(self._read_attestations().values(), key=lambda x: x.get("wlc_id", ""))
