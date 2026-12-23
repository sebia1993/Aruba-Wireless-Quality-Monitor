"""Rehearse reset preparation under the application's established owner gates."""
from contextlib import contextmanager, nullcontext
from secrets import token_hex
import os
from pathlib import Path

from .collection_owner import CollectionBusy, collection_lease, local_collection_lease
from .control_ledger import settings_restore_guard
from .data_reset import ResetPlan, StalePlan, preview
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .data_reset_journal import PendingReset, _root, next_transfer_step, prepare_intent, read_pending


@contextmanager
def prepare_desktop_reset(confirmed, *, backup, authorized):
    """Prepare, but never apply a Desktop reset, while both owner gates hold.

    Call only after an explicitly stopped local writer and reviewed owner
    action. Do not stop another process, clear an unknown owner, or open the
    product routes from this POSIX rehearsal. On exit, leave the startup
    fence even after failure. Service and native NTFS need separate proof.
    """
    if (not isinstance(confirmed, ResetPlan) or confirmed.scope != "desktop"
            or type(backup) is not bool or not callable(authorized)
            or authorized() is not True):
        raise StalePlan("reset confirmation no longer applies")
    if os.name != "posix":
        raise RecoveryRequired()
    root = _root(confirmed.root, confirmed.scope)
    if not root.is_dir():
        raise StalePlan("reset target no longer exists")
    require_startup_clear(root)
    with local_collection_lease(), settings_restore_guard(root):
        if authorized() is not True:
            raise StalePlan("reset confirmation no longer applies")
        # Rebuild the exact plan after owner acquisition, before the first
        # preparation write. Changes from the stopped writer invalidate consent.
        yield prepare_intent(confirmed, backup=backup)



@contextmanager
def resume_desktop_transfer(confirmed, intent, *, authorized):
    """Reacquire both owner gates for a marked POSIX recovery rehearsal.

    This is not permission to remove the marker or restart collection. Callers
    pass the exact prior plan and a new local recovery authorization.
    """
    if (os.name != "posix" or type(confirmed) is not ResetPlan or confirmed.scope != "desktop"
            or type(intent) is not PendingReset or intent.native or intent.scope != "desktop"
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()
    root = _root(confirmed.root, confirmed.scope)
    with local_collection_lease(), settings_restore_guard(root):
        active = True

        def revalidate():
            if not active or authorized() is not True or read_pending(root, confirmed.scope) != intent:
                return False
            # Unlike new preparation, a partially transferred active name
            # cannot reproduce the original inventory. Use its durable proof.
            next_transfer_step(confirmed, intent, rollback=True)
            return True

        try:
            if revalidate() is not True:
                raise RecoveryRequired()
            yield revalidate
        finally:
            active = False


def _is_windows():
    return os.name == "nt"


def _native_scope_root(scope):
    from win32com.shell import shell, shellcon
    from .uninstall_scope import scope_root

    # Use the current token's known folder, not request fields or env overrides.
    local = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    common = shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_APPDATA, 0, 0)
    return scope_root(scope, local, common)


def _desktop_scm_state():
    from .desktop_app import service_state
    return service_state()


@contextmanager
def _native_registered_service(root):
    from win32com.shell import shell, shellcon
    from .service_config import fixed_local, load_config
    from .windows_security import account_sid, check_acl
    from .windows_update import require_admin, scm_stopped

    require_admin()
    cfg = load_config(root)
    if cfg.root != root:
        raise StalePlan("registered service root changed")
    program_files = shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, 0, 0)
    installed = fixed_local(Path(program_files) / "AWQM")
    sid = account_sid(cfg.account)
    with scm_stopped(cfg, installed) as still_stopped:
        def revalidate():
            still_stopped()
            check_acl(root, sid)
        yield revalidate


@contextmanager
def windows_reset_guard(confirmed, *, authorized):
    """Prove stopped current-user Desktop or registered Service scope.

    No reset marker, deletion or service change here. Hold the machine owner
    and the existing global control mutex; validate again before the eventual
    first mutation. The administrator uninstall with removed registration is
    a distinct entry point and is not admitted by this guard.
    """
    if (not _is_windows() or not isinstance(confirmed, ResetPlan)
            or not callable(authorized) or authorized() is not True):
        raise StalePlan("reset confirmation no longer applies")
    root = _root(confirmed.root, confirmed.scope)
    if root != _native_scope_root(confirmed.scope) or not root.is_dir():
        raise StalePlan("reset confirmation does not match the current installation")
    require_startup_clear(root)

    def desktop_stopped():
        try:
            state = _desktop_scm_state()
        except Exception:
            state = "unknown"
        if state not in ("stopped", "missing"):
            raise CollectionBusy(reason="service_unknown" if state == "unknown"
                                 else "service_active")

    with collection_lease():
        if confirmed.scope == "desktop":
            desktop_stopped()
            scm = nullcontext(desktop_stopped)
        else:
            scm = _native_registered_service(root)
        with scm as stopped, settings_restore_guard(root, strict_global=True):
            def revalidate():
                if authorized() is not True or _native_scope_root(confirmed.scope) != root:
                    raise StalePlan("reset confirmation no longer applies")
                stopped()
                require_startup_clear(root)
                if preview(root, confirmed.scope, confirmed.mode) != confirmed:
                    raise StalePlan("reset target changed")
            revalidate()
            yield revalidate


