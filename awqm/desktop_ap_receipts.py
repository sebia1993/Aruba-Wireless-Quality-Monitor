"""Join bounded desktop observations without retaining CLI text or station identities."""
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
import re
import secrets
from threading import Lock

from .ap_detail_adapter import Bindings, ClientBinding, _token, projection
from .ap_detail_cycle import Packet
from .ap_detail_evidence import MAX_ITEMS
from .ap_detail_receipts import ReadScope
from .collector import AP as SAFE_AP_NAME
from .station_validation import AssociationStamp, age_seconds, continuous


_IDENTITY_SKEW = 10
_MAX_SCOPES = 32
_MAX_CLIENTS = 1000
_RADIO_ID = re.compile(r"[a-f0-9]{32}")


@dataclass(frozen=True)
class ClientSnapshot:
    """Transient D01 rows parsed once with the real SSH paging and boundary evidence."""
    scope: ReadScope
    received_at: int
    sequence: int
    rows: tuple = field(repr=False)


def _census(name, associations, bsses, radios, radio_ids):
    """Build the full expected set from U01 before looking at any D01 row."""
    if any(len(rows) > MAX_ITEMS for rows in (associations, bsses, radios, radio_ids)):
        return None
    service = [r for r in radios if r["name"] == name and r["service"]]
    ips = {r["ip"] for r in service}
    if len(ips) != 1 or not all(ips):
        return None
    ip, = ips
    channels = Counter((r["band"], r["channel"]) for r in service)
    ids = Counter(radio_ids.values())
    bss_counts = Counter(b["bssid"] for b in bsses)
    scoped = {b["bssid"]: b for b in bsses if b["ap_name"] == name and b["service"]}
    if not scoped or any(b["ip"] != ip or bss_counts[b["bssid"]] != 1 for b in scoped.values()):
        return None
    active = [a for a in associations if a["active"]]
    counts = Counter(a["client_mac"] for a in active)
    expected = {}
    for a in active:
        if a["ap_name"] != name:
            if a["bssid"] in scoped:
                return None
            continue
        b = scoped.get(a["bssid"])
        if not b or counts[a["client_mac"]] != 1 or not a["ssid"] or b["ssid"] != a["ssid"]:
            return None
        channel = b["band"], b["channel"]
        radio = radio_ids.get(channel)
        if (channel[1] is None or channels[channel] != 1 or not isinstance(radio, str)
                or not _RADIO_ID.fullmatch(radio) or ids[radio] != 1):
            return None
        expected[a["client_mac"], a["bssid"]] = a, radio
        if len(expected) > _MAX_CLIENTS:
            return None
    return expected


class DesktopReceipts:
    """Keep only the last successful association evidence per physical AP."""

    def __init__(self, key: bytes):
        if type(key) is not bytes or len(key) < 32:
            raise ValueError("a process-scoped key of at least 32 bytes is required")
        self._key = key
        self._lock = Lock()
        self._last = OrderedDict()

    def packet(self, scope: ReadScope, received: ClientSnapshot, *, associations: list, bsses: list,
               radios: list, identity_at: int, direction: str | None,
               radio_ids: dict[tuple[str, int], str]) -> Packet:
        if (not all((scope.controller, scope.connection_generation, scope.binding))
                or not SAFE_AP_NAME.fullmatch(scope.name) or type(received) is not ClientSnapshot
                or received.scope != scope or type(received.sequence) is not int or received.sequence < 1
                or type(received.received_at) is not int or received.received_at < 0
                or len(received.rows) > _MAX_CLIENTS):
            raise ValueError("AP detail receipt scope changed")
        at = received.received_at
        unavailable = Packet(at, (), None, (), False, frozenset(), (0, 0), clients_complete=False)
        source = _token(self._key, "desktop", scope.ap.group, scope.ap.physical_id, scope.name,
                        scope.controller, scope.connection_generation, scope.binding)
        with self._lock:
            # An incomplete or out-of-order receipt breaks continuity. Keep the
            # high-water mark so another replay cannot re-open an old interval.
            last = self._last.get(scope.ap)
            previous = {}
            if last and last[0] == source:
                _, sequence, timestamp, previous = last
                if received.sequence <= sequence or at <= timestamp:
                    self._last[scope.ap] = source, sequence, timestamp, {}
                    return unavailable
            self._last[scope.ap] = source, received.sequence, at, {}
            self._last.move_to_end(scope.ap)
            if len(self._last) > _MAX_SCOPES:
                self._last.popitem(last=False)
            if type(identity_at) is not int or not 0 <= at - identity_at <= _IDENTITY_SKEW:
                return unavailable
            expected = _census(scope.name, associations, bsses, radios, radio_ids)
            if expected is None:
                return unavailable
            rows = received.rows
            keys = {(r["client_mac"], r["bssid"]) for r in rows}
            if (len(keys) != len(rows) or keys != expected.keys()
                    or any(r["ssid"] != expected[r["client_mac"], r["bssid"]][0]["ssid"] for r in rows)):
                return unavailable
            current, stations = {}, {}
            for pair, (a, radio) in expected.items():
                device = _token(self._key, "desktop-station", *pair)
                epoch = secrets.token_hex(16)
                age = age_seconds(a.get("association_time"))
                aid, count = a.get("aid"), a.get("num_assoc")
                if age is not None and type(aid) is type(count) is int and min(aid, count) > 0:
                    stamp = AssociationStamp(source, device, _token(self._key, "ssid", a["ssid"]),
                                             aid, count, age, identity_at)
                    old = previous.get(device)
                    if old and old[0].at < identity_at and continuous(old[0], stamp):
                        epoch = old[1]
                    current[device] = stamp, epoch
                stations[pair] = ClientBinding(radio, epoch, ssid=a["ssid"])
            binding = Bindings(scope.ap, scope.controller, source, at, identity_at, stations,
                               direction, _IDENTITY_SKEW)
            samples, valid = projection(rows, binding, self._key)
            if not valid:
                return unavailable
            self._last[scope.ap] = source, received.sequence, at, current
            return Packet(at, samples, None, (), False, frozenset(), (0, 0))
