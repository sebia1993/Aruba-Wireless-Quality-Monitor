"""Strict portable settings boundary; does not access storage or authorize changes."""

import json
import re

from .policy_restore_transport import MAX_POLICY_FILE_BYTES

MAX_BACKUP_BYTES = 64 * 1024
_VERSION = 1
_ERROR = "Invalid settings backup"
_DISPLAY_CHOICES = {
    "theme": ("system", "dark", "light"),
    "font": ("sm", "md", "lg"),
    "density": ("roomy", "compact"),
}
_DISPLAY_FLAGS = {"shortcuts", "highContrast"}
_OVERVIEW_KEYS = frozenset({"rf", "history", "radio", "client"})
# Portable only for stable, named observation schemas. Keep this allowlist in
# sync with diagnostic-dom.js; the round-trip test covers each live schema.
_COLUMN_SCHEMA = {
    "obs-wlc": "+wlc name +role +ssh resources -membership apload clients +radio -schedule",
    "obs-ap": "+ap +status clients -wlc -bands -utilization -interference -radios -approval -model -time",
    "obs-radios": "+ap -wlc band -channel utilization interference -noise clients +status -reference -approval -risk -time -location",
    "obs-ssids": "+ssid +bssid +ap +wlc band channel bss association -time",
    "obs-client": "+client +ap +wlc band health snr phy -quality -tx retry -window -airtime -candidate -comparison +time",
}
_PRESET_NAME = re.compile(r"[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,31}")
_PRIVATE_NAME = re.compile(r"password|passwd|passphrase|credential|secret|token|apikey|비밀번호|인증정보|인증키|토큰")
_FILTER_PREFIX = "share=1&view=observations&tab="
_METRIC_SORTS = {"utilization", "utilization_asc", "interference", "interference_asc", "clients", "clients_asc"}
_THRESHOLD_MAX = {"clientWatch": 1000, "clientDanger": 1000, "rfWatch": 100, "rfDanger": 100}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_ERROR)
        result[key] = value
    return result


def _reject_number(_):
    raise ValueError(_ERROR)


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def _identifier_list(items, allowed):
    return (type(items) is list and len(items) <= len(allowed)
            and all(type(item) is str and item in allowed for item in items)
            and len(set(items)) == len(items))


def _layout(value, required_keys, permitted, hideable, *, column=False):
    if type(value) is not dict or value.keys() != required_keys:
        raise ValueError(_ERROR)
    if column and not _integer(value["version"], 1, 1):
        raise ValueError(_ERROR)
    order, hidden = value["order"], value["hidden"]
    if (not _identifier_list(order, permitted) or len(order) != len(permitted)
            or not _identifier_list(hidden, hideable)):
        raise ValueError(_ERROR)
    result = {"order": list(order), "hidden": list(hidden)}
    if column:
        result["version"] = 1
    return result


def validate_backup_columns(value):
    if type(value) is not dict or value.keys() - _COLUMN_SCHEMA.keys():
        raise ValueError(_ERROR)
    result = {}
    for table, spec in value.items():
        tokens = _COLUMN_SCHEMA[table].split()
        ids = {token.lstrip("+-") for token in tokens}
        hideable = {token.lstrip("-") for token in tokens if not token.startswith("+")}
        # Validate the complete legacy v1 layout before removing the retired
        # AP metrics column. Unknown, partial and duplicate columns still fail.
        legacy = (table == "obs-ap" and type(spec) is dict
                  and type(spec.get("order")) is list and "metrics" in spec["order"])
        if legacy:
            ids.add("metrics")
            hideable.add("metrics")
        layout = _layout(spec, {"version", "order", "hidden"}, ids, hideable, column=True)
        if legacy:
            for key in ("order", "hidden"):
                layout[key] = [item for item in layout[key] if item != "metrics"]
        result[table] = layout
    return result