def prepare_windows_desktop_reset_intent(confirmed, *, backup, authorized):
    """Arm an isolated current-user NTFS rehearsal without applying a reset.

    Both existing owner gates are held until creation and exact readback.
    No product route may use this until native recovery qualification.
    """
    from .data_reset import _identity as stat_identity
    from .data_reset_journal import PendingReset, _decode_bound
    from .data_reset_fence import classify_reset_admission
    from .windows_reset_plan import encode_windows_reset_plan, persist_original_windows_reset_plan
    from .windows_security import (_hold_approved_reset_root, _write_held_desktop_reset_marker,
                                   current_sid, read_held_windows_reset_marker)

    if not isinstance(confirmed,ResetPlan) or confirmed.scope!="desktop" or type(backup) is not bool:
        raise StalePlan("reset confirmation no longer applies")
    with windows_reset_guard(confirmed,authorized=authorized) as revalidate:
        root=confirmed.root
        try:
            with classify_reset_admission("prepare_root"):
                owner=current_sid()
                with _hold_approved_reset_root(root) as (_,held):
                    root_identity=held.identity
                    original_stat_root=stat_identity(root)[:2]
            intent=PendingReset(token_hex(16),"desktop",confirmed.mode,root_identity,
                confirmed.signature,len(confirmed.purge_files)+len(confirmed.mixed_databases),backup,native=True)
            # Reject an unrepresentable plan before creating the startup fence.
            with classify_reset_admission("prepare_plan"):
                encode_windows_reset_plan(confirmed,intent,owner,stat_root=original_stat_root)

            def still_admitted():
                revalidate()
                return True
            with classify_reset_admission("prepare_marker"):
                _write_held_desktop_reset_marker(root,root_identity,owner,intent.bytes(),authorized=still_admitted)
            def still_fenced():
                # The original owner and settings locks remain held. After
                # marker creation a normal preview would (correctly) refuse.
                return (authorized() is True and current_sid()==owner
                        and _native_scope_root("desktop")==root
                        and _desktop_scm_state() in ("stopped","missing")
                        and stat_identity(root)[:2]==original_stat_root
                        and _decode_bound(read_held_windows_reset_marker(root,root_identity,owner),
                                          "desktop",root_identity,native=True)==intent)
            if not still_fenced():
                raise RecoveryRequired()
            persist_original_windows_reset_plan(confirmed,intent,owner,
                                               stat_root=original_stat_root,authorized=still_fenced)
            if not still_fenced():
                raise RecoveryRequired()
            return intent
        except (OSError,ValueError) as exc:
            if isinstance(exc,(StalePlan,RecoveryRequired)):
                raise
            raise RecoveryRequired() from None
        except Exception as exc:
            if type(getattr(exc,"winerror",None)) is not int:
                raise
            raise RecoveryRequired() from None


