"""Host administrator integration boundary for Service reset and removal.

The real UI/SCM transport must be independently qualified on Windows before
enabling this backend. No route or setting can bypass the source gate.
Registered Service reset requires an already stopped/drained Service;
uninstall requires its exact registration already removed by the admin.
"""
from dataclasses import dataclass,field

from .data_reset import Mode,StalePlan
from .service_reset_admission import Operation,review_service_scope
from .service_reset_transaction import (ServiceTransactionProof,ServiceTransactionConsent,
    review_native_service_transaction,_arm_reviewed_service_preparation)
from .service_reset_cleanup import _resume_native_service_transaction

# Exact operation-specific source qualification. Do not use a runtime flag,
# environment override, or a single gate that silently activates additional
# destructive scenarios. Actual hosted protected-ACL evidence:
# 819 Inno B/C no-backup; 825/830 explicit UNINSTALL recovery;
# 832 installed registered-manager HISTORY and FULL no-backup;
# 837 explicit registered-manager HISTORY commit/FULL rollback no-backup;
# 854 backed Inno B/C; 855 backed registered RESET B/C;
# 856 backed Inno recovery and 857 backed registered RESET recovery.
UNINSTALL_NO_BACKUP_QUALIFIED=True
REGISTERED_RESET_NO_BACKUP_QUALIFIED=True
UNINSTALL_NO_BACKUP_RECOVERY_QUALIFIED=True
REGISTERED_RESET_NO_BACKUP_RECOVERY_QUALIFIED=True
UNINSTALL_BACKUP_QUALIFIED=True
REGISTERED_RESET_BACKUP_QUALIFIED=True
UNINSTALL_BACKUP_RECOVERY_QUALIFIED=True
REGISTERED_RESET_BACKUP_RECOVERY_QUALIFIED=True


def execution_qualified(operation,mode,*,backup=False):
    if type(operation) is not Operation or type(mode) is not Mode or type(backup) is not bool:
        return False
    if mode not in (Mode.HISTORY,Mode.FULL):return False
    if operation is Operation.UNINSTALL:
        return UNINSTALL_BACKUP_QUALIFIED if backup else UNINSTALL_NO_BACKUP_QUALIFIED
    if operation is Operation.RESET:
        return REGISTERED_RESET_BACKUP_QUALIFIED if backup else REGISTERED_RESET_NO_BACKUP_QUALIFIED
    return False


def recovery_dispositions(operation,mode,*,backup,allowed):
    if (type(operation) is not Operation or type(mode) is not Mode or mode not in (Mode.HISTORY,Mode.FULL)
            or type(backup) is not bool or type(allowed) is not tuple
            or not allowed or any(type(value) is not str or value not in ("commit","rollback") for value in allowed)
            or len(allowed)!=len(set(allowed))):
        return ()
    if operation is Operation.UNINSTALL:
        qualified=UNINSTALL_BACKUP_RECOVERY_QUALIFIED if backup else UNINSTALL_NO_BACKUP_RECOVERY_QUALIFIED
    elif operation is Operation.RESET:
        qualified=REGISTERED_RESET_BACKUP_RECOVERY_QUALIFIED if backup else REGISTERED_RESET_NO_BACKUP_RECOVERY_QUALIFIED
    else:return ()
    return allowed if qualified else ()


def _proof_scope(proof):
    if type(proof) is not ServiceTransactionProof:return None
    try:
        op=Operation(proof.seal.operation)
        expected="stopped" if op is Operation.RESET else "missing"
        if (proof.plan.scope!="service" or proof.plan.mode is not proof.intent.mode
            or proof.seal.registration.name!="AWQM" or proof.seal.registration.state!=expected):
            return None
        return op,proof.intent.mode,proof.intent.backup
    except (ValueError,TypeError,AttributeError):
        return None


def _execution_proof_qualified(proof):
    scope=_proof_scope(proof)
    return scope is not None and execution_qualified(scope[0],scope[1],backup=scope[2])


def _recovery_proof_qualified(proof,disposition):
    scope=_proof_scope(proof)
    return scope is not None and disposition in recovery_dispositions(scope[0],scope[1],
        backup=scope[2],allowed=(disposition,))


def review_host_admin_service_transaction(operation,mode,*,authorized):
    """Read-only exact admin Service preview; no stop/start/delete."""
    return review_native_service_transaction(
        review_service_scope(operation,mode,authorized=authorized),authorized=authorized)


@dataclass(frozen=True,slots=True,repr=False)
class HostServiceOutcome:
    status: str
    operation_id: str=field(repr=False)
    requires_service_reconfiguration: bool
    service_collection_started: bool=False


def execute_approved_service_transaction(proof,consent,token,*,authorized):
    """Fail closed before opening native reset gates until qualified.

    Future host admin UI must provide a local, exact consent predicate;
    already-stopped Service and original plan are reverified inside arming.
    No automatic Service restart is performed.
    """
    if not _execution_proof_qualified(proof):
        raise StalePlan("Service reset native execution not qualified")
    if (type(proof) is not ServiceTransactionProof or type(consent) is not ServiceTransactionConsent
            or proof.seal.registration.name!="AWQM" or not callable(authorized) or authorized() is not True):
        raise StalePlan("Service reset approval unavailable")
    prepared=_arm_reviewed_service_preparation(proof,consent,token,authorized=authorized)
    if prepared.proof!=proof:
        raise StalePlan("Service reset preparation mismatch")
    status=_resume_native_service_transaction(operation_id=proof.intent.id,disposition="commit",
        authorize=lambda operation,disposition: operation==proof.intent.id and disposition=="commit"
                                                  and authorized() is True,
        permit=lambda decoded:decoded==proof and _execution_proof_qualified(decoded))
    return HostServiceOutcome(status,proof.intent.id,
        proof.seal.operation==Operation.RESET.value and proof.intent.mode.value=="full")


def recover_approved_service_transaction(operation_id,disposition,*,authorize):
    """Fresh exact admin approval for protected marker/closeout replay."""
    if not callable(authorize) or authorize(operation_id,disposition) is not True:
        raise StalePlan("Service recovery approval unavailable")
    return _resume_native_service_transaction(operation_id=operation_id,disposition=disposition,
                                               authorize=authorize,
                                               permit=lambda proof:_recovery_proof_qualified(proof,disposition))
