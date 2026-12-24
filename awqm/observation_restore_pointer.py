"""Explicit observation restore to a new directory, never replacing live files.

Backend only. The caller must already hold the collection/maintenance
owner gate and keep writers and observation connections closed throughout.
The control fence is acquired here. This is not a route or activation API.
"""
from dataclasses import dataclass,replace
from contextlib import ExitStack,closing,contextmanager
from pathlib import Path
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from uuid import uuid4

from .control_ledger import ControlLedger
from .maintenance import _validate_restored_incident_links
from .storage import DAY,MONTH
from .storage_locations import (LocationPreview,LocationSelection,LocationSelectionStore,
    _SELECTION_LOCK,_backup_inventory,_backup_space,_collection_file_proof,_data_stat,
    _directory,_mkdir_storage_stage,_open_storage_stage_file,capture_closed_collection,prove_location_writable,read_restore_pointer_receipt,
    _overlaps,_synced,_system_protected_roots,
    StorageRestoreRecoveryRequired,desktop_backup_binding,_verify_collection_operator_tables)


@dataclass(frozen=True,slots=True,repr=False)
class ObservationRestorePreview:
    location: LocationPreview
    selection: LocationSelection
    snapshot: object
    current: tuple
    files: tuple
    total_bytes: int
    preserved: tuple=()
    owner_bound: bool=False
    fixed_source: bool=False
    fixed_private: tuple=()
    empty_association_omitted: bool=False


def _observation(name):
    return name in ("core.db","hourly-rf-v2.db","investigation-history-v1.db") or bool(DAY.fullmatch(name) or MONTH.fullmatch(name))


_PRESERVE=frozenset(("interests.db","ap-focus.db","user-interventions.db",
                     "hang-investigations.sqlite3","maintenance.json"))


def _verify_preserved(root,files,allowed):
    for file in files:
        if allowed() is not True:
            raise PermissionError("restore owner gate changed")
        path=root/file.name
        if file.name not in _PRESERVE:
            raise ValueError("collection contains separately scoped data")
        if file.name=="maintenance.json":
            if not 0<file.size<=1024*1024:
                raise ValueError("maintenance policy is not verifiable")
            with path.open("rb") as stream:
                raw=stream.read(1024*1024+1)
            def unique(pairs):
                result={}
                for key,value in pairs:
                    if key in result:raise ValueError("duplicate maintenance field")
                    result[key]=value
                return result
            if type(json.loads(raw.decode("utf-8-sig"),object_pairs_hook=unique)) is not dict:
                raise ValueError("maintenance policy is not verifiable")
        else:
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                _verify_collection_operator_tables(db,file.name)
                if file.name=="hang-investigations.sqlite3" and db.execute(
                        "SELECT 1 FROM hang_investigations WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
                    raise ValueError("active investigation blocks storage restore")


class RestoreOperatorRecordsChanged(ValueError):
    """The selected observation core cannot preserve current operator decisions."""


def _require_same_core_operator_records(current,backup,allowed):
    """Never swap older operator decisions in for newer decisions in core.db."""
    from itertools import zip_longest
    sentinel=object()
    with (closing(sqlite3.connect(current.as_uri()+"?mode=ro&immutable=1",uri=True)) as a,
          closing(sqlite3.connect(backup.as_uri()+"?mode=ro&immutable=1",uri=True)) as b):
        from .maintenance import _closed_core_authority
        for db in (a,b):
            db.set_progress_handler(lambda:0 if allowed() is True else 1,65536)
        if _closed_core_authority(a,allowed)!=_closed_core_authority(b,allowed):
            raise RestoreOperatorRecordsChanged("backup would displace protected job owner authority")
        for table in ("rf_incident_reviews","hang_operator_actions","protected_jobs","protected_job_requests"):
            def rows(db):
                fields=db.execute("PRAGMA table_info("+table+")").fetchall()
                if not fields:return (),iter(())
                fields=tuple(r[1] for r in fields)
                order=",".join(str(i+1) for i in range(len(fields)))
                return fields,db.execute("SELECT * FROM "+table+" ORDER BY "+order)
            ca,aa=rows(a)
            cb,bb=rows(b)
            if ca!=cb and ca and cb:
                raise RestoreOperatorRecordsChanged("operator record schema differs")
            for index,(old,new) in enumerate(zip_longest(aa,bb,fillvalue=sentinel)):
                if allowed() is not True or index>=100000 or old!=new:
                    raise RestoreOperatorRecordsChanged("backup would displace current operator records")


def _verify_empty_association(path,allowed):
    """Admit only an exact recognized, logically empty client ledger.

    Never copy the original SQLite bytes, including possible free-page
    remnants. The current original stays in custody. A runtime with its
    existing separately approved policy may initialize a new empty schema.
    """
    if allowed() is not True:raise PermissionError("association scope changed")
    before=_data_stat(path.lstat())
    if any(os.path.lexists(str(path)+suffix) for suffix in ("-wal","-shm","-journal")):
        raise PermissionError("association history is not closed")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        db.set_progress_handler(lambda:0 if allowed() is True else 1,65536)
        db.execute("PRAGMA trusted_schema=OFF")
        objects=db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
        columns=db.execute("PRAGMA table_xinfo(association_segments)").fetchall()
        signature=hashlib.sha256(json.dumps([objects,columns],sort_keys=True,separators=(",",":")).encode()).hexdigest()
        if (signature!="7071c5d83699bc2de1b914d638f9c8ec1355e9ba6c92b80b9bfcfd4da31f71b0"
                or db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]
                or db.execute("SELECT 1 FROM association_segments LIMIT 1").fetchone() is not None):
            raise PermissionError("separately approved association history blocks observation restore")
    if (allowed() is not True or _data_stat(path.lstat())!=before
            or any(os.path.lexists(str(path)+suffix) for suffix in ("-wal","-shm","-journal"))):
        raise PermissionError("association scope changed")