@contextmanager
def read_windows_desktop_recovery_intent(confirmed, intent, *, authorized, allow_backed_history=False, allow_backed_full=False, allow_partial=False, partial_rollback=False):
    """Verify a pending native intent under stopped Desktop ownership.

    This read-only boundary does not re-plan partly moved data, reopen
    collection, change the service, or authorize removing the marker.
    The original reviewed plan and exact stored intent are both required.
    """
    from .data_reset_journal import _decode_bound
    from .windows_security import current_sid, read_held_windows_reset_marker

    if (not _is_windows() or type(confirmed) is not ResetPlan or confirmed.scope != "desktop"
            or type(intent) is not PendingReset or intent.native is not True or intent.scope != "desktop"
            or intent.mode != confirmed.mode or intent.plan_signature != confirmed.signature
            or intent.target_count != len(confirmed.purge_files) + len(confirmed.mixed_databases)
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()
    if intent.partial_backup is True and (allow_partial is not True or type(partial_rollback) is not bool):
        raise RecoveryRequired()
    root = _root(confirmed.root, "desktop")
    owner = current_sid()
    if not owner or root != _native_scope_root("desktop"):
        raise RecoveryRequired()
    with collection_lease(), settings_restore_guard(root, strict_global=True):
        active = True

        def revalidate():
            if not active or authorized() is not True:
                return False
            try:
                if (current_sid() != owner or _native_scope_root("desktop") != root
                        or _desktop_scm_state() not in ("stopped", "missing")):
                    return False
                raw = read_held_windows_reset_marker(root, intent.root_identity, owner)
                return _decode_bound(raw, "desktop", intent.root_identity, native=True,allow_partial=allow_partial) == intent
            except (OSError, ValueError, RecoveryRequired):
                return False
            except Exception as exc:
                if type(getattr(exc, "winerror", None)) is not int:
                    raise
                return False

        try:
            if revalidate() is not True:
                raise RecoveryRequired()
            if intent.partial_backup is True:
                from .windows_partial_reset_seal import hold_private_partial_reset_seal
                from .windows_partial_reset_terminal import hold_partial_rollback_seal
                hold=hold_partial_rollback_seal if partial_rollback else hold_private_partial_reset_seal
                with hold(confirmed,intent,owner,authorized=revalidate,inserting_child=True) as (raw,proof,held):
                    def partial_gate():
                        return held() is True and revalidate()
                    partial_gate.partial_seal_raw=raw
                    partial_gate.partial_proof=proof
                    partial_gate.partial_plan=confirmed
                    if partial_gate() is not True:raise RecoveryRequired()
                    yield partial_gate
            elif intent.backup:
                from .data_reset import Mode
                from .windows_reset_backup_seal import hold_windows_reset_backup_seal
                allowed_mode = ((confirmed.mode is Mode.HISTORY and allow_backed_history is True)
                                or (confirmed.mode is Mode.FULL and allow_backed_full is True))
                if not allowed_mode or confirmed.mixed_databases:
                    raise RecoveryRequired()
                with hold_windows_reset_backup_seal(confirmed,intent,owner,authorized=revalidate,
                                                    with_revalidate=True) as (receipt,held):
                    def backed_gate():
                        held()
                        return revalidate()
                    backed_gate.backup_receipt = receipt
                    if backed_gate() is not True:
                        raise RecoveryRequired()
                    yield backed_gate
            else:
                yield revalidate
        finally:
            active = False


def _partial_options(intent,*,rollback=False):
    return {"allow_partial":True,"partial_rollback":rollback} if getattr(intent,"partial_backup",False) is True else {}


def _check_partial_group(intent,gate,records,paths):
    if getattr(intent,"partial_backup",False) is not True:return
    from .windows_partial_reset_seal import PartialResetSeal
    proof=getattr(gate,"partial_proof",None)
    if type(proof) is not PartialResetSeal or type(records) is not tuple:
        raise RecoveryRequired()
    expected=tuple(row for row in proof.originals if row[0] in set(paths))
    if (len(expected)!=len(paths) or len(records)!=len(expected)
            or tuple(sorted(records,key=lambda row:row[0]))!=expected):
        raise RecoveryRequired()


def inspect_windows_desktop_mixed_recovery(confirmed, intent, *, authorized):
    """Read protected evidence under both owner locks; never recover or clear a fence."""
    from .data_reset import Mode
    from .windows_reset_manifest import decode_windows_transfer
    from .windows_security import (current_sid, hold_windows_reset_transfer_manifest,
                                   observe_windows_mixed_reset_group)

    if type(confirmed) is not ResetPlan or confirmed.mode is not Mode.HISTORY:
        raise RecoveryRequired()
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**_partial_options(intent,rollback=True)) as revalidate:
            owner = current_sid()
            if revalidate() is not True:
                raise RecoveryRequired()
            with hold_windows_reset_transfer_manifest(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                manifest = decode_windows_transfer(raw,confirmed,intent,owner)
                _check_partial_group(intent,revalidate,tuple(row[:3] for row in manifest.records),confirmed.mixed_databases)
                if revalidate() is not True:
                    raise RecoveryRequired()
                phases = observe_windows_mixed_reset_group(
                    confirmed.root,intent.id,owner,manifest.records,
                    root_identity=intent.root_identity,stage_identity=manifest.stage,
                    holding_identity=manifest.holding)
                if revalidate() is not True:
                    raise RecoveryRequired()
                return phases
    except (OSError,ValueError):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise RecoveryRequired() from None


def capture_windows_desktop_mixed_manifest(confirmed, intent, *, stage_identity, holding_identity,
                                           data_identity=None, expected_stage, authorized):
    """Read the initial native group under the original intent's owner gates."""
    return _windows_desktop_mixed_manifest(confirmed,intent,stage_identity=stage_identity,
          holding_identity=holding_identity,data_identity=data_identity,expected_stage=expected_stage,
          authorized=authorized,durable=False)


def persist_windows_desktop_mixed_manifest(confirmed, intent, *, stage_identity, holding_identity,
                                           data_identity=None, expected_stage, authorized):
    """Create the exact initial private receipt under stopped owner gates.

    The startup marker is retained even on success. Any failure, including
    post-write drift, leaves that marker and the evidence for inspection, not
    permission to move or delete files. No product route uses this yet.
    """
    return _windows_desktop_mixed_manifest(confirmed,intent,stage_identity=stage_identity,
          holding_identity=holding_identity,data_identity=data_identity,expected_stage=expected_stage,
          authorized=authorized,durable=True)


def _windows_desktop_mixed_manifest(confirmed,intent,*,stage_identity,holding_identity,data_identity,
                                    expected_stage,authorized,durable):
    from .data_reset import Mode
    from .data_reset_journal import _locked_source_versions
    from .windows_reset_manifest import WindowsTransferManifest, decode_windows_transfer
    from .windows_security import (current_sid,capture_windows_mixed_reset_group,
        write_held_windows_reset_transfer_manifest,hold_windows_reset_transfer_manifest)

    if type(confirmed) is not ResetPlan or confirmed.mode is not Mode.HISTORY:
        raise RecoveryRequired()
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**_partial_options(intent)) as revalidate:
            owner=current_sid()
            def confirm_sources():
                if revalidate() is not True:
                    raise RecoveryRequired()
                _locked_source_versions(confirmed.root,confirmed)
                return True
            def capture_rows():
                return capture_windows_mixed_reset_group(confirmed.root,intent.id,owner,
                    tuple(sorted(confirmed.mixed_databases)),expected_stage,
                    root_identity=intent.root_identity,stage_identity=stage_identity,
                    holding_identity=holding_identity,data_identity=data_identity)
            confirm_sources()
            rows=capture_rows()
            _check_partial_group(intent,revalidate,tuple(row[:3] for row in rows),confirmed.mixed_databases)
            confirm_sources()
            manifest=WindowsTransferManifest(intent,owner,stage_identity,holding_identity,rows)
            payload=manifest.bytes()
            approved=decode_windows_transfer(payload,confirmed,intent,owner)
            if not durable:
                return approved
            write_held_windows_reset_transfer_manifest(confirmed.root,intent.id,intent.root_identity,
                owner,payload,authorized=confirm_sources)
            with hold_windows_reset_transfer_manifest(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                if raw!=payload or decode_windows_transfer(raw,confirmed,intent,owner)!=approved:
                    raise RecoveryRequired()
                confirm_sources()
                if capture_rows()!=rows:
                    raise RecoveryRequired()
                confirm_sources()
            return approved
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):
            raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise RecoveryRequired() from None


def advance_windows_desktop_mixed_recovery(confirmed,intent,*,rollback,authorized):
    """Perform one reversible approved native recovery step; retain the fence."""
    from .data_reset import Mode
    from .windows_reset_manifest import decode_windows_transfer
    from .windows_security import (current_sid,hold_windows_reset_transfer_manifest,
        observe_windows_mixed_reset_group,move_windows_mixed_reset_step,require_windows_reset_terminal_absent)

    if (type(confirmed) is not ResetPlan or confirmed.mode is not Mode.HISTORY
            or type(rollback) is not bool):
        raise RecoveryRequired()
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**_partial_options(intent,rollback=rollback)) as revalidate:
            owner=current_sid()
            with hold_windows_reset_transfer_manifest(confirmed.root,intent.id,
                    intent.root_identity,owner,inserting_child=True) as raw:
                manifest=decode_windows_transfer(raw,confirmed,intent,owner)
                _check_partial_group(intent,revalidate,tuple(row[:3] for row in manifest.records),confirmed.mixed_databases)
                def movable():
                    if revalidate() is not True:return False
                    return require_windows_reset_terminal_absent(confirmed.root,intent.id,intent.root_identity,owner) is True
                if movable() is not True:
                    raise RecoveryRequired()
                phases=observe_windows_mixed_reset_group(confirmed.root,intent.id,owner,
                    manifest.records,root_identity=intent.root_identity,stage_identity=manifest.stage,
                    holding_identity=manifest.holding)
                if movable() is not True:
                    raise RecoveryRequired()
                return move_windows_mixed_reset_step(confirmed,intent,owner,raw,phases,
                    rollback=rollback,authorized=movable)
    except (OSError,ValueError):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise RecoveryRequired() from None


