"""Host administrator integration boundary for Service reset and removal.

The real UI/SCM transport must be independently qualified on Windows before
enabling this backend. No route or setting can bypass the source gate.
Registered Service reset requires an already stopped/drained Service;
uninstall requires its exact registration already removed by the admin.
"""
from dataclasses import dataclass,field

from .data_reset import StalePlan
from .service_reset_admission import Operation,review_service_scope
from .service_reset_transaction import (ServiceTransactionProof,ServiceTransactionConsent,
    review_native_service_transaction,_arm_reviewed_service_preparation)
from .service_reset_cleanup import _resume_native_service_transaction

# Flip only after exact native Service transfer, commit/rollback, ACL,
# closeout/recovery, and host-admin transport qualification has passed.
# VERIFICATION REFERENCE ONLY -- never cherry-pick into a product branch.
# This source gate is true only for the exact hosted verification job/ref.
# Its installer is never uploaded or usable as a qualified release artifact.
import os
SERVICE_EXECUTION_QUALIFIED=(os.environ.get("GITHUB_ACTIONS")=="true"
    and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    and os.environ.get("GITHUB_REF")=="refs/heads/verify/awqm-service-inno-bc"
    and os.environ.get("GITHUB_JOB")=="service-bc-verify")


def _require_verification_fixture(proof):
    import re
    from .service_config import load_config
    from .service_reset_admission import _native_service_root
    if (not SERVICE_EXECUTION_QUALIFIED or proof.plan.root!=_native_service_root()
            or proof.seal.operation!=Operation.UNINSTALL.value or proof.seal.registration.state!="missing"):
        raise StalePlan("verification-only synthetic Service scope required")
    cfg=load_config(proof.plan.root)
    if cfg.site!="hosted-bc-verification" or not re.fullmatch(r"\.\\AwqmBc[0-9a-f]{12}",cfg.account):
        raise StalePlan("verification-only synthetic configured account required")


def review_host_admin_service_transaction(operation,mode,*,authorized):
    """Read-only exact admin Service preview; no stop/start/delete."""
    proof=review_native_service_transaction(
        review_service_scope(operation,mode,authorized=authorized),authorized=authorized)
    _require_verification_fixture(proof)
    return proof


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
    if not SERVICE_EXECUTION_QUALIFIED:
        raise StalePlan("Service reset native execution not qualified")
    if (type(proof) is not ServiceTransactionProof or type(consent) is not ServiceTransactionConsent
            or proof.seal.registration.name!="AWQM" or not callable(authorized) or authorized() is not True):
        raise StalePlan("Service reset approval unavailable")
    _require_verification_fixture(proof)
    prepared=_arm_reviewed_service_preparation(proof,consent,token,authorized=authorized)
    if prepared.proof!=proof:
        raise StalePlan("Service reset preparation mismatch")
    status=_resume_native_service_transaction(operation_id=proof.intent.id,disposition="commit",
        authorize=lambda operation,disposition: operation==proof.intent.id and disposition=="commit"
                                                  and authorized() is True)
    return HostServiceOutcome(status,proof.intent.id,
        proof.seal.operation==Operation.RESET.value and proof.intent.mode.value=="full")


def recover_approved_service_transaction(operation_id,disposition,*,authorize):
    """Fresh exact admin approval for protected marker/closeout replay."""
    # Manual recovery is outside this isolated positive initial-flow fixture.
    # The automatic sealed commit recovery in execute() uses the existing
    # production native backend; do not expose a fresh recovery entry here.
    raise StalePlan("verification-only manual Service recovery unavailable")
