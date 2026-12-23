"""Backup calendar, separate from storage writes and owner consent.

An enabled policy is supplied only after an explicit local settings action.
A durable runner must reserve the returned slot under the shared owner lock
before copying; this module never claims slots or creates/delete backups.
"""
from dataclasses import dataclass
from threading import RLock

_KST_OFFSET = 9 * 3600
_DAY = 86400
_WEEK = 7 * _DAY
_MONDAY = 4 * _DAY - _KST_OFFSET  # 1970-01-05 00:00 KST
_MAX_UTC = 253402214399     # keep projected slots representable in KST


def _timestamp(value):
    return type(value) is int and 0 <= value <= _MAX_UTC


@dataclass(frozen=True, slots=True)
class BackupSchedule:
    enabled: bool = False
    hours: int = 6
    mode: str = "interval"
    anchor_minutes: int = 0
    weekday: int = 0
    enabled_at: int | None = None

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.hours) is not int or not 1 <= self.hours <= 24
                or type(self.mode) is not str or self.mode not in ("interval","daily","weekly")
                or type(self.anchor_minutes) is not int or not 0 <= self.anchor_minutes < 1440
                or type(self.weekday) is not int or not 0 <= self.weekday <= 6
                or self.enabled and not _timestamp(self.enabled_at)
                or not self.enabled and self.enabled_at is not None):
            raise ValueError("invalid backup schedule")


