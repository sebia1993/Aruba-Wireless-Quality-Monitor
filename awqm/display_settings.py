"""Display-only configuration. No SSH, telemetry or credentials belong here."""
import hashlib
import json
import re

from .service_config import safe_path
from .portable_settings_backup import (project_observation_columns, replacement_observation_columns,
                                       validate_backup_columns)
from .internal_diagnostics import record_suppressed_exception


_GROUP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")
_GROUP_NAME = re.compile(r"[\w .()·-]{1,48}")
_UI_ID = re.compile(r"[a-z][a-z0-9-]{0,40}")


def index_groups(groups, registered):
    """Validate the entire replacement before a caller changes any rows."""
    if type(groups) is not list or len(groups) > len(registered) // 2:
        raise ValueError("등록 장비와 그룹 수를 확인하세요.")
    result, seen = {}, set()
    for group in groups:
        if type(group) is not dict or set(group) != {"id", "type", "name", "members"}:
            raise ValueError("그룹 필드를 확인하세요.")
        key, kind, name, members = (group[k] for k in ("id", "type", "name", "members"))
        if (not isinstance(key, str) or not _GROUP_ID.fullmatch(key) or key.casefold() in seen
                or not isinstance(name, str) or not _GROUP_NAME.fullmatch(name) or name.strip() != name
                or kind not in ("ha", "cluster")):
            raise ValueError("그룹 ID 중복, 표시명 또는 유형을 확인하세요.")
        seen.add(key.casefold())
        if type(members) is not list or not 2 <= len(members) <= len(registered):
            raise ValueError("그룹에 등록 장비를 2대 이상 지정하세요.")
        roles = []
        for member in members:
            if type(member) is not dict or set(member) != {"controller", "role"}:
                raise ValueError("그룹 장비 필드를 확인하세요.")
            slot, role = member["controller"], member["role"]
            if not isinstance(slot, str) or slot not in registered or slot in result:
                raise ValueError("등록되지 않았거나 중복 지정한 장비가 있습니다.")
            if not isinstance(role, str) or (kind == "cluster" and role):
                raise ValueError("클러스터 역할은 관측값만 사용합니다.")
            roles.append(role)
            result[slot] = {"type": kind, "id": key, "name": name, "role": role}
        if kind == "ha" and sorted(roles) != ["Active", "Standby"]:
            raise ValueError("HA는 설정상 Active와 Standby를 한 대씩 지정하세요.")
    return result


def service_groups(cfg):
    """Optional protected sidecar. Never block collection on a bad display label."""
    try:
        path = safe_path(cfg.root, "config/display-groups.json")
        if not path.exists():
            return {}, False
        if not path.is_file() or path.stat().st_size > 128000:
            raise ValueError
        document = json.loads(path.read_text(encoding="utf-8"))
        if (type(document) is not dict or set(document) != {"version", "groups"}
                or type(document["version"]) is not int or document["version"] != 1):
            raise ValueError
        return index_groups(document["groups"], {target.id for target in cfg.targets}), False
    except (OSError, ValueError, RecursionError):
        return {}, True


