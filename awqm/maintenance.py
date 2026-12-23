"""Bounded maintenance and verified non-destructive restore.

The scope is Radio/core SQLite data. Data and archive expiration each require
their own protected local policy.
Run from the single collection coordinator, not from an HTTP request.
"""
import hashlib,json,logging,os,shutil,sqlite3,time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack,contextmanager,closing
from pathlib import Path
from threading import Event, RLock
from uuid import uuid4
from .archive_retention import ArchiveRetention
from .audit import AuditLog, BACKUP_EVENT
from .fs_safe import atomic_write_text
from .service_config import safe_path
from .user_interests import verify_schema as verify_interest_schema
from .storage import DAY,MONTH,day_for,day_start,disk_level,Store,AggregateCancelled,AggregateRevisionChanged,require_backup_space

def digest(path,*,authorized=None):
    h=hashlib.sha256()
    with path.open("rb") as f:
        size=os.fstat(f.fileno()).st_size
        seen=0
        for chunk in iter(lambda:f.read(1024*1024),b""):
            if authorized is not None and authorized() is not True:
                raise PermissionError("backup verification approval or deadline changed")
            seen+=len(chunk)
            if seen>size:raise ValueError("backup file grew during proof")
            h.update(chunk)
        if seen!=size:raise ValueError("backup file changed during proof")
    return h.hexdigest()

def write_json(path,value):
    atomic_write_text(path,json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False))

def _measure_volume(usage, target):
    """Read capacity only; keep missing/malformed volumes distinct from full."""
    try:
        space = usage(target)
        total, free = space.total, space.free
    except (OSError, AttributeError, ValueError):
        return None, None, "unknown"
    if type(total) is not int or type(free) is not int or not 0 <= free <= total < 2**53 or total == 0:
        return None, None, "unknown"
    return total, free, disk_level(free, total)


@contextmanager
def _modern_owner_rf_point(store,authorized):
    """Bracket the core/Radio and modern-RF snapshots by one stable version.

    A bound point must not silently mix modern evidence committed during
    the other database copies. A concurrent commit fails this attempt;
    original data, backup points and operator authority remain unchanged.
    """
    from time import monotonic
    from .manual_history_plan import _canonical_root,_stamp
    from .manual_history_modern_evidence import _schema
    root,identity=_canonical_root(Path(store.root).absolute())
    source=root/"hourly-rf-v2.db"
    before=_stamp(source)
    deadline=monotonic()+300
    def stable():
        current=_stamp(source)
        if (authorized() is not True or _canonical_root(root)!=(root,identity)
                or (None if current is None else current[:2])!=(None if before is None else before[:2])):
            raise ValueError("modern RF point owner or identity changed")
        if before is None:
            if any(os.path.lexists(str(source)+suffix) for suffix in ("-wal","-shm","-journal")):
                raise ValueError("modern RF source unavailable")
        elif monotonic()>=deadline:
            raise ValueError("modern RF point stability deadline exceeded")
    stable()
    if before is None:
        yield False
        stable()
        return
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        version=db.execute("PRAGMA data_version").fetchone()
        _schema(db)
        stable()
        yield True
        stable()
        if db.execute("PRAGMA data_version").fetchone()!=version:
            raise ValueError("modern RF observations changed during the backup point")


def _backup_modern_owner_rf(store, snap, *, authorized, usage):
    """Copy only the installed owner's existing modern aggregate database.

    SQLite backup reads committed data, including live WAL, and writes only
    a fresh stage. A failed proof never publishes a partially scoped point.
    """
    import os
    from time import monotonic
    from .manual_history_plan import _canonical_root, _stamp
    from .manual_history_modern_evidence import _schema
    name="hourly-rf-v2.db"
    root,root_id=_canonical_root(Path(store.root).absolute())
    source=root/name
    before=_stamp(source)
    if before is None:
        if any(os.path.lexists(str(source)+suffix) for suffix in ("-wal","-shm","-journal")):
            raise ValueError("modern RF source unavailable")
        return False
    if authorized() is not True:
        raise ValueError("modern RF owner approval changed")
    require_backup_space(root,snap,usage=usage)
    deadline=monotonic()+300
    def check(status,remaining,total):
        current=_stamp(source)
        if (authorized() is not True or monotonic()>=deadline or _canonical_root(root)!=(root,root_id)
                or current is None or current[:2]!=before[:2]):
            raise ValueError("modern RF source identity or approval changed")
        require_backup_space(root,snap,usage=usage)
    a=sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)
    b=sqlite3.connect(snap/name)
    try:
        a.execute("PRAGMA trusted_schema=OFF")
        b.execute("PRAGMA trusted_schema=OFF")
        b.execute("PRAGMA synchronous=FULL")
        a.backup(b,pages=128,sleep=.05,progress=check)
        check(0,0,0)
        b.execute("PRAGMA journal_mode=DELETE").fetchone()
        b.set_progress_handler(lambda:0 if authorized() is True else 1,65536)
        if b.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
            raise ValueError("modern RF backup integrity failure")
        _schema(b)
        check(0,0,0)
    finally:
        b.close();a.close()
    if any(os.path.lexists(str(snap/name)+suffix) for suffix in ("-wal","-shm","-journal")):
        raise ValueError("modern RF staged backup not closed")
    return True


