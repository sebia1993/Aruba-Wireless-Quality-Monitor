"""Separate SCM-attested Service storage ownership from the elevated caller.

The stopped guard is evidence only: it has no authority to open writers,
modify configuration or publish a selected storage location.
"""
from contextlib import contextmanager
from pathlib import Path
import sys


def _config(state):
    from .service_config import default_root,load_config
    from .storage_locations import _owner_state_directory
    if sys.platform != "win32":
        raise PermissionError("not the canonical SCM state root")
    try:
        same=_owner_state_directory(state)==_owner_state_directory(default_root())
    except (OSError,ValueError) as exc:
        raise PermissionError("canonical SCM state root unavailable") from exc
    if not same:
        raise PermissionError("not the canonical SCM state root")
    return load_config(state)


def runtime_service_storage_binding(root,identity):
    from .storage_locations import _owner_state_directory
    from .windows_security import check_identity
    cfg = _config(root)
    sid = check_identity(cfg.account)
    if _owner_state_directory(cfg.root)!=(root,identity):
        raise PermissionError("Service state identity changed")
    return "service",sid,identity


def _scope(state):
    import os
    from .service_config import fixed_local
    from .update_snapshot import _walk
    from .windows_security import account_sid,check_layout,check_program_acl,current_sid
    from .windows_update import require_admin,scm_stopped
    require_admin()
    cfg = _config(state)
    if not getattr(sys,"frozen",False):
        raise PermissionError("packaged Service manager required")
    installed = fixed_local(Path(os.environ["ProgramFiles"])/"AWQM")
    if fixed_local(Path(sys.executable)) != installed/"AWQM.exe":
        raise PermissionError("installed Service manager required")
    _walk(installed,lambda path:check_program_acl(path,trust_current_owner=False))
    check_layout(cfg)

    def strictly_stopped(config,program,require_disabled):
        if require_disabled is not True:
            raise PermissionError("disabled SCM startup required")
        return scm_stopped(config,program,require_disabled=True,require_exact_command=True)

    def current_authority():
        require_admin()
        if _config(state)!=cfg:
            raise PermissionError("Service configuration changed")

    return cfg,installed,strictly_stopped,current_sid,account_sid,current_authority


class _StoppedServiceOwner:
    def __init__(self, compute):
        self._compute = compute

    def binding(self):
        if self._compute is None:
            raise PermissionError("Service owner evidence has left its SCM guard")
        return self._compute()


@contextmanager
def stopped_service_storage_owner(state):
    """Attest exact stopped SCM registration and service principal, never caller."""
    from .storage_locations import _owner_state_directory
    cfg,installed,scm_scope,current,lookup,admin = _scope(state)
    canonical,identity = _owner_state_directory(cfg.root)
    caller = current()
    intended = lookup(cfg.account)
    if not caller or not intended or intended == caller:
        raise PermissionError("distinct dedicated Service principal required")
    with scm_scope(cfg,installed,require_disabled=True) as stopped:
        def evidence():
            admin()
            stopped()
            if (current()!=caller or lookup(cfg.account)!=intended
                    or _owner_state_directory(cfg.root)!=(canonical,identity)):
                raise PermissionError("SCM Service owner or state identity changed")
            return "service",intended,identity

        proof = _StoppedServiceOwner(evidence)
        try:
            proof.binding()
            yield proof
        finally:
            proof._compute = None
