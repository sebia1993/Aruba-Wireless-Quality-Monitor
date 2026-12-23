"""Read-only backup coverage and destination review for local Desktop reset.

This controller may queue one separately approved backup-only copy. It has
no reset, deletion, cleanup, publication or restart capability.
"""
from dataclasses import dataclass
from pathlib import PureWindowsPath
import re
from threading import Lock, Thread
from secrets import token_urlsafe
from time import monotonic

from .data_reset import ResetPlan, StalePlan
from .data_reset_fence import RecoveryRequired
from .reset_backup_logical import review_reset_backup_coverage
from .windows_reset_backup import (WindowsResetBackupReceipt, WindowsResetBackupReview,
    create_windows_desktop_reset_backup, review_windows_desktop_reset_backup,
    verify_windows_desktop_reset_backup)

_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z")


def parse_local_destination(value):
    if (type(value) is not str or not 4<=len(value)<=260 or value!=value.strip()
            or not re.match(r"^[A-Za-z]:\\",value)):
        raise RecoveryRequired()
    segments=value[3:].split("\\")
    if not 2<=len(segments)<=31 or any(
        not part or part in (".","..") or part.endswith((" ",".")) or _RESERVED.fullmatch(part)
        or any(ord(ch)<32 or ch in '/<>:"|?*' for ch in part) for part in segments
    ):
        raise RecoveryRequired()
    return PureWindowsPath(value)


@dataclass(frozen=True,slots=True,repr=False)
class _Offer:
    owner: str
    reset_receipt: str
    consent: str
    native: WindowsResetBackupReview
    plan: ResetPlan
    deadline: float


@dataclass(frozen=True,slots=True,repr=False)
class _VerifiedBackup:
    offer: _Offer
    job: str
    receipt: WindowsResetBackupReceipt
    deadline: float


