"""Service transaction proof and one-use admission, without destructive routes.

The shared PendingReset/Windows original plan classifies HISTORY and FULL.
This module preserves the exact Service SCM/config/custody receipt after
configuration disappears. Native transfer and final ACL handoff remain
separate qualification gates; no live file may be moved by these objects.
"""
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
import json
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from .data_reset import StalePlan, Mode
from .data_reset_journal import PendingReset
from .service_reset_admission import Operation, ServiceScopeReview
from .service_reset_custody import ServiceScopeCustody
from .service_reset_seal import (ServiceRegistrationSeal, make_service_seal, decode_service_seal,
    _canonical, _custody_payload, _identity, _valid_text, _HEX)
from .uninstall_scope import _unique_fields
from .windows_reset_plan import encode_service_reset_plan, decode_service_reset_plan, _name_allowed

MAX_SERVICE_TRANSACTION_BYTES=8*1024*1024


def _configured_refs(cfg):
    return tuple(sorted({name for name in (path.relative_to(cfg.root).as_posix()
                         for path in (cfg.known_hosts,*(t.credential for t in cfg.targets)))
                         if not _name_allowed(name)}))


@dataclass(frozen=True, slots=True, repr=False)
class ServiceTransactionProof:
    intent: PendingReset = field(repr=False)
    seal: ServiceRegistrationSeal = field(repr=False)
    custody: ServiceScopeCustody = field(repr=False)
    original_plan: bytes = field(repr=False)
    service_refs: tuple = field(repr=False)
    backup_receipt: object = field(default=None,repr=False)

    @property
    def plan(self):
        return self.custody.review.plan

    def public(self):
        return {**self.plan.public(),"operation":self.seal.operation,
                "native_proof_prepared":True,"can_execute":False}

    def bytes(self):
        fields={"format":"awqm-service-transaction-1","intent":self.intent.bytes().decode("ascii"),
                "seal":self.seal.bytes().decode("ascii"),"original_plan":self.original_plan.decode("ascii"),
                "service_refs":self.service_refs,"custody":_custody_payload(self.custody)}
        if self.intent.backup:
            from .service_reset_backup_scope import encode_service_backup_receipt
            fields["format"]="awqm-service-transaction-2"
            fields["backup"]=encode_service_backup_receipt(self.backup_receipt)
        elif self.backup_receipt is not None:
            raise StalePlan("unexpected Service backup proof")
        raw=_canonical(fields)
        if len(raw)>MAX_SERVICE_TRANSACTION_BYTES:
            raise StalePlan("Service transaction proof exceeds bound")
        return raw


def _decode_custody(raw, review):
    if type(raw) is not dict or raw.keys()!={"directories","files"}:
        raise ValueError()
    dirs=raw["directories"]; files=raw["files"]
    if type(dirs) is not list or type(files) is not list:
        raise ValueError()
    directory_ids={}; seen=set(); directory_rows=[]; file_rows=[]
    def acl(value):
        if not _valid_text(value,_HEX):
            raise ValueError()
        return bytes.fromhex(value)
    for row in dirs:
        if type(row) is not list or len(row)!=3:
            raise ValueError()
        name,ident,dacl=row
        ident=_identity(ident)
        if (type(name) is not str or name in directory_ids or ident in seen or ident[0]!=review.ntfs_identity[0]
                or name and (name.startswith("/") or ".." in name.split("/") or "\\" in name)):
            raise ValueError()
        directory_ids[name]=ident; seen.add(ident)
        directory_rows.append((name,ident,acl(dacl)))
    if directory_ids.get("")!=review.ntfs_identity:
        raise ValueError()
    expected=dict(review.plan.identities)
    for row in files:
        if type(row) is not list or len(row)!=7:
            raise ValueError()
        name,parent,ident,size,modified,digest,dacl=row
        ident=_identity(ident); parent=_identity(parent)
        if (type(name) is not str or name not in expected or type(size) is not int or size!=expected[name][2]
                or parent!=directory_ids.get(name.rpartition("/")[0]) or ident in seen
                or ident[0]!=review.ntfs_identity[0] or not _valid_text(digest,_HEX)):
            raise ValueError()
        time=datetime.fromisoformat(modified)
        if time.utcoffset() is None:
            raise ValueError()
        seen.add(ident)
        file_rows.append((name,parent,(ident,size,time,digest),acl(dacl)))
    if tuple(row[0] for row in file_rows)!=tuple(name for name,_ in review.plan.identities):
        raise ValueError()
    return ServiceScopeCustody(review,tuple(directory_rows),tuple(file_rows))


