"""Bounded, read-only Desktop review of managed observation backup points."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import shutil
from time import monotonic

from .maintenance import verify
from .manual_history_backup_choice import _POINT
from .observation_restore_pointer import _observation, _verify_restorable
from .storage import require_supported_schema
from .storage_locations import _collection_file_proof, _data_stat, _directory

ROUTE = "/api/operations/observation-restore-review"
_MAX_MANIFEST = 512 * 1024
_MAX_FOLDERS = 2048
_MAX_FILES = 10000
_PROOF_SECONDS = 120


def _bounded_proof(root,authorized,*,clock=monotonic):
    """Capacity/elapsed limits, while every SQLite/file read stays streaming."""
    total=shutil.disk_usage(root).total
    if type(total) is not int or not 0<total<2**63:
        raise ValueError("backup volume capacity is unverified")
    deadline=clock()+_PROOF_SECONDS
    return total,lambda: clock()<deadline and authorized() is True


class RestoreReviewUnavailable(ValueError):
    pass


def _metadata(folder):
    ident=_directory(folder)[1]
    marker=folder/"manifest.json"
    stamp=_data_stat(marker.lstat())
    if not 0 < stamp[1] <= _MAX_MANIFEST:
        raise ValueError("invalid manifest size")
    with marker.open("rb") as stream:
        raw=stream.read(_MAX_MANIFEST+1)
    if len(raw)!=stamp[1] or _data_stat(marker.lstat())!=stamp or _directory(folder)[1]!=ident:
        raise ValueError("backup metadata changed")
    def unique(pairs):
        data={}
        for k,v in pairs:
            if k in data:
                raise ValueError("duplicated manifest field")
            data[k]=v
        return data
    data=json.loads(raw,object_pairs_hook=unique)
    if type(data) is not dict or type(data.get("format")) is not int or data["format"] not in (1,2):
        raise ValueError("unsupported manifest")
    created=data.get("created_at")
    if type(created) is not str or not 0<len(created)<=48:
        raise ValueError("invalid timestamp")
    when=datetime.fromisoformat(created)
    if when.utcoffset() is None:
        raise ValueError("missing timezone")
    epoch=int(when.timestamp())
    if not 0<epoch<253402214399:
        raise ValueError("invalid timestamp")
    return ident,stamp,raw,epoch,data


def _inventory(folder):
    entries={}
    for child in folder.iterdir():
        if len(entries)>=_MAX_FILES or not (child.name in ("manifest.json","web-audit.db","interests.db","investigation-history-v1.db")
                                            or _observation(child.name)):
            raise ValueError("unsupported backup inventory")
        entries[child.name]=_data_stat(child.lstat())
    if not {"manifest.json","core.db"}<=entries.keys():
        raise ValueError("incomplete backup inventory")
    return entries


def review_restore_point(selection, requested, *, authorized, owner_state=None, service_owner=None, internal=False):
    if type(requested) is not int or not 0<requested<253402214399 or authorized() is not True:
        raise RestoreReviewUnavailable()
    try:
        start=selection()
        if not start.backup_available:
            raise RestoreReviewUnavailable()
        root=start.backup
        if not start.revision and not root.exists():
            folders=[]
            identity=None
        else:
            identity=_directory(root)[1]
            budget,authorized=_bounded_proof(root,authorized)
            folders=[]
            for index,path in enumerate(root.iterdir()):
                if index>=_MAX_FOLDERS:
                    raise RestoreReviewUnavailable()
                if _POINT.fullmatch(path.name):
                    folders.append(path)
        points=[]
        failed=protected=0
        for folder in folders:
            if authorized() is not True:
                raise RestoreReviewUnavailable()
            try:
                meta=_metadata(folder)
                if meta[3]<=requested:
                    points.append((folder,meta))
            except (OSError,ValueError,OverflowError,TypeError,RecursionError):
                failed+=1
        points.sort(key=lambda pair:datetime.fromisoformat(pair[1][-1]["created_at"]).timestamp(),reverse=True)
        verified=selected=None
        reason="no_complete_point"
        current_binding=None
        if owner_state is not None and service_owner is not None:
            raise RestoreReviewUnavailable()
        if service_owner is not None:
            from .service_storage_topology import service_backup_binding
            current_binding=service_backup_binding(service_owner)
        elif owner_state is not None:
            from .storage_locations import desktop_backup_binding
            current_binding=desktop_backup_binding(owner_state)
        for folder,meta in points:
            if authorized() is not True:
                raise RestoreReviewUnavailable()
            data=meta[-1]
            try:
                inventory=_inventory(folder)
                size=sum(row[1] for row in inventory.values())
                if size>budget:
                    # Do not silently substitute an older point for a newer
                    # unexamined candidate when the review limit is reached.
                    raise RestoreReviewUnavailable()
                budget-=size
                if (type(data.get("files")) is not list or any(type(n) is not str for n in data["files"])
                        or set(data["files"])|{"manifest.json"}!=inventory.keys()):
                    raise ValueError("backup files differ from manifest")
                proof=tuple(_collection_file_proof(folder/leaf,quiescent=authorized) for leaf in inventory)
                if verify(folder,authorized=authorized,file_proofs={f.name:f for f in proof})!=data:
                    raise ValueError("backup contents changed")
                observation=tuple(f for f in proof if _observation(f.name))
                full=data.get("include_raw") is True and data.get("include_aggregates") is True
                if full:
                    with closing(sqlite3.connect((folder/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                        require_supported_schema(db)
                    _verify_restorable(folder,observation,allowed=authorized)
                if (_inventory(folder)!=inventory or _metadata(folder)!=meta
                        or tuple(_collection_file_proof(folder/f.name,quiescent=authorized)
                                 for f in proof)!=proof):
                    raise ValueError("backup changed during review")
                if not full:
                    protected+=1
                elif verified is None:
                    selected=(folder.name,meta,proof)
                    marker=data.get("service_binding" if service_owner is not None else "desktop_binding")
                    other=data.get("desktop_binding" if service_owner is not None else "service_binding")
                    reason=("verified_owner" if current_binding is not None and marker==current_binding
                            else "backup_owner_mismatch" if marker is not None or other is not None
                            else "legacy_owner_unverified")
                    if reason=="verified_owner" and (start.collection/"hourly-rf-v2.db").exists() and data["format"]!=2:
                        reason="modern_backup_unavailable"
                    projection=None
                    if data.get("investigation_history")=="projection_v1":
                        from .investigation_history_archive import verify_investigation_projection
                        projection=verify_investigation_projection(folder/"investigation-history-v1.db",
                            allowed=authorized,created_at=data["created_at"],binding=marker,include_rows=True)
                    verified={"created_at":meta[3],
                              "scope":"observation",
                              "investigation_history":data.get("investigation_history","legacy_excluded"),
                              "historical_projection":projection,
                              "raw_partitions":sum(f.name.startswith("radio_") and len(f.name)==17
                                                   for f in observation),
                              "file_count":len(observation),
                              "bytes":sum(f.size for f in observation)}
            except RestoreReviewUnavailable:
                raise
            except (OSError,ValueError,RuntimeError,OverflowError,TypeError,sqlite3.Error,RecursionError):
                failed+=1
        if (selection()!=start or authorized() is not True or identity is not None and _directory(root)[1]!=identity
                or identity is None and root.exists()):
            raise RestoreReviewUnavailable()
        historical=None
        archive=start.collection/"investigation-history-v1.db"
        if current_binding is not None and (archive.exists() or archive.is_symlink()):
            try:
                from .investigation_history_archive import verify_investigation_projection
                first=_collection_file_proof(archive,quiescent=authorized)
                historical=verify_investigation_projection(archive,allowed=authorized,binding=current_binding,include_rows=True)
                if _collection_file_proof(archive,quiescent=authorized)!=first:
                    raise ValueError("current history archive changed")
            except (OSError,ValueError,sqlite3.Error,RuntimeError):
                historical={"unavailable":True}
        if selection()!=start or authorized() is not True:
            raise RestoreReviewUnavailable()
        result={"requested_at":requested,"current_historical_archive":historical,"candidate":verified,"verification_failed":failed,
                "protected_only":protected,"activation_available":reason=="verified_owner",
                "activation_reason":reason,
                "difference_seconds":requested-verified["created_at"] if verified else None}
        return (result,selected) if internal else result
    except (OSError,ValueError,RuntimeError,OverflowError,TypeError,RecursionError):
        raise RestoreReviewUnavailable() from None
