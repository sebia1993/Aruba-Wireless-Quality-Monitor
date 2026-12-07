"""Compare BSSIDs heard by one AOS 8 AP with one serving radio at that observation."""
import re

from .aos8 import ParseError, band as parse_band, mac
from .rf_neighbors import ChannelBlock, center_mhz, overlap


CANDIDATE_LIMIT = 25
EXTERNAL_TYPES = {"interfering", "neighbor", "rogue", "suspected-rogue"}
MANAGED_TYPES = {"valid", "valid-sta", "managed", "managed-ap"}
WIDTH_BY_MARK = {"+": 40, "-": 40, "E": 80, "S": 160}


def _band(value):
    token = str(value).strip().lower().replace(" ", "")
    aliases = {"2g": "2.4", "2.4g": "2.4", "2g4": "2.4", "g": "2.4",
               "5g": "5", "a": "5", "6g": "6"}
    try:
        return parse_band(aliases.get(token, token))
    except ParseError:
        return None


def _bssid(value):
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    if re.fullmatch(r"[0-9a-f]{4}(\.[0-9a-f]{4}){2}|[0-9a-f]{12}", token):
        token = ":".join(re.findall("..", token.replace(".", "")))
    try:
        return mac(token.replace("-", ":"))
    except ParseError:
        return None


def _channel(value):
    match = re.fullmatch(r"(\d{1,3})([+\-ES]?)\*?", str(value).strip(), re.ASCII)
    return (int(match[1]), match[2]) if match else (None, "")


def _width(value):
    match = re.fullmatch(r"(20|40|80|160|320)(?:\s*MHz)?", str(value).strip(), re.I)
    return int(match[1]) if match else None


def _possible_width(band, channel, width):
    if width is None:
        return True
    if band == "2.4GHz":
        return width == 20 or (width == 40 and channel != 14)
    if band == "5GHz":
        return width in (20, 40, 80, 160)
    return band == "6GHz" and (channel != 2 or width == 20)