def decode_transaction_proof(raw,root,intent,seal):
    """Reconstruct the exact original plan and custody without live config."""
    try:
        if (type(raw) is not bytes or not 0<len(raw)<=MAX_SERVICE_TRANSACTION_BYTES
                or type(intent) is not PendingReset or intent.scope!="service" or intent.native is not True
                or type(intent.backup) is not bool or type(seal) is not ServiceRegistrationSeal
                or intent.id!=seal.intent_id or intent.root_identity!=seal.root_identity
                or intent.mode.value!=seal.mode or intent.plan_signature!=seal.plan_signature):
            raise ValueError()
        decode_service_seal(seal.bytes(),expected_id=intent.id,expected_root=intent.root_identity,
                            expected_admin=seal.administrator_sid)
        row=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(row) is not dict or row.keys()!=({"format","intent","seal","original_plan","service_refs","custody"}|({"backup"} if intent.backup else set()))
                or row["format"]!=("awqm-service-transaction-2" if intent.backup else "awqm-service-transaction-1")
                or row["intent"]!=intent.bytes().decode("ascii")
                or row["seal"]!=seal.bytes().decode("ascii") or type(row["service_refs"]) is not list):
            raise ValueError()
        refs=tuple(row["service_refs"])
        original=row["original_plan"].encode("ascii")
        plan=decode_service_reset_plan(original,root,intent,seal.administrator_sid,service_refs=refs)
        if sha256(_canonical(row["custody"])).hexdigest()!=seal.custody_digest:
            raise ValueError()
        review=ServiceScopeReview(Operation(seal.operation),plan,seal.administrator_sid,seal.service_sid,
                                  seal.root_identity,bytes.fromhex(seal.config_digest))
        custody=_decode_custody(row["custody"],review)
        proof=ServiceTransactionProof(intent,seal,custody,original,refs)
        if intent.backup:
            from .service_reset_backup_scope import decode_service_backup_receipt
            base=_without_service_backup(proof)
            proof=replace(proof,backup_receipt=decode_service_backup_receipt(base,row["backup"]))
        if proof.bytes()!=raw:
            raise ValueError()
        return proof
    except Exception:
        raise StalePlan("Service transaction proof invalid or foreign") from None


def _without_service_backup(proof):
    intent=replace(proof.intent,backup=False)
    original=encode_service_reset_plan(proof.plan,intent,proof.seal.administrator_sid,
        stat_root=tuple(json.loads(proof.original_plan)["stat_root"]),service_refs=proof.service_refs)
    return replace(proof,intent=intent,original_plan=original,backup_receipt=None)


def bind_backed_service_transaction(proof,receipt):
    """Bind a verified snapshot to the same original proof; no native authority."""
    from .service_reset_backup_scope import validate_service_backup_receipt
    if type(proof) is not ServiceTransactionProof or proof.intent.backup:
        raise StalePlan("invalid Service backup binding")
    validate_service_backup_receipt(proof,receipt.review,receipt)
    intent=replace(proof.intent,backup=True)
    original=encode_service_reset_plan(proof.plan,intent,proof.seal.administrator_sid,
        stat_root=tuple(json.loads(proof.original_plan)["stat_root"]),service_refs=proof.service_refs)
    backed=replace(proof,intent=intent,original_plan=original,backup_receipt=receipt)
    return decode_transaction_proof(backed.bytes(),proof.plan.root,intent,proof.seal)


def build_transaction_proof(custody, registration, *, stat_root, service_refs, intent_id):
    if type(custody) is not ServiceScopeCustody:
        raise StalePlan("Service transaction custody unavailable")
    review=custody.review
    seal=make_service_seal(custody,registration,intent_id=intent_id)
    plan=review.plan
    intent=PendingReset(intent_id,"service",plan.mode,review.ntfs_identity,plan.signature,
                        len(plan.purge_files)+len(plan.mixed_databases),False,native=True)
    original=encode_service_reset_plan(plan,intent,review.administrator_sid,
                                       stat_root=stat_root,service_refs=service_refs)
    proof=ServiceTransactionProof(intent,seal,custody,original,service_refs)
    return decode_transaction_proof(proof.bytes(),plan.root,intent,seal)


