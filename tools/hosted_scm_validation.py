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


def require_hosted():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and
            os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
            os.environ.get("GITHUB_JOB") == "service-lifecycle",
            "A disposable GitHub-hosted service-lifecycle job is required")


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
                    and receipt["can_apply"] is qualified,"Unexpected native Service review receipt")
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


def interactive_storage_selection(argv, *, approve, phrase="서비스 저장 위치 전환", timeout=180):
    """Real console approval of the frozen manager, not a command-line bypass."""
    from winpty import PtyProcess
    proc=PtyProcess.spawn(argv)
    deadline=time.monotonic()+timeout
    try:
        output=""
        while phrase not in output:
            remaining=deadline-time.monotonic()
            require(remaining>0,"Storage confirmation prompt unavailable")
            proc.fileobj.settimeout(remaining)
            try:
                output=(output+proc.read())[-4096:]
            except (TimeoutError,EOFError) as exc:
                raise RuntimeError("Storage confirmation prompt unavailable: "+type(exc).__name__) from None
        proc.write((phrase if approve else "cancel synthetic storage trial")+"\r")
        wait_for("storage manager confirmation to exit",lambda:not proc.isalive(),deadline-time.monotonic())
        require(proc.exitstatus==0,"Frozen interactive storage selection failed or cancellation was not clean")
    finally:
        proc.close(force=True)


def _fixture_due_policy(now):
    """Explicit fixture opt-in, newest due slot exactly at the minute boundary."""
    from awqm.backup_schedule import BackupSchedule,schedule_window
    local_minute=((now+9*3600)%86400)//60
    policy=BackupSchedule(enabled=True,hours=1,anchor_minutes=local_minute,enabled_at=now-120)
    due,_=schedule_window(policy,now)
    require(due is not None and due==now-now%60,"Synthetic Service backup did not have a due slot")
    return policy


def verify_native_storage_selection(root,installed,candidate,service_sid,args,start,stop,manager_run,evidence,
                                    *, restore_qualified=False, restore_evidence=None):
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
            fixed_point_receipt=point_before,selected_files=selected_files,snapshot_bytes=snapshot_bytes)



def verify_native_service_restore(root,installed,candidate,service_sid,args,start,stop,manager_run,evidence,
                                  *,selection,selected_data,selected_backup,point,point_manifest,
                                  stamp,radio,modern_sample,manager,new_target,fixed_data,fixed_data_receipt,fixed_point,
                                  fixed_point_receipt,selected_files,snapshot_bytes):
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
    kept=snapshot_bytes(selected_data)
    live_authority=digest(manager.db_path)
    require(selected_files(fixed_data)==fixed_data_receipt and snapshot_bytes(fixed_point)==fixed_point_receipt,
            "Fixture changed the retained original before restore")

    preview=subprocess.run(base,capture_output=True,stdin=subprocess.DEVNULL,timeout=150,text=True,
                           encoding="utf-8",errors="replace")
    require(preview.returncode==0,"Frozen Service restore point review unavailable")
    summary=json.loads(preview.stdout.strip())
    require(summary["status"]=="review_only" and summary["kind"]=="restore"
            and summary["can_apply"] is True and summary["original_retained"] is True
            and Path(summary["source"])==selected_data and Path(summary["destination_parent"])==target
            and summary["restore_at_utc"]==point_at-1 and summary["modern_rf_included"] is True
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

    interactive_storage_selection([*base,"--confirm"],approve=True,phrase="서비스 관측 복원",timeout=240)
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
    evidence.update(legacy_rollback_fail_closed=True,service_restore_original_rollback_supported=False,
                    state="verified_bounded_restore",operating_network=False)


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
        from awqm.service_storage_topology import SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED
        qualified=SERVICE_STORAGE_SELECTION_ENABLED is True
        restore_qualified=SERVICE_STORAGE_RESTORE_ENABLED is True
        require(not restore_qualified or qualified,"Restore cannot qualify without selection gate")
        report["service_storage_restore_gate"]=restore_qualified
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
            report["native_storage_selection"]={"state":"incomplete"}
            report["native_storage_restore"]={"state":"incomplete" if restore_qualified else "not_qualified_gate_false"}
            verify_native_storage_selection(root,installed,candidate,sid,args,start,stop,manager_run,
                report["native_storage_selection"],restore_qualified=restore_qualified,
                restore_evidence=report["native_storage_restore"])
            if restore_qualified:
                phases.append("native_service_point_restored_current_authority_originals_preserved")
            manager_run("remove")
            wait_for("final selected Service removal",lambda:scm_info() is None)
            require(baseline_held.is_dir(),"Baseline executable custody lost")
            phases.append("native_service_storage_selected_restarted_and_originals_preserved")
        else:
            report["native_storage_selection"]={"state":"not_qualified_gate_false","production_selection_enabled":False}
            report["native_storage_restore"]={"state":"not_qualified_gate_false","production_restore_enabled":False}
    finally:
        # Fixture paths and partial services belong to the short-lived hosted VM.
        # Never remove or stop a service that wasn't successfully identified above.
        if scm_info() is None:
            win32net.NetUserDel(None, account)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {"result": "incomplete", "phase": "preflight", "verified": [],
              "build_sha": os.environ.get("AWQM_BUILD_SHA"), "build_run": os.environ.get("AWQM_BUILD_RUN"),
              "harness_sha": os.environ.get("GITHUB_SHA"),
              "host_reboot": False, "interactive_logoff": False, "field_equipment": False, "scope": "disposable Windows Server SCM"}
    try:
        run(args, report)
    except BaseException:
        write_json(args.output, report)
        print(json.dumps(report), flush=True)
        raise
    report.update(result="pass", phase="complete")
    write_json(args.output, report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