def project_observation_columns(current):
    """Project validated stored preferences with the same defaults as the UI."""
    result = {}
    for table, spec in current.items():
        if table not in _COLUMN_SCHEMA:
            continue
        fields = _COLUMN_SCHEMA[table].split()
        ids = [token.lstrip("+-") for token in fields]
        order = [key for key in spec["order"] if key in ids]
        missing = [key for key in ids if key not in order]
        hidden = []
        for token, key in zip(fields, ids):
            if not token.startswith("+") and (key in spec["hidden"] if key in order else token.startswith("-")):
                hidden.append(key)
        result[table] = {"version": 1, "order": order + missing, "hidden": hidden}
    return result


def replacement_observation_columns(current, desired):
    """Replace only recognized portable tables; retain all local-only tables."""
    return {**{table: spec for table, spec in current.items() if table not in _COLUMN_SCHEMA},
            **validate_backup_columns(desired)}

def _valid_preset_filter(value):
    if type(value) is not str or len(value) > 160 or not value.startswith(_FILTER_PREFIX):
        return False
    tab, *fields = value[len(_FILTER_PREFIX):].split("&")
    if tab not in {"ap", "radios", "ssids", "client"}:
        return False
    options = {"band": {"2.4GHz", "5GHz", "6GHz", "unknown"}}
    if tab in {"ap", "radios"}:
        options["quick"] = {"attention", "high_utilization"}
        if tab == "ap":
            options["quick"].add("factory_name")
            options["area"] = {"1"}
        options["sort"] = {"severity", "name"} | _METRIC_SORTS
        if tab == "ap":
            options["sort"].update(("recent_change", "total_clients", "total_clients_asc"))
    pairs = [part.split("=", 1) for part in fields]
    keys = [pair[0] for pair in pairs]
    return (keys == [key for key in options if key in keys]
            and all(len(pair) == 2 and pair[1] in options[pair[0]] for pair in pairs))


def _presets(value):
    if type(value) is not list or len(value) > 8:
        raise ValueError(_ERROR)
    result, names = [], set()
    for entry in value:
        if type(entry) is not dict or entry.keys() != {"name", "filter"}:
            raise ValueError(_ERROR)
        name = entry["name"]
        if (type(name) is not str or _PRESET_NAME.fullmatch(name) is None or name.strip() != name
                or _PRIVATE_NAME.search(re.sub(r"[ _-]", "", name.lower()))
                or name.lower() in names or not _valid_preset_filter(entry["filter"])):
            raise ValueError(_ERROR)
        names.add(name.lower())
        result.append(dict(entry))
    return result


def _validate_settings(settings):
    if type(settings) is not dict or settings.keys() - {"display", "referenceThresholds", "overviewLayout", "columns", "presets"}:
        raise ValueError(_ERROR)
    result = {}
    if "display" in settings:
        display = settings["display"]
        if type(display) is not dict:
            raise ValueError(_ERROR)
        for key, value in display.items():
            if key in _DISPLAY_CHOICES:
                valid = type(value) is str and value in _DISPLAY_CHOICES[key]
            elif key in _DISPLAY_FLAGS:
                valid = type(value) is bool
            elif key == "drawerWidth":
                valid = _integer(value, 340, 680)
            else:
                valid = False
            if not valid:
                raise ValueError(_ERROR)
        result["display"] = dict(display)
    if "referenceThresholds" in settings:
        thresholds = settings["referenceThresholds"]
        if (type(thresholds) is not dict or thresholds.keys() != _THRESHOLD_MAX.keys()
                or not all(_integer(thresholds[k], 1, bound) for k, bound in _THRESHOLD_MAX.items())
                or thresholds["clientWatch"] >= thresholds["clientDanger"]
                or thresholds["rfWatch"] >= thresholds["rfDanger"]):
            raise ValueError(_ERROR)
        result["referenceThresholds"] = dict(thresholds)
    if "overviewLayout" in settings:
        result["overviewLayout"] = _layout(settings["overviewLayout"], {"order", "hidden"},
                                           _OVERVIEW_KEYS, _OVERVIEW_KEYS)
    if "columns" in settings:
        result["columns"] = validate_backup_columns(settings["columns"])
    if "presets" in settings:
        result["presets"] = _presets(settings["presets"])
    return result


