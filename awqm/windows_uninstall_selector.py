"""Exact native A/B/C selector, invoked only inside the verified helper lifetime."""
import sys
from .windows_uninstall_reset import Choice

_TITLE="AWQM 제거 범위 선택"
_CONTINUE=1001
_OPTIONS={1101:Choice.A,1102:Choice.B,1103:Choice.C}


def interpret_selection(hr,button,radio):
    return _OPTIONS.get(radio) if hr==0 and button==_CONTINUE else None


def _apply_service_radio_availability(hwnd,allowed,labels):
    """Verify exact own TaskDialog controls and disable unavailable HWNDs.

    TaskDialog logical command IDs need not be child HWND IDs on Windows.
    Do not select controls by ID, position, or partial text. If exact native
    radio controls cannot be confirmed, Continue remains fail-closed.
    """
    import os
    import win32gui as gui
    import win32process as process
    try:
        own=os.getpid()
        if process.GetWindowThreadProcessId(hwnd)[1]!=own:return False
        expected={label+(" (현재 사용할 수 없음)" if choice not in allowed else ""):choice
                    for label,choice in zip(labels,_OPTIONS.values(),strict=True)}
        found={}
        def visit(control,_):
            if (process.GetWindowThreadProcessId(control)[1]==own
                    and gui.GetClassName(control).casefold()=="button"
                    and gui.GetWindowLong(control,-16)&0xF in (4,9)):
                label=gui.GetWindowText(control)
                if label in expected:found.setdefault(expected[label],[]).append(control)
            return True
        gui.EnumChildWindows(hwnd,visit,None)
        if set(found)!=set(_OPTIONS.values()) or any(len(items)!=1 for items in found.values()):
            return False
        for choice,items in found.items():
            control=items[0]
            # Direct actual HWND enable state, not merely a disabled label.
            # Never enable an unavailable control or a foreign process HWND.
            if choice not in allowed:gui.EnableWindow(control,False)
        return all(bool(gui.IsWindowEnabled(items[0]))==(choice in allowed)
                   for choice,items in found.items())
    except Exception:
        return False