def verified_backup(store,destination,include_aggregates=True,include_raw=False,audit_path=None,*,usage=None,scheduled_slot=None,authorized=None,desktop_binding=None,service_binding=None):
    if service_binding is not None:
        from .service_storage_topology import valid_service_backup_binding
        if (desktop_binding is not None or audit_path is not None
                or not valid_service_backup_binding(service_binding) or not callable(authorized)
                or include_raw is not True or include_aggregates is not True):
            raise ValueError("bound Service point requires complete observation scope and owner approval")
    if desktop_binding is not None:
        from .storage_locations import valid_desktop_backup_binding
        if not valid_desktop_backup_binding(desktop_binding) or not callable(authorized):
            raise ValueError("bound Desktop backup requires owner approval")
    if scheduled_slot is not None:
        if type(scheduled_slot) is not int or not 0<=scheduled_slot<253402214399 or not callable(authorized) or authorized() is not True:
            raise ValueError("scheduled backup reservation required")
    if authorized is not None and (not callable(authorized) or authorized() is not True):
        raise ValueError("backup approval required")
    dst=Path(destination).absolute()
    if dst.is_symlink() or getattr(dst,"is_junction",lambda:False)():
        raise ValueError("new backup directory outside data root required")
    dst=dst.resolve()
    if dst.exists() or dst==store.root.resolve() or store.root.resolve() in dst.parents:
        raise ValueError("new backup directory outside data root required")
    require_backup_space(store.root, dst, usage=usage)
    if authorized is None:
        dst.parent.mkdir(parents=True,exist_ok=True)
    elif authorized() is not True or not dst.parent.is_dir():
        raise ValueError("authorized backup destination unavailable")
    stage=dst.parent/(".awqm-stage-"+uuid4().hex)
    stage.mkdir()
    audit_source=None
    try:
        with ExitStack() as point_scope:
            from .investigation_history_archive import ARCHIVE_NAME,capture_investigation_projection
            portable=(desktop_binding is not None or service_binding is not None) and include_raw is True and include_aggregates is True
            projection=point_scope.enter_context(capture_investigation_projection(
                store.root/"hang-investigations.sqlite3",allowed=authorized)) if portable else None
            modern=point_scope.enter_context(_modern_owner_rf_point(store,authorized)) if portable else False
            snap=store.backup(stage/"snapshot",include_raw=include_raw,include_aggregates=include_aggregates,usage=usage)
            manifest=json.loads((snap/"manifest.json").read_text(encoding="utf-8"))
            manifest["format"]=1
            manifest["scope"]="radio-core-only"
            if desktop_binding is not None or service_binding is not None:
                # The independent study/job database mixes live authorization and
                # operator-owned records with observations. Never imply historical
                # coverage or publish its raw bytes as a portable point.
                manifest["investigation_history"]="excluded_preserve_current"
            if audit_path is not None and Path(audit_path).is_file():
                require_backup_space(store.root, dst, usage=usage)
                source=Path(audit_path).resolve()
                a=sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)
                b=sqlite3.connect(snap/"web-audit.db")
                try:
                    a.backup(b, pages=100, sleep=0.05)
                    if b.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("audit backup integrity failure")
                    b.execute("SELECT id,at,event FROM audit LIMIT 0")
                finally:a.close();b.close()
                manifest["files"].append("web-audit.db")
                manifest["scope"]="radio-core-audit"
                if not Path(audit_path).is_symlink():audit_source=source
            interests_path=store.root/"interests.db"
            if service_binding is None and interests_path.is_file() and not interests_path.is_symlink():
                require_backup_space(store.root, dst, usage=usage)
                source=interests_path.resolve()
                a=sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)
                b=sqlite3.connect(snap/"interests.db")
                try:
                    a.backup(b, pages=100, sleep=0.05)
                    if b.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("interests backup integrity failure")
                    verify_interest_schema(b)
                finally:a.close();b.close()
                manifest["files"].append("interests.db")
            if modern:
                if _backup_modern_owner_rf(store,snap,authorized=authorized,usage=usage) is not True:
                    raise ValueError("reviewed modern RF source disappeared")
                manifest["format"]=2
                manifest["include_modern_rf"]=True
                manifest["files"].append("hourly-rf-v2.db")
            if projection is not None:
                if projection.write(snap/ARCHIVE_NAME,created_at=manifest["created_at"],binding=desktop_binding or service_binding):
                    manifest["investigation_history"]="projection_v1"
                    manifest["files"].append(ARCHIVE_NAME)
                else:
                    manifest["investigation_history"]="not_present"
            manifest["sha256"]={name:digest(snap/name) for name in manifest["files"]}
            if scheduled_slot is not None:
                manifest["scheduled_slot"]=scheduled_slot
            if desktop_binding is not None:
                manifest["desktop_binding"]=desktop_binding
            if service_binding is not None:
                manifest["service_binding"]=service_binding
            write_json(snap/"manifest.json",manifest)
            if authorized is not None:
                # A user-authorized point is published only after validating
                # staged bytes and rechecking current owner approval.
                verify(snap)
                _validate_restored_incident_links(snap/"core.db")
                if authorized() is not True:
                    raise ValueError("backup approval changed")
                require_backup_space(store.root,dst,usage=usage)
        from .fs_safe import publish_new_directory
        publish_new_directory(snap,dst)
    finally:
        shutil.rmtree(stage,ignore_errors=True)
    # The durable snapshot already exists. Record only a successful publish,
    # and do not turn an audit-storage outage into an apparent failed backup.
    if audit_source is not None and audit_source.is_file() and not audit_source.is_symlink():
        try:
            AuditLog(audit_source).record(None,BACKUP_EVENT)
        except (OSError,sqlite3.Error):
            logging.getLogger(__name__).warning("verified backup audit unavailable")
    return dst

