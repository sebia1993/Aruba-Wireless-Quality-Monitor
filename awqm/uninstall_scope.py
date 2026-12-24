"""Read-only ownership inventory for an internally selected AWQM installation."""
from dataclasses import dataclass
from datetime import date
from hashlib import file_digest
import json
from pathlib import Path
import re
import stat
import sys

from .service_config import fixed_local, safe_path


class ScopeUnsafe(ValueError):
    """AWQM could not confine the operation to the authorized data scope."""


_RESERVED=re.compile(r"(?i)(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?\Z")
_DB_END=re.compile(r"(-wal|-shm|-journal)\Z")
_RADIO=re.compile(r"data/radio_(?:(5m|1h)_([0-9]{6})|([0-9]{8}))\.db\Z")
RESET_MARKER=".awqm-reset-pending.json"


def _parts(relative):
    if not isinstance(relative,str):
        raise ScopeUnsafe("invalid scope path")
    names=relative.replace(chr(92),"/").split("/")
    for name in names:
        if (not name or name in (".","..") or name.endswith((" ",".")) or _RESERVED.fullmatch(name)
                or any(ord(c)<32 or c in '<>:"|?*' for c in name)):
            raise ScopeUnsafe("unsafe scope path")
    return names


def _inspect(path, *, directory):
    try:
        info=path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ScopeUnsafe("link or reparse point in approved scope")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise ScopeUnsafe("not an approved directory")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1):
        raise ScopeUnsafe("not an independent regular file")
    return info


def _directory(path):
    path=Path(path)
    if (not path.is_absolute() or ".." in path.parts
            or sys.platform=="win32" and not re.fullmatch(r"[a-zA-Z]:",path.drive)):
        raise ScopeUnsafe("fixed absolute data directory required")
    for parent in (*reversed(path.parents),path):
        _inspect(parent,directory=True)
    try:
        return fixed_local(path)
    except ValueError as exc:
        raise ScopeUnsafe("unsupported data root") from exc


def scope_root(scope, local_appdata, program_data):
    if scope=="desktop":
        root=_directory(_directory(local_appdata)/"AWQM"/"desktop")
        if root.is_relative_to(_directory(program_data)):
            raise ScopeUnsafe("desktop and service root are not isolated")
        return root
    if scope=="service":
        return _directory(_directory(program_data)/"AWQM")
    raise ScopeUnsafe("unknown installation scope")


def owned_file(root, relative):
    names=_parts(relative)
    root=_directory(root)
    item=root.joinpath(*names)
    for n in range(1,len(names)):
        _inspect(root.joinpath(*names[:n]),directory=True)
    info=_inspect(item,directory=False)
    try:
        actual=safe_path(root,"/".join(names))
    except ValueError as exc:
        raise ScopeUnsafe("file escapes the authorized root") from exc
    if actual!=item:
        raise ScopeUnsafe("file changed during inventory")
    return item if info is not None else None


_DATABASE_FILES=frozenset("""
devices.sqlite3 config/operations.db config/ap-areas.sqlite3 control/control-ledger.db
controller-roles.sqlite3 data/core.db data/interests.db data/ap-focus.db data/association.db
data/hang-investigations.sqlite3 data/investigation-history-v1.db data/hourly-rf-v2.db data/controller-roles.sqlite3 data/user-interventions.db logs/web-audit.db
""".split())
_PLAIN_FILES=frozenset("""
.awqm-reset-pending.json config/analysis-settings.json config/ap-anchor-validation.json config/ap-focus.json
config/ap-port-validation.json config/archive-retention.json config/arm-history-validation.json
config/association-history.json config/cause-input-validation.json config/cl02-retention.json
config/client-correlation.json config/client-trail-validation.json config/client-validation.json
config/cluster-aliases.json config/cluster-peer-validation.json config/collection-policy.json config/collection.json
config/control-attestations.json config/display-groups.json config/hang-failure-opt-in.json
config/hang-failure-scopes.json config/hang-local-api.json config/hang-pilot.json config/hang-policy.json
config/hang-role-scope.json config/manual-detail.json config/mm-collection.json config/monitor-ap-validation.json
config/neighbor-validation.json config/planned-maintenance.json config/radio-history-days.json
config/radio-stats-validation.json config/radio-validation.json config/resource-validation.json config/retention.json
config/rf-quality-policy.json config/rf-summary-validation.json config/runtime-scope.json config/selected-history.json
config/manual-backup-outcome.json config/observation-restore-outcome.json
config/service.json config/station-validation.json config/web.json config/wlc-site-display.json
data/hang-failure-demotions.json data/observed-history.dpapi data/maintenance.json
logs/awqm-self-diag.json logs/service-status.json logs/runtime-crash.jsonl
secrets/association-history.dpapi secrets/control-cred-desktop.json secrets/control-cred-service.json
""".split())
_DIRECTORIES={"config","control","data","logs","secrets"}