def select_native_uninstall_choice(*,service=False,allowed=None):
    """Native radio choices, default A; explicit Continue, default action Cancel."""
    if sys.platform!="win32" or type(service) is not bool:
        raise ValueError("native uninstall selector unavailable")
    allowed=tuple(_OPTIONS.values()) if allowed is None else allowed
    if (type(allowed) is not tuple or not allowed or allowed[0] is not Choice.A
            or any(type(choice) is not Choice for choice in allowed)
            or len(set(allowed))!=len(allowed) or not service and allowed!=tuple(_OPTIONS.values())):
        raise ValueError("native uninstall selection scope unavailable")
    import ctypes as ct
    from ctypes import wintypes as w
    # The Windows SDK declares TASKDIALOG_BUTTON and TASKDIALOGCONFIG
    # in the packed task-dialog ABI; use pointer-width fields on x64.
    class Button(ct.Structure):
        _pack_=1
        _fields_=[("id",ct.c_int),("text",w.LPCWSTR)]
    class Config(ct.Structure):
        _pack_=1
        _fields_=[
            ("size",w.UINT),("parent",w.HWND),("instance",w.HINSTANCE),
            ("flags",ct.c_int),("common",ct.c_int),("title",w.LPCWSTR),
            ("main_icon",ct.c_void_p),("instruction",w.LPCWSTR),("content",w.LPCWSTR),
            ("button_count",w.UINT),("buttons",ct.POINTER(Button)),("default_button",ct.c_int),
            ("radio_count",w.UINT),("radios",ct.POINTER(Button)),("default_radio",ct.c_int),
            ("verification",w.LPCWSTR),("expanded",w.LPCWSTR),("expand_text",w.LPCWSTR),
            ("collapse_text",w.LPCWSTR),("footer_icon",ct.c_void_p),("footer",w.LPCWSTR),
            ("callback",ct.c_void_p),("callback_data",ct.c_ssize_t),("width",w.UINT),
        ]
    try:
        api=ct.WinDLL("comctl32.dll",use_last_error=True).TaskDialogIndirect
        api.argtypes=(ct.POINTER(Config),ct.POINTER(ct.c_int),ct.POINTER(ct.c_int),ct.POINTER(w.BOOL))
        api.restype=ct.c_long
        labels=("A. 프로그램만 제거 (장비·설정·수집 이력 보존)",
                "B. 프로그램과 수집 이력 제거 (장비·설정 보존)",
                "C. 프로그램과 모든 AWQM 데이터 제거")
        radios=(Button*3)(*(Button(ident,label+(" (현재 사용할 수 없음)" if _OPTIONS[ident] not in allowed else ""))
            for ident,label in zip(_OPTIONS,labels,strict=True)))
        buttons=(Button*1)(Button(_CONTINUE,"선택한 범위로 계속"))
        spec=Config()
        spec.size=ct.sizeof(spec)
        spec.flags=0x0008  # TDF_ALLOW_DIALOG_CANCELLATION
        spec.common=0x0008 # TDCBF_CANCEL_BUTTON
        spec.title=_TITLE
        spec.instruction="어디까지 제거할까요?"
        spec.content=("이 PC의 Service 설치 범위입니다. B/C는 서비스 등록 해제와 보호된 데이터 범위 검증 후 "
            "별도 최종 확인으로만 실행합니다. 사용 불가 항목은 삭제를 시작하지 않습니다."
            if service else "현재 Windows 사용자의 AWQM 설치입니다. B/C는 삭제 범위를 다시 확인한 뒤에만 실행합니다.")
        # Disable native radio controls (not merely label them unavailable).
        # TDN_CREATED=0, TDM_ENABLE_RADIO_BUTTON=WM_USER+114.
        callback=None
        availability_verified=not service
        if service:
            callback_type=ct.WINFUNCTYPE(ct.c_long,w.HWND,w.UINT,w.WPARAM,w.LPARAM,ct.c_ssize_t)
            send=ct.WinDLL("user32",use_last_error=True).SendMessageW
            send.argtypes=(w.HWND,w.UINT,w.WPARAM,w.LPARAM)
            send.restype=ct.c_ssize_t
            @callback_type
            def callback(hwnd,notification,wparam,lparam,ref):
                nonlocal availability_verified
                if notification in (0,7): # TDN_CREATED / TDN_DIALOG_CONSTRUCTED
                    for ident,choice in _OPTIONS.items():
                        if choice not in allowed:send(hwnd,0x0472,ident,0)
                    availability_verified=_apply_service_radio_availability(hwnd,allowed,labels)
                if notification==2 and wparam==_CONTINUE: # TDN_BUTTON_CLICKED
                    # S_FALSE keeps the dialog open if native availability
                    # was not confirmed. User can always Cancel.
                    availability_verified=_apply_service_radio_availability(hwnd,allowed,labels)
                    if not availability_verified:return 1
                return 0
            spec.callback=ct.cast(callback,ct.c_void_p).value
        spec.button_count=len(buttons);spec.buttons=buttons
        spec.default_button=2 # IDCANCEL
        spec.radio_count=len(radios);spec.radios=radios
        spec.default_radio=1101
        spec.width=0
        button,radio=ct.c_int(),ct.c_int()
        hr=api(ct.byref(spec),ct.byref(button),ct.byref(radio),None)
        if hr!=0 or (button.value==_CONTINUE and radio.value not in _OPTIONS):
            raise ValueError("native uninstall selector result unavailable")
        selected=interpret_selection(hr,button.value,radio.value)
        if selected is not None and (selected not in allowed or not availability_verified):
            raise ValueError("disabled native uninstall choice")
        return selected
    except (AttributeError,OSError,ValueError):
        raise ValueError("native uninstall selector unavailable") from None


def run_native_uninstall_selection():
    """The only internal launcher outcome accepted by Inno's pre-remove phase.

    No paths, mode, approval tokens, exit code or other data are accepted from
    the caller. The native engine verifies live parent/clone/owner throughout.
    """
    from .windows_uninstall_prompt import Outcome,run_held_uninstall_review
    result=run_held_uninstall_review(select_native_uninstall_choice)
    if type(result) is not Outcome:
        return 12
    return {Outcome.PROGRAM_ONLY:0,Outcome.VERIFIED_COMPLETE:10,
            Outcome.CANCELLED:11,Outcome.BLOCKED:12,Outcome.NOT_AVAILABLE:13,
            Outcome.REVIEW_REJECTED:14}[result]



def _service_choice_available(choice,authorized):
    """Read-only eligibility only, never grant deletion permission."""
    from .data_reset import Mode
    from .service_reset_admission import Operation
    from .service_reset_host_backend import review_host_admin_service_transaction
    from .service_reset_transfer import _protected_acl
    if choice not in (Choice.B,Choice.C) or authorized() is not True:return False
    try:
        mode=Mode.HISTORY if choice is Choice.B else Mode.FULL
        proof=review_host_admin_service_transaction(Operation.UNINSTALL,mode,authorized=authorized)
        if proof.plan.scope!="service" or proof.intent.mode is not mode or proof.seal.operation!=Operation.UNINSTALL.value:
            return False
        targets=(*proof.plan.purge_files,*proof.plan.mixed_databases)
        if not targets:return False
        for name in targets:
            _protected_acl(proof.plan.root/name)
        return authorized() is True
    except Exception:
        return False


