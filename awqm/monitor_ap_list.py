"""D06 offline monitored AP observations for the documented AOS 8.9+ layout."""
import re
from .aos8 import cleaned, norm, mac, ParseError

COMMAND = "show ap monitor ap-list"
HEADER = ("bssid essid band/chan/ch-width/ht-type 6ghz capable ap-type dos "
          "dt/mt ut/it encr nstas avg-snr curr-snr avg-rssi curr-rssi wmacs "
          "ibss cl-delay bss-color partial bss color bss color disabled")
MAX_ROWS = 4096
MAX_TEXT = 512_000


def _uint(value):
    if not re.fullmatch(r"[0-9]{1,20}", value) or int(value) > 2**64-1:
        raise ParseError("invalid monitor counter")
    return int(value)


def monitor_ap_list(text, expected_ap):
    if not isinstance(expected_ap, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", expected_ap):
        raise ParseError("invalid monitor target")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise ParseError("invalid monitor output size")
    raw = cleaned(text)
    if re.search(r"[^\x20-\x7e\t\n]", raw):
        raise ParseError("unsupported monitor characters")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    echo = COMMAND + " ap-name " + expected_ap
    if not lines or not (lines[0] in (echo, "#" + echo) or re.fullmatch(
            r"\([A-Za-z0-9_.-]{1,80}\)\s+#\s*" + re.escape(echo), lines[0])):
        raise ParseError("monitor target echo missing or mismatched")
    if (len(lines) < 6 or norm(lines[1]) != "monitored ap table"
            or not re.fullmatch(r"-{5,}", lines[2]) or norm(lines[3]) != HEADER
            or not re.fullmatch(r"-+(?:\s+-+){19}", lines[4])):
        raise ParseError("unsupported monitor table layout")
    footer = next((i for i in range(5, len(lines)) if lines[i].startswith("Start:")), None)
    if footer is None or footer - 5 > MAX_ROWS:
        raise ParseError("missing or oversized monitor table")
    m = re.fullmatch(r"Start:\s*([0-9]{1,5})\s+Length:\s*([0-9]{1,5})\s+"
                     r"Total:\s*([0-9]{1,5})\s+Current max monitor size:\s*([0-9]{1,5})"
                     r"(?:\s+(\(\*\): Non-transmitted BSSID))?", " ".join(lines[footer:]))
    if not m:
        raise ParseError("invalid monitor footer")
    start, length, total, capacity = map(int, m.groups()[:4])
    if start != 0 or length != total or total != footer - 5 or not 0 < capacity or total > capacity:
        raise ParseError("partial or inconsistent monitor table")
    rows, seen = [], set()
    for line in lines[5:footer]:
        fields = line.split()
        # Restrict to unambiguous single-token or blank ESSID. The fixed suffix
        # has 18 columns. Do not guess wrapped or multi-token names.
        if len(fields) not in (19, 20):
            raise ParseError("invalid monitor row width")
        bssid_raw = fields[0]
        flagged = bssid_raw.endswith("(*)")
        bssid = mac(bssid_raw[:-3] if flagged else bssid_raw)
        if bssid in seen or (flagged and not m[5]):
            raise ParseError("duplicate monitor BSSID or missing legend")
        seen.add(bssid)
        essid = fields[1] if len(fields) == 20 else None
        (radio, capable, ap_type, dos, dtmt, utit, encryption, nstas,
         avg_snr, curr_snr, avg_rssi, curr_rssi, wmacs, ibss,
         delay, color, partial, disabled) = fields[-18:]
        channel = re.fullmatch(r"(2\.4GHz|5GHz|6GHz)/([0-9]{1,3})([+\-ES]?)/"
                               r"(20|40|80|160|320)MHz/([A-Za-z0-9-]{1,12})", radio)
        if (not channel or not 1 <= int(channel[2]) <= 233
                or capable not in ("yes", "no") or dos not in ("enable", "disable")
                or ibss not in ("yes", "no")
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", ap_type)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", encryption)):
            raise ParseError("unsupported monitor radio fields")
        for pair in (dtmt, utit):
            if not re.fullmatch(r"[0-9]{1,20}/[0-9]{1,20}", pair):
                raise ParseError("invalid monitor tick pair")
            for item in pair.split("/"):
                _uint(item)
        if (color, partial, disabled) == ("---", "---", "---"):
            color_value = None
        elif partial in ("true", "false") and disabled in ("true", "false") and 1 <= _uint(color) <= 63:
            color_value = int(color)
        else:
            raise ParseError("unsupported monitor color fields")
        rows.append(dict(bssid=bssid, non_transmitted_reported=flagged, essid=essid,
                         radio_raw=radio, band=channel[1], channel=int(channel[2]),
                         six_ghz_capable_raw=capable, ap_type_raw=ap_type, dos_raw=dos,
                         dt_mt_raw=dtmt, ut_it_raw=utit, encryption_raw=encryption,
                         stations_raw=_uint(nstas), avg_snr_raw=_uint(avg_snr),
                         curr_snr_raw=_uint(curr_snr), avg_rssi_raw=_uint(avg_rssi),
                         curr_rssi_raw=_uint(curr_rssi), wireless_macs_raw=_uint(wmacs),
                         ibss_raw=ibss, classification_delay_raw=_uint(delay),
                         bss_color_raw=color_value, partial_color_raw=partial,
                         color_disabled_raw=disabled))
    return dict(command_id="D06", parser_contract="aos8-monitor-ap-list-v1",
                row_count=len(rows), reported_count_matched=True, target_echo_matched=True,
                field_validated=False, observer_identity_verified=False,
                source_wlc_verified=False, sample_time_verified=False,
                rf_coverage_verified=False, interference_cause_verified=False,
                service_impact_verified=False, rows=rows)
