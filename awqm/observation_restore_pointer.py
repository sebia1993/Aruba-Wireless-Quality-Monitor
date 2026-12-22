"""Explicit observation restore to a new directory, never replacing live files.

Backend only. The caller must already hold the collection/maintenance
owner gate and keep writers and observation connections closed throughout.
The control fence is acquired here. This is not a route or activation API.
"""
from dataclasses import dataclass
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import shutil
import sqlite3
from uuid import uuid4

from .control_ledger import ControlLedger
from .maintenance import _validate_restored_incident_links
from .storage import DAY,MONTH
from .storage_locations import (LocationPreview,LocationSelection,LocationSelectionStore,
    _SELECTION_LOCK,_backup_inventory,_backup_space,_collection_file_proof,_data_stat,
    _directory,capture_closed_collection,prove_location_writable,read_restore_pointer_receipt,
    StorageRestoreRecoveryRequired)


@dataclass(frozen=True,slots=True,repr=False)
class ObservationRestorePreview:
    location: LocationPreview
    selection: LocationSelection
    snapshot: object
    current: tuple
    files: tuple
    total_bytes: int


def _observation(name):
    return name=="core.db" or bool(DAY.fullmatch(name) or MONTH.fullmatch(name))


def preview_observation_restore(location,snapshot_name,selection,*,quiescent):
    if (type(location) is not LocationPreview or location.kind!="collection"
            or type(selection) is not LocationSelection or type(snapshot_name) is not str
            or (location.source,location.other)!=(selection.collection,selection.backup)
            or location.identities[:2]!=selection.identities):
        raise ValueError("exact existing storage and backup selection required")
    live=capture_closed_collection(location,quiescent=quiescent)
    # Do not drop policy, separately authorized history or operator state in
    # an observation-only cutover. Later callers must classify these first.
    if any(not _observation(f.name) for f in live.files):
        raise ValueError("collection contains separately scoped data")
    snapshots=_backup_inventory(location.other,quiescent)
    chosen=next((s for s in snapshots if s.name==snapshot_name),None)
    if chosen is None:raise ValueError("selected verified backup unavailable")
    files=tuple(f for f in chosen.files if _observation(f.name))
    total=sum(f.size for f in files)
    if not files or total>location.copy_bytes:
        raise ValueError("restore exceeds approved copy estimate")
    if capture_closed_collection(location,quiescent=quiescent).files!=live.files:
        raise ValueError("current observation storage changed")
    return ObservationRestorePreview(location,selection,chosen,live.files,files,total)


def _verify_restorable(directory,files):
    names={f.name for f in files}
    _validate_restored_incident_links(directory/"core.db")
    with closing(sqlite3.connect((directory/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        if (db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]
                or db.execute("SELECT COUNT(*) FROM pending").fetchone()!=(0,)):
            raise ValueError("restored observation data failed integrity checks")
        # This bounded exact-copy backend does not manufacture state for
        # legacy incomplete raw backups. Never silently repair/recreate it.
        for day, in db.execute("SELECT day FROM aggregate_manifest WHERE retired=0"):
            if f"radio_{day}.db" not in names:
                raise ValueError("backup has an active partition without raw history")



def _selection_receipt(selection):
    return hashlib.sha256(selection.encode()).hexdigest()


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

def apply_observation_restore(store,approved,*,authorized,quiescent,
                              usage=shutil.disk_usage,protected_roots=()):
    """Publish under exact approval after full readback, preserve all originals."""
    from .fs_safe import atomic_write_bytes,publish_new_directory
    from .service_config import safe_path
    if (type(store) is not LocationSelectionStore or store.owner is None
            or type(approved) is not ObservationRestorePreview):
        raise ValueError("exact restore request required")
    loc=approved.location

    def allowed():
        return (callable(authorized) and authorized(approved) is True
                and callable(quiescent) and quiescent() is True)
    def require():
        if not allowed():raise PermissionError("restore approval or quiescence changed")

    require()
    with _SELECTION_LOCK:
        if store.read()!=approved.selection:
            raise ValueError("current selection changed")
        refreshed=preview_observation_restore(loc,approved.snapshot.name,approved.selection,quiescent=allowed)
        if refreshed!=approved:
            raise ValueError("approved restore inventory changed")
        require()
        if inspect_observation_restore_recovery(store) not in ("none","closed"):
            raise StorageRestoreRecoveryRequired("an earlier restore is unresolved")
        ledger=ControlLedger(store.root)
        if ledger.verify_continuity()["restore_pending"]:
            raise StorageRestoreRecoveryRequired("an earlier control fence is unresolved")
        operation=uuid4().hex
        journal={"version":1,"operation":operation,"phase":"in_progress","binding":store._binding(),
                 "old":_selection_receipt(approved.selection),"new":None}
        receipt_path=safe_path(store.root,"config/observation-restore-pointer.json")
        receipt_path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        def persist():
            atomic_write_bytes(receipt_path,json.dumps(journal,sort_keys=True,separators=(",",":")).encode("utf-8"))
            if read_restore_pointer_receipt(store.root)!=json.loads(json.dumps(journal)):
                raise StorageRestoreRecoveryRequired("restore receipt could not be verified")
        require()
        persist()
        armed=False
        outcome="failed"
        try:
            ledger.begin_restore_fence(actor="storage_restore",reason="storage_pointer_"+operation)
            armed=True
            current=prove_location_writable(loc,state_root=store.root,authorized=allowed,
                                            usage=usage,protected_roots=protected_roots)
            refreshed=preview_observation_restore(current,approved.snapshot.name,approved.selection,quiescent=allowed)
            if (current.identities!=loc.identities or current.target_total!=loc.target_total
                    or (refreshed.snapshot,refreshed.current,refreshed.files,refreshed.total_bytes)
                    !=(approved.snapshot,approved.current,approved.files,approved.total_bytes)):
                raise ValueError("approved restore inventory changed")
            source=loc.other/approved.snapshot.name
            stage=loc.target/(".awqm-observation-restore-"+uuid4().hex+".partial")
            require()
            stage.mkdir(mode=0o700)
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
                original=source/expected.name
                flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
                with os.fdopen(os.open(original,flags),"rb") as inp:
                    if _data_stat(os.fstat(inp.fileno()))!=before:
                        raise ValueError("backup input changed")
                    dest_flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_BINARY",0)
                    with os.fdopen(os.open(stage/expected.name,dest_flags,0o600),"wb") as out:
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
                _verify_restorable(path,approved.files)
                if (tuple(sorted(p.name for p in loc.source.iterdir()))!=tuple(f.name for f in approved.current)
                        or tuple(_collection_file_proof(loc.source/f.name,quiescent=allowed)
                                 for f in approved.current)!=approved.current):
                    raise ValueError("live collection changed after approval")
                latest=next((s for s in _backup_inventory(loc.other,allowed)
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
            journal.update(phase="ready",new=_selection_receipt(updated))
            persist()
            anchor(destination)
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
                ledger.end_restore_fence(actor="storage_restore",outcome=outcome)
                journal["phase"]="closed"
                persist()
            elif not armed and actual=="original_selected" and not ledger.verify_continuity()["restore_pending"]:
                journal["phase"]="closed"
                persist()