class ServiceTransactionConsent:
    """One short-lived, single-use approval tied to the entire Service proof.

    It cannot execute anything. A native admission must independently verify
    the current administrator, Service state, root and custody again.
    """
    def __init__(self,*,clock=monotonic,ttl=180):
        if type(ttl) is not int or not 0<ttl<=180:
            raise StalePlan("invalid Service consent lifetime")
        self._lock=Lock()
        self._clock=clock
        self._ttl=ttl
        self._pending={}

    def issue(self,proof,*,admin,operation,mode,confirmed,backup):
        if (type(proof) is not ServiceTransactionProof or type(operation) is not Operation
                or type(mode) is not Mode or confirmed is not True or type(backup) is not bool
                or backup!=proof.intent.backup
                or proof.seal.administrator_sid!=admin or proof.seal.operation!=operation.value
                or proof.intent.mode is not mode):
            raise StalePlan("explicit Service transaction approval required")
        decode_transaction_proof(proof.bytes(),proof.plan.root,proof.intent,proof.seal)
        token=token_urlsafe(24)
        with self._lock:
            self._pending.clear()
            self._pending[token]=(proof,self._clock()+self._ttl)
        return token

    def consume(self,token,proof,*,admin,authorized):
        if type(token) is not str or len(token)!=32:
            raise StalePlan("Service approval unavailable")
        with self._lock:
            row=self._pending.pop(token,None)
        if (row is None or type(proof) is not ServiceTransactionProof
                or row[0]!=proof or row[1]<=self._clock() or proof.seal.administrator_sid!=admin
                or not callable(authorized) or authorized() is not True):
            raise StalePlan("Service approval unavailable or stale")
        return True


def _leaf(intent):
    return ".awqm-reset-service-transaction-"+intent.id


def _native_installed():
    from pathlib import Path
    from win32com.shell import shell,shellcon
    from .service_config import fixed_local
    return fixed_local(Path(shell.SHGetFolderPath(0,shellcon.CSIDL_PROGRAM_FILES,0,0))/"AWQM")


def _snapshot_under_guard(review, cfg, *, intent_id, installed, authorized):
    """Bound fresh native proof under the caller's existing Service locks."""
    from . import service_reset_admission as admission
    from .service_reset_custody import _capture_native
    from .service_reset_seal import read_registration
    from .data_reset import _identity as stat_identity, _preview_inventory
    from .data_reset_journal import _locked_source_versions
    from .service_config import load_config
    if (authorized() is not True or review.administrator_sid!=admission._inspect_admin()
            or cfg!=load_config(review.plan.root)
            or admission._config_binding(review.plan.root)!=review.configuration_binding
            or admission._protected_service_sid(cfg)!=review.service_sid
            or _preview_inventory(review.plan.root,"service",review.plan.mode,
                                  admission._service_inventory(cfg))!=review.plan):
        raise StalePlan("Service transaction scope changed")
    _locked_source_versions(review.plan.root,review.plan)
    state="stopped" if review.operation is Operation.RESET else "missing"
    registration=read_registration("AWQM",installed,review.service_sid,expected_state=state)
    custody=_capture_native(review,authorized=authorized)
    proof=build_transaction_proof(custody,registration,stat_root=stat_identity(review.plan.root)[:2],
                                  service_refs=_configured_refs(cfg),intent_id=intent_id)
    if (authorized() is not True or read_registration("AWQM",installed,review.service_sid,expected_state=state)!=registration
            or admission._config_binding(review.plan.root)!=review.configuration_binding
            or _preview_inventory(review.plan.root,"service",review.plan.mode,
                                  admission._service_inventory(cfg))!=review.plan):
        raise StalePlan("Service transaction scope changed")
    return proof


def review_native_service_transaction(review, *, authorized):
    """Read-only complete transaction proof; not a destructive consent."""
    from secrets import token_hex
    from . import service_reset_admission as admission
    from .service_config import load_config
    admission.revalidate_service_scope(review,authorized=authorized)
    cfg=load_config(review.plan.root)
    with admission._held_service(review.plan.root,review.operation,cfg) as checked:
        if checked()!=review.ntfs_identity:
            raise StalePlan("Service transaction root changed")
        return _snapshot_under_guard(review,cfg,intent_id=token_hex(16),installed=_native_installed(),
                                     authorized=authorized)