def schedule_window(policy, now, *, last_claimed=None):
    """Return (newest permissible due slot, next slot), both UTC seconds.

    KST defines configuration display, with intervals anchored to the local
    day on which they were enabled. Earlier missed slots are not queued.
    Supply the verified last claim for this schedule only, not a manual run
    or an older schedule's success. A future claim (clock rollback) wins.
    """
    if (type(policy) is not BackupSchedule or not _timestamp(now)
            or last_claimed is not None and not _timestamp(last_claimed)):
        raise ValueError("unverified backup calendar input")
    if not policy.enabled:
        return None,None
    if policy.mode == "weekly":
        period = _WEEK
        anchor = _MONDAY + policy.weekday*_DAY + policy.anchor_minutes*60
    else:
        period = _DAY if policy.mode == "daily" else policy.hours*3600
        local_day = (policy.enabled_at + _KST_OFFSET)//_DAY
        anchor = local_day*_DAY - _KST_OFFSET + policy.anchor_minutes*60
    latest = anchor + ((now-anchor)//period)*period
    lower = max(policy.enabled_at,last_claimed if last_claimed is not None else 0)
    due = latest if latest>lower else None
    next_at = anchor + ((max(now,lower)-anchor)//period + 1)*period
    return due,next_at if _timestamp(next_at) else None


@dataclass(frozen=True, slots=True)
class BackupScheduleRecord:
    """Private persisted policy and its most recent reserved slot.

    Reserving is deliberately side-effect free. A caller must persist the
    new record under the shared coordinator's owner lock before starting a
    backup. An interrupted reservation is not a successful backup.
    """
    policy: BackupSchedule = BackupSchedule()
    last_claimed: int | None = None
    approval_floor: int | None = None

    def __post_init__(self):
        if type(self.policy) is not BackupSchedule:
            raise ValueError("unverified backup policy")
        if self.approval_floor is not None and (not _timestamp(self.approval_floor)
                or self.policy.enabled and self.policy.enabled_at <= self.approval_floor):
            raise ValueError("invalid prior backup approval boundary")
        if self.last_claimed is not None:
            if not self.policy.enabled or not _timestamp(self.last_claimed):
                raise ValueError("invalid backup reservation")
            due, _ = schedule_window(self.policy, self.last_claimed)
            if due != self.last_claimed:
                raise ValueError("reservation is outside its backup calendar")

    def change(self, policy, *, approved):
        if approved is not True or type(policy) is not BackupSchedule:
            raise ValueError("explicit backup policy approval required")
        if policy == self.policy:
            return self
        prior = [stamp for stamp in (self.approval_floor,self.policy.enabled_at,self.last_claimed)
                 if stamp is not None]
        floor = max(prior) if prior else None
        if policy.enabled and floor is not None and policy.enabled_at <= floor:
            raise ValueError("backup policy change needs a fresh approval time")
        return BackupScheduleRecord(policy,approval_floor=floor)

    def reserve(self, now):
        due, _ = schedule_window(self.policy, now, last_claimed=self.last_claimed)
        return None if due is None else BackupScheduleRecord(self.policy, due, self.approval_floor)

    def encode(self):
        from dataclasses import asdict
        import json
        return json.dumps({"format":1,"policy":asdict(self.policy),"last_claimed":self.last_claimed,"approval_floor":self.approval_floor},
                          sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")


def decode_record(payload):
    """Admit only the exact bounded versioned record, never legacy timestamps."""
    import json
    if type(payload) is not bytes or not 0 < len(payload) <= 1024:
        raise ValueError("invalid backup policy record")
    try:
        value = json.loads(payload.decode("ascii"))
        if (type(value) is not dict or value.keys() != {"format","policy","last_claimed","approval_floor"}
                or type(value["format"]) is not int or value["format"] != 1
                or type(value["policy"]) is not dict):
            raise ValueError("invalid backup policy record")
        record = BackupScheduleRecord(BackupSchedule(**value["policy"]),value["last_claimed"],value["approval_floor"])
        if record.encode() != payload:
            raise ValueError("noncanonical backup policy record")
        return record
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid backup policy record") from exc


_RECORD_LOCK=RLock()


class BackupScheduleStore:
    """Durable private record in an already approved local state root.

    The caller holds the same cross-process owner/control gate for every
    write and keeps it until the reserved backup begins. The authorization
    callback verifies that gate and, for configuration, the explicit current
    operator action. This class is not a scheduler or an authority provider.
    """
    def __init__(self,root):
        from .service_config import fixed_local
        self.root=fixed_local(root)

    def _path(self):
        from .service_config import safe_path
        return safe_path(self.root,"config/backup-schedule.json")

    def read(self):
        import os,stat
        with _RECORD_LOCK:
            path=self._path()
            try:
                before=path.lstat()
            except FileNotFoundError:
                return BackupScheduleRecord()
            def identity(info):
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                        or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("unverified backup policy file")
                return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns
            expected=identity(before)
            fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0))
            with os.fdopen(fd,"rb") as stream:
                if identity(os.fstat(stream.fileno()))!=expected:
                    raise ValueError("backup policy file changed")
                payload=stream.read(1025)
                if identity(os.fstat(stream.fileno()))!=expected or identity(self._path().lstat())!=expected:
                    raise ValueError("backup policy file changed")
            return decode_record(payload)

    def _publish(self,expected,updated,authorized):
        from .fs_safe import atomic_write_bytes
        if authorized() is not True or self.read()!=expected:
            raise ValueError("backup policy approval changed")
        path=self._path()
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if authorized() is not True or self.read()!=expected:
            raise ValueError("backup policy approval changed")
        atomic_write_bytes(self._path(),updated.encode())
        if self.read()!=updated or authorized() is not True:
            raise ValueError("backup policy write not admitted")
        return updated

    def configure(self,expected,policy,*,authorized):
        """Change only the explicitly confirmed record; refuse stale previews."""
        with _RECORD_LOCK:
            if (type(expected) is not BackupScheduleRecord or type(policy) is not BackupSchedule
                    or not callable(authorized) or authorized() is not True or self.read()!=expected):
                raise ValueError("explicit backup policy approval required")
            updated=expected.change(policy,approved=True)
            if updated==expected:
                return expected
            return self._publish(expected,updated,authorized)

    def reserve(self,now,*,authorized):
        """Return a reservation only after exclusive owner-gated write/readback."""
        with _RECORD_LOCK:
            if not callable(authorized) or authorized() is not True:
                return None
            expected=self.read()
            updated=expected.reserve(now)
            if updated is None:
                return None
            return self._publish(expected,updated,authorized)


@dataclass(frozen=True,slots=True)
class BackupRun:
    state: str
    slot: int | None=None
    name: str | None=None


_BACKUP_FAILURES=frozenset(("failed","owner_unavailable","location_unavailable","pending_writes","disk_protection"))


def backup_schedule_event(value):
    """One bounded, path-free persisted transition usable by every UI surface."""
    if type(value) is not dict or value.keys()!={"state","cause","at","slot","next_at","retry"}:
        return None
    state,cause,retry=value["state"],value["cause"],value["retry"]
    if (type(state) is not str or state not in ("failed","recovered","verified") or type(cause) is not str
            or (state=="failed" and cause not in _BACKUP_FAILURES) or (state!="failed" and cause!="verified")
            or type(retry) is not str or retry not in ("when_available","next_slot","none")
            or not _timestamp(value["at"]) or not _timestamp(value["slot"])
            or value["next_at"] is not None and not _timestamp(value["next_at"])):
        return None
    return dict(value)


def backup_schedule_transition(previous,result,*,at,due,next_at):
    old=backup_schedule_event(previous)
    cause=result.state
    if cause not in _BACKUP_FAILURES and cause!="verified":
        return old
    if old and (old["cause"]==cause or cause=="verified" and old["state"] in ("verified","recovered")):
        return old
    state=("recovered" if old and old["state"]=="failed" else "verified") if cause=="verified" else "failed"
    return backup_schedule_event({"state":state,"cause":cause,"at":at,"slot":result.slot or due,
        "next_at":next_at,"retry":"when_available" if state=="failed" and result.slot is None
                                  else "next_slot" if next_at is not None else "none"})


def backup_event_text(value):
    from datetime import datetime,timedelta,timezone
    event=backup_schedule_event(value)
    if event is None:
        return None
    def kst(stamp):
        return datetime.fromtimestamp(stamp,timezone(timedelta(hours=9))).strftime("%m-%d %H:%M KST")
    label={"failed":"검증 실패","owner_unavailable":"소유권 확인 필요","location_unavailable":"백업 위치 사용 불가",
           "pending_writes":"대기 기록 처리 필요","disk_protection":"백업 공간 부족","verified":"검증 완료"}[event["cause"]]
    if event["state"]=="recovered":
        label="복구 확인"
    action=("조건이 회복되면 재확인" if event["retry"]=="when_available" else
            "당시 다음 예약 "+kst(event["next_at"]) if event["next_at"] is not None else "다음 시각 미확인")
    return f"예약 백업 {label} · {kst(event['at'])} · {action}"


def _existing_local_directory(path):
    """Bind an already approved, present fixed directory and its identity."""
    from pathlib import Path
    import stat
    from .service_config import fixed_local
    raw=Path(path).absolute()
    for part in (raw,*raw.parents):
        info=part.lstat()
        if (not stat.S_ISDIR(info.st_mode) or part.is_symlink()
                or getattr(part,"is_junction",lambda:False)()
                or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("unverified backup volume")
    canonical=fixed_local(raw)
    info=canonical.stat()
    return canonical,(info.st_dev,info.st_ino)


def run_due_backup(store,schedule_store,backup_root,now,*,authorized,usage=None,desktop_state=None,service_owner=None):
    """Execute at most one durable slot under the caller's shared owner gate.

    This is a coordinator primitive, not permission to enable a schedule.
    The caller must supply the already approved location. No path is created,
    no existing backup is deleted or rotated, and no missed slot is retried.
    """
    from hashlib import sha256
    import os,shutil,sqlite3
    from .maintenance import verified_backup,verify
    from .storage import require_backup_space,disk_level,DAY,MONTH
    from .storage_capacity import stop_floor_bytes
    if type(schedule_store) is not BackupScheduleStore or not _timestamp(now):
        raise ValueError("unverified backup runner input")
    if not callable(authorized) or authorized() is not True:
        return BackupRun("owner_unavailable")
    usage=usage or shutil.disk_usage
    with _RECORD_LOCK:
        slot=None
        try:
            if desktop_state is not None and service_owner is not None:
                return BackupRun("owner_unavailable")
            from .storage_locations import desktop_backup_binding
            from .service_storage_topology import service_backup_binding
            scope=desktop_backup_binding(desktop_state) if desktop_state is not None else None
            service_marker=service_backup_binding(service_owner) if service_owner is not None else None
            owner_kwargs={"service_binding":service_marker} if service_marker is not None else {}
            record=schedule_store.read()
            if not record.policy.enabled:
                return BackupRun("disabled")
            due=record.reserve(now)
            if due is None:
                return BackupRun("not_due")
            source,source_id=_existing_local_directory(store.root)
            target,target_id=_existing_local_directory(backup_root)
            if source==target or source in target.parents or target in source.parents:
                return BackupRun("location_unavailable")
            if store.pending_count():
                return BackupRun("pending_writes")
            name=f"scheduled-{due.last_claimed}-{sha256(record.policy.__repr__().encode()).hexdigest()[:12]}"
            destination=target/name
            # Include allocated main/WAL bytes in a conservative preflight
            # for the raw and aggregate partitions to be copied.
            estimate=1024**2
            with os.scandir(source) as files:
                for entry in files:
                    base=entry.name.removesuffix("-wal")
                    if base=="core.db" or DAY.fullmatch(base) or MONTH.fullmatch(base) or ((scope is not None or service_marker is not None) and base=="hourly-rf-v2.db") or ((scope is not None or service_marker is not None) and base=="hang-investigations.sqlite3"):
                        if not entry.is_file(follow_symlinks=False):
                            return BackupRun("location_unavailable")
                        estimate+=entry.stat(follow_symlinks=False).st_size
            space=usage(target)
            if (disk_level(space.free,space.total)=="critical"
                    or space.free-estimate<=stop_floor_bytes(space.total)):
                return BackupRun("disk_protection")
            require_backup_space(source,destination,usage=usage)
            def admitted():
                return (authorized() is True and _existing_local_directory(source)==(source,source_id)
                        and _existing_local_directory(target)==(target,target_id))
            if not admitted():
                return BackupRun("owner_unavailable")
            # A consumed slot is persisted before the first copy. Interruption
            # or a failed copy never causes same-slot duplication on restart.
            claim=schedule_store.reserve(now,authorized=admitted)
            if claim!=due:
                return BackupRun("owner_unavailable")
            slot=claim.last_claimed
            def reserved():
                return admitted() and schedule_store.read()==claim
            if not reserved():
                return BackupRun("owner_unavailable",slot)
            published=verified_backup(store,destination,include_raw=True,include_aggregates=True,
                                      usage=usage,scheduled_slot=slot,authorized=reserved,desktop_binding=scope,**owner_kwargs)
            if published!=destination:
                return BackupRun("failed",slot)
            manifest=verify(published)
            if manifest.get("scheduled_slot")!=slot or manifest.get("service_binding")!=service_marker:
                return BackupRun("failed",slot)
            return BackupRun("verified",slot,name)
        except (OSError,ValueError,RuntimeError,sqlite3.Error,AttributeError,TypeError) as exc:
            # No raw paths, credentials, or native exception text are returned.
            return BackupRun("disk_protection" if str(exc)=="disk_protection" else "failed",slot)


def run_manual_backup(store,backup_root,*,confirmed,authorized,usage=None,desktop_state=None,service_owner=None):
    """Create one verified new Radio/core point, independent of the calendar.

    The caller must consume an explicit one-use confirmation and hold the
    coordinator's owner gate for the whole invocation. No schedule record
    is created or changed, and no prior backup is removed or overwritten.
    """
    import os,shutil,sqlite3
    from uuid import uuid4
    from .maintenance import verified_backup,verify
    from .storage import require_backup_space,disk_level,DAY,MONTH
    from .storage_capacity import stop_floor_bytes
    if confirmed is not True:
        return BackupRun("confirmation_required")
    if not callable(authorized) or authorized() is not True:
        return BackupRun("owner_unavailable")
    usage=usage or shutil.disk_usage
    with _RECORD_LOCK:
        try:
            if desktop_state is not None and service_owner is not None:
                return BackupRun("owner_unavailable")
            from .storage_locations import desktop_backup_binding
            from .service_storage_topology import service_backup_binding
            scope=desktop_backup_binding(desktop_state) if desktop_state is not None else None
            service_marker=service_backup_binding(service_owner) if service_owner is not None else None
            owner_kwargs={"service_binding":service_marker} if service_marker is not None else {}
            source,source_id=_existing_local_directory(store.root)
            target,target_id=_existing_local_directory(backup_root)
            if source==target or source in target.parents or target in source.parents:
                return BackupRun("location_unavailable")
            if store.pending_count():
                return BackupRun("pending_writes")
            destination=target/("manual-"+uuid4().hex)
            estimate=1024**2
            with os.scandir(source) as files:
                for entry in files:
                    base=entry.name.removesuffix("-wal")
                    if base=="core.db" or DAY.fullmatch(base) or MONTH.fullmatch(base) or ((scope is not None or service_marker is not None) and base=="hourly-rf-v2.db") or ((scope is not None or service_marker is not None) and base=="hang-investigations.sqlite3") or base=="interests.db":
                        if not entry.is_file(follow_symlinks=False):
                            return BackupRun("location_unavailable")
                        estimate+=entry.stat(follow_symlinks=False).st_size
            space=usage(target)
            if (disk_level(space.free,space.total)=="critical"
                    or space.free-estimate<=stop_floor_bytes(space.total)):
                return BackupRun("disk_protection")
            require_backup_space(source,destination,usage=usage)
            def admitted():
                return (authorized() is True and _existing_local_directory(source)==(source,source_id)
                        and _existing_local_directory(target)==(target,target_id))
            if not admitted():
                return BackupRun("owner_unavailable")
            published=verified_backup(store,destination,include_raw=True,include_aggregates=True,
                                      usage=usage,authorized=admitted,desktop_binding=scope,**owner_kwargs)
            if published!=destination:
                return BackupRun("failed")
            manifest=verify(published)
            if "scheduled_slot" in manifest or manifest.get("service_binding")!=service_marker:
                return BackupRun("failed")
            return BackupRun("verified",name=destination.name)
        except (OSError,ValueError,RuntimeError,sqlite3.Error,AttributeError,TypeError) as exc:
            return BackupRun("disk_protection" if str(exc)=="disk_protection" else "failed")
