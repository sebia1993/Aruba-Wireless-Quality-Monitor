"""Display-only configuration. No SSH, telemetry or credentials belong here."""
import hashlib
import json
import re

from .service_config import safe_path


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
    if (type(values) is not dict or set(values) - {"theme", "collapsed", "columns"}
            or values.get("theme", "dark") not in ("dark", "light", "system")
            or type(values.get("collapsed", False)) is not bool):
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
    hosts = dict(db.execute("SELECT id, host FROM profiles"))
    indexed = index_groups(groups, hosts)
    db.execute("""CREATE TABLE IF NOT EXISTS display_members (
        controller TEXT PRIMARY KEY, host TEXT NOT NULL, group_id TEXT NOT NULL,
        kind TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL)""")
    db.execute("DELETE FROM display_members")
    db.executemany("""INSERT INTO display_members(controller,host,group_id,kind,name,role)
        VALUES (?,?,?,?,?,?)""", [(slot, hosts[slot], item["id"], item["type"], item["name"], item["role"])
                                for slot, item in indexed.items()])


def read_preferences(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_preferences'").fetchone():
        return {}
    row = db.execute("SELECT preferences FROM display_preferences WHERE id=1").fetchone()
    try:
        return validate_preferences(json.loads(row[0])) if row else {}
    except (ValueError, TypeError, RecursionError):
        return {}
