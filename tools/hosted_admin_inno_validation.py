"""Actual machine-wide Inno Service A-only qualification on a fresh hosted VM.

No Service registration or operation is performed. The only installed machine
package is this candidate on a proven clean runner. B/C must be disabled; the
fixture never affirms a data-removal choice and never removes preexisting data.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import winreg

from awqm.windows_uninstall_transport import read_registered_service_member
from tools.installed_app_validation import (_probe_uninstall_native,_native_selector_role,
    _selector_radio_evidence,_uninstall_success_control,wait_for,_fixture_digest)

_REGISTRATION=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{39E547C5-189F-47E5-AC56-0881E132A87D}_is1"
_TITLE="AWQM 제거 범위 선택"


def require(value,message):
    if not value:raise RuntimeError(message)


def registration_exists():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,_REGISTRATION,0,winreg.KEY_READ|winreg.KEY_WOW64_64KEY):
            return True
    except FileNotFoundError:return False


def require_absent_service():
    sc=Path(os.environ["WINDIR"])/"System32"/"sc.exe"
    result=subprocess.run([str(sc),"query","AWQM"],capture_output=True,timeout=15)
    require(result.returncode==1060,"Hosted administrator fixture requires absent SCM registration")


def probe_selector(uninstaller,app,*,affirm_a):
    kernel,user,parents,token,inspect=_probe_uninstall_native()
    own=token(kernel.GetCurrentProcess())
    require(own["elevated"]==1 and own["session"]>0,"Hosted administrator fixture lacks interactive elevated token")
    user.GetDlgCtrlID.argtypes=(wintypes.HWND,);user.GetDlgCtrlID.restype=ctypes.c_int
    user.IsWindowVisible.argtypes=(wintypes.HWND,);user.IsWindowVisible.restype=wintypes.BOOL
    user.IsWindowEnabled.argtypes=(wintypes.HWND,);user.IsWindowEnabled.restype=wintypes.BOOL
    user.GetWindowTextW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetClassNameW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetWindowLongW.argtypes=(wintypes.HWND,ctypes.c_int);user.GetWindowLongW.restype=ctypes.c_long
    user.SendMessageTimeoutW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                                      wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype=wintypes.LPARAM
    visitor=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumWindows.argtypes=(visitor,wintypes.LPARAM)
    user.EnumChildWindows.argtypes=(wintypes.HWND,visitor,wintypes.LPARAM)

    def pid(hwnd):
        out=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(out));return out.value

    def title(hwnd):
        text=ctypes.create_unicode_buffer(512);user.GetWindowTextW(hwnd,text,len(text));return text.value

    def children(hwnd):
        rows=[]
        @visitor
        def visit(control,_):
            if len(rows)>=64:return False
            if pid(control)!=pid(hwnd) or not user.IsWindowVisible(control):return True
            text=ctypes.create_unicode_buffer(1024);count=ctypes.c_size_t()
            if not user.SendMessageTimeoutW(control,0x000D,len(text),ctypes.addressof(text),2,80,ctypes.byref(count)):return True
            cls=ctypes.create_unicode_buffer(64);user.GetClassNameW(control,cls,len(cls))
            kind="button" if cls.value.casefold() in ("button","tbutton","tnewbutton") else "static"
            style=int(user.GetWindowLongW(control,-16))&0xF
            rows.append((control,user.GetDlgCtrlID(control),kind,text.value,style))
            return True
        user.EnumChildWindows(hwnd,visit,0)
        return rows

    expected_digest=_fixture_digest(uninstaller)
    temp=Path(tempfile.gettempdir()).resolve(strict=True)
    original_hash=_fixture_digest(app)
    tree=subprocess.Popen([str(uninstaller)])
    clone_identity=None
    selector_identity=None
    try:
        def clone(pid_value,*,retained=False):
            try:
                original,ot=inspect(tree.pid)
                member,ct=inspect(pid_value)
                canonical=member.resolve(strict=True)
                if not (ot==ct==own and original.samefile(uninstaller) and
                        parents().get(pid_value)==tree.pid and canonical.is_relative_to(temp)
                        and not canonical.samefile(uninstaller) and _fixture_digest(canonical)==expected_digest):
                    return None
                return canonical,ct
            except (OSError,ValueError,RuntimeError):
                if retained and clone_identity is not None:
                    # The original file is deleted by Inno after A; retain
                    # exact previously observed clone identity/image digest.
                    try:
                        member,ct=inspect(pid_value);canonical=member.resolve(strict=True)
                        if ct==own and canonical==clone_identity[1] and _fixture_digest(canonical)==expected_digest:
                            return canonical,ct
                    except (OSError,ValueError,RuntimeError):pass
                return None
        def startup():
            found=[]
            @visitor
            def visit(hwnd,_):
                p=pid(hwnd)
                if not user.IsWindowVisible(hwnd) or not clone(p):return True
                rows=children(hwnd)
                if "Aruba Wireless Quality Monitor" not in " ".join([title(hwnd),*[r[3] for r in rows]]):return True
                yes=[r[0] for r in rows if r[1]==6];no=[r[0] for r in rows if r[1]==7]
                if len(yes)==len(no)==1:found.append((hwnd,p,yes[0]))
                return True
            user.EnumWindows(visit,0)
            return found[0] if len(found)==1 else None
        ordinary=wait_for("Exact elevated Inno ordinary confirmation unavailable",startup,timeout=25)
        require(startup()==ordinary and user.PostMessageW(ordinary[2],0x00F5,0,0),"Could not confirm exact disposable startup")
        def modal():
            hwnd=user.FindWindowW(None,_TITLE)
            if not hwnd or not user.IsWindowVisible(hwnd):return None
            helper=pid(hwnd)
            try:
                member,ht=inspect(helper)
                if ht!=own or not member.samefile(app):return None
                ancestry=parents();p=ancestry.get(helper)
                if ancestry.get(p)!=tree.pid:
                    parent,pt=inspect(p)
                    if pt!=own or not parent.samefile(app):return None
                    p=ancestry.get(p)
                observed=clone(p)
                return (hwnd,p,helper,observed[0]) if observed else None
            except (OSError,ValueError,RuntimeError,TypeError):return None
        selector_identity=wait_for("Verified elevated machine selector not observed",modal,timeout=30)
        hwnd,clone_pid,helper_pid,clone_path=selector_identity
        clone_identity=(clone_pid,clone_path)
        selector_observations=[]
        def selector_controls():
            if modal()!=selector_identity:return None
            radios=[];handles={};enabled={};default=[];unavailable=[];unknown_buttons=0
            for control,_,kind,text,style in children(hwnd):
                role=_native_selector_role(text.removesuffix(" (현재 사용할 수 없음)"),kind,style)
                if role is None:
                    if kind=="button":unknown_buttons+=1
                    continue
                if text.endswith(" (현재 사용할 수 없음)"):unavailable.append(role)
                if role in handles:return None
                handles[role]=control
                enabled[role]=bool(user.IsWindowEnabled(control))
                if role in (1101,1102,1103):
                    value=ctypes.c_size_t()
                    read=bool(user.SendMessageTimeoutW(control,0x00F0,0,0,2,80,ctypes.byref(value)))
                    radios.append((role,read,int(value.value)))
                if style==1:default.append(role)
            observation={"roles":sorted(handles),"enabled":enabled,"default":default,"unavailable_labels":sorted(unavailable),
                         "radio_readback":radios,"unknown_buttons":unknown_buttons}
            if selector_observations!=[observation]:
                selector_observations[:]=[observation]
                print(json.dumps({"negative_scope_selector":observation},sort_keys=True),flush=True)
            if (set(handles)!={1101,1102,1103,1001,2} or not _selector_radio_evidence(radios)
                    or default!=[2] or enabled!={1101:True,1102:False,1103:False,1001:True,2:True}
                    or sorted(unavailable)!=[1102,1103]):
                return None
            return handles
        controls=wait_for("Exact A default / disabled B,C / default Cancel unavailable",selector_controls,timeout=10)
        require(selector_controls()==controls,"Elevated selector changed")
        require(user.PostMessageW(controls[1001 if affirm_a else 2],0x00F5,0,0),"Could not choose only A or Cancel")
        if not affirm_a:
            tree.wait(timeout=25)
            require(app.is_file() and _fixture_digest(app)==original_hash and registration_exists(),
                    "Cancel changed the installed program")
            return {"default":"A","disabled":["B","C"],"default_action":"Cancel","cancel_preserved":True}
        dismissed=set()
        def finished():
            if tree.poll() is not None:return True
            found=[]
            @visitor
            def visit(dialog,_):
                p=pid(dialog)
                if p!=clone_pid or not user.IsWindowVisible(dialog) or not clone(p,retained=True):return True
                rows=[row[:4] for row in children(dialog)]
                ok=_uninstall_success_control(title(dialog),rows)
                if ok and not app.exists() and not registration_exists():found.append((dialog,ok))
                return True
            user.EnumWindows(visit,0)
            if len(found)==1 and found[0] not in dismissed:
                require(user.PostMessageW(found[0][1],0x00F5,0,0),"Could not dismiss exact final informational success")
                dismissed.add(found[0])
            return False
        wait_for("Program-only machine uninstall did not complete",finished,timeout=100)
        require(tree.returncode==0 and not app.exists() and not registration_exists(),"A failed to remove only the program")
        return {"a_program_removed":True,"a_registration_removed":True}
    finally:
        # Never click an unknown modal or terminate an unrelated process.
        if tree.poll() is None:
            try:
                current=modal()
                if current and current==selector_identity:user.PostMessageW(current[0],0x0010,0,0)
            except Exception:pass


def main():
    if (sys.platform!="win32" or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted" or os.environ.get("GITHUB_JOB")!="installed-app"
            or not ctypes.windll.shell32.IsUserAnAdmin()):
        raise RuntimeError("Fresh GitHub-hosted installed-app administrator fixture required")
    if len(sys.argv)!=3:raise RuntimeError("Expected candidate installer and evidence output")
    installer=Path(sys.argv[1]).resolve(strict=True);output=Path(sys.argv[2])
    if installer.name!="AWQM.exe":raise RuntimeError("Exact candidate EXE required")
    from win32com.shell import shell,shellcon
    program=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_PROGRAM_FILES,0,0))
    shared=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_COMMON_APPDATA,0,0))
    app=program/"AWQM"/"AWQM.exe";root=shared/"AWQM"
    require_absent_service()
    require(not registration_exists() and not any(path.exists() for path in (app.parent,program/"AWQM Setup",root)),
            "Pre-existing machine program or data; no fixture mutation")
    result=subprocess.run([str(installer),"/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/ALLUSERS"],timeout=120)
    require(result.returncode==0 and app.is_file() and registration_exists(),"Candidate machine installation failed")
    _,registered,program_scope=read_registered_service_member()
    uninstaller=Path(registered)
    require(Path(program_scope)==program and uninstaller.is_file(),"Exact machine Inno registration unavailable")
    # Deliberately incomplete synthetic Service scope: B/C must remain
    # unavailable even if protected-scope native qualification later exists.
    (root/"data").mkdir(parents=True)
    files={root/"data/radio_20000101.db":b"synthetic preservation history",
           root/"fixture-unclassified-preserve.txt":b"synthetic preservation unknown"}
    for path,data in files.items():path.write_bytes(data)
    before={path:_fixture_digest(path) for path in files}
    # Qualified execution must never make incomplete/unverified data eligible.
    # Check exact negative source admission separately; no caller-side
    # destructive proof or mutation is attempted.
    from awqm.service_reset_admission import Operation,review_service_scope
    from awqm.data_reset import Mode,StalePlan
    rejected=[]
    for mode in (Mode.HISTORY,Mode.FULL):
        try:review_service_scope(Operation.UNINSTALL,mode,authorized=lambda:True)
        except StalePlan:rejected.append(mode.value)
        else:raise RuntimeError("Incomplete synthetic Service scope unexpectedly admitted")
    require(rejected==["history","full"],"Exact invalid Service scope negative check failed")
    print(json.dumps({"invalid_service_scope_rejected":rejected},sort_keys=True),flush=True)
    def unchanged():
        return all(path.is_file() and _fixture_digest(path)==digest for path,digest in before.items()) and not (root/".awqm-reset-pending.json").exists()
    direct=subprocess.run([str(app),"--internal-service-uninstall-review"],timeout=20)
    require(direct.returncode==13 and unchanged(),"Direct admin helper invocation admitted or changed data")
    cancelled=probe_selector(uninstaller,app,affirm_a=False)
    require(unchanged(),"Cancel modified synthetic Service files")
    accepted=probe_selector(uninstaller,app,affirm_a=True)
    require(unchanged(),"Program-only A modified synthetic Service files")
    result={**cancelled,**accepted,"direct_invocation_blocked":True,
            "service_data_preserved_byte_exact":True,"destructive_service_b_c_tested":False}
    output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result,sort_keys=True),flush=True)
    # Only exact fixture-created files; no broad tree deletion.
    for path in files:path.unlink()
    (root/"data").rmdir();root.rmdir()


if __name__=="__main__":main()
