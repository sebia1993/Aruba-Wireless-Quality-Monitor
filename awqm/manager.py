"""Explicit local Windows service management; never exposes passwords in argv."""
import argparse,getpass,os,sys,warnings,json
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4
from .service_config import default_root,load_config,envelope,fixed_local
from .windows_security import account_sid,check_identity,check_layout,check_acl
from .winservice import SERVICE_NAME,DISPLAY_NAME,installed_command,registration_command,unified_command
from .association_history import key_path,key_envelope
from .operations import configured_ops
from .windows_security import current_sid


class ServiceRegistrationError(RuntimeError):
    """Carries a fixed local operator message about service registration."""


def recovery_actions(w):
    return ((w.SC_ACTION_RESTART, 30000), (w.SC_ACTION_RESTART, 60000),
            (w.SC_ACTION_RESTART, 300000), (w.SC_ACTION_NONE, 0))


def verify_recovery(w, service):
    policy = w.QueryServiceConfig2(service, w.SERVICE_CONFIG_FAILURE_ACTIONS)
    on_error_stop = w.QueryServiceConfig2(service, w.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG)
    if (not isinstance(policy, dict) or policy.get("ResetPeriod") != 86400 or
            tuple(policy.get("Actions") or ()) != recovery_actions(w) or not on_error_stop):
        raise ServiceRegistrationError("AWQM recovery policy verification failed. Review the service registration.")


def set_start_type(w, service, start_type):
    w.ChangeServiceConfig(service, w.SERVICE_NO_CHANGE, start_type, w.SERVICE_NO_CHANGE,
                          None, None, 0, None, None, None, None)


def verify_start_command(w, service):
    program = fixed_local(Path(os.environ["ProgramFiles"]) / "AWQM")
    config = w.QueryServiceConfig(service)
    if config[0] != w.SERVICE_WIN32_OWN_PROCESS or registration_command(program, config[3]) != installed_command(program):
        raise ValueError("service command does not match the installed AWQM package")

def prompt(label):
    if not sys.stdin.isatty():raise ValueError("interactive console required")
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        try:value=getpass.getpass(label)
        except getpass.GetPassWarning:raise ValueError("secure console unavailable") from None
    if not value:raise ValueError("password required")
    return value

def provision(cfg,controller,replace=False):
    sid=check_identity(cfg.account);check_layout(cfg,require_credentials=False)
    target=next((t for t in cfg.targets if t.id==controller),None)
    if not target:raise ValueError("unknown configured controller")
    dst=target.credential
    if dst.exists() and not replace:raise ValueError("credential already exists; explicit --replace required")
    if replace:
        import win32service as w
        scm=w.OpenSCManager(None,None,w.SC_MANAGER_CONNECT)
        handle=None
        try:
            try:handle=w.OpenService(scm,SERVICE_NAME,w.SERVICE_QUERY_STATUS)
            except w.error as exc:
                if exc.winerror!=1060:raise
            if handle is not None and w.QueryServiceStatus(handle)[1]!=w.SERVICE_STOPPED:
                raise ValueError("stop service before rotating credentials")
        finally:
            if handle is not None:w.CloseServiceHandle(handle)
            w.CloseServiceHandle(scm)
    password=prompt("Approved WLC collection password: ")
    try:payload=envelope(target,password)
    finally:del password
    temp=dst.with_name(dst.name+".tmp-"+uuid4().hex)
    try:
        with temp.open("xb") as f:
            f.write(payload);f.flush();os.fsync(f.fileno())
        check_acl(temp,sid)
        if replace:os.replace(temp,dst)
        else:temp.rename(dst)
    finally:
        if temp.exists():temp.unlink()
    print("Credential protected under current service identity; controller:",controller)

def provision_history_key(cfg):
    sid=check_identity(cfg.account);check_layout(cfg,require_credentials=False)
    dst=key_path(cfg)
    if dst.exists():raise ValueError("history key already exists; no automatic replacement")
    temp=dst.with_name(dst.name+".tmp-"+uuid4().hex)
    try:
        with temp.open("xb") as f:
            f.write(key_envelope(cfg));f.flush();os.fsync(f.fileno())
        check_acl(temp,sid)
        temp.rename(dst)
    finally:
        if temp.exists():temp.unlink()
    print("Association history key provisioned under the current service identity")

