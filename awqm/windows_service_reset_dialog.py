"""Local native Service administrator reset UI, no argument-supplied consent.

The manager path accepts no mode, paths or approvals. The uninstall seam is
only for an independently verified elevated Inno transport. Native execution
remains hard-disabled in service_reset_host_backend until qualified.
"""
from dataclasses import dataclass,field
from hashlib import sha256
from pathlib import Path
import sys

from .data_reset import Mode,StalePlan
from .service_reset_admission import Operation,_scm_state
from . import service_reset_host_backend as backend
from .windows_uninstall_prompt import Outcome
from .windows_uninstall_reset import Choice

_TITLE="AWQM 서비스 데이터 관리"


@dataclass(frozen=True,slots=True,repr=False)
class AdminAnchor:
    sid: str=field(repr=False)
    session: int
    image: Path=field(repr=False)
    identity: tuple=field(repr=False)


def _admin_anchor(transport=None,*,deep=False):
    """Require active interactive elevated token and trusted machine install.

    Manager must be the exact installed Program Files image. A verified
    uninstall transport may attest its native helper clone, but not bypass
    machine install validation or token/session checks.
    """
    if sys.platform!="win32" or not getattr(sys,"frozen",False):
        return None
    try:
        import pywintypes,win32api,win32con,win32security,win32ts
        from .desktop_app import installed_program,verify_manager
        from .windows_uninstall_transport import _query_process_token
        from .windows_update import require_admin
        require_admin()
        sid,session,elevated=_query_process_token(win32api.GetCurrentProcess())
        if not elevated or session<=0 or not sid:
            return None
        try:
            token=win32security.OpenThreadToken(win32api.GetCurrentThread(),win32con.TOKEN_QUERY,True)
        except pywintypes.error as exc:
            if exc.winerror!=1008:return None
        else:
            token.Close();return None
        if win32ts.WTSQuerySessionInformation(win32ts.WTS_CURRENT_SERVER_HANDLE,
                  win32ts.WTS_CURRENT_SESSION,win32ts.WTSConnectState)!=win32ts.WTSActive:
            return None
        program=installed_program(False)
        image=Path(sys.executable).absolute()
        if program is None or image.resolve()!=image:
            return None
        if transport is None:
            if image!=program:return None
        elif not callable(transport) or transport() is not True:
            return None
        if deep:verify_manager(program)
        meta=image.stat(follow_symlinks=False)
        return AdminAnchor(sid,session,image,(meta.st_dev,meta.st_ino,meta.st_size,meta.st_mtime_ns))
    except Exception:
        return None


def _native_select(instruction,content,options):
    """Native radio selection with no default radio and default Cancel."""
    if sys.platform!="win32":raise StalePlan("native Service dialog unavailable")
    import ctypes as ct
    from ctypes import wintypes as w
    class Button(ct.Structure):
        _pack_=1
        _fields_=[("id",ct.c_int),("text",w.LPCWSTR)]
    class Config(ct.Structure):
        _pack_=1
        _fields_=[("size",w.UINT),("parent",w.HWND),("instance",w.HINSTANCE),
            ("flags",ct.c_int),("common",ct.c_int),("title",w.LPCWSTR),
            ("main_icon",ct.c_void_p),("instruction",w.LPCWSTR),("content",w.LPCWSTR),
            ("button_count",w.UINT),("buttons",ct.POINTER(Button)),("default_button",ct.c_int),
            ("radio_count",w.UINT),("radios",ct.POINTER(Button)),("default_radio",ct.c_int),
            ("verification",w.LPCWSTR),("expanded",w.LPCWSTR),("expand_text",w.LPCWSTR),
            ("collapse_text",w.LPCWSTR),("footer_icon",ct.c_void_p),("footer",w.LPCWSTR),
            ("callback",ct.c_void_p),("callback_data",ct.c_ssize_t),("width",w.UINT)]
    radios=(Button*len(options))(*(Button(1101+i,label) for i,(_,label) in enumerate(options)))
    buttons=(Button*1)(Button(1001,"선택한 작업 검토"))
    spec=Config();spec.size=ct.sizeof(spec)
    spec.flags=0x0008|0x4000 # allow cancellation; no default radio
    spec.common=0x0008;spec.title=_TITLE;spec.instruction=instruction;spec.content=content
    spec.button_count=1;spec.buttons=buttons;spec.default_button=2
    spec.radio_count=len(options);spec.radios=radios;spec.default_radio=0
    api=ct.WinDLL("comctl32.dll",use_last_error=True).TaskDialogIndirect
    api.argtypes=(ct.POINTER(Config),ct.POINTER(ct.c_int),ct.POINTER(ct.c_int),ct.POINTER(w.BOOL))
    api.restype=ct.c_long
    button,radio=ct.c_int(),ct.c_int()
    hr=api(ct.byref(spec),ct.byref(button),ct.byref(radio),None)
    if hr!=0:raise StalePlan("native Service dialog unavailable")
    return options[radio.value-1101][0] if button.value==1001 and 0<=radio.value-1101<len(options) else None


