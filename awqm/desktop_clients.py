"""Volatile exact-match lookup for a Desktop collection run.

No SQLite backing, no free-form command targets. One private digest index per
WLC poll owner. Only a complete successful response can supersede the index.
"""
from collections import defaultdict
from dataclasses import dataclass, field
import hmac
import re
import secrets
import sys
import time

from .observation_scope import resolve_scope


MAX_CONNECTIONS = 20000
MAX_BYTES = 16 * 1024 * 1024
MAX_RESULTS = 50
_MAC = re.compile(r"(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})", re.I | re.ASCII)


def normalize_mac(value):
    if not isinstance(value, str) or not _MAC.fullmatch(value.strip()):
        raise ValueError("전체 MAC 주소를 확인하세요.")
    return re.sub("[:.-]", "", value.strip()).lower()


@dataclass(slots=True, repr=False)
class AssociationIndex:
    at: int
    period: int
    key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    entries: dict = field(default_factory=dict)
    count: int = 0
    partial: bool = False
    used: int = 0

    def digest(self, mac):
        return hmac.digest(self.key, mac.encode("ascii"), "sha256")

    @classmethod
    def build(cls, rows, at, period, bsses=()):
        index = cls(int(at), int(period))
        bands = {(b["ap_name"], b["ssid"], b["bssid"]): b["band"] for b in bsses}
        overhead = 512
        for row in rows:
            if row["active"] is not True:
                continue
            if index.count >= MAX_CONNECTIONS:
                index.partial = True
                break
            ap, ssid, bssid = row["ap_name"], row["ssid"], row["bssid"]
            if len(ap) > 256 or len(ssid) > 128:
                index.partial = True
                continue
            digest = index.digest(normalize_mac(row["client_mac"]))
            item = (ap, ssid, bssid, bands.get((ap, ssid, bssid)), row["authenticated"])
            # Upper bound including dict/list growth and a separate copy of every string.
            size = overhead + sys.getsizeof(item) + sum(map(sys.getsizeof, item))
            if index.used + size > MAX_BYTES:
                index.partial = True
                break
            index.entries.setdefault(digest, []).append(item)
            index.used += size
            index.count += 1
        return index

    def state(self, now):
        age = now - self.at
        if age < 0 or age > self.period * 2:
            return "expired"
        return "stale" if age > self.period else "observed"


def matches(indexes, slots, mac, now, *, ap="", ssid=""):
    rows, coverage = [], []
    truncated = False
    for controller in sorted(slots):
        index, partial = indexes.get(controller, (None, False))
        state = index.state(now) if index else "unavailable"
        partial = bool(partial or (index and index.partial))
        coverage.append(dict(controller=controller, state=state, partial=partial,
                             observed_at=index.at if index else None))
        if state not in ("observed", "stale"):
            continue
        for name, network, bssid, band, authenticated in index.entries.get(index.digest(mac), ()):
            if (ap and ap.casefold() not in name.casefold()) or (ssid and ssid != network):
                continue
            if len(rows) >= MAX_RESULTS:
                truncated = True
                break
            rows.append(dict(controller=controller, ap_name=name, ssid=network, bssid=bssid, band=band,
                             observed_at=index.at, age_seconds=now-index.at, active=True,
                             authenticated=authenticated, state=state, partial=partial))
    incomplete = truncated or any(c["partial"] or c["state"] != "observed" for c in coverage)
    status = ("ambiguous" if len(rows) > 1 else "stale" if rows and rows[0]["state"] == "stale"
              else "partial" if incomplete and (rows or any(c["state"] in ("observed", "stale") for c in coverage))
              else "observed" if rows else "unavailable" if incomplete or not coverage else "no_match")
    return dict(status=status, coverage=coverage, rows=rows, truncated=truncated,
                masked_mac="**:**:**:**:"+mac[-4:-2]+":"+mac[-2:])


def _published_aps(view, slots):
    owners = defaultdict(set)
    reverse = defaultdict(set)
    with view.lock:
        for row in view.rows:
            if row["controller"] not in slots or row["freshness"] != "observed":
                continue
            key = row["controller"], row["ap_name"]
            physical = view.ap_index.get(row["id"])
            token = view.token("obs-ap\0"+physical) if physical else None
            owners[key].add(token)
            if token:
                reverse[token].add(key)
    return owners, reverse


def dispatch(devices, request, *, owner, authorized):
    if not isinstance(request, dict) or any(not isinstance(v, str) or len(v) > 256 for v in request.values()):
        raise ValueError()
    action = request.get("action")
    scope_keys = {"service_scope", "controller", "cluster_group", "rf_group"}
    fields = set(request) - scope_keys
    lookup = action == "lookup"
    if lookup:
        if fields - {"action", "mac", "ap", "ssid"}:
            raise ValueError()
        mac = normalize_mac(request.get("mac"))
    elif action not in ("status", "request", "cancel") or fields != {"action", "ap_token"}:
        raise ValueError()

    with devices.lock:
        revision = devices.observation_scope_revision
        operations = devices.operations
        def valid():
            return (authorized() and not devices.closed and not devices.handoff_pending and
                    not devices._paused_targets and devices.observation_scope_revision == revision)
        if not valid():
            return {"status": "blocked", "reason": "paused"}
        view = operations.diagnostics.view()
        context = operations.rf_context()
        scope = resolve_scope(view, request, context)
        if scope.problem:
            return {"status": "blocked", "reason": "target_unverified"}
        owners, reverse = _published_aps(view, scope.slots)
        if lookup:
            now = int(time.time())
            indexes = devices.monitor.client_indexes(devices._saved(), scope.slots, now)
            result = matches(indexes, scope.slots, mac, now, ap=request.get("ap", ""), ssid=request.get("ssid", ""))
            for row in result["rows"]:
                tokens = owners[row["controller"], row["ap_name"]]
                if len(tokens) == 1 and None not in tokens:
                    row["ap_token"] = next(iter(tokens))
            return result
        token = request["ap_token"]
        if len(reverse[token]) != 1 or len(owners[next(iter(reverse[token]))]) != 1:
            return {"status": "blocked", "reason": "target_changed"}
        if devices.core_only:
            return {"status": "blocked", "reason": "core_only"}
        return operations.diagnostics.client_table(action, token, owner=owner, valid=valid)
