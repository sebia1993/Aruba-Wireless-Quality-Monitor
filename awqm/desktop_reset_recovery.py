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
    partial: bool = False


def inspect_finalizing_reset(*, allow_backed_history=False, allow_backed_full=False, allow_partial=False):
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
                intent = _decode_bound(marker, "desktop", held.identity, native=True,**({"allow_partial":True} if allow_partial is True else {}))
        if getattr(intent,"partial_backup",False) is True:
            if allow_partial is not True:raise RecoveryRequired()
            return _inspect_partial_finalizing_reset(root,intent,owner)
        # This callback is local read authorization only. It is never passed to
        # a resume API or to an operation that can modify a file.
        def inspect_authorized(id_, _):
            return id_ == intent.id and current_sid() == owner

        # Deny unqualified backup mode from the authenticated local marker
        # before opening an original plan or hashing any external backup.
        if intent.backup and not ((intent.mode is Mode.HISTORY and allow_backed_history is True)
                                  or (intent.mode is Mode.FULL and allow_backed_full is True)):
            raise RecoveryRequired()
        plan, loaded = load_original_windows_reset_plan(authorize=inspect_authorized, operation_id=intent.id,
                                                        disposition="commit")
        if loaded != intent:
            raise RecoveryRequired()
        if intent.backup:
            enabled = ((plan.mode is Mode.HISTORY and allow_backed_history is True)
                       or (plan.mode is Mode.FULL and allow_backed_full is True))
            if not enabled or plan.mixed_databases:
                raise RecoveryRequired()
            from .uninstall_scope import owned_file
            approved_read = lambda: inspect_authorized(intent.id, None)
            if owned_file(root, ".awqm-reset-closeout-" + intent.id) is None:
                if owned_file(root, ".awqm-reset-terminal-" + intent.id) is None:
                    if plan.mode is Mode.FULL:
                        from .windows_full_reset import inspect_windows_desktop_full_custody
                        phase = inspect_windows_desktop_full_custody(plan,intent,authorized=approved_read)
                    else:
                        phase = native.inspect_windows_desktop_history_custody(plan,intent,authorized=approved_read)
                    if type(phase) is not tuple or not phase:
                        raise RecoveryRequired()
                    return FinalizingReset(intent.id,plan.mode,"rollback",phase="sealed")
                for choice in ("commit","rollback"):
                    try:
                        native.classify_windows_desktop_terminal_cleanup(plan,intent,disposition=choice,
                                                                        authorized=approved_read)
                    except RecoveryRequired:
                        continue
                    return FinalizingReset(intent.id,plan.mode,choice,phase="terminal")
                raise RecoveryRequired()
        with native.read_windows_desktop_recovery_intent(
                plan, intent, authorized=lambda: inspect_authorized(intent.id, None),
                **({"allow_backed_history":allow_backed_history,"allow_backed_full":allow_backed_full}
                   if intent.backup else {})) as revalidate:
            leaf = ".awqm-reset-closeout-" + intent.id
            with _hold_windows_reset_evidence(root, leaf, intent.root_identity, owner,
                                              include_identity=True) as (identity, payload):
                for choice in ("commit","rollback"):
                    try:
                        controls, inventory = decode_terminal_closeout(payload, plan, intent, owner, choice)
                    except RecoveryRequired:
                        continue
                    native._check_backed_control_records(plan,intent,owner,controls,revalidate)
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