def _closed_core_authority(db,allowed):
    """A selectable observation point must not include a pending execution.

    Protected-job receipts are local idempotency/operator authority, not
    disposable historic observations. This check does not read or export
    command targets; active or unrecognized journal state blocks the point.
    """
    from .jobs import TERMINAL
    if allowed() is not True:raise PermissionError("observation point owner changed")
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    selected={"selected_detail_receipts","selected_detail_pending"}
    if tables & selected:
        if not selected<=tables:raise ValueError("selected detail receipt schema incomplete")
        expected=("receipt_id","controller","command","received_at","payload","payload_bytes")
        for table,fields in (("selected_detail_receipts",expected),
                             ("selected_detail_pending",("controller","receipt_id",*expected[2:]))):
            if tuple(row[1] for row in db.execute("PRAGMA table_xinfo("+table+")"))!=fields:
                raise ValueError("selected detail receipt schema unverified")
        if db.execute("SELECT 1 FROM selected_detail_pending LIMIT 1").fetchone():
            raise ValueError("selected detail receipt pending or unverified")
    jobs={"protected_jobs","protected_job_requests"}
    key=db.execute("SELECT value FROM metadata WHERE key='protected_job_key'").fetchall()
    if tables & jobs or key:
        import re
        if (not jobs<=tables or len(key)!=1 or type(key[0][0]) is not str
                or not re.fullmatch(r"[a-f0-9]{64}",key[0][0])):
            raise ValueError("protected job authority is not verifiable")
        expected={"protected_jobs":("scope","id","record"),"protected_job_requests":("scope","request","job","receipt")}
        for table,fields in expected.items():
            if tuple(row[1] for row in db.execute("PRAGMA table_xinfo("+table+")"))!=fields:
                raise ValueError("unknown protected job authority schema")
        if db.execute("SELECT 1 FROM protected_job_requests WHERE length(receipt)>65536 LIMIT 1").fetchone():
            raise ValueError("protected job receipt exceeds proof limit")
        if db.execute("""SELECT 1 FROM protected_job_requests r LEFT JOIN protected_jobs j
                       ON j.scope=r.scope AND j.id=r.job WHERE j.id IS NULL LIMIT 1""").fetchone():
            raise ValueError("protected job request relationship invalid")
        for count,(record,) in enumerate(db.execute(
                "SELECT CASE WHEN length(record)<=65536 THEN record END FROM protected_jobs"),1):
            if allowed() is not True or count>100000 or type(record) is not str:
                raise ValueError("protected job authority exceeds proof limits")
            value=json.loads(record)
            if type(value) is not dict or value.get("status") not in TERMINAL:
                raise ValueError("active or unknown protected job blocks observation point")
    if allowed() is not True:raise PermissionError("observation point owner changed")
    return tuple(key)


def verify(source,*,authorized=None,file_proofs=None):
    root=Path(source).resolve()
    with (root/"manifest.json").open("rb") as stream:
        payload=stream.read(4*1024*1024+1)
    if len(payload)>4*1024*1024:
        raise ValueError("backup manifest exceeds verification bound")
    m=json.loads(payload.decode("utf-8"))
    if type(m.get("format")) is not int or m["format"] not in (1,2) or m.get("scope") not in ("radio-core-only","radio-core-audit") or m.get("mode")!="diagnostic":
        raise ValueError("unsupported backup manifest")
    if "desktop_binding" in m:
        from .storage_locations import valid_desktop_backup_binding
        if not valid_desktop_backup_binding(m["desktop_binding"]):
            raise ValueError("invalid Desktop backup owner metadata")
    from .investigation_history_archive import ARCHIVE_NAME,verify_investigation_projection
    history=m.get("investigation_history")
    names=m.get("files")
    if ("investigation_history" in m and
            (history not in ("excluded_preserve_current","projection_v1","not_present")
             or not ("desktop_binding" in m or "service_binding" in m))):
        raise ValueError("unsupported investigation history scope")
    if type(names) is list and ((ARCHIVE_NAME in names)!=(history=="projection_v1")
            or history in ("projection_v1","not_present") and
            (m.get("include_raw") is not True or m.get("include_aggregates") is not True
             or type(m.get("created_at")) is not str)):
        raise ValueError("inconsistent investigation point scope")
    if "service_binding" in m:
        from .service_storage_topology import valid_service_backup_binding
        if ("desktop_binding" in m or m["scope"]!="radio-core-only"
                or m.get("include_raw") is not True or m.get("include_aggregates") is not True
                or not valid_service_backup_binding(m["service_binding"])
                or type(names) is not list or any(x in names for x in ("interests.db","web-audit.db"))):
            raise ValueError("invalid Service backup owner or observation scope metadata")
    hashes=m.get("sha256")
    if not isinstance(names,list) or not isinstance(hashes,dict) or len(names)>10000 or len(set(names))!=len(names) or set(names)!=set(hashes) or "core.db" not in names:
        raise ValueError("invalid manifest file list")
    if ("web-audit.db" in names)!=(m["scope"]=="radio-core-audit"):raise ValueError("backup scope mismatch")
    modern=m["format"]==2
    if (modern!=("hourly-rf-v2.db" in names)
            or modern and (m.get("include_modern_rf") is not True
                           or ("desktop_binding" in m)==("service_binding" in m) or m.get("include_raw") is not True
                           or m.get("include_aggregates") is not True)
            or not modern and "include_modern_rf" in m):
        raise ValueError("modern RF owner or backup scope mismatch")
    for name in names:
        if not isinstance(name,str) or not (name in ("core.db","web-audit.db","interests.db","hourly-rf-v2.db",ARCHIVE_NAME) or DAY.fullmatch(name) or MONTH.fullmatch(name)):
            raise ValueError("unsafe backup path")
        path=root/name
        if authorized is not None and authorized() is not True:
            raise PermissionError("backup verification approval or deadline changed")
        if path.is_symlink() or not path.is_file():
            raise ValueError("backup checksum mismatch")
        if file_proofs is None:
            measured=digest(path) if authorized is None else digest(path,authorized=authorized)
            expected=None
        else:
            from .storage_locations import ClosedCollectionFile,_data_stat
            expected=file_proofs.get(name)
            if (type(expected) is not ClosedCollectionFile or expected.name!=name
                    or _data_stat(path.lstat())!=(expected.identity,expected.size,expected.modified_ns)):
                raise ValueError("backup proof does not match the current member")
            measured=expected.sha256
        if measured!=hashes[name]:
            raise ValueError("backup checksum mismatch")
        c=sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)
        try:
            if authorized is not None:
                c.set_progress_handler(lambda:0 if authorized() is True else 1,65536)
            if c.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                raise ValueError("backup integrity failure")
            if name=="web-audit.db":
                c.execute("SELECT id,at,event FROM audit LIMIT 0")
            if name=="interests.db":
                verify_interest_schema(c)
            if name=="hourly-rf-v2.db":
                from .manual_history_modern_evidence import _schema
                from .manual_history_evidence import _closed_file
                if _closed_file(path) is None:raise ValueError("modern RF backup is not closed")
                _schema(c)
            if name==ARCHIVE_NAME:
                verify_investigation_projection(path,allowed=authorized or (lambda:True),
                    created_at=m.get("created_at"),binding=m.get("desktop_binding") or m.get("service_binding"))
            if name=="core.db":
                if c.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()!=(m["mode"],):
                    raise ValueError("backup mode mismatch")
                if c.execute("SELECT COUNT(*) FROM pending").fetchone()[0]:
                    raise ValueError("backup contains incomplete writes")
                if "desktop_binding" in m or "service_binding" in m:
                    _closed_core_authority(c,authorized or (lambda:True))
        finally:c.close()
        if expected is not None and _data_stat(path.lstat())!=(expected.identity,expected.size,expected.modified_ns):
            raise ValueError("backup member changed during SQLite verification")
    return m

