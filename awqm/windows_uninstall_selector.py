"""Exact native A/B/C selector, invoked only inside the verified helper lifetime."""
import sys
from .windows_uninstall_reset import Choice

_TITLE="AWQM 제거 범위 선택"
_CONTINUE=1001
_OPTIONS={1101:Choice.A,1102:Choice.B,1103:Choice.C}


def interpret_selection(hr,button,radio):
    return _OPTIONS.get(radio) if hr==0 and button==_CONTINUE else None


def select_native_uninstall_choice():
    """Native radio choices, default A; explicit Continue, default action Cancel."""
    if sys.platform!="win32":
        raise ValueError("native uninstall selector unavailable")
    allowed=tuple(_OPTIONS.values())
    if (type(allowed) is not tuple or not allowed or allowed[0] is not Choice.A
            or any(type(choice) is not Choice for choice in allowed)
            or len(set(allowed))!=len(allowed) or allowed!=tuple(_OPTIONS.values())):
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
                "C. 현재 사용자의 프로그램과 앱 내부 데이터 삭제")
        radios=(Button*3)(*(Button(ident,label+(" (현재 사용할 수 없음)" if _OPTIONS[ident] not in allowed else ""))
            for ident,label in zip(_OPTIONS,labels,strict=True)))
        buttons=(Button*1)(Button(_CONTINUE,"선택한 범위로 계속"))
        spec=Config()
        spec.size=ct.sizeof(spec)
        spec.flags=0x0008  # TDF_ALLOW_DIALOG_CANCELLATION
        spec.common=0x0008 # TDCBF_CANCEL_BUTTON
        spec.title=_TITLE
        spec.instruction="어디까지 제거할까요?"
        spec.content="외부 지정 폴더와 직접 내보낸 파일은 유지됩니다. 다른 Windows 계정의 자료도 남습니다. B와 C는 삭제 범위를 다시 확인합니다."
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
        if selected is not None and (selected not in allowed):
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