def install(cfg,auto=False):
    import win32service as w
    from .windows_security import check_program_acl
    from .windows_update import require_admin
    from .update_snapshot import _walk
    require_admin()
    account_sid(cfg.account);check_layout(cfg)
    # The service binary and its bundled libraries must be installed under
    # Program Files, not a mutable downloads/user-writable directory.
    if not getattr(sys,"frozen",False):raise ValueError("install using packaged AWQM.exe --manager")
    expected=fixed_local(Path(os.environ["ProgramFiles"])/"AWQM")
    binary=fixed_local(Path(sys.executable))
    if binary != expected / "AWQM.exe" or not binary.is_file():raise ValueError("install using Program Files\\AWQM\\AWQM.exe")
    _walk(expected, check_program_acl)
    command = installed_command(expected)
    if command != unified_command(expected):
        raise ValueError("install using the unified AWQM package")
    with ExitStack() as handles:
        scm=w.OpenSCManager(None,None,w.SC_MANAGER_CREATE_SERVICE)
        handles.callback(w.CloseServiceHandle, scm)
        password=prompt("Windows dedicated service account password: ")
        try:
            svc=w.CreateService(scm,SERVICE_NAME,DISPLAY_NAME,w.SERVICE_ALL_ACCESS,
                w.SERVICE_WIN32_OWN_PROCESS,w.SERVICE_DISABLED,
                w.SERVICE_ERROR_NORMAL,command,None,0,None,cfg.account,password)
        finally:
            del password
        handles.callback(w.CloseServiceHandle, svc)
        try:
            w.ChangeServiceConfig2(svc,w.SERVICE_CONFIG_DESCRIPTION,"Read-only field-unvalidated diagnostic collection")
            w.ChangeServiceConfig2(svc,w.SERVICE_CONFIG_FAILURE_ACTIONS,{
                "ResetPeriod":86400,"RebootMsg":"","Command":"",
                "Actions":recovery_actions(w)})
            w.ChangeServiceConfig2(svc,w.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG,True)
            verify_recovery(w, svc)
            from .desktop_endpoint import publish_service_endpoint
            publish_service_endpoint(cfg)
            set_start_type(w, svc, w.SERVICE_AUTO_START if auto else w.SERVICE_DEMAND_START)
        except BaseException:
            try:
                w.DeleteService(svc)
            except Exception:
                raise ServiceRegistrationError(
                    "AWQM installation failed and removal of its new registration could not be confirmed. "
                    "Inspect the stopped service before retrying installation.") from None
            raise
    print("AWQM service registered; not started. Start type:", "automatic" if auto else "manual")

def control(action):
    import win32service as w
    perms={"status":w.SERVICE_QUERY_STATUS,"start":w.SERVICE_START|w.SERVICE_QUERY_STATUS|w.SERVICE_QUERY_CONFIG,
           "stop":w.SERVICE_STOP|w.SERVICE_QUERY_STATUS,"remove":0x00010000|w.SERVICE_QUERY_STATUS,
           "enable-auto":w.SERVICE_CHANGE_CONFIG|w.SERVICE_QUERY_STATUS|w.SERVICE_QUERY_CONFIG,
           "disable-startup":w.SERVICE_CHANGE_CONFIG|w.SERVICE_QUERY_STATUS,
           "enable-manual":w.SERVICE_CHANGE_CONFIG|w.SERVICE_QUERY_STATUS|w.SERVICE_QUERY_CONFIG}
    scm=w.OpenSCManager(None,None,w.SC_MANAGER_CONNECT)
    svc=None
    try:
        svc=w.OpenService(scm,SERVICE_NAME,perms[action])
        state=w.QueryServiceStatus(svc)[1]
        if action=="status":
            print("SCM state:",{1:"STOPPED",2:"START_PENDING",3:"STOP_PENDING",4:"RUNNING",5:"CONTINUE_PENDING",6:"PAUSE_PENDING",7:"PAUSED"}.get(state,state))
        elif action=="start":
            if state!=w.SERVICE_STOPPED:raise ValueError("service is not stopped")
            verify_recovery(w, svc)
            verify_start_command(w, svc)
            w.StartService(svc,None);print("Start requested; check status")
        elif action=="stop":
            if state!=w.SERVICE_RUNNING:raise ValueError("service is not running")
            w.ControlService(svc,w.SERVICE_CONTROL_STOP);print("Stop requested; check status")
        elif action in ("enable-auto","disable-startup","enable-manual"):
            if action!="enable-auto" and state!=w.SERVICE_STOPPED:raise ValueError("stop service first")
            if action!="disable-startup":
                verify_recovery(w, svc)
                verify_start_command(w, svc)
            start_type={"enable-auto":w.SERVICE_AUTO_START,"disable-startup":w.SERVICE_DISABLED,
                        "enable-manual":w.SERVICE_DEMAND_START}[action]
            set_start_type(w, svc, start_type)
            print("Startup configuration changed; no start request issued")
        elif action=="remove":
            if state!=w.SERVICE_STOPPED:raise ValueError("stop service before removal")
            w.DeleteService(svc);print("Service removal requested; data and credentials retained")
    finally:
        if svc is not None:w.CloseServiceHandle(svc)
        w.CloseServiceHandle(scm)

