"""Bounded, read-only Desktop review of managed observation backup points."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

from .maintenance import verify
from .manual_history_backup_choice import _POINT
from .observation_restore_pointer import _observation, _verify_restorable
from .storage import require_supported_schema
from .storage_locations import _collection_file_proof, _data_stat, _directory

ROUTE = "/api/operations/observation-restore-review"
_MAX_BYTES = 128 * 1024 * 1024
_MAX_MANIFEST = 128 * 1024
_MAX_FOLDERS = 32
_MAX_FILES = 512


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
    if type(data) is not dict or type(data.get("format")) is not int or data["format"]!=1:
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
        if len(entries)>=_MAX_FILES or not (child.name in ("manifest.json","web-audit.db","interests.db")
                                            or _observation(child.name)):
            raise ValueError("unsupported backup inventory")
        entries[child.name]=_data_stat(child.lstat())
    if not {"manifest.json","core.db"}<=entries.keys():
        raise ValueError("incomplete backup inventory")
    return entries


def review_restore_point(selection, requested, *, authorized):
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
        points.sort(key=lambda pair:pair[1][3],reverse=True)
        verified=None
        budget=_MAX_BYTES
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
                if verify(folder)!=data:
                    raise ValueError("backup contents changed")
                observation=tuple(f for f in proof if _observation(f.name))
                full=data.get("include_raw") is True and data.get("include_aggregates") is True
                if full:
                    with closing(sqlite3.connect((folder/"core.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                        require_supported_schema(db)
                    _verify_restorable(folder,observation)
                if (_inventory(folder)!=inventory or _metadata(folder)!=meta
                        or tuple(_collection_file_proof(folder/f.name,quiescent=authorized)
                                 for f in proof)!=proof):
                    raise ValueError("backup changed during review")
                if not full:
                    protected+=1
                elif verified is None:
                    verified={"created_at":meta[3],
                              "scope":"observation",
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
        return {"requested_at":requested,"candidate":verified,"verification_failed":failed,
                "protected_only":protected,"activation_available":False,
                "difference_seconds":requested-verified["created_at"] if verified else None}
    except (OSError,ValueError,RuntimeError,OverflowError,TypeError,RecursionError):
        raise RestoreReviewUnavailable() from None
