"""Hosted-only proof of actual SCM registration seal and NTFS custody.

Creates a randomly named, disabled fixture Service and temporary protected
files. It never starts that Service, never accesses AWQM's real installation,
and never connects to equipment. No reset/deletion transaction is exposed.
"""
from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
import time

from awqm.data_reset import Mode, StalePlan, _preview_inventory, _identity
from awqm.service_config import load_config
from awqm import service_reset_admission as admission
from awqm import service_reset_custody as custody
from awqm import service_reset_seal as seal
from awqm import service_reset_transaction as transaction
from awqm.windows_security import _hold_approved_reset_root, current_sid
from tools.hosted_scm_validation import provision_account, require, require_hosted


def checked_acl(args):
    result=subprocess.run(["icacls",*args],capture_output=True)
    require(result.returncode==0,"synthetic Service ACL setup failed")


def main():
    require_hosted()
    require(os.name=="nt","Windows hosted fixture required")
    import win32net
    import win32service as scm
    from awqm.winservice import unified_command
    # Unique fixture identity and SCM registration; never collide with AWQM.
    suffix=secrets.token_hex(8)
    name="AWQMResetProof"+suffix
    user="AwqmR"+suffix[:11]
    password="Aa9!"+secrets.token_urlsafe(28)
    with ExitStack() as stack:
        base=Path(stack.enter_context(TemporaryDirectory(prefix="AWQMResetProof-"+suffix+"-"))).resolve()
        root=base/"AWQM"
        root.mkdir()
        sid=provision_account(user,password)
        stack.callback(win32net.NetUserDel,None,user)
        checked_acl([str(root),"/inheritance:r","/grant:r","*S-1-5-18:(OI)(CI)F",
                     "*S-1-5-32-544:(OI)(CI)F","*"+sid+":(OI)(CI)M"])
        for part in ("config","secrets","data","backup","logs"):
            (root/part).mkdir()
        config={"version":1,"mode":"diagnostic","windows_account":".\\"+user,
                "site":"synthetic","known_hosts":"secrets/known_hosts",
                "controllers":[{"id":"fixture","ip":"192.0.2.10","username":"fixture",
                                "credential":"secrets/fixture.dpapi"}]}
        (root/"config/service.json").write_text(json.dumps(config),encoding="utf-8")
        (root/"secrets/known_hosts").write_bytes(b"synthetic lookup only")
        (root/"secrets/fixture.dpapi").write_bytes(b"synthetic envelope not a real credential")
        (root/"data/association.db").write_bytes(b"synthetic observation")
        checked_acl([str(root),"/setowner","*S-1-5-32-544","/T"])
        installed=base/"NotInstalled"
        manager=scm.OpenSCManager(None,None,scm.SC_MANAGER_CREATE_SERVICE|scm.SC_MANAGER_CONNECT)
        stack.callback(scm.CloseServiceHandle,manager)
        # The binary does not exist: qualification creates registration only.
        handle=scm.CreateService(manager,name,name,scm.SERVICE_ALL_ACCESS,
                scm.SERVICE_WIN32_OWN_PROCESS,scm.SERVICE_DISABLED,scm.SERVICE_ERROR_NORMAL,
                unified_command(installed),None,0,None,config["windows_account"],password)
        del password
        removed=False
        def remove_created():
            nonlocal removed
            if removed:
                return
            try:
                scm.DeleteService(handle)
            finally:
                scm.CloseServiceHandle(handle)
                removed=True
        stack.callback(remove_created)
        registered=seal.read_registration(name,installed,sid,expected_state="stopped")
        require(registered.state=="stopped","fixture Service was not stopped")
        cfg=load_config(root)
        with _hold_approved_reset_root(root) as (_,opened):
            root_id=opened.identity
        plan=_preview_inventory(root,"service",Mode.FULL,admission._service_inventory(cfg))
        review=admission.ServiceScopeReview(admission.Operation.RESET,plan,current_sid(),sid,
                                            root_id,admission._config_binding(root))
        native=custody._capture_native(review,authorized=lambda:True)
        require(native.public()["verified_file_count"]==4,"native fixture custody coverage changed")
        proof=seal.make_service_seal(native,registered,intent_id=secrets.token_hex(16))
        seal_identity=seal._write_native_seal(root,proof,authorized=lambda:True)
        def read_seal():
            return seal._read_native_seal(root,expected_id=proof.intent_id,expected_root=root_id,
                                         expected_admin=review.administrator_sid,expected_seal_identity=seal_identity,
                                         registration_name=name)
        require(read_seal()==proof,"native Service seal readback differs")
        # Exact CREATE_NEW cannot overwrite an already sealed receipt.
        try:
            seal._write_native_seal(root,proof,authorized=lambda:True)
        except Exception:
            pass
        else:
            raise RuntimeError("native Service seal unexpectedly overwritten")
        # Model configuration removal only inside this temporary fixture.
        (root/"config/service.json").rename(root/"config/synthetic-former-config")
        require(seal.verify_service_registration(read_seal(),installed,
                current_admin=review.administrator_sid),"config-independent SCM proof failed")
        # Change only this fixture's startup mode (never start it).
        no=scm.SERVICE_NO_CHANGE
        scm.ChangeServiceConfig(handle,no,scm.SERVICE_DEMAND_START,no,None,None,0,None,None,None,None)
        try:
            seal.verify_service_registration(read_seal(),installed,current_admin=review.administrator_sid)
        except StalePlan:
            pass
        else:
            raise RuntimeError("changed Service startup mode reused seal")
        scm.ChangeServiceConfig(handle,no,scm.SERVICE_DISABLED,no,None,None,0,None,None,None,None)
        require(seal.verify_service_registration(read_seal(),installed,
                current_admin=review.administrator_sid),"restored fixture proof failed")
        require(scm.QueryServiceStatus(handle)[1]==scm.SERVICE_STOPPED,"fixture Service unexpectedly started")
        # Only the unique fixture may be removed here. Prove the distinct
        # administrator-uninstall admission requires confirmed missing SCM.
        remove_created()
        deadline=time.monotonic()+20
        while True:
            try:
                missing=seal.read_registration(name,installed,sid,expected_state="missing")
                break
            except StalePlan:
                if time.monotonic()>=deadline:
                    raise RuntimeError("fixture SCM removal not confirmed") from None
                time.sleep(.2)
        try:
            seal.verify_service_registration(read_seal(),installed,current_admin=review.administrator_sid)
        except StalePlan:
            pass
        else:
            raise RuntimeError("removed registration reused stopped-Service seal")
        # Restore only the synthetic configuration before reviewing the
        # separate uninstall scope; original registration never returns.
        (root/"config/synthetic-former-config").rename(root/"config/service.json")
        cfg=load_config(root)
        uninstall_review=replace(review,operation=admission.Operation.UNINSTALL,
            plan=_preview_inventory(root,"service",Mode.FULL,admission._service_inventory(cfg)))
        uninstall_custody=custody._capture_native(uninstall_review,authorized=lambda:True)
        uninstall_proof=seal.make_service_seal(uninstall_custody,missing,intent_id=secrets.token_hex(16))
        require(seal.verify_service_registration(uninstall_proof,installed,
                current_admin=review.administrator_sid),"missing SCM uninstall proof failed")
        # Exercise real native transaction PREPARATION only, with exact
        # one-use consent and existing runtime/machine/control guards.
        # This registration is confirmed missing and the root is disposable.
        from awqm.collection_owner import collection_lease
        from awqm.control_ledger import settings_restore_guard
        from awqm.service_runtime import exclusive
        from awqm.data_reset_fence import require_startup_clear, RecoveryRequired
        intent_id=secrets.token_hex(16)
        def current_proof():
            refreshed=load_config(root)
            observed=custody._capture_native(uninstall_review,authorized=lambda:True)
            registration=seal.read_registration(name,installed,sid,expected_state="missing")
            return transaction.build_transaction_proof(observed,registration,
                stat_root=_identity(root)[:2],service_refs=transaction._configured_refs(refreshed),
                intent_id=intent_id)
        with exclusive(root),collection_lease(),settings_restore_guard(root,strict_global=True):
            with _hold_approved_reset_root(root,inserting_child=True) as (_,held):
                require(held.identity==root_id,"transaction fixture root changed")
                owner=current_sid()
                def admitted():
                    return current_sid()==owner and held.identity==root_id
                exact=current_proof()
                approval=transaction.ServiceTransactionConsent()
                token=approval.issue(exact,admin=owner,operation=admission.Operation.UNINSTALL,
                    mode=Mode.FULL,confirmed=True,backup=False)
                prepared=transaction._persist_native_preparation(exact,installed=installed,
                    consent=approval,token=token,authorized=admitted,live_proof=current_proof)
                require(prepared.public()["can_execute"] is False,"preparation exposed execution")
                try:
                    require_startup_clear(root)
                except RecoveryRequired:
                    pass
                else:
                    raise RuntimeError("Service marker did not fence startup")
                # Move only the disposable fixture config to demonstrate
                # independent protected recovery receipt loading.
                (root/"config/service.json").rename(root/"config/synthetic-former-config")
                recovered=transaction._read_native_preparation(root,installed,operation_id=intent_id,
                    root_identity=root_id,owner=owner,registration_name=name,authorized=admitted)
                require(recovered==prepared,"native Service transaction recovery proof differs")
        print(json.dumps({"result":"pass","native_receipt_readback":True,"native_files":4,
              "config_independent_registration":True,"startup_change_rejected":True,
              "removed_registration_rejected_for_reset":True,"missing_scm_uninstall_proof":True,
              "native_marker_transaction_prepared":True,"config_independent_transaction_recovery":True,
              "service_started":False,"destructive_reset_executed":False}),flush=True)


if __name__=="__main__":
    main()