def _select_mode():
    return _native_select("서비스 데이터 초기화 범위를 선택하세요",
        "이 PC의 공용 Service 저장소만 처리합니다. 현재 사용자 Desktop 데이터는 변경하지 않습니다.",
        ((Mode.HISTORY,"수집 이력 초기화 (장비·계정·설정·메모 보존)"),
         (Mode.FULL,"전체 초기화 (서비스 데이터·장비 계정 삭제)")))


def _select_disposition(allowed):
    labels={"commit":"기존 승인 작업 완료 방향으로 복구","rollback":"기존 승인 작업의 원상복구"}
    return _native_select("중단된 서비스 데이터 작업 복구",
        "표시된 이전 작업만 복구합니다. 새 초기화나 프로그램 제거는 실행하지 않습니다.",
        tuple((value,labels[value]) for value in allowed))


def _select_backup(*,allow_portable):
    # Until native portable backup is qualified, make the unavailable
    # alternative explicit. A single visible radio is still NOT preselected.
    if type(allow_portable) is not bool:return None
    options=(("none","백업 없이 진행"),)
    if allow_portable:options+=(("portable","검증 가능한 부분 백업을 외부 폴더에 저장"),)
    return _native_select("외부 백업 여부를 선택하세요",
        ("계정·자격 증명과 일부 이력은 외부 백업에서 제외될 수 있습니다."
         if allow_portable else "서비스 외부 백업은 Windows 검증 중입니다. 지금은 사용할 수 없습니다.")
        +" 선택하지 않으면 아무 작업도 시작하지 않습니다.",options)


def _pick_backup_destination():
    import pythoncom
    from win32com.shell import shell
    pythoncom.CoInitialize()
    try:
        # Existing protected folders may be long or nested. Native edit box
        # supports typing/pasting as well as browsing. The returned filesystem
        # path is still independently held and validated before any copy.
        result=shell.SHBrowseForFolder(0,None,"기존의 별도 보호된 백업 폴더 선택",0x1|0x10|0x40|0x200)
        if not result or not result[0]:return None
        # The legacy ANSI wrapper returns bytes on pywin32. Do not
        # guess a codepage or coerce arbitrary objects into approved paths.
        value=shell.SHGetPathFromIDListW(result[0])
        return Path(value) if type(value) is str and value else None
    finally:
        pythoncom.CoUninitialize()


def _ask(title,message):
    from .windows_uninstall_prompt import _ask as native_ask
    return native_ask(title,message)


def _notice(title,message):
    import win32gui,win32con
    win32gui.MessageBox(0,message,title,win32con.MB_OK|win32con.MB_ICONINFORMATION)


@dataclass(frozen=True,slots=True,repr=False)
class RecoveryReview:
    operation_id: str=field(repr=False)
    operation: Operation
    mode: Mode
    allowed: tuple
    plan: object=field(repr=False)
    binding: str=field(repr=False)
    backup: bool=False