def capture_windows_desktop_history_purge(confirmed,intent,*,authorized):
    """Capture and repeat a private read-only history purge proof before moving anything.

    Both current owner gates and the exact pending marker stay required.
    This proof is volatile and may not admit deletion or marker retirement.
    """
    return _windows_desktop_history_purge(confirmed,intent,authorized=authorized,durable=False)


def persist_windows_desktop_history_purge(confirmed,intent,*,authorized):
    """Persist and verify only the immutable before-state receipt, retaining the marker."""
    return _windows_desktop_history_purge(confirmed,intent,authorized=authorized,durable=True)


def _check_history_backup_binding(intent, gate, records):
    if getattr(intent,"partial_backup",False) is True:
        plan=getattr(gate,"partial_plan",None)
        if type(plan) is not ResetPlan:raise RecoveryRequired()
        _check_partial_group(intent,gate,records,plan.purge_files)
    elif intent.backup:
        from .windows_reset_backup_seal import require_backed_history_matches_custody
        require_backed_history_matches_custody(getattr(gate,"backup_receipt",None),records)


def _windows_desktop_history_purge(confirmed,intent,*,authorized,durable):
    from .data_reset_journal import _locked_source_versions
    from .windows_history_purge import WindowsHistoryPurgeProof, decode_history_purge, history_purge_paths
    from .windows_security import (current_sid, capture_windows_history_purge_group,
        write_held_windows_history_purge_proof,hold_windows_history_purge_proof)

    history_purge_paths(confirmed)
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent)) as revalidate:
            owner=current_sid()
            def capture():
                if revalidate() is not True:raise RecoveryRequired()
                _locked_source_versions(confirmed.root,confirmed)
                rows=capture_windows_history_purge_group(confirmed,intent,owner)
                _locked_source_versions(confirmed.root,confirmed)
                _check_history_backup_binding(intent,revalidate,rows)
                if revalidate() is not True:raise RecoveryRequired()
                return rows

            rows=capture()
            proof=WindowsHistoryPurgeProof(intent,owner,rows)
            approved=decode_history_purge(proof.bytes(),confirmed,intent,owner)
            if durable:
                def source_current():
                    if revalidate() is not True:raise RecoveryRequired()
                    _locked_source_versions(confirmed.root,confirmed)
                    return True
                payload=approved.bytes()
                write_held_windows_history_purge_proof(confirmed.root,intent.id,intent.root_identity,
                    owner,payload,authorized=source_current)
                with hold_windows_history_purge_proof(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                    if raw!=payload or decode_history_purge(raw,confirmed,intent,owner)!=approved:
                        raise RecoveryRequired()
                    if capture()!=rows:raise RecoveryRequired()
                    source_current()
            elif capture()!=rows:raise RecoveryRequired()
            return approved
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:raise
        raise RecoveryRequired() from None


def prepare_windows_desktop_history_custody(confirmed,intent,*,authorized):
    """Create an empty private holding directory and bind to the durable proof.

    This stage never moves/deletes an original or retires the recovery fence.
    A partially created directory is not silently adopted on retry.
    """
    from .data_reset_journal import _locked_source_versions
    from .windows_history_purge import decode_history_purge,HistoryCustodySeal,decode_history_custody
    from .windows_security import (current_sid,hold_windows_history_purge_proof,
        create_private_windows_reset_holding,capture_windows_history_purge_group,
        observe_windows_history_custody,write_held_windows_history_custody,hold_windows_history_custody)

    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent)) as revalidate:
            owner=current_sid()
            def read_proof():
                with hold_windows_history_purge_proof(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                    proof=decode_history_purge(raw,confirmed,intent,owner)
                    _check_history_backup_binding(intent,revalidate,proof.records)
                    return proof
            if revalidate() is not True:raise RecoveryRequired()
            proof=read_proof()
            if not proof.records:raise RecoveryRequired()
            def source_current():
                if revalidate() is not True or read_proof()!=proof:
                    raise RecoveryRequired()
                _locked_source_versions(confirmed.root,confirmed)
                if capture_windows_history_purge_group(confirmed,intent,owner)!=proof.records:
                    raise RecoveryRequired()
                return True
            source_current()
            identity=create_private_windows_reset_holding(confirmed.root,intent.root_identity,owner,intent.id,
                                            authorized=source_current,history=True)
            seal=HistoryCustodySeal(proof,identity)
            payload=seal.bytes()
            if decode_history_custody(payload,proof)!=seal:raise RecoveryRequired()
            def initial_state():
                source_current()
                if observe_windows_history_custody(confirmed,intent,owner,seal)!=("untouched",)*len(proof.records):
                    raise RecoveryRequired()
                return True
            initial_state()
            write_held_windows_history_custody(confirmed.root,intent.id,intent.root_identity,owner,payload,
                                              authorized=initial_state)
            with hold_windows_history_custody(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                if raw!=payload or decode_history_custody(raw,proof)!=seal:raise RecoveryRequired()
            initial_state()
            return seal
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:raise
        raise RecoveryRequired() from None


def advance_windows_desktop_history_custody(confirmed,intent,*,rollback,authorized):
    return _windows_desktop_history_custody(confirmed,intent,rollback=rollback,authorized=authorized,observe_only=False)


def inspect_windows_desktop_history_custody(confirmed,intent,*,authorized):
    return _windows_desktop_history_custody(confirmed,intent,rollback=True,authorized=authorized,observe_only=True)


def _windows_desktop_history_custody(confirmed,intent,*,rollback,authorized,observe_only):
    """Resume a single reversible move under private sealed receipts and owner gates."""
    from .windows_history_purge import decode_history_purge,decode_history_custody
    from .windows_security import (current_sid,hold_windows_history_purge_proof,
        hold_windows_history_custody,observe_windows_history_custody,move_windows_history_custody_step,require_windows_reset_terminal_absent)
    if type(rollback) is not bool:
        raise RecoveryRequired()
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent,rollback=rollback)) as revalidate:
            owner=current_sid()
            with hold_windows_history_purge_proof(confirmed.root,intent.id,intent.root_identity,owner) as raw:
                proof=decode_history_purge(raw,confirmed,intent,owner)
                _check_history_backup_binding(intent,revalidate,proof.records)
                with hold_windows_history_custody(confirmed.root,intent.id,intent.root_identity,owner) as payload:
                    seal=decode_history_custody(payload,proof)
                    def movable():
                        if revalidate() is not True:return False
                        return require_windows_reset_terminal_absent(confirmed.root,intent.id,intent.root_identity,owner) is True
                    if movable() is not True:raise RecoveryRequired()
                    phases=observe_windows_history_custody(confirmed,intent,owner,seal)
                    if observe_only:
                        if movable() is not True:raise RecoveryRequired()
                        return phases
                    return move_windows_history_custody_step(confirmed,intent,owner,seal,phases,
                                                            rollback=rollback,authorized=movable)
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:raise
        raise RecoveryRequired() from None


