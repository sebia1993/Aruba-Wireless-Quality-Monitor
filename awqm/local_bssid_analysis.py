"""Compare an operator's AP scan with the incident radio within one desktop request."""
import re

from .external_bssid import rank_external_candidates
from .monitor_ap_list import MAX_TEXT, monitor_ap_list

# Includes the parser's maximum CLI capture, JSON escaping and optional local inventory.
MAX_BODY = 1_200_000
_MAC = re.compile(r"(?i)(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")


class LocalBssidInputError(ValueError):
    """Contains only fixed, operator-facing messages for this local form."""


def local_bssid_analysis(data, inventory_cache):
    fields = {"ap_name", "band", "channel", "width", "secondary", "capture", "managed"}
    if not isinstance(data, dict) or set(data) != fields:
        raise LocalBssidInputError("대상 Radio와 전체 명령 결과를 확인하세요.")
    if (not isinstance(data["capture"], str) or len(data["capture"]) > MAX_TEXT
            or not isinstance(data["managed"], str) or len(data["managed"]) > 100_000):
        raise LocalBssidInputError("명령 결과 또는 관리 BSSID 목록의 크기를 확인하세요.")
    managed = re.split(r"[\s,]+", data["managed"].strip()) if data["managed"].strip() else []
    if len(managed) > 4096 or not all(_MAC.fullmatch(item) for item in managed):
        raise LocalBssidInputError("관리 BSSID는 콜론으로 구분한 MAC 주소를 한 줄에 하나씩 입력하세요.")
    if (data["band"] not in ("2.4GHz", "5GHz", "6GHz") or type(data["channel"]) is not int
            or not 1 <= data["channel"] <= 233
            or (data["width"] is not None and (type(data["width"]) is not int
                or data["width"] not in (20, 40, 80, 160)))
            or data["secondary"] not in (None, "+", "-")
            or (data["secondary"] is not None and data["width"] != 40)):
        raise LocalBssidInputError("대역, 주 채널과 채널 폭을 확인하세요.")
    parsed = monitor_ap_list(data["capture"], data["ap_name"])
    supplied = {item.lower() for item in managed}
    cache = inventory_cache() or {}
    # Only BSS table entries from successful, current WLCs can exclude a candidate.
    # The association fallback is not a managed infrastructure inventory.
    known_slots = {slot for slot, info in cache.get("slots", {}).items()
                   if info.get("running") and not info.get("stale") and any(
                       src.get("command") == "show ap bss-table" and src.get("status") == "parsed"
                       and not src.get("stale") for src in info.get("sources", ()))}
    cached = {entry["bssid"].lower() for entry in cache.get("bss_rows", ())
              if entry.get("controller") in known_slots and entry.get("bss_at")
              and isinstance(entry.get("bssid"), str) and _MAC.fullmatch(entry["bssid"])}
    result = rank_external_candidates(
        parsed["rows"], band=data["band"], channel=data["channel"], width=data["width"],
        secondary=data["secondary"], managed_bssids=cached | supplied)
    if not result["target_valid"]:
        raise LocalBssidInputError("대상 대역의 운용 채널과 채널 폭을 확인하세요.")
    for candidate in result["candidates"]:
        # CLI counters can exceed JavaScript's exact integer range.
        ticks = candidate["idle_ticks"]
        candidate["idle_ticks"] = None if ticks is None else str(ticks)
    return {**result, "cached_bssids": len(cached), "inventory_wlcs": len(known_slots),
            "supplied_bssids": len(supplied)}
