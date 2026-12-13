"""Portable WLC display groups: whole-group identity checks and no device actions."""
from copy import deepcopy
import json
import re

from . import ap_alias_backup, display_settings
from .portable_settings_backup import MAX_BACKUP_BYTES

_ERROR = "Invalid WLC display group backup"
_REF = re.compile(r"wlc-[a-f0-9]{64}")
_SLOT = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _name(value):
    if not isinstance(value, str) or len(value)>48 or ap_alias_backup.alias_label(value)!=value:
        raise ValueError(_ERROR)
    return value


def _records(rows):
    if type(rows) is not list or len(rows)>100:
        raise ValueError(_ERROR)
    result, seen = [],set()
    for row in rows:
        if type(row) is not dict or row.keys()!={"name","type","members"} or row["type"] not in ("ha","cluster"):
            raise ValueError(_ERROR)
        name,kind,members=_name(row["name"]),row["type"],row["members"]
        if type(members) is not list or not 2<=len(members)<=200:
            raise ValueError(_ERROR)
        portable=[]
        for member in members:
            if type(member) is not dict or member.keys()!={"ref","role"}:
                raise ValueError(_ERROR)
            ref,role=member["ref"],member["role"]
            if type(ref) is not str or not _REF.fullmatch(ref) or ref in seen or type(role) is not str:
                raise ValueError(_ERROR)
            seen.add(ref)
            portable.append({"ref":ref,"role":role})
        roles=sorted(item["role"] for item in portable)
        if len(seen)>200 or (kind=="ha" and roles!=["Active","Standby"]) or (kind=="cluster" and any(roles)):
            raise ValueError(_ERROR)
        result.append({"name":name,"type":kind,"members":sorted(portable,key=lambda item:item["ref"])})
    return result


def _unique(pairs):
    out={}
    for key,value in pairs:
        if key in out:
            raise ValueError(_ERROR)
        out[key]=value
    return out


def encode_groups(rows):
    raw=json.dumps({"version":1,"displayGroups":_records(rows)},ensure_ascii=False,
                   separators=(",",":"),sort_keys=True).encode("utf-8")
    if len(raw)>MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    return raw


def decode_groups(raw):
    if type(raw) is not bytes or not 0<len(raw)<=MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    try:
        doc=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique)
    except (ValueError,RecursionError):
        raise ValueError(_ERROR) from None
    if (type(doc) is not dict or doc.keys()!={"version","displayGroups"} or type(doc["version"]) is not int
            or doc["version"]!=1):
        raise ValueError(_ERROR)
    return _records(doc["displayGroups"])


def _scope(by_ref):
    if (type(by_ref) is not dict or len(by_ref)>200 or
        any(type(k)is not str or not _REF.fullmatch(k) or type(v)is not str or not _SLOT.fullmatch(v)
            for k,v in by_ref.items()) or len(set(by_ref.values()))!=len(by_ref)):
        raise ValueError(_ERROR)


def export_groups(current, by_slot):
    by_ref={ref:slot for slot,ref in by_slot.items()}
    _scope(by_ref)
    if len(by_ref)!=len(by_slot):
        raise ValueError(_ERROR)
    exported=[]
    for group in current:
        if not all(member["controller"] in by_slot for member in group["members"]):
            continue
        try:
            name=_name(group["name"])
        except ValueError:
            continue
        exported.append({"name":name,"type":group["type"],
                         "members":[{"ref":by_slot[member["controller"]],"role":member["role"]}
                                    for member in group["members"]]})
    return encode_groups(exported),len(current)-len(exported)


def preview_groups(current, by_ref, raw, mode):
    """Preserve unrelated groups; partial overlap or missing evidence is unavailable."""
    if mode not in ("merge","replace"):
        raise ValueError(_ERROR)
    _scope(by_ref)
    groups=deepcopy(current)
    roster=set(by_ref.values())|{m["controller"] for g in groups for m in g["members"]}
    display_settings.index_groups(groups,roster)
    changed=unavailable=0
    for item in decode_groups(raw):
        if any(member["ref"] not in by_ref for member in item["members"]):
            unavailable+=1
            continue
        members=sorted(({"controller":by_ref[member["ref"]],"role":member["role"]}
                        for member in item["members"]),key=lambda member:member["controller"])
        wanted={member["controller"] for member in members}
        matching=[(i,g,{m["controller"] for m in g["members"]})
                  for i,g in enumerate(groups) if any(m["controller"] in wanted for m in g["members"])]
        if matching:
            if len(matching)!=1 or matching[0][2]!=wanted:
                unavailable+=1
                continue
            index,old,_=matching[0]
            try:
                _name(old["name"])
            except ValueError:
                unavailable+=1
                continue
            candidate={"id":old["id"],"name":item["name"],"type":item["type"],"members":members}
            before={**old,"members":sorted(old["members"],key=lambda member:member["controller"])}
            if mode=="replace" and candidate!=before:
                groups[index]=candidate
                changed+=1
        else:
            key="backup-"+item["members"][0]["ref"][4:24]
            if any(g["id"].casefold()==key for g in groups):
                unavailable+=1
                continue
            groups.append({"id":key,"name":item["name"],"type":item["type"],"members":members})
            changed+=1
    display_settings.index_groups(groups,roster)
    return {"groups":groups,"changed":changed,"unavailable":unavailable}


def _site_records(value):
    if type(value) is not dict or len(value) > 200:
        raise ValueError(_ERROR)
    if any(type(ref) is not str or not _REF.fullmatch(ref) or _name(name) != name
           for ref, name in value.items()):
        raise ValueError(_ERROR)
    return dict(value)


def encode_sites(value):
    raw = json.dumps({"version": 1, "siteNames": _site_records(value)}, ensure_ascii=False,
                     sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    return raw


def decode_sites(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None
    if (type(value) is not dict or value.keys() != {"version", "siteNames"}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ValueError(_ERROR)
    return _site_records(value["siteNames"])


def export_sites(current, by_ref):
    _scope(by_ref)
    exportable = {}
    for ref, slot in by_ref.items():
        if slot not in current:
            continue
        try:
            exportable[ref] = _name(current[slot])
        except ValueError:
            continue
    return encode_sites(exportable), len(current) - len(exportable)


def preview_sites(current, by_ref, raw, mode):
    _scope(by_ref)
    if mode not in ("merge", "replace"):
        raise ValueError(_ERROR)
    patch, changes, unavailable = {}, [], 0
    for ref, name in sorted(decode_sites(raw).items()):
        slot = by_ref.get(ref)
        if slot is None:
            unavailable += 1
            continue
        before = current.get(slot)
        if before == name or (before is not None and mode == "merge"):
            continue
        if before is not None:
            try:
                before = _name(before)
            except ValueError:
                before = "보호된 기존 표시명"
        patch[slot] = name
        changes.append({"before": before, "after": name})
    return patch, changes, unavailable