def _discover_recovery(*,authorized):
    """Find only the known Service root's current protected marker.

    No entered operation ID, arbitrary path or unprotected receipt can
    reach the recovery chooser. A terminal/closeout fixes the disposition.
    """
    from . import service_reset_admission as admission
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .service_runtime import exclusive
    from .windows_security import _hold_approved_reset_root,_hold_windows_reset_evidence,current_sid
    from .uninstall_scope import RESET_MARKER
    from .data_reset_journal import _decode_bound
    from .service_reset_transaction import _read_native_preparation,_native_installed
    from .service_reset_cleanup import _decode_closeout,_decode_terminal
    from .service_reset_transfer import _transfer_leaf,_terminal_leaf,decode_transfer_manifest
    from .service_reset_seal import verify_service_registration
    root=admission._native_service_root();owner=current_sid()
    def exists(path):
        try:path.lstat();return True
        except FileNotFoundError:return False
    if not exists(root/RESET_MARKER):
        return None
    if authorized() is not True:raise StalePlan("Service recovery not authorized")
    installed=_native_installed()
    with exclusive(root),collection_lease(),settings_restore_guard(root,strict_global=True):
        with _hold_approved_reset_root(root) as (_,held):
            admission.require_default_service_storage(root)
            identity=held.identity
            with _hold_windows_reset_evidence(root,RESET_MARKER,identity,owner) as marker:
                intent=_decode_bound(marker,"service",identity,native=True)
            closeout=root/(".awqm-reset-service-closeout-"+intent.id)
            if exists(closeout):
                with _hold_windows_reset_evidence(root,closeout.name,identity,owner) as raw:
                    matches=[]
                    for disposition in ("commit","rollback"):
                        try:matches.append(_decode_closeout(raw,root,identity,owner,intent.id,"AWQM",disposition))
                        except Exception:pass
                    if len(matches)!=1:raise StalePlan("Service recovery closeout ambiguous")
                    value=matches[0];proof=value.terminal.manifest.prepared.proof
                    if not verify_service_registration(proof.seal,installed,current_admin=owner):
                        raise StalePlan("Service registration changed")
                    allowed=(value.terminal.disposition,);binding=sha256(raw).hexdigest()
            else:
                prepared=_read_native_preparation(root,installed,operation_id=intent.id,root_identity=identity,
                    owner=owner,registration_name="AWQM",authorized=authorized)
                proof=prepared.proof;allowed=("commit","rollback")
                parts=[proof.bytes()]
                if exists(root/_terminal_leaf(prepared)):
                    with _hold_windows_reset_evidence(root,_transfer_leaf(prepared),identity,owner) as raw_transfer:
                        manifest=decode_transfer_manifest(raw_transfer,prepared)
                    with _hold_windows_reset_evidence(root,_terminal_leaf(prepared),identity,owner) as raw_terminal:
                        matches=[]
                        for disposition in allowed:
                            try:matches.append(_decode_terminal(raw_terminal,manifest,disposition))
                            except Exception:pass
                        if len(matches)!=1:raise StalePlan("Service recovery terminal ambiguous")
                        allowed=(matches[0].disposition,);parts.extend((raw_transfer,raw_terminal))
                elif exists(root/_transfer_leaf(prepared)):
                    with _hold_windows_reset_evidence(root,_transfer_leaf(prepared),identity,owner) as raw:
                        decode_transfer_manifest(raw,prepared);parts.append(raw)
                binding=sha256(b"".join(parts)).hexdigest()
            if authorized() is not True:raise StalePlan("Service recovery authorization changed")
            return RecoveryReview(intent.id,Operation(proof.seal.operation),intent.mode,allowed,proof.plan,binding,intent.backup)


def _preview_message(plan,operation,mode,*,backup=False):
    p=plan.public()
    label="서비스 수집 이력 초기화" if mode is Mode.HISTORY else "서비스 전체 초기화"
    consequence=("수집 이력과 자동 장애 기록을 삭제합니다. 등록 장비·계정·설정·메모 및 내부 백업은 유지합니다."
                 if mode is Mode.HISTORY else
                 "이 범위의 장비·저장 계정·설정·이력·메모·로그·내부 백업을 삭제합니다. 되돌릴 수 없습니다.")
    if operation is Operation.RESET:
        note=("Windows 서비스 등록·실행 계정·접근 권한과 설치 파일은 유지합니다. 서비스는 자동 시작하지 않습니다."
              + (" 전체 초기화 후 관리자가 서비스 수집 설정을 재설정해야 합니다." if mode is Mode.FULL else ""))
    else:
        note="서비스 등록 해제가 이미 완료된 범위입니다. 데이터 작업은 프로그램 제거와 별개이며 등록 해제를 자동 수행하지 않습니다."
    return (f"{label}\n\n대상: 이 PC의 %ProgramData%\\AWQM (공용 Service 저장소)\n"
            f"삭제 파일: {p['file_count']}개 / 혼합 DB 일부 기록: {p['mixed_database_count']}개\n"
            f"파일 기준 예상 확보 용량: {p['reclaim_bytes']:,}바이트"
            + (" (혼합 DB 확보 용량 산정 불가)" if p["mixed_reclaim_unknown"] else "")+
            f"\n분류되지 않은 항목 {p['unclassified_count']}개는 삭제하지 않습니다.\n"
            f"보존: {', '.join(p['retain'])}\n\n{consequence}\n{note}\n"
            +("검증된 외부 부분 백업을 사용합니다. 모든 삭제 대상을 복원할 수 있는 것은 아닙니다."
                if backup else "백업 없이 진행합니다.")
            +" Desktop 및 다른 Windows 계정의 데이터는 변경하지 않습니다.")


