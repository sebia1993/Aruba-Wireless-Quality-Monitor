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


def verify_native_storage_review(root, installed, service_sid):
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
                    and receipt["can_apply"] is False,"Unexpected native Service review receipt")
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
        report["native_storage_review"] = verify_native_storage_review(root,installed,sid)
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
