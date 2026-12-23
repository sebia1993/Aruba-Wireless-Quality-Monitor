"""Read and transfer only exact synthetic fixture members; stdlib-only hosted user probe."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import stat

FILES = ("data/radio_20000102.db","data/core.db","data/ap-focus.db","data/hang-investigations.sqlite3",
         "data/radio_5m_200001.db","data/radio_1h_200001.db",
         "backup/core-1000-deadbeef/core.db","backup/core-1000-deadbeef/manifest.json")
BACKUP = FILES[-2:]
AUTO_TABLES = ("latest","hang_events","ap_stability_events")
EMPTY_TABLES = {
    "data/core.db": AUTO_TABLES+("hang_operator_actions","reset_retained_actions"),
    "data/ap-focus.db": ("episode","note","ap_location"),
    "data/hang-investigations.sqlite3": ("hang_incidents_v15","hang_investigations","reset_hang_investigation_archive"),
}


def _regular(path):
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or
        getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT or
        path.resolve(strict=True)!=path):
        raise RuntimeError("Rich fixture file must be direct unique regular member")
    return path


def _directory(path):
    if path.resolve(strict=True)!=path or not path.is_dir():
        raise RuntimeError("Rich fixture directories must be direct and present")
    info=path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError("Rich fixture directory must not be a reparse point")


def _hash(path):
    return hashlib.sha256(_regular(path).read_bytes()).hexdigest()


def _rows(path,sql):
    with closing(sqlite3.connect(_regular(path).as_uri()+"?mode=ro",uri=True)) as db:
        return db.execute(sql).fetchall()


def _count(path,table):
    if not path.exists():
        return 0
    names={row[0] for row in _rows(path,"SELECT name FROM sqlite_master WHERE type='table'")}
    return _rows(path,'SELECT COUNT(*) FROM "'+table+'"')[0][0] if table in names else 0


def _idle_files(path):
    if any(os.path.lexists(str(path)+suffix) for suffix in ("-wal","-shm","-journal")):
        raise RuntimeError("Rich fixture destination has a live or unretired SQLite sidecar")


def import_fixture(source,root):
    """Only the caller's independently verified, idle disposable exact profile."""
    source,root=Path(source),Path(root)
    _directory(source);_directory(root)
    manifest=json.loads(_regular(source/"fixture-manifest.json").read_bytes())
    if set(manifest)!=set(FILES):
        raise RuntimeError("Rich fixture manifest scope mismatch")
    payload={}
    for name in FILES:
        path=source/name
        for parent in path.parents:
            if parent==source:break
            _directory(parent)
        data=_regular(path).read_bytes()
        if hashlib.sha256(data).hexdigest()!=manifest[name]:
            raise RuntimeError("Rich fixture source digest mismatch")
        payload[name]=data
    # Preflight all existing destinations before modifying any file. Preserve
    # existing current-user file ACLs via an in-place write on verified empty DBs.
    for name in FILES:
        path=root/name
        for parent in path.parents:
            if parent==root:break
            if os.path.lexists(parent):_directory(parent)
        _idle_files(path)
        if os.path.lexists(path):
            _regular(path)
            if name not in EMPTY_TABLES or any(_count(path,t) for t in EMPTY_TABLES[name]):
                raise RuntimeError("Refusing to replace nonempty or unclassified fixture destination")
            _idle_files(path)
    for name,data in payload.items():
        path=root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        _directory(path.parent)
        if path.exists():
            with path.open("r+b") as out:
                out.write(data);out.truncate();out.flush();os.fsync(out.fileno())
        else:
            with path.open("xb") as out:
                out.write(data);out.flush();os.fsync(out.fileno())
        if _hash(path)!=manifest[name]:
            raise RuntimeError("Rich fixture transfer verification failed")
    return manifest


def observe(root,mode,manifest,*,restarted=False):
    """Semantic product DB evidence plus exact preserved backup byte hashes."""
    if mode not in ("A","HISTORY","B","C","FULL"):
        raise ValueError("Invalid rich fixture result mode")
    root=Path(root)
    core=root/"data/core.db";focus=root/"data/ap-focus.db";inv=root/"data/hang-investigations.sqlite3"
    radio=root/FILES[0]
    def require(ok):
        if not ok:raise RuntimeError("Rich fixture result did not match requested native scope")
    if mode in ("C","FULL"):
        require(not os.path.lexists(radio))
        require(all(not os.path.lexists(root/name) for name in FILES[4:6]))
        require(all(not os.path.lexists(root/name) for name in BACKUP))
        for path,tables in ((core,EMPTY_TABLES["data/core.db"]),(focus,EMPTY_TABLES["data/ap-focus.db"]),(inv,EMPTY_TABLES["data/hang-investigations.sqlite3"])):
            if not restarted:
                require(not os.path.lexists(path))
            else:
                require(all(_count(path,table)==0 for table in tables))
        return dict(automatic_events_removed=True,manual_records_removed=True,internal_backup_removed=True)
    require(all(_hash(root/name)==manifest[name] for name in BACKUP))
    require(_rows(focus,"SELECT text,impact FROM note")==[("rich focus note","unknown")])
    require(_rows(focus,"SELECT location FROM ap_location")==[("fixture location",)])
    if mode=="A":
        require(_hash(radio)==manifest[FILES[0]])
        require(all(_hash(root/name)==manifest[name] for name in FILES[4:6]))
        require(all(_count(core,t)>0 for t in AUTO_TABLES))
        require(_rows(core,"SELECT note FROM hang_operator_actions WHERE request_id='rich-report'")==[("rich operator note",)])
        require(_count(inv,"hang_incidents_v15")>0 and _count(inv,"hang_investigations")>0)
        require(_rows(focus,"SELECT final_down,final_up FROM episode")==[(29.0,44.0)])
        return dict(automatic_events_preserved=True,manual_records_preserved=True,internal_backup_preserved=True)
    require(all(not os.path.lexists(root/name) for name in FILES[4:6]))
    require(not os.path.lexists(radio) and all(_count(core,t)==0 for t in AUTO_TABLES))
    require(_rows(core,"SELECT note FROM reset_retained_actions WHERE request_id='rich-report'")==[("rich operator note",)])
    require(_rows(focus,"SELECT provider_epoch,final_down,final_up FROM episode")==[(None,None,None)])
    records={kind:json.loads(data) for kind,data in _rows(inv,"SELECT kind,payload FROM reset_hang_investigation_archive")}
    require(set(records)=={"incident","approval"})
    require(records["incident"]["manual_reports"][0]["note"]=="rich investigation note")
    require(records["approval"]["actor"]=="fixture" and records["approval"]["state"]=="COMPLETED")
    require("rich collected output" not in json.dumps(records))
    require(_count(inv,"hang_investigations")==0)
    return dict(automatic_events_removed=True,manual_records_preserved=True,internal_backup_preserved=True)
