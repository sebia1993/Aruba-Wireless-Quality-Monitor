"""Read-only Service custody evidence. No marker, move, deletion or route."""
from contextlib import ExitStack
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from .data_reset import StalePlan, _identity, _preview_inventory
from .service_config import load_config
from . import service_reset_admission as admission
from .uninstall_scope import owned_file
from .windows_security import (_hold_approved_reset_root, _hold_reset_handle,
                               _read_reset_content_receipt)

_MAX_FILES = 10000
_MAX_BYTES = 16 * 1024**3


@dataclass(frozen=True, slots=True, repr=False)
class ServiceScopeCustody:
    review: admission.ServiceScopeReview = field(repr=False)
    directory_proofs: tuple = field(repr=False)
    file_proofs: tuple = field(repr=False)

    def public(self):
        # Evidence is deliberately advisory after the read handles close.
        return {"verified_file_count": len(self.file_proofs),
                "verified_directory_count": len(self.directory_proofs),
                "can_execute": False}


def _acl_proof(path, service_sid):
    """Read exact owner and ACL while the caller holds the protected path.

    The proof covers the existing Service ACL (not Desktop stage ACLs).
    Denied access or unfamiliar grants reject the entire review. Actual
    ACL preservation under native rename/restore remains a separate gate.
    """
    import win32security as security
    sd = security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
    owner = security.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner())
    allowed = {service_sid, "S-1-5-18", "S-1-5-32-544"}
    acl = sd.GetSecurityDescriptorDacl()
    if owner not in allowed or acl is None:
        raise StalePlan("unexpected protected Service ACL")
    entries=[]
    for i in range(acl.GetAceCount()):
        ace = acl.GetAce(i)
        if len(ace) != 3 or len(ace[0]) != 2 or ace[0][0] not in (0,1):
            raise StalePlan("unverified Service ACL entry")
        kind, flags = ace[0]
        sid = security.ConvertSidToStringSid(ace[2])
        if kind == 0 and sid not in allowed and not (sid == "S-1-3-0" and flags & 8):
            raise StalePlan("unexpected Service ACL grant")
        entries.append((kind,flags,ace[1],sid))
    # Hash only in-memory evidence; never return raw ACL identities publicly.
    return sha256(repr((owner,sd.GetSecurityDescriptorControl(),tuple(entries))).encode("utf-8")).digest()


def _capture_native(review, *, authorized):
    plan = review.plan
    entries = plan.identities
    if (type(review) is not admission.ServiceScopeReview or plan.scope != "service"
            or not callable(authorized) or authorized() is not True
            or not 0 < len(entries) <= _MAX_FILES
            or len(dict(entries)) != len(entries)
            or any(not 0 <= metadata[2] <= _MAX_BYTES for _, metadata in entries)
            or sum(metadata[2] for _,metadata in entries) > _MAX_BYTES):
        raise StalePlan("Service custody scope unavailable")
    with ExitStack() as held:
        path, root_object = held.enter_context(_hold_approved_reset_root(plan.root))
        root = Path(path)
        if root != plan.root or root_object.identity != review.ntfs_identity:
            raise StalePlan("Service custody root changed")
        volume = root_object.identity[0]
        seen = {root_object.identity}
        directories = {"": (root_object, _acl_proof(root, review.service_sid))}
        files = []
        for name, expected in entries:
            if authorized() is not True:
                raise StalePlan("Service custody authorization revoked")
            item = owned_file(root, name)
            if item is None:
                raise StalePlan("Service custody member missing")
            parts = item.relative_to(root).parts
            for i in range(1,len(parts)):
                rel = "/".join(parts[:i])
                if rel in directories:
                    continue
                directory = root.joinpath(*parts[:i])
                obj = held.enter_context(_hold_reset_handle(directory, directory=True,
                                          volume=volume, acl_owner=None))
                if obj.identity in seen:
                    raise StalePlan("Service custody directory alias")
                seen.add(obj.identity)
                directories[rel] = (obj, _acl_proof(directory, review.service_sid))
            parent = directories["/".join(parts[:-1])][0]
            with _hold_reset_handle(item, directory=False, volume=volume,
                                    acl_owner=None, read_content=True) as obj:
                acl = _acl_proof(item, review.service_sid)
                if (obj.identity in seen or obj.size != expected[2]
                        or _identity(item) != expected):
                    raise StalePlan("Service custody member identity changed")
                seen.add(obj.identity)
                receipt = _read_reset_content_receipt(obj, volume=volume)
                if (_identity(item) != expected or _acl_proof(item, review.service_sid) != acl
                        or authorized() is not True):
                    raise StalePlan("Service custody evidence changed")
                files.append((name,parent.identity,receipt,acl))
        proof=[]
        for name,(obj,acl) in directories.items():
            path = root/name
            if _acl_proof(path, review.service_sid) != acl:
                raise StalePlan("Service custody directory ACL changed")
            proof.append((name,obj.identity,acl))
        if authorized() is not True:
            raise StalePlan("Service custody authorization revoked")
    return ServiceScopeCustody(review,tuple(proof),tuple(files))


def capture_service_custody(review, *, authorized):
    """Capture bounded private hash/ACL evidence under existing Service locks.

    Never return a deletion permission. A native transaction must later
    reopen and compare all evidence, explicitly reconfirm, and enforce
    durable, independently verified recovery.
    """
    admission.revalidate_service_scope(review, authorized=authorized)
    try:
        root = review.plan.root
        cfg = load_config(root)
        with admission._held_service(root,review.operation,cfg) as checked:
            def revalidate():
                return (authorized() is True
                        and checked()==review.ntfs_identity
                        and admission._inspect_admin()==review.administrator_sid
                        and admission._protected_service_sid(cfg)==review.service_sid
                        and admission._config_binding(root)==review.configuration_binding
                        and _preview_inventory(root,"service",review.plan.mode,
                            admission._service_inventory(cfg))==review.plan)
            if not revalidate():
                raise StalePlan("Service custody review changed")
            evidence = _capture_native(review,authorized=authorized)
            if not revalidate():
                raise StalePlan("Service custody review changed")
            return evidence
    except Exception as exc:
        if isinstance(exc,StalePlan):
            raise
        raise StalePlan("Service custody could not be verified") from None
