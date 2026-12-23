"""Exercise the frozen AWQM service on a disposable GitHub-hosted Windows VM."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
import platform
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from awqm.maintenance import write_json
from awqm.package_stage import digest, stage
from awqm.service_config import default_root, envelope, load_config


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


class StatusUnavailable(Exception):
    """No readable heartbeat yet. Only status-file probes may signal this."""


def read_status(path):
    # The service publishes with os.replace. The old path can disappear or
    # deny sharing between an exists() check and open() on Windows.
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, PermissionError) as exc:
        raise StatusUnavailable from exc
    return json.loads(raw)


def wait_for(description, probe, seconds=80):
    started = time.monotonic()
    unavailable = None
    while time.monotonic() - started < seconds:
        try:
            if probe():
                return round(time.monotonic() - started, 3)
            unavailable = None
        except StatusUnavailable as exc:
            unavailable = exc.__cause__
        time.sleep(0.25)
    raise RuntimeError("Timed out waiting for " + description) from unavailable


def scm_info():
    import win32serviceutil
    import win32service as scm
    try:
        return win32serviceutil.QueryServiceStatus("AWQM")
    except scm.error as exc:
        if exc.winerror == 1060:
            return None
        raise


def interactive_install(argv, password, timeout=90):
    # Drive the actual no-echo Windows console prompt without logging its content.
    from winpty import PtyProcess
    proc = PtyProcess.spawn(argv)
    prompt = "Windows dedicated service account password:"
    deadline = time.monotonic() + timeout
    try:
        output = ""
        while prompt not in output:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "Timed out waiting for the installation prompt")
            # pywinpty 3.1.2 exposes the console reader as a loopback socket.
            proc.fileobj.settimeout(remaining)
            try:
                output = (output + proc.read())[-2048:]
            except (TimeoutError, EOFError) as exc:
                raise RuntimeError("Installation prompt unavailable: " + type(exc).__name__) from None
        proc.write(password + "\r")
        wait_for("interactive registration to exit", lambda: not proc.isalive(), deadline - time.monotonic())
        require(proc.exitstatus == 0, "Frozen interactive service registration failed")
    finally:
        proc.close(force=True)


def provision_account(name, password, *, service_logon=True):
    import win32net
    import win32netcon
    import win32security as security
    win32net.NetUserAdd(None, 1, {
        "name": name, "password": password, "priv": win32netcon.USER_PRIV_USER,
        "flags": win32netcon.UF_SCRIPT | win32netcon.UF_NORMAL_ACCOUNT,
    })
    sid = security.LookupAccountName(None, name)[0]
    if service_logon:
        policy = security.LsaOpenPolicy(None, security.POLICY_LOOKUP_NAMES | security.POLICY_CREATE_ACCOUNT)
        try:
            security.LsaAddAccountRights(policy, sid, ("SeServiceLogonRight",))
        finally:
            security.LsaClose(policy)
    return security.ConvertSidToStringSid(sid)


def provision_fixture(root, principal, sid, password):
    import win32con
    import win32profile
    import win32security as security
    import paramiko
    from awqm.operations import configured_ops

    root.mkdir()
    subprocess.run(["icacls", str(root), "/inheritance:r", "/grant:r",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
                    "*" + sid + ":(OI)(CI)M"], check=True)
    for part in ("config", "secrets", "data", "backup", "logs"):
        (root / part).mkdir()
    address = "192.0.2.1"
    write_json(root / "config/service.json", {
        "version": 1, "mode": "diagnostic", "authorized": True, "site": "hosted-fixture",
        "windows_account": principal, "known_hosts": "secrets/known_hosts",
        "controllers": [{"id": "fixture", "ip": address, "username": "fixture-readonly",
                         "credential": "secrets/fixture.dpapi"}]})
    write_json(root / "config/collection.json", {"version": 1, "profile": "safe"})
    # Explicitly enable the existing synthetic ledger for the rollback proof.
    # The normal no-policy production path stays core-only.
    write_json(root / "config/runtime-scope.json", {"version": 1, "extended": True})
    key = paramiko.RSAKey.generate(2048)
    (root / "secrets/known_hosts").write_text(f"{address} {key.get_name()} {key.get_base64()}\n", encoding="ascii")
    cfg = load_config(root)
    # Make the collection pause durable before any service start.
    configured_ops(cfg).set("hosted-qualification", "all", True, 0)
    username = principal.split("\\")[-1]
    # LoadUserProfile requires the runner's backup/restore privileges to be
    # present. It handles enabling them. PyHANDLE uses explicit Close().
    token = security.LogonUser(username, ".", password, win32con.LOGON32_LOGON_SERVICE,
                               win32con.LOGON32_PROVIDER_DEFAULT)
    try:
        profile = win32profile.LoadUserProfile(token, {"UserName": username, "Flags": 1})
        try:
            security.ImpersonateLoggedOnUser(token)
            try:
                payload = envelope(cfg.targets[0], secrets.token_urlsafe(24))
            finally:
                security.RevertToSelf()
        finally:
            win32profile.UnloadUserProfile(token, profile)
    finally:
        token.Close()
    cfg.targets[0].credential.write_bytes(payload)
    subprocess.run(["icacls", str(root), "/setowner", "*S-1-5-32-544", "/T"], check=True)


NATIVE_PROOF_VARIANTS={"selected-both":(True,True,False,False),
                       "original-rollback":(True,True,True,False),
                       "fixed-collection":(True,True,False,True),
                       "runtime-control":(True,False,False,False)}


def require_hosted():
    job=os.environ.get("GITHUB_JOB")
    isolated=(job=="service-native-proof" and os.environ.get("GITHUB_EVENT_NAME")=="workflow_dispatch"
              and os.environ.get("GITHUB_REF_NAME","").startswith("verify/awqm-service-native-")
              and os.environ.get("AWQM_NATIVE_PROOF_VARIANT") in NATIVE_PROOF_VARIANTS
              and os.environ.get("GITHUB_REPOSITORY","").casefold()=="sebia1993/aruba-wireless-quality-monitor")
    require(os.environ.get("GITHUB_ACTIONS")=="true" and
            os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
            (job=="service-lifecycle" or isolated),
            "A disposable GitHub-hosted Service qualification job is required")


def verify_coexistence(service_user, service_password, expected_service_sid, stop):
    """Exercise the real candidate service guard across two distinct Windows SIDs."""
    import win32con
    import win32net
    import win32security as security
    from awqm.collection_owner import CollectionBusy, collection_lease, local_collection_lease
    from awqm.desktop_app import service_state
    from awqm.device_monitor import DeviceMonitor
    from awqm.device_profiles import DeviceProfile

    require_hosted()

    @contextmanager
    def impersonate(token):
        security.ImpersonateLoggedOnUser(token)
        try:
            yield
        finally:
            security.RevertToSelf()

    def expect_existing_guard(attempt):
        try:
            attempt()
        except CollectionBusy as error:
            require(error.reason in ("owner_active", "owner_unavailable"),
                    "Refusal did not occur at the global kernel object")
            return error.reason
        raise AssertionError("Another account acquired the live collector's guard")

    class ForbiddenWriter:
        attempts = 0
        def open_writer(self, profile):
            self.attempts += 1
            raise AssertionError("Writer reached before collection ownership")
        def close_writer(self):
            pass

    def forbidden_ssh(*args, **kwargs):
        raise AssertionError("SSH reached before collection ownership")

    with ExitStack() as cleanup:
        username = "AwqmDesk"+secrets.token_hex(4)
        password = secrets.token_urlsafe(24)+"aA1!"
        expected_desktop_sid = provision_account(username,password,service_logon=False)
        cleanup.callback(win32net.NetUserDel,None,username)
        desktop = security.LogonUser(username,".",password,win32con.LOGON32_LOGON_INTERACTIVE,
                                     win32con.LOGON32_PROVIDER_DEFAULT)
        cleanup.callback(desktop.Close)
        service = security.LogonUser(service_user,".",service_password,win32con.LOGON32_LOGON_SERVICE,
                                     win32con.LOGON32_PROVIDER_DEFAULT)
        cleanup.callback(service.Close)
        admin = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid,None)
        desktop_sid = security.ConvertSidToStringSid(security.GetTokenInformation(desktop,security.TokenUser)[0])
        service_sid = security.ConvertSidToStringSid(security.GetTokenInformation(service,security.TokenUser)[0])
        require(desktop_sid == expected_desktop_sid and service_sid == expected_service_sid and desktop_sid != service_sid,
                "Distinct provisioned Windows principals required")
        # Query the already-open logon token. Even a disabled or deny-only
        # Administrators SID disqualifies this standard-user fixture.
        groups = security.GetTokenInformation(desktop,security.TokenGroups)
        require(groups and all(sid != admin for sid, _attributes in groups),"Non-administrative desktop token required")
        with impersonate(desktop):
            writer = ForbiddenWriter()
            monitor = DeviceMonitor(forbidden_ssh,owner_factory=local_collection_lease,diagnostics=writer)
            try:
                desktop_rejection = expect_existing_guard(lambda:monitor.start(
                    DeviceProfile("fixture","192.0.2.1","fixture-readonly"),"synthetic",once=True))
                require(writer.attempts==0 and monitor.ownership_state()=="idle",
                        "Denied desktop attempt left an active worker or writer")
            finally:
                monitor.close()

        # The caller runs the candidate's frozen manager and checks a clean SCM stop.
        stop()
        with ExitStack() as desktop_owner:
            with impersonate(desktop):
                require(service_state() == "stopped", "Standard user could not verify the clean SCM stop")
                desktop_owner.enter_context(local_collection_lease())
            # A real service-logon token uses its production guard against the retained
            # desktop handle. This check needs no second SCM start or recovery policy edits.
            def service_attempt():
                with collection_lease():
                    pass
            with impersonate(service):
                service_rejection = expect_existing_guard(service_attempt)
        with impersonate(service), collection_lease():
            pass

    return {"running_frozen_service_rejected_other_desktop_before_writer_and_ssh":desktop_rejection,
            "desktop_acquired_after_clean_service_stop":True,
            "service_token_rejected_while_desktop_held_guard":service_rejection,
            "service_token_acquired_after_desktop_release":True,
            "different_windows_sids":True,"desktop_is_standard_user":True}


def verify_native_storage_review(root, installed, service_sid, *, qualified=False):
    """Native installed Manager read-only preview: no storage publication.

    The existing run has already verified this disposable SCM registration
    under the dedicated account, stopped and disabled. The actual frozen
    Manager reattests it; never emulate sys.frozen or replace the SCM probe.
    """
    record=root/"config/storage-locations.json"
    pointer=root/"config/observation-restore-pointer.json"
    require(not record.exists() and not pointer.exists(),"Storage preview fixture already selected")
    # Only disposable observation DB files are hashed. Do not read the DPAPI
    # envelope, account credential or operator records into CI output.
    from awqm.storage_locations import _collection_leaf
    before={p.name:digest(p) for p in (root/"data").iterdir()
            if p.is_file() and _collection_leaf(p.name)}
    require("core.db" in before,"Storage preview fixture needs a closed observation store")
    result={}
    for kind in ("collection","backup"):
        target=root.parent/("AWQM-storage-review-"+secrets.token_hex(8))
        target.mkdir()
        try:
            subprocess.run(["icacls",str(target),"/inheritance:r","/grant:r",
                            "*S-1-5-18:(OI)(CI)F","*S-1-5-32-544:(OI)(CI)F",
                            "*"+service_sid+":(OI)(CI)F"],check=True,capture_output=True)
            subprocess.run(["icacls",str(target),"/setowner","*S-1-5-32-544"],
                           check=True,capture_output=True)
            command=[str(installed/"AWQM.exe"),"--manager","storage-review",
                     "--kind",kind,"--target",str(target)]
            review=subprocess.run(command,check=False,capture_output=True,text=True,
                                  encoding="utf-8",errors="replace",timeout=150,stdin=subprocess.DEVNULL)
            require(review.returncode==0,"Native Service storage preview failed: "+kind)
            receipt=json.loads(review.stdout.strip())
            require(receipt["status"]=="review_only" and receipt["kind"]==kind
                    and Path(receipt["source"])==root/("data" if kind=="collection" else "backup")
                    and Path(receipt["destination_parent"])==target
                    and type(receipt["bytes_to_copy"]) is int and receipt["bytes_to_copy"]>=0
                    and receipt["original_retained"] is True
                    and receipt["can_apply"] is qualified
                    and receipt["legacy_update_rollback_available"] is False
                    and bool(receipt["legacy_update_warning"]),"Unexpected native Service review receipt")
            refused=subprocess.run([*command,"--confirm"],check=False,capture_output=True,
                                   timeout=150,stdin=subprocess.DEVNULL)
            require(refused.returncode!=0,"Unqualified/noninteractive apply was not refused")
            require(not list(target.iterdir()) and not record.exists() and not pointer.exists(),
                    "Read-only Service preview changed storage")
            after={p.name:digest(p) for p in (root/"data").iterdir()
                   if p.is_file() and _collection_leaf(p.name)}
            require(after==before,"Read-only Service preview changed observations")
            result[kind]={"review_only":True,"original_preserved":True,"noninteractive_refused":True}
        finally:
            # No recursive cleanup: a nonempty unexpected target remains
            # visible as a failed fixture on the disposable hosted machine.
            if target.is_dir() and not list(target.iterdir()):
                target.rmdir()
    return result


def _console_storage_outcome(output):
    """Extract fixed Manager protocol markers; never retain raw console text."""
    import re
    # ConPTY may report ANSI control sequences and wrap at console width.
    clean=re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]","",output)
    clean=clean.replace("\r","").replace("\n","")
    match=re.search(r"AWQM manager operation failed: (Windows error [0-9]{1,9}|[A-Za-z][A-Za-z0-9_]{0,48})",clean)
    frames=re.findall(r"AWQM_NATIVE_FRAME=([a-zA-Z0-9_.:]+);",clean)
    frames=[frame for frame in frames if re.fullmatch(r"[a-z_]+\.py:[a-zA-Z_][a-zA-Z0-9_]{0,79}:[0-9]{1,5}",frame)]
    return {"manager_error":match.group(1) if match else None,
            "native_source_frames":frames[-6:],
            "verified_selected_marker":bool(re.search(r'"status"\s*:\s*"verified_selected"',clean)),
            "cancelled_marker":"취소됨. 원본과 저장 위치를 변경하지 않았습니다." in clean}


def interactive_storage_selection(argv, *, approve, phrase="서비스 저장 위치 전환", timeout=180,
                                  evidence=None):
    """Real console approval; capture only protocol markers and bounded errors."""
    from winpty import PtyProcess
    proc=PtyProcess.spawn(argv)
    deadline=time.monotonic()+timeout
    status={"phase":"before_prompt","approved":approve,"exit_code":None}
    output=""
    try:
        while phrase not in output:
            remaining=deadline-time.monotonic()
            require(remaining>0,"Storage confirmation prompt unavailable")
            proc.fileobj.settimeout(remaining)
            try:
                output=(output+proc.read())[-4096:]
            except (TimeoutError,EOFError) as exc:
                status["read_error"]=type(exc).__name__
                raise RuntimeError("Storage confirmation prompt unavailable: "+type(exc).__name__) from None
        status["phase"]="prompt_received"
        proc.write((phrase if approve else "cancel synthetic storage trial")+"\r")
        status["phase"]="approval_sent" if approve else "cancellation_sent"
        output=""
        # Drain the console while the command runs, including the Manager's
        # sanitized terminal exception. On EOF wait for process exit; never
        # treat a disconnected PTY as successful approval.
        while time.monotonic()<deadline:
            remaining=deadline-time.monotonic()
            proc.fileobj.settimeout(min(remaining,2.0))
            try:
                chunk=proc.read()
                output=(output+chunk)[-8192:]
                if not chunk and not proc.isalive():
                    status["console_terminal"]="exited_empty_read"
                    break
                if not chunk:time.sleep(0.05)
            except EOFError:
                status["console_terminal"]="eof"
                break
            except TimeoutError:
                if not proc.isalive():
                    status["console_terminal"]="exited_read_timeout"
                    break
        wait_for("storage manager confirmation to exit",lambda:not proc.isalive(),max(1,deadline-time.monotonic()))
        status["phase"]="process_exited"
        status["exit_code"]=proc.exitstatus
        status.update(_console_storage_outcome(output))
        require(proc.exitstatus==0,"Frozen interactive storage selection failed or cancellation was not clean")
        # The process result plus the caller's independent exact pointer,
        # receipt and original inventory checks determine success; protocol
        # marker evidence distinguishes console output loss without bypass.
    finally:
        status.update(_console_storage_outcome(output))
        if evidence is not None:evidence.update(status)
        proc.close(force=True)


def _restore_apply_terminal_evidence(record,receipt,target,prior):
    """No repair or recovery actions; report only bounded persisted state."""
    result={}
    try:
        result["pointer_unchanged"]=digest(record)==prior
    except (OSError,ValueError):result["pointer_unchanged"]=None
    try:
        from awqm.observation_restore_pointer import read_restore_pointer_receipt
        data=read_restore_pointer_receipt(record.parent.parent)
        phase=None if data is None else data.get("phase")
        result["receipt_phase"]=phase if phase in {None,"in_progress","ready","closed"} else "unknown"
    except Exception as exc:result["receipt_phase"]="unreadable";result["receipt_error"]=type(exc).__name__
    try:
        names=[p.name for p in target.iterdir()]
        result["empty_target"]=not names
        result["published_child_present"]="AWQM-data" in names
        result["partial_child_present"]=any(n.startswith(".awqm-observation-restore-") and n.endswith(".partial") for n in names)
        result["unexpected_child_present"]=any(n!="AWQM-data" and not (n.startswith(".awqm-observation-restore-") and n.endswith(".partial")) for n in names)
    except OSError:result["target_readable"]=False
    return result


def _fixture_service_control_acl(root,service_sid):
    """Bounded ACL categorization for synthetic proof; never disclose SIDs."""
    import win32security as sec
    from awqm.windows_security import check_acl,current_sid
    path=root/"control"
    evidence={"exists":path.exists()}
    if not evidence["exists"]:return evidence
    allowed={service_sid,"S-1-5-18","S-1-5-32-544"}
    principal_types={service_sid:"service","S-1-5-18":"system","S-1-5-32-544":"admins",
                     "S-1-3-0":"creator_owner","S-1-5-32-545":"builtin_users",
                     "S-1-5-11":"authenticated_users","S-1-1-0":"everyone"}
    try:
        current=current_sid()
        principal_types.setdefault(current,"interactive_operator")
        desc=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
            sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
        owner=sec.ConvertSidToStringSid(desc.GetSecurityDescriptorOwner())
        evidence["owner_category"]=principal_types.get(owner,"other")
        acl=desc.GetSecurityDescriptorDacl()
        evidence["null_acl"]=acl is None
        grants=[]
        if acl is not None:
            for i in range(min(64,acl.GetAceCount())):
                entry=acl.GetAce(i)
                if len(entry)!=3:continue
                typ,flags=entry[0]
                sid=sec.ConvertSidToStringSid(entry[2])
                if typ==0 and sid not in allowed and not (sid=="S-1-3-0" and flags&8):
                    grants.append({"principal":principal_types.get(sid,"other"),"inherited":bool(flags&16)})
            evidence["unexpected_grants"]=grants
            evidence["acl_count"]=acl.GetAceCount()
        try:check_acl(path,service_sid);evidence["acl_verified"]=True
        except (ValueError,OSError):evidence["acl_verified"]=False
    except Exception as exc:evidence["diagnostic_error"]=type(exc).__name__
    return evidence


def _fixture_due_policy(now):
    """Explicit fixture opt-in, newest due slot exactly at the minute boundary."""
    from awqm.backup_schedule import BackupSchedule,schedule_window
    local_minute=((now+9*3600)%86400)//60
    policy=BackupSchedule(enabled=True,hours=1,anchor_minutes=local_minute,enabled_at=now-120)
    due,_=schedule_window(policy,now)
    require(due is not None and due==now-now%60,"Synthetic Service backup did not have a due slot")
    return policy


def _fixture_detail_receipt(at):
    """Valid sanitized historical observation, with no command execution."""
    from awqm.selected_history import Receipt,receipt_summary,COMMAND_IDS
    port=COMMAND_IDS["D07"]
    payload={"schema":1,"controller":"fixture","command":port,"ap_binding":"a"*64,
             "received_at":at,"measurement_start":None,"measurement_end":None,"counter_epoch":None,
             "source":"selected-cli-unvalidated",
             "observation":{"received_at":at,"field_validated":False,"sample_time_verified":False,
                 "row_count_verified":False,"physical_uplink_verified":False,
                 "ports":[{"port":0,"admin":"enabled","oper":"up","speed_mbps":1000,"duplex":"full",
                           "tx_packets":"1","tx_bytes":"64","rx_packets":"1","rx_bytes":"64"}]}}
    receipt=Receipt(secrets.token_hex(16),"fixture",port,at,json.dumps(payload,sort_keys=True))
    receipt_summary(receipt,lambda value:"synthetic-token")
    return receipt


def _fixture_seed_core_authority(data,at):
    """Use actual local journal APIs for a terminal synthetic reservation."""
    from awqm.storage import Store
    from awqm.durable_jobs import ProtectedJobs
    from awqm.selected_history import SelectedHistory
    require_hosted()
    require(scm_info()[1]==1,"Synthetic fixture requires stopped SCM")
    with Store(data,mode="diagnostic") as store:
        jobs=ProtectedJobs(store,"fixture",now=at)
        # This only constructs and cancels an opaque reservation. There is
        # no ControllerWorker, SSH connection or command execution.
        job=jobs.submit("manual-native-"+secrets.token_hex(8),"show ap debug client-table",
                        "synthetic-ap",at,receipt={"synthetic_fixture":True})
        jobs.cancel(job.job_id,at+1)
        detail=SelectedHistory(store)
        detail.save(_fixture_detail_receipt(at))


def _fixture_core_authority(core):
    """Private comparison only; never include key/rows in proof output."""
    import sqlite3
    from contextlib import closing
    from awqm.maintenance import _closed_core_authority
    with closing(sqlite3.connect(core.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        key=_closed_core_authority(db,lambda:True)
        jobs=db.execute("SELECT * FROM protected_jobs ORDER BY scope,id").fetchall()
        requests=db.execute("SELECT * FROM protected_job_requests ORDER BY scope,request").fetchall()
        details=db.execute("SELECT receipt_id FROM selected_detail_receipts ORDER BY receipt_id").fetchall()
    require(len(key)==1 and jobs and any(row[3] is not None for row in requests) and details,
            "Actual protected job and completed receipt baseline missing")
    return key,tuple(jobs),tuple(requests),tuple(details)


def _frozen_preview_result(result):
    """Report bounded process evidence; do not expose output or path text."""
    import re
    stderr=result.stderr
    if isinstance(stderr,bytes):
        stderr=stderr.decode("utf-8","replace")
    match=re.search(r"AWQM manager operation failed: (Windows error [0-9]{1,9}|[A-Za-z][A-Za-z0-9_]{0,48})(?:\s|$)",stderr or "")
    return {"exit_code":result.returncode,"manager_error":match.group(1) if match else None,
            "stdout_present":bool(result.stdout),"stderr_present":bool(stderr)}


def _restore_review_readonly_evidence(data,point,record,target,at):
    """Independent synthetic, non-mutating diagnosis, not native authority.

    This never fabricates a stopped-owner token, executes a Manager apply,
    stages data, or substitutes for the actual frozen review result.
    """
    from awqm.storage_locations import LocationSelection,_directory,_data_stat,preview_location
    from awqm.service_storage_topology import service_collection_members,_closed_acl_tree
    from awqm.observation_restore_pointer import _observation,_verify_empty_association,preview_observation_restore
    from awqm.desktop_restore_review import review_restore_point
    from awqm.windows_security import check_acl
    require_hosted()
    require(scm_info()[1]==1,"Diagnostic preflight requires stopped native SCM")
    report={}
    stage="selection_binding"
    # Only exact static failure texts may appear in public JSON.
    known={
       "unverified Service collection member or SQLite sidecar":"unknown_collection_member_or_sidecar",
       "Service collection database missing":"missing_core",
       "no complete point with current Service owner":"ineligible_point",
       "selected verified backup unavailable":"point_unavailable",
       "backup owner or scope is not verified":"point_scope",
       "exact existing storage and backup selection required":"selection_identity",
       "exact canonical Service state required":"state_identity",
       "exact previously selected Service storage required":"binding",
       "restore exceeds approved copy estimate":"copy_estimate",
       "separately approved association history blocks observation restore":"protected_association_history",
       "association history is not closed":"association_not_closed",
       "association scope changed":"association_changed",
       "selected detail receipt pending or unverified":"pending_selected_detail",
       "backup would displace protected job owner authority":"protected_owner_changed",
       "protected job authority is not verifiable":"protected_owner_unverified",
       "the modern RF point must be covered by an exact owner-bound backup":"modern_scope",
    }
    try:
        raw=record.read_bytes()
        item=json.loads(raw)
        def ids(rows):return tuple(tuple(pair) for pair in rows)
        binding=(item["binding"][0],item["binding"][1],ids(item["binding"][2]))
        roots=(Path(item["collection"]),Path(item["backup"]))
        selection=LocationSelection(*roots,tuple(ids(x) for x in item["identities"]),item["revision"],binding)
        root=record.parent.parent
        require(selection.encode()==raw and selection.collection==data and point.parent==selection.backup
                and tuple(_directory(x)[1] for x in roots)==selection.identities,
                "Synthetic pointer mismatch")
        report[stage]=True
        acl=lambda path:check_acl(path,binding[1])
        stage="root_acl"
        for path in (root,record,data,selection.backup,target):acl(path)
        report[stage]=True
        stage="point_acl"
        _closed_acl_tree(point,acl)
        report[stage]=True
        stage="inventory"
        names=service_collection_members(root,data,check_acl=acl)
        report[stage]=True
        report["collection_count"]=len(names)
        stage="empty_association"
        if "association.db" in names:_verify_empty_association(data/"association.db",lambda:True)
        report[stage]="verified_empty" if "association.db" in names else "absent"
        stage="point_review"
        summary,selected=review_restore_point(lambda:selection,at,authorized=lambda:True,
                                             service_owner=binding,internal=True)
        report["activation_available"]=summary.get("activation_available") is True
        reason=summary.get("activation_reason")
        if reason in {"verified_owner","backup_owner_mismatch","legacy_owner_unverified",
                      "modern_backup_unavailable","no_complete_point"}:
            report["activation_reason"]=reason
        report["failed_point_count"]=int(summary.get("verification_failed",0))
        require(selected is not None and selected[0]==point.name,"no complete point with current Service owner")
        report[stage]=True
        stage="destination_and_readonly_preview"
        preserved=tuple(name for name in names if not _observation(name))
        expected=(sum(f.size for f in selected[2] if _observation(f.name))
                  +sum(_data_stat((data/name).lstat())[1] for name in preserved))
        location=preview_location("collection",data,selection.backup,target,state_root=root,copy_bytes=expected)
        exact=preview_observation_restore(location,point.name,selection,quiescent=lambda:True,
            service_owner=binding,service_state=root,service_acl=acl)
        require(exact.snapshot.files==tuple(sorted(selected[2],key=lambda f:f.name)),
                "read-only reviewed point changed")
        report[stage]=True
    except Exception as exc:
        report.update(failed_stage=stage,error_type=type(exc).__name__,reason=known.get(str(exc),"unclassified"))
    return report


def _fixture_authority_mismatch_refusal(command,data,point,record,receipt_path,target,evidence,at):
    """Actual frozen preview refuses each isolated current authority change.

    The mutations are strictly disposable synthetic fixture values; restore
    exact values in finally rather than skipping or weakening any product
    checks. A later valid completed historical detail is retained in the
    old source, not treated as execution authority.
    """
    import sqlite3
    from contextlib import closing
    from awqm.storage import Store
    from awqm.selected_history import SelectedHistory
    require_hosted()
    require(scm_info()[1]==1,"Synthetic fixture requires stopped SCM")
    core=data/"core.db"
    evidence["restore_preview_readonly_evidence"]=_restore_review_readonly_evidence(data,point,record,target,at)
    saved=_fixture_core_authority(point/"core.db")
    baseline=_fixture_core_authority(core)
    require(saved==baseline,"Actual Service point did not bind exact protected authority and historical baseline")
    pointer=digest(record)
    def preview():
        return subprocess.run(command,capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
    def unchanged():
        return not list(target.iterdir()) and digest(record)==pointer and not receipt_path.exists()
    first=preview()
    evidence["baseline_frozen_preview"]=_frozen_preview_result(first)
    require(first.returncode==0 and unchanged(),"Baseline frozen restore review unavailable before mismatch probes")
    key=baseline[0][0][0]
    with closing(sqlite3.connect(core)) as db,db:
        db.execute("UPDATE metadata SET value=? WHERE key='protected_job_key'",
                   ("0"*64 if key!="0"*64 else "1"*64,))
    try:
        require(preview().returncode==2 and unchanged(),"Frozen Manager accepted changed protected job owner key")
    finally:
        with closing(sqlite3.connect(core)) as db,db:
            db.execute("UPDATE metadata SET value=? WHERE key='protected_job_key'",(key,))
    scope,request,job,value=next(row for row in baseline[2] if row[3] is not None)
    with closing(sqlite3.connect(core)) as db,db:
        db.execute("UPDATE protected_job_requests SET receipt=NULL WHERE scope=? AND request=?",(scope,request))
    try:
        require(preview().returncode==2 and unchanged(),"Frozen Manager accepted changed protected idempotency receipt")
        with closing(sqlite3.connect(core)) as db:
            require(tuple(db.execute("SELECT * FROM protected_jobs ORDER BY scope,id"))==baseline[1],
                    "Receipt-only fixture unexpectedly changed the job rows")
    finally:
        with closing(sqlite3.connect(core)) as db,db:
            db.execute("UPDATE protected_job_requests SET receipt=? WHERE scope=? AND request=?",(value,scope,request))
    require(_fixture_core_authority(core)==baseline,"Synthetic protected authority mismatch was not restored exactly")
    with Store(data,mode="diagnostic") as store:
        detail=SelectedHistory(store)
        later=_fixture_detail_receipt(at)
        require(detail.stage(later),"Synthetic valid pending receipt missing")
    try:
        require(preview().returncode==2 and unchanged(),"Frozen Manager accepted current selected-detail pending receipt")
    finally:
        with Store(data,mode="diagnostic") as store:
            require(SelectedHistory(store).save(later),"Synthetic pending receipt could not become completed history")
    current=_fixture_core_authority(core)
    require(current[:3]==baseline[:3] and len(current[3])==len(baseline[3])+1
            and preview().returncode==0 and unchanged(),
            "Completed historical receipt was incorrectly treated as changed execution authority")
    evidence.update(exact_protected_authority_baseline=True,changed_protected_key_refused=True,
                    changed_idempotency_receipt_only_refused=True,selected_detail_pending_refused=True,
                    completed_historical_detail_difference_admitted=True)
    return saved,current


def verify_native_storage_selection(root,installed,candidate,service_sid,args,start,stop,manager_run,evidence,
                                    *, restore_qualified=False, rollback_qualified=False, restore_evidence=None):
    """Actual dedicated SCM service, frozen Manager, protected NTFS destinations.

    Run only on a newly staged qualification candidate with selection enabled,
    in the disposable hosted job after the ordinary fixed-root rollback test.
    Never repair an activated selection or remove either observation original.
    """
    require_hosted()
    import sqlite3
    from contextlib import closing
    from awqm.backup_schedule import BackupScheduleStore
    from awqm.maintenance import verified_backup,verify
    from awqm.model import Radio
    from awqm.storage import Store
    from awqm.storage_locations import _collection_leaf
    from awqm.windows_security import check_acl
    from awqm.service_storage_topology import service_backup_binding
    record=root/"config/storage-locations.json"
    original_data=root/"data"; original_backup=root/"backup"
    require(not record.exists(),"Storage qualification must start unselected")
    evidence["dedicated_frozen_scm"]=True

    def selected_files(folder):
        return {p.name:digest(p) for p in folder.iterdir() if p.is_file() and _collection_leaf(p.name)}

    def snapshot_bytes(folder):
        return {p.relative_to(folder).as_posix():digest(p) for p in folder.rglob("*") if p.is_file()}

    def new_target(kind):
        target=root.parent/("AWQM-storage-"+kind+"-"+secrets.token_hex(8))
        target.mkdir()
        subprocess.run(["icacls",str(target),"/inheritance:r","/grant:r","*S-1-5-18:(OI)(CI)F",
                        "*S-1-5-32-544:(OI)(CI)F","*"+service_sid+":(OI)(CI)F"],
                       check=True,capture_output=True)
        subprocess.run(["icacls",str(target),"/setowner","*S-1-5-32-544"],check=True,capture_output=True)
        check_acl(target,service_sid)
        return target

    def manager_select(kind,target,*,approve):
        require(scm_info()[1]==1,"Service must be stopped before storage approval")
        command=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind",kind,
                 "--target",str(target),"--confirm"]
        interactive_storage_selection(command,approve=approve)

    # Synthetic observation only. Seed a verified old backup while fixed,
    # then stage exact byte copies. Nothing in secrets/config is read into the report.
    stamp=int(time.time())-120
    # Keep both synthetic observations in the same KST date so the second
    # selected-store write opens an existing data member instead of creating
    # a fixture-owned extra file after selection.
    from awqm.storage import day_for,day_start
    stamp=day_start(day_for(stamp-86400))+3600
    def radio(t):
        return Radio("fixture-selection:0","fixture-selection","SYNTHETIC-AP","fixture",
                     "5GHz",44,t,25,2,-94,source="aos8-cli-unvalidated")
    old_point=original_backup/("manual-"+secrets.token_hex(16))
    with Store(original_data,mode="diagnostic") as store:
        store.save(radio(stamp))
        verified_backup(store,old_point,include_raw=True,include_aggregates=True)
    # Ownership of files generated by the elevated *fixture* is normalized
    # only before the test, just as provision_fixture creates its synthetic
    # root. No destination ACL is repaired after Manager publication.
    subprocess.run(["icacls",str(original_data),"/setowner","*S-1-5-32-544","/T"],
                   check=True,capture_output=True)
    subprocess.run(["icacls",str(old_point),"/setowner","*S-1-5-32-544","/T"],
                   check=True,capture_output=True)
    data_before=selected_files(original_data)
    point_before=snapshot_bytes(old_point)
    updates=original_backup/"updates"
    require(updates.is_dir(),"Fixed update archive fixture missing")
    updates_id=(updates.stat().st_dev,updates.stat().st_ino)
    collection_target=new_target("collection")
    backup_target=new_target("backup")
    manager_select("collection",collection_target,approve=False)
    require(not record.exists() and not list(collection_target.iterdir()),"Cancelled storage approval changed state")
    evidence["cancel_no_mutation"]=True
    manager_select("collection",collection_target,approve=True)
    selected_data=collection_target/"AWQM-data"
    first=json.loads(record.read_text("utf-8"))
    require(first["version"]==2 and first["revision"]==1 and first["binding"][:2]==["service",service_sid]
            and Path(first["collection"])==selected_data and Path(first["backup"])==original_backup,
            "Collection selection was not bound to the dedicated Service principal")
    require(selected_files(selected_data)==data_before and selected_files(original_data)==data_before,
            "Collection original or exact copy changed")
    evidence["collection_exact_copy"]=True
    manager_select("backup",backup_target,approve=True)
    selected_backup=backup_target/"AWQM-backup"
    second=json.loads(record.read_text("utf-8"))
    require(second["revision"]==2 and second["binding"]==first["binding"]
            and Path(second["collection"])==selected_data and Path(second["backup"])==selected_backup,
            "Independent backup selection did not preserve the active collection selection")
    copied=selected_backup/old_point.name
    require(snapshot_bytes(copied)==point_before and snapshot_bytes(old_point)==point_before
            and not (selected_backup/"updates").exists() and updates.is_dir()
            and (updates.stat().st_dev,updates.stat().st_ino)==updates_id,
            "Backup copy or fixed update custody changed")
    evidence["backup_exact_copy"]=True
    evidence["fixed_update_archive_retained"]=True
    for path in (record,selected_data,selected_backup,*selected_data.rglob("*"),*selected_backup.rglob("*")):
        check_acl(path,service_sid)
    evidence["owner_acl_verified"]=True

    # Inject a new synthetic observation only into the selected fixture
    # while the dedicated Service is demonstrably stopped. The subsequent
    # real scheduler must back up this later timestamp, never the original.
    with Store(selected_data,mode="diagnostic") as store:
        store.save(radio(stamp+60))
    if restore_qualified:
        _fixture_seed_core_authority(selected_data,stamp+60)
        from awqm.hang_investigation import HangInvestigationManager
        historical=HangInvestigationManager(root,data_root=selected_data)
        incident=historical.register_manual_report(physical_ap_id="historical-fixture-ap",
            ap_name="historical-fixture-ap",owner_wlc_id="fixture",symptom_type="ap_drop",
            channel="operator",note="synthetic-private-note")
        job=historical.approve_and_queue(incident["incident_id"],physical_ap_id="historical-fixture-ap",
            ap_name="historical-fixture-ap",owner_wlc_id="fixture",actor="synthetic-private-actor")
        historical.complete_investigation(job["job_id"],state="PARTIAL",result={"raw":"synthetic-private-result"})
        from awqm.hourly_rf_store import HourlyRFStore
        def modern_sample(at):
            modern=HourlyRFStore(selected_data)
            try:
                require(modern.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                    radio_id="fixture-modern",band="5GHz",observed_at=at,ap_name="synthetic-ap",
                    owner_wlc_id="fixture",utilization=30,interference=2,noise=-95,clients=3)])["accepted"]==1,
                    "Synthetic modern RF fixture unavailable")
            finally:modern.close()
        modern_sample(stamp+60)
        subprocess.run(["icacls",str(selected_data/"hourly-rf-v2.db"),"/setowner","*S-1-5-32-544"],
                       check=True,capture_output=True)

        # Only the newly created *fixture* database may be normalized before
        # scheduled backup. Never repair the product's staged restore ACL.
        subprocess.run(["icacls",str(historical.db_path),"/setowner","*S-1-5-32-544"],
                       check=True,capture_output=True)
    for path in (selected_data,*selected_data.rglob("*")):
        check_acl(path,service_sid)
    require(selected_files(original_data)==data_before,"Retained collection changed before runtime start")
    evidence["control_acl_before_scheduled_backup"]=_fixture_service_control_acl(root,service_sid)
    schedule=BackupScheduleStore(root)
    require(not schedule.read().policy.enabled,"Fixture schedule unexpectedly enabled")
    schedule.configure(schedule.read(),_fixture_due_policy(int(time.time())),authorized=lambda:scm_info()[1]==1)
    subprocess.run(["icacls",str(root/"config/backup-schedule.json"),"/setowner","*S-1-5-32-544"],
                   check=True,capture_output=True)
    check_acl(root/"config/backup-schedule.json",service_sid)

    manager_run("enable-manual")
    start("selected Service running with collection paused")
    schedule_points=lambda:list(selected_backup.glob("scheduled-*"))
    wait_for("actual selected Service scheduled backup",lambda:len(schedule_points())==1,120)
    stop()
    manager_run("disable-startup")
    evidence["control_acl_after_scheduled_backup"]=_fixture_service_control_acl(root,service_sid)
    scheduled,=schedule_points()
    require(not list(original_backup.glob("scheduled-*")),"Service wrote the obsolete backup location")
    for path in (scheduled,*scheduled.rglob("*")):
        check_acl(path,service_sid)
    evidence["scheduled_backup_written_selected_location"]=True
    manifest=verify(scheduled)
    binding=(second["binding"][0],second["binding"][1],tuple(tuple(pair) for pair in second["binding"][2]))
    require(manifest["service_binding"]==service_backup_binding(binding),"Actual scheduled backup not bound to Service")
    with closing(sqlite3.connect((scheduled/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT max(observed_at) FROM latest WHERE radio_id='fixture-selection:0'").fetchone()==(stamp+60,),
                "Scheduled backup did not read the selected collection data")
    evidence["scheduled_backup_read_selected_collection"]=True
    require(selected_files(original_data)==data_before and snapshot_bytes(old_point)==point_before
            and snapshot_bytes(copied)==point_before,"Runtime changed retained observation or original backup")
    pointer_hash=digest(record)
    before_rejected={path.name:snapshot_bytes(path) for path in (selected_data,selected_backup)}
    # The current update contract is deliberately fixed-root only. All
    # mutating legacy paths must refuse the selected topology, not downgrade
    # or displace either root. The existing fixed-root lifecycle already
    # exercised a successful upgrade and rollback independently.
    base=[str(candidate/"AWQM.exe"),"--manager"]
    bundle=["--id","fixture-upgrade"]
    archive=["--archive",str(args.archive),"--sha256",args.sha256]
    for argv in (["prepare-update",*bundle,*archive],["switch-program",*bundle,*archive],
                 ["switch-status",*bundle],["reverse-program",*bundle],
                 ["rollback-data",*bundle,"--acknowledge-data-displacement","--include-association-history"]):
        refusal=subprocess.run([*base,*argv],capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
        require(refusal.returncode==2 and b"AWQM manager operation failed: ValueError" in refusal.stderr,
                "Legacy selected-topology command did not reach expected refusal: "+argv[0])
    require(digest(record)==pointer_hash and selected_files(original_data)==data_before
            and snapshot_bytes(old_point)==point_before and
            {path.name:snapshot_bytes(path) for path in (selected_data,selected_backup)}==before_rejected,
            "Refused legacy update modified a storage original or selection")
    evidence["legacy_update_and_rollback_fail_closed"]=True
    manager_run("enable-manual")
    start("selected Service restarted with durable backup schedule receipt")
    stop()
    manager_run("disable-startup")
    require(len(schedule_points())==1 and digest(record)==pointer_hash and
            selected_files(original_data)==data_before and snapshot_bytes(old_point)==point_before,
            "Selected Service restart duplicated the scheduled point or modified retained data")
    evidence.update(restart_selected_no_duplicate=True,originals_retained=True,operating_network=False,state="verified")
    if restore_qualified:
        require(restore_evidence is not None,"Explicit restore evidence sink required")
        verify_native_service_restore(root,installed,candidate,service_sid,args,start,stop,
            manager_run,restore_evidence,selection=second,selected_data=selected_data,
            selected_backup=selected_backup,point=scheduled,point_manifest=manifest,
            stamp=stamp,radio=radio,modern_sample=modern_sample,manager=historical,new_target=new_target,
            fixed_data=original_data,fixed_data_receipt=data_before,fixed_point=old_point,
            fixed_point_receipt=point_before,selected_files=selected_files,snapshot_bytes=snapshot_bytes,
            rollback_qualified=rollback_qualified)



def verify_native_service_restore(root,installed,candidate,service_sid,args,start,stop,manager_run,evidence,
                                  *,selection,selected_data,selected_backup,point,point_manifest,
                                  stamp,radio,modern_sample,manager,new_target,fixed_data,fixed_data_receipt,fixed_point,
                                  fixed_point_receipt,selected_files,snapshot_bytes,rollback_qualified=False):
    """Actual stopped dedicated Service point selection, never production data.

    The older point was created by the *running native Service* in the
    independently selected backup location. A fresh interactive Manager
    review/apply consumes it while preserving current authority and both
    original roots. A later scheduled backup proves the restarted service
    opens the restored collection, not either retained original.
    """
    require_hosted()
    import sqlite3
    from datetime import datetime
    from contextlib import closing
    from awqm.investigation_history_archive import ARCHIVE_NAME,verify_investigation_projection
    from awqm.backup_schedule import BackupSchedule,BackupScheduleStore,schedule_window
    from awqm.maintenance import verify
    from awqm.storage import Store
    from awqm.windows_security import check_acl
    from awqm.storage_locations import read_restore_pointer_receipt
    from awqm.control_ledger import ControlLedger
    record=root/"config/storage-locations.json"
    receipt=root/"config/observation-restore-pointer.json"
    require(scm_info()[1]==1 and not receipt.exists(),"Stopped fresh restore scope required")
    require(point_manifest["investigation_history"]=="projection_v1","Service point omitted historical projection")
    require(point_manifest["format"]==2 and point_manifest.get("include_modern_rf") is True,
            "Service point omitted modern RF evidence")
    with closing(sqlite3.connect((point/"hourly-rf-v2.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT max(last_valid_at) FROM rf_hourly_v2").fetchone()==(stamp+60,),
                "Service point modern RF evidence mismatch")
    evidence["native_same_owner_modern_rf_point"]=True
    point_before=snapshot_bytes(point)
    point_at=int(datetime.fromisoformat(point_manifest["created_at"]).timestamp())+1
    old_summary=verify_investigation_projection(point/ARCHIVE_NAME,allowed=lambda:True,
        created_at=point_manifest["created_at"],binding=point_manifest["service_binding"])
    require((old_summary["incidents"],old_summary["terminal_jobs"])==(1,1),
            "Older Service point did not preserve the exact historical evidence")
    require(not (point/manager.db_path.name).exists(),"Service backup copied live investigation authority")
    evidence["native_same_owner_historical_point"]=True

    # A second current-only observation and active investigation prove that
    # restore cannot silently cancel or displace a live authority queue.
    with Store(selected_data,mode="diagnostic") as store:
        store.save(radio(stamp+120))
    modern_sample(stamp+120)
    now_incident=manager.register_manual_report(physical_ap_id="current-fixture-ap",
        ap_name="current-fixture-ap",owner_wlc_id="fixture",symptom_type="ap_drop",
        channel="operator",note="newer synthetic operator note")
    active=manager.approve_and_queue(now_incident["incident_id"],physical_ap_id="current-fixture-ap",
        ap_name="current-fixture-ap",owner_wlc_id="fixture")
    target=new_target("restore")
    base=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind","restore","--target",str(target),
          "--at",str(point_at)]
    pointer_before=digest(record)
    denied=subprocess.run(base,capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
    require(denied.returncode!=0 and not list(target.iterdir()) and digest(record)==pointer_before
            and not receipt.exists(),"Active Service investigation was not held")
    evidence["active_investigation_restore_refused"]=True
    manager.complete_investigation(active["job_id"],state="CANCELLED")
    old_core_authority,current_core_authority=_fixture_authority_mismatch_refusal(base,selected_data,point,
        record,receipt,target,evidence,stamp+120)
    kept=snapshot_bytes(selected_data)
    empty_association=(selected_data/"association.db").is_file()
    live_authority=digest(manager.db_path)
    require(selected_files(fixed_data)==fixed_data_receipt and snapshot_bytes(fixed_point)==fixed_point_receipt,
            "Fixture changed the retained original before restore")

    preview=subprocess.run(base,capture_output=True,stdin=subprocess.DEVNULL,timeout=150,text=True,
                           encoding="utf-8",errors="replace")
    evidence["final_frozen_preview"]=_frozen_preview_result(preview)
    require(preview.returncode==0,"Frozen Service restore point review unavailable")
    summary=json.loads(preview.stdout.strip())
    require(summary["status"]=="review_only" and summary["kind"]=="restore"
            and summary["can_apply"] is True and summary["original_retained"] is True
            and Path(summary["source"])==selected_data and Path(summary["destination_parent"])==target
            and summary["restore_at_utc"]==point_at-1 and summary["modern_rf_included"] is True
            and summary["empty_association_schema_omitted"] is empty_association
            and summary["historical_investigation"]=={"scope":"projection_v1","incidents":1,"terminal_jobs":1,
                "current_authority_retained":True,"read_only":True},
            "Unexpected Service restore review or independent gate")
    require(not list(target.iterdir()) and digest(record)==pointer_before and not receipt.exists(),
            "Service point review changed active storage")
    noninteractive=subprocess.run([*base,"--confirm"],capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
    require(noninteractive.returncode!=0 and not list(target.iterdir()) and digest(record)==pointer_before,
            "Noninteractive Service point restore was not refused")
    interactive_storage_selection([*base,"--confirm"],approve=False,phrase="서비스 관측 복원")
    require(not list(target.iterdir()) and digest(record)==pointer_before and not receipt.exists(),
            "Cancelled Service point restore changed storage")
    evidence["review_and_cancel_no_mutation"]=True

    evidence["interactive_restore_approval"]={}
    try:
        interactive_storage_selection([*base,"--confirm"],approve=True,phrase="서비스 관측 복원",
                                      timeout=240,evidence=evidence["interactive_restore_approval"])
    finally:
        evidence["interactive_restore_terminal_state"]=_restore_apply_terminal_evidence(record,receipt,target,pointer_before)
        evidence["control_acl_after_restore_attempt"]=_fixture_service_control_acl(root,service_sid)
    restored=target/"AWQM-data"
    current=json.loads(record.read_text("utf-8"))
    require(current["revision"]==selection["revision"]+1 and current["binding"]==selection["binding"]
            and Path(current["collection"])==restored and Path(current["backup"])==selected_backup,
            "Service restored point was not atomically selected under exact owner")
    journal=read_restore_pointer_receipt(root)
    require(journal is not None and journal["phase"]=="closed" and journal["binding"]==selection["binding"]
            and Path(journal["retained_root"][0])==selected_data,
            "Native Service restore receipt not durably closed")
    require(ControlLedger(root).verify_continuity()["restore_pending"] is False,
            "Service restore control fence remained active")
    for path in (record,receipt,restored,*restored.rglob("*")):
        check_acl(path,service_sid)
    require(not (restored/"association.db").exists(),"Separately approved client DB bytes were copied")
    require(_fixture_core_authority(restored/"core.db")==old_core_authority and
            _fixture_core_authority(selected_data/"core.db")==current_core_authority,
            "Restored protected authority or completed historical receipt scope differs")
    evidence["restored_exact_authority_and_older_completed_receipts"]=True
    require(digest(restored/manager.db_path.name)==live_authority,
            "Current Service investigation authority changed at restore")
    with closing(sqlite3.connect((restored/manager.db_path.name).as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT COUNT(*) FROM hang_incidents_v15").fetchone()==(2,)
                and db.execute("SELECT COUNT(*) FROM hang_investigations WHERE state IN ('QUEUED','RUNNING')").fetchone()==(0,),
                "Service restored historical approval/job state into the live queue")
    require(digest(restored/ARCHIVE_NAME)==digest(point/ARCHIVE_NAME)
            and digest(restored/"core.db")==digest(point/"core.db")
            and digest(restored/"hourly-rf-v2.db")==digest(point/"hourly-rf-v2.db")
            and verify_investigation_projection(restored/ARCHIVE_NAME,allowed=lambda:True,
                binding=point_manifest["service_binding"])==old_summary,
            "Service restore did not copy the exact verified history and core")
    require(snapshot_bytes(selected_data)==kept and snapshot_bytes(point)==point_before
            and selected_files(fixed_data)==fixed_data_receipt and snapshot_bytes(fixed_point)==fixed_point_receipt,
            "Service restore modified a retained original or backup point")
    evidence.update(owner_acl=True,exact_core_and_historical_projection=True,current_authority_preserved=True,
                    durable_pointer_and_control_fence_closed=True,all_originals_retained=True)
    first_restored=None
    first_restored_receipt=None
    if rollback_qualified:
        rollback_command=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind","restore-rollback"]
        preview=subprocess.run(rollback_command,capture_output=True,stdin=subprocess.DEVNULL,timeout=150,
                               text=True,encoding="utf-8",errors="replace")
        require(preview.returncode==0,"Frozen Service retained-original review failed")
        rollback_summary=json.loads(preview.stdout.strip())
        require(rollback_summary["can_apply"] is True and rollback_summary["operator_records_match"] is True
                and Path(rollback_summary["source"])==restored
                and Path(rollback_summary["retained_original"])==selected_data
                and rollback_summary["bytes_to_copy"]==0
                and rollback_summary["legacy_update_rollback_available"] is False,
                "Unexpected retained-original Service rollback review")
        before_rollback=digest(record),digest(receipt),snapshot_bytes(restored),snapshot_bytes(selected_data)
        refused=subprocess.run([*rollback_command,"--confirm"],capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
        require(refused.returncode!=0,"Noninteractive native Service reactivation was not refused")
        interactive_storage_selection([*rollback_command,"--confirm"],approve=False,phrase="서비스 이전 원본 복귀")
        require(before_rollback==(digest(record),digest(receipt),snapshot_bytes(restored),snapshot_bytes(selected_data)),
                "Cancelled Service original-reactivation changed data")
        interactive_storage_selection([*rollback_command,"--confirm"],approve=True,phrase="서비스 이전 원본 복귀")
        reverted=json.loads(record.read_text("utf-8"))
        require(Path(reverted["collection"])==selected_data and Path(reverted["backup"])==selected_backup
                and reverted["revision"]==current["revision"]+1 and reverted["binding"]==current["binding"]
                and read_restore_pointer_receipt(root)["phase"]=="closed"
                and not ControlLedger(root).verify_continuity()["restore_pending"],
                "Native Service original-reactivation pointer or fence mismatch")
        require(snapshot_bytes(restored)==before_rollback[2] and snapshot_bytes(selected_data)==kept,
                "Native Service reactivation modified either observation root")
        for path in (record,receipt,selected_data,*selected_data.rglob("*")):
            check_acl(path,service_sid)
        evidence["actual_service_original_reactivation"]=True
        # Reapply the same independently verified earlier point to another
        # fresh destination, never discard or overwrite the first restore.
        first_restored=restored
        first_restored_receipt=snapshot_bytes(restored)
        next_target=new_target("restore-repeat")
        repeat=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind","restore",
                "--target",str(next_target),"--at",str(point_at),"--confirm"]
        interactive_storage_selection(repeat,approve=True,phrase="서비스 관측 복원",timeout=240)
        restored=next_target/"AWQM-data"
        again=json.loads(record.read_text("utf-8"))
        require(Path(again["collection"])==restored and again["revision"]==reverted["revision"]+1
                and snapshot_bytes(restored)==first_restored_receipt
                and snapshot_bytes(first_restored)==first_restored_receipt,
                "Second explicit restore replaced original or earlier restore")


    # A second explicit fixture schedule creates a fresh due slot after its
    # approval. Its actual Service-produced backup must contain the older
    # restored observation (stamp+60), not the retained later source (+120).
    schedule=BackupScheduleStore(root)
    schedule.configure(schedule.read(),BackupSchedule(),authorized=lambda:scm_info()[1]==1)
    now=int(time.time())
    floor=schedule.read().approval_floor
    if floor is not None and now<=floor:
        wait_for("fresh fixture schedule approval time",lambda:int(time.time())>floor,10)
        now=int(time.time())
    minute=((now+9*3600)//60+1)%1440
    policy=BackupSchedule(enabled=True,hours=1,anchor_minutes=minute,enabled_at=now)
    _,next_slot=schedule_window(policy,now)
    require(next_slot is not None and now<next_slot<=now+60,"Fresh post-restore due point unavailable")
    schedule.configure(schedule.read(),policy,authorized=lambda:scm_info()[1]==1)
    # Test-created policy only; do not repair any restored directory/receipt.
    subprocess.run(["icacls",str(root/"config/backup-schedule.json"),"/setowner","*S-1-5-32-544"],
                   check=True,capture_output=True)
    # Maintenance ticks at five-minute cadence; make the newly approved
    # slot due before starting the restarted service, not after its first tick.
    wait_for("fresh post-restore Service slot due",lambda:int(time.time())>=next_slot,65)
    manager_run("enable-manual")
    start("restored Service running with collection paused")
    wait_for("post-restore actual Service scheduled backup",
             lambda:len(tuple(selected_backup.glob("scheduled-*")))==2,180)
    stop()
    manager_run("disable-startup")
    newer=[p for p in selected_backup.glob("scheduled-*") if p!=point]
    require(len(newer)==1,"Unexpected new Service backup count")
    post=verify(newer[0])
    require(post["service_binding"]==point_manifest["service_binding"],"Restored Service owner changed")
    with closing(sqlite3.connect((newer[0]/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT max(observed_at) FROM latest WHERE radio_id='fixture-selection:0'").fetchone()==(stamp+60,),
                "Restarted Service used a retained data root instead of restored point")
    with closing(sqlite3.connect((newer[0]/"hourly-rf-v2.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT max(last_valid_at) FROM rf_hourly_v2").fetchone()==(stamp+60,),
                "Restarted Service did not use restored modern RF point")
    require(snapshot_bytes(selected_data)==kept and snapshot_bytes(point)==point_before
            and selected_files(fixed_data)==fixed_data_receipt and snapshot_bytes(fixed_point)==fixed_point_receipt,
            "Restored Service runtime modified retained original or source backup")
    evidence["actual_scm_restart_used_restored_collection_and_selected_backup"]=True
    if rollback_qualified:
        # A newer operator record must refuse even a read-only retained
        # rollback review; never silently displace it with the retained copy.
        from awqm.hang_investigation import HangInvestigationManager
        current_manager=HangInvestigationManager(root,data_root=restored)
        current_manager.register_manual_report(physical_ap_id="post-restore-fixture-ap",
            ap_name="post-restore-fixture-ap",owner_wlc_id="fixture",symptom_type="ap_drop",
            channel="operator",note="newer synthetic operator evidence")
        before_hold=digest(record),digest(receipt),snapshot_bytes(restored),snapshot_bytes(selected_data)
        held=subprocess.run(rollback_command,capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
        require(held.returncode!=0 and before_hold==(digest(record),digest(receipt),snapshot_bytes(restored),
                snapshot_bytes(selected_data)) and snapshot_bytes(first_restored)==first_restored_receipt,
                "Newer Service operator records did not block original reactivation")
        evidence["newer_operator_record_blocks_reactivation"]=True


    # Legacy rollback cannot silently use the obsolete default now that a
    # closed owner-bound restoration exists. There is not yet a native
    # Service restore-original action; report that explicitly, not as pass.
    before=digest(record),digest(receipt),snapshot_bytes(restored),snapshot_bytes(selected_data)
    command=[str(candidate/"AWQM.exe"),"--manager","rollback-data","--id","fixture-upgrade",
             "--acknowledge-data-displacement","--include-association-history"]
    refused=subprocess.run(command,capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
    require(refused.returncode==2 and b"AWQM manager operation failed: ValueError" in refused.stderr,
            "Legacy Service rollback bypassed selected restore guard")
    require(before==(digest(record),digest(receipt),snapshot_bytes(restored),snapshot_bytes(selected_data)),
            "Refused legacy rollback modified restored or retained source")
    evidence.update(legacy_rollback_fail_closed=True,service_restore_original_rollback_supported=rollback_qualified,
                    state="verified_bounded_restore",operating_network=False)


def verify_native_fixed_service_restore(root,installed,candidate,service_sid,args,start,stop,manager_run,evidence):
    """Separate fixed-data / selected-backup native qualification.

    Do not use an already-selected collection fixture or claim this run
    repeats the independently proven selected-both topology.
    """
    require_hosted()
    import sqlite3
    from datetime import datetime
    from contextlib import closing
    from awqm.backup_schedule import BackupSchedule,BackupScheduleStore,schedule_window
    from awqm.control_ledger import ControlLedger
    from awqm.hang_investigation import HangInvestigationManager
    from awqm.hang_roles import RoleGate
    from awqm.hourly_rf_store import HourlyRFStore
    from awqm.investigation_history_archive import ARCHIVE_NAME,verify_investigation_projection
    from awqm.maintenance import verified_backup,verify
    from awqm.model import Radio
    from awqm.storage import Store,day_for,day_start
    from awqm.storage_locations import _collection_leaf,read_restore_pointer_receipt
    from awqm.service_storage_topology import fixed_service_private_proof,service_backup_binding
    from awqm.windows_security import check_acl
    require(scm_info()[1]==1,"Fixed Service fixture must be stopped")
    data=root/"data";backup=root/"backup"
    record=root/"config/storage-locations.json";receipt=root/"config/observation-restore-pointer.json"
    require(not record.exists() and not receipt.exists(),"Fixed Service fixture unexpectedly selected")
    # Real private key was generated by the earlier paused registered Service.
    # Initialize the official role schema locally, never run a role probe.
    key=data/"observed-history.dpapi";roles=data/"controller-roles.sqlite3"
    require(key.is_file(),"Dedicated fixture's actual DPAPI history key missing")
    role=RoleGate(roles,trusted_keys=lambda *_:())
    with closing(role._db()) as db:db.commit()
    subprocess.run(["icacls",str(roles),"/setowner","*S-1-5-32-544"],check=True,capture_output=True)
    def private():
        return fixed_service_private_proof(root,data,check_acl=lambda p:check_acl(p,service_sid))
    require({row[0] for row in private()}=={key.name,roles.name},"Fixed private pair not verified")
    # Do not digest/read the private key or role contents into fixture evidence.
    def observed(folder):
        return {p.name:digest(p) for p in folder.iterdir() if p.is_file() and _collection_leaf(p.name)}
    def point_bytes(folder):
        return {p.relative_to(folder).as_posix():digest(p) for p in folder.rglob("*") if p.is_file()}
    def target(kind):
        out=root.parent/("AWQM-fixed-"+kind+"-"+secrets.token_hex(8))
        out.mkdir()
        subprocess.run(["icacls",str(out),"/inheritance:r","/grant:r","*S-1-5-18:(OI)(CI)F",
                        "*S-1-5-32-544:(OI)(CI)F","*"+service_sid+":(OI)(CI)F"],check=True,capture_output=True)
        subprocess.run(["icacls",str(out),"/setowner","*S-1-5-32-544"],check=True,capture_output=True)
        check_acl(out,service_sid);return out
    stamp=day_start(day_for(int(time.time())-86400))+3600
    def radio(at):
        return Radio("fixture-fixed:0","fixture-fixed","SYNTHETIC-AP","fixture","5GHz",
                     44,at,25,2,-94,source="aos8-cli-unvalidated")
    def modern(at):
        m=HourlyRFStore(data)
        try:
            require(m.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:02",
                radio_id="fixture-fixed-modern",band="5GHz",observed_at=at,ap_name="synthetic-ap",
                owner_wlc_id="fixture",utilization=30,interference=2,noise=-95,clients=3)])["accepted"]==1,
                "Fixed synthetic RF fixture unavailable")
        finally:m.close()
    older=backup/("manual-"+secrets.token_hex(16))
    with Store(data,mode="diagnostic") as store:
        store.save(radio(stamp))
        verified_backup(store,older,include_raw=True,include_aggregates=True)
    modern(stamp)
    _fixture_seed_core_authority(data,stamp)
    manager=HangInvestigationManager(root,data_root=data)
    incident=manager.register_manual_report(physical_ap_id="fixed-historical-ap",ap_name="fixed-historical-ap",
        owner_wlc_id="fixture",symptom_type="ap_drop",channel="operator",note="synthetic historical note")
    job=manager.approve_and_queue(incident["incident_id"],physical_ap_id="fixed-historical-ap",
        ap_name="fixed-historical-ap",owner_wlc_id="fixture")
    manager.complete_investigation(job["job_id"],state="PARTIAL")
    # Normalize only fixture-created files before the actual selection.
    for path in (older,data/"hourly-rf-v2.db",manager.db_path):
        command=["icacls",str(path),"/setowner","*S-1-5-32-544"]
        if path.is_dir():command.append("/T")
        subprocess.run(command,check=True,capture_output=True)
    old_backup=point_bytes(older)
    backup_target=target("backup")
    select=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind","backup","--target",str(backup_target),"--confirm"]
    interactive_storage_selection(select,approve=True)
    selected_backup=backup_target/"AWQM-backup"
    previous=json.loads(record.read_text("utf-8"))
    require(previous["revision"]==1 and Path(previous["collection"])==data and Path(previous["backup"])==selected_backup
            and previous["binding"][:2]==["service",service_sid]
            and point_bytes(selected_backup/older.name)==old_backup and point_bytes(older)==old_backup
            and not (selected_backup/"updates").exists() and (backup/"updates").is_dir(),
            "Fixed collection / selected backup scope not established")
    evidence["actual_backup_only_selection"]=True
    schedule=BackupScheduleStore(root)
    require(not schedule.read().policy.enabled,"Fixed fixture schedule unexpectedly enabled")
    schedule.configure(schedule.read(),_fixture_due_policy(int(time.time())),authorized=lambda:scm_info()[1]==1)
    subprocess.run(["icacls",str(root/"config/backup-schedule.json"),"/setowner","*S-1-5-32-544"],
                   check=True,capture_output=True)
    manager_run("enable-manual")
    start("fixed collection Service using selected backup")
    wait_for("fixed-source actual owner-bound scheduled point",lambda:len(tuple(selected_backup.glob("scheduled-*")))==1,120)
    stop();manager_run("disable-startup")
    point,=tuple(selected_backup.glob("scheduled-*"))
    manifest=verify(point)
    binding=(previous["binding"][0],previous["binding"][1],tuple(tuple(v) for v in previous["binding"][2]))
    require(manifest["service_binding"]==service_backup_binding(binding) and manifest["format"]==2
            and manifest["investigation_history"]=="projection_v1"
            and all(not (point/name).exists() for name in (key.name,roles.name,"association.db",manager.db_path.name)),
            "Fixed-source point exported a private leaf or omitted authorized observation scope")
    point_before=point_bytes(point)
    # Later current observation and operator report remain in the original.
    with Store(data,mode="diagnostic") as store:store.save(radio(stamp+60))
    modern(stamp+60)
    manager.register_manual_report(physical_ap_id="fixed-current-ap",ap_name="fixed-current-ap",
        owner_wlc_id="fixture",symptom_type="ap_drop",channel="operator",note="newer synthetic current note")
    current_authority=digest(manager.db_path)
    expected_at=int(datetime.fromisoformat(manifest["created_at"]).timestamp())
    restore_target=target("restore")
    command=[str(installed/"AWQM.exe"),"--manager","storage-review","--kind","restore","--target",
             str(restore_target),"--at",str(expected_at+1)]
    old_core_authority,current_core_authority=_fixture_authority_mismatch_refusal(command,data,point,
        record,receipt,restore_target,evidence,stamp+60)
    fixed_before=private()
    original=observed(data)
    result=subprocess.run(command,capture_output=True,stdin=subprocess.DEVNULL,timeout=150,
                          text=True,encoding="utf-8",errors="replace")
    require(result.returncode==0,"Native fixed-source Service restore preview unavailable")
    review=json.loads(result.stdout.strip())
    require(review["can_apply"] is True and review["fixed_private_retained_in_place"] is True
            and review["fixed_original_reactivation_supported"] is False
            and review["restore_at_utc"]==expected_at and Path(review["source"])==data,
            "Fixed private preservation not disclosed before restore")
    previous_hash=digest(record)
    interactive_storage_selection([*command,"--confirm"],approve=False,phrase="서비스 관측 복원")
    require(not list(restore_target.iterdir()) and digest(record)==previous_hash
            and not receipt.exists() and private()==fixed_before,"Cancelled fixed restore changed original state")
    evidence["interactive_restore_approval"]={}
    try:
        interactive_storage_selection([*command,"--confirm"],approve=True,phrase="서비스 관측 복원",
                                      timeout=240,evidence=evidence["interactive_restore_approval"])
    finally:
        evidence["interactive_restore_terminal_state"]=_restore_apply_terminal_evidence(record,receipt,restore_target,previous_hash)
        evidence["control_acl_after_restore_attempt"]=_fixture_service_control_acl(root,service_sid)
    restored=restore_target/"AWQM-data"
    record_value=json.loads(record.read_text("utf-8"))
    journal=read_restore_pointer_receipt(root)
    require(record_value["revision"]==2 and record_value["binding"]==previous["binding"]
            and Path(record_value["collection"])==restored and Path(record_value["backup"])==selected_backup
            and journal["version"]==4 and journal["phase"]=="closed"
            and tuple((name,tuple(fid),size,mtime) for name,fid,size,mtime in journal["fixed_private"])==fixed_before
            and not ControlLedger(root).verify_continuity()["restore_pending"],
            "Fixed Service restore pointer/metadata proof or durable fence mismatch")
    require(private()==fixed_before and observed(data)==original and point_bytes(point)==point_before
            and point_bytes(older)==old_backup and all(not (restored/p.name).exists() for p in (roles,key))
            and not (restored/"association.db").exists(),
            "Fixed private/source original changed or copied to restored destination")
    require(_fixture_core_authority(restored/"core.db")==old_core_authority and
            _fixture_core_authority(data/"core.db")==current_core_authority,
            "Fixed restore protected authority or completed history differed")
    evidence["restored_exact_authority_and_older_completed_receipts"]=True
    require(digest(restored/"core.db")==digest(point/"core.db") and
            digest(restored/"hourly-rf-v2.db")==digest(point/"hourly-rf-v2.db") and
            digest(restored/ARCHIVE_NAME)==digest(point/ARCHIVE_NAME)
            and digest(restored/manager.db_path.name)==current_authority,"Fixed restored observation/authority mismatch")
    for path in (record,receipt,restored,*restored.rglob("*")):check_acl(path,service_sid)
    evidence.update(fixed_private_exact_metadata_retained=True,no_private_copy=True,exact_restored_observation=True,
                    current_authority_preserved=True,durable_receipt_v4=True)
    # Current fixed data remains the retained original. Verify the resumed
    # exact selected root using another actual scheduled backup.
    schedule.configure(schedule.read(),BackupSchedule(),authorized=lambda:scm_info()[1]==1)
    now=int(time.time())
    if schedule.read().approval_floor is not None and now<=schedule.read().approval_floor:
        wait_for("fresh fixed fixture schedule approval",lambda:int(time.time())>schedule.read().approval_floor,10)
        now=int(time.time())
    policy=BackupSchedule(enabled=True,hours=1,anchor_minutes=((now+9*3600)//60+1)%1440,enabled_at=now)
    _,next_slot=schedule_window(policy,now)
    require(next_slot is not None and now<next_slot<=now+60,"Fresh fixed-source slot invalid")
    schedule.configure(schedule.read(),policy,authorized=lambda:scm_info()[1]==1)
    subprocess.run(["icacls",str(root/"config/backup-schedule.json"),"/setowner","*S-1-5-32-544"],
                   check=True,capture_output=True)
    wait_for("fresh fixed restore backup due",lambda:int(time.time())>=next_slot,65)
    manager_run("enable-manual");start("fixed-origin restored Service running")
    wait_for("fixed-origin post-restore scheduled point",lambda:len(tuple(selected_backup.glob("scheduled-*")))==2,180)
    stop();manager_run("disable-startup")
    newer,=[p for p in selected_backup.glob("scheduled-*") if p!=point]
    require(verify(newer)["service_binding"]==manifest["service_binding"],"Fixed restore runtime owner changed")
    with closing(sqlite3.connect((newer/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        require(db.execute("SELECT max(observed_at) FROM latest WHERE radio_id='fixture-fixed:0'").fetchone()==(stamp,),
                "Actual restarted Service did not read restored fixed-origin point")
    # A running Service may legitimately update fixed role metadata. Both
    # original private object identities must remain in place and protected.
    require([(f[0],f[1]) for f in private()]==[(f[0],f[1]) for f in fixed_before]
            and observed(data)==original and point_bytes(point)==point_before
            and point_bytes(older)==old_backup,"Runtime displaced fixed original or private objects")
    refused=subprocess.run([str(installed/"AWQM.exe"),"--manager","storage-review","--kind","restore-rollback"],
                           capture_output=True,stdin=subprocess.DEVNULL,timeout=150)
    require(refused.returncode!=0,"Unqualified fixed-original reactivation was not refused")
    evidence.update(actual_restart_uses_restored_fixed_origin=True,fixed_original_reactivation_supported=False,
                    state="verified_bounded_fixed_source",operating_network=False)


def run(args, report):
    import win32net
    import win32service as scm
    from awqm.windows_update import require_admin
    require_hosted()
    require_admin()
    root = default_root()
    programs = Path(os.environ["ProgramFiles"])
    installed = programs / "AWQM"
    candidate = programs / "AWQM-Qualification-Manager"
    require(scm_info() is None and all(not p.exists() for p in (root, installed, candidate)),
            "Existing service or installation")
    require(digest(args.archive) == args.sha256, "Candidate archive digest mismatch")
    receipt = stage(args.archive, args.sha256, candidate)
    shutil.copytree(args.previous, installed)
    prior = (installed / "VERSION.txt").read_text(encoding="utf-8").strip()
    require(prior != receipt["version"], "A distinct upgrade baseline is required")
    report.update(previous_version=prior, candidate_version=receipt["version"],
                  candidate_zip_sha256=args.sha256, platform=platform.platform())

    account = "AwqmCi" + secrets.token_hex(4)
    password = secrets.token_urlsafe(24) + "aA1!"
    principal = os.environ["COMPUTERNAME"] + "\\" + account
    sid = provision_account(account, password)
    status_file = root / "logs/service-status.json"
    phases = report["verified"]

    def manager_command(root):
        legacy = root / "AWQM_Manager.exe"
        return [str(legacy)] if legacy.is_file() else [str(root / "AWQM.exe"), "--manager"]

    def manager_run(*argv, outside=False):
        subprocess.run([*manager_command(candidate if outside else installed), *argv], check=True, timeout=150)

    def verify_registered_image(binary, *, unified):
        from awqm.windows_security import account_sid
        handle = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
        try:
            service = scm.OpenService(handle, "AWQM", scm.SERVICE_QUERY_CONFIG)
            try:
                configuration = scm.QueryServiceConfig(service)
            finally:
                scm.CloseServiceHandle(service)
        finally:
            scm.CloseServiceHandle(handle)
        command = f'"{installed / binary}"' + (" --service" if unified else "")
        require(os.path.normcase(configuration[3]) == os.path.normcase(command),
                "SCM command does not match the installed package")
        require(account_sid(configuration[7]) == account_sid(principal), "SCM service account changed")

    def heartbeat(started_at):
        status = read_status(status_file)
        entries = (status.get("operations") or {}).get("controllers", [])
        return (status.get("state") == "running" and status.get("at", 0) >= started_at and len(entries) == 1 and
                entries[0]["controller"] == "fixture" and entries[0]["phase"] == "paused" and
                not entries[0]["inflight"] and scm_info()[1] == scm.SERVICE_RUNNING)

    def start(description):
        started_at = int(time.time())
        manager_run("start")
        wait_for(description, lambda: heartbeat(started_at))

    def stop():
        manager_run("stop")
        wait_for("clean SCM stop and heartbeat", lambda: scm_info()[1] == scm.SERVICE_STOPPED and
                 read_status(status_file)["state"] == "stopped")

    try:
        provision_fixture(root, principal, sid, password)
        report["phase"] = "baseline registration"
        interactive_install([*manager_command(installed), "install"], password)
        verify_registered_image("AWQM_Service.exe", unified=False)
        require(scm_info()[1] == scm.SERVICE_STOPPED, "Registration started the service")
        start("baseline running with collection paused")
        stop()
        phases.append("baseline_registered_started_stopped")
        manager_run("disable-startup")
        report["phase"] = "offline upgrade"
        bundle = ["--id", "fixture-upgrade"]
        archive = ["--archive", str(args.archive), "--sha256", args.sha256]
        try:
            manager_run("prepare-update", *bundle, *archive, outside=True)
        except subprocess.CalledProcessError:
            # Collect a traceback on a second synthetic snapshot; the frozen
            # manager's result remains the acceptance result for this trial.
            from types import SimpleNamespace
            import traceback
            from awqm.windows_update import manage_update
            probe = SimpleNamespace(action="prepare-update", id="diagnostic-snapshot",
                                    archive=args.archive, sha256=args.sha256,
                                    include_association_history=False)
            try:
                manage_update(load_config(root), probe)
            except Exception as exc:
                report["snapshot_diagnostic"] = {
                    "exception": type(exc).__name__, "winerror": getattr(exc, "winerror", None),
                    "api": getattr(exc, "funcname", None),
                    "stack": [Path(f.filename).name + "/" + f.name + "/" + str(f.lineno)
                              for f in traceback.extract_tb(exc.__traceback__)]}
            raise
        manager_run("verify-update", *bundle, outside=True)
        manager_run("switch-program", *bundle, *archive, outside=True)
        require((installed / "VERSION.txt").read_text(encoding="utf-8").strip() == receipt["version"],
                "Unexpected installed version")
        verify_registered_image("AWQM.exe", unified=True)
        phases.append("offline_upgrade")
        # Exercise the migrated registration before testing a fresh registration.
        manager_run("enable-manual")
        start("upgraded service running with its existing registration")
        stop()
        phases.append("upgraded_existing_service_started_stopped")
        # Exercise the candidate's own interactive installer and persisted SCM settings.
        manager_run("remove")
        wait_for("service removal", lambda: scm_info() is None)
        report["phase"] = "candidate registration"
        interactive_install([*manager_command(installed), "install"], password)
        verify_registered_image("AWQM.exe", unified=True)
        manager_run("enable-auto")
        start("candidate running with collection paused")
        report["phase"] = "cross-account collection ownership"
        report["cross_account_ownership"] = verify_coexistence(account,password,sid,stop)
        phases.extend(["candidate_registered_started_stopped","cross_account_collection_guard"])
        # One failed preflight exercises the real configured SCM restart action.
        report["phase"] = "failure recovery"
        field = root / "config/collection.json"
        original = field.read_bytes()
        try:
            # Edit the existing protected file in place to preserve its owner/ACL.
            field.write_bytes(b'{"version":1,"profile":"invalid-fixture"}')
            manager_run("start")
            wait_for("failed candidate preflight", lambda: scm_info()[1] == scm.SERVICE_STOPPED and
                     read_status(status_file).get("state") == "failed")
        finally:
            field.write_bytes(original)
        restored_at = int(time.time())
        report["observed_recovery_seconds"] = wait_for("SCM automatic recovery", lambda: heartbeat(restored_at), 105)
        stop()
        phases.append("automatic_failure_recovery")
        manager_run("disable-startup")
        report["phase"] = "native Service storage review"
        from awqm.service_storage_topology import (SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
                                                    SERVICE_STORAGE_ROLLBACK_ENABLED,SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
        qualified=SERVICE_STORAGE_SELECTION_ENABLED is True
        restore_qualified=SERVICE_STORAGE_RESTORE_ENABLED is True
        rollback_qualified=SERVICE_STORAGE_ROLLBACK_ENABLED is True
        fixed_qualified=SERVICE_STORAGE_FIXED_RESTORE_ENABLED is True
        require(not restore_qualified or qualified,"Restore cannot qualify without selection gate")
        require(not rollback_qualified or restore_qualified,"Rollback cannot qualify without restore gate")
        require(not fixed_qualified or restore_qualified and not rollback_qualified,
                "Fixed-source proof is a separate restore-only qualification")
        report["service_storage_restore_gate"]=restore_qualified
        report["service_storage_rollback_gate"]=rollback_qualified
        report["service_storage_fixed_restore_gate"]=fixed_qualified
        report["native_storage_review"] = verify_native_storage_review(root,installed,sid,qualified=qualified)
        report["service_storage_selection_gate"]=qualified
        phases.append("native_service_storage_read_only_review")
        report["phase"] = "post-start rollback"
        # The old service had no association ledger. Preserve the candidate's
        # new synthetic ledger and its DPAPI key together in the displaced tree.
        history = {name: digest(root / "data" / name)
                   for name in ("association.db", "observed-history.dpapi")}
        manager_run("rollback-data", *bundle, "--acknowledge-data-displacement",
                    "--include-association-history", outside=True)
        displaced = root / "backup/updates/fixture-upgrade.data-rollback/displaced/data"
        for name, before in history.items():
            require(not (root / "data" / name).exists() and digest(displaced / name) == before,
                    "Rollback did not preserve the candidate history and key separately")
        phases.append("displaced_history_and_key_verified")
        require((installed / "VERSION.txt").read_text(encoding="utf-8").strip() == prior,
                "Rollback did not restore the original version")
        verify_registered_image("AWQM_Service.exe", unified=False)
        manager_run("enable-manual")
        start("restored version running")
        stop()
        manager_run("remove")
        wait_for("final removal", lambda: scm_info() is None)
        phases.extend(["post_start_rollback", "restored_service_started_stopped_removed"])
        if qualified:
            # Start a second candidate lifecycle only after the prior version
            # has been restored, exercised and unregistered. Retain baseline
            # program and its existing fixed data; never reset a selected pointer.
            report["phase"]="qualified external Service storage selection"
            baseline_held=programs/"AWQM-Qualification-Baseline-Retained"
            require(scm_info() is None and not baseline_held.exists(),"Unexpected prior program state")
            installed.rename(baseline_held)
            stage(args.archive,args.sha256,installed)
            require((installed/"VERSION.txt").read_text("utf-8").strip()==receipt["version"],"Unexpected second candidate")
            interactive_install([*manager_command(installed),"install"],password)
            verify_registered_image("AWQM.exe",unified=True)
            manager_run("enable-manual")
            start("fresh qualification candidate running with collection paused")
            stop()
            manager_run("disable-startup")
            if fixed_qualified:
                report["native_storage_selection"]={"state":"fixed_backup_only_scope"}
                report["native_storage_restore"]={"state":"separate_fixed_source_trial_not_selected_both"}
                report["native_storage_fixed_restore"]={"state":"incomplete"}
                verify_native_fixed_service_restore(root,installed,candidate,sid,args,start,stop,manager_run,
                                                    report["native_storage_fixed_restore"])
                phases.append("native_service_fixed_collection_selected_backup_restore")
            else:
                report["native_storage_fixed_restore"]={"state":"not_qualified_gate_false"}
                report["native_storage_selection"]={"state":"incomplete"}
                report["native_storage_restore"]={"state":"incomplete" if restore_qualified else "not_qualified_gate_false"}
                verify_native_storage_selection(root,installed,candidate,sid,args,start,stop,manager_run,
                    report["native_storage_selection"],restore_qualified=restore_qualified,rollback_qualified=rollback_qualified,
                    restore_evidence=report["native_storage_restore"])
                if restore_qualified:
                    phases.append("native_service_point_restored_current_authority_originals_preserved")
                if rollback_qualified:
                    phases.append("native_service_original_reactivation_and_newer_operator_hold")
            manager_run("remove")
            wait_for("final selected Service removal",lambda:scm_info() is None)
            require(baseline_held.is_dir(),"Baseline executable custody lost")
            if not fixed_qualified:
                phases.append("native_service_storage_selected_restarted_and_originals_preserved")
        else:
            report["native_storage_selection"]={"state":"not_qualified_gate_false","production_selection_enabled":False}
            report["native_storage_restore"]={"state":"not_qualified_gate_false","production_restore_enabled":False}
            report["native_storage_fixed_restore"]={"state":"not_qualified_gate_false"}
    finally:
        # Fixture paths and partial services belong to the short-lived hosted VM.
        # Never remove or stop a service that wasn't successfully identified above.
        if scm_info() is None:
            win32net.NetUserDel(None, account)


def _runtime_control_probe_child(mode):
    """Actual HTTPS handler under dedicated nonadmin primary token.

    The only replaced component is the local synthetic web credential
    verifier. This does not exercise production WLC authentication or any
    external SSH/management connection.
    """
    import sys,ssl,socket,threading
    from contextlib import closing
    from datetime import datetime,timedelta,timezone
    from http.client import HTTPSConnection
    from ipaddress import IPv4Address,IPv4Network
    from urllib.parse import urlencode
    from types import SimpleNamespace
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization,hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from awqm.auth import Auth
    from awqm.audit import AuditLog
    from awqm.control_ledger import ControlLedger
    from awqm.diagnostic_web import RestrictedTLS,handler_for
    from awqm.service_storage_binding import runtime_service_storage_binding
    from awqm.storage_locations import _owner_state_directory
    from awqm.web_config import WebConfig,tls_context
    from awqm.windows_security import check_identity,check_acl
    import win32security as sec
    require_hosted()
    require(os.environ.get("AWQM_NATIVE_PROOF_VARIANT")=="runtime-control"
            and mode in {"unsafe","fresh","reopen"},"Exact runtime-control proof required")
    root=default_root();cfg=load_config(root)
    out=root/"logs/native-runtime-control-result.json"
    marker=root/"logs/native-runtime-control-bootstrap.json"
    def phase(name):
        marker.write_text(json.dumps({"stage":name}),encoding="utf-8")
    phase("child_entered")
    result={"mode":mode,"result":"incomplete","production_wlc_auth_exercised":False,
            "synthetic_https_auth":True,"operating_network":False}
    try:
        sid=check_identity(cfg.account)
        state,identity=_owner_state_directory(root)
        binding=runtime_service_storage_binding(state,identity)
        require(binding==("service",sid,identity),"Actual dedicated process identity not verified")
        result["exact_nonadmin_service_token"]=True
        phase("native_owner_verified")
        # Generate a temporary loopback-only cert under the synthetic private
        # log tree. Never output keys, cookies, passwords, or response bodies.
        certroot=root/"logs"/("native-https-"+secrets.token_hex(8))
        certroot.mkdir()
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"AWQM native fixture")])
        now=datetime.now(timezone.utc)
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=5))
              .not_valid_after(now+timedelta(hours=1)).add_extension(
                  x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]),False)
              .add_extension(x509.BasicConstraints(ca=True,path_length=0),True)
              .add_extension(x509.KeyUsage(digital_signature=True,content_commitment=False,key_encipherment=True,
                  data_encipherment=False,key_agreement=False,key_cert_sign=True,crl_sign=True,
                  encipher_only=False,decipher_only=False),True).sign(key,hashes.SHA256()))
        certfile=certroot/"cert.pem";keyfile=certroot/"key.pem"
        certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",0));port=probe.getsockname()[1]
        authority=f"127.0.0.1:{port}"
        roles={"fixture-web":"admin"};password=secrets.token_urlsafe(24)
        web=WebConfig("127.0.0.1",authority,port,(IPv4Network("127.0.0.0/8"),),
                      "fixture",certfile,keyfile,roles,int(now.timestamp())+1800)
        auth=Auth(roles,lambda user,pw:user=="fixture-web" and pw==password)
        # This route reads no observation store. Keep an exact synthetic view
        # path without opening any collection writer or network worker.
        view=SimpleNamespace(store=SimpleNamespace(root=root/"data"),clock=time.time)
        audit=AuditLog(root/"logs/native-https-audit.db")
        handler=handler_for(view,auth,audit,web,service_config=cfg,stop=threading.Event())
        phase("https_listener_constructing")
        server=RestrictedTLS(web,handler,tls_context(certfile,keyfile))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        phase("https_listener_started")
        try:
            ctx=ssl.create_default_context(cafile=str(certfile))
            def request(method,path,*,body=None,headers=None):
                with closing(HTTPSConnection("127.0.0.1",port,context=ctx,timeout=15)) as conn:
                    conn.request(method,path,body=body,headers=headers or {})
                    response=conn.getresponse();payload=response.read(1024*1024)
                    return response.status,dict(response.getheaders()),payload
            route="/api/v15/control/status"
            phase("unauthenticated_request")
            code,_,_=request("GET",route)
            require(code==401,"Unauthenticated control status not refused")
            result["unauthenticated_refused"]=True
            phase("synthetic_https_login")
            code,headers,_=request("POST","/auth/login",body=urlencode(
                {"username":"fixture-web","password":password}).encode(),headers={
                "Content-Type":"application/x-www-form-urlencoded","Origin":"https://"+authority})
            require(code==303 and "Set-Cookie" in headers,"Synthetic HTTPS fixture login failed")
            cookie=headers["Set-Cookie"].split(";",1)[0]
            require(cookie.startswith("__Host-awqm_session="),"Expected protected session cookie absent")
            result["actual_https_login"]=True
            phase("authenticated_control_status")
            code,_,payload=request("GET",route,headers={"Cookie":cookie})
            phase("authenticated_status_returned")
            result["status_code"]=code
            if mode=="unsafe":
                require(code in (400,403,503),"Untrusted existing control ACL was not refused")
                result["unsafe_acl_refused"]=True
            else:
                data=json.loads(payload)
                require(code==200 and data.get("ok") is True and data.get("continuity",{}).get("ok") is True
                        and data.get("active_lock") is None and data.get("blocking_actions")==[],
                        "Actual HTTPS control status did not initialize a clean ledger")
                result["actual_control_status_continuity"]=True
                # Inspect SQLite's actual inherited WAL/SHM ACL while an
                # empty transaction is held, then rollback without changing
                # an operational record or dispatching any command.
                phase("native_sidecar_acl_verification")
                ledger=ControlLedger(root,service_owner=binding)
                with ledger._mutex(),closing(ledger._connect()) as db:
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        db.execute("SELECT 1 FROM control_meta LIMIT 1").fetchone()
                        sidecars=[root/"control"/("control-ledger.db"+suffix) for suffix in ("-wal","-shm")]
                        require(all(path.is_file() for path in sidecars),"Actual SQLite sidecars unavailable")
                        for path in sidecars:
                            check_acl(path,sid)
                            desc=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,
                                sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION)
                            acl=desc.GetSecurityDescriptorDacl()
                            require(acl is not None and any(acl.GetAce(i)[0][1]&16 for i in range(acl.GetAceCount())),
                                    "SQLite sidecar did not inherit protected Service ACL")
                        result["actual_wal_shm_inherited_acl"]=True
                    finally:db.execute("ROLLBACK")
        finally:
            phase("https_cleanup_started")
            server.shutdown();phase("https_shutdown_returned")
            thread.join(timeout=15);server.server_close()
            phase("https_cleanup_returned")
            require(not thread.is_alive(),"Synthetic HTTPS fixture did not stop")
            certfile.unlink();keyfile.unlink();certroot.rmdir()
        result["result"]="pass"
        phase("native_result_writing")
    except BaseException as exc:
        result["error_type"]=type(exc).__name__
        # Only static source positions, not the exception message or locals.
        import traceback
        allowed={"hosted_scm_validation.py","service_storage_security.py","control_ledger.py","diagnostic_web.py",
                 "v15_api.py","windows_security.py","service_storage_binding.py"}
        result["source_frames"]=[f"{Path(frame.filename).name}:{frame.name}:{frame.lineno}"
            for frame in traceback.extract_tb(exc.__traceback__)[-5:]
            if Path(frame.filename).name in allowed and frame.name.isidentifier()]
    write_json(out,result)
    return 0 if result["result"]=="pass" else 3


def _native_create_with_service_token(token,application,command,environment,cwd):
    """Equivalent primary-token launch when runner lacks AssignPrimaryToken.

    No new user credentials, elevation, thread impersonation, or fallback
    to the caller's identity. Use the exact already-authenticated token.
    """
    import ctypes
    from ctypes import wintypes as w
    class StartupInfo(ctypes.Structure):
        _fields_=[("cb",w.DWORD),("lpReserved",w.LPWSTR),("lpDesktop",w.LPWSTR),("lpTitle",w.LPWSTR),
                  ("dwX",w.DWORD),("dwY",w.DWORD),("dwXSize",w.DWORD),("dwYSize",w.DWORD),
                  ("dwXCountChars",w.DWORD),("dwYCountChars",w.DWORD),("dwFillAttribute",w.DWORD),
                  ("dwFlags",w.DWORD),("wShowWindow",w.WORD),("cbReserved2",w.WORD),
                  ("lpReserved2",ctypes.c_void_p),("hStdInput",w.HANDLE),("hStdOutput",w.HANDLE),("hStdError",w.HANDLE)]
    class ProcessInfo(ctypes.Structure):
        _fields_=[("hProcess",w.HANDLE),("hThread",w.HANDLE),("dwProcessId",w.DWORD),("dwThreadId",w.DWORD)]
    env=ctypes.create_unicode_buffer("\0".join(f"{key}={value}" for key,value in
        sorted(environment.items(),key=lambda row:row[0].casefold()))+"\0\0")
    command_buffer=ctypes.create_unicode_buffer(command)
    si=StartupInfo();si.cb=ctypes.sizeof(si);pi=ProcessInfo()
    adv=ctypes.WinDLL("advapi32",use_last_error=True)
    create=adv.CreateProcessWithTokenW
    create.argtypes=[w.HANDLE,w.DWORD,w.LPCWSTR,w.LPWSTR,w.DWORD,ctypes.c_void_p,w.LPCWSTR,
                     ctypes.POINTER(StartupInfo),ctypes.POINTER(ProcessInfo)]
    create.restype=w.BOOL
    # CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, no LOGON_WITH_PROFILE.
    if not create(int(token),0,application,command_buffer,0x08000400,ctypes.cast(env,ctypes.c_void_p),cwd,
                  ctypes.byref(si),ctypes.byref(pi)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];kernel.WaitForSingleObject.restype=w.DWORD
    kernel.GetExitCodeProcess.argtypes=[w.HANDLE,ctypes.POINTER(w.DWORD)];kernel.GetExitCodeProcess.restype=w.BOOL
    kernel.TerminateProcess.argtypes=[w.HANDLE,w.UINT];kernel.TerminateProcess.restype=w.BOOL
    kernel.CloseHandle.argtypes=[w.HANDLE];kernel.CloseHandle.restype=w.BOOL
    try:
        wait=kernel.WaitForSingleObject(pi.hProcess,120000)
        evidence={"launch_method":"CreateProcessWithTokenW","wait_result":wait,"timed_out":wait==258}
        if wait!=0:
            evidence["termination_requested"]=bool(kernel.TerminateProcess(pi.hProcess,4))
            evidence["termination_verified"]=kernel.WaitForSingleObject(pi.hProcess,5000)==0
        result=w.DWORD()
        if kernel.GetExitCodeProcess(pi.hProcess,ctypes.byref(result)):
            evidence["exit_code"]=result.value
        return evidence
    finally:
        kernel.CloseHandle(pi.hThread);kernel.CloseHandle(pi.hProcess)


def _native_runtime_control_child_process(root,probe_root,account,password,mode):
    """Launch exact Service-logon primary token; never impersonate only a thread."""
    import sys,win32api,win32con,win32event,win32process,win32profile
    import win32security as sec
    require_hosted()
    require(scm_info()[1]==1,"Native runtime child requires stopped frozen Service")
    application=probe_root/"AWQMNativeControlProbe.exe"
    require(application.is_file(),"Native frozen runtime-control probe executable missing")
    env=subprocess.list2cmdline([str(application),mode])
    token=sec.LogonUser(account,".",password,win32con.LOGON32_LOGON_SERVICE,win32con.LOGON32_PROVIDER_DEFAULT)
    privileges=sec.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_ADJUST_PRIVILEGES|win32con.TOKEN_QUERY)
    old=sec.AdjustTokenPrivileges(privileges,False,[(sec.LookupPrivilegeValue(None,name),win32con.SE_PRIVILEGE_ENABLED)
        for name in ("SeAssignPrimaryTokenPrivilege","SeIncreaseQuotaPrivilege")])
    try:
        child_env=win32profile.CreateEnvironmentBlock(token,False)
        for name in ("GITHUB_ACTIONS","RUNNER_ENVIRONMENT","GITHUB_JOB","GITHUB_REF_NAME",
                     "GITHUB_EVENT_NAME","GITHUB_REPOSITORY","AWQM_NATIVE_PROOF_VARIANT"):
            child_env[name]=os.environ[name]
        for key in tuple(child_env):
            if key.casefold() in {"programdata","pythonhome","pythonpath","temp","tmp"}:
                child_env.pop(key)
        child_env.update(ProgramData=str(root.parent),TEMP=str(root/"logs"),TMP=str(root/"logs"))
        try:
            process,thread,_,_=win32process.CreateProcessAsUser(token,str(application),env,None,None,
                False,win32con.CREATE_NO_WINDOW|win32con.CREATE_UNICODE_ENVIRONMENT,child_env,str(probe_root),win32process.STARTUPINFO())
        except Exception as exc:
            if getattr(exc,"winerror",None)!=1314:raise
            return _native_create_with_service_token(token,str(application),env,child_env,str(probe_root))
        try:
            wait=win32event.WaitForSingleObject(process,120000)
            evidence={"launch_method":"CreateProcessAsUser","wait_result":wait,"timed_out":wait==258}
            if wait!=win32event.WAIT_OBJECT_0:
                win32process.TerminateProcess(process,4)
                evidence["termination_requested"]=True
                evidence["termination_verified"]=win32event.WaitForSingleObject(process,5000)==win32event.WAIT_OBJECT_0
            evidence["exit_code"]=win32process.GetExitCodeProcess(process)
            return evidence
        finally:
            thread.Close();process.Close()
    finally:
        sec.AdjustTokenPrivileges(privileges,False,old);privileges.Close();token.Close()


def verify_native_runtime_control(root,account,password,service_sid,evidence):
    """Exact local HTTPS route under Service account; no product auth bypass."""
    import sys,sqlite3
    from contextlib import closing
    import win32security as sec
    from awqm.windows_security import check_acl
    require_hosted()
    require(scm_info()[1]==1,"Native control proof requires stopped SCM")
    control=root/"control";old=root/"logs/native-runtime-control-result.json"
    require(not control.exists() and not old.exists(),"Fresh isolated runtime-control fixture required")
    probe_root=Path(os.environ["ProgramFiles"])/"AWQM-Native-Control-Probe"
    require(not probe_root.exists(),"Existing runtime probe installation")
    probe_root.mkdir()
    # Create the disposable executable boundary before populating it. The
    # elevated runner is a trusted *probe code* owner; do not rewrite copied
    # interpreter ownership recursively. Service must have read/execute only.
    subprocess.run(["icacls",str(probe_root),"/inheritance:r","/grant:r","*S-1-5-18:(OI)(CI)F",
                    "*S-1-5-32-544:(OI)(CI)F","*"+service_sid+":(OI)(CI)RX"],check=True,capture_output=True)
    from awqm.windows_security import check_program_acl
    check_program_acl(probe_root)
    here=Path(__file__).resolve().parent.parent
    proof=here/"proof-dist/AWQMNativeControlProbe"
    require(proof.is_dir() and (proof/"AWQMNativeControlProbe.exe").is_file(),
            "Exact private frozen native control probe build unavailable")
    # Only the independent, proof-only frozen executable is copied; no
    # reliance on user site, copied interpreter DLL search or process cwd.
    shutil.copytree(proof,probe_root,dirs_exist_ok=True)
    from awqm.update_snapshot import _walk
    _,files,dirs=_walk(probe_root,check_program_acl)
    evidence["probe_program_private_acl_verified"]=True
    evidence["probe_program_entry_count"]=len(files)+len(dirs)+1
    def invoke(mode):
        bootstrap_result=root/"logs/native-runtime-control-bootstrap.json"
        require(not old.exists() and not bootstrap_result.exists(),"Stale native child proof result")
        from awqm.service_storage_security import open_service_stage_file
        with open_service_stage_file(bootstrap_result,service_sid) as marker:
            marker.write(b'{"stage":"not_started"}');marker.flush();os.fsync(marker.fileno())
        check_acl(bootstrap_result,service_sid)
        original_identity=(bootstrap_result.stat().st_dev,bootstrap_result.stat().st_ino)
        evidence[mode]={"result":"missing"}
        try:
            native=_native_runtime_control_child_process(root,probe_root,account,password,mode)
        except BaseException as exc:
            native={"launch_error_type":type(exc).__name__}
            if type(getattr(exc,"winerror",None)) is int:native["launch_winerror"]=exc.winerror
        evidence[mode]["native_process"]=native
        require(bootstrap_result.is_file() and
                (bootstrap_result.stat().st_dev,bootstrap_result.stat().st_ino)==original_identity,
                "Runtime bootstrap evidence changed identity")
        try:status=json.loads(bootstrap_result.read_text("utf-8"))
        except (OSError,ValueError):status={"stage":"marker_unreadable_after_process"}
        check_acl(bootstrap_result,service_sid);bootstrap_result.unlink()
        if old.is_file():
            data=json.loads(old.read_text("utf-8"))
            check_acl(old,service_sid);old.unlink()
            evidence[mode].update(data)
        evidence[mode]["native_process"]=native
        evidence[mode]["bootstrap"]=status
        require(native.get("exit_code")==0 and native.get("timed_out") is False
                and native.get("wait_result")==0 and evidence[mode].get("result")=="pass",
                "Native runtime-control child did not pass")
    def descriptor(path):
        flags=sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION
        sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,flags)
        return sec.ConvertSecurityDescriptorToStringSecurityDescriptor(sd,sec.SDDL_REVISION_1,flags)
    # Explicitly manufactured unsafe fixture only; preserve exact ACL and
    # marker across refusal, then remove only these test-created members.
    control.mkdir();marker=control/"synthetic-unsafe-marker";marker.write_bytes(b"fixture-preserve")
    subprocess.run(["icacls",str(control),"/grant:r","*S-1-5-11:(OI)(CI)RX"],check=True,capture_output=True)
    before=(descriptor(control),descriptor(marker),digest(marker))
    invoke("unsafe")
    require(tuple(control.iterdir())==(marker,) and
            (descriptor(control),descriptor(marker),digest(marker))==before,
            "Unsafe synthetic control scope was modified")
    evidence["unsafe_existing_acl_and_contents_unchanged"]=True
    marker.unlink();control.rmdir()
    invoke("fresh")
    dbpath=control/"control-ledger.db"
    for path in (control,dbpath):check_acl(path,service_sid)
    require(control.is_dir() and dbpath.is_file(),"Native ledger missing")
    for path in (control,dbpath):
        flags=sec.OWNER_SECURITY_INFORMATION|sec.DACL_SECURITY_INFORMATION
        sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,flags)
        require(sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())==service_sid
                and sd.GetSecurityDescriptorControl()[0]&sec.SE_DACL_PROTECTED,
                "Runtime Service did not create explicit owner-bound protected directory/file")
    evidence["explicit_nonadmin_owner_and_protected_acl"]=True
    def installation():
        with closing(sqlite3.connect(dbpath.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            return tuple(db.execute("SELECT key,value FROM control_meta ORDER BY key")),db.execute("SELECT COUNT(*) FROM control_actions").fetchone()
    before=installation()
    invoke("reopen")
    require(installation()==before,"Reopened actual Service ledger changed installation authority or action count")
    evidence["reopened_exact_installation_authority"]=True
    evidence.update(actual_native_nonadmin_token=True,actual_https_handler=True,production_wlc_auth_exercised=False,
                    operating_network=False,state="verified")


def run_native_only(args,report):
    """Independent actual SCM proof on a fresh disposable hosted VM.

    This intentionally avoids the older-version build/upgrade and normal
    candidate browser/full jobs. It qualifies one gated Service topology;
    its local frozen package is never a release or an upload artifact.
    """
    require_hosted()
    require(os.environ.get("GITHUB_JOB")=="service-native-proof","Native-only harness requires its isolated job")
    from awqm.service_storage_topology import (SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
        SERVICE_STORAGE_ROLLBACK_ENABLED,SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
    from awqm.windows_update import require_admin
    from awqm.windows_security import account_sid,check_acl
    import win32net
    import win32service as scm
    require_admin()
    variant=os.environ["AWQM_NATIVE_PROOF_VARIANT"]
    gates=(SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
           SERVICE_STORAGE_ROLLBACK_ENABLED,SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
    require(gates==NATIVE_PROOF_VARIANTS[variant] and all(type(v) is bool for v in gates),
            "Verifier source has unexpected qualification-only flags")
    require(os.environ.get("AWQM_VERIFIER_PRODUCT_TREE")=="6d4f8084b77fefabe7b7e544a466aea479c129c3",
            "Exact product tree provenance required")
    root=default_root()
    programs=Path(os.environ["ProgramFiles"])
    installed=programs/"AWQM"
    candidate=programs/"AWQM-Qualification-Manager"
    require(scm_info() is None and all(not p.exists() for p in (root,installed,candidate)),
            "Existing Service, data or program on native-only runner")
    require(digest(args.archive)==args.sha256,"Native-only frozen package digest mismatch")
    built=stage(args.archive,args.sha256,installed)
    outside=stage(args.archive,args.sha256,candidate)
    require(built["version"]==outside["version"],"Verifier package versions differ")
    report.update(proof_only=True,native_only_variant=variant,product_tree=os.environ["AWQM_VERIFIER_PRODUCT_TREE"],
                  candidate_version=built["version"],candidate_zip_sha256=args.sha256,
                  platform=platform.platform(),artifact_policy="JSON evidence only; no release package",
                  service_storage_selection_gate=gates[0],service_storage_restore_gate=gates[1],
                  service_storage_rollback_gate=gates[2],service_storage_fixed_restore_gate=gates[3])
    account="AwqmCi"+secrets.token_hex(4)
    password=secrets.token_urlsafe(24)+"aA1!"
    # Construct exact local principal without a shell or credential argument.
    principal=os.environ["COMPUTERNAME"]+chr(92)+account
    sid=provision_account(account,password)
    status_file=root/"logs/service-status.json"
    def manager_run(*argv):
        subprocess.run([str(installed/"AWQM.exe"),"--manager",*argv],check=True,timeout=150)
    def heartbeat(started_at):
        status=read_status(status_file)
        entries=(status.get("operations") or {}).get("controllers",[])
        return (status.get("state")=="running" and status.get("at",0)>=started_at and len(entries)==1
                and entries[0]["controller"]=="fixture" and entries[0]["phase"]=="paused"
                and not entries[0]["inflight"] and scm_info()[1]==scm.SERVICE_RUNNING)
    def start(description):
        started=int(time.time())
        manager_run("start")
        wait_for(description,lambda:heartbeat(started))
    def stop():
        manager_run("stop")
        wait_for("clean native-only SCM stop",lambda:scm_info()[1]==scm.SERVICE_STOPPED
                and read_status(status_file)["state"]=="stopped")
    try:
        provision_fixture(root,principal,sid,password)
        # Standalone fixture has no prior update bundle. Preserve a protected
        # synthetic fixed archive marker; all legacy commands must refuse
        # by selected-topology guard before looking for any bundle.
        updates=root/"backup/updates"
        updates.mkdir()
        (updates/"native-proof-fixed-marker.txt").write_text("synthetic fixed archive",encoding="utf-8")
        subprocess.run(["icacls",str(updates),"/setowner","*S-1-5-32-544","/T"],
                       check=True,capture_output=True)
        check_acl(updates,sid)
        report["phase"]="native-only dedicated Service registration"
        interactive_install([str(installed/"AWQM.exe"),"--manager","install"],password)
        handle=scm.OpenSCManager(None,None,scm.SC_MANAGER_CONNECT)
        try:
            service=scm.OpenService(handle,"AWQM",scm.SERVICE_QUERY_CONFIG)
            try:configuration=scm.QueryServiceConfig(service)
            finally:scm.CloseServiceHandle(service)
        finally:scm.CloseServiceHandle(handle)
        require(account_sid(configuration[7])==sid and
                os.path.normcase(configuration[3])==os.path.normcase(f'"{installed/"AWQM.exe"}" --service'),
                "Native-only SCM registration did not use exact dedicated principal and frozen image")
        require(scm_info()[1]==scm.SERVICE_STOPPED,"Registration unexpectedly started native-only Service")
        manager_run("enable-manual")
        start("native-only Service running with all collection paused")
        stop()
        manager_run("disable-startup")
        report["verified"].append("native_only_dedicated_frozen_scm_registered_paused_stopped")
        report["control_acl_after_first_service_start"]=_fixture_service_control_acl(root,sid)
        report["phase"]="native-only protected read-only location review"
        report["native_storage_review"]=verify_native_storage_review(root,installed,sid,qualified=True)
        if variant=="runtime-control":
            report["phase"]="native-only dedicated account HTTPS runtime control proof"
            report["runtime_control"]={"state":"incomplete"}
            verify_native_runtime_control(root,account,password,sid,report["runtime_control"])
            report["verified"].append("native_nonadmin_https_runtime_control_scope_and_reopen")
        elif variant=="fixed-collection":
            report["phase"]="native-only fixed collection / selected backup restoration"
            report["native_storage_selection"]={"state":"fixed_backup_only_scope"}
            report["native_storage_restore"]={"state":"separate_fixed_source_trial_not_selected_both"}
            report["native_storage_fixed_restore"]={"state":"incomplete"}
            verify_native_fixed_service_restore(root,installed,candidate,sid,args,start,stop,manager_run,
                                                report["native_storage_fixed_restore"])
            report["verified"].append("native_fixed_collection_selected_backup_restore")
        else:
            report["phase"]="native-only selected-both point restoration"
            report["native_storage_selection"]={"state":"incomplete"}
            report["native_storage_restore"]={"state":"incomplete"}
            report["native_storage_fixed_restore"]={"state":"not_qualified_by_this_variant"}
            verify_native_storage_selection(root,installed,candidate,sid,args,start,stop,manager_run,
                report["native_storage_selection"],restore_qualified=True,
                rollback_qualified=variant=="original-rollback",restore_evidence=report["native_storage_restore"])
            report["verified"].append("native_selected_both_point_restore_exact_authority")
            if variant=="original-rollback":
                report["verified"].append("native_external_original_reactivation_operator_hold")
        manager_run("remove")
        wait_for("native-only final Service removal",lambda:scm_info() is None)
        report["verified"].append("native_only_service_removed_originals_retained")
    finally:
        if scm_info() is None:
            win32net.NetUserDel(None,account)


def main():
    import sys
    if len(sys.argv)==3 and sys.argv[1]=="--runtime-control-child":
        raise SystemExit(_runtime_control_probe_child(sys.argv[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--native-only",action="store_true")
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.native_only==(args.previous is not None):
        parser.error("select exactly one of --native-only or --previous")
    report = {"result": "incomplete", "phase": "preflight", "verified": [],
              "build_sha": os.environ.get("AWQM_BUILD_SHA"), "build_run": os.environ.get("AWQM_BUILD_RUN"),
              "harness_sha": os.environ.get("GITHUB_SHA"),
              "host_reboot": False, "interactive_logoff": False, "field_equipment": False, "scope": "disposable Windows Server SCM"}
    try:
        (run_native_only if args.native_only else run)(args, report)
    except BaseException:
        write_json(args.output, report)
        print(json.dumps(report), flush=True)
        raise
    report.update(result="pass", phase="complete")
    write_json(args.output, report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