def _block(band, channel, width, mark, secondary=None):
    """A nominal block, only when channelization is unambiguous on the supported grid."""
    if center_mhz(band, channel) is None or width not in (20, 40, 80, 160):
        return None
    if mark and WIDTH_BY_MARK[mark] != width:
        return None
    adjacent = None
    if width == 40:
        extension = {"+": channel + 4, "-": channel - 4}
        adjacent = extension.get(mark)
        if secondary is not None:
            provided = extension.get(str(secondary), _channel(secondary)[0])
            if provided is None or abs(provided - channel) != 4 or adjacent not in (None, provided):
                return None
            adjacent = provided
    elif secondary is not None:
        return None
    if width == 20:
        channels = (channel,)
    elif band == "2.4GHz":
        if width != 40 or channel == 14 or adjacent in (None, 14):
            return None
        channels = (channel, adjacent)
    else:
        # First primary in each contiguous 20 MHz grid. 6 GHz channel 2 is a
        # special 20 MHz channel that does not belong to the channel-1 grid.
        if band == "6GHz":
            if channel == 2:
                return None
            origin = 1
        elif channel >= 149:
            origin = 149
        else:
            origin = 100 if channel >= 100 else 36
        span = (width // 20) * 4
        start = channel - ((channel - origin) % span)
        channels = tuple(range(start, start + span, 4))
        if adjacent is not None and adjacent not in channels:
            return None
    block = ChannelBlock(band, channel, channels, verified=True)
    return block if block.span() is not None else None


def _relation(band, channel, block, other_channel, other_block):
    if channel == other_channel:
        amount = overlap(block, other_block)["overlap_mhz"] if block and other_block else None
        return "same_primary", amount
    # Even without the full width, each valid primary occupies a known 20 MHz
    # segment. A common segment proves overlap, but not its exact full extent.
    minimum = block or ChannelBlock(band, channel, (channel,), verified=True)
    other_minimum = other_block or ChannelBlock(band, other_channel, (other_channel,), verified=True)
    amount = overlap(minimum, other_minimum)["overlap_mhz"]
    if amount:
        return "overlapping", amount if block and other_block else None
    return ("disjoint" if block and other_block else "unknown_geometry"), None


def _signal(value):
    return value if type(value) is int and 0 < value <= 100 else None


def rank_external_candidates(rows, *, band, channel, width=None, managed_bssids=(), secondary=None):
    """Rank a single, complete monitor_ap_list()['rows'] observation for one radio.

    No SSID/name-based ownership inference. 'External' means controller classification
    plus absence from the caller's supplied managed BSSID set. An idle tick of zero
    means heard in that device tick; no elapsed seconds or per-BSSID airtime is inferred.
    summary counts skipped rows once, and separates eligible rows with uncertain age.
    candidate_count includes eligible rows beyond the returned limit.
    """
    band = _band(band)
    channel, mark = _channel(channel)
    width_mhz = _width(width) if width is not None else WIDTH_BY_MARK.get(mark)
    block = _block(band, channel, width_mhz, mark, secondary)
    # An unspecified width or unspecified 2.4 GHz HT40 sideband can still
    # establish primary-channel overlap. Impossible supplied values cannot.
    ambiguous_width = width is None and not mark and secondary is None
    ambiguous_extension = band == "2.4GHz" and width_mhz == 40 and not mark and secondary is None
    target_valid = (center_mhz(band, channel) is not None and _possible_width(band, channel, width_mhz)
                    and (not mark or WIDTH_BY_MARK[mark] == width_mhz)
                    and (block is not None or ambiguous_width or ambiguous_extension
                         or (width_mhz == 320 and not mark and secondary is None)))
    managed = {_bssid(value) for value in managed_bssids}
    summary = dict.fromkeys(("rows", "managed", "unknown_class", "non_transmitted",
                             "off_band", "disjoint", "unknown_geometry", "no_current_snr",
                             "invalid", "current_tick", "last_seen_uncertain"), 0)
    candidates = []
    for row in rows:
        summary["rows"] += 1
        bssid = _bssid(row.get("bssid"))
        ap_type = str(row.get("ap_type_raw", "")).lower().replace("_", "-")
        if not bssid:
            summary["invalid"] += 1
            continue
        if bssid in managed or ap_type in MANAGED_TYPES:
            summary["managed"] += 1
            continue
        if row.get("non_transmitted_reported") is True:
            summary["non_transmitted"] += 1
            continue
        if ap_type not in EXTERNAL_TYPES:
            summary["unknown_class"] += 1
            continue
        parts = str(row.get("radio_raw", "")).split("/")
        other_band = _band(row.get("band"))
        if len(parts) != 4 or not other_band or _band(parts[0]) != other_band:
            summary["invalid"] += 1
            continue
        other_channel, other_mark = _channel(parts[1])
        other_width = _width(parts[2])
        if (other_channel != row.get("channel") or center_mhz(other_band, other_channel) is None
                or other_width is None or not _possible_width(other_band, other_channel, other_width)
                or (other_mark and WIDTH_BY_MARK[other_mark] != other_width)):
            summary["invalid"] += 1
            continue
        if not target_valid:
            summary["unknown_geometry"] += 1
            continue
        if other_band != band:
            summary["off_band"] += 1
            continue
        other_block = _block(band, other_channel, other_width, other_mark)
        if other_block is None and other_width != 320:
            # The AOS 8 D06 example reports 6GHz/37+/40MHz. Its primary is
            # valid, while its sign disagrees with the 33/37 channel pair.
            # Trust only the primary if both suggested primaries exist and the
            # standard pair exists. Never invent the extension in this case.
            unclear_extension = other_width == 40 and (
                (band == "2.4GHz" and not other_mark) or
                (band in ("5GHz", "6GHz") and other_mark in ("+", "-")
                 and center_mhz(band, other_channel + (4 if other_mark == "+" else -4)) is not None
                 and _block(band, other_channel, 40, "") is not None))
            if not unclear_extension:
                summary["invalid"] += 1
                continue
        relationship, amount = _relation(band, channel, block, other_channel, other_block)
        if relationship in ("unknown_geometry", "disjoint"):
            summary[relationship] += 1
            continue
        current_snr = _signal(row.get("curr_snr_raw"))
        if current_snr is None:
            summary["no_current_snr"] += 1
            continue
        ticks = re.fullmatch(r"[0-9]{1,20}/([0-9]{1,20})", str(row.get("ut_it_raw", "")))
        idle = int(ticks[1]) if ticks else None
        freshness = "current_tick" if idle == 0 else "last_seen_uncertain"
        summary[freshness] += 1
        candidates.append(dict(bssid=bssid, essid=row.get("essid"), ap_type=ap_type,
                               band=band, channel=other_channel, width_mhz=other_width,
                               relationship=relationship, overlap_mhz=amount, curr_snr=current_snr,
                               avg_snr=_signal(row.get("avg_snr_raw")), idle_ticks=idle,
                               freshness=freshness))
    candidates.sort(key=lambda item: (
        item["freshness"] != "current_tick", item["relationship"] != "same_primary",
        -item["curr_snr"], item["bssid"]))
    return dict(band=band, channel=channel, width_mhz=width_mhz, target_valid=target_valid,
                candidates=candidates[:CANDIDATE_LIMIT], candidate_count=len(candidates),
                limit=CANDIDATE_LIMIT, summary=summary, interference_cause_verified=False)