def _check_terminal_retained_paths(plan):
    """Read the exact retained inventory and forbid mixed SQLite sidecars."""
    from .data_reset_journal import _version
    from .uninstall_scope import owned_file
    reviewed=dict(plan.identities)
    if len(reviewed)!=len(plan.identities):raise RecoveryRequired()
    changed=set(plan.purge_files)|set(plan.mixed_databases)
    for relative,expected in reviewed.items():
        if relative in changed:continue
        path=owned_file(plan.root,relative)
        if path is None or _version(path.stat(follow_symlinks=False))!=expected:
            raise RecoveryRequired()
    for name in plan.mixed_databases:
        if any(owned_file(plan.root,name+suffix) is not None for suffix in ('-wal','-shm','-journal')):
            raise RecoveryRequired()


def inspect_windows_desktop_terminal(confirmed,intent,*,disposition,authorized):
    """Observe both groups twice in one guarded scope without clearing any fence.

    The caller may present a verified terminal recovery state, but no files
    are deleted or marker retired here. Native durable terminal publication
    and cleanup remain separate operations requiring the same evidence.
    """
    return _windows_desktop_terminal(confirmed,intent,disposition=disposition,authorized=authorized,durable=False)


def persist_windows_desktop_terminal(confirmed,intent,*,disposition,authorized):
    """Write the exact terminal seal only under the same held evidence.

    The startup fence stays in place; neither originals nor receipts are
    removed. A partially published seal also prohibits reversible moves.
    """
    return _windows_desktop_terminal(confirmed,intent,disposition=disposition,authorized=authorized,durable=True)


def _windows_desktop_terminal(confirmed,intent,*,disposition,authorized,durable):
    from contextlib import ExitStack
    from .windows_history_purge import decode_history_purge,decode_history_custody
    from .windows_reset_manifest import decode_windows_transfer
    from .data_reset import Mode
    from .windows_reset_terminal import (terminal_reset_evidence,decode_terminal_reset_evidence,
                                           _whole_leaves,_whole_proof)
    from .windows_security import (current_sid,hold_windows_history_purge_proof,
        hold_windows_history_custody,hold_windows_reset_transfer_manifest,
        observe_windows_history_custody,observe_windows_mixed_reset_group,
        require_windows_reset_terminal_absent,write_held_windows_reset_terminal,hold_windows_reset_terminal,
        _hold_windows_reset_evidence)
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True,"allow_backed_full":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent,rollback=disposition=="rollback")) as revalidate, ExitStack() as stack:
            owner=current_sid()
            hraw=craw=mraw=seal=mixed=None
            if revalidate() is not True:raise RecoveryRequired()
            if durable and require_windows_reset_terminal_absent(confirmed.root,intent.id,intent.root_identity,owner) is not True:
                raise RecoveryRequired()
            insertion={"inserting_child":True} if durable else {}
            if confirmed.mode is Mode.FULL:
                from .windows_full_reset import _full_reset_sources_for_intent
                _full_reset_sources_for_intent(confirmed,intent)
                before_leaf,custody_leaf,_ = _whole_leaves(confirmed,intent)
                hraw=stack.enter_context(_hold_windows_reset_evidence(
                    confirmed.root,before_leaf,intent.root_identity,owner,**insertion))
                craw=stack.enter_context(_hold_windows_reset_evidence(
                    confirmed.root,custody_leaf,intent.root_identity,owner,**insertion))
                proof,seal=_whole_proof(confirmed,intent,owner,hraw,craw)
                _check_history_backup_binding(intent,revalidate,proof.records)
            elif confirmed.purge_files:
                hraw=stack.enter_context(hold_windows_history_purge_proof(confirmed.root,intent.id,intent.root_identity,owner,**insertion))
                proof=decode_history_purge(hraw,confirmed,intent,owner)
                _check_history_backup_binding(intent,revalidate,proof.records)
                craw=stack.enter_context(hold_windows_history_custody(confirmed.root,intent.id,intent.root_identity,owner,**insertion))
                seal=decode_history_custody(craw,proof)
            if confirmed.mixed_databases:
                mraw=stack.enter_context(hold_windows_reset_transfer_manifest(confirmed.root,intent.id,intent.root_identity,owner,**insertion))
                mixed=decode_windows_transfer(mraw,confirmed,intent,owner)
            def observe():
                if revalidate() is not True:raise RecoveryRequired()
                if confirmed.mode is Mode.FULL:
                    from .windows_full_reset import _observe_full_custody
                    history=_observe_full_custody(confirmed,seal)
                else:
                    history=observe_windows_history_custody(confirmed,intent,owner,seal) if seal else ()
                states=observe_windows_mixed_reset_group(confirmed.root,intent.id,owner,mixed.records,
                       root_identity=intent.root_identity,stage_identity=mixed.stage,holding_identity=mixed.holding) if mixed else ()
                _check_terminal_retained_paths(confirmed)
                if revalidate() is not True:raise RecoveryRequired()
                return terminal_reset_evidence(confirmed,intent,owner,history_raw=hraw,custody_raw=craw,
                       mixed_raw=mraw,history_phases=history,mixed_phases=states,disposition=disposition,partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))
            result=observe()
            if observe()!=result:raise RecoveryRequired()
            if durable:
                def admit_write():
                    if observe()!=result:raise RecoveryRequired()
                    return require_windows_reset_terminal_absent(confirmed.root,intent.id,intent.root_identity,owner) is True
                write_held_windows_reset_terminal(confirmed.root,intent.id,intent.root_identity,owner,
                                                  result.bytes(),authorized=admit_write)
                raw=stack.enter_context(hold_windows_reset_terminal(confirmed.root,intent.id,intent.root_identity,owner,
                                                                   inserting_child=True))
                if decode_terminal_reset_evidence(raw,result)!=result or observe()!=result:
                    raise RecoveryRequired()
            return result
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):raise
        raise RecoveryRequired() from exc
    except Exception as exc:
        if type(getattr(exc,'winerror',None)) is not int:raise
        raise RecoveryRequired() from exc


