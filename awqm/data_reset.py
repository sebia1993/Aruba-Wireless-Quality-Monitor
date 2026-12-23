"""Common typed plan and consent for the two AWQM reset entry points."""
from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
import json
from pathlib import Path
import secrets
from threading import Lock
from time import monotonic

from .data_reset_fence import require_startup_clear
from .uninstall_scope import _DB_END, _RADIO, owned_file, plan_owned_files


class Mode(str, Enum):
    HISTORY="history"
    FULL="full"


class StalePlan(ValueError):
    """The prior confirmation cannot admit this reset."""


_MIXED_DATABASES=frozenset({"data/core.db","data/ap-focus.db","data/hang-investigations.sqlite3","devices.sqlite3"})
_HISTORY_FILES=frozenset({"data/association.db","data/hourly-rf-v2.db","data/maintenance.json"})
# The anonymous restore projection also carries historical manual-origin
# incidents and terminal investigation relationships. Whole-file history
# removal would lose those retained operator records. Only FULL admits this
# exact local file; neither mode traverses external selected storage.
_RETAIN_HISTORY=("등록 장비·계정","정책·관심 AP·위치","수동 조치·감사 기록","복원된 조사 이력 보관본","내부 백업","외부 지정 수집·백업 폴더")
_RETAIN_FULL=("직접 내보낸 파일","다른 Windows 계정 또는 설치 범위","외부 지정 수집·백업 폴더","외부 SSH 원본과 브라우저 저장값")


@dataclass(frozen=True)
class ResetPlan:
    root: Path=field(repr=False)
    scope: str
    mode: Mode
    purge_files: tuple[str,...]=field(repr=False)
    mixed_databases: tuple[str,...]=field(repr=False)
    signature: str=field(repr=False)
    identities: tuple=field(repr=False)
    reclaim_bytes: int
    additional_bytes_unknown: bool
    unclassified_count: int
    retained_count: int

    def public(self):
        return {"scope":self.scope,"mode":self.mode.value,"file_count":len(self.purge_files),
                "mixed_database_count":len(self.mixed_databases),"reclaim_bytes":self.reclaim_bytes,
                "mixed_reclaim_unknown":self.additional_bytes_unknown,
                "unclassified_count":self.unclassified_count,"retained_file_count":self.retained_count,
                "retain":_RETAIN_HISTORY if self.mode is Mode.HISTORY else _RETAIN_FULL}


def _identity(path):
    row=path.stat(follow_symlinks=False)
    return (row.st_dev,row.st_ino,row.st_size,row.st_mtime_ns,row.st_mode)


def require_default_desktop_storage(root):
    """Fixed-root reset cannot silently omit a selected external topology."""
    import stat
    from .manual_history_raw_candidate import require_raw_candidate_startup_clear
    from .manual_history_plan import PlanRejected
    root=Path(root)
    try:
        require_raw_candidate_startup_clear(root)
    except (PlanRejected,OSError):
        raise StalePlan("Desktop history recovery pending") from None
    config=root/"config"
    try:meta=config.lstat()
    except FileNotFoundError:return
    except OSError:raise StalePlan("Desktop storage scope unavailable") from None
    if not stat.S_ISDIR(meta.st_mode) or getattr(meta,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise StalePlan("Desktop storage scope unavailable")
    for name in ("storage-locations.json","observation-restore-pointer.json"):
        try:(config/name).lstat()
        except FileNotFoundError:continue
        except OSError:raise StalePlan("Desktop storage scope unavailable") from None
        raise StalePlan("Selected Desktop storage reset not admitted")



def preview(root, scope, mode):
    if not isinstance(mode,Mode) or scope not in ("desktop","service"):
        raise ValueError("unsupported reset mode or scope")
    root=Path(root)
    require_startup_clear(root)
    if scope=="desktop":require_default_desktop_storage(root)
    inventory=plan_owned_files(root,scope)
    return _preview_inventory(root,scope,mode,inventory)


def _preview_inventory(root,scope,mode,inventory):
    """Build the same typed reset plan after a trusted ownership inventory."""
    require_startup_clear(root)
    purge,mixed,receipts=[],[],[]
    size=0
    for name in inventory.owned:
        path=owned_file(root,name)
        if path is None:
            raise StalePlan("target changed while reading the plan")
        evidence=_identity(path)
        receipts.append((name,evidence))
        stem=_DB_END.sub("",name)
        if mode is Mode.FULL or stem in _HISTORY_FILES or _RADIO.fullmatch(stem):
            purge.append(name)
            size+=evidence[2]
        elif stem in _MIXED_DATABASES and stem==name:
            mixed.append(name)
    require_startup_clear(root)
    identity=_identity(root)[:2] if root.is_dir() else ()
    raw=json.dumps([str(root),identity,scope,mode.value,receipts,inventory.unclassified],
                   ensure_ascii=True,separators=(",",":")).encode("ascii")
    return ResetPlan(root,scope,mode,tuple(purge),tuple(mixed),sha256(raw).hexdigest(),tuple(receipts),
                     size,bool(mixed),inventory.unclassified,
                     len(receipts)-len(purge)-len(mixed)+inventory.unclassified)


class Confirmations:
    """Each local owner has one short-lived, single-use plan bound to mode and backup."""
    def __init__(self, *, clock=monotonic, ttl=180):
        self._clock,self._ttl=clock,ttl
        self._lock=Lock()
        self._by_token={}

    def issue(self, owner, plan, *, backup):
        if not owner or not isinstance(plan,ResetPlan) or type(backup) is not bool:
            raise ValueError("invalid reset confirmation")
        token=secrets.token_urlsafe(24)
        with self._lock:
            now=self._clock()
            self._by_token={k:v for k,v in self._by_token.items() if v[0]!=owner and now<v[3]}
            if len(self._by_token)>=32:
                self._by_token.clear()
            self._by_token[token]=(owner,plan,backup,now+self._ttl)
        return token

    def cancel(self,owner,token):
        """Cancel only the local owner's exact pending preview without mutation."""
        if type(token) is not str or len(token)!=32:
            return False
        with self._lock:
            entry=self._by_token.get(token)
            if not entry or entry[0]!=owner:
                return False
            self._by_token.pop(token)
            return entry[3]>self._clock()

    def inspect(self,owner,token,*,mode,scope,backup):
        """Read an exact active approval offer without consuming it."""
        return self._match(owner,token,mode=mode,scope=scope,backup=backup,consume=False)

    def consume(self,owner,token,*,mode,scope,backup):
        return self._match(owner,token,mode=mode,scope=scope,backup=backup,consume=True)

    def _match(self,owner,token,*,mode,scope,backup,consume):
        if type(token) is not str or len(token)!=32 or type(backup) is not bool:
            raise StalePlan("reset confirmation no longer applies")
        with self._lock:
            entry=self._by_token.get(token)
            if (not entry or entry[0]!=owner or entry[1].mode is not mode or entry[1].scope!=scope
                    or entry[2] is not backup or entry[3]<=self._clock()):
                raise StalePlan("reset confirmation no longer applies")
            return (self._by_token.pop(token) if consume else entry)[1]