def _validate_restored_incident_links(path,*,authorized=None):
    """Check stored relationship targets before publishing a restored directory.

    Hash/SQLite integrity does not establish logical relationship integrity.
    Older stores without an incident ledger remain supported. Read only the
    copied core, never modify the backup or repair historical evidence.
    """
    from .incidents import IDENT
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)
    try:
        if authorized is not None:
            db.set_progress_handler(lambda:0 if authorized() is True else 1,65536)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        from .common_incidents import validate_links
        validate_links(db, complete_ledgers=True)
        from .cluster_transition_archive import validate_restore_receipts
        validate_restore_receipts(db)
        required = {"rf_incidents", "rf_incident_events"}
        if not tables & required:
            return
        if not required <= tables:
            raise ValueError("restore incident relationship schema incomplete")
        for source, payload in db.execute("""SELECT incident_id,evidence FROM rf_incidents
                UNION ALL SELECT incident_id,evidence FROM rf_incident_events"""):
            try:
                evidence = json.loads(payload)
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValueError("restore incident relationship evidence invalid") from exc
            if not isinstance(evidence, dict):
                raise ValueError("restore incident relationship evidence invalid")
            repeat = evidence.get("repeat_observation")
            if repeat is not None:
                if not isinstance(repeat, dict):
                    raise ValueError("restore repeat incident reference invalid")
                target = repeat.get("prior_incident_id")
                ended = repeat.get("prior_ended_at")
                if (not isinstance(target, str) or not IDENT.fullmatch(target)
                        or target == source or type(ended) is not int):
                    raise ValueError("restore repeat incident reference invalid")
                if db.execute("SELECT ended_at FROM rf_incidents WHERE incident_id=?", (target,)).fetchone() != (ended,):
                    raise ValueError("restore repeat incident target unavailable")
            neighbors = evidence.get("neighbor_evidence", [])
            if not isinstance(neighbors, list):
                raise ValueError("restore peer incident evidence invalid")
            for item in neighbors:
                if not isinstance(item, dict):
                    raise ValueError("restore peer incident evidence invalid")
                if "peer_incident_id" not in item and "peer_incident_revision" not in item:
                    continue
                target = item.get("peer_incident_id")
                revision = item.get("peer_incident_revision")
                if (not isinstance(target, str) or not IDENT.fullmatch(target)
                        or target == source or type(revision) is not int or revision < 1
                        or revision > 9223372036854775807):
                    raise ValueError("restore peer incident reference invalid")
                if not db.execute("""SELECT 1 FROM rf_incidents i
                    JOIN rf_incident_events e ON e.incident_id=i.incident_id
                    WHERE i.incident_id=? AND i.evidence_rev>=? AND e.revision=?""",
                    (target, revision, revision)).fetchone():
                    raise ValueError("restore peer incident revision unavailable")
    finally:
        db.close()


def restore_new(source,destination):
    """Restore to a NEW local directory; never replace an existing database."""
    src=Path(source).resolve();dst=Path(destination).resolve()
    if dst.exists() or src==dst or src in dst.parents:
        raise ValueError("new restore directory outside backup required")
    m=verify(src)
    if m["format"]==2:raise ValueError("owner-bound restore review required")
    dst.parent.mkdir(parents=True,exist_ok=True)
    stage=dst.parent/(".awqm-restore-"+uuid4().hex)
    stage.mkdir()
    try:
        for name in m["files"]:
            shutil.copyfile(src/name,stage/name)
            if digest(stage/name)!=m["sha256"][name]:raise ValueError("backup changed during restore")
        _validate_restored_incident_links(stage/"core.db")
        # A backup without raw data cannot recreate historical partitions
        # from isolated late-arriving records. Mark those days retired.
        with Store(stage,mode=m["mode"]) as restored:
            with restored._db(stage/"core.db") as c:
                days=[r[0] for r in c.execute("SELECT day FROM aggregate_manifest")]
                for day in days:
                    if not (stage/f"radio_{day}.db").is_file():
                        c.execute("UPDATE aggregate_manifest SET retired=1 WHERE day=?",(day,))
        if dst.exists():raise FileExistsError(dst)
        stage.rename(dst)
    except BaseException:
        shutil.rmtree(stage,ignore_errors=True);raise
    return dst