def inspect_windows_desktop_terminal_cleanup(confirmed,intent,*,disposition,authorized):
    """Admit the next exact private terminal receipt without requesting deletion."""
    return _windows_desktop_terminal_cleanup(confirmed,intent,disposition=disposition,
                                             authorized=authorized,advance=False)


def advance_windows_desktop_terminal_cleanup(confirmed,intent,*,disposition,authorized):
    """Remove at most one sealed private file; leave marker and receipts intact."""
    return _windows_desktop_terminal_cleanup(confirmed,intent,disposition=disposition,
                                             authorized=authorized,advance=True)


def advance_windows_desktop_terminal_directory_cleanup(confirmed,intent,*,disposition,authorized):
    """Remove at most one empty sealed directory, retaining all control receipts."""
    return _windows_desktop_terminal_cleanup(confirmed,intent,disposition=disposition,
                                             authorized=authorized,advance=True,directories=True)


def classify_windows_desktop_terminal_cleanup(confirmed,intent,*,disposition,authorized):
    """Identify a validated file/directory cleanup phase without guessing on errors."""
    return _windows_desktop_terminal_cleanup(confirmed,intent,disposition=disposition,
                                             authorized=authorized,advance=False,classify=True)


def _windows_desktop_terminal_cleanup(confirmed,intent,*,disposition,authorized,advance,
                                      directories=False,classify=False):
    from contextlib import ExitStack
    from .data_reset import Mode
    from .windows_reset_terminal import terminal_cleanup_inventory,_whole_leaves
    from .windows_security import (current_sid,hold_windows_history_purge_proof,
        hold_windows_history_custody,hold_windows_reset_transfer_manifest,
        hold_windows_reset_terminal,observe_windows_terminal_cleanup,_hold_windows_reset_evidence)
    try:
        with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True,"allow_backed_full":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent,rollback=disposition=="rollback")) as revalidate, ExitStack() as stack:
            owner=current_sid()
            def held(reader):
                return stack.enter_context(reader(confirmed.root,intent.id,intent.root_identity,owner))
            if revalidate() is not True:
                raise RecoveryRequired()
            terminal=held(hold_windows_reset_terminal)
            if confirmed.mode is Mode.FULL:
                from .windows_full_reset import _full_reset_sources_for_intent
                _full_reset_sources_for_intent(confirmed,intent)
                before_leaf,custody_leaf,_ = _whole_leaves(confirmed,intent)
                def full_receipt(leaf):
                    return stack.enter_context(_hold_windows_reset_evidence(
                        confirmed.root,leaf,intent.root_identity,owner))
                hraw,craw=full_receipt(before_leaf),full_receipt(custody_leaf)
            else:
                hraw=held(hold_windows_history_purge_proof) if confirmed.purge_files else None
                craw=held(hold_windows_history_custody) if confirmed.purge_files else None
            mraw=held(hold_windows_reset_transfer_manifest) if confirmed.mixed_databases else None
            if intent.backup and (not intent.partial_backup or confirmed.purge_files):
                from .windows_reset_terminal import _whole_proof
                proof,_=_whole_proof(confirmed,intent,owner,hraw,craw)
                _check_history_backup_binding(intent,revalidate,proof.records)
            inventory=terminal_cleanup_inventory(confirmed,intent,owner,history_raw=hraw,
                custody_raw=craw,mixed_raw=mraw,terminal_raw=terminal,disposition=disposition,partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))
            options=({"directories":True} if directories else {"classify":True} if classify else {})
            def observe():
                _check_terminal_retained_paths(confirmed)
                target=observe_windows_terminal_cleanup(confirmed,intent,owner,inventory,**options)
                if revalidate() is not True:
                    raise RecoveryRequired()
                return target
            target=observe()
            if observe()!=target:
                raise RecoveryRequired()
            if advance and target is not None:
                sequence=inventory.directories if directories else inventory.targets
                index=sequence.index(target)+1
                following=sequence[index] if index<len(sequence) else None
                def admit_delete():
                    _check_terminal_retained_paths(confirmed)
                    return revalidate() is True
                if observe_windows_terminal_cleanup(confirmed,intent,owner,inventory,
                          delete=target,authorized=admit_delete,**options)!=target or observe()!=following:
                    raise RecoveryRequired()
            return target
    except (OSError,ValueError) as exc:
        if isinstance(exc,RecoveryRequired):raise
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:raise
        raise RecoveryRequired() from None