def run_held_service_uninstall_review(select_choice):
    """Only live elevated registered machine Inno ancestry may start review.

    NOT_AVAILABLE means the selector was never shown; only then may Inno
    offer a *new* independent program-only fallback. Any failure after a
    user choice aborts program removal rather than changing the intent.
    """
    from .windows_uninstall_prompt import Outcome,_interactive_service_admin_token
    from .windows_uninstall_transport import hold_native_uninstall_transport
    from . import service_reset_host_backend as backend
    from .windows_service_reset_dialog import run_elevated_service_uninstall_choice,_discover_recovery,_notice,_TITLE
    from .service_reset_admission import Operation
    from .data_reset import Mode
    if not callable(select_choice) or not _interactive_service_admin_token():
        return Outcome.NOT_AVAILABLE
    shown=False
    try:
        with hold_native_uninstall_transport(service=True) as held:
            active=True
            def authority():
                nonlocal active
                if not active:return False
                try:active=held() is True and _interactive_service_admin_token()
                except Exception:active=False
                return active
            try:
                if not authority():return Outcome.NOT_AVAILABLE
                # A pending protected record is an existing transaction, not
                # an opportunity to choose a fresh uninstall scope. Discovery
                # must fail closed instead of permitting an A-only fallback.
                shown=True
                recovery=_discover_recovery(authorized=authority)
                if recovery is not None:
                    if (not backend.recovery_dispositions(recovery.operation,recovery.mode,backup=recovery.backup,allowed=recovery.allowed)
                            or recovery.operation is not Operation.UNINSTALL
                            or recovery.mode not in (Mode.HISTORY,Mode.FULL) or not authority()):
                        _notice(_TITLE,"이전 서비스 데이터 작업을 먼저 복구하세요. 프로그램 제거를 시작하지 않았습니다.")
                        return Outcome.BLOCKED
                    choice=Choice.B if recovery.mode is Mode.HISTORY else Choice.C
                    outcome=run_elevated_service_uninstall_choice(choice,transport=authority,expected_recovery=recovery)
                    if outcome is Outcome.CANCELLED:return outcome
                    return Outcome.VERIFIED_COMPLETE if outcome is Outcome.VERIFIED_COMPLETE and authority() else Outcome.BLOCKED
                allowed=(Choice.A,)
                allowed+=tuple(choice for choice in (Choice.B,Choice.C)
                    if backend.execution_qualified(Operation.UNINSTALL,Mode.HISTORY if choice is Choice.B else Mode.FULL)
                    and _service_choice_available(choice,authority))
                if not authority():return Outcome.BLOCKED
                selected=select_choice(allowed)
                if selected is None:return Outcome.CANCELLED
                if type(selected) is not Choice or selected not in allowed or not authority():
                    return Outcome.BLOCKED
                if _discover_recovery(authorized=authority) is not None or not authority():
                    return Outcome.BLOCKED
                if selected is Choice.A:return Outcome.PROGRAM_ONLY
                if not backend.execution_qualified(Operation.UNINSTALL,Mode.HISTORY if selected is Choice.B else Mode.FULL) or not _service_choice_available(selected,authority):
                    return Outcome.BLOCKED
                outcome=run_elevated_service_uninstall_choice(selected,transport=authority)
                if outcome is Outcome.NOT_AVAILABLE or outcome is Outcome.PROGRAM_ONLY:
                    return Outcome.BLOCKED
                if outcome is Outcome.VERIFIED_COMPLETE and not authority():
                    return Outcome.BLOCKED
                return outcome if type(outcome) is Outcome else Outcome.BLOCKED
            finally:
                active=False
    except Exception:
        return Outcome.BLOCKED if shown else Outcome.NOT_AVAILABLE


def run_native_service_uninstall_selection():
    from .windows_uninstall_prompt import Outcome
    result=run_held_service_uninstall_review(lambda allowed:select_native_uninstall_choice(service=True,allowed=allowed))
    return {Outcome.PROGRAM_ONLY:0,Outcome.VERIFIED_COMPLETE:10,Outcome.CANCELLED:11,
            Outcome.BLOCKED:12,Outcome.NOT_AVAILABLE:13,Outcome.REVIEW_REJECTED:14}.get(result,12)