def restore_live_protected(
    source,
    state_root,
    *,
    data_dir=None,
    stop_collection=None,
    background_maintenance=None,
    close_stores=None,
    reopen_stores=None,
    resume_collection=None,
    control_ledger=None,
    audit_hook=None,
):
    """UI-012 / V141-07 / FIX-02 protected online observation DB restore.

    Sequence:
    1. Acquire ControlLedger.begin_restore_fence() (blocks if active/unconfirmed reboot exists;
       NEVER touches <state_root>/control/).
    2. Stop collection & drain BackgroundMaintenance.
    3. Verify source backup & stage into isolated sibling directory.
    4. Drain/close ALL observation SQLite pools (preventing Windows WinError 32).
    5. Atomically swap current data_dir -> pre-restore backup and stage -> data_dir,
       rolling back cleanly on swap failure.
    6. Reopen stores, verify ControlLedger continuity is intact, release restore fence,
       and resume collection if requested.
    """
    from .control_ledger import ControlLedger

    src = Path(source).resolve()
    root = Path(state_root).resolve()
    dst = Path(data_dir).resolve() if data_dir is not None else (root / "data")
    control_dir = (root / "control").resolve()
    if dst == control_dir or control_dir in dst.parents or dst in control_dir.parents:
        raise ValueError("observation restore path must remain isolated from control/")
    if src == dst or src in dst.parents:
        raise ValueError("restore source must be outside live data directory")

    ledger = control_ledger if control_ledger is not None else ControlLedger(root)
    # Step 1: Acquire cross-session fence (raises ControlRestoreBlocked if reboot active/unconfirmed)
    ledger.begin_restore_fence()
    stage = None
    pre_backup = None
    swapped = False
    try:
        # Step 2: Stop live collection and background maintenance
        if callable(stop_collection):
            stop_collection()
        if background_maintenance is not None and hasattr(background_maintenance, "finish"):
            background_maintenance.finish()

        # Step 3: Verify backup integrity and stage outside live data_dir
        manifest = verify(src)
        if manifest["format"]==2:raise ValueError("owner-bound restore review required")
        dst.parent.mkdir(parents=True, exist_ok=True)
        stage = dst.parent / (".awqm-live-restore-" + uuid4().hex)
        stage.mkdir()
        for name in manifest["files"]:
            shutil.copyfile(src / name, stage / name)
            if digest(stage / name) != manifest["sha256"][name]:
                raise ValueError("backup changed during online restore")
        _validate_restored_incident_links(stage / "core.db")
        with Store(stage, mode=manifest["mode"]) as staged_store:
            with staged_store._db(stage / "core.db") as c:
                days = [r[0] for r in c.execute("SELECT day FROM aggregate_manifest")]
                for day in days:
                    if not (stage / f"radio_{day}.db").is_file():
                        c.execute("UPDATE aggregate_manifest SET retired=1 WHERE day=?", (day,))

        # Step 4: Drain and close all open observation SQLite connections (WinError 32 prevention)
        if callable(close_stores):
            close_stores()

        # Step 5: Atomic swap with automatic rollback if rename fails
        pre_backup = dst.parent / (".awqm-pre-restore-" + uuid4().hex)
        had_existing = dst.exists()
        if had_existing:
            dst.rename(pre_backup)
        try:
            stage.rename(dst)
            swapped = True
            stage = None
        except BaseException:
            if had_existing and pre_backup.exists() and not dst.exists():
                pre_backup.rename(dst)
            raise

        # Step 6: Reopen stores & confirm isolated control/ ledger continuity
        if callable(reopen_stores):
            reopen_stores()
        continuity = ledger.verify_continuity()
        if not continuity.get("ok"):
            raise RuntimeError("control_ledger_continuity_failed")
        if callable(audit_hook):
            audit_hook("desktop_backup_restored", "observation_db")
        if pre_backup is not None and pre_backup.exists():
            shutil.rmtree(pre_backup, ignore_errors=True)
            pre_backup = None
        return {
            "ok": True,
            "restored_files": list(manifest["files"]),
            "control_continuity": continuity,
        }
    except BaseException:
        if stage is not None and stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        if swapped and pre_backup is not None and pre_backup.exists():
            # Rollback swapped data if post-swap reopen failed
            failed_dst = dst.parent / (".awqm-failed-restore-" + uuid4().hex)
            if dst.exists():
                dst.rename(failed_dst)
            pre_backup.rename(dst)
            shutil.rmtree(failed_dst, ignore_errors=True)
        raise
    finally:
        ledger.end_restore_fence()
        if callable(resume_collection):
            resume_collection()