def persist_windows_desktop_terminal_closeout(confirmed,intent,*,disposition,authorized):
    """Write, flush and read back a reconstitutable closeout, deleting nothing."""
    from contextlib import ExitStack
    from .windows_reset_terminal import (terminal_control_leaves,terminal_closeout_bytes,
                                         decode_terminal_closeout)
    from .windows_security import (current_sid,_hold_windows_reset_evidence,
                                   _write_held_desktop_reset_evidence,observe_windows_terminal_cleanup)
    with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True,"allow_backed_full":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent,rollback=disposition=="rollback")) as revalidate, ExitStack() as stack:
        try:
            owner=current_sid()
            def identity_payload(leaf):
                return stack.enter_context(_hold_windows_reset_evidence(
                    confirmed.root,leaf,intent.root_identity,owner,
                    inserting_child=True,include_identity=True))
            controls=tuple((name,*identity_payload(name)) for name in terminal_control_leaves(confirmed,intent))
            payload,inventory=terminal_closeout_bytes(confirmed,intent,owner,disposition,controls,partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))
            _check_backed_control_records(confirmed,intent,owner,controls,revalidate)
            def admit_write():
                _check_terminal_retained_paths(confirmed)
                return (revalidate() is True
                        and observe_windows_terminal_cleanup(confirmed,intent,owner,inventory,
                                                             directories=True) is None)
            if not admit_write():
                raise RecoveryRequired()
            leaf=".awqm-reset-closeout-"+intent.id
            new_id=_write_held_desktop_reset_evidence(confirmed.root,leaf,intent.root_identity,owner,
                                                     payload,authorized=admit_write)
            identity,stored=identity_payload(leaf)
            if (identity!=new_id or stored!=payload
                    or decode_terminal_closeout(stored,confirmed,intent,owner,disposition,partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))!=(controls,inventory)
                    or not admit_write()):
                raise RecoveryRequired()
            return new_id
        except (OSError,ValueError) as exc:
            if isinstance(exc,RecoveryRequired):raise
            raise RecoveryRequired() from None
        except Exception as exc:
            if type(getattr(exc,"winerror",None)) is not int:raise
            raise RecoveryRequired() from None


def advance_windows_desktop_terminal_control_cleanup(confirmed,intent,*,disposition,authorized):
    """Retire at most one original proof under the durable closeout and live marker."""
    from .windows_reset_terminal import decode_terminal_closeout
    from .windows_security import (current_sid,_hold_windows_reset_evidence,
        observe_windows_terminal_cleanup,observe_windows_terminal_control_cleanup)
    with read_windows_desktop_recovery_intent(confirmed,intent,authorized=authorized,**({"allow_backed_history":True,"allow_backed_full":True} if getattr(intent,"backup",False) else {}),**_partial_options(intent,rollback=disposition=="rollback")) as revalidate:
        try:
            owner=current_sid()
            leaf=".awqm-reset-closeout-"+intent.id
            with _hold_windows_reset_evidence(confirmed.root,leaf,intent.root_identity,owner,
                                              include_identity=True) as (identity,payload):
                controls,inventory=decode_terminal_closeout(payload,confirmed,intent,owner,disposition,partial_seal_raw=getattr(revalidate,"partial_seal_raw",None))
                _check_backed_control_records(confirmed,intent,owner,controls,revalidate)
                if identity in {row[1] for row in controls}:
                    raise RecoveryRequired()

                def still_closed():
                    _check_terminal_retained_paths(confirmed)
                    return (revalidate() is True
                            and observe_windows_terminal_cleanup(confirmed,intent,owner,inventory,
                                                                 directories=True) is None)

                def observe():
                    if not still_closed():
                        raise RecoveryRequired()
                    target=observe_windows_terminal_control_cleanup(confirmed,intent,owner,controls)
                    if revalidate() is not True:
                        raise RecoveryRequired()
                    return target

                target=observe()
                if observe()!=target:
                    raise RecoveryRequired()
                if target is not None:
                    sequence=tuple(row[0] for row in controls[:-1])
                    index=sequence.index(target)+1
                    following=sequence[index] if index<len(sequence) else None
                    if observe_windows_terminal_control_cleanup(confirmed,intent,owner,controls,
                            delete=target,authorized=still_closed)!=target or observe()!=following:
                        raise RecoveryRequired()
                return target
        except (OSError,ValueError) as exc:
            if isinstance(exc,RecoveryRequired):raise
            raise RecoveryRequired() from None
        except Exception as exc:
            if type(getattr(exc,"winerror",None)) is not int:raise
            raise RecoveryRequired() from None


def _check_backed_control_records(plan,intent,owner,controls,gate):
    if not intent.backup:
        return
    from .data_reset import Mode
    from .windows_reset_terminal import _whole_leaves, _whole_proof
    if intent.partial_backup:
        from .windows_reset_manifest import decode_windows_transfer
        from .windows_reset_terminal import _whole_paths
        by_name={row[0]:row[2] for row in controls}
        before,custody,_=_whole_leaves(plan,intent)
        if _whole_paths(plan):
            proof,_=_whole_proof(plan,intent,owner,by_name.get(before),by_name.get(custody))
            _check_history_backup_binding(intent,gate,proof.records)
        if plan.mixed_databases:
            mixed=decode_windows_transfer(by_name.get(".awqm-reset-transfer-"+intent.id),plan,intent,owner)
            _check_partial_group(intent,gate,tuple(row[:3] for row in mixed.records),plan.mixed_databases)
        return
    if plan.mode not in (Mode.HISTORY,Mode.FULL) or plan.mixed_databases:
        raise RecoveryRequired()
    before,custody,_ = _whole_leaves(plan,intent)
    if len(controls) < 2 or (controls[0][0],controls[1][0]) != (before,custody):
        raise RecoveryRequired()
    proof,_ = _whole_proof(plan,intent,owner,controls[0][2],controls[1][2])
    _check_history_backup_binding(intent,gate,proof.records)


