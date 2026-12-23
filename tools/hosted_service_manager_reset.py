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


def exercise(app,fixture,choice,*,affirm,disposition,recovery_destination):
    require_qualification_host()
    fixture.assert_before(pending=True)
    fixture.verify_snapshot(recovery_destination,choice)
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
    commit="기존 승인 작업 완료 방향으로 복구"
    rollback="기존 승인 작업의 원상복구"
    select_radio(commit if disposition=="commit" else rollback,rollback if disposition=="commit" else commit)
    def final():
        here=modal()
        if here is None or here[1]!=initial[1]:return None
        h=here[0];controls=rows(h);labels=" ".join(r[3] for r in controls)
        expected="서비스 수집 이력 초기화" if choice=="B" else "서비스 전체 초기화"
        if (expected not in labels or "%ProgramData%" not in labels or "검증된 외부 부분 백업을 사용합니다." not in labels
            or ("완료 방향으로 복구" if disposition=="commit" else "원상복구") not in labels
            or "Windows 서비스 등록·실행 계정·접근 권한과 설치 파일은 유지합니다." not in labels
            or f"삭제 파일: {fixture.target_counts[choice][0]}개" not in labels
            or f"혼합 DB 일부 기록: {fixture.target_counts[choice][1]}개" not in labels):return None
        buttons={i:[(c,style) for c,ident,button,label,style in controls if button and ident==i] for i in (2,6,7)}
        if any(len(v)!=1 for v in buttons.values()) or buttons[2][0][1]!=1:return None
        return h,buttons[6 if affirm else 2][0][0]
    confirm=wait_for("Exact registered Service reset confirmation missing",final,timeout=45)
    fixture.assert_before(pending=True)
    require(final()==confirm and user.PostMessageW(confirm[1],0x00F5,0,0),"Cannot confirm/cancel exact manager reset")
    if not affirm:
        proc.wait(timeout=45)
        fixture.assert_before(pending=True)
        fixture.verify_snapshot(recovery_destination,choice)
        require(registration_exists() and _fixture_digest(app)==app_digest,"Manager cancel altered installation")
        return {"cancelled":True,"data_byte_exact":True,"registration_unchanged":True}
    def success():
        here=modal()
        if here is None or here[1]!=initial[1]:return None
        h=here[0];controls=rows(h);labels=" ".join(r[3] for r in controls)
        if disposition=="rollback":
            if "복구가 완료되었습니다. 프로그램 제거는 진행하지 않습니다." not in labels:return None
        elif choice=="C":
            if ("서비스 전체 초기화를 완료했습니다." not in labels or "서비스 수집 설정을 재설정한 후 시작하세요." not in labels):return None
        elif "선택한 서비스 데이터 처리가 완료되었습니다." not in labels:return None
        if disposition=="commit" and "서비스는 자동 시작하지 않았습니다." not in labels:return None
        ok=[c for c,_,button,label,_ in controls if button and label.replace("&","").strip().casefold() in ("ok","확인")]
        return (h,ok[0]) if len(ok)==1 else None
    done=wait_for("Verified registered Service reset outcome unavailable",success,timeout=110)
    fixture.assert_after(choice,backup=True,disposition=disposition,destination=recovery_destination)
    require(registration_exists() and _fixture_digest(app)==app_digest and success()==done,
            "Registered Service/program changed after reset")
    require(user.PostMessageW(done[1],0x00F5,0,0),"Cannot dismiss verified reset")
    proc.wait(timeout=40)
    fixture.assert_after(choice,backup=True,disposition=disposition,destination=recovery_destination)
    return {"completed":True,"exact_terminal":True,"registration_unchanged":True,"program_preserved":True,
            "service_started":False,"disposition":disposition,"rollback_preserved":disposition=="rollback"}


def main():
    require_qualification_host()
    if len(sys.argv)!=4 or sys.argv[3] not in ("commit-B","rollback-C"):raise RuntimeError("Exact synthetic reset B/C case needed")
    installer=Path(sys.argv[1]).resolve(strict=True);output=Path(sys.argv[2]);case=sys.argv[3];choice=case[-1];disposition=case.split("-")[0]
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
        from awqm.service_reset_transaction import ServiceTransactionConsent,_arm_reviewed_service_preparation,bind_backed_service_transaction
        from awqm.service_reset_backup_native import review_service_external_backup,create_service_external_backup
        from awqm.service_reset_host_backend import review_host_admin_service_transaction
        from awqm.service_reset_admission import Operation
        from awqm.data_reset import Mode
        mode=Mode.HISTORY if choice=="B" else Mode.FULL
        exact=review_host_admin_service_transaction(Operation.RESET,mode,authorized=lambda:True)
        recovery_destination=fixture.create_destination()
        reviewed=review_service_external_backup(exact,recovery_destination,authorized=lambda:True,partial_acknowledged=True)
        copied=create_service_external_backup(exact,reviewed,authorized=lambda:True)
        fixture.verify_snapshot(recovery_destination,choice)
        exact=bind_backed_service_transaction(exact,copied)
        consent=ServiceTransactionConsent()
        approval=consent.issue(exact,admin=fixture.administrator_sid,operation=Operation.RESET,
                               mode=mode,confirmed=True,backup=True)
        prepared=_arm_reviewed_service_preparation(exact,consent,approval,authorized=lambda:True)
        require(prepared.proof==exact,"Protected registered reset marker mismatch")
        evidence={"marker":_fixture_digest(root/".awqm-reset-pending.json")}
        evidence.update({p.name:_fixture_digest(p) for p in root.glob(".awqm-reset-service-*")})
        require(len(evidence)==3,"Missing exact pending marker/seal/transaction")
        cancelled=exercise(app,fixture,choice,affirm=False,disposition=disposition,recovery_destination=recovery_destination)
        pending={"marker":_fixture_digest(root/".awqm-reset-pending.json")}
        pending.update({p.name:_fixture_digest(p) for p in root.glob(".awqm-reset-service-*")})
        require(pending==evidence,"Cancellation changed protected recovery evidence")
        accepted=exercise(app,fixture,choice,affirm=True,disposition=disposition,recovery_destination=recovery_destination)
        require(read_registration("AWQM",app.parent,sid,expected_state="stopped")==proof,
                "Registered account/SCM/ACL changed")
        result={"qualification_only":True,"not_product_release":True,"source_ref":_REF,
                "source_sha":os.environ.get("GITHUB_SHA"),"installer_sha256":hashlib.sha256(installer.read_bytes()).hexdigest(),
                "mode":choice,"disposition":disposition,"actual_registered_disabled_service":True,"no_service_start":True,
                "cancellation":cancelled,"affirmative":accepted}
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