class BackgroundMaintenance:
    """Run one maintenance pass at a time while collection and heartbeat continue."""
    def __init__(self, maintenance):
        self.maintenance = maintenance
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="awqm-maintenance")
        self.pending = None
        self.last = None
        self.manual_lock=RLock()
        self.manual_id=None
        self.manual_future=None

    def submit_manual_backup(self,job,*,authorized):
        """Queue at most one explicitly confirmed local job on the same worker."""
        with self.manual_lock:
            if (not callable(authorized) or authorized() is not True
                    or self.maintenance.stop_requested.is_set() or job==self.manual_id
                    or self.manual_future is not None and not self.manual_future.done()):
                return False
            try:
                future=self.pool.submit(self.maintenance.manual_backup,authorized=authorized)
            except RuntimeError:
                return False
            self.manual_id,self.manual_future=job,future
            return True

    def manual_backup_status(self,job):
        with self.manual_lock:
            if not job or job!=self.manual_id or self.manual_future is None:return None
            if not self.manual_future.done():return {"state":"running","at":None}
            try:
                result,at=self.manual_future.result()
                return {"state":result.state,"at":at}
            except Exception:
                return {"state":"failed","at":None}

    def tick(self):
        if self.pending is not None:
            if self.pending.done():
                return self.finish()
            return {"status":"running"}
        with self.manual_lock:
            if self.manual_future is not None and not self.manual_future.done():
                return {"status":"running"}
            if self.last is not None and self.maintenance.clock() < self.maintenance.next_at:
                return self.last
            self.pending = self.pool.submit(self.maintenance.tick)
        return {"status":"running"}

    def finish(self):
        if self.pending is not None:
            job = self.pending
            self.pending = None
            self.last = job.result()
        return self.last

    def web_status(self, retention_enabled, archive_days):
        """Read-only, bounded summary of the last completed coordinator pass.

        Never serve filesystem paths, archive identifiers, raw incident data,
        exception text or credentials. No disk I/O on the HTTP thread.
        """
        from .backup_schedule import backup_schedule_event
        state = self.last or {}
        def timestamp(key):
            value = state.get(key)
            return value if type(value) is int and 0 <= value <= 253402300799 else None
        def level(key):
            value = state.get(key)
            return value if value in ("normal", "limited", "critical", "warning", "unknown") else "unknown"
        def byte_count(key):
            value = state.get(key)
            return value if type(value) is int and 0 <= value < 2**53 else None
        allowed = ("ok", "failed", "pending_writes", "disk_protection", "backup_deferred_disk",
                   "revision_changed", "cancelled", "maintenance_state_invalid", "maintenance_state_unwritable")
        current = getattr(self.maintenance, "hold_reason", None) or state.get("status")
        core_only = bool(getattr(self.maintenance, "core_only", False))
        raw_days = state.get("raw_history_days")
        if core_only:
            retention_days = {"raw": raw_days} if raw_days in (7, 14, 30) else {}
        else:
            retention_days = {"raw": 7, "five_minute": 30, "hourly": 365,
                              "association": 30, "closed_incident": 365, "audit": 365}
        if not core_only:
            protection = "unsupported"
        elif "raw_history_days" not in state:
            protection = "unknown"
        elif raw_days is None:
            protection = "disabled"
        elif raw_days not in (7, 14, 30):
            protection = "unknown"
        elif state.get("retention") == "disk_protection" or current == "disk_protection" or level("backup_disk_level") in ("limited", "critical"):
            protection = "disk_hold"
        else:
            protection = "conditional"
        return {
            "available": True,
            "status": "running" if self.pending is not None else current if current in allowed else "unknown",
            "last_attempt": timestamp("last_attempt"),
            "scheduled_backup_state": state.get("scheduled_backup_state") if state.get("scheduled_backup_state") in
                ("disabled","verified","failed","disk_protection","owner_unavailable","pending_writes","location_unavailable") else "unknown",
            "scheduled_backup_enabled": state.get("scheduled_backup_enabled") is True,
            "scheduled_backup_event":backup_schedule_event(state.get("scheduled_backup_event")),
            "scheduled_backup_slot": timestamp("scheduled_backup_slot"),
            "next_scheduled_backup": timestamp("next_scheduled_backup"),
            "last_scheduled_backup": timestamp("last_scheduled_backup"),
            "last_core_backup": timestamp("last_core_backup"),
            "last_aggregate_backup": timestamp("last_aggregate_backup"),
            "last_protection_backup": timestamp("raw_history_backup_at"),
            "protection_backup_status": protection,
            "disk_level": level("disk_level"), "backup_disk_level": level("backup_disk_level"),
            "database_bytes": byte_count("database_bytes"), "data_free_bytes": byte_count("data_free_bytes"),
            "backup_free_bytes": byte_count("backup_free_bytes"),
            "data_total_bytes": byte_count("data_total_bytes"),
            "backup_total_bytes": byte_count("backup_total_bytes"),
            "core_backup_interval_days": None,
            "aggregate_backup_interval_days": None,
            "core_only": core_only,
            # Legacy selections remain readable for migration/audit but
            # never activate periodic deletion in the approved manual-only flow.
            "retention_enabled": False,
            "retention_days": retention_days,
            "archive_expiration_days": None if core_only else archive_days,
            "last_retention_attempt": timestamp("last_retention_attempt"),
            "last_archive_retention_attempt": timestamp("last_archive_retention_attempt"),
            "policy_editable": False,
        }

    def close(self):
        self.maintenance.stop_requested.set()
        self.pool.shutdown(wait=True)
        self.finish()