def finish_windows_desktop_terminal_closeout(confirmed,intent,*,disposition,authorized):
    """Finalize the exact transaction; retain immutable closeout for crash recovery.

    The caller provides an approval predicate independent of opening the
    marker. Normal startup remains fenced solely by the marker; the private
    closeout is intentionally retained and never adopted for another intent.
    """
    from contextlib import ExitStack
    from .data_reset import Mode
    from .windows_reset_terminal import decode_terminal_closeout
    from .windows_security import (current_sid,_hold_windows_reset_evidence,
        observe_windows_terminal_cleanup,observe_windows_terminal_marker_completion)

    if (not _is_windows() or type(confirmed) is not ResetPlan or confirmed.scope!="desktop"
            or type(intent) is not PendingReset or intent.native is not True or intent.scope!="desktop"
            or intent.mode!=confirmed.mode or intent.plan_signature!=confirmed.signature
            or intent.target_count!=len(confirmed.purge_files)+len(confirmed.mixed_databases)
            or not callable(authorized) or authorized() is not True):
        raise RecoveryRequired()
    root=_root(confirmed.root,"desktop")
    owner=current_sid()
    if not owner or _native_scope_root("desktop")!=root:
        raise RecoveryRequired()
    with collection_lease(), settings_restore_guard(root,strict_global=True), ExitStack() as stack:
        try:
            def still_owner():
                return (authorized() is True and current_sid()==owner
                        and _native_scope_root("desktop")==root
                        and _desktop_scm_state() in ("stopped","missing"))
            if not still_owner():
                raise RecoveryRequired()
            gate=still_owner
            if intent.partial_backup:
                from .windows_partial_reset_seal import hold_private_partial_reset_seal
                from .windows_partial_reset_terminal import hold_partial_rollback_seal
                hold=hold_partial_rollback_seal if disposition=="rollback" else hold_private_partial_reset_seal
                raw,proof,held=stack.enter_context(hold(confirmed,intent,owner,authorized=still_owner,inserting_child=True))
                def gate():
                    return held() is True and still_owner()
                gate.partial_seal_raw=raw
                gate.partial_proof=proof
                gate.partial_plan=confirmed
            elif intent.backup:
                from .windows_reset_backup_seal import hold_windows_reset_backup_seal
                if confirmed.mode not in (Mode.HISTORY,Mode.FULL) or confirmed.mixed_databases:
                    raise RecoveryRequired()
                receipt,held=stack.enter_context(hold_windows_reset_backup_seal(
                    confirmed,intent,owner,authorized=still_owner,with_revalidate=True))
                def gate():
                    return held() is True and still_owner()
                gate.backup_receipt=receipt
            leaf=".awqm-reset-closeout-"+intent.id
            with _hold_windows_reset_evidence(root,leaf,intent.root_identity,owner,
                                               include_identity=True) as (identity,payload):
                controls,inventory=decode_terminal_closeout(payload,confirmed,intent,owner,disposition,partial_seal_raw=getattr(gate,"partial_seal_raw",None))
                _check_backed_control_records(confirmed,intent,owner,controls,gate)
                if identity in {row[1] for row in controls}:
                    raise RecoveryRequired()

                def still_closed():
                    _check_terminal_retained_paths(confirmed)
                    return (gate()
                            and observe_windows_terminal_cleanup(confirmed,intent,owner,inventory,
                                                                 directories=True) is None)

                if not still_closed():
                    raise RecoveryRequired()
                state=observe_windows_terminal_marker_completion(confirmed,intent,owner,controls,
                                                                 finish=True,authorized=still_closed)
                if (not still_closed() or observe_windows_terminal_marker_completion(
                        confirmed,intent,owner,controls)!="completed"):
                    raise RecoveryRequired()
                return "completed" if state=="ready" else "already_completed"
        except (OSError,ValueError) as exc:
            if isinstance(exc,RecoveryRequired):raise
            raise RecoveryRequired() from None
        except Exception as exc:
            if type(getattr(exc,"winerror",None)) is not int:raise
            raise RecoveryRequired() from None


def windows_closeout_marker_present(confirmed,intent):
    """Read dispatch hint only; both recovery branches reprove all native gates."""
    from .windows_security import current_sid,_hold_windows_reset_evidence
    from .uninstall_scope import RESET_MARKER

    if (not _is_windows() or type(confirmed) is not ResetPlan or confirmed.scope!="desktop"
            or type(intent) is not PendingReset or intent.native is not True or intent.scope!="desktop"
            or intent.mode!=confirmed.mode or intent.plan_signature!=confirmed.signature
            or intent.target_count!=len(confirmed.purge_files)+len(confirmed.mixed_databases)
            or _native_scope_root("desktop")!=_root(confirmed.root,"desktop")):
        raise RecoveryRequired()
    import pywintypes
    from winerror import ERROR_FILE_NOT_FOUND
    try:
        with _hold_windows_reset_evidence(confirmed.root,RESET_MARKER,intent.root_identity,current_sid()) as raw:
            if raw!=intent.bytes():
                raise RecoveryRequired()
            return True
    except pywintypes.error as exc:
        if exc.winerror==ERROR_FILE_NOT_FOUND:
            return False
        raise RecoveryRequired() from None
    except (OSError,ValueError):
        raise RecoveryRequired() from None
