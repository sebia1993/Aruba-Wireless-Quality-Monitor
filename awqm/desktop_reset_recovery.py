"""Native Desktop recovery entry; ordinary startup and HTTP remain fenced."""
from dataclasses import dataclass

from .data_reset import Mode
from .data_reset_fence import RecoveryRequired


@dataclass(frozen=True)
class FinalizingReset:
    operation_id: str
    mode: Mode
    disposition: str
    phase: str = "closeout"


def inspect_finalizing_reset():
    """Discover only a fully sealed terminal closeout, without changing files."""
    from . import data_reset_quiescence as native
    from .data_reset_journal import _decode_bound, _root
    from .windows_reset_plan import load_original_windows_reset_plan
    from .windows_reset_terminal import decode_terminal_closeout
    from .windows_security import (_hold_approved_reset_root, _hold_windows_reset_evidence, current_sid,
        observe_windows_terminal_cleanup, observe_windows_terminal_control_cleanup,
        read_held_windows_reset_marker)

    if not native._is_windows():
        raise RecoveryRequired()
    try:
        root = _root(native._native_scope_root("desktop"), "desktop")
        owner = current_sid()
        with native.collection_lease(), native.settings_restore_guard(root, strict_global=True):
            if native._desktop_scm_state() not in ("missing", "stopped"):
                raise RecoveryRequired()
            with _hold_approved_reset_root(root) as (_, held):
                marker = read_held_windows_reset_marker(root, held.identity, owner)
                intent = _decode_bound(marker, "desktop", held.identity, native=True)
        # This callback is local read authorization only. It is never passed to
        # a resume API or to an operation that can modify a file.
        def inspect_authorized(id_, _):
            return id_ == intent.id and current_sid() == owner

        plan, loaded = load_original_windows_reset_plan(authorize=inspect_authorized, operation_id=intent.id,
                                                        disposition="commit")
        if loaded != intent:
            raise RecoveryRequired()
        with native.read_windows_desktop_recovery_intent(
                plan, intent, authorized=lambda: inspect_authorized(intent.id, None)) as revalidate:
            leaf = ".awqm-reset-closeout-" + intent.id
            with _hold_windows_reset_evidence(root, leaf, intent.root_identity, owner,
                                              include_identity=True) as (identity, payload):
                for choice in ("commit", "rollback"):
                    try:
                        controls, inventory = decode_terminal_closeout(payload, plan, intent, owner, choice)
                    except RecoveryRequired:
                        continue
                    if (identity in {row[1] for row in controls}
                            or observe_windows_terminal_cleanup(plan, intent, owner, inventory,
                                                                directories=True) is not None):
                        raise RecoveryRequired()
                    observe_windows_terminal_control_cleanup(plan, intent, owner, controls)
                    if revalidate() is not True:
                        raise RecoveryRequired()
                    return FinalizingReset(intent.id, plan.mode, choice)
        raise RecoveryRequired()
    except (OSError, ValueError, native.CollectionBusy):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


def offer_native_reset_recovery(*, background=False):
    """User-visible finalization only; cancellation/error leave startup fenced."""
    if background:
        return False
    import win32con as c
    import win32gui as g
    from .windows_reset_plan import resume_original_windows_reset

    title = "AWQM 초기화 복구"
    warning = c.MB_OK | c.MB_ICONWARNING
    try:
        candidate = inspect_finalizing_reset()
    except RecoveryRequired:
        g.MessageBox(0, "중단된 초기화의 마지막 검증 기록을 확인할 수 없습니다. "
                     "이번 확인에서는 수집을 시작하거나 데이터를 변경하지 않았습니다. "
                     "보호된 복구 기록은 그대로 두세요.", title, warning)
        return False
    mode = "수집 이력 초기화" if candidate.mode is Mode.HISTORY else "전체 초기화"
    outcome = "기존 초기화 완료 처리" if candidate.disposition == "commit" else "기존 원복 완료 처리"
    if g.MessageBox(0, f"작업 ID: {candidate.operation_id}\n유형: {mode}\n"
                      f"단계: 최종 정리\n처리: {outcome}\n\n"
                      "검증된 마지막 정리 단계만 계속할까요? "
                      "아니요를 누르면 복구 기록과 시작 차단 상태를 유지합니다.",
                      title, c.MB_YESNO | c.MB_DEFBUTTON2 | c.MB_ICONWARNING) != c.IDYES:
        return False
    def approved(id_, phase, disposition):
        return (id_, phase, disposition) == (candidate.operation_id, candidate.phase, candidate.disposition)
    try:
        result = resume_original_windows_reset(authorize=approved, operation_id=candidate.operation_id,
            phase=candidate.phase, disposition=candidate.disposition)
        if result.status not in ("completed", "already_completed"):
            raise RecoveryRequired()
    except RecoveryRequired:
        g.MessageBox(0, "최종 정리를 확인하지 못했습니다. AWQM 수집은 시작하지 않았습니다. "
                     "보호된 복구 기록은 그대로 두세요.", title, warning)
        return False
    # Caller owns the singleton and handles the one-shot launch after closing it.
    if result.status == "completed":
        return True
    g.MessageBox(0, "기존 작업의 최종 정리는 이미 완료됐습니다. AWQM을 다시 실행하세요.",
                 title, c.MB_OK | c.MB_ICONINFORMATION)
    return False