def preview_observation_restore(location,snapshot_name,selection,*,quiescent,owner_state=None,
                                service_owner=None,service_state=None,service_acl=None):
    if (type(location) is not LocationPreview or location.kind!="collection"
            or type(selection) is not LocationSelection or type(snapshot_name) is not str
            or (location.source,location.other)!=(selection.collection,selection.backup)
            or location.identities[:2]!=selection.identities):
        raise ValueError("exact existing storage and backup selection required")
    fixed_source=False
    fixed_private=()
    source_inventory=None
    if service_owner is not None:
        from .service_storage_topology import service_backup_binding,fixed_service_private_proof,service_collection_members
        from .service_config import safe_path
        from .storage_locations import _owner_state_directory
        if (service_state is None or _owner_state_directory(service_state)!=(Path(service_state),service_owner[2])
                or location.identities[3]!=service_owner[2]):
            raise ValueError("exact canonical Service state required")
        fixed_source=location.source==safe_path(service_state,"data")
        if fixed_source:
            if not callable(service_acl):raise PermissionError("fixed Service leaf ACL evidence required")
            fixed_private=fixed_service_private_proof(service_state,location.source,check_acl=service_acl)
            def source_inventory(root):
                if (quiescent() is not True or fixed_service_private_proof(service_state,root,check_acl=service_acl)!=fixed_private):
                    raise ValueError("fixed Service private leaf changed")
                return service_collection_members(service_state,root,check_acl=service_acl)
        if owner_state is not None or selection.binding!=service_owner or selection.revision<1:
            raise ValueError("exact previously selected Service storage required")
        expected_marker=("service_binding",service_backup_binding(service_owner))
    elif owner_state is not None:
        expected_marker=("desktop_binding",desktop_backup_binding(owner_state))
    else:
        expected_marker=None
    # The old active source can legitimately be larger than the requested
    # older backup. Measure it only for immutable source verification; the
    # write/capacity limit stays the separately approved restore estimate.
    if expected_marker is not None:
        source_total=0
        names=source_inventory(location.source) if source_inventory is not None else (p.name for p in location.source.iterdir())
        for index,name in enumerate(names):
            if index>=10000 or quiescent() is not True:
                raise ValueError("current observation inventory is unavailable")
            source_total+=_data_stat((location.source/name).lstat())[1]
        live_location=replace(location,copy_bytes=max(location.copy_bytes,source_total))
    else:
        live_location=location
    live=capture_closed_collection(live_location,quiescent=quiescent,service_source_inventory=source_inventory)
    # Do not drop policy, separately authorized history or operator state in
    # an observation-only cutover. Later callers must classify these first.
    empty_association=service_owner is not None and any(f.name=="association.db" for f in live.files)
    if empty_association:_verify_empty_association(location.source/"association.db",quiescent)
    preserved=tuple(f for f in live.files if not _observation(f.name)
                    and not (empty_association and f.name=="association.db"))
    owner_bound=expected_marker is not None
    if preserved:
        if not owner_bound:
            raise ValueError("collection contains separately scoped data")
        _verify_preserved(location.source,preserved,quiescent)
    snapshots=_backup_inventory(location.other,quiescent,
        selected_name=snapshot_name if owner_bound else None)
    chosen=next((s for s in snapshots if s.name==snapshot_name),None)
    if chosen is None:raise ValueError("selected verified backup unavailable")
    if owner_bound:
        marker=location.other/snapshot_name/"manifest.json"
        if _collection_file_proof(marker,quiescent=quiescent)!=next(
                f for f in chosen.files if f.name=="manifest.json"):
            raise ValueError("backup owner evidence changed")
        with marker.open("rb") as stream:
            data=json.loads(stream.read(4*1024*1024+1))
        if (data.get(expected_marker[0])!=expected_marker[1]
                or data.get("include_raw") is not True or data.get("include_aggregates") is not True):
            raise ValueError("backup owner or scope is not verified")
    observations=tuple(f for f in chosen.files if _observation(f.name))
    live_modern=any(f.name=="hourly-rf-v2.db" for f in live.files)
    saved_modern=any(f.name=="hourly-rf-v2.db" for f in observations)
    if live_modern and not saved_modern or saved_modern and not owner_bound:
        raise ValueError("the modern RF point must be covered by an exact owner-bound backup")
    if owner_bound:
        _verify_restorable(location.other/snapshot_name,observations,allowed=quiescent)
        _require_same_core_operator_records(location.source/"core.db",
            location.other/snapshot_name/"core.db",quiescent)
    files=tuple(sorted((*observations,*preserved),key=lambda f:f.name))
    total=sum(f.size for f in files)
    if not files or total>location.copy_bytes:
        raise ValueError("restore exceeds approved copy estimate")
    if capture_closed_collection(live_location,quiescent=quiescent,service_source_inventory=source_inventory).files!=live.files:
        raise ValueError("current observation storage changed")
    return ObservationRestorePreview(location,selection,chosen,live.files,files,total,preserved,owner_bound,
                                     fixed_source,fixed_private,empty_association)


