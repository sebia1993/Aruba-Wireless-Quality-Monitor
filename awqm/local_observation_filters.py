"""Exact filters for the local, in-memory observation tables."""
from collections.abc import Mapping


BSS_TABLE = "SSID / BSSID"


class ObservationIntegrityError(RuntimeError):
    """Cached rows and filter identities cannot be paired safely."""


def all_filters():
    return {"band": "all", "ssid": {"kind": "all"}}


def filter_capabilities(table):
    return {"band": table in ("Radio", BSS_TABLE), "ssid": table == BSS_TABLE}


def validate_observation_filters(value, table):
    if not isinstance(value, dict) or value.keys() != {"band", "ssid"}:
        raise ValueError("대역과 SSID 필터를 확인하세요.")
    band, ssid = value["band"], value["ssid"]
    if band not in ("all", "2.4GHz", "5GHz") or not isinstance(ssid, dict):
        raise ValueError("대역과 SSID 필터를 확인하세요.")
    if ssid != {"kind": "all"} and not (
        ssid.keys() == {"kind", "value"} and ssid["kind"] == "exact" and isinstance(ssid["value"], str)
    ):
        raise ValueError("SSID 선택값을 확인하세요.")
    capabilities = filter_capabilities(table)
    if (band != "all" and not capabilities["band"]) or (ssid["kind"] != "all" and not capabilities["ssid"]):
        raise ValueError("이 표에는 선택한 필터를 적용할 수 없습니다.")
    return {"band": band, "ssid": dict(ssid)}


def row_items(slot, state, rows, table):
    if not filter_capabilities(table)["band"]:
        return [(slot, row, None) for row in rows]
    sidecar = state.get("row_filter_keys", {})
    keys = sidecar.get(table, ()) if isinstance(sidecar, Mapping) else None
    if not isinstance(keys, (tuple, list)) or len(keys) != len(rows) or any(
        not isinstance(key, Mapping) or key.keys() != {"band", "ssid"}
        or any(value is not None and not isinstance(value, str) for value in key.values())
        for key in keys
    ):
        raise ObservationIntegrityError("행별 관측 정보가 일치하지 않아 정확한 필터를 적용할 수 없습니다.")
    return [(slot, row, key) for row, key in zip(rows, keys, strict=True)]


def select_observation_rows(items, filters, table):
    base_total = len(items)
    band, ssid = filters["band"], filters["ssid"]
    if band != "all":
        items = [item for item in items if item[2]["band"] == band]
    options = []
    if table == BSS_TABLE:
        names = {key["ssid"] for _, _, key in items if key["ssid"] is not None}
        options = [{"kind": "exact", "value": name} for name in sorted(names)]
        if ssid["kind"] == "exact":
            items = [item for item in items if item[2]["ssid"] == ssid["value"]]
    return {"items": items, "ssid_options": options, "base_total": base_total, "total": len(items)}