class Maintenance:
    def __init__(self,store,backup_root,clock=time.time,usage=shutil.disk_usage,retention=None,audit_path=None,
                 archive_days=None,retire_cl02=False,*,core_only=False,raw_history_choice=None,desktop=False,
                 backup_schedule_root=None,backup_owner_authorized=None,existing_backup_root=False,
                 scheduled_service_owner=None):
        self.store=store
        self.existing_backup_root=existing_backup_root
        self.backup_root=Path(backup_root) if existing_backup_root else Path(backup_root).resolve()
        if self.backup_root==store.root.resolve() or store.root.resolve() in self.backup_root.parents:
            raise ValueError("backup root must be outside data root")
        self.path = safe_path(store.root, "maintenance.json") if desktop else store.root / "maintenance.json"
        self.desktop = desktop
        self.hold_reason = None
        if desktop:
            # A damaged summary cannot authorize cleanup, retention or a new backup.
            # Preserve its bytes and leave the diagnostic writer available.
            try:
                raw = self.path.read_bytes()
            except FileNotFoundError:
                raw = b"{}"
            try:
                self.state = json.loads(raw.decode("utf-8-sig"))
                # Require the exact encoding accepted by write_json before
                # allowing future maintenance passes to persist this state.
                json.dumps(self.state, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (ValueError, RecursionError):
                self.state = None
            if not isinstance(self.state, dict):
                self.hold_reason = "maintenance_state_invalid"
                self.state = {"status": self.hold_reason}
        if not self.hold_reason and not existing_backup_root:
            self.backup_root.mkdir(parents=True,exist_ok=True)
        self.core_only=bool(core_only)
        self.raw_history_choice=raw_history_choice
        self._raw_backup_receipt = None
        self._raw_backup_check = None
        self.archive_retention = ArchiveRetention(store, backup_root, archive_days) if archive_days is not None and not self.core_only else None
        self.clock=clock;self.usage=usage;self.retention=retention;self.audit_path=audit_path
        self.retire_cl02=bool(retire_cl02)
        if not desktop:
            self.state=json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.next_at=0
        self.stop_requested = Event()
        from .backup_schedule import BackupScheduleStore
        self.backup_schedule=(BackupScheduleStore(backup_schedule_root)
            if backup_schedule_root is not None and callable(backup_owner_authorized) else None)
        self.backup_owner_authorized=backup_owner_authorized
        self.scheduled_service_owner=scheduled_service_owner

    def manual_backup(self,*,authorized):
        from .backup_schedule import run_manual_backup,BackupRun
        from .control_ledger import settings_restore_guard
        def admitted():
            try:
                return (self.backup_schedule is not None and not self.stop_requested.is_set()
                        and not self.hold_reason and self.backup_owner_authorized() is True
                        and authorized() is True)
            except Exception:
                return False
        if not admitted():return BackupRun("owner_unavailable"),None
        try:
            # The Service gate is a read-only admission check. Its strict
            # Windows mutex must not create a caller-owned control folder or
            # fall back to a session-local lock, even in the fixed topology.
            with settings_restore_guard(self.backup_schedule.root,strict_global=not self.desktop):
                events=None
                if self.desktop:
                    from .backup_operation_events import BackupOperationEvents
                    events=BackupOperationEvents(self.backup_schedule.root)
                    events.publish("manual_backup","pending",at=int(self.clock()),authorized=admitted)
                try:
                    result=run_manual_backup(self.store,self.backup_root,confirmed=True,
                                authorized=admitted,usage=self.usage,
                                desktop_state=self.backup_schedule.root if self.desktop else None,
                                **({"service_owner":self.scheduled_service_owner}
                                   if self.scheduled_service_owner is not None else {}))
                except (OSError,ValueError,RuntimeError,sqlite3.Error):
                    result=BackupRun("failed")
                at=int(self.clock())
                if events is not None:
                    try:events.publish("manual_backup",result.state,at=at,authorized=admitted)
                    except (OSError,ValueError,RuntimeError):pass
                return result,at if result.state=="verified" else None
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            return BackupRun("failed"),None

    def _tick_scheduled_backup(self,now):
        from .backup_schedule import BackupRun,backup_schedule_transition,run_due_backup,schedule_window
        from .control_ledger import settings_restore_guard
        if self.backup_schedule is None:
            return
        def admitted():
            return not self.stop_requested.is_set() and self.backup_owner_authorized() is True
        due,next_at=None,None
        def record_event(result):
            if due is not None:
                state=backup_schedule_transition(self.state.get("scheduled_backup_event"),result,
                    at=int(self.clock()),due=due,next_at=next_at)
                if state is not None:
                    self.state["scheduled_backup_event"]=state
        try:
            record=self.backup_schedule.read()
            self.state["scheduled_backup_enabled"]=record.policy.enabled
            due,next_at=schedule_window(record.policy,now,last_claimed=record.last_claimed)
            self.state["next_scheduled_backup"]=next_at
            if not record.policy.enabled:
                self.state["scheduled_backup_state"]="disabled"
                return
            if record.reserve(now) is None:
                return
            if not admitted():
                self.state["scheduled_backup_state"]="owner_unavailable"
                record_event(BackupRun("owner_unavailable"))
                return
            # The Service gate is a read-only admission check. Its strict
            # Windows mutex must not create a caller-owned control folder or
            # fall back to a session-local lock, even in the fixed topology.
            with settings_restore_guard(self.backup_schedule.root,strict_global=not self.desktop):
                result=run_due_backup(self.store,self.backup_schedule,self.backup_root,now,
                    authorized=admitted,usage=self.usage,
                    desktop_state=self.backup_schedule.root if self.desktop else None,
                            **({"service_owner":self.scheduled_service_owner}
                               if self.scheduled_service_owner is not None else {}))
            if result.state!="not_due":
                self.state["scheduled_backup_state"]=result.state
                self.state["scheduled_backup_slot"]=result.slot
                if result.state=="verified":
                    self.state["last_scheduled_backup"]=int(self.clock())
                record_event(result)
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            self.state["scheduled_backup_state"]="failed"
            record_event(BackupRun("failed"))

    def _raw_backup_files(self, backup, now, *, created=False):
        """Reuse a verified immutable backup until a file changes or the daily review is due."""
        def stamps(names):
            result = []
            for name in ("manifest.json", *names):
                path = safe_path(backup, name)
                info = path.stat()
                result.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
            return tuple(result)

        receipt = self._raw_backup_receipt
        if receipt and receipt[0] == backup and 0 <= now - receipt[1] < 86400:
            _, _, files, checked = receipt
            if stamps(files) == checked:
                return files
        # Creation already checked each SQLite copy and hashed its bytes before publication.
        # A cold or changed backup must pass full verification before any partition is retired.
        if created:
            manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        else:
            if self._raw_backup_check and self._raw_backup_check[0] == backup:
                elapsed = now - self._raw_backup_check[1]
                if 0 <= elapsed < 86400:
                    raise ValueError("aggregate backup changed since verification")
            self._raw_backup_check = (backup, now)
            manifest = verify(backup)
        if manifest.get("include_aggregates") is not True:
            raise ValueError("verified aggregate backup required")
        files = tuple(manifest["files"])
        self._raw_backup_receipt = (backup, now, files, stamps(files))
        return files

    def _selected_raw_history(self, now, days, backup_level):
        """Process at most one closed raw partition on this background maintenance turn."""
        from .retention import raw_day_hold, readonly
        cutoff = day_start(day_for(now)) - days * 86400
        eligible = sorted(m[1] for path in self.store.root.glob("radio_*.db")
                          if (m := DAY.fullmatch(path.name)) and day_start(m[1]) + 86400 <= cutoff)
        if not eligible or self.stop_requested.is_set():
            return "idle"
        if backup_level in ("critical", "limited"):
            return "disk_protection"
        # One held or invalid partition must not repeatedly hash a weekly backup or
        # monopolize a backlog. A change to the chosen window starts a fresh review.
        attempts = self.state.get("raw_history_attempts", {})
        if self.state.get("raw_history_window") != days or not isinstance(attempts, dict):
            attempts = {}
        attempts = {day: at for day, at in attempts.items()
                    if day in eligible and type(at) is int and 0 <= now - at < 86400}
        self.state.update(raw_history_attempts=attempts, raw_history_window=days)
        eligible = [day for day in eligible if day not in attempts]
        if not eligible:
            return "cooldown"
        cursor = self.state.get("raw_history_cursor", "")
        day = next((d for d in eligible if d > cursor), eligible[0])
        self.state["raw_history_cursor"] = day
        attempts[day] = now
        with self.store.lock, self.store._read_db(self.store.root / "core.db") as db:
            complete = db.execute("SELECT 1 FROM aggregate_manifest WHERE day=? AND revision=completed_revision "
                                  "AND raw_count IS NOT NULL", (day,)).fetchone()
        if not complete:
            self.store.aggregate_day(day, now, cancel=self.stop_requested)
        if self.stop_requested.is_set() or self.store.pending_count():
            return "pending_writes"
        created = False
        name = self.state.get("raw_history_backup")
        if (not isinstance(name, str) or not name.startswith("aggregate-") or Path(name).name != name
                or not (self.backup_root / name).is_dir()
                or now - self.state.get("raw_history_backup_at", 0) >= 7 * 86400):
            name = f"aggregate-{now}-{uuid4().hex[:8]}"
            verified_backup(self.store, self.backup_root / name, include_aggregates=True, usage=self.usage)
            self.state.update(raw_history_backup=name, raw_history_backup_at=now)
            created = True
        backup = self.backup_root / name
        if backup.is_symlink() or backup.resolve().parent != self.backup_root:
            return "verified_backup_required"
        files = self._raw_backup_files(backup, now, created=created)
        with self.store.lock:
            if self.store.pending_count():
                return "pending_writes"
            with self.store._read_db(self.store.root / "core.db") as db, readonly(backup / "core.db") as saved:
                reason = raw_day_hold(self.store, db, saved, backup, day, set(files))
            if reason:
                return reason
            with self.raw_history_choice.lock:
                if self.stop_requested.is_set() or self.raw_history_choice.get() != days:
                    return "choice_changed"
                return "retired" if self.store.prune_raw(now, [day], days=days) else "held"

    def tick(self,force=False):
        """Run non-destructive measurement and aggregation maintenance.

        Periodic work never dispatches a retention deletion. A stored
        retention window can inform review, but does not authorize removal.
        """
        now=int(self.clock())
        if not force and now<self.next_at:return dict(self.state)
        self.next_at=now+300
        self.state.update(last_attempt=now,error=None)
        persist = not self.hold_reason
        try:
            data_total,data_free,level = _measure_volume(self.usage,self.store.root)
            if self.existing_backup_root and (not callable(self.backup_owner_authorized)
                    or self.backup_owner_authorized() is not True):
                backup_total,backup_free,backup_level=None,None,"unknown"
            else:
                backup_total,backup_free,backup_level = _measure_volume(self.usage,self.backup_root)
            self.state.update(disk_level=level,backup_disk_level=backup_level,
                              data_free_bytes=data_free,backup_free_bytes=backup_free,
                              data_total_bytes=data_total,backup_total_bytes=backup_total,
                              database_bytes=None)
            if self.hold_reason:
                # Keep WAL reusable only when the actual data volume is measured.
                if level not in ("critical","unknown") and not self.stop_requested.is_set():
                    self.state["wal_checkpoint"] = self.store.checkpoint_wal(allow_truncate=False)
                return dict(self.state)
            if level in ("critical","unknown"):
                # Report in memory; even a passive checkpoint and replacing
                # maintenance.json can consume space at the wrong time.
                persist = False
                self.state["status"] = "disk_protection"
                self.state.pop("wal_checkpoint", None)
                return dict(self.state)
            # Read cached summaries from the web. Stat only the immediate SQLite
            # files on the maintenance thread; WAL/SHM can disappear mid-pass.
            try:
                with os.scandir(self.store.root) as entries:
                    self.state["database_bytes"]=sum(e.stat(follow_symlinks=False).st_size for e in entries
                        if e.name.endswith((".db",".db-wal",".db-shm")) and e.is_file(follow_symlinks=False))
            except OSError:
                self.state["database_bytes"]=None
            pending = bool(self.store.pending_count())
            self.state["wal_checkpoint"] = self.store.checkpoint_wal(allow_truncate=not pending and not self.core_only)
            if pending:
                self.state["status"]="pending_writes";return dict(self.state)
            if level in ("limited","critical"):
                self.state["status"]="disk_protection";return dict(self.state)
            # Neither the previous installation settings nor a scheduled
            # maintenance tick is explicit approval of any deletion target.
            self.state.pop("ap_cleanup",None)
            self.state["retention"]="disabled_core_only" if self.core_only else "manual_approval_required"
            self.state["archive_retention"]="disabled"
            self._tick_scheduled_backup(now)
            if self.core_only:
                self.state["status"]="ok"
                self.state["raw_history_days"] = (
                    self.raw_history_choice.get() if self.raw_history_choice is not None else None)
                self.state.pop("raw_history_window",None)
                self.state.pop("raw_history_attempts",None)
                return dict(self.state)
            today=day_for(now)
            with self.store.lock,self.store._read_db(self.store.root/"core.db") as c:
                done={r[0] for r in c.execute("SELECT day FROM aggregate_manifest WHERE completed_revision=revision AND raw_count IS NOT NULL")}
            days=sorted(m[1] for p in self.store.root.glob("radio_*.db") if (m:=DAY.fullmatch(p.name)) and m[1]<today and m[1] not in done)
            # Scope remains opt-in. Do not compete with a closed-day rebuild.
            if (not days and not self.stop_requested.is_set()
                    and now - self.state.get("last_optimize_attempt", -10**12) >= 86400):
                self.state["last_optimize_attempt"] = now
                if self.store.optimize_idle(usage=self.usage):
                    self.state["last_optimize"] = now
            if days:
                self.store.aggregate_day(days[0],now,cancel=self.stop_requested)
                self.state["last_aggregated_day"]=days[0]
            from .rf_store import RFStore
            rf_rollups=RFStore(self.store).maintain_rollups(now,max_buckets=64,cancel=self.stop_requested)
            if any(rf_rollups.values()):
                self.state["rf_rollups"]=rf_rollups
            # Legacy daily/weekly timestamps are historical records, not
            # permission to start the new explicitly enabled backup schedule.
            self.state["status"]="ok"
        except AggregateRevisionChanged:
            # New observations invalidated this pass. The next tick rebuilds the day.
            self.state.update(status="revision_changed",error=None)
        except AggregateCancelled:
            self.state.update(status="cancelled",error=None)
        except (OSError,ValueError,RuntimeError,sqlite3.Error,TypeError) as exc:
            self.state.update(status="failed",error=type(exc).__name__)
        finally:
            if persist:
                try:
                    write_json(self.path,self.state)
                except OSError:
                    if not self.desktop:
                        raise
                    # Only the optional summary failed. Never advance its
                    # watermarks or run another retention pass this session.
                    self.hold_reason = "maintenance_state_unwritable"
                    self.state = {"status": self.hold_reason}
        return dict(self.state)