@dataclass(frozen=True, slots=True, repr=False)
class ServicePreparedReceipt:
    proof: ServiceTransactionProof = field(repr=False)
    marker_identity: tuple = field(repr=False)
    seal_identity: tuple = field(repr=False)
    transaction_identity: tuple = field(repr=False)

    def public(self):
        return {"scope":"service","prepared":True,"startup_fenced":True,"can_execute":False}


def _persist_native_preparation(proof, *, installed, consent, token, authorized, live_proof, backup_held=None):
    """Private marker + protected evidence write under caller-held native locks.

    Used only after a fresh complete proof and explicit one-use approval.
    It never moves or removes originals. A partial write leaves the marker
    in place. The application intentionally has no execution route.
    """
    from .data_reset_fence import require_startup_clear
    from .data_reset_journal import _locked_source_versions
    from .uninstall_scope import RESET_MARKER
    from .windows_security import (_write_private_reset_evidence,_hold_windows_reset_evidence,current_sid)
    from .service_reset_seal import _require_native_seal_root,_write_native_seal,verify_service_registration
    root=proof.plan.root; intent=proof.intent; owner=proof.seal.administrator_sid
    _require_native_seal_root(root,proof.seal.registration.name)
    if (type(consent) is not ServiceTransactionConsent or not callable(live_proof)
            or not callable(authorized) or authorized() is not True or current_sid()!=owner
            or live_proof()!=proof or (proof.intent.backup and
                    (not callable(backup_held) or backup_held() is not True))
            or not proof.intent.backup and backup_held is not None):
        raise StalePlan("Service preparation not admitted")
    consent.consume(token,proof,admin=owner,authorized=authorized)
    require_startup_clear(root)
    # Serialize/validate every receipt before making the first fence write.
    payload=proof.bytes()
    decode_transaction_proof(payload,root,intent,proof.seal)
    def guarded():
        from .data_reset import _identity as stat_identity
        from .service_reset_admission import _config_binding
        from .uninstall_scope import owned_file
        if (authorized() is not True or current_sid()!=owner
                or proof.intent.backup and backup_held() is not True
                or _config_binding(root).hex()!=proof.seal.config_digest):
            return False
        for name,expected in proof.plan.identities:
            path=owned_file(root,name)
            if path is None or stat_identity(path)!=expected:
                return False
        _locked_source_versions(root,proof.plan)
        return verify_service_registration(proof.seal,installed,current_admin=owner)
    if guarded() is not True:
        raise StalePlan("Service preparation authorization changed")
    marker_id=_write_private_reset_evidence(root,RESET_MARKER,intent.root_identity,owner,
                                            intent.bytes(),authorized=guarded)
    def fenced():
        if guarded() is not True:
            return False
        with _hold_windows_reset_evidence(root,RESET_MARKER,intent.root_identity,owner,
                                           include_identity=True) as marker:
            return marker==(marker_id,intent.bytes())
    if fenced() is not True:
        raise StalePlan("Service preparation marker not verified")
    seal_id=_write_native_seal(root,proof.seal,authorized=fenced)
    tx_id=_write_private_reset_evidence(root,_leaf(intent),intent.root_identity,owner,payload,
                                       authorized=fenced)
    if len({marker_id,seal_id,tx_id,intent.root_identity})!=4 or fenced() is not True:
        raise StalePlan("Service preparation evidence identity changed")
    loaded=_read_native_preparation(root,installed,operation_id=intent.id,root_identity=intent.root_identity,
                                    owner=owner,registration_name=proof.seal.registration.name,
                                    authorized=authorized)
    if loaded!=ServicePreparedReceipt(proof,marker_id,seal_id,tx_id):
        raise StalePlan("Service preparation readback differs")
    return loaded