def _inspect_partial_finalizing_reset(root,intent,owner):
    """Read-only classification of V3; never offer a new commit from sealed custody."""
    from . import data_reset_quiescence as native
    from .windows_partial_reset_coordinator import load_partial_reset_candidate
    from .windows_partial_reset_disarm import disarm_partial_reset_candidate
    from .windows_reset_terminal import decode_terminal_closeout
    from .uninstall_scope import owned_file
    from .windows_security import (current_sid,_hold_windows_reset_evidence,
        observe_windows_terminal_cleanup,observe_windows_terminal_control_cleanup)
    def allowed(*args):
        return args[0]==intent.id and current_sid()==owner
    closeout=owned_file(root,".awqm-reset-closeout-"+intent.id)
    terminal=owned_file(root,".awqm-reset-terminal-"+intent.id)
    if closeout is None and terminal is None:
        try:
            if disarm_partial_reset_candidate(operation_id=intent.id,authorize=allowed,finish=False)=="available":
                return FinalizingReset(intent.id,intent.mode,"disarm",phase="pre_custody",partial=True)
        except RecoveryRequired:
            pass
        plan,loaded=load_partial_reset_candidate(operation_id=intent.id,phase="sealed",disposition="rollback",authorize=allowed)
        if loaded!=intent:raise RecoveryRequired()
        approved=lambda:allowed(intent.id,"sealed","rollback")
        if plan.mode is Mode.FULL:
            from .windows_full_reset import inspect_windows_desktop_full_custody
            phases=inspect_windows_desktop_full_custody(plan,intent,authorized=approved)
            if type(phases) is not tuple or not phases:raise RecoveryRequired()
        else:
            if not (plan.purge_files or plan.mixed_databases):raise RecoveryRequired()
            if plan.purge_files:
                phases=native.inspect_windows_desktop_history_custody(plan,intent,authorized=approved)
                if type(phases) is not tuple or not phases:raise RecoveryRequired()
            if plan.mixed_databases:
                phases=native.inspect_windows_desktop_mixed_recovery(plan,intent,authorized=approved)
                if type(phases) is not tuple or not phases:raise RecoveryRequired()
        return FinalizingReset(intent.id,intent.mode,"rollback",phase="sealed",partial=True)
    phase="closeout" if closeout is not None else "terminal"
    proven=[]
    # Only the disposition already encoded in durable terminal/closeout
    # evidence is eligible, never a browser/user-selectable alternative.
    for choice in ("commit","rollback"):
        try:
            plan,loaded=load_partial_reset_candidate(operation_id=intent.id,phase=phase,disposition=choice,authorize=allowed)
            if loaded!=intent:raise RecoveryRequired()
            approved=lambda:allowed(intent.id,phase,choice)
            if phase=="terminal":
                native.classify_windows_desktop_terminal_cleanup(plan,intent,disposition=choice,authorized=approved)
            else:
                with native.read_windows_desktop_recovery_intent(plan,intent,authorized=approved,allow_partial=True,
                        partial_rollback=choice=="rollback") as revalidate:
                    with _hold_windows_reset_evidence(root,".awqm-reset-closeout-"+intent.id,intent.root_identity,owner,
                                                       include_identity=True) as (identity,payload):
                        # The V3 closeout is cryptographically bound to the
                        # same owner-private partial seal held by this gate.
                        # Never infer authority from the closeout alone.
                        controls,inventory=decode_terminal_closeout(payload,plan,intent,owner,choice,
                            partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))
                        native._check_backed_control_records(plan,intent,owner,controls,revalidate)
                        if (identity in {row[1] for row in controls}
                                or observe_windows_terminal_cleanup(plan,intent,owner,inventory,directories=True) is not None):
                            raise RecoveryRequired()
                        observe_windows_terminal_control_cleanup(plan,intent,owner,controls)
                        if revalidate() is not True:raise RecoveryRequired()
            proven.append(choice)
        except RecoveryRequired:
            continue
    if len(proven)!=1:raise RecoveryRequired()
    return FinalizingReset(intent.id,intent.mode,proven[0],phase=phase,partial=True)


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
        from .desktop_reset_handoff import BACKED_RESET_NATIVE_QUALIFIED, PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED
        capability = ({"allow_backed_history":True,"allow_backed_full":True}
                      if BACKED_RESET_NATIVE_QUALIFIED else {})
        if PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED:capability["allow_partial"]=True
        candidate = inspect_finalizing_reset(**capability)
        if candidate.partial and not PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED:raise RecoveryRequired()
    except RecoveryRequired:
        g.MessageBox(0, "중단된 초기화의 마지막 검증 기록을 확인할 수 없습니다. "
                     "이번 확인에서는 수집을 시작하거나 데이터를 변경하지 않았습니다. "
                     "보호된 복구 기록은 그대로 두세요.", title, warning)
        return False
    mode = "수집 이력 초기화" if candidate.mode is Mode.HISTORY else "전체 초기화"
    outcome = {"commit":"기존 초기화 완료 처리","rollback":"기존 원복 완료 처리","disarm":"초기화 예약 해제 · 원본 유지"}[candidate.disposition]
    phase = {"pre_custody":"원본 이동 전 예약 해제","sealed":"보관된 원본 원복", "terminal":"검증된 정리", "closeout":"최종 정리"}[candidate.phase]
    retained = ("등록 장비와 설정, 외부 폴더의 자료는 유지합니다." if candidate.mode is Mode.HISTORY
                else "외부 지정 폴더와 직접 내보낸 파일은 유지합니다.")
    decision = {"commit":f"{mode}를 마무리할까요? 초기화 대상은 삭제됩니다.",
                "rollback":"중단된 초기화를 취소하고 기존 자료를 유지하도록 복구를 마칠까요?",
                "disarm":"초기화 예약을 취소하고 원본을 그대로 둘까요?"}[candidate.disposition]
    if g.MessageBox(0, f"{retained}\n{decision}\n"
                      "아니요를 누르면 현재 상태로 종료합니다. AWQM을 다시 열어 복구를 진행하세요.\n\n"
                      f"유형: {mode}\n단계: {phase}\n처리: {outcome}\n작업 ID: {candidate.operation_id}",
                      title, c.MB_YESNO | c.MB_DEFBUTTON2 | c.MB_ICONWARNING) != c.IDYES:
        return False
    def approved(id_, phase, disposition):
        return (id_, phase, disposition) == (candidate.operation_id, candidate.phase, candidate.disposition)
    try:
        if candidate.partial:
            if not PARTIAL_RESET_RECOVERY_NATIVE_QUALIFIED:raise RecoveryRequired()
            if candidate.phase=="pre_custody" and candidate.disposition=="disarm":
                from .windows_partial_reset_disarm import disarm_partial_reset_candidate
                if disarm_partial_reset_candidate(operation_id=candidate.operation_id,authorize=approved,finish=True)!="disarmed":
                    raise RecoveryRequired()
                # Nothing was deleted; the normal startup fence is now absent.
                return True
            from .windows_partial_reset_coordinator import resume_partial_reset_candidate
            result=resume_partial_reset_candidate(authorize=approved,operation_id=candidate.operation_id,
                phase=candidate.phase,disposition=candidate.disposition)
        else:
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
