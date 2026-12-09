"""D09 protected conditional client trail observations (redacted counts only)."""
from dataclasses import dataclass
import json
import re

from .ap_detail_target import current_ap_binding
from .automatic_targets import current_controller, fresh, local_aps, window
from .client_trail import COMMAND
from .service_config import safe_path

CONTRACT = "aos8-client-trail-observation-v1"
CHECKS = frozenset(("documented_client_trail_layout", "client_mac_target_scope",
                    "read_only_permission", "selected_client_investigation"))
INTERVAL = 180
MAX_TARGETS = 5
MAX_SIZE = 32768
MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", re.ASCII)


@dataclass(frozen=True)
class ClientTrailApproval:
    controller: str
    radio_tag: str
    approved_at: int
    valid_until: int
    targets: tuple | None  # None is internal automatic selection only.

    def permits(self, tag, now):
        return (tag == self.radio_tag and type(now) is int
                and self.approved_at <= now < self.valid_until)


def load_client_trail_approvals(cfg, radios, now=None):
    path = safe_path(cfg.root, "config/client-trail-validation.json")
    if not path.exists():
        return {}
    if path.stat().st_size > MAX_SIZE:
        raise ValueError("client trail approval file too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("version") != 1 or type(doc.get("enabled")) is not bool:
        raise ValueError("invalid client trail approval document")
    if not doc["enabled"]:
        return {}
    if (set(doc) != {"version", "enabled", "site", "contract", "controllers"}
            or doc["site"] != cfg.site or doc["contract"] != CONTRACT
            or not isinstance(doc["controllers"], list) or not doc["controllers"]):
        raise ValueError("invalid client trail approval scope")
    approvals = {}
    for row in doc["controllers"]:
        if (not isinstance(row, dict)
                or set(row) != {"controller", "radio_tag", "approved_at", "valid_until",
                                "reviewed_by", "checks", "targets"}):
            raise ValueError("invalid client trail approval entry")
        cid = row["controller"]
        radio = radios.get(cid)
        if radio is None or cid in approvals:
            raise ValueError("client trail approval requires matching radio approval")
        approved_at, valid_until = row["approved_at"], row["valid_until"]
        if (row["radio_tag"] != radio.tag
                or not isinstance(row["reviewed_by"], str) or not row["reviewed_by"].strip()
                or type(approved_at) is not int or type(valid_until) is not int
                or not radio.approved_at <= approved_at < valid_until <= radio.valid_until
                or (now is not None and now >= valid_until)):
            raise ValueError("invalid client trail approval window")
        checks = row["checks"]
        if (not isinstance(checks, dict) or set(checks) != CHECKS
                or any(v is not True for v in checks.values())):
            raise ValueError("incomplete client trail approval checks")
        raw_targets = row["targets"]
        if (not isinstance(raw_targets, list) or not 1 <= len(raw_targets) <= MAX_TARGETS
                or any(not isinstance(m, str) or not MAC_RE.fullmatch(m) for m in raw_targets)):
            raise ValueError("invalid client trail target MACs")
        normed = tuple(sorted({m.lower() for m in raw_targets}))
        if len(normed) != len(raw_targets):
            raise ValueError("duplicate client trail target MAC")
        approvals[cid] = ClientTrailApproval(cid, radio.tag, approved_at, valid_until, normed)
    return approvals


class ClientTrailObservations:
    """Bounded conditional D09 collection; never exposes client MAC, BSSID, ESSID, AP or timestamps."""
    command = COMMAND
    interval = INTERVAL

    def __init__(self, approval):
        self.approval = approval
        self._selected = ()
        self._cursor = None
        self.next_round = float("-inf")
        self.next_due = {}
        self.records = {}

    @property
    def targets(self):
        return self._selected if self.approval.targets is None else self.approval.targets

    def clear(self):
        self.records.clear()
        if self.approval.targets is None:
            self._selected = ()
            self._cursor = None
            self.next_due.clear()

    def _claims(self, worker, key, now):
        association = fresh(worker, "show ap association", now, 150)
        if (not association or not current_controller(worker, key, now)
                or self.approval.controller != worker.controller
                or association.observed_at < self.approval.approved_at):
            return {}
        owners = local_aps(worker, now)
        claims = {}
        for row in association.data:
            mac = row.get("client_mac")
            if row.get("active") is True and isinstance(mac, str) and MAC_RE.fullmatch(mac):
                mac = mac.lower()
                claims[mac] = row if mac not in claims else None
        return {mac: row for mac, row in claims.items() if row and row["ap_name"] in owners}

    def context(self, worker, target, key, now):
        if (worker.schedule.mode != "standard" or not worker.live_detail
                or worker.session is None or worker.field_approval is None
                or target not in self.targets or COMMAND in worker.detail_disabled
                or not key or not self.approval.permits(worker.field_approval.tag, now)):
            return None
        base = (worker.generation, key, worker.field_approval.tag)
        if self.approval.targets is not None:
            if worker.field_approval.tag.startswith("auto:") and not current_controller(worker, key, now):
                return None
            return base
        row = self._claims(worker, key, now).get(target)
        if row:
            binding = current_ap_binding(worker, row["ap_name"], now)
            if binding:
                return (*base, binding, row["bssid"], row["ssid"])
        return None

    def select(self, worker, key, wall, now):
        if self.approval.targets is None:
            if now < self.next_round or COMMAND in worker.detail_disabled:
                return None
            claims = self._claims(worker, key, wall)
            self._selected = tuple(window(claims, self._cursor, MAX_TARGETS))
            for mapping in (self.next_due, self.records):
                for mac in tuple(mapping):
                    if mac not in self.targets:
                        mapping.pop(mac, None)
        candidates = sorted(self.targets, key=lambda t: self.next_due.get(t, float("-inf")))
        for target in candidates:
            if now < self.next_due.get(target, float("-inf")):
                continue
            ctx = self.context(worker, target, key, wall)
            if ctx is not None:
                return target, ctx
        if self.approval.targets is None and len(claims) > len(self.targets):
            self._cursor = self.targets[-1]
        return None

    def begin(self, target, now):
        if self.approval.targets is None:
            self._cursor = target
        self.next_due[target] = now + self.interval
        self.next_round = now + self.interval

    def record(self, target, ctx, received, result):
        self.records[target] = (ctx, received, {
            "row_count": result["row_count"],
            "deauth_count": result["deauth_count"],
            "alert_count": result["alert_count"],
            "mobility_count": result["mobility_count"],
            "target_row_matched": result["target_row_matched"],
        })

    def project(self, worker, key, now):
        observed = 0
        deauth = 0
        alerts = 0
        mobility = 0
        latest_at = None
        for target in self.targets:
            rec = self.records.get(target)
            if not rec:
                continue
            if (COMMAND in worker.detail_disabled or self.context(worker, target, key, now) != rec[0]
                    or not 0 <= now - rec[1] <= self.interval):
                self.records.pop(target, None)
                continue
            observed += 1
            deauth += rec[2]["deauth_count"]
            alerts += rec[2]["alert_count"]
            mobility += rec[2]["mobility_count"]
            latest_at = rec[1] if latest_at is None else max(latest_at, rec[1])
        return {
            "configured": True,
            "selected_count": len(self.targets),
            "observed_targets": observed,
            "latest_received_at": latest_at,
            "total_deauth_events": deauth,
            "total_alert_events": alerts,
            "total_mobility_events": mobility,
            "field_validated": False,
            "client_state_verified": False,
            "sample_time_verified": False,
            "service_impact_verified": False,
        }
