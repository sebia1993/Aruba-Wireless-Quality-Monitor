"""Prepare a bounded reset intent before any recovery-side data work.

Neither this marker nor its receipt authorizes deleting or moving any path.
The caller must hold the appropriate scope owner lock throughout reset and
recovery. Native write-through and replay of recovery staging are separate
qualification gates; this module has no deletion, restore or marker-retire
entry point.
"""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import stat

from .data_reset import Mode, ResetPlan, StalePlan, preview
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .uninstall_scope import RESET_MARKER, ScopeUnsafe, _directory, _unique_fields, owned_file

_LIMIT = 4096
_HEX = re.compile("[0-9a-f]{64}", re.ASCII)
_OP_ID = re.compile("[0-9a-f]{32}", re.ASCII)
_FIELDS = {"format", "phase", "id", "root", "scope", "mode", "plan", "target_count", "backup"}


@dataclass(frozen=True)
class PendingReset:
    id: str
    scope: str
    mode: Mode
    root_identity: tuple[int, int] = field(repr=False)
    plan_signature: str = field(repr=False)
    target_count: int
    backup: bool

    def bytes(self):
        return (json.dumps({"format":1, "phase":"prepared", "id":self.id,
                            "scope":self.scope, "mode":self.mode.value, "root":self.root_identity,
                            "plan":self.plan_signature, "target_count":self.target_count,
                            "backup":self.backup}, separators=(",",":"),sort_keys=True)+"\n").encode("ascii")


def _root(root, scope):
    root = _directory(Path(root))
    if ((scope == "desktop" and (root.name,root.parent.name)==("desktop","AWQM"))
            or (scope == "service" and root.name=="AWQM")):
        return root
    raise ScopeUnsafe("installation scope does not match its data root")


def _identity(info):
    return info.st_dev, info.st_ino


def _decode(raw, scope, root_info):
    try:
        if (not raw or len(raw)>_LIMIT or not raw.endswith(b"\n")):
            raise ValueError()
        value=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys()!=_FIELDS or type(value["format"]) is not int
                or value["format"]!=1 or value["phase"]!="prepared" or value["scope"]!=scope
                or value["root"]!=list(_identity(root_info)) or type(value["root"]) is not list
                or any(type(n) is not int or n<0 for n in value["root"])
                or type(value["id"]) is not str or not _OP_ID.fullmatch(value["id"])
                or type(value["plan"]) is not str or not _HEX.fullmatch(value["plan"])
                or type(value["backup"]) is not bool or type(value["target_count"]) is not int
                or not 0<=value["target_count"]<=1_000_000):
            raise ValueError()
        intent=PendingReset(value["id"],scope,Mode(value["mode"]),_identity(root_info),
                            value["plan"],value["target_count"],value["backup"])
        if intent.bytes()!=raw:
            raise ValueError()
        return intent
    except (TypeError, ValueError, RecursionError):
        raise RecoveryRequired() from None


def read_pending(root, scope):
    """Read only this verified root's marker. Unknown or incomplete data stops recovery."""
    try:
        root=_root(root,scope)
        marker=owned_file(root,RESET_MARKER)
        if marker is None:
            return None
        root_info=root.stat(follow_symlinks=False)
        expected=marker.stat(follow_symlinks=False)
        flags=(os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
               |getattr(os,"O_BINARY",0))
        # Compare the descriptor before reading any bytes. A local file swap
        # must not change which file is opened by the recovery code.
        fd=os.open(marker,flags)
        with os.fdopen(fd,"rb") as source:
            info=os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                    or _identity(info)!=_identity(expected) or info.st_size>_LIMIT):
                raise RecoveryRequired()
            raw=source.read(_LIMIT+1)
            after=os.fstat(source.fileno())
        current=owned_file(root,RESET_MARKER)
        if (current is None or _identity(current.stat(follow_symlinks=False))!=_identity(info)
                or _identity(root.stat(follow_symlinks=False))!=_identity(root_info)
                or (info.st_size,info.st_mtime_ns)!=(after.st_size,after.st_mtime_ns)
                or len(raw)!=info.st_size):
            raise RecoveryRequired()
        return _decode(raw,scope,root_info)
    except (OSError, ScopeUnsafe) as exc:
        if isinstance(exc,RecoveryRequired):
            raise
        raise RecoveryRequired() from None


def prepare_intent(confirmed, *, backup):
    """Create one exclusive, normally flushed intent under the existing owner lock.

    Failure leaves any started marker in place, so startup and repeated
    destructive requests remain fenced. Windows power-loss qualification and
    the writer/control lease verification are mandatory before wiring this
    call to native entry points.
    """
    if not isinstance(confirmed,ResetPlan) or type(backup) is not bool:
        raise StalePlan("reset confirmation no longer applies")
    root=_root(confirmed.root,confirmed.scope)
    require_startup_clear(root)
    if preview(root,confirmed.scope,confirmed.mode)!=confirmed:
        raise StalePlan("reset confirmation no longer applies")
    if not root.is_dir():
        raise StalePlan("reset target no longer exists")
    marker=root/RESET_MARKER
    intent=PendingReset(secrets.token_hex(16),confirmed.scope,confirmed.mode,
                        _identity(root.stat(follow_symlinks=False)),confirmed.signature,
                        len(confirmed.purge_files)+len(confirmed.mixed_databases),backup)
    try:
        flags=os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0)
        fd=os.open(marker,flags,0o600)
        with os.fdopen(fd,"wb") as stream:
            stream.write(intent.bytes())
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            fd=os.open(root,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|getattr(os,"O_NOFOLLOW",0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if read_pending(root,confirmed.scope)!=intent:
            raise RecoveryRequired()
    except OSError:
        raise RecoveryRequired() from None
    return intent