def _verify_restorable(directory,files,*,allowed=None):
    names={f.name for f in files}
    if allowed is not None and allowed() is not True:
        raise PermissionError("restore verification deadline or owner changed")
    if "investigation-history-v1.db" in names:
        from .investigation_history_archive import verify_investigation_projection
        if allowed is None:raise ValueError("historical investigation archive requires owner gate")
        verify_investigation_projection(directory/"investigation-history-v1.db",allowed=allowed)
    if "hourly-rf-v2.db" in names:
        if allowed is None:raise ValueError("modern RF restore owner gate required")
        from .manual_history_modern_evidence import _schema
        with closing(sqlite3.connect((directory/"hourly-rf-v2.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            db.set_progress_handler(lambda:0 if allowed() is True else 1,65536)
            db.execute("PRAGMA trusted_schema=OFF")
            _schema(db)
    if allowed is None:
        _validate_restored_incident_links(directory/"core.db")
    else:
        _validate_restored_incident_links(directory/"core.db",authorized=allowed)
    with closing(sqlite3.connect((directory/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        if allowed is not None:db.set_progress_handler(lambda:0 if allowed() is True else 1,65536)
        if (db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]
                or db.execute("SELECT COUNT(*) FROM pending").fetchone()!=(0,)):
            raise ValueError("restored observation data failed integrity checks")
        from .maintenance import _closed_core_authority
        _closed_core_authority(db,allowed or (lambda:True))
        # This bounded exact-copy backend does not manufacture state for
        # legacy incomplete raw backups. Never silently repair/recreate it.
        for day, in db.execute("SELECT day FROM aggregate_manifest WHERE retired=0"):
            if f"radio_{day}.db" not in names:
                raise ValueError("backup has an active partition without raw history")



def _selection_receipt(selection):
    return hashlib.sha256(selection.encode()).hexdigest()


def _inventory_digest(files):
    return hashlib.sha256(json.dumps([(f.name,f.size,f.sha256) for f in files],
                                    separators=(",",":")).encode("utf-8")).hexdigest()


def _fixed_receipt_metadata(receipt,allowed):
    if receipt["version"]!=4:return ()
    from .service_storage_topology import fixed_service_private_proof
    from .windows_security import check_acl
    original=Path(receipt["retained_root"][0])
    state=original.parent
    sid=receipt["binding"][1]
    acl=lambda p:check_acl(p,sid) if sys.platform=="win32" else None
    expected=tuple((name,tuple(identity),size,modified) for name,identity,size,modified in receipt["fixed_private"])
    if allowed() is not True or fixed_service_private_proof(state,original,check_acl=acl)!=expected:
        raise StorageRestoreRecoveryRequired("fixed Service private metadata changed during restore")
    return expected


def _inspect_recovery_data(path,receipt,actual,quiescent):
    if not callable(quiescent) or quiescent() is not True:
        raise PermissionError("storage owner must remain quiescent")
    identity=_directory(path)[1]
    fixed=_fixed_receipt_metadata(receipt,quiescent)
    omitted={f[0] for f in fixed} if receipt["version"]==4 and path==Path(receipt["retained_root"][0]) else set()
    names=[]
    for p in path.iterdir():
        if p.name in omitted:continue
        association=(receipt["binding"][0]=="service" and p.name=="association.db"
                     and (actual=="original_selected" or receipt["version"]==2))
        if len(names)>=10000 or not (_observation(p.name) or p.name in _PRESERVE or association):
            raise StorageRestoreRecoveryRequired("unrecognized observation inventory")
        if association:_verify_empty_association(p,quiescent)
        names.append(p.name)
    names=tuple(sorted(names))
    files=tuple(_collection_file_proof(path/name,quiescent=quiescent) for name in names)
    key="old_inventory" if actual=="original_selected" else "new_inventory"
    if (not any(name=="core.db" for name in names) or _inventory_digest(files)!=receipt[key]
            or _directory(path)[1]!=identity or tuple(sorted(p.name for p in path.iterdir() if p.name not in omitted))!=names):
        raise StorageRestoreRecoveryRequired("observation inventory changed since restore")
    _fixed_receipt_metadata(receipt,quiescent)
    if actual=="verified_copy_selected":
        _verify_restorable(path,files,allowed=quiescent)
        _verify_preserved(path,tuple(f for f in files if f.name in _PRESERVE),quiescent)


def inspect_observation_restore_recovery(store):
    """Report exactly which pointer survived; do not release any fence."""
    if type(store) is not LocationSelectionStore or store.owner is None:
        raise StorageRestoreRecoveryRequired("exact owner scope required")
    receipt=read_restore_pointer_receipt(store.root)
    if receipt is None:return "none"
    binding=json.loads(json.dumps(store._binding()))
    if receipt["binding"]!=binding:
        raise StorageRestoreRecoveryRequired("restore receipt belongs to another owner")
    if receipt["phase"]=="closed":return "closed"
    saved=_selection_receipt(store.read())
    if saved==receipt["old"]:return "original_selected"
    if receipt["phase"]=="ready" and saved==receipt["new"]:return "verified_copy_selected"
    raise StorageRestoreRecoveryRequired("restore pointer outcome is ambiguous")


def _persist_pointer_receipt(store,journal,*,allowed=None):
    from .fs_safe import atomic_write_bytes
    from .service_config import safe_path
    path=safe_path(store.root,"config/observation-restore-pointer.json")
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    payload=json.dumps(journal,sort_keys=True,separators=(",",":")).encode("utf-8")
    if store.owner=="service" and sys.platform=="win32":
        from .service_storage_security import publish_service_selection
        if store._stopped_service_owner is None or not callable(allowed) or allowed() is not True:
            raise PermissionError("stopped Service receipt publication requires current approval")
        scope=store._binding()
        previous=read_restore_pointer_receipt(store.root)
        publish_service_selection(path,payload,scope[1],authorized=allowed,current_expected=lambda:
            store._binding()==scope and read_restore_pointer_receipt(store.root)==previous)
    else:
        atomic_write_bytes(path,payload)
    if read_restore_pointer_receipt(store.root)!=json.loads(json.dumps(journal)):
        raise StorageRestoreRecoveryRequired("restore receipt could not be verified")


def _prepare_service_control_ledger(store,scope,allowed):
    """Create only new trusted ledger members, never fix an existing ACL."""
    if sys.platform!="win32":return
    from .service_storage_security import mkdir_service_stage,open_service_stage_file
    from .windows_security import check_acl
    from .control_ledger import _reset_ledger_inventory
    from .service_config import safe_path
    if allowed() is not True or store._binding()!=scope:
        raise PermissionError("Service control scope changed")
    folder=safe_path(store.root,"control")
    path=safe_path(store.root,"control/control-ledger.db")
    sid=scope[1]
    if not os.path.lexists(folder):
        mkdir_service_stage(folder,sid)
    _directory(folder);check_acl(folder,sid)
    names={p.name for p in folder.iterdir()}
    members={"control-ledger.db","control-ledger.db-wal","control-ledger.db-shm","control-ledger.db-journal"}
    if not names<=members:
        raise PermissionError("unrecognized Service control-state members")
    if path.name not in names:
        if names or allowed() is not True:raise PermissionError("orphaned Service control recovery data")
        with open_service_stage_file(path,sid) as output:
            output.flush();os.fsync(output.fileno())
    else:
        sidecars=tuple(Path(str(path)+suffix) for suffix in ("-wal","-shm","-journal"))
        _reset_ledger_inventory(path,sidecars)
    for item in folder.iterdir():
        _data_stat(item.lstat());check_acl(item,sid)
    if allowed() is not True or store._binding()!=scope:
        raise PermissionError("Service control scope changed")


@contextmanager
def _hold_service_restore_inputs(approved,scope,allowed):
    """Native deny-write/delete sharing for exact closed live and backup input."""
    if sys.platform!="win32":
        yield
        return
    import win32api
    from .windows_manual_history_lease import _pin
    sid=scope[1]
    loc=approved.location
    backup=loc.other/approved.snapshot.name
    if allowed() is not True:raise PermissionError("Service restore approval changed")
    with ExitStack() as stack:
        for root,members in ((loc.source,approved.current),(backup,approved.snapshot.files)):
            volume=win32api.GetVolumeInformation(root.anchor)[1]&0xffffffff
            for path in (*reversed(root.parents),root):
                # Pin ancestors/point directories against replacement. The
                # trusted dedicated owner ACL is required at the data root
                # and every input file, not at arbitrary system ancestors.
                stack.enter_context(_pin(path,directory=True,volume=volume,owner=sid if path==root else None))
            for file in members:
                path=root/file.name
                stack.enter_context(_pin(path,directory=False,volume=volume,owner=sid,share_write=False))
                if _data_stat(path.lstat())!=(file.identity,file.size,file.modified_ns):
                    raise ValueError("Service restore input changed before pin")
            private=approved.fixed_private if root==loc.source and approved.fixed_source else ()
            for name,identity,size,modified in private:
                path=root/name
                stack.enter_context(_pin(path,directory=False,volume=volume,owner=sid,share_write=False))
                if _data_stat(path.lstat())!=(identity,size,modified):
                    raise ValueError("fixed Service private leaf changed before pin")
            if tuple(sorted(p.name for p in root.iterdir()))!=tuple(sorted(
                    [f.name for f in members]+[f[0] for f in private])):
                raise ValueError("Service restore inventory differs")
        if allowed() is not True:raise PermissionError("Service restore approval changed")
        yield


def _checked_meta(db,verified):
    meta={row["key"]:row["value"] for row in db.execute("SELECT key,value FROM control_meta")}
    if (meta.get("installation_id")!=verified["installation_id"]
            or meta.get("last_seq")!=str(verified["last_seq"])
            or meta.get("last_hash")!=verified["last_hash"]
            or meta.get("restore_pending")!=str(int(verified["restore_pending"]))):
        raise StorageRestoreRecoveryRequired("control ledger changed during restore")
    return meta


def _begin_operation_fence(ledger,journal,allowed):
    """Acquire the operation's fence atomically with baseline validation."""
    from .control_ledger import ControlRestoreBlocked
    verified=ledger.verify_continuity()
    base=(verified["installation_id"],verified["last_seq"],verified["last_hash"])
    if verified["restore_pending"] or tuple(journal["ledger"])!=base:
        raise StorageRestoreRecoveryRequired("another control fence is unresolved")
    reason="storage_pointer_"+journal["operation"]
    with ledger._exclusive(allow_during_restore=True) as db:
        _checked_meta(db,verified)
        if not allowed():raise PermissionError("restore approval or quiescence changed")
        if db.execute("SELECT 1 FROM control_actions WHERE state IN ('SENDING','SENT_OBSERVING','OUTCOME_UNCONFIRMED') LIMIT 1").fetchone():
            raise ControlRestoreBlocked("active or unconfirmed control action")
        now=int(ledger.clock())
        requests=db.execute("SELECT request_id FROM control_actions WHERE state IN ('INTENT_RECORDED','APPROVED')").fetchall()
        for row in requests:
            request=row["request_id"]
            seq=ledger._append_journal(db,kind="APPROVAL_INVALIDATED_FOR_RESTORE",action_id=request,
                                       payload={"request_id":request,"reason":reason},now=now)
            db.execute("UPDATE control_actions SET state='CANCELLED',resolved_at=?,reason=?,ledger_seq=? WHERE request_id=?",
                       (now,"invalidated_by_"+reason,seq,request))
        db.execute("UPDATE control_meta SET value='1' WHERE key='restore_pending'")
        ledger._append_journal(db,kind="RESTORE_FENCE_BEGIN",action_id="restore-fence",
                               payload={"actor":"storage_restore","reason":reason,
                                        "invalidated_approvals":len(requests)},now=now)


def _resolve_operation_fence(ledger,journal,actual,allowed):
    """Never clear by boolean alone. Compare exact anchored operation in one DB transaction."""
    verified=ledger.verify_continuity()
    marker,base_seq,base_hash=journal["ledger"]
    operation=journal["operation"]
    reason="storage_pointer_"+operation
    outcome="completed" if actual=="verified_copy_selected" else "aborted"
    if marker!=verified["installation_id"]:
        raise StorageRestoreRecoveryRequired("control ledger belongs to another installation")
    with ledger._exclusive(allow_during_restore=True) as db:
        _checked_meta(db,verified)
        if not allowed():raise PermissionError("restore recovery approval or quiescence changed")
        if base_seq:
            base=db.execute("SELECT record_hash FROM control_journal WHERE ledger_seq=?",(base_seq,)).fetchone()
            if base is None or base["record_hash"]!=base_hash:
                raise StorageRestoreRecoveryRequired("restore ledger baseline differs")
        elif base_hash!="GENESIS":
            raise StorageRestoreRecoveryRequired("restore ledger baseline differs")
        changes=db.execute("""SELECT kind,action_id,payload_json FROM control_journal
                           WHERE ledger_seq>? ORDER BY ledger_seq""",(base_seq,)).fetchall()
        if not changes and not verified["restore_pending"] and actual=="original_selected":
            return  # crash before acquiring this operation's fence
        if changes and not verified["restore_pending"]:
            last=changes[-1]
            if (last["kind"]=="RESTORE_FENCE_END" and last["action_id"]=="restore-fence"
                    and json.loads(last["payload_json"])=={"actor":"storage_restore","operation":operation,
                                                          "outcome":outcome}):
                return  # crash after atomically releasing our exact fence
            raise StorageRestoreRecoveryRequired("foreign or stale restore completion")
        if not changes:raise StorageRestoreRecoveryRequired("unattributed control fence")
        last=changes[-1]
        if (last["kind"]!="RESTORE_FENCE_BEGIN" or last["action_id"]!="restore-fence"
                or json.loads(last["payload_json"])!={"actor":"storage_restore","reason":reason,
                                                      "invalidated_approvals":len(changes)-1}
                or any(row["kind"]!="APPROVAL_INVALIDATED_FOR_RESTORE"
                       or json.loads(row["payload_json"])!={"request_id":row["action_id"],"reason":reason}
                       for row in changes[:-1])):
            raise StorageRestoreRecoveryRequired("foreign or changed control fence")
        if db.execute("SELECT 1 FROM control_actions WHERE state IN ('SENDING','SENT_OBSERVING','OUTCOME_UNCONFIRMED') LIMIT 1").fetchone():
            raise StorageRestoreRecoveryRequired("active control operation blocks recovery")
        if not allowed():raise PermissionError("restore recovery approval or quiescence changed")
        db.execute("UPDATE control_meta SET value='0' WHERE key='restore_pending'")
        ledger._append_journal(db,kind="RESTORE_FENCE_END",action_id="restore-fence",
                               payload={"actor":"storage_restore","operation":operation,
                                        "outcome":outcome},now=int(ledger.clock()))


def reconcile_observation_restore(store,*,authorized,quiescent):
    """Explicitly release only this operation's verified stale fence, deleting nothing."""
    if type(store) is not LocationSelectionStore or store.owner is None:
        raise StorageRestoreRecoveryRequired("exact owner scope required")
    if store.owner=="service":
        from .service_storage_topology import SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED
        if not (SERVICE_STORAGE_SELECTION_ENABLED and SERVICE_STORAGE_RESTORE_ENABLED
                and store._stopped_service_owner is not None):
            raise PermissionError("qualified stopped Service recovery authority required")
    with _SELECTION_LOCK:
        actual=inspect_observation_restore_recovery(store)
        if actual not in ("original_selected","verified_copy_selected"):
            raise StorageRestoreRecoveryRequired("no interrupted restore to reconcile")
        receipt=read_restore_pointer_receipt(store.root)
        if store.owner=="service" and receipt["version"]==2:
            from .service_storage_topology import SERVICE_STORAGE_ROLLBACK_ENABLED
            if not SERVICE_STORAGE_ROLLBACK_ENABLED:
                raise PermissionError("qualified Service original reactivation recovery required")
        if store.owner=="service" and receipt["version"]==4:
            from .service_storage_topology import SERVICE_STORAGE_FIXED_RESTORE_ENABLED
            if not SERVICE_STORAGE_FIXED_RESTORE_ENABLED:
                raise PermissionError("qualified Service fixed restore recovery required")
        operation=receipt["operation"]
        def allowed():
            return (callable(authorized) and authorized(operation,actual) is True
                    and callable(quiescent) and quiescent() is True
                    and read_restore_pointer_receipt(store.root)==receipt
                    and inspect_observation_restore_recovery(store)==actual)
        if not allowed():raise PermissionError("restore recovery approval or quiescence changed")
        _inspect_recovery_data(store.read().collection,receipt,actual,quiescent)
        if store.owner=="service":
            _prepare_service_control_ledger(store,store._binding(),allowed)
        ledger=ControlLedger(store.root)
        _resolve_operation_fence(ledger,receipt,actual,allowed)
        if not allowed():raise StorageRestoreRecoveryRequired("restore outcome changed before receipt close")
        finished={**receipt,"phase":"closed"}
        if store.owner=="service" and sys.platform=="win32":
            # The old receipt is the required prepublication state. After
            # our atomic close, authorization/SCM quiescence still hold;
            # do not incorrectly require the old receipt after replacement.
            _persist_pointer_receipt(store,finished,allowed=lambda:(
                authorized(operation,actual) is True and quiescent() is True))
        else:
            _persist_pointer_receipt(store,finished)
        return actual

def apply_observation_restore(store,approved,*,authorized,quiescent,
                              usage=shutil.disk_usage,protected_roots=(),verify_destination=None):
    """Publish under exact approval after full readback, preserve all originals."""
    from .fs_safe import atomic_write_bytes,publish_new_directory
    from .service_config import safe_path
    if (type(store) is not LocationSelectionStore or store.owner is None
            or type(approved) is not ObservationRestorePreview):
        raise ValueError("exact restore request required")
    loc=approved.location
    owner_state=store.root if approved.owner_bound and store.owner=="desktop" else None
    service_owner=None
    if store.owner=="service":
        from .service_storage_topology import (SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
                                               SERVICE_STORAGE_FIXED_RESTORE_ENABLED)
        if (not SERVICE_STORAGE_SELECTION_ENABLED or not SERVICE_STORAGE_RESTORE_ENABLED
                or not approved.owner_bound or store._stopped_service_owner is None):
            raise PermissionError("qualified stopped Service restore authority required")
        service_owner=store._binding()
        if approved.fixed_source and not SERVICE_STORAGE_FIXED_RESTORE_ENABLED:
            raise PermissionError("fixed Service restore remains unqualified")
    elif approved.fixed_source or approved.fixed_private:
        raise PermissionError("fixed private scope requires stopped Service authority")
    def service_acl(path):
        if service_owner is not None and sys.platform=="win32":
            from .windows_security import check_acl
            check_acl(path,service_owner[1])

    def allowed():
        return (callable(authorized) and authorized(approved) is True
                and callable(quiescent) and quiescent() is True)
    def require():
        if not allowed():raise PermissionError("restore approval or quiescence changed")

    require()
    from contextlib import nullcontext
    held=_hold_service_restore_inputs(approved,service_owner,allowed) if service_owner is not None else nullcontext()
    def persist(journal):
        if service_owner is not None and sys.platform=="win32":
            _persist_pointer_receipt(store,journal,allowed=allowed)
        else:
            _persist_pointer_receipt(store,journal)
    with _SELECTION_LOCK,held:
        if store.read()!=approved.selection:
            raise ValueError("current selection changed")
        refreshed=preview_observation_restore(loc,approved.snapshot.name,approved.selection,quiescent=allowed,owner_state=owner_state,service_owner=service_owner,
            service_state=store.root if service_owner is not None else None,service_acl=service_acl)
        if refreshed!=approved:
            raise ValueError("approved restore inventory changed")
        require()
        if inspect_observation_restore_recovery(store) not in ("none","closed"):
            raise StorageRestoreRecoveryRequired("an earlier restore is unresolved")
        if service_owner is not None:
            _prepare_service_control_ledger(store,service_owner,allowed)
        ledger=ControlLedger(store.root)
        baseline=ledger.verify_continuity()
        if baseline["restore_pending"]:
            raise StorageRestoreRecoveryRequired("an earlier control fence is unresolved")
        operation=uuid4().hex
        journal={"version":2,"operation":operation,"phase":"in_progress","binding":store._binding(),
                 "old":_selection_receipt(approved.selection),"new":None,
                 "old_inventory":_inventory_digest(approved.current),"new_inventory":None,
                 "ledger":[baseline["installation_id"],baseline["last_seq"],baseline["last_hash"]]}
        if approved.owner_bound:
            journal.update(version=3,retained_root=[str(loc.source),loc.identities[0]])
        if approved.fixed_source:
            journal.update(version=4,fixed_private=approved.fixed_private)
        require()
        persist(journal)
        armed=False
        outcome="failed"
        try:
            _begin_operation_fence(ledger,journal,allowed)
            armed=True
            current=prove_location_writable(loc,state_root=store.root,authorized=allowed,
                                            usage=usage,protected_roots=protected_roots)
            refreshed=preview_observation_restore(current,approved.snapshot.name,approved.selection,quiescent=allowed,owner_state=owner_state,service_owner=service_owner,
            service_state=store.root if service_owner is not None else None,service_acl=service_acl)
            if (current.identities!=loc.identities or current.target_total!=loc.target_total
                    or (refreshed.snapshot,refreshed.current,refreshed.files,refreshed.total_bytes)
                    !=(approved.snapshot,approved.current,approved.files,approved.total_bytes)):
                raise ValueError("approved restore inventory changed")
            source=loc.other/approved.snapshot.name
            stage=loc.target/(".awqm-observation-restore-"+uuid4().hex+".partial")
            require()
            _mkdir_storage_stage(stage,desktop_private=store.owner=="desktop",
                                 service_sid=service_owner[1] if service_owner is not None else None)
            stage_id=_directory(stage)[1]

            def anchor(path):
                require()
                checks=zip((loc.source,loc.other,loc.target,store.root),loc.identities,strict=True)
                if any(_directory(p)[1]!=identity for p,identity in checks):
                    raise ValueError("restore directory identity changed")
                if (store.read()!=approved.selection or _directory(path)[1]!=stage_id
                        or _directory(source)[1]!=approved.snapshot.identity
                        or tuple(loc.target.iterdir())!=(path,)):
                    raise ValueError("restore path or selection changed")

            remaining=approved.total_bytes
            for expected in approved.files:
                anchor(stage)
                before=(expected.identity,expected.size,expected.modified_ns)
                original=(loc.source if expected in approved.preserved else source)/expected.name
                flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
                with os.fdopen(os.open(original,flags),"rb") as inp:
                    if _data_stat(os.fstat(inp.fileno()))!=before:
                        raise ValueError("backup input changed")
                    dest_flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_BINARY",0)
                    with _open_storage_stage_file(stage/expected.name,dest_flags,
                            service_owner[1] if service_owner is not None else None) as out:
                        count=0
                        for block in iter(lambda:inp.read(1024*1024),b""):
                            anchor(stage)
                            _backup_space(loc,usage,remaining-count)
                            if count+len(block)>expected.size or out.write(block)!=len(block):
                                raise OSError("staged observation copy exceeds or misses approved data")
                            count+=len(block)
                        if count!=expected.size:raise ValueError("backup input size changed")
                        out.flush();os.fsync(out.fileno())
                    if _data_stat(os.fstat(inp.fileno()))!=before:
                        raise ValueError("backup input changed during copy")
                remaining-=expected.size

            def verify_copy(path):
                anchor(path)
                _backup_space(loc,usage)
                if tuple(sorted(p.name for p in path.iterdir()))!=tuple(f.name for f in approved.files):
                    raise ValueError("restore copy inventory changed")
                for f in approved.files:
                    found=_collection_file_proof(path/f.name,quiescent=allowed)
                    if (found.size,found.sha256)!=(f.size,f.sha256):
                        raise ValueError("restore copy hash mismatch")
                _verify_restorable(path,approved.files,allowed=allowed)
                _verify_preserved(path,approved.preserved,allowed)
                if verify_destination is not None:verify_destination(path)
                omitted=set()
                if approved.fixed_source:
                    from .service_storage_topology import fixed_service_private_proof
                    if fixed_service_private_proof(store.root,loc.source,check_acl=service_acl)!=approved.fixed_private:
                        raise ValueError("fixed Service private leaf changed")
                    omitted={f[0] for f in approved.fixed_private}
                if (tuple(sorted(p.name for p in loc.source.iterdir() if p.name not in omitted))!=tuple(f.name for f in approved.current)
                        or tuple(_collection_file_proof(loc.source/f.name,quiescent=allowed)
                                 for f in approved.current)!=approved.current):
                    raise ValueError("live collection changed after approval")
                latest=next((s for s in _backup_inventory(loc.other,allowed,
                             selected_name=approved.snapshot.name if approved.owner_bound else None)
                             if s.name==approved.snapshot.name),None)
                if latest!=approved.snapshot or not ledger.verify_continuity().get("ok"):
                    raise ValueError("backup or control continuity changed")
                anchor(path)

            verify_copy(stage)
            destination=loc.target/"AWQM-data"
            publish_new_directory(stage,destination)
            verify_copy(destination)
            updated=store.bound_selection(destination,approved.selection.backup,
                (stage_id,approved.selection.identities[1]),approved.selection.revision+1)
            config=store._path()
            config.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            journal.update(phase="ready",new=_selection_receipt(updated),
                           new_inventory=_inventory_digest(approved.files))
            persist(journal)
            anchor(destination)
            if service_owner is not None and sys.platform=="win32":
                from .service_storage_security import publish_service_selection
                frozen_journal=json.loads(json.dumps(journal))
                publish_service_selection(store._path(),updated.encode(),service_owner[1],
                    authorized=allowed,current_expected=lambda:store.read()==approved.selection
                    and read_restore_pointer_receipt(store.root)==frozen_journal
                    and (not approved.fixed_source or _fixed_receipt_metadata(frozen_journal,allowed)==approved.fixed_private))
            else:
                atomic_write_bytes(store._path(),updated.encode())
            if store.read()!=updated:
                raise ValueError("restore selection publication could not be verified")
            outcome="completed"
            return updated
        finally:
            # Never touch an original, failed copy or partial snapshot. An
            # interruption cannot publish through the old directory name.
            actual=inspect_observation_restore_recovery(store)
            if (armed and ((outcome=="completed" and actual=="verified_copy_selected")
                    or (outcome=="failed" and actual=="original_selected"))):
                _resolve_operation_fence(ledger,journal,actual,lambda:(
                    allowed() and inspect_observation_restore_recovery(store)==actual))
                if service_owner is not None:
                    _prepare_service_control_ledger(store,service_owner,allowed)
                journal["phase"]="closed"
                persist(journal)
            elif not armed and actual=="original_selected" and not ledger.verify_continuity()["restore_pending"]:
                _resolve_operation_fence(ledger,journal,actual,allowed)
                if service_owner is not None:
                    _prepare_service_control_ledger(store,service_owner,allowed)
                journal["phase"]="closed"
                persist(journal)



@dataclass(frozen=True,slots=True,repr=False)
class RetainedObservationOffer:
    original: Path
    identity: tuple
    current: LocationSelection
    previous_receipt: dict


def inspect_retained_observation(store,*,quiescent,usage=shutil.disk_usage,protected_roots=()):
    """Read the last successful exact restore receipt and its original files."""
    from .service_config import safe_path
    from .storage_capacity import stop_floor_bytes
    if type(store) is not LocationSelectionStore or store.owner not in ("desktop","service") or quiescent() is not True:
        raise PermissionError("retained restore owner unavailable")
    service_scope=None
    if store.owner=="service":
        if store._stopped_service_owner is None:
            raise PermissionError("stopped Service rollback owner required")
        service_scope=store._binding()
    receipt=read_restore_pointer_receipt(store.root)
    if (receipt is None or receipt["version"]!=3 or receipt["phase"]!="closed"
            or receipt["binding"]!=json.loads(json.dumps(store._binding()))):
        raise ValueError("no retained original from a verified restore")
    current=store.read()
    if receipt["new"]!=_selection_receipt(current):
        raise ValueError("current storage selection is not the recorded restored point")
    original,identity=_directory(receipt["retained_root"][0])
    expected=tuple(tuple(x) for x in receipt["retained_root"][1])
    if (identity!=expected or _overlaps(original,current.collection) or _overlaps(original,current.backup)
            or (original!=safe_path(store.root,"data") and
                (original.name!="AWQM-data" or _overlaps(original,store.root) or _synced(original)))
            or any(_overlaps(original,Path(root).resolve()) for root in (*_system_protected_roots(),*protected_roots))):
        raise ValueError("retained original identity or storage scope changed")
    if service_scope is not None:
        # This initial native rollback supports only already external
        # collection originals. A fixed root may contain separately scoped
        # private leaves, which must not be silently reclassified.
        if original==safe_path(store.root,"data") or current.collection==safe_path(store.root,"data"):
            raise ValueError("Service retained rollback requires external observation roots")
        if sys.platform=="win32":
            from .windows_security import check_acl
            for root in (current.collection,original):
                check_acl(root.parent,service_scope[1]);check_acl(root,service_scope[1])
                for path in root.iterdir():
                    _data_stat(path.lstat());check_acl(path,service_scope[1])
    free=usage(original)
    if (type(free.total) is not int or type(free.free) is not int
            or not 0<=free.free<=free.total<2**63 or not free.total
            or free.free<=stop_floor_bytes(free.total)):
        raise ValueError("retained original does not have enough free space")
    _inspect_recovery_data(original,receipt,"original_selected",quiescent)
    if (store.read()!=current or read_restore_pointer_receipt(store.root)!=receipt
            or quiescent() is not True):
        raise ValueError("retained original review changed")
    return RetainedObservationOffer(original,identity,current,receipt)


def _rollback_inventory(root,allowed,*,service=False):
    from .collection_relocation_wal import inspect_wal_collection
    proof=inspect_wal_collection(root,allowed=allowed)
    if proof.needs_checkpoint or any(not (_observation(f.name) or f.name in _PRESERVE or
                                          service and f.name=="association.db") for f in proof.files):
        raise ValueError("rollback storage contains unclosed or separately scoped data")
    if service and any(f.name=="association.db" for f in proof.files):
        _verify_empty_association(root/"association.db",allowed)
    return proof.files


@contextmanager
def _pin_current_rollback(root,files,*,service_sid=None):
    """On native Windows exclude writers and replacement until the pointer commit."""
    if sys.platform!="win32":
        yield
        return
    import win32api
    from .windows_manual_history_lease import _pin
    from .windows_security import current_sid
    sid=current_sid() if service_sid is None else service_sid
    volume=win32api.GetVolumeInformation(root.anchor)[1]&0xffffffff
    with ExitStack() as stack:
        for path in (*reversed(root.parents),root):
            stack.enter_context(_pin(path,directory=True,volume=volume,
                owner=sid if path==root else None))
        for file in files:
            path=root/file.name
            stack.enter_context(_pin(path,directory=False,volume=volume,owner=sid,share_write=False))
            if _data_stat(path.lstat())!=(file.identity,file.size,file.modified_ns):
                raise RestoreOperatorRecordsChanged("current data changed before the rollback pin")
        yield


def _review_retained_equivalence(offered,allowed,*,service=False):
    current=_rollback_inventory(offered.current.collection,allowed,service=service)
    retained=_rollback_inventory(offered.original,allowed,service=service)
    # Preserve current operator policies, notes and approval evidence.
    # A rollback cannot silently replace them with an older copy.
    def operator(files):
        return tuple((f.name,f.size,f.sha256) for f in files if f.name in _PRESERVE)
    _verify_preserved(offered.current.collection,tuple(f for f in current if f.name in _PRESERVE),allowed)
    _verify_preserved(offered.original,tuple(f for f in retained if f.name in _PRESERVE),allowed)
    if operator(current)!=operator(retained):
        raise RestoreOperatorRecordsChanged("retained original differs from current policy or operator metadata")
    _require_same_core_operator_records(offered.current.collection/"core.db",offered.original/"core.db",allowed)
    _verify_restorable(offered.original,retained,allowed=allowed)
    return current,retained


def reactivate_retained_observation(store,offered,*,authorized,quiescent,
                                   usage=shutil.disk_usage,protected_roots=()):
    """Explicitly reselect the verified prior original without copying or overwriting it."""
    from .fs_safe import atomic_write_bytes
    if type(offered) is not RetainedObservationOffer or store.owner not in ("desktop","service"):
        raise ValueError("exact retained observation approval required")
    service_scope=None
    if store.owner=="service":
        from .service_storage_topology import (SERVICE_STORAGE_SELECTION_ENABLED,SERVICE_STORAGE_RESTORE_ENABLED,
                                               SERVICE_STORAGE_ROLLBACK_ENABLED)
        if not (SERVICE_STORAGE_SELECTION_ENABLED and SERVICE_STORAGE_RESTORE_ENABLED
                and SERVICE_STORAGE_ROLLBACK_ENABLED and store._stopped_service_owner is not None):
            raise PermissionError("qualified stopped Service rollback authority required")
        service_scope=store._binding()
    def allowed():
        return authorized(offered) is True and quiescent() is True
    def persist(journal):
        if service_scope is not None and sys.platform=="win32":
            _persist_pointer_receipt(store,journal,allowed=allowed)
        else:
            _persist_pointer_receipt(store,journal)
    with _SELECTION_LOCK:
        actual=inspect_retained_observation(store,quiescent=allowed,usage=usage,protected_roots=protected_roots)
        if actual!=offered:
            raise ValueError("approved retained observation scope changed")
        current,retained=_review_retained_equivalence(offered,allowed,service=service_scope is not None)
        if service_scope is not None:
            _prepare_service_control_ledger(store,service_scope,allowed)
        ledger=ControlLedger(store.root)
        baseline=ledger.verify_continuity()
        if baseline["restore_pending"]:
            raise StorageRestoreRecoveryRequired("an earlier control fence is unresolved")
        update=store.bound_selection(offered.original,offered.current.backup,
            (offered.identity,offered.current.identities[1]),offered.current.revision+1)
        journal={"version":2,"operation":uuid4().hex,"phase":"in_progress","binding":store._binding(),
                 "old":_selection_receipt(offered.current),"new":None,
                 "old_inventory":_inventory_digest(current),"new_inventory":None,
                 "ledger":[baseline["installation_id"],baseline["last_seq"],baseline["last_hash"]]}
        if not allowed():raise PermissionError("rollback owner approval changed")
        persist(journal)
        armed=False
        try:
            _begin_operation_fence(ledger,journal,allowed)
            armed=True
            if (not allowed() or store.read()!=offered.current
                    or _directory(offered.original)[1]!=offered.identity
                    or _rollback_inventory(offered.original,allowed,service=service_scope is not None)!=retained
                    or _rollback_inventory(offered.current.collection,allowed,service=service_scope is not None)!=current):
                raise ValueError("retained observation evidence changed")
            journal.update(phase="ready",new=_selection_receipt(update),new_inventory=_inventory_digest(retained))
            persist(journal)
            from contextlib import nullcontext
            sid=service_scope[1] if service_scope is not None else None
            original_pin=(_pin_current_rollback(offered.original,retained,service_sid=sid)
                          if service_scope is not None else nullcontext())
            current_pin=(_pin_current_rollback(offered.current.collection,current,service_sid=sid)
                         if service_scope is not None else _pin_current_rollback(offered.current.collection,current))
            with current_pin,original_pin:
                if (not allowed() or store.read()!=offered.current
                        or _directory(offered.original)[1]!=offered.identity
                        or _rollback_inventory(offered.original,allowed,service=service_scope is not None)!=retained):
                    raise ValueError("retained observation changed before selection")
                if _rollback_inventory(offered.current.collection,allowed,service=service_scope is not None)!=current:
                    raise RestoreOperatorRecordsChanged("current data changed before rollback selection")
                if service_scope is not None and sys.platform=="win32":
                    from .service_storage_security import publish_service_selection
                    frozen=json.loads(json.dumps(journal))
                    publish_service_selection(store._path(),update.encode(),service_scope[1],authorized=allowed,
                        current_expected=lambda:store.read()==offered.current and
                            read_restore_pointer_receipt(store.root)==frozen
                            and _rollback_inventory(offered.original,allowed,service=service_scope is not None)==retained
                            and _rollback_inventory(offered.current.collection,allowed,service=service_scope is not None)==current)
                else:
                    atomic_write_bytes(store._path(),update.encode())
                if store.read()!=update:
                    raise StorageRestoreRecoveryRequired("rollback selection cannot be verified")
            return update
        finally:
            outcome=inspect_observation_restore_recovery(store)
            if armed or (outcome=="original_selected" and not ledger.verify_continuity()["restore_pending"]):
                _resolve_operation_fence(ledger,journal,outcome,lambda:
                    allowed() and inspect_observation_restore_recovery(store)==outcome)
                if service_scope is not None:
                    _prepare_service_control_ledger(store,service_scope,allowed)
                if outcome=="original_selected":
                    # No selection occurred: keep the same prior successful
                    # restore available for another explicit review.
                    persist(offered.previous_receipt)
                else:
                    journal["phase"]="closed"
                    persist(journal)
