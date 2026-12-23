"""Read-only, administrator-only Service reset admission; no destructive route.

A Service plan is deliberately not interchangeable with the installed Desktop
runner. The configured Service owns a distinct ProgramData scope and may have
credential/known-host filenames absent from the static Desktop inventory.
This module neither stops nor deregisters services, and cannot delete data.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
import os

from .data_reset import Mode, ResetPlan, StalePlan, _preview_inventory
from .data_reset_fence import require_startup_clear
from .service_config import load_config
from .uninstall_scope import OwnedFiles, owned_file, plan_owned_files


class Operation(Enum):
    RESET = "service_reset"
    UNINSTALL = "service_uninstall"


class SelectedServiceStorageNotAdmitted(StalePlan):
    """The fixed-root native reset cannot claim an alternate data topology."""


def require_default_service_storage(root):
    """Fail closed on storage selection/restore records before data custody.

    The native Service reset engine knows only the fixed ProgramData root.
    A separate owner-bound selection may point at relocated collection or
    backup files, including a backup-only selection. Neither reading its
    external data nor treating the pointer as disposable is supported here.
    Only genuine absence admits the default root; malformed, inaccessible,
    reparse-point or directory records block the same way. Missing config
    after an already sealed FULL transaction is permitted.
    """
    from pathlib import Path
    import stat
    config=Path(root)/"config"
    try:
        meta=config.lstat()
    except FileNotFoundError:
        # A previously sealed default FULL reset can remove configuration.
        return
    except OSError:
        raise SelectedServiceStorageNotAdmitted("Service storage location or restore record not admitted") from None
    if (not stat.S_ISDIR(meta.st_mode)
            or getattr(meta,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise SelectedServiceStorageNotAdmitted("Service configuration directory cannot be verified")
    for name in ("storage-locations.json","observation-restore-pointer.json"):
        try:
            # lstat only: never follow the record to any other data path or
            # open its contents, even if the record itself is a reparse point.
            (config/name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise SelectedServiceStorageNotAdmitted("Service storage location or restore record not admitted") from None
        raise SelectedServiceStorageNotAdmitted("Service storage location or restore record not admitted")


def _native_service_root():
    from .data_reset_quiescence import _native_scope_root
    if os.name != "nt":
        raise StalePlan("Windows administrator scope required")
    return _native_scope_root("service")


def _inspect_admin():
    from .windows_update import require_admin
    from .windows_security import current_sid
    require_admin()
    owner = current_sid()
    if type(owner) is not str or not owner:
        raise StalePlan("administrator identity unavailable")
    return owner


def _protected_service_sid(cfg):
    from .windows_security import check_layout, check_acl
    sid = check_layout(cfg)
    inventory = _service_inventory(cfg)
    # check_layout covers configured service directories; the shared deletion
    # inventory also covers control, top-level and other protected files.
    for name in inventory.owned:
        item = owned_file(cfg.root, name)
        if item is None:
            raise StalePlan("service data scope changed")
        check_acl(item, sid)
        for parent in item.parents:
            if parent == cfg.root:
                break
            check_acl(parent, sid)
    return sid


def _scm_state():
    from .data_reset_quiescence import _desktop_scm_state
    return _desktop_scm_state()


def _required_state(operation):
    if operation is Operation.RESET:
        return "stopped"
    if operation is Operation.UNINSTALL:
        return "missing"
    raise StalePlan("unknown Service operation")


def _require_state(operation):
    if _scm_state() != _required_state(operation):
        raise StalePlan("Service registration or stopped state is not confirmed")


def _service_inventory(cfg):
    """Only explicit configured credential references may extend the whitelist.

    Nested paths are not silently omitted. The current shared inventory only
    traverses one level of secrets, so such a layout remains unsupported.
    """
    root = cfg.root
    require_default_service_storage(root)
    inventory = plan_owned_files(root, "service")
    owned = set(inventory.owned)
    extras = set()
    for item in (cfg.known_hosts, *(target.credential for target in cfg.targets)):
        relative = item.relative_to(root).as_posix()
        parts = relative.split("/")
        if len(parts) != 2 or parts[0] != "secrets":
            raise StalePlan("unsupported Service credential layout")
        if owned_file(root, relative) is None:
            raise StalePlan("configured Service data is missing")
        if relative not in owned:
            extras.add(relative)
    if len(extras) > inventory.unclassified:
        raise StalePlan("Service data inventory changed")
    return OwnedFiles(tuple(sorted(owned | extras, key=lambda p: (p.endswith("/manifest.json"), p))),
                      inventory.unclassified-len(extras))


@contextmanager
def _held_service(root, operation, cfg, *, inserting_child=False):
    """Hold existing machine/runtime/control locks and a verified NTFS root.

    Registered reset requires stopped SCM with the exact installed command
    and service account; removal requires independently confirmed absence.
    Never call stop, disable, remove or start. These locks are for read-only
    review and revalidation, not write authority.
    """
    from .collection_owner import collection_lease
    from .control_ledger import settings_restore_guard
    from .data_reset_quiescence import _native_registered_service
    from .service_runtime import exclusive
    from .windows_security import _hold_approved_reset_root
    _require_state(operation)
    def missing():
        _require_state(operation)
    scm = (_native_registered_service(root) if operation is Operation.RESET
           else nullcontext(missing))
    # Match the service runtime's lifetime lock order.
    with exclusive(root), collection_lease(), scm as check_scm, settings_restore_guard(root, strict_global=True):
        with _hold_approved_reset_root(root, **({"inserting_child":True} if inserting_child else {})) as (_, held):
            def checked():
                require_default_service_storage(root)
                _require_state(operation)
                check_scm()
                if load_config(root) != cfg or root != _native_service_root():
                    raise StalePlan("Service configuration or data root changed")
                return held.identity
            checked()
            yield checked
            checked()


def _config_binding(root):
    path = owned_file(root, "config/service.json")
    if path is None:
        raise StalePlan("Service configuration unavailable")
    with path.open("rb") as handle:
        raw = handle.read(128001)
    if not 0 < len(raw) <= 128000:
        raise StalePlan("Service configuration unavailable")
    return sha256(raw).digest()


@dataclass(frozen=True, slots=True, repr=False)
class ServiceScopeReview:
    operation: Operation
    plan: ResetPlan = field(repr=False)
    administrator_sid: str = field(repr=False)
    service_sid: str = field(repr=False)
    ntfs_identity: tuple = field(repr=False)
    configuration_binding: bytes = field(repr=False)

    def public(self):
        return {**self.plan.public(), "operation": self.operation.value,
                "shared_service_scope": True,
                "scope_label": "%ProgramData%\\AWQM",
                "requires_service_reconfiguration": (
                    self.operation is Operation.RESET and self.plan.mode is Mode.FULL),
                # Explicit until native service custody, recovery, and
                # lifecycle/transport tests qualify a separate execution route.
                "can_execute": False}


def review_service_scope(operation, mode, *, authorized):
    """Read-only review captured from the current administrator/Service scope."""
    if (type(operation) is not Operation or type(mode) is not Mode
            or not callable(authorized) or authorized() is not True):
        raise StalePlan("Service review not authorized")
    try:
        root = _native_service_root()
        admin = _inspect_admin()
        _require_state(operation)
        require_startup_clear(root)
        require_default_service_storage(root)
        cfg = load_config(root)
        if cfg.root != root:
            raise StalePlan("Service root changed")
        with _held_service(root, operation, cfg) as checked:
            identity = checked()
            binding = _config_binding(root)
            service_sid = _protected_service_sid(cfg)
            if (type(service_sid) is not str or not service_sid or service_sid == admin
                    or type(identity) is not tuple or len(identity) != 2
                    or any(type(n) is not int or n < 0 for n in identity) or identity[1] == 0):
                raise StalePlan("Service identity unavailable")
            plan = _preview_inventory(root, "service", mode, _service_inventory(cfg))
            if (authorized() is not True or admin != _inspect_admin()
                    or checked() != identity or service_sid != _protected_service_sid(cfg)
                    or _config_binding(root) != binding
                    or _preview_inventory(root, "service", mode, _service_inventory(cfg)) != plan):
                raise StalePlan("Service scope changed")
            return ServiceScopeReview(operation, plan, admin, service_sid, identity, binding)
    except Exception as exc:
        if isinstance(exc, StalePlan):
            raise
        # Do not echo paths, ACL principals, or configured device/account data.
        raise StalePlan("Service scope could not be verified") from None


def revalidate_service_scope(review, *, authorized):
    """Require an identical new read-only review; grants no persistent authority."""
    if type(review) is not ServiceScopeReview:
        raise StalePlan("invalid Service review")
    current = review_service_scope(review.operation, review.plan.mode, authorized=authorized)
    if current != review:
        raise StalePlan("Service scope changed since review")
    return current