def decode_backup(raw):
    """Read a bounded UTF-8 JSON payload, returning only validated settings."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BACKUP_BYTES:
        raise ValueError(_ERROR)
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                              parse_constant=_reject_number, parse_float=_reject_number)
    except (ValueError, RecursionError):
        document = None
    if (type(document) is not dict or document.keys() != {"version", "settings"}
            or not _integer(document["version"], _VERSION, _VERSION)):
        raise ValueError(_ERROR)
    return _validate_settings(document["settings"])


def encode_backup(settings):
    """Export an explicitly projected allowlisted settings payload."""
    document = {"version": _VERSION, "settings": _validate_settings(settings)}
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def preview_backup_restore(current, raw, mode):
    """Compute a read-only preview for the selected portable categories.

    Inputs must already be projected for the same owner. No storage is touched:
    a caller still needs to revalidate the owner and exact current revision
    after the user confirms. Omitted categories are not implicitly reset.
    """
    if mode not in ("merge", "replace"):
        raise ValueError(_ERROR)
    settings = _validate_settings(current)
    incoming = decode_backup(raw)
    changes = []
    for section, new_value in sorted(incoming.items()):
        if section in ("display", "columns"):
            before = settings.get(section, {})
            after = ({**new_value, **before} if mode == "merge" else new_value)
            keys = sorted(before.keys() | after.keys())
            for key in keys:
                if key not in before:
                    action = "add"
                elif key not in after:
                    action = "remove"
                elif before[key] != after[key]:
                    action = "update"
                else:
                    continue
                changes.append({"section": section, "field": key, "action": action})
            settings[section] = after
        elif section == "presets" and mode == "merge" and section in settings:
            before = settings[section]
            names = {preset["name"].lower() for preset in before}
            additions = [preset for preset in new_value if preset["name"].lower() not in names]
            if additions:
                settings[section] = _presets(before + additions)
                changes.append({"section": section, "field": None, "action": "update"})
        elif section not in settings:
            settings[section] = new_value
            changes.append({"section": section, "field": None, "action": "add"})
        elif mode == "replace" and settings[section] != new_value:
            settings[section] = new_value
            changes.append({"section": section, "field": None, "action": "update"})
    return {"settings": settings, "changes": changes}


# --- v1.5 UI-012 Unified 3-Category Backup & Legacy Auto-Detection ---
V15_POLICY_BUNDLE_KIND = "awqm_device_policy_bundle"
V15_POLICY_BUNDLE_VERSION = 1
_FORBIDDEN_POLICY_KEYS = frozenset({
    "password", "passwd", "passphrase", "secret", "dpapi", "dpapi_blob",
    "token", "known_hosts", "host_key", "host_keys", "fingerprint",
    "control_account", "control_password", "attestation", "field_approval",
    "field_approvals", "reboot_approval", "private_key",
})
_POLICY_SECTIONS = frozenset({"collection_policy", "rf_policy", "areas", "wlc_metadata"})


def _contains_forbidden_secret_key(obj) -> str | None:
    def check(value, level):
        if level > 24:
            raise ValueError("policy nesting exceeds limit")
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).lower() in _FORBIDDEN_POLICY_KEYS:
                    return str(key)
                hit = check(child, level + 1)
                if hit:
                    return hit
        elif isinstance(value, list):
            for child in value:
                hit = check(child, level + 1)
                if hit:
                    return hit
        return None
    return check(obj, 0)


def detect_backup_format(raw: bytes) -> dict:
    """Auto-detect v1.5 unified or legacy JSON backup category without writing anything."""
    if type(raw) is not bytes or not 0 < len(raw) <= 2 * MAX_BACKUP_BYTES:
        raise ValueError("지원 크기(최대 128 KiB)를 초과하거나 비어 있는 파일입니다.")
    head = raw.lstrip()[:16]
    if head.startswith((b"PK\x03\x04", b"<", b"<!", b"SQLite format")):
        raise ValueError("JSON 백업 파일이 아닙니다.")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ValueError("올바른 UTF-8 JSON 백업 파일이 아닙니다.") from None
    if type(doc) is not dict:
        raise ValueError("JSON 객체 형식이 아닙니다.")
    forbidden = _contains_forbidden_secret_key(doc)
    if forbidden:
        raise ValueError(f"비밀정보 또는 신뢰/승인 필드('{forbidden}')는 일반 백업에서 허용되지 않습니다.")

    if doc.get("kind") == V15_POLICY_BUNDLE_KIND and doc.get("version") == V15_POLICY_BUNDLE_VERSION:
        sections = [k for k in ("collection_policy", "rf_policy", "areas", "wlc_metadata") if k in (doc.get("sections") or {})]
        return {"category": "device_policy", "format": "v15_device_policy", "version": 1, "sections": sections}
    if set(doc.keys()) == {"version", "settings"} and doc.get("version") == _VERSION:
        settings = doc.get("settings") or {}
        removed = ["overviewLayout"] if "overviewLayout" in settings else []
        sections = [k for k in settings if k != "overviewLayout"]
        return {"category": "user_settings", "format": "legacy_or_v1_user_settings", "version": 1, "sections": sections, "excluded_removed": removed}
    if "aliases" in doc or doc.get("kind") == "ap_aliases":
        return {"category": "device_policy", "format": "legacy_ap_aliases", "version": doc.get("version", 1), "sections": ["ap_aliases"]}
    if "pins" in doc or doc.get("kind") in ("ap_pins", "wlc_pins"):
        return {"category": "user_settings", "format": "legacy_pins", "version": doc.get("version", 1), "sections": ["pins"]}
    if "groups" in doc or "group_names" in doc or "links" in doc:
        return {"category": "device_policy", "format": "legacy_wlc_metadata", "version": doc.get("version", 1), "sections": ["wlc_metadata"]}
    raise ValueError("지원하지 않거나 알 수 없는 버전의 백업 파일입니다.")


def migrate_user_settings_backup(raw: bytes) -> dict:
    """Decode v1 user-settings backup, stripping removed overviewLayout keys safely (UI-003~005/011/012)."""
    parsed = decode_backup(raw)
    excluded = []
    if "overviewLayout" in parsed:
        parsed.pop("overviewLayout", None)
        excluded.append({"key": "overviewLayout", "reason": "종합 현황 상세 배치(삭제된 설정)는 자동 제외됩니다."})
    return {"settings": parsed, "excluded": excluded}


def encode_device_policy_bundle(*, collection_policy=None, rf_policy=None, areas=None, wlc_metadata=None, exported_at: int | None = None) -> bytes:
    """Encode UI-012 '장비·운영 정책' bundle strictly excluding passwords, DPAPI blobs, SSH trust, and attestations."""
    sections = {}
    if collection_policy is not None:
        sections["collection_policy"] = dict(collection_policy)
    if rf_policy is not None:
        sections["rf_policy"] = {k: v for k, v in dict(rf_policy).items() if k != "policy_version"}
    if areas is not None:
        sections["areas"] = [
            {
                "physical_ap_id": str(a["physical_ap_id"]),
                "site": str(a.get("site") or "default"),
                "building": str(a.get("building") or ""),
                "floor": str(a.get("floor") or ""),
                "zone": str(a.get("zone") or ""),
                "ap_name": str(a.get("ap_name") or ""),
                "source": str(a.get("source") or "manual"),
            }
            for a in areas
        ]
    if wlc_metadata is not None:
        clean_meta = {}
        for k, v in dict(wlc_metadata).items():
            if str(k).lower() not in _FORBIDDEN_POLICY_KEYS:
                clean_meta[k] = v
        sections["wlc_metadata"] = clean_meta

    forbidden = _contains_forbidden_secret_key(sections)
    if forbidden:
        raise ValueError(f"forbidden secret key in policy export: {forbidden}")
    doc = {
        "kind": V15_POLICY_BUNDLE_KIND,
        "version": V15_POLICY_BUNDLE_VERSION,
        "exported_at": int(exported_at or 0),
        "excluded_note": "SSH 비밀번호·DPAPI·호스트 키(known_hosts)·제어 계정·현장 승인 증빙은 포함되지 않습니다.",
        "sections": sections,
    }
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_POLICY_FILE_BYTES:
        raise ValueError("정책 백업 크기가 허용 한도를 초과합니다.")
    return raw


def decode_device_policy_bundle(raw: bytes) -> dict:
    """Validate and decode a v1.5 '장비·운영 정책' bundle."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_POLICY_FILE_BYTES:
        raise ValueError(_ERROR)

    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_reject_number)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ValueError(_ERROR) from None
    if (type(doc) is not dict or doc.get("kind") != V15_POLICY_BUNDLE_KIND
            or doc.get("version") != V15_POLICY_BUNDLE_VERSION
            or type(doc.get("sections")) is not dict):
        raise ValueError(_ERROR)
    forbidden = _contains_forbidden_secret_key(doc)
    if forbidden:
        raise ValueError(f"비밀정보 필드('{forbidden}')가 포함되어 복원할 수 없습니다.")
    unknown = set(doc["sections"].keys()) - _POLICY_SECTIONS
    if unknown:
        raise ValueError("지원하지 않는 정책 섹션이 포함되어 있습니다.")
    return doc