def validate_preferences(values):
    if (type(values) is not dict or set(values) - {"theme", "collapsed", "columns", "apPageSize"}
            or values.get("theme", "dark") not in ("dark", "light", "system")
            or type(values.get("collapsed", False)) is not bool
            or type(values.get("apPageSize", 25)) is not int or values.get("apPageSize", 25) not in (25, 50, 100, 200)):
        raise ValueError("화면 설정을 확인하세요.")
    columns = values.get("columns", {})
    if type(columns) is not dict or len(columns) > 100:
        raise ValueError("표 설정을 확인하세요.")
    for table, spec in columns.items():
        if (not isinstance(table, str) or not _UI_ID.fullmatch(table) or type(spec) is not dict
                or set(spec) != {"version", "order", "hidden"}
                or type(spec["version"]) is not int or spec["version"] != 1):
            raise ValueError("표 형식 및 버전을 확인하세요.")
        order, hidden = spec["order"], spec["hidden"]
        for ids in (order, hidden):
            if (type(ids) is not list or len(ids) > 64
                    or any(not isinstance(key, str) or not _UI_ID.fullmatch(key) for key in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("표의 열 ID와 중복 여부를 확인하세요.")
        if not order or not set(hidden) < set(order):
            raise ValueError("표시할 열을 한 개 이상 지정하세요.")
    return values


def discard_changed_groups(db):
    """An ID may be reused for a different IP. Retire its entire group atomically."""
    # Upgrade/rollback must not alter the original profile or host-key schemas.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_members'").fetchone():
        return
    db.execute("""DELETE FROM display_members WHERE group_id IN (
        SELECT m.group_id FROM display_members m LEFT JOIN profiles p
        ON m.controller=p.id AND m.host=p.host WHERE p.id IS NULL)""")


def read_groups(db):
    registered = dict(db.execute("SELECT id, host FROM profiles ORDER BY id"))
    groups = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_members'").fetchone():
        # Missing peers invalidate the whole label even after an older app edited profiles.
        rows = db.execute("""SELECT group_id,kind,name,controller,role FROM display_members
            WHERE group_id NOT IN (SELECT m.group_id FROM display_members m LEFT JOIN profiles p
                ON m.controller=p.id AND m.host=p.host WHERE p.id IS NULL)
            ORDER BY group_id,controller""")
        for key, kind, name, slot, role in rows:
            group = groups.setdefault(key, {"id": key, "type": kind, "name": name, "members": []})
            group["members"].append({"controller": slot, "role": role})
    values = list(groups.values())
    index_groups(values, registered)
    revision = hashlib.sha256(json.dumps([registered, values], sort_keys=True).encode()).hexdigest()
    return {"groups": values, "revision": revision}


def replace_groups(db, groups, revision):
    db.execute("BEGIN IMMEDIATE")
    if read_groups(db)["revision"] != revision:
        raise ValueError("다른 창에서 그룹 또는 장비가 변경되었습니다. 새로 불러오세요.")
    write_groups(db, groups)


def write_groups(db, groups):
    """Write validated display metadata inside the caller's active transaction."""
    if not db.in_transaction:
        raise ValueError("표시 그룹 저장에 트랜잭션이 필요합니다.")
    hosts = dict(db.execute("SELECT id, host FROM profiles"))
    indexed = index_groups(groups, hosts)
    db.execute("""CREATE TABLE IF NOT EXISTS display_members (
        controller TEXT PRIMARY KEY, host TEXT NOT NULL, group_id TEXT NOT NULL,
        kind TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL)""")
    db.execute("DELETE FROM display_members")
    db.executemany("""INSERT INTO display_members(controller,host,group_id,kind,name,role)
        VALUES (?,?,?,?,?,?)""", [(slot, hosts[slot], item["id"], item["type"], item["name"], item["role"])
                                for slot, item in indexed.items()])


def validate_site_names(names, registered):
    """Independent display namespace; never creates or reclassifies a controller."""
    if (type(names) is not dict or len(names) > len(registered)
            or any(slot not in registered or type(name) is not str
                   or not _GROUP_NAME.fullmatch(name) or name.strip() != name
                   for slot, name in names.items())):
        raise ValueError("등록 장비와 지점·건물 표시명을 확인하세요.")
    return names


def service_wlc_sites(cfg):
    """Optional protected labels; only matching configured slots and IPs are allowed."""
    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("duplicate site display field")
        return out

    try:
        path = safe_path(cfg.root, "config/wlc-site-display.json")
        if not path.exists():
            return {}, False
        if not path.is_file() or path.stat().st_size > 128000:
            raise ValueError("site display file too large")
        with path.open("rb") as stream:
            raw = stream.read(128001)
        if len(raw) > 128000:
            raise ValueError("site display file too large")
        cfg_doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        registered = {target.id: target.ip for target in cfg.targets}
        if (type(cfg_doc) is not dict or set(cfg_doc) != {"version", "sites"}
                or type(cfg_doc["version"]) is not int or cfg_doc["version"] != 1
                or type(cfg_doc["sites"]) is not list or len(cfg_doc["sites"]) > len(registered)):
            raise ValueError("invalid site display schema")
        labels = {}
        for site in cfg_doc["sites"]:
            if type(site) is not dict or set(site) != {"controller", "management_ip", "group_name"}:
                raise ValueError("invalid site display entry")
            slot = site["controller"]
            if (type(slot) is not str or slot in labels or slot not in registered
                    or type(site["management_ip"]) is not str or site["management_ip"] != registered[slot]):
                raise ValueError("unmatched controller site display entry")
            labels[slot] = site["group_name"]
        return validate_site_names(labels, registered), False
    except (OSError, ValueError, RecursionError):
        return {}, True


def _site_identities(db):
    return {slot: hashlib.sha256(json.dumps([host, pin, known], ensure_ascii=False).encode()).hexdigest()
            for slot, host, pin, known in db.execute("SELECT id, host, fingerprint, known_hosts FROM profiles")}


def _sites_exist(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wlc_site_display'").fetchone()


def _site_names(db, identities):
    if not _sites_exist(db):
        return {}
    labels = {slot: name for slot, identity, name in db.execute(
        "SELECT controller, identity, group_name FROM wlc_site_display")
        if identities.get(slot) == identity}
    return validate_site_names(labels, identities)


def read_wlc_sites(db):
    identities = _site_identities(db)
    names = _site_names(db, identities)
    # Site labels follow their stable host/trust identity. An edit receipt
    # also binds the stored profile incarnation, even after same-address reuse.
    registered = dict(db.execute("SELECT id,hex(revision) FROM profiles"))
    revision = hashlib.sha256(json.dumps([identities, registered, names], sort_keys=True).encode()).hexdigest()
    return {"group_names": names, "revision": revision}


def replace_wlc_sites(db, names, revision):
    db.execute("BEGIN IMMEDIATE")
    if read_wlc_sites(db)["revision"] != revision:
        raise ValueError("다른 창에서 장비 또는 표시명이 변경되었습니다. 새로 불러오세요.")
    identities = _site_identities(db)
    validate_site_names(names, identities)
    db.execute("""CREATE TABLE IF NOT EXISTS wlc_site_display (
        controller TEXT PRIMARY KEY, identity TEXT NOT NULL, group_name TEXT NOT NULL)""")
    db.execute("DELETE FROM wlc_site_display")
    db.executemany("INSERT INTO wlc_site_display(controller, identity, group_name) VALUES (?,?,?)",
                   [(slot, identities[slot], name) for slot, name in sorted(names.items())])


def change_wlc_site_row(db, slot, host, name, revision):
    """Seal a single display-only edit to its exact current stored identity."""
    if any(type(value) is not str for value in (slot,host,name,revision)):
        raise ValueError("표시명을 변경할 등록 장비를 확인하세요.")
    db.execute("BEGIN IMMEDIATE")
    if read_wlc_sites(db)["revision"] != revision:
        raise ValueError("다른 창에서 장비 또는 표시명이 변경되었습니다. 새로 불러오세요.")
    if db.execute("SELECT host FROM profiles WHERE id=?",(slot,)).fetchone()!=(host,):
        raise ValueError("현재 등록 장비의 주소와 일치하지 않습니다. 새로 불러오세요.")
    if name:
        write_wlc_site_patch(db,{slot:name})
    elif _sites_exist(db):
        db.execute("DELETE FROM wlc_site_display WHERE controller=?",(slot,))
    return read_wlc_sites(db)


def write_wlc_site_patch(db, names):
    """Update only these active slots in the caller's current write transaction."""
    if not db.in_transaction:
        raise ValueError("지점·건물 저장에 트랜잭션이 필요합니다.")
    identities = _site_identities(db)
    validate_site_names(names, identities)
    db.execute("""CREATE TABLE IF NOT EXISTS wlc_site_display (
        controller TEXT PRIMARY KEY, identity TEXT NOT NULL, group_name TEXT NOT NULL)""")
    db.executemany("""INSERT INTO wlc_site_display(controller, identity, group_name) VALUES (?, ?, ?)
        ON CONFLICT(controller) DO UPDATE SET identity=excluded.identity, group_name=excluded.group_name""",
                   [(slot, identities[slot], name) for slot, name in sorted(names.items())])


def discard_changed_wlc_sites(db):
    if not _sites_exist(db):
        return
    identities = _site_identities(db)
    stale = [(slot,) for slot, identity in db.execute("SELECT controller, identity FROM wlc_site_display")
             if identities.get(slot) != identity]
    db.executemany("DELETE FROM wlc_site_display WHERE controller=?", stale)


def _display_document(raw):
    if not isinstance(raw, str) or len(raw) > 1_000_000:
        raise ValueError("invalid display settings size")
    return validate_preferences(json.loads(raw))


def _pref_row(db, backup=False):
    table = "display_preferences_last_good" if backup else "display_preferences"
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return None
    return db.execute(f"SELECT preferences FROM {table} WHERE id=1").fetchone()


def read_preferences(db):
    row = _pref_row(db)
    # No row is a valid default/reset state, not evidence of corruption.
    if row is None:
        return {}
    try:
        return _display_document(row[0])
    except (ValueError, TypeError, RecursionError) as exc:
        record_suppressed_exception("display_settings.preferences_invalid", exc)
    backup = _pref_row(db, backup=True)
    if backup is not None:
        try:
            valid = _display_document(backup[0])
        except (ValueError, TypeError, RecursionError) as exc:
            record_suppressed_exception("display_settings.preferences_backup_invalid", exc)
        else:
            # Effective recovery only; leave the bad row intact until an
            # explicit edit. Do not recover the profiles or credentials DB.
            record_suppressed_exception("display_settings.preferences_last_good", ValueError())
            return valid
    return {}


def write_preferences(db, prefs):
    # The profile owner already holds its serialized write transaction. Mirror
    # only validated cosmetic settings in that same transaction.
    encoded = json.dumps(validate_preferences(prefs))
    for table in ("display_preferences", "display_preferences_last_good"):
        db.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
            id INTEGER PRIMARY KEY CHECK(id=1), preferences TEXT NOT NULL)""")
        db.execute(f"""INSERT INTO {table}(id,preferences) VALUES(1,?)
            ON CONFLICT(id) DO UPDATE SET preferences=excluded.preferences""", (encoded,))


def _observation_backup_snapshot(current):
    encoded = json.dumps(current, sort_keys=True, separators=(",", ":")).encode("utf-8")
    revision = hashlib.sha256(b"awqm-portable-observation-columns-v1:" + encoded).hexdigest()
    return {"revision": revision, "columns": project_observation_columns(current.get("columns", {}))}


def _backup_preferences(db):
    # Do not apply a backup across a corrupt primary document, even if the
    # ordinary read operation can show the last known good preferences.
    row = _pref_row(db) if db is not None else None
    return _display_document(row[0]) if row is not None else {}


def backup_observation_columns(db=None):
    return _observation_backup_snapshot(_backup_preferences(db))


def restore_observation_columns(db, columns, revision):
    desired = validate_backup_columns(columns)
    db.execute("BEGIN IMMEDIATE")
    existing = _backup_preferences(db)
    snapshot = _observation_backup_snapshot(existing)
    if snapshot["revision"] != revision:
        raise ValueError("다른 창에서 표 또는 화면 설정을 변경했습니다. 새로 확인하세요.")
    if snapshot["columns"] == desired:
        return False
    combined = replacement_observation_columns(existing.get("columns", {}), desired)
    write_preferences(db, {**existing, "columns": combined})
    return True
