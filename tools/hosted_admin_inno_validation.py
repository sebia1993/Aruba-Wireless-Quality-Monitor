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


def probe_selector(uninstaller,app,*,affirm_a,data_choice=None,affirm_data=False,fixture=None,recovery=None,backed=False,cancel_picker=False,recovery_destination=None):
    # Positive Service B/C is compiled and exercised only in the separate
    # hosted verification reference, never the normal product qualification.
    positive=data_choice is not None
    if positive:
        from tools.hosted_service_inno_bc import QualificationFixture,require_qualification_host
        require_qualification_host()
        require(type(fixture) is QualificationFixture and data_choice in ("B","C")
                and not affirm_a and type(affirm_data) is bool,"Unavailable positive verification fixture")
        require(recovery in (None,"commit","rollback") and type(backed) is bool and ((recovery_destination is not None)==bool(recovery and backed)) and (not cancel_picker or backed and not affirm_data),
                "Independent verification cases required")
        fixture.assert_before(pending=bool(recovery))
        if recovery_destination:fixture.verify_snapshot(recovery_destination,data_choice)
    elif fixture is not None or affirm_data:
        raise RuntimeError("Unexpected Service data qualification arguments")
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
            hwnd=user.FindWindowW(None,"AWQM 서비스 데이터 관리" if recovery else _TITLE)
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
        def selector_controls():
            if modal()!=selector_identity:return None
            radios=[];handles={};enabled={};default=[]
            for control,_,kind,text,style in children(hwnd):
                role=_native_selector_role(text.removesuffix(" (현재 사용할 수 없음)"),kind,style)
                if role is None:continue
                if role in handles:return None
                handles[role]=control
                enabled[role]=bool(user.IsWindowEnabled(control))
                if role in (1101,1102,1103):
                    value=ctypes.c_size_t()
                    read=bool(user.SendMessageTimeoutW(control,0x00F0,0,0,2,80,ctypes.byref(value)))
                    radios.append((role,read,int(value.value)))
                if style==1:default.append(role)
            if (set(handles)!={1101,1102,1103,1001,2} or not _selector_radio_evidence(radios)
                    or default!=[2] or enabled!={1101:True,1102:positive,1103:positive,1001:True,2:True}):
                return None
            return handles
        if recovery:
            # Pending exact transaction bypasses the fresh A/B/C selector.
            # Inspect and select only the two native recovery radio labels
            # under the same verified helper/clone process identity.
            def recovery_controls():
                current=modal()
                if current is None or current[1:]!=selector_identity[1:]:return None
                h=current[0];roles={}
                for c,ident,kind,label,style in children(h):
                    if kind=="button" and style in (4,9) and label in (
                        "기존 승인 작업 완료 방향으로 복구","기존 승인 작업의 원상복구"):
                        result=ctypes.c_size_t()
                        if not user.SendMessageTimeoutW(c,0x00F0,0,0,2,80,ctypes.byref(result)):return None
                        roles[label]=(c,result.value)
                    if kind=="button" and style in (0,1) and label=="선택한 작업 검토":roles["continue"]=(c,style)
                    if kind=="button" and style==1 and label in ("Cancel","취소"):roles["cancel"]=(c,style)
                expected={"기존 승인 작업 완료 방향으로 복구","기존 승인 작업의 원상복구","continue","cancel"}
                return (h,roles) if set(roles)==expected else None
            selection=wait_for("Existing protected recovery selector unavailable",recovery_controls,timeout=30)
            target="기존 승인 작업 완료 방향으로 복구" if recovery=="commit" else "기존 승인 작업의 원상복구"
            other="기존 승인 작업의 원상복구" if recovery=="commit" else "기존 승인 작업 완료 방향으로 복구"
            require(selection[1][target][1]==selection[1][other][1]==0,"Recovery unexpectedly preselected")
            require(user.PostMessageW(selection[1][target][0],0x00F5,0,0),"Cannot select exact recovery disposition")
            def selected_recovery():
                current=recovery_controls()
                return current if current and current[0]==selection[0] and current[1][target][1]==1 and current[1][other][1]==0 else None
            chosen=wait_for("Exact recovery disposition not selected",selected_recovery,timeout=5)
            require(selected_recovery()==chosen and user.PostMessageW(chosen[1]["continue"][0],0x00F5,0,0),"Cannot review recovery")
            def recovery_confirmation():
                current=modal()
                if current is None or current[1:]!=selector_identity[1:]:return None
                h=current[0];rows=children(h);labels=" ".join(r[3] for r in rows)
                expected="서비스 수집 이력 초기화" if data_choice=="B" else "서비스 전체 초기화"
                disposition_label="완료 방향으로 복구" if recovery=="commit" else "원상복구"
                if (expected not in labels or "%ProgramData%" not in labels or disposition_label not in labels
                    or backed and "검증된 외부 부분 백업을 사용합니다." not in labels
                    or f"삭제 파일: {fixture.target_counts[data_choice][0]}개" not in labels
                    or f"혼합 DB 일부 기록: {fixture.target_counts[data_choice][1]}개" not in labels):return None
                buttons={i:[(c,style) for c,ident,kind,label,style in rows if kind=="button" and ident==i] for i in (2,6,7)}
                if any(len(v)!=1 for v in buttons.values()) or buttons[2][0][1]!=1:return None
                return h,buttons[6 if affirm_data else 2][0][0]
            final=wait_for("Exact separate recovery confirmation unavailable",recovery_confirmation,timeout=30)
            fixture.assert_before(pending=True)
            require(recovery_confirmation()==final and user.PostMessageW(final[1],0x00F5,0,0),"Cannot confirm exact recovery")
            if not affirm_data:
                tree.wait(timeout=40)
                fixture.assert_before(pending=True)
                if recovery_destination:fixture.verify_snapshot(recovery_destination,data_choice)
                require(app.is_file() and _fixture_digest(app)==original_hash and registration_exists(),"Recovery Cancel altered program")
                return {"recovery":recovery,"final_confirmation_cancelled":True,"marker_and_data_preserved":True}
            def recovery_success():
                current=modal()
                if current is None or current[1:]!=selector_identity[1:]:return None
                h=current[0];rows=children(h);labels=" ".join(r[3] for r in rows)
                expected="복구가 완료되었습니다. 프로그램 제거는 진행하지 않습니다." if recovery=="rollback" else "선택한 서비스 데이터 처리가 완료되었습니다."
                if expected not in labels:return None
                buttons=[c for c,_,kind,label,_ in rows if kind=="button" and label.replace("&","").strip().casefold() in ("ok","확인")]
                return (h,buttons[0]) if len(buttons)==1 else None
            done=wait_for("Verified protected recovery outcome unavailable",recovery_success,timeout=100)
            fixture.assert_after(data_choice,backup=backed,disposition=recovery,destination=recovery_destination)
            require(recovery_success()==done and user.PostMessageW(done[1],0x00F5,0,0),"Cannot dismiss verified recovery")
            if recovery=="rollback":
                tree.wait(timeout=40)
                require(app.is_file() and _fixture_digest(app)==original_hash and registration_exists(),"Rollback removed program")
                return {"recovery":recovery,"exact_terminal":True,"data_byte_exact":True,"program_preserved":True}
        else:
            controls=wait_for("Exact A default / expected B,C availability / default Cancel unavailable",selector_controls,timeout=15)
            require(selector_controls()==controls,"Elevated selector changed")
        if positive and not recovery:
            chosen={"B":1102,"C":1103}[data_choice]
            require(user.PostMessageW(controls[chosen],0x00F5,0,0),"Could not select exact synthetic data option")
            def selected():
                if modal()!=selector_identity:return False
                result={}
                for role in (1101,1102,1103):
                    value=ctypes.c_size_t()
                    if not user.SendMessageTimeoutW(controls[role],0x00F0,0,0,2,80,ctypes.byref(value)):
                        return False
                    result[role]=value.value
                return result=={role:int(role==chosen) for role in (1101,1102,1103)}
            wait_for("Exact Service data choice not settled",selected,timeout=5)
            require(selected() and user.PostMessageW(controls[1001],0x00F5,0,0),"Cannot enter separate Service review")
            title_service="AWQM 서비스 데이터 관리"
            def service_dialog():
                h=user.FindWindowW(None,title_service)
                if not h or pid(h)!=helper_pid or not user.IsWindowVisible(h):return None
                try:
                    member,ht=inspect(helper_pid)
                    if ht!=own or not member.samefile(app) or not clone(clone_pid):return None
                    ancestry=parents();p=ancestry.get(helper_pid)
                    if p!=clone_pid:
                        bootstrap,bt=inspect(p)
                        if bt!=own or not bootstrap.samefile(app) or ancestry.get(p)!=clone_pid:return None
                    return h
                except (OSError,ValueError,RuntimeError,TypeError):return None
            def backup_selector():
                h=service_dialog()
                if not h:return None
                roles={}
                for control,_,kind,text,style in children(h):
                    if kind=="button" and style in (4,9) and text in (
                        "백업 없이 진행","검증 가능한 부분 백업을 외부 폴더에 저장"):
                        value=ctypes.c_size_t()
                        if not user.SendMessageTimeoutW(control,0x00F0,0,0,2,80,ctypes.byref(value)):return None
                        roles[text]=(control,value.value)
                    if kind=="button" and style in (0,1) and text=="선택한 작업 검토":roles["continue"]=(control,style)
                    if kind=="button" and style==1 and text in ("Cancel","취소"):roles["cancel"]=(control,style)
                return (h,roles) if set(roles)=={"백업 없이 진행","검증 가능한 부분 백업을 외부 폴더에 저장","continue","cancel"} else None
            backup=wait_for("Explicit Service backup choice unavailable",backup_selector,timeout=45)
            require(backup[1]["백업 없이 진행"][1]==0 and backup[1]["검증 가능한 부분 백업을 외부 폴더에 저장"][1]==0,
                    "Service backup selection unexpectedly has default")
            target="검증 가능한 부분 백업을 외부 폴더에 저장" if backed else "백업 없이 진행"
            other="백업 없이 진행" if backed else "검증 가능한 부분 백업을 외부 폴더에 저장"
            require(user.PostMessageW(backup[1][target][0],0x00F5,0,0),"Cannot select exact synthetic backup option")
            def backup_selected():
                current=backup_selector()
                return current if current and current[0]==backup[0] and current[1][target][1]==1 and current[1][other][1]==0 else None
            b=wait_for("Exact Service backup decision not settled",backup_selected,timeout=5)
            destination=fixture.create_destination() if backed else None
            if backed and not cancel_picker:
                from awqm.service_reset_admission import Operation
                from awqm.data_reset import Mode
                from awqm.service_reset_host_backend import review_host_admin_service_transaction
                from awqm import service_reset_backup_native as native
                try:
                    # Independent read-only review does not reuse the actual
                    # UI proof, grant consent, or copy a payload. Distinguish
                    # invalid intended filesystem target from picker error.
                    base=review_host_admin_service_transaction(Operation.UNINSTALL,
                        Mode.HISTORY if data_choice=="B" else Mode.FULL,authorized=lambda:True)
                    reviewed=native.review_service_external_backup(base,destination,
                        authorized=lambda:True,partial_acknowledged=True)
                    require(Path(reviewed.destination)==destination and not list(destination.iterdir()),
                            "Independent destination review changed scope")
                except Exception as exc:
                    kind=type(exc).__name__
                    if kind not in ("RecoveryRequired","StalePlan","OSError","PermissionError","ValueError","RuntimeError","TypeError"):
                        kind="other"
                    print(json.dumps({"independent_destination_review":False,
                        "native_stage":native.VERIFICATION_BACKUP_STAGE,"error":kind}),flush=True)
                    raise RuntimeError("Read-only exact intended native destination admission failed") from None
                print(json.dumps({"independent_destination_review":True,"destination_empty":True}),flush=True)
            require(backup_selected()==b and user.PostMessageW(b[1]["continue"][0],0x00F5,0,0),"Could not enter final approval")
            if backed:
                # Only the exact helper's native folder chooser may receive a
                # synthetic existing protected directory. No caller path is
                # passed to the product or selection helper.
                folder_observations=[]
                def folder_dialog():
                    found=[];observed=[]
                    @visitor
                    def visit(h,_):
                        if pid(h)!=helper_pid or not user.IsWindowVisible(h):return True
                        rows=children(h)
                        prompt="기존의 별도 보호된 백업 폴더 선택" in " ".join(r[3] for r in rows)
                        trees=[];edits=[]
                        for c,_,kind,label,style in rows:
                            cls=ctypes.create_unicode_buffer(64)
                            user.GetClassNameW(c,cls,len(cls))
                            if cls.value.casefold()=="systreeview32":trees.append(c)
                            if cls.value.casefold()=="edit":edits.append(c)
                        ok=[c for c,ident,kind,label,style in rows if kind=="button" and ident==1]
                        cancel=[c for c,ident,kind,label,style in rows if kind=="button" and ident==2]
                        observed.append({"prompt":prompt,"tree_count":len(trees),"edit_count":len(edits),
                                         "ok_count":len(ok),"cancel_count":len(cancel)})
                        if prompt and len(trees)==len(edits)==len(ok)==len(cancel)==1:
                            found.append((h,edits[0],ok[0],cancel[0]))
                        return True
                    user.EnumWindows(visit,0)
                    if observed!=folder_observations:
                        folder_observations[:]=observed
                        print(json.dumps({"folder_chooser_controls":observed},sort_keys=True),flush=True)
                    try:
                        member,ht=inspect(helper_pid)
                        if ht!=own or not member.samefile(app) or not clone(clone_pid):return None
                        ancestry=parents();p=ancestry.get(helper_pid)
                        if p!=clone_pid:
                            bootstrap,bt=inspect(p)
                            if bt!=own or not bootstrap.samefile(app) or ancestry.get(p)!=clone_pid:return None
                    except (OSError,ValueError,RuntimeError,TypeError):return None
                    return found[0] if len(found)==1 else None
                folder=wait_for("Native editable protected folder chooser unavailable",folder_dialog,timeout=30)
                # A real supported native text box, not a fixture product API.
                typed=ctypes.create_unicode_buffer(str(destination));result=ctypes.c_size_t()
                require(folder_dialog()==folder and user.SendMessageTimeoutW(folder[1],0x000C,0,
                    ctypes.addressof(typed),2,500,ctypes.byref(result)),"Cannot type exact synthetic destination")
                def typed_folder():
                    if folder_dialog()!=folder:return None
                    text=ctypes.create_unicode_buffer(2048);received=ctypes.c_size_t()
                    if not user.SendMessageTimeoutW(folder[1],0x000D,len(text),ctypes.addressof(text),2,100,ctypes.byref(received)):return None
                    return folder if text.value==str(destination) and user.IsWindowEnabled(folder[3] if cancel_picker else folder[2]) else None
                entered=wait_for("Exact typed destination did not settle",typed_folder,timeout=10)
                require(typed_folder()==entered and user.PostMessageW(entered[3] if cancel_picker else entered[2],0x00F5,0,0),
                        "Cannot confirm/cancel exact native destination")
                if cancel_picker:
                    tree.wait(timeout=30)
                    fixture.assert_before()
                    require(not list(destination.iterdir()) and app.is_file() and _fixture_digest(app)==original_hash
                            and registration_exists(),"Native folder cancellation altered data/program or copied payload")
                    return {"native_picker_cancelled":True,"destination_empty":True,"data_byte_exact":True}
                approval_observations=[]
                def backup_confirmation():
                    h=service_dialog()
                    if not h:
                        folder_dialog() # observe whether shell chooser remains
                        if tree.poll() is not None:raise RuntimeError("Native helper closed before backup review")
                        return None
                    rows=children(h);labels=" ".join(r[3] for r in rows)
                    import re
                    diag=re.search(r"\[fixture-stage:([a-z-]+);native-stage:([a-z-]+);error:([A-Za-z]+);shape:([01])\]",labels)
                    fields={"coverage":"외부 백업 가능" in labels,"credentials":"계정·자격 증명 제외" in labels,
                            "destination_label":"검증된 외부 백업 위치:" in labels,
                            "exact_destination":f"검증된 외부 백업 위치: {destination}" in labels,
                            "copy_prompt":"선택한 외부 보호 폴더에 백업을 생성하시나요?" in labels,
                            "blocked":"서비스 데이터 범위 또는 보호된 작업 완료를 확인하지 못했습니다." in labels,
                            "yes_count":sum(kind=="button" and ident==6 for _,ident,kind,_,_ in rows),
                            "cancel_default_count":sum(kind=="button" and ident==2 and style==1 for _,ident,kind,_,style in rows)}
                    if diag:fields["diagnostic"]={"stage":diag[1],"native_stage":diag[2],"error":diag[3],"selected_fixture_shape":diag[4]=="1"}
                    if approval_observations!=[fields]:
                        approval_observations[:]=[fields]
                        print(json.dumps({"copy_approval_controls":fields},sort_keys=True),flush=True)
                    if fields["blocked"]:raise RuntimeError("Native protected destination review blocked before copy")
                    if fields["copy_prompt"] and fields["destination_label"] and not fields["exact_destination"]:
                        raise RuntimeError("Native review returned different destination; copy not approved")
                    if ("외부 백업 가능" not in labels or "계정·자격 증명 제외" not in labels
                        or f"검증된 외부 백업 위치: {destination}" not in labels
                        or "선택한 외부 보호 폴더에 백업을 생성하시나요?" not in labels):return None
                    ok=[c for c,ident,kind,label,style in rows if kind=="button" and ident==6]
                    cancel=[c for c,ident,kind,label,style in rows if kind=="button" and ident==2 and style==1]
                    return (h,ok[0]) if len(ok)==len(cancel)==1 else None
                separate=wait_for("Explicit separate backup creation approval unavailable",backup_confirmation,timeout=30)
                require(not list(destination.iterdir()) and backup_confirmation()==separate
                        and user.PostMessageW(separate[1],0x00F5,0,0),"Cannot separately approve synthetic backup")
            final_observations=[]
            def final_confirmation():
                h=service_dialog()
                if not h:return None
                rows=children(h);labels=" ".join(text for _,_,_,text,_ in rows)
                expected="서비스 수집 이력 초기화" if data_choice=="B" else "서비스 전체 초기화"
                import re
                diag=re.search(r"\[fixture-stage:([a-z-]+);native-stage:([a-z-]+);error:([A-Za-z]+);shape:([01])\]",labels)
                observation={"mode":expected in labels,"destination":f"검증된 외부 백업 위치: {destination}" in labels,
                    "files":f"삭제 파일: {fixture.target_counts[data_choice][0]}개" in labels,
                    "mixed":f"혼합 DB 일부 기록: {fixture.target_counts[data_choice][1]}개" in labels,
                    "final_prompt":"선택한 백업 방식" in labels,"blocked":"서비스 데이터 범위 또는 보호된 작업 완료를 확인하지 못했습니다." in labels}
                if diag:observation["diagnostic"]={"stage":diag[1],"native_stage":diag[2],"error":diag[3],"selected_fixture_shape":diag[4]=="1"}
                if final_observations!=[observation]:
                    final_observations[:]=[observation]
                    print(json.dumps({"final_approval_controls":observation},sort_keys=True),flush=True)
                if observation["blocked"]:raise RuntimeError("Native backup or final review blocked; no deletion approved")
                if (expected not in labels or "%ProgramData%" not in labels or ("검증된 외부 부분 백업을 사용합니다." if backed else "백업 없이 진행합니다.") not in labels
                        or backed and f"검증된 외부 백업 위치: {destination}" not in labels
                        or "삭제 파일:" not in labels or "선택한 백업 방식" not in labels
                        or f"삭제 파일: {fixture.target_counts[data_choice][0]}개" not in labels
                        or f"혼합 DB 일부 기록: {fixture.target_counts[data_choice][1]}개" not in labels):
                    return None
                buttons={ident:[(control,style) for control,i,kind,_,style in rows if kind=="button" and i==ident] for ident in (2,6,7)}
                if any(len(v)!=1 for v in buttons.values()) or buttons[2][0][1]!=1:return None
                return h,buttons[6 if affirm_data else 2][0][0]
            final=wait_for("Exact Service mode/counts separate confirmation unavailable",final_confirmation,timeout=55)
            fixture.assert_before()
            if backed:fixture.verify_snapshot(destination,data_choice)
            require(final_confirmation()==final and user.PostMessageW(final[1],0x00F5,0,0),"Could not confirm/cancel exact fixture")
            if affirm_data:
                def data_success():
                    h=service_dialog()
                    if not h:return None
                    rows=children(h);labels=" ".join(text for _,_,_,text,_ in rows)
                    if ("선택한 서비스 데이터 처리가 완료되었습니다." not in labels
                            or "서비스는 자동 시작하지 않았습니다." not in labels):return None
                    buttons=[c for c,_,kind,text,_ in rows if kind=="button" and text.replace("&","").strip().casefold() in ("ok","확인")]
                    return (h,buttons[0]) if len(buttons)==1 else None
                done=wait_for("Exact verified Service data completion unavailable",data_success,timeout=100)
                fixture.assert_after(data_choice,backup=backed,destination=destination)
                require(data_success()==done and user.PostMessageW(done[1],0x00F5,0,0),"Could not dismiss exact data completion")
            else:
                tree.wait(timeout=30)
                fixture.assert_before()
                if backed:fixture.verify_snapshot(destination,data_choice)
                require(app.is_file() and _fixture_digest(app)==original_hash and registration_exists(),
                    "Service final Cancel modified installed program")
                return {"mode":data_choice,"b_c_enabled":[True,True],"default_action":"Cancel",
                        "final_confirmation_cancelled":True,"data_byte_exact":True,"backed":backed,"separate_backup_confirmation":backed}
        elif not recovery:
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
        if positive:
            fixture.assert_after(data_choice,backup=backed,disposition=recovery or "commit")
            return {"mode":data_choice,"program_removed":True,"registration_removed":True,
                    "verified_data_outcome":True,"separate_final_confirmation":True,
                    "no_backup_selected_explicitly":not backed and not recovery,"recovery":recovery,"backed":backed}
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