def collection_control(cfg,action,target=None,revision=None):
    import win32security
    if not win32security.CheckTokenMembership(None,win32security.ConvertStringSidToSid("S-1-5-32-544")):
        raise ValueError("elevated local administrator required")
    check_layout(cfg,require_credentials=False)
    ops=configured_ops(cfg)
    if action=="collection-status":
        print(json.dumps({"desired":ops.snapshot(),"recent":ops.recent()},ensure_ascii=False,indent=2))
    else:
        result=ops.set("local:"+current_sid(),target,action=="collection-pause",revision)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        print("Desired state recorded. Check service-status.json for coordinator application/drain; no CLI or device change.")
def service_storage_review(cfg,args):
    """Local elevated Manager entry; backend attests exact installed EXE/SCM.

    Review is safe while native qualification is pending. A mutation remains
    disabled by the same backend gate and always requires interactive consent;
    command-line switches alone cannot approve a copy or restore.
    """
    from .service_storage_topology import (StoppedServiceStorage,StoppedServicePointRestore,StoppedServiceOriginalRestore,
                                           SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
                                           SERVICE_STORAGE_ROLLBACK_ENABLED,SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
    from .windows_update import require_admin
    from .windows_security import current_sid

    require_admin()
    operator=current_sid()
    if (not operator or (args.kind=="restore")!=(args.at is not None)
            or (args.kind=="restore-rollback")!=(args.target is None)):
        raise ValueError("exact operator and restore point required")
    if args.kind=="restore" and (type(args.at) is not int or not 0<args.at<253402214399):
        raise ValueError("invalid restore point")
    enabled=(SERVICE_STORAGE_SELECTION_ENABLED
             and (args.kind not in ("restore","restore-rollback") or SERVICE_STORAGE_RESTORE_ENABLED)
             and (args.kind!="restore-rollback" or SERVICE_STORAGE_ROLLBACK_ENABLED))
    if args.confirm and (not enabled
                         or not sys.stdin or not sys.stdin.isatty()):
        raise PermissionError("Service storage apply unavailable or noninteractive")

    def authorized():
        require_admin()
        return current_sid()==operator

    if args.kind=="restore-rollback":
        backend=StoppedServiceOriginalRestore(cfg.root)
        offer=backend.preview(operator=operator,authorized=authorized)
    elif args.kind=="restore":
        backend=StoppedServicePointRestore(cfg.root)
        offer=backend.preview(args.target,args.at,operator=operator,authorized=authorized)
    else:
        backend=StoppedServiceStorage(cfg.root)
        offer=backend.preview(args.target,args.kind,operator=operator,authorized=authorized)
    if not authorized():
        raise PermissionError("Service storage operator changed")
    if args.kind=="restore-rollback":
        summary={"status":"review_only","kind":args.kind,"source":str(offer.retained.current.collection),
                 "retained_original":str(offer.retained.original),"bytes_to_copy":0,
                 "operator_records_match":True,"original_retained":True,"can_apply":enabled}
    else:
        location=offer.manifest.location
        summary={"status":"review_only","kind":args.kind,"source":str(location.source),
                 "destination_parent":str(location.target),"bytes_to_copy":location.copy_bytes,
                 "target_free_bytes":location.target_free,"after_copy_free_bytes":location.after_copy_free,
                 "original_retained":True,"can_apply":enabled}
    # Explicitly warn before consent: legacy updater/rollback protects only
    # the fixed layout and must not be represented as supporting selected roots.
    summary.update(legacy_update_rollback_available=False,
        legacy_update_warning="외부 저장 위치를 선택하면 기존 고정 경로 업데이트·프로그램 롤백은 사용할 수 없습니다. 원본은 보존됩니다.")
    if args.kind=="restore":
        # All fields were verified under the stopped owner guard and tied
        # to the exact point receipt. Raw authority, AP IDs and CLI payload
        # are deliberately not part of this local confirmation.
        at,history,incidents,jobs,modern,fixed=offer.disclosure
        if fixed and not SERVICE_STORAGE_FIXED_RESTORE_ENABLED:
            enabled=False
            summary["can_apply"]=False
        summary.update(restore_at_utc=at,modern_rf_included=modern,fixed_private_retained_in_place=fixed,
            empty_association_schema_omitted=getattr(offer.manifest,"empty_association_omitted",False),
            fixed_original_reactivation_supported=False if fixed else None,
            historical_investigation={"scope":history,"incidents":incidents,"terminal_jobs":jobs,
                                      "current_authority_retained":True,"read_only":True})
    print(json.dumps(summary,ensure_ascii=False))
    if args.confirm:
        if not enabled:raise PermissionError("specific Service restore scope remains unqualified")
        phrase={"restore":"서비스 관측 복원","restore-rollback":"서비스 이전 원본 복귀"}.get(
            args.kind,"서비스 저장 위치 전환")
        if input(f"위 범위를 확인했습니다. 승인하려면 '{phrase}' 입력: ")!=phrase:
            print("취소됨. 원본과 저장 위치를 변경하지 않았습니다.")
            return
        if not authorized():
            raise PermissionError("Service storage operator changed")
        result=backend.apply(offer,operator=operator,approved=True,authorized=authorized)
        print(json.dumps({"status":"verified_selected","revision":result.revision,
                          "original_retained":True,"service_restart_required":True},ensure_ascii=False))


def main():
    p=argparse.ArgumentParser(description="AWQM Windows diagnostic service manager")
    sub=p.add_subparsers(dest="action",required=True)
    q=sub.add_parser("provision",help="protect WLC credential under the service account")
    q.add_argument("controller");q.add_argument("--replace",action="store_true")
    q=sub.add_parser("install",help="register using the configured dedicated account, administrator required")
    q.add_argument("--auto-start",action="store_true")
    for name in ("status","start","stop","enable-auto","enable-manual","disable-startup","remove"):
        sub.add_parser(name)
    sub.add_parser("collection-status",help="show persistent desired collection state")
    for action in ("collection-pause","collection-resume"):
        q=sub.add_parser(action,help="record desired state, not immediate drain")
        q.add_argument("controller",help="configured WLC ID or all")
        q.add_argument("--revision",type=int,required=True)
    q=sub.add_parser("prepare-update",help="verify candidate and stopped-service rollback bundle; no installation")
    q.add_argument("--id",required=True);q.add_argument("--archive",type=Path,required=True)
    q.add_argument("--sha256",required=True);q.add_argument("--include-association-history",action="store_true")
    q=sub.add_parser("verify-update",help="verify local prepared bundle")
    q.add_argument("--id",required=True)
    q=sub.add_parser("restore-update-copy",help="verify rollback files into a new protected directory")
    q.add_argument("--id",required=True);q.add_argument("--output-id",required=True)
    q=sub.add_parser("switch-program",help="offline verified program-only switch; requires disabled stopped SCM")
    q.add_argument("--id",required=True);q.add_argument("--archive",type=Path,required=True);q.add_argument("--sha256",required=True)
    for action in ("switch-status","reverse-program"):
        q=sub.add_parser(action,help="inspect or reverse a pre-start program switch")
        q.add_argument("--id",required=True)
    q=sub.add_parser("rollback-data",help="stopped/disabled post-start data and program restoration; preserves displaced trees")
    q.add_argument("--id",required=True)
    q.add_argument("--acknowledge-data-displacement",action="store_true",required=True)
    q.add_argument("--include-association-history",action="store_true")
    sub.add_parser("data-reset",help="interactive elevated Service data reset review (no mode or approval arguments)")
    q=sub.add_parser("storage-review",help="review selected Service storage or restore with explicit local approval")
    q.add_argument("--kind",choices=("collection","backup","restore","restore-rollback"),required=True)
    q.add_argument("--target",type=Path,help="existing empty target; omitted only for restore-rollback")
    q.add_argument("--at",type=int,help="verified restore point in UTC epoch seconds (restore only)")
    q.add_argument("--confirm",action="store_true",help="request interactive consent only after qualified preview")
    sub.add_parser("provision-history-key",help="create a protected local history pseudonym key")
    sub.add_parser("smoke-test",help="verify imports only; no service change")
    a=p.parse_args()
    if sys.platform!="win32":p.error("Windows only")
    try:
        if a.action=="smoke-test":
            import win32service,win32security,servicemanager
            print("AWQM manager imports passed (no SCM operation)")
        elif a.action=="data-reset":
            from .windows_service_reset_dialog import run_manager_data_reset
            from .windows_uninstall_prompt import Outcome
            result=run_manager_data_reset()
            if result not in (Outcome.VERIFIED_COMPLETE,Outcome.CANCELLED):
                p.exit(2,"AWQM Service data reset not executed or completion not verified.\n")
        elif a.action=="provision":provision(load_config(default_root()),a.controller,a.replace)
        elif a.action=="provision-history-key":provision_history_key(load_config(default_root()))
        elif a.action in ("prepare-update","verify-update","restore-update-copy","switch-program","switch-status","reverse-program","rollback-data"):
            from .windows_update import manage_update
            manage_update(load_config(default_root()),a)
        elif a.action=="storage-review":service_storage_review(load_config(default_root()),a)
        elif a.action.startswith("collection-"):collection_control(load_config(default_root()),a.action,getattr(a,"controller",None),getattr(a,"revision",None))
        elif a.action=="install":install(load_config(default_root()),a.auto_start)
        else:control(a.action)
    except ServiceRegistrationError as exc:p.exit(2,str(exc)+"\n")
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        detail = f"Windows error {code}" if type(code) is int else type(exc).__name__
        p.exit(2, f"AWQM manager operation failed: {detail}\n")