def _success(mode,operation,*,rollback=False):
    if rollback:
        _notice(_TITLE,"복구가 완료되었습니다. 프로그램 제거는 진행하지 않습니다.")
    elif mode is Mode.FULL and operation is Operation.RESET:
        _notice(_TITLE,"서비스 전체 초기화를 완료했습니다. Windows 서비스 등록과 실행 계정은 유지되었습니다. "
                        "서비스는 자동 시작하지 않았습니다. 관리자가 서비스 수집 설정을 재설정한 후 시작하세요.")
    else:
        _notice(_TITLE,"선택한 서비스 데이터 처리가 완료되었습니다. 서비스는 자동 시작하지 않았습니다.")


def _run_dialog(operation,*,mode=None,transport=None,expected_recovery=None):
    anchor=_admin_anchor(transport,deep=True)
    if anchor is None:
        return Outcome.NOT_AVAILABLE
    revoked=False
    def authorized(*,deep=False):
        nonlocal revoked
        if revoked:return False
        if _admin_anchor(transport,deep=deep)!=anchor:
            revoked=True
        return not revoked
    try:
        recovery=_discover_recovery(authorized=authorized)
        if expected_recovery is not None and recovery!=expected_recovery:
            _notice(_TITLE,"이전 서비스 작업의 복구 기록이 변경되었습니다. 새 작업을 시작하지 않았습니다.")
            return Outcome.BLOCKED
        if recovery is not None:
            if recovery.operation is not operation or mode is not None and recovery.mode is not mode:
                _notice(_TITLE,"다른 서비스 작업의 복구 기록이 남아 있습니다. 해당 작업 경로에서 먼저 확인하세요.")
                return Outcome.BLOCKED
            allowed=backend.recovery_dispositions(operation,recovery.mode,backup=recovery.backup,allowed=recovery.allowed)
            if not allowed:
                _notice(_TITLE,"보호된 복구 기록을 확인했습니다. Windows 네이티브 검증이 아직 완료되지 않아 실행하지 않습니다.")
                return Outcome.BLOCKED
            disposition=_select_disposition(allowed)
            if disposition not in allowed:return Outcome.CANCELLED
            message=_preview_message(recovery.plan,operation,recovery.mode,backup=recovery.backup)
            if _ask(_TITLE,message+"\n\n이전 작업을 "+("완료 방향으로 복구" if disposition=="commit" else "원상복구")
                    +"할까요?") is not True:return Outcome.CANCELLED
            if not authorized(deep=True) or _discover_recovery(authorized=authorized)!=recovery:
                return Outcome.BLOCKED
            status=backend.recover_approved_service_transaction(recovery.operation_id,disposition,
                authorize=lambda op,decision:op==recovery.operation_id and decision==disposition and authorized())
            if status not in ("completed","already_completed") or not authorized():return Outcome.BLOCKED
            _success(recovery.mode,operation,rollback=disposition=="rollback")
            return Outcome.CANCELLED if disposition=="rollback" else Outcome.VERIFIED_COMPLETE
        state=_scm_state()
        if state!=("stopped" if operation is Operation.RESET else "missing"):
            _notice(_TITLE,("관리자가 Service를 정상 중지하고 수집 종료를 확인한 뒤 다시 시도하세요."
                          if operation is Operation.RESET else "Service가 중지되고 등록 해제된 뒤에만 선택한 서비스 데이터 제거를 진행할 수 있습니다.")
                    +" 이 창에서 Service를 자동 중지하거나 등록 해제하지 않습니다.")
            return Outcome.BLOCKED
        if mode is None:mode=_select_mode()
        if type(mode) is not Mode:return Outcome.CANCELLED
        proof=backend.review_host_admin_service_transaction(operation,mode,authorized=authorized)
        if (proof.seal.operation!=operation.value or proof.intent.mode is not mode
                or proof.plan.scope!="service" or proof.seal.administrator_sid!=anchor.sid):
            return Outcome.REVIEW_REJECTED
        message=_preview_message(proof.plan,operation,mode)
        if not backend.execution_qualified(operation,mode):
            _notice(_TITLE,message+"\n\nWindows 네이티브 검증이 아직 완료되지 않아 미리보기만 가능합니다.")
            return Outcome.BLOCKED
        allow_portable=backend.execution_qualified(operation,mode,backup=True)
        backup=_select_backup(allow_portable=allow_portable)
        if backup not in ("none","portable"):return Outcome.CANCELLED
        if backup=="portable":
            if not allow_portable or not backend.execution_qualified(operation,mode,backup=True):
                return Outcome.BLOCKED
            from .service_reset_backup_scope import review_service_backup_coverage
            from .service_reset_backup_native import review_service_external_backup,create_service_external_backup
            from .service_reset_transaction import bind_backed_service_transaction
            coverage=review_service_backup_coverage(proof)
            if not coverage.selected:
                _notice(_TITLE,"안전하게 외부 백업할 수 있는 항목이 없습니다. 삭제를 시작하지 않았습니다.")
                return Outcome.BLOCKED
            destination=_pick_backup_destination()
            if destination is None:return Outcome.CANCELLED
            reviewed=review_service_external_backup(proof,destination,authorized=authorized,partial_acknowledged=True)
            disclosure=(f"검증된 외부 백업 위치: {reviewed.destination}\n외부 백업 가능 {len(coverage.selected)}개 / 계정·자격 증명 제외 {len(coverage.credentials)}개 / "
                f"기타 미지원 {len(coverage.unsupported)}개. 모든 삭제 항목을 복원할 수 있는 백업은 아닙니다.")
            if _ask(_TITLE,disclosure+"\n\n선택한 외부 보호 폴더에 백업을 생성하시나요?") is not True:
                return Outcome.CANCELLED
            if not authorized(deep=True):return Outcome.BLOCKED
            receipt=create_service_external_backup(proof,reviewed,authorized=authorized)
            proof=bind_backed_service_transaction(proof,receipt)
            message=_preview_message(proof.plan,operation,mode,backup=True)+"\n"+disclosure
        if _ask(_TITLE,message+"\n\n위 범위와 선택한 백업 방식으로 초기화를 진행하시나요?") is not True:
            return Outcome.CANCELLED
        if not authorized(deep=True):return Outcome.BLOCKED
        consent=backend.ServiceTransactionConsent()
        token=consent.issue(proof,admin=anchor.sid,operation=operation,mode=mode,confirmed=True,backup=proof.intent.backup)
        result=backend.execute_approved_service_transaction(proof,consent,token,authorized=authorized)
        if (result.status not in ("completed","already_completed") or result.operation_id!=proof.intent.id
                or result.service_collection_started or not authorized()):
            return Outcome.BLOCKED
        _success(mode,operation)
        return Outcome.VERIFIED_COMPLETE
    except Exception as exc:
        from .service_reset_admission import SelectedServiceStorageNotAdmitted
        if isinstance(exc,SelectedServiceStorageNotAdmitted):
            _notice(_TITLE,"별도로 선택한 서비스 저장·백업 위치 또는 관측 복원 기록이 있어 현재 버전에서는 해당 데이터 초기화·제거를 지원하지 않습니다. 이번 요청의 삭제·초기화는 중단했습니다. 기존 작업 기록을 먼저 확인하세요.")
            return Outcome.BLOCKED
        _notice(_TITLE,"서비스 데이터 범위 또는 보호된 작업 완료를 확인하지 못했습니다. 데이터나 프로그램을 추가로 제거하지 마세요.")
        return Outcome.BLOCKED


def run_manager_data_reset():
    """Only the installed elevated manager can enter; no caller parameters."""
    return _run_dialog(Operation.RESET)


def run_elevated_service_uninstall_choice(choice,*,transport,expected_recovery=None):
    """Reusable internal B/C UI seam; verified elevated Inno transport required."""
    if type(choice) is not Choice or choice not in (Choice.B,Choice.C) or not callable(transport):
        return Outcome.NOT_AVAILABLE
    try:
        if transport() is not True:return Outcome.NOT_AVAILABLE
    except Exception:return Outcome.NOT_AVAILABLE
    return _run_dialog(Operation.UNINSTALL,mode=Mode.HISTORY if choice is Choice.B else Mode.FULL,transport=transport,expected_recovery=expected_recovery)