def _read_native_preparation(root,installed,*,operation_id,root_identity,owner,registration_name,authorized):
    """Inspect exact protected marker and receipt under caller-held recovery locks."""
    from contextlib import ExitStack
    from .data_reset_journal import _decode_bound
    from .uninstall_scope import RESET_MARKER
    from .windows_security import _hold_windows_reset_evidence,current_sid
    from .service_reset_seal import _require_native_seal_root,verify_service_registration,_ID
    _require_native_seal_root(root,registration_name)
    from .service_reset_admission import require_default_service_storage
    require_default_service_storage(root)
    if (not _valid_text(operation_id,_ID) or not callable(authorized) or authorized() is not True
            or current_sid()!=owner):
        raise StalePlan("Service recovery authorization missing")
    def hold(stack,leaf):
        return stack.enter_context(_hold_windows_reset_evidence(root,leaf,root_identity,owner,
                                                               include_identity=True))
    with ExitStack() as stack:
        marker_id,marker=hold(stack,RESET_MARKER)
        intent=_decode_bound(marker,"service",root_identity,native=True)
        if intent.id!=operation_id:
            raise StalePlan("Service marker belongs to another operation")
        seal_id,raw_seal=hold(stack,".awqm-reset-service-seal-"+intent.id)
        seal=decode_service_seal(raw_seal,expected_id=intent.id,expected_root=root_identity,expected_admin=owner)
        if seal.registration.name!=registration_name:
            raise StalePlan("Service registration mismatch")
        tx_id,payload=hold(stack,_leaf(intent))
        proof=decode_transaction_proof(payload,root,intent,seal)
        if (len({marker_id,seal_id,tx_id,root_identity})!=4 or authorized() is not True
                or current_sid()!=owner or verify_service_registration(seal,installed,current_admin=owner) is not True):
            raise StalePlan("Service recovery proof changed")
        return ServicePreparedReceipt(proof,marker_id,seal_id,tx_id)


def load_native_service_preparation(*,operation_id,disposition,authorize):
    """Fresh admin read-only recovery independent of removable service.json.

    The runtime/machine/control gates are held while protected evidence and
    current sealed registration are checked. No recovery transfer is admitted.
    """
    from . import service_reset_admission as admission
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .service_runtime import exclusive
    from .windows_security import _hold_approved_reset_root
    if disposition not in ("commit","rollback") or not callable(authorize) or authorize(operation_id,disposition) is not True:
        raise StalePlan("Service recovery consent required")
    root=admission._native_service_root()
    owner=admission._inspect_admin()
    def authorized():
        return (authorize(operation_id,disposition) is True and admission._inspect_admin()==owner
                and admission._native_service_root()==root)
    with exclusive(root),collection_lease(),settings_restore_guard(root,strict_global=True):
        with _hold_approved_reset_root(root) as (_,held):
            return _read_native_preparation(root,_native_installed(),operation_id=operation_id,
                root_identity=held.identity,owner=owner,registration_name="AWQM",authorized=authorized)


def _arm_reviewed_service_preparation(proof, consent, token, *, authorized):
    """Private backend admission, not an application route.

    The administrator must already have stopped and drained this Service.
    Writer/runtime/control locks prevent concurrent collectors. Until native
    transfer, rollback, and ACL restoration qualify, no application code may
    invoke this preparation backend on a live Service.
    """
    from . import service_reset_admission as admission
    from .service_config import load_config
    if (type(proof) is not ServiceTransactionProof or proof.seal.registration.name!="AWQM"
            or proof.plan.root!=admission._native_service_root()):
        raise StalePlan("Service transaction scope not admitted")
    review=proof.custody.review
    admission.revalidate_service_scope(review,authorized=authorized)
    cfg=load_config(proof.plan.root)
    installed=_native_installed()
    with admission._held_service(proof.plan.root,review.operation,cfg,inserting_child=True) as checked:
        def admitted():
            return authorized() is True and checked()==review.ntfs_identity
        # Reject inherited ACLs before creating the startup fence. The
        # bounded native transfer backend has not qualified restoring those.
        from .service_reset_transfer import _protected_acl
        for name in (*proof.plan.purge_files,*proof.plan.mixed_databases):
            _protected_acl(proof.plan.root/name)
        def live():
            fresh=_snapshot_under_guard(review,cfg,intent_id=proof.intent.id,installed=installed,authorized=admitted)
            return bind_backed_service_transaction(fresh,proof.backup_receipt) if proof.intent.backup else fresh
        if proof.intent.backup:
            from .service_reset_backup_native import hold_prearm_service_backup_locked
            with hold_prearm_service_backup_locked(proof,authorized=admitted) as held:
                return _persist_native_preparation(proof,installed=installed,consent=consent,token=token,
                    authorized=admitted,live_proof=live,backup_held=held)
        return _persist_native_preparation(proof,installed=installed,consent=consent,token=token,
            authorized=admitted,live_proof=live)
