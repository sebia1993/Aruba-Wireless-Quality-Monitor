"""Strict portable settings boundary; does not access storage or authorize changes."""

import json
import re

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
    "obs-ap": "+ap -wlc bands utilization interference clients +status -radios -metrics -approval -model -time",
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
        result[table] = _layout(spec, {"version", "order", "hidden"}, ids, hideable, column=True)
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
            options["sort"].add("recent_change")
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
