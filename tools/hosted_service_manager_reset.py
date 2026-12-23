"""VERIFICATION ONLY: installed manager on fresh hosted VM, disabled synthetic SCM.

The actual registered account, binary and ACL are proved before/after. No
service start, SSH, gear, prior files or release artifact are admitted.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from tools.hosted_service_inno_bc import (require_qualification_host,seed_fixture,
    _native_service_root,_REF,require,registration_exists,require_absent_service,_fixture_digest)
from tools.hosted_scm_validation import provision_account
from tools.installed_app_validation import _probe_uninstall_native,wait_for


def exercise(app,fixture,choice,*,affirm,cancel_picker=False):
    require_qualification_host()
    fixture.assert_before()
    app_digest=_fixture_digest(app)
    kernel,user,parents,token,inspect=_probe_uninstall_native()
    own=token(kernel.GetCurrentProcess())
    require(own["elevated"]==1 and own["session"]>0,"Fixture manager token not elevated interactive")
    user.GetDlgCtrlID.argtypes=(wintypes.HWND,);user.GetDlgCtrlID.restype=ctypes.c_int
    user.IsWindowVisible.argtypes=(wintypes.HWND,);user.IsWindowVisible.restype=wintypes.BOOL
    user.IsWindowEnabled.argtypes=(wintypes.HWND,);user.IsWindowEnabled.restype=wintypes.BOOL
    user.GetClassNameW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
    user.GetWindowLongW.argtypes=(wintypes.HWND,ctypes.c_int);user.GetWindowLongW.restype=ctypes.c_long
    user.SendMessageTimeoutW.argtypes=(wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                                      wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t))
    user.SendMessageTimeoutW.restype=wintypes.LPARAM
    visitor=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.EnumChildWindows.argtypes=(wintypes.HWND,visitor,wintypes.LPARAM)
    destination=fixture.create_destination()
    if not cancel_picker:
        from awqm.service_reset_host_backend import review_host_admin_service_transaction
        from awqm.service_reset_admission import Operation
        from awqm.data_reset import Mode
        from awqm import service_reset_backup_native as native
        try:
            base=review_host_admin_service_transaction(Operation.RESET, Mode.HISTORY if choice=="B" else Mode.FULL,
                        authorized=lambda:True)
            reviewed=native.review_service_external_backup(base,destination,authorized=lambda:True,partial_acknowledged=True)
            require(Path(reviewed.destination)==destination and not list(destination.iterdir()),
                    "Independent registered destination review changed scope")
        except Exception as exc:
            kind=type(exc).__name__
            if kind not in ("RecoveryRequired","StalePlan","OSError","PermissionError","ValueError","RuntimeError","TypeError"):
                kind="other"
            print(json.dumps({"independent_destination_review":False,"native_stage":native.VERIFICATION_BACKUP_STAGE,
                              "error":kind}),flush=True)
            raise RuntimeError("Read-only exact intended registered destination admission failed") from None
        print(json.dumps({"independent_destination_review":True,"destination_empty":True}),flush=True)
    proc=subprocess.Popen([str(app),"--manager","data-reset"])
    def pid(hwnd):
        out=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(out));return out.value
    def modal():
        hwnd=user.FindWindowW(None,"AWQM 서비스 데이터 관리")
        if not hwnd or not user.IsWindowVisible(hwnd):return None
        process=pid(hwnd)
        try:
            image,authority=inspect(process);launch,lt=inspect(proc.pid)
            if (authority!=own or lt!=own or not image.samefile(app) or not launch.samefile(app)
                    or process!=proc.pid and parents().get(process)!=proc.pid):return None
            return hwnd,process
        except (OSError,ValueError,RuntimeError,TypeError):return None
    def rows(hwnd):
        items=[]
        @visitor
        def visit(control,_):
            if len(items)>=64:return False
            if pid(control)!=pid(hwnd) or not user.IsWindowVisible(control):return True
            buf=ctypes.create_unicode_buffer(1024);count=ctypes.c_size_t()
            if not user.SendMessageTimeoutW(control,0x000D,len(buf),ctypes.addressof(buf),2,80,ctypes.byref(count)):return True
            cls=ctypes.create_unicode_buffer(64);user.GetClassNameW(control,cls,len(cls))
            items.append((control,user.GetDlgCtrlID(control),cls.value.casefold()=="button",buf.value,
                          int(user.GetWindowLongW(control,-16))&0xF))
            return True
        user.EnumChildWindows(hwnd,visit,0)
        return items
    initial=wait_for("Verified installed manager dialog unavailable",modal,timeout=35)
    def select_radio(target,other):
        def poll():
            here=modal()
            if here is None or here[1]!=initial[1]:return None
            h=here[0];roles={}
            for c,ident,button,label,style in rows(h):
                if button and style in (4,9) and label in (target,other):
                    value=ctypes.c_size_t()
                    if not user.SendMessageTimeoutW(c,0x00F0,0,0,2,80,ctypes.byref(value)):return None
                    roles[label]=(c,int(value.value))
                if button and style in (0,1) and label=="선택한 작업 검토":roles["continue"]=(c,style)
                if button and style==1 and label in ("Cancel","취소"):roles["cancel"]=(c,style)
            return h,roles if set(roles)=={target,other,"continue","cancel"} else {}
        data=wait_for("Exact native manager radio choices unavailable",lambda:(row if (row:=poll()) and row[1] else None),timeout=30)
        require(data[1][target][1]==data[1][other][1]==0,"Unexpected default destructive manager radio")
        require(poll()==data and user.PostMessageW(data[1][target][0],0x00F5,0,0),"Cannot select exact manager option")
        def selected():
            new=poll()
            return new if new and new[0]==data[0] and new[1] and new[1][target][1]==1 and new[1][other][1]==0 else None
        exact=wait_for("Exact manager radio did not settle",selected,timeout=5)
        require(selected()==exact and user.PostMessageW(exact[1]["continue"][0],0x00F5,0,0),"Cannot enter exact manager review")
    history="수집 이력 초기화 (장비·계정·설정·메모 보존)"
    full="전체 초기화 (서비스 데이터·장비 계정 삭제)"
    select_radio(history if choice=="B" else full,full if choice=="B" else history)
    select_radio("검증 가능한 부분 백업을 외부 폴더에 저장","백업 없이 진행")
    # Real native Shell tree owned by exact installed manager. No path supplied
    # to the product invocation, only user-facing native chooser selection.
    user.EnumWindows.argtypes=(visitor,wintypes.LPARAM)
    observations=[]
    def folder_dialog():
        found=[];observed=[]
        @visitor
        def visit(h,_):
            if pid(h)!=initial[1] or not user.IsWindowVisible(h):return True
            controls=rows(h);prompt="기존의 별도 보호된 백업 폴더 선택" in " ".join(r[3] for r in controls)
            trees=[];edits=[]
            for c,_,_,_,_ in controls:
                cls=ctypes.create_unicode_buffer(64);user.GetClassNameW(c,cls,len(cls))
                if cls.value.casefold()=="systreeview32":trees.append(c)
                if cls.value.casefold()=="edit":edits.append(c)
            ok=[c for c,i,button,_,_ in controls if button and i==1]
            cancel=[c for c,i,button,_,_ in controls if button and i==2]
            observed.append({"prompt":prompt,"tree_count":len(trees),"edit_count":len(edits),"ok_count":len(ok),"cancel_count":len(cancel)})
            if prompt and len(trees)==len(edits)==len(ok)==len(cancel)==1:found.append((h,edits[0],ok[0],cancel[0]))
            return True
        user.EnumWindows(visit,0)
        if observed!=observations:
            observations[:]=observed
            print(json.dumps({"folder_chooser_controls":observed},sort_keys=True),flush=True)
        try:
            image,authority=inspect(initial[1]);launch,lt=inspect(proc.pid)
            if authority!=own or lt!=own or not image.samefile(app) or not launch.samefile(app):return None
            if initial[1]!=proc.pid and parents().get(initial[1])!=proc.pid:return None
        except (OSError,ValueError,RuntimeError,TypeError):return None
        return found[0] if len(found)==1 else None
    folder=wait_for("Native exact manager folder chooser unavailable",folder_dialog,timeout=30)
    require(folder_dialog()==folder,"Folder selector identity changed")
    typed=ctypes.create_unicode_buffer(str(destination));result=ctypes.c_size_t()
    require(folder_dialog()==folder and user.SendMessageTimeoutW(folder[1],0x000C,0,
        ctypes.addressof(typed),2,500,ctypes.byref(result)),"Cannot type exact synthetic registered destination")
    def typed_folder():
        if folder_dialog()!=folder:return None
        buf=ctypes.create_unicode_buffer(2048);received=ctypes.c_size_t()
        if not user.SendMessageTimeoutW(folder[1],0x000D,len(buf),ctypes.addressof(buf),2,100,ctypes.byref(received)):return None
        return folder if buf.value==str(destination) and user.IsWindowEnabled(folder[3] if cancel_picker else folder[2]) else None
    entered=wait_for("Exact registered folder edit did not settle",typed_folder,timeout=10)
    require(typed_folder()==entered and user.PostMessageW(entered[3] if cancel_picker else entered[2],0x00F5,0,0),
            "Cannot confirm/cancel exact registered destination")
    if cancel_picker:
        proc.wait(timeout=40)
        fixture.assert_before()
        require(not list(destination.iterdir()) and registration_exists() and _fixture_digest(app)==app_digest,
                "Registered folder cancellation altered data/program or copied payload")
        return {"native_picker_cancelled":True,"destination_empty":True,"data_byte_exact":True}
    approval_observations=[]
    def backup_confirmation():
        here=modal()
        if here is None or here[1]!=initial[1]:
            folder_dialog()
            if proc.poll() is not None:raise RuntimeError("Registered manager exited before copy review")
            return None
        h=here[0];controls=rows(h);labels=" ".join(r[3] for r in controls)
        import re
        diag=re.search(r"\[fixture-stage:([a-z-]+);native-stage:([a-z-]+);error:([A-Za-z]+);shape:([01])\]",labels)
        fields={"coverage":"외부 백업 가능" in labels,"credentials":"계정·자격 증명 제외" in labels,
                "destination_label":"검증된 외부 백업 위치:" in labels,"exact_destination":f"검증된 외부 백업 위치: {destination}" in labels,
                "copy_prompt":"선택한 외부 보호 폴더에 백업을 생성하시나요?" in labels,
                "blocked":"서비스 데이터 범위 또는 보호된 작업 완료를 확인하지 못했습니다." in labels}
        if diag:fields["diagnostic"]={"stage":diag[1],"native_stage":diag[2],"error":diag[3],"selected_fixture_shape":diag[4]=="1"}
        if approval_observations!=[fields]:
            approval_observations[:]=[fields]
            print(json.dumps({"copy_approval_controls":fields},sort_keys=True),flush=True)
        if fields["blocked"]:raise RuntimeError("Native registered destination review blocked before copy")
        if fields["copy_prompt"] and fields["destination_label"] and not fields["exact_destination"]:
            raise RuntimeError("Native registered review returned different destination; copy not approved")
        if ("외부 백업 가능" not in labels or "계정·자격 증명 제외" not in labels
            or f"검증된 외부 백업 위치: {destination}" not in labels
            or "선택한 외부 보호 폴더에 백업을 생성하시나요?" not in labels):return None
        ok=[c for c,ident,button,label,style in controls if button and ident==6]
        cancel=[c for c,ident,button,label,style in controls if button and ident==2 and style==1]
        return (h,ok[0]) if len(ok)==len(cancel)==1 else None
    separate=wait_for("Separate explicit manager backup consent missing",backup_confirmation,timeout=30)
    require(not list(destination.iterdir()) and backup_confirmation()==separate and
            user.PostMessageW(separate[1],0x00F5,0,0),"Cannot explicitly approve exact backup copy")
    final_observations=[]
    def final():
        here=modal()
        if here is None or here[1]!=initial[1]:return None
        h=here[0];controls=rows(h);labels=" ".join(r[3] for r in controls)
        expected="서비스 수집 이력 초기화" if choice=="B" else "서비스 전체 초기화"
        import re
        diag=re.search(r"\[fixture-stage:([a-z-]+);native-stage:([a-z-]+);error:([A-Za-z]+);shape:([01])\]",labels)
        observation={"mode":expected in labels,"destination":f"검증된 외부 백업 위치: {destination}" in labels,
            "files":f"삭제 파일: {fixture.target_counts[choice][0]}개" in labels,
            "mixed":f"혼합 DB 일부 기록: {fixture.target_counts[choice][1]}개" in labels,
            "final_prompt":"선택한 백업 방식" in labels,"blocked":"서비스 데이터 범위 또는 보호된 작업 완료를 확인하지 못했습니다." in labels}
        if diag:observation["diagnostic"]={"stage":diag[1],"native_stage":diag[2],"error":diag[3],"selected_fixture_shape":diag[4]=="1"}
        if final_observations!=[observation]:
            final_observations[:]=[observation]
            print(json.dumps({"final_approval_controls":observation},sort_keys=True),flush=True)
        if observation["blocked"]:raise RuntimeError("Native registered backup/final review blocked; no deletion approved")
        if (expected not in labels or "%ProgramData%" not in labels or "검증된 외부 부분 백업을 사용합니다." not in labels
            or f"검증된 외부 백업 위치: {destination}" not in labels
            or "Windows 서비스 등록·실행 계정·접근 권한과 설치 파일은 유지합니다." not in labels
            or f"삭제 파일: {fixture.target_counts[choice][0]}개" not in labels
            or f"혼합 DB 일부 기록: {fixture.target_counts[choice][1]}개" not in labels):return None
        buttons={i:[(c,style) for c,ident,button,label,style in controls if button and ident==i] for i in (2,6,7)}
        if any(len(v)!=1 for v in buttons.values()) or buttons[2][0][1]!=1:return None
        return h,buttons[6 if affirm else 2][0][0]
    confirm=wait_for("Exact registered Service reset confirmation missing",final,timeout=45)
    fixture.assert_before()
    fixture.verify_snapshot(destination,choice)
    require(final()==confirm and user.PostMessageW(confirm[1],0x00F5,0,0),"Cannot confirm/cancel exact manager reset")
    if not affirm:
        proc.wait(timeout=45)
        fixture.assert_before()
        fixture.verify_snapshot(destination,choice)
        require(registration_exists() and _fixture_digest(app)==app_digest,"Manager cancel altered installation")
        return {"cancelled":True,"data_byte_exact":True,"registration_unchanged":True}
    def success():
        here=modal()
        if here is None or here[1]!=initial[1]:return None
        h=here[0];controls=rows(h);labels=" ".join(r[3] for r in controls)
        if choice=="C":
            if ("서비스 전체 초기화를 완료했습니다." not in labels or "서비스 수집 설정을 재설정한 후 시작하세요." not in labels):return None
        elif "선택한 서비스 데이터 처리가 완료되었습니다." not in labels:return None
        if "서비스는 자동 시작하지 않았습니다." not in labels:return None
        ok=[c for c,_,button,label,_ in controls if button and label.replace("&","").strip().casefold() in ("ok","확인")]
        return (h,ok[0]) if len(ok)==1 else None
    done=wait_for("Verified registered Service reset outcome unavailable",success,timeout=110)
    fixture.assert_after(choice,backup=True,destination=destination)
    require(registration_exists() and _fixture_digest(app)==app_digest and success()==done,
            "Registered Service/program changed after reset")
    require(user.PostMessageW(done[1],0x00F5,0,0),"Cannot dismiss verified reset")
    proc.wait(timeout=40)
    fixture.assert_after(choice,backup=True)
    return {"completed":True,"exact_terminal":True,"registration_unchanged":True,"program_preserved":True,
            "service_started":False,"full_reconfigure_notice":choice=="C"}


def main():
    require_qualification_host()
    if len(sys.argv)!=4 or sys.argv[3] not in ("B","C"):raise RuntimeError("Exact synthetic reset B/C case needed")
    installer=Path(sys.argv[1]).resolve(strict=True);output=Path(sys.argv[2]);choice=sys.argv[3]
    require(installer.name=="AWQM.exe","Exact private candidate installer required")
    from win32com.shell import shell,shellcon
    import win32service as scm,win32net
    from awqm.winservice import unified_command
    from awqm.service_reset_seal import read_registration
    program=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_PROGRAM_FILES,0,0))
    app=program/"AWQM"/"AWQM.exe";root=_native_service_root()
    require_absent_service()
    require(not registration_exists() and not any(p.exists() for p in (app.parent,program/"AWQM Setup",root)),
            "Pre-existing AWQM machine install; verification forbidden")
    result=subprocess.run([str(installer),"/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/ALLUSERS"],timeout=120)
    require(result.returncode==0 and app.is_file() and registration_exists(),"Exact candidate machine installation failed")
    account="AwqmBc"+secrets.token_hex(6);password="Aa9!"+secrets.token_urlsafe(28)
    sid=provision_account(account,password)
    manager=scm.OpenSCManager(None,None,scm.SC_MANAGER_CREATE_SERVICE|scm.SC_MANAGER_CONNECT)
    svc=None
    try:
        require_absent_service()
        # Disabled registration on proven clean hosted machine. Never start.
        svc=scm.CreateService(manager,"AWQM","AWQM synthetic disabled verification",scm.SERVICE_ALL_ACCESS,
                scm.SERVICE_WIN32_OWN_PROCESS,scm.SERVICE_DISABLED,scm.SERVICE_ERROR_NORMAL,
                unified_command(app.parent),None,0,None,".\\"+account,password)
        del password
        proof=read_registration("AWQM",app.parent,sid,expected_state="stopped")
        fixture=seed_fixture(root,account,sid,registration=proof)
        picker_cancelled=exercise(app,fixture,choice,affirm=False,cancel_picker=True)
        cancelled=exercise(app,fixture,choice,affirm=False)
        accepted=exercise(app,fixture,choice,affirm=True)
        require(read_registration("AWQM",app.parent,sid,expected_state="stopped")==proof,
                "Registered account/SCM/ACL changed")
        result={"qualification_only":True,"not_product_release":True,"source_ref":_REF,
                "source_sha":os.environ.get("GITHUB_SHA"),"installer_sha256":hashlib.sha256(installer.read_bytes()).hexdigest(),
                "mode":choice,"actual_registered_disabled_service":True,"no_service_start":True,
                "picker_cancellation":picker_cancelled,"cancellation":cancelled,"affirmative":accepted}
        output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(result,sort_keys=True),flush=True)
    finally:
        if svc is not None:
            try:
                # Exact handle is the registration created above. Never stop
                # other processes, nor remove any previously installed service.
                scm.DeleteService(svc)
            finally:
                scm.CloseServiceHandle(svc)
        scm.CloseServiceHandle(manager)
        win32net.NetUserDel(None,account)


if __name__=="__main__":main()
