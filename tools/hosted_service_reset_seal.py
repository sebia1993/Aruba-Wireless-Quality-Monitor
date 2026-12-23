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
import sqlite3
from tempfile import TemporaryDirectory
import time

from awqm.data_reset import Mode, StalePlan, _preview_inventory, _identity
from awqm.service_config import load_config
from awqm import service_reset_admission as admission
from awqm import service_reset_custody as custody
from awqm import service_reset_seal as seal
from awqm import service_reset_transaction as transaction
from awqm import service_reset_transfer as transfer
from awqm import service_reset_cleanup as cleanup
from awqm.windows_security import _hold_approved_reset_root, current_sid
from tools.hosted_scm_validation import provision_account, require, require_hosted


def checked_acl(args):
    result=subprocess.run(["icacls",*args],capture_output=True)
    require(result.returncode==0,"synthetic Service ACL setup failed")


def set_fixture_acl(path,sid,*,container):
    """Replace the *synthetic* ACL exactly; do not inherit runner TEMP grants.

    icacls /grant:r replaces only the named principals' explicit grants. A
    TEMP-created directory can retain other explicit runner/owner ACEs after
    removing inherited entries. This fixture must contain only the intended
    service, Administrators and SYSTEM grants, never loosen production checks.
    """
    import win32security as security
    flags="OICI" if container else ""
    descriptor=security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:BAD:P(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)(A;{flags};0x1301bf;;;{sid})",
        security.SDDL_REVISION_1)
    info=security.OWNER_SECURITY_INFORMATION|security.DACL_SECURITY_INFORMATION
    security.SetNamedSecurityInfo(str(path),security.SE_FILE_OBJECT,
        info|security.PROTECTED_DACL_SECURITY_INFORMATION,
        descriptor.GetSecurityDescriptorOwner(),None,descriptor.GetSecurityDescriptorDacl(),None)
    observed=security.GetNamedSecurityInfo(str(path),security.SE_FILE_OBJECT,info)
    acl=observed.GetSecurityDescriptorDacl()
    expected={"S-1-5-18","S-1-5-32-544",sid}
    actual=[]
    if acl is not None:
        for i in range(acl.GetAceCount()):
            ace=acl.GetAce(i)
            if len(ace)!=3 or ace[0][0]!=0:
                raise RuntimeError("synthetic ACL contains unexpected ACE type")
            actual.append(security.ConvertSidToStringSid(ace[2]))
    if (security.ConvertSidToStringSid(observed.GetSecurityDescriptorOwner())!="S-1-5-32-544"
            or not observed.GetSecurityDescriptorControl()[0]&security.SE_DACL_PROTECTED
            or len(actual)!=3 or set(actual)!=expected):
        categories={"system":actual.count("S-1-5-18"),"administrators":actual.count("S-1-5-32-544"),
                    "fixture_service":actual.count(sid),"other":sum(v not in expected for v in actual)}
        raise RuntimeError("synthetic protected ACL mismatch: "+json.dumps(categories,sort_keys=True))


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
        set_fixture_acl(root,sid,container=True)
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
        from tools.hosted_service_inherited_acl import qualify_inherited_fixture
        qualify_inherited_fixture(sid,protect_fixture_root=set_fixture_acl,
            set_fixture_owner=lambda folder:checked_acl([str(folder),"/setowner","*S-1-5-32-544","/T"]))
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
        from awqm.collection_owner import collection_lease
        from awqm.control_ledger import settings_restore_guard
        from awqm.service_runtime import exclusive
        from awqm.data_reset_fence import require_startup_clear, RecoveryRequired
        def protect_files(folder,names):
            for relative in names:
                set_fixture_acl(folder/relative,sid,container=False)
        # Native external Service backup (separate synthetic fixture), never
        # arms a reset. Production root/SCM names cannot be used by this harness.
        from contextlib import contextmanager,closing
        from unittest.mock import patch
        from awqm import service_reset_backup_native as external
        from awqm.storage import AGG_SCHEMA
        from awqm.windows_reset_prepare import _private_security
        from awqm.collection_policy import CollectionPolicy
        import win32file
        backup_base=Path(stack.enter_context(TemporaryDirectory(prefix="AWQMResetProof-"+suffix+"-"))).resolve()
        backup_root=backup_base/"AWQM"; backup_root.mkdir()
        set_fixture_acl(backup_root,sid,container=True)
        for part in ("config","secrets","data","backup","logs"):
            (backup_root/part).mkdir()
        (backup_root/"config/service.json").write_text(json.dumps(config),encoding="utf-8")
        (backup_root/"config/collection-policy.json").write_text(json.dumps(CollectionPolicy().to_dict()),encoding="utf-8")
        (backup_root/"secrets/known_hosts").write_bytes(b"SYNTHETIC-KNOWN-HOSTS-NOT-FOR-EXPORT")
        (backup_root/"secrets/fixture.dpapi").write_bytes(b"SYNTHETIC-DPAPI-NOT-FOR-EXPORT")
        aggregate=backup_root/"data/radio_5m_202612.db"
        with closing(sqlite3.connect(aggregate)) as db:
            db.execute(AGG_SCHEMA); db.commit()
        checked_acl([str(backup_root),"/setowner","*S-1-5-32-544","/T"])
        protect_files(backup_root,("config/service.json","config/collection-policy.json","secrets/known_hosts",
                                   "secrets/fixture.dpapi","data/radio_5m_202612.db"))
        backup_cfg=load_config(backup_root)
        with _hold_approved_reset_root(backup_root) as (_,held):
            backup_id=held.identity
        backup_review=admission.ServiceScopeReview(admission.Operation.RESET,
            _preview_inventory(backup_root,"service",Mode.FULL,admission._service_inventory(backup_cfg)),
            current_sid(),sid,backup_id,admission._config_binding(backup_root))
        backup_intent=secrets.token_hex(16)
        def fixture_backup_proof(*args,**kwargs):
            return transaction.build_transaction_proof(custody._capture_native(backup_review,authorized=lambda:True),
                seal.read_registration(name,installed,sid,expected_state="stopped"),
                stat_root=_identity(backup_root)[:2],service_refs=transaction._configured_refs(backup_cfg),
                intent_id=backup_intent)
        exact_backup=fixture_backup_proof()
        destination=backup_base/"ExternalPrivate"
        win32file.CreateDirectory(str(destination),_private_security(current_sid(),descendants=True))
        @contextmanager
        def fixture_backup_guard(scope,operation,cfg):
            require(scope==backup_root and operation is admission.Operation.RESET and cfg==backup_cfg,
                    "external backup fixture scope changed")
            with exclusive(scope),collection_lease(),settings_restore_guard(scope,strict_global=True):
                with _hold_approved_reset_root(scope) as (_,held):
                    def checked():
                        require(seal.read_registration(name,installed,sid,expected_state="stopped")==registered,
                                "external backup fixture registration changed")
                        return held.identity
                    checked();yield checked;checked()
        # Only replace the production fixed-scope selection and profile
        # exclusion with this unique synthetic directory and SCM registration.
        with patch.object(admission,"_held_service",fixture_backup_guard), \
             patch.object(external,"_snapshot_under_guard",fixture_backup_proof), \
             patch.object(external,"_native_installed",return_value=installed), \
             patch.object(external,"_excluded_machine_roots",return_value=(str(backup_root),)):
            reviewed=external.review_service_external_backup(exact_backup,destination,
                authorized=lambda:True,partial_acknowledged=True)
            copied=external.create_service_external_backup(exact_backup,reviewed,authorized=lambda:True)
            require(external.verify_service_external_backup(exact_backup,reviewed,copied,authorized=lambda:True)==copied,
                    "external Service backup readback differed")
            snapshot=destination/("AWQM-reset-"+reviewed.snapshot_id)
            require({item.name for item in snapshot.iterdir()}=={"0001.policy.json","0002.db","snapshot.json"}
                   and (snapshot/"0002.db").read_bytes()==aggregate.read_bytes(),"Service backup payload mismatch")
            for item in snapshot.iterdir():
                require(b"SYNTHETIC-DPAPI-NOT-FOR-EXPORT" not in item.read_bytes()
                   and b"SYNTHETIC-KNOWN-HOSTS-NOT-FOR-EXPORT" not in item.read_bytes(),"Service credential exported")
            with external.hold_verified_service_external_backup(exact_backup,reviewed,copied,authorized=lambda:True):
                try:(snapshot/"0002.db").write_bytes(b"forbidden concurrent write")
                except OSError:pass
                else:raise RuntimeError("held Service backup writable")
            (snapshot/"foreign").write_bytes(b"unexpected")
            try:external.verify_service_external_backup(exact_backup,reviewed,copied,authorized=lambda:True)
            except RecoveryRequired:pass
            else:raise RuntimeError("foreign Service backup member admitted")
            (snapshot/"foreign").unlink()
            from awqm.service_reset_transaction import bind_backed_service_transaction
            backed=bind_backed_service_transaction(exact_backup,copied)
            approval=transaction.ServiceTransactionConsent()
            token=approval.issue(backed,admin=backup_review.administrator_sid,
                operation=admission.Operation.RESET,mode=Mode.FULL,confirmed=True,backup=True)
            def backed_live():
                return bind_backed_service_transaction(fixture_backup_proof(),copied)
            # Same exact synthetic Service guard plus root insertion access;
            # external originals/copies stay held over marker publication.
            with exclusive(backup_root),collection_lease(),settings_restore_guard(backup_root,strict_global=True):
                with _hold_approved_reset_root(backup_root,inserting_child=True) as (_,held_root):
                    require(held_root.identity==backup_id,"backed marker scope changed")
                    try:
                        transaction._persist_native_preparation(backed,installed=installed,consent=approval,
                            token=token,authorized=lambda:True,live_proof=backed_live)
                    except StalePlan:pass
                    else:raise RuntimeError("backed marker written without held external receipt")
                    require_startup_clear(backup_root)
                    with external.hold_prearm_service_backup_locked(backed,authorized=lambda:True) as held_backup:
                        prepared=transaction._persist_native_preparation(backed,installed=installed,consent=approval,
                            token=token,authorized=lambda:True,live_proof=backed_live,backup_held=held_backup)
                    require(prepared.proof==backed,"backed marker readback mismatch")
                    # A recovery must be able to verify the exact external
                    # snapshot without removable service config.
                    former=backup_root/"config/former-service-fixture"
                    (backup_root/"config/service.json").rename(former)
                    try:
                        with external.hold_sealed_service_backup_destination(backed,authorized=lambda:True) as held_copy:
                            require(held_copy(),"backed recovery destination proof failed")
                    finally:
                        former.rename(backup_root/"config/service.json")
                    require((backup_root/"secrets/fixture.dpapi").is_file(),"backed preparation changed original")
        require((backup_root/"secrets/fixture.dpapi").is_file(),"Service backup changed original")
        print("Service external snapshot native sealed source and exact readback passed",flush=True)
        # Independent HISTORY fixture with a genuine mixed SQLite schema.
        # It uses the exact uniquely registered stopped SCM fixture, never a real installation.
        mixed_base=Path(stack.enter_context(TemporaryDirectory(prefix="AWQMResetProof-"+suffix+"-"))).resolve()
        history_root=mixed_base/"AWQM"; history_root.mkdir()
        set_fixture_acl(history_root,sid,container=True)
        for part in ("config","secrets","data","backup","logs"):
            (history_root/part).mkdir()
        (history_root/"config/service.json").write_text(json.dumps(config),encoding="utf-8")
        (history_root/"secrets/known_hosts").write_bytes(b"synthetic lookup")
        (history_root/"secrets/fixture.dpapi").write_bytes(b"synthetic envelope")
        (history_root/"data/association.db").write_bytes(b"synthetic history")
        db_path=history_root/"devices.sqlite3"
        db=sqlite3.connect(db_path)
        try:
            db.executescript("CREATE TABLE management_area_windows(area,slot,host,lo,hi);"
                             "INSERT INTO management_area_windows VALUES('fixture','one','synthetic',1,2);"
                             "CREATE TABLE retained_config(key,value);"
                             "INSERT INTO retained_config VALUES('fixture','keep');")
            db.commit()
        finally:
            db.close()
        checked_acl([str(history_root),"/setowner","*S-1-5-32-544","/T"])
        protect_files(history_root,("config/service.json","secrets/known_hosts","secrets/fixture.dpapi",
                                    "data/association.db","devices.sqlite3"))
        history_cfg=load_config(history_root)
        with _hold_approved_reset_root(history_root) as (_,opened):
            history_id=opened.identity
        history_plan=_preview_inventory(history_root,"service",Mode.HISTORY,admission._service_inventory(history_cfg))
        history_review=admission.ServiceScopeReview(admission.Operation.RESET,history_plan,current_sid(),sid,
                                            history_id,admission._config_binding(history_root))
        history_intent=secrets.token_hex(16)
        def history_proof():
            refreshed=load_config(history_root)
            observed=custody._capture_native(history_review,authorized=lambda:True)
            registration=seal.read_registration(name,installed,sid,expected_state="stopped")
            return transaction.build_transaction_proof(observed,registration,
                stat_root=_identity(history_root)[:2],service_refs=transaction._configured_refs(refreshed),
                intent_id=history_intent)
        def counts():
            db=sqlite3.connect(db_path.as_uri()+"?mode=ro",uri=True)
            try:
                return (db.execute("SELECT count(*) FROM management_area_windows").fetchone()[0],
                        db.execute("SELECT value FROM retained_config WHERE key='fixture'").fetchone()[0])
            finally:
                db.close()
        with exclusive(history_root),collection_lease(),settings_restore_guard(history_root,strict_global=True):
            with _hold_approved_reset_root(history_root,inserting_child=True) as (_,held_history):
                require(held_history.identity==history_id,"HISTORY fixture root changed")
                def history_admitted():
                    return current_sid()==history_review.administrator_sid and held_history.identity==history_id
                exact=history_proof()
                approval=transaction.ServiceTransactionConsent()
                token=approval.issue(exact,admin=history_review.administrator_sid,
                    operation=admission.Operation.RESET,mode=Mode.HISTORY,confirmed=True,backup=False)
                prepared=transaction._persist_native_preparation(exact,installed=installed,
                    consent=approval,token=token,authorized=history_admitted,live_proof=history_proof)
                history_manifest=transfer._prepare_native_transfer_locked(prepared,installed,authorized=history_admitted)
                require(counts()==(1,"keep"),"HISTORY stage modified live database")
                steps=len(history_plan.purge_files)+2*len(history_plan.mixed_databases)
                for _ in range(steps):
                    phases=transfer._advance_native_transfer_locked(prepared,installed,rollback=False,authorized=history_admitted)
                require(phases==("held","replacement_present") and counts()==(0,"keep")
                        and (history_root/"config/service.json").is_file()
                        and (history_root/"secrets/fixture.dpapi").is_file(),
                        "HISTORY fixture replacement lost retained config or history scrub")
                for _ in range(steps):
                    phases=transfer._advance_native_transfer_locked(prepared,installed,rollback=True,authorized=history_admitted)
                require(phases==("untouched","untouched") and counts()==(1,"keep"),"HISTORY rollback changed original")
                transfer._persist_native_terminal_locked(prepared,installed,disposition="rollback",authorized=history_admitted)
                cleanup._persist_closeout_locked(prepared,installed,disposition="rollback",authorized=history_admitted)
                def finish_history(disposition):
                    return cleanup._finish_closeout_locked(history_root,installed,operation_id=history_intent,
                        root_id=history_id,owner=history_review.administrator_sid,registration_name=name,
                        disposition=disposition,authorized=history_admitted)
                require(finish_history("rollback")=="completed" and finish_history("rollback")=="completed",
                        "HISTORY rollback marker closeout failed")
                require_startup_clear(history_root)
                # A second exact synthetic operation commits the scrub.
                history_review=replace(history_review,plan=_preview_inventory(history_root,"service",Mode.HISTORY,
                                                        admission._service_inventory(load_config(history_root))))
                history_intent=secrets.token_hex(16)
                exact=history_proof()
                approval=transaction.ServiceTransactionConsent()
                token=approval.issue(exact,admin=history_review.administrator_sid,
                    operation=admission.Operation.RESET,mode=Mode.HISTORY,confirmed=True,backup=False)
                prepared=transaction._persist_native_preparation(exact,installed=installed,
                    consent=approval,token=token,authorized=history_admitted,live_proof=history_proof)
                transfer._prepare_native_transfer_locked(prepared,installed,authorized=history_admitted)
                for _ in range(steps):
                    transfer._advance_native_transfer_locked(prepared,installed,rollback=False,authorized=history_admitted)
                transfer._persist_native_terminal_locked(prepared,installed,disposition="commit",authorized=history_admitted)
                cleanup._persist_closeout_locked(prepared,installed,disposition="commit",authorized=history_admitted)
                require(finish_history("commit")=="completed" and finish_history("commit")=="completed",
                        "HISTORY commit marker closeout failed")
                require_startup_clear(history_root)
                require(counts()==(0,"keep") and (history_root/"config/service.json").is_file()
                        and (history_root/"secrets/fixture.dpapi").is_file()
                        and not (history_root/"data/association.db").exists()
                        and seal.read_registration(name,installed,sid,expected_state="stopped")==registered,
                        "HISTORY commit failed preservation of SCM or retained settings")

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
        protect_files(root,("config/service.json","secrets/known_hosts","secrets/fixture.dpapi","data/association.db"))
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
                # Actual private native FULL transfer in the disposable root.
                full_manifest=transfer._prepare_native_transfer_locked(prepared,installed,authorized=admitted)
                for _ in full_manifest.targets:
                    full_phases=transfer._advance_native_transfer_locked(prepared,installed,rollback=False,authorized=admitted)
                require(full_phases==("held",)*len(full_manifest.targets) and not (root/"config/service.json").exists(),
                        "FULL fixture transfer did not hold declared files")
                recovered=transaction._read_native_preparation(root,installed,operation_id=intent_id,
                    root_identity=root_id,owner=owner,registration_name=name,authorized=admitted)
                require(recovered==prepared,"native Service transaction recovery proof differs")
                for _ in full_manifest.targets:
                    full_phases=transfer._advance_native_transfer_locked(prepared,installed,rollback=True,authorized=admitted)
                require(full_phases==("untouched",)*len(full_manifest.targets) and (root/"config/service.json").is_file(),
                        "FULL fixture rollback did not restore exact files and ACLs")
                transfer._persist_native_terminal_locked(prepared,installed,disposition="rollback",authorized=admitted)
                cleanup._persist_closeout_locked(prepared,installed,disposition="rollback",authorized=admitted)
                def finish_full(disposition):
                    return cleanup._finish_closeout_locked(root,installed,operation_id=intent_id,
                        root_id=root_id,owner=owner,registration_name=name,disposition=disposition,authorized=admitted)
                require(finish_full("rollback")=="completed" and finish_full("rollback")=="completed",
                        "FULL rollback marker closeout failed")
                require_startup_clear(root)
                uninstall_review=replace(uninstall_review,plan=_preview_inventory(root,"service",Mode.FULL,
                                                        admission._service_inventory(load_config(root))))
                intent_id=secrets.token_hex(16)
                exact=current_proof()
                approval=transaction.ServiceTransactionConsent()
                token=approval.issue(exact,admin=owner,operation=admission.Operation.UNINSTALL,
                    mode=Mode.FULL,confirmed=True,backup=False)
                prepared=transaction._persist_native_preparation(exact,installed=installed,
                    consent=approval,token=token,authorized=admitted,live_proof=current_proof)
                full_manifest=transfer._prepare_native_transfer_locked(prepared,installed,authorized=admitted)
                for _ in full_manifest.targets:
                    transfer._advance_native_transfer_locked(prepared,installed,rollback=False,authorized=admitted)
                transfer._persist_native_terminal_locked(prepared,installed,disposition="commit",authorized=admitted)
                cleanup._persist_closeout_locked(prepared,installed,disposition="commit",authorized=admitted)
                require(finish_full("commit")=="completed" and finish_full("commit")=="completed",
                        "FULL commit marker closeout failed")
                require_startup_clear(root)
                require(all(not (root/member).exists() for member in full_manifest.targets)
                        and seal.read_registration(name,installed,sid,expected_state="missing")==missing,
                        "FULL commit left approved data or altered SCM")

        print(json.dumps({"result":"pass","native_receipt_readback":True,"native_files":4,
              "config_independent_registration":True,"startup_change_rejected":True,
              "removed_registration_rejected_for_reset":True,"missing_scm_uninstall_proof":True,
              "native_marker_transaction_prepared":True,"config_independent_transaction_recovery":True,
              "full_native_transfer_and_rollback":True,"history_native_scrub_and_rollback":True,
              "native_terminal_rollback_sealed":True,"full_native_commit_closed":True,
              "history_native_commit_closed":True,"marker_retirement_replay":True,
              "service_started":False,"operational_reset_executed":False,"synthetic_reset_executed":True}),flush=True)


if __name__=="__main__":
    main()
