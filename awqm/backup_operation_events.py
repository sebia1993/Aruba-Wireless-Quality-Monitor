"""Durable path-free manual outcomes; never replace the scheduled event."""
from datetime import datetime,timedelta,timezone
import json,os,stat
from threading import RLock
from .service_config import fixed_local,safe_path
from .fs_safe import atomic_write_bytes

_FILES={"manual_backup":"config/manual-backup-outcome.json",
        "restore":"config/observation-restore-outcome.json",
        "rollback":"config/observation-restore-outcome.json"}
_CAUSES={"manual_backup":frozenset(("pending","verified","failed","owner_unavailable","location_unavailable","pending_writes","disk_protection")),
         "restore":frozenset(("pending","verified","failed","operator_records_changed","recovery_required")),
         "rollback":frozenset(("pending","verified","failed","operator_records_changed","recovery_required"))}
_LOCK=RLock()


def backup_operation_event(value):
    if type(value) is not dict or value.keys()!={"kind","state","cause","at","retry"}:return None
    kind,cause=value["kind"],value["cause"]
    if (type(kind) is not str or kind not in _CAUSES or type(cause) is not str or cause not in _CAUSES[kind]
            or type(value["at"]) is not int or not 0<=value["at"]<=253402214399):
        return None
    state=("verified" if cause=="verified" else "pending" if cause=="pending" else "failed")
    retry=("restart_required" if cause=="verified" and kind!="manual_backup" else
           "none" if cause=="verified" else "check_recovery" if cause in ("pending","recovery_required") else "explicit_review")
    if value["state"]!=state or value["retry"]!=retry:return None
    return dict(value)


def _event(kind,cause,at):
    state=("verified" if cause=="verified" else "pending" if cause=="pending" else "failed")
    retry=("restart_required" if cause=="verified" and kind!="manual_backup" else
           "none" if cause=="verified" else "check_recovery" if cause in ("pending","recovery_required") else "explicit_review")
    value=backup_operation_event(dict(kind=kind,state=state,cause=cause,at=at,retry=retry))
    if value is None:raise ValueError("unverified backup outcome")
    return value


def _encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")


class BackupOperationEvents:
    """One bounded record per manual operation channel on owner state root.

    Write only under the caller's existing owner/control/restore lock;
    independent of the calendar and collection data relocation.
    """
    def __init__(self,root):self.root=fixed_local(root)

    def _read_one(self,relative):
        path=safe_path(self.root,relative)
        try:before=path.lstat()
        except FileNotFoundError:return None
        def identity(info):
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                    or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError("unverified outcome file")
            return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns
        expected=identity(before)
        fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0))
        with os.fdopen(fd,"rb") as source:
            if identity(os.fstat(source.fileno()))!=expected:raise ValueError("outcome changed")
            raw=source.read(1025)
            if identity(os.fstat(source.fileno()))!=expected or identity(safe_path(self.root,relative).lstat())!=expected:
                raise ValueError("outcome changed")
        value=backup_operation_event(json.loads(raw)) if len(raw)<=1024 else None
        if value is None or _encode(value)!=raw or _FILES[value["kind"]]!=relative:
            raise ValueError("unverified outcome")
        return value

    def read(self):
        events=[]
        with _LOCK:
            for relative in dict.fromkeys(_FILES.values()):
                try:
                    value=self._read_one(relative)
                    if value is not None:events.append(value)
                except (OSError,ValueError,RecursionError):pass
        return tuple(events)

    def publish(self,kind,cause,*,at,authorized):
        value=_event(kind,cause,at)
        if not callable(authorized) or authorized() is not True:raise ValueError("owner unavailable")
        relative=_FILES[kind]
        with _LOCK:
            previous=self._read_one(relative) # refuse unverified existing destinations
            path=safe_path(self.root,relative)
            path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            if authorized() is not True or self._read_one(relative)!=previous:raise ValueError("outcome changed")
            atomic_write_bytes(safe_path(self.root,relative),_encode(value))
            if authorized() is not True or self._read_one(relative)!=value:raise ValueError("outcome unverified")
            return value


def backup_operation_text(value):
    event=backup_operation_event(value)
    if event is None:return None
    label={"manual_backup":"수동 백업","restore":"수집 이력 복원","rollback":"이전 저장 위치 복귀"}[event["kind"]]
    reason={"pending":"완료 미확인","verified":"검증 완료","failed":"검증 실패","owner_unavailable":"소유권 확인 필요",
            "location_unavailable":"백업 위치 사용 불가","pending_writes":"대기 기록 처리 필요","disk_protection":"백업 공간 부족",
            "operator_records_changed":"운영자 기록 변경 확인 필요","recovery_required":"복구 확인 필요"}[event["cause"]]
    action={"none":"추가 작업 없음","restart_required":"AWQM 재시작 필요","check_recovery":"상태 확인 · 자동 재시도 없음",
            "explicit_review":"원인 확인 후 직접 다시 승인"}[event["retry"]]
    try:stamp=datetime.fromtimestamp(event["at"],timezone(timedelta(hours=9))).strftime("%m-%d %H:%M KST")
    except (ValueError,OverflowError,OSError):return None
    return f"{label} {reason} · {stamp} · {action}"