def preview_device_policy_restore(current: dict, raw: bytes, *, mode: str = "merge", selected_sections: list[str] | None = None) -> dict:
    """Read-only preview of UI-012 '장비·운영 정책' selective restore."""
    if mode not in ("merge", "replace"):
        raise ValueError("mode must be merge or replace")
    doc = decode_device_policy_bundle(raw)
    incoming = doc["sections"]
    chosen = set(selected_sections) if selected_sections is not None else set(incoming.keys())
    unknown_sel = chosen - _POLICY_SECTIONS
    if unknown_sel:
        raise ValueError("invalid selected_sections")

    checklist = []
    counts = {"add": 0, "update": 0, "conflict": 0, "excluded": 0, "unchanged": 0}
    labels = {
        "collection_policy": "수집 관리 정책 (업무시간·휴무일·주기)",
        "rf_policy": "품질 판단 설정 (AP·구역 임계치·최소 유효율)",
        "areas": "AP 구역 배정 목록",
        "wlc_metadata": "WLC 표시 메타데이터 (그룹·지점)",
    }
    for sec in ("collection_policy", "rf_policy", "areas", "wlc_metadata"):
        if sec not in incoming:
            continue
        if sec not in chosen:
            counts["excluded"] += 1
            checklist.append({"section": sec, "label": labels[sec], "selected": False, "action": "excluded"})
            continue
        cur_val = current.get(sec)
        new_val = incoming[sec]
        if cur_val is None or (isinstance(cur_val, (list, dict)) and not cur_val):
            action = "add"
            counts["add"] += 1
        elif cur_val == new_val:
            action = "unchanged"
            counts["unchanged"] += 1
        else:
            action = "update" if mode == "replace" else "conflict"
            counts[action] += 1
        checklist.append({
            "section": sec,
            "label": labels[sec],
            "selected": True,
            "action": action,
            "requires_overwrite_confirm": action in ("update", "conflict"),
        })
    return {
        "ok": True,
        "kind": V15_POLICY_BUNDLE_KIND,
        "version": doc["version"],
        "exported_at": doc.get("exported_at", 0),
        "mode": mode,
        "excluded_note": doc.get("excluded_note", ""),
        "counts": counts,
        "checklist": checklist,
        "sections": {k: incoming[k] for k in incoming if k in chosen},
    }