def _known_root_file(relative):
    if relative in _PLAIN_FILES:
        return True
    core=_DB_END.sub("",relative)
    if core in _DATABASE_FILES:
        return True
    match=_RADIO.fullmatch(core)
    if not match:
        return False
    _,month,day=match.groups()
    try:
        date.fromisoformat(day or month+"01")
    except ValueError:
        return False
    return True


def _unique_fields(pairs):
    obj=dict(pairs)
    if len(obj)!=len(pairs):
        raise ValueError("duplicated declarations")
    return obj


def _managed_archive(root, folder):
    from .archive_retention import NAME
    match=NAME.fullmatch(folder.name)
    if not match:
        return None
    _inspect(folder,directory=True)
    prefix="backup/"+folder.name+"/"
    manifest=owned_file(root,prefix+"manifest.json")
    if manifest is None:
        return None
    with manifest.open("rb") as f:
        raw=f.read(2_000_001)
    if len(raw)>2_000_000:
        return None
    try:
        obj=json.loads(raw,object_pairs_hook=_unique_fields)
    except (ValueError,RecursionError,UnicodeError):
        return None
    if not isinstance(obj,dict):
        return None
    names=obj.get("files")
    hashes=obj.get("sha256")
    if (type(obj.get("format")) is not int or obj["format"]!=1 or obj.get("mode")!="diagnostic"
            or obj.get("include_raw") is not False or obj.get("include_aggregates") is not (match[1]=="aggregate")
            or obj.get("scope") not in ("radio-core-only","radio-core-audit")
            or not isinstance(names,list) or len(names)>10_000
            or not all(isinstance(x,str) for x in names) or len(names)!=len(set(names))
            or not isinstance(hashes,dict) or set(names)!=hashes.keys() or "core.db" not in names
            or ("web-audit.db" in names)!=(obj["scope"]=="radio-core-audit")):
        return None
    for name,digest in hashes.items():
        radio=(name.startswith(("radio_5m_","radio_1h_")) and match[1]=="aggregate"
               and _RADIO.fullmatch("data/"+name) and _known_root_file("data/"+name))
        if (name not in ("core.db","web-audit.db","interests.db") and not radio
                or not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest)):
            return None
    found={path.name for path in folder.iterdir()}
    if found-(set(names)|{"manifest.json"}):
        return None
    files=[]
    for name in sorted(found-{"manifest.json"}):
        item=owned_file(root,prefix+name)
        if item is None:
            raise ScopeUnsafe("archive inventory changed")
        with item.open("rb") as f:
            if file_digest(f,"sha256").hexdigest()!=hashes[name]:
                return None
        files.append(prefix+name)
    return (*files,prefix+"manifest.json")


@dataclass(frozen=True)
class OwnedFiles:
    owned: tuple[str,...]
    unclassified: int


def plan_owned_files(root, scope):
    root=_directory(root)
    if not ((scope=="desktop" and root.name=="desktop" and root.parent.name=="AWQM")
            or (scope=="service" and root.name=="AWQM")):
        raise ScopeUnsafe("installation scope does not match its data root")
    if _inspect(root,directory=True) is None:
        return OwnedFiles((),0)
    owned=[]
    unknown=0

    def add(relative):
        nonlocal unknown
        if _known_root_file(relative):
            if owned_file(root,relative) is not None:owned.append(relative)
        else:
            unknown+=1

    for entry in root.iterdir():
        if entry.name=="backup":
            _inspect(entry,directory=True)
            for folder in entry.iterdir():
                archive=_managed_archive(root,folder)
                if archive is None:unknown+=1
                else:owned.extend(archive)
        elif entry.name in _DIRECTORIES:
            _inspect(entry,directory=True)
            for item in entry.iterdir():
                add(entry.name+"/"+item.name)
        else:
            add(entry.name)
    return OwnedFiles(tuple(sorted(owned,key=lambda name:(name.endswith("/manifest.json"),name))),unknown)