class DesktopResetBackupReview:
    def __init__(self, *, probe=review_windows_desktop_reset_backup,
                 writer=create_windows_desktop_reset_backup, verify=verify_windows_desktop_reset_backup,
                 clock=monotonic):
        self._probe=probe
        self._clock=clock
        self._writer=writer
        self._verify=verify
        self._pending_proof=None
        self._verified=None
        self._partial_verified=None
        self._job=None
        self._job_thread=None
        self._lock=Lock()
        self._offer=None

    @staticmethod
    def _key(owner, receipt):
        if type(owner) is not str or not owner or type(receipt) is not str or len(receipt)!=32:
            raise StalePlan("reset backup review no longer applies")

    def review(self, plan, destination, *, owner, reset_receipt, authorized, partial=False):
        self._key(owner,reset_receipt)
        if not callable(authorized) or authorized() is not True:
            raise StalePlan("reset backup review no longer applies")
        coverage=review_reset_backup_coverage(plan)
        with self._lock:
            self._clear(owner)
            if self._verified is not None and self._verified.offer.owner==owner:
                self._verified=None
            if self._partial_verified is not None and self._partial_verified.offer.owner==owner:
                self._partial_verified=None
            if self._pending_proof is not None and self._pending_proof[0]==owner:
                self._pending_proof=None
            result={"coverage":coverage.public(),"destination_verified":False,"can_queue":False}
            excluded = bool(coverage.omissions)
            if type(partial) is not bool or not coverage.selected or partial != excluded:
                return {**result,"backup_hold":"unsupported_coverage"}
            options = {"partial_coverage":coverage} if partial else {}
            native=self._probe(plan,destination,authorized=authorized,**options)
            if (type(native) is not WindowsResetBackupReview or native.plan_signature!=plan.signature
                    or native.destination!=destination or native.partial_coverage!=options.get("partial_coverage")
                    or authorized() is not True):
                raise RecoveryRequired()
            # Stage only from verified source/destination. The actual user
            # acknowledgement happens in acknowledge(), never by routing here.
            token=token_urlsafe(24)
            self._offer=_Offer(owner,reset_receipt,token,native,plan,self._clock()+90)
            return {**result,"destination_verified":True,"backup_receipt":token,"can_backup_only":True,
                    "backup_hold":"transaction_not_connected"}

    def _take(self, plan, owner, reset_receipt, backup_receipt, acknowledged, authorized, partial_acknowledged=False):
        self._key(owner,reset_receipt)
        if acknowledged is not True or not callable(authorized) or authorized() is not True:
            raise StalePlan("reset backup acknowledgement required")
        offer=self._offer
        if (offer is None or (offer.owner,offer.reset_receipt,offer.consent)!=(owner,reset_receipt,backup_receipt)
                or offer.plan!=plan or offer.deadline<=self._clock()):
            raise StalePlan("reset backup review no longer applies")
        partial=offer.native.partial_coverage
        if type(partial_acknowledged) is not bool or partial_acknowledged!=(partial is not None):
            raise StalePlan("partial backup acknowledgement required")
        self._offer=None
        options={"partial_coverage":partial} if partial is not None else {}
        fresh=self._probe(plan,offer.native.destination,authorized=authorized,**options)
        if (type(fresh) is not WindowsResetBackupReview or fresh.plan_signature!=offer.native.plan_signature
                or fresh.owner!=offer.native.owner or fresh.root!=offer.native.root
                or fresh.destination!=offer.native.destination
                or fresh.destination_identity!=offer.native.destination_identity
                or fresh.partial_coverage!=partial
                or authorized() is not True):
            raise StalePlan("reset backup destination changed")
        return offer

    def acknowledge(self, plan, *, owner, reset_receipt, backup_receipt, acknowledged, authorized, partial_acknowledged=False):
        with self._lock:
            self._take(plan,owner,reset_receipt,backup_receipt,acknowledged,authorized,partial_acknowledged)
        return {"state":"approved_not_queued","can_queue":False}

    def queue_backup_only(self, plan, *, owner, reset_receipt, backup_receipt, acknowledged, authorized, partial_acknowledged=False):
        """Queue only backup creation; exact one-use review and no retry."""
        with self._lock:
            if self._job is not None and self._job[2]["state"]=="running":
                raise StalePlan("a backup is already running")
            offer=self._take(plan,owner,reset_receipt,backup_receipt,acknowledged,authorized,partial_acknowledged)
            job=token_urlsafe(24)
            self._job=(owner,job,{"state":"running","reset_queued":False})
            self._pending_proof=(owner,reset_receipt,job)
            self._verified=None
            self._partial_verified=None

            def alive():
                return authorized() is True

            def run():
                result={"state":"failed","reset_queued":False}
                verified=None
                try:
                    if alive():
                        got=self._writer(offer.plan,offer.native,authorized=alive)
                        if (type(got) is WindowsResetBackupReceipt and got.review==offer.native
                                and len(got.rows)==len(review_reset_backup_coverage(offer.plan).selected)
                                and alive()):
                            verified=got
                            result={"state":"verified" if offer.native.partial_coverage is None else "verified_partial","reset_queued":False,
                                    "snapshot_folder":"AWQM-reset-"+offer.native.snapshot_id}
                except Exception as exc:
                    # Verifier-only categorical stages. Never disclose paths,
                    # tokens, messages, original content or owner identity.
                    from .windows_reset_backup import _NATIVE_BACKUP_STAGE
                    result["diagnostic"]={"stage":_NATIVE_BACKUP_STAGE.get(),
                        "error_kind":type(exc).__name__ if type(exc).__name__ in
                        ("RecoveryRequired","StalePlan","CollectionBusy","OSError","ValueError","TypeError","error","ResetAdmissionFailure") else "other"}
                    winerror=getattr(exc,"winerror",None)
                    if winerror in (2,3,5,32,33,80,183):result["diagnostic"]["winerror"]=winerror
                finally:
                    with self._lock:
                        if self._pending_proof==(owner,reset_receipt,job):
                            self._pending_proof=None
                            if verified is not None:
                                proof=_VerifiedBackup(offer,job,verified,self._clock()+90)
                                if offer.native.partial_coverage is None:
                                    self._verified=proof
                                else:
                                    self._partial_verified=proof
                        self._job=(owner,job,result)

            thread=Thread(target=run,daemon=True,name="awqm-reset-backup-only")
            self._job_thread=thread
            try:
                thread.start()
            except RuntimeError:
                self._job=(owner,job,{"state":"failed","reset_queued":False})
                self._pending_proof=None
                raise RecoveryRequired() from None
            return {"state":"running","job":job,"reset_queued":False}

    def _take_verified_backup(self, plan, *, owner, reset_receipt, job, final_confirmed, authorized):
        self._key(owner,reset_receipt)
        self._key(owner,job)
        if final_confirmed is not True or not callable(authorized) or authorized() is not True:
            raise StalePlan("reset backup final confirmation required")
        with self._lock:
            proof=self._verified
            if (proof is None or proof.deadline<=self._clock() or proof.offer.plan!=plan
                    or (proof.offer.owner,proof.offer.reset_receipt,proof.job)!=(owner,reset_receipt,job)):
                raise StalePlan("verified reset backup no longer applies")
            self._verified=None  # Even a failed recheck must spend the exact proof.
        coverage=review_reset_backup_coverage(plan)
        if (not coverage.selected or coverage.omissions
                or proof.receipt.review!=proof.offer.native
                or len(proof.receipt.rows)!=len(coverage.selected) or authorized() is not True):
            raise RecoveryRequired()
        return proof

    def consume_verified_backup(self, plan, *, owner, reset_receipt, job, final_confirmed, authorized):
        """Return live reverified evidence without granting reset permission."""
        proof = self._take_verified_backup(plan,owner=owner,reset_receipt=reset_receipt,job=job,
                                           final_confirmed=final_confirmed,authorized=authorized)
        if (self._verify(plan,proof.offer.native,proof.receipt,authorized=authorized)!=proof.receipt
                or authorized() is not True):
            raise RecoveryRequired()
        return proof.receipt

    def take_verified_for_drained_handoff(self, plan, *, owner, reset_receipt, job, final_confirmed, authorized):
        """Consume only memory evidence; the drained native runner reopens all proof."""
        return self._take_verified_backup(plan,owner=owner,reset_receipt=reset_receipt,job=job,
                                          final_confirmed=final_confirmed,authorized=authorized).receipt

    def take_verified_partial_for_prearm(self,plan,*,owner,reset_receipt,job,
                                         final_confirmed,final_omissions_confirmed,authorized):
        """Spend exact V2 final approval once; no public route/queue authority.

        The prior separately approved copy is never a V1 reset receipt.
        Native prearm must independently recheck the full original custody
        and hold the private seal and selected external copy.
        """
        from .windows_partial_reset_seal import PartialResetPreparation,bind_partial_reset_consent
        self._key(owner,reset_receipt)
        self._key(owner,job)
        if (final_confirmed is not True or final_omissions_confirmed is not True
                or not callable(authorized) or authorized() is not True):
            raise StalePlan("partial backup final confirmation required")
        with self._lock:
            proof=self._partial_verified
            if (proof is None or proof.deadline<=self._clock() or proof.offer.plan!=plan
                    or (proof.offer.owner,proof.offer.reset_receipt,proof.job)!=(owner,reset_receipt,job)):
                raise StalePlan("verified partial backup no longer applies")
            self._partial_verified=None
        coverage=review_reset_backup_coverage(plan)
        if (proof.receipt.review!=proof.offer.native
                or proof.receipt.review.partial_coverage!=coverage or not coverage.selected
                or not (coverage.omissions)
                or len(proof.receipt.rows)!=len(coverage.selected)
                or authorized() is not True):
            raise RecoveryRequired()
        # Final admission is spent even if this exact readback fails.
        if (self._verify(plan,proof.offer.native,proof.receipt,authorized=authorized)!=proof.receipt
                or authorized() is not True):
            raise RecoveryRequired()
        approval=bind_partial_reset_consent(plan,proof.receipt,owner_session=owner,
            reset_receipt=reset_receipt,job=job,partial_acknowledged=True,final_confirmed=True)
        return PartialResetPreparation(proof.receipt,approval)

    def running(self):
        with self._lock:
            return self._job is not None and self._job[2]["state"]=="running"

    def status(self, owner, job):
        self._key(owner,job)
        with self._lock:
            if self._job is None or self._job[:2]!=(owner,job):
                raise StalePlan("reset backup status no longer applies")
            return dict(self._job[2])

    def _clear(self,owner):
        if self._offer is None or self._offer.owner!=owner:
            return False
        self._offer=None
        return True

    def cancel(self, owner, reset_receipt):
        with self._lock:
            cancelled=False
            if self._offer is not None and self._offer.reset_receipt==reset_receipt:
                cancelled=self._clear(owner)
            if self._pending_proof is not None and self._pending_proof[:2]==(owner,reset_receipt):
                self._pending_proof=None
                cancelled=True
            proof=self._verified
            if proof is not None and (proof.offer.owner,proof.offer.reset_receipt)==(owner,reset_receipt):
                self._verified=None
                cancelled=True
            proof=self._partial_verified
            if proof is not None and (proof.offer.owner,proof.offer.reset_receipt)==(owner,reset_receipt):
                self._partial_verified=None
                cancelled=True
            return cancelled
