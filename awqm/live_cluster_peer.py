"""C08/C09/C11 protected conditional cluster peer observations (redacted summaries)."""
from copy import deepcopy
from dataclasses import dataclass
import json

from .automatic_targets import current_controller
from .cluster_history import COMMAND as HISTORY
from .cluster_peer_observations import HEARTBEAT, VLAN_PROBE
from .service_config import safe_path

CONTRACT = "aos8-cluster-peer-observation-v1"
CHECKS = frozenset(("documented_cluster_layout", "controller_identity_and_host_key",
                    "read_only_permission", "selected_cluster_investigation"))
COMMAND_IDS = {"C08": HISTORY, "C09": HEARTBEAT, "C11": VLAN_PROBE}
TARGET_TOKEN = "cluster_approved"
INTERVAL = 180
MAX_SIZE = 32768
DEAD_FIELDS = ("HMPD", "LMRPD", "IDPD", "CPDPD", "CDPD")
VLAN_FAIL_FIELDS = ("REQ-FAIL", "ACK-FAIL", "VLAN_FAIL")


@dataclass(frozen=True)
class ClusterPeerApproval:
    controller: str
    radio_tag: str
    approved_at: int
    valid_until: int
    commands: tuple
    automatic: bool = False

    def permits(self, tag, observed_at, now):
        return (tag == self.radio_tag and type(observed_at) is int and type(now) is int
                and self.approved_at <= observed_at <= now < self.valid_until)


def load_cluster_peer_approvals(cfg, radios, now=None):
    path = safe_path(cfg.root, "config/cluster-peer-validation.json")
    if not path.exists():
        return {}
    if path.stat().st_size > MAX_SIZE:
        raise ValueError("cluster peer approval file too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("version") != 1 or type(doc.get("enabled")) is not bool:
        raise ValueError("invalid cluster peer approval document")
    if not doc["enabled"]:
        return {}
    if (set(doc) != {"version", "enabled", "site", "contract", "controllers"}
            or doc["site"] != cfg.site or doc["contract"] != CONTRACT
            or not isinstance(doc["controllers"], list) or not doc["controllers"]):
        raise ValueError("invalid cluster peer approval scope")
    approvals = {}
    for row in doc["controllers"]:
        if (not isinstance(row, dict)
                or set(row) != {"controller", "radio_tag", "approved_at", "valid_until",
                                "reviewed_by", "checks", "commands"}):
            raise ValueError("invalid cluster peer approval entry")
        cid = row["controller"]
        radio = radios.get(cid)
        if radio is None or cid in approvals:
            raise ValueError("cluster peer approval requires matching radio approval")
        approved_at, valid_until = row["approved_at"], row["valid_until"]
        if (row["radio_tag"] != radio.tag
                or not isinstance(row["reviewed_by"], str) or not row["reviewed_by"].strip()
                or type(approved_at) is not int or type(valid_until) is not int
                or not radio.approved_at <= approved_at < valid_until <= radio.valid_until
                or (now is not None and now >= valid_until)):
            raise ValueError("invalid cluster peer approval window")
        checks = row["checks"]
        if (not isinstance(checks, dict) or set(checks) != CHECKS
                or any(v is not True for v in checks.values())):
            raise ValueError("incomplete cluster peer approval checks")
        raw_cmds = row["commands"]
        if (not isinstance(raw_cmds, list) or not raw_cmds
                or len(set(raw_cmds)) != len(raw_cmds)
                or any(c not in COMMAND_IDS for c in raw_cmds)):
            raise ValueError("invalid cluster peer command list")
        commands = tuple(COMMAND_IDS[c] for c in sorted(raw_cmds))
        approvals[cid] = ClusterPeerApproval(cid, radio.tag, approved_at, valid_until, commands)
    return approvals


class ClusterPeerObservations:
    """Bounded conditional C08/C09/C11 collection; never exposes peer IPs or raw timestamps."""
    interval = INTERVAL

    def __init__(self, approval):
        self.approval = approval
        self.next_round = float("-inf")
        self.next_due = {}
        self.records = {}

    def clear(self):
        self.records.clear()

    def supports(self, cmd):
        return cmd in self.approval.commands

    def context(self, worker, cmd, key, now):
        if (worker.schedule.mode != "standard" or not worker.enable_cluster or not worker.live_detail
                or worker.session is None or worker.field_approval is None
                or cmd not in self.approval.commands or cmd in worker.detail_disabled
                or not key):
            return None
        if ((self.approval.automatic or worker.field_approval.tag.startswith("auto:"))
                and (self.approval.controller != worker.controller or not current_controller(worker, key, now))):
            return None
        membership = worker.latest.get("show lc-cluster group-membership")
        if (membership is None or worker.outcomes.get("show lc-cluster group-membership") is not membership
                or membership.status != "success" or membership.generation != worker.generation
                or not 0 <= now - membership.observed_at <= 150
                or not self.approval.permits(worker.field_approval.tag, membership.observed_at, now)):
            return None
        return (worker.generation, key, worker.field_approval.tag)

    def select(self, worker, key, wall, now):
        candidates = sorted(self.approval.commands, key=lambda c: self.next_due.get(c, float("-inf")))
        for cmd in candidates:
            if now < self.next_due.get(cmd, float("-inf")):
                continue
            ctx = self.context(worker, cmd, key, wall)
            if ctx is not None:
                return cmd, ctx
        return None

    def begin(self, cmd, now):
        self.next_due[cmd] = now + self.interval
        self.next_round = now + self.interval

    def record(self, cmd, ctx, received, result):
        rows = result["rows"]
        if cmd == HISTORY:
            statuses = {}
            reasons = {}
            for r in rows:
                statuses[r["status_raw"]] = statuses.get(r["status_raw"], 0) + 1
                reasons[r["reason_raw"]] = reasons.get(r["reason_raw"], 0) + 1
            summary = {
                "command_id": "C08",
                "parser_contract": result["parser_contract"],
                "address_family": result["address_family"],
                "row_count": result["row_count"],
                "status_counts": statuses,
                "reason_counts": reasons,
            }
        elif cmd == HEARTBEAT:
            summary = {
                "command_id": "C09",
                "parser_contract": result["parser_contract"],
                "row_count": result["row_count"],
                "nonzero_peer_dead_rows": sum(
                    any(r["counters"][f] > 0 for f in DEAD_FIELDS) for r in rows),
                "nonzero_missed_rows": sum(r["counters"]["MIS"] > 0 for r in rows),
                "ltod_present_rows": sum(r["ltod_raw"] is not None for r in rows),
            }
        elif cmd == VLAN_PROBE:
            labels = {}
            for r in rows:
                lbl = r["connection_label_raw"] or "unknown"
                labels[lbl] = labels.get(lbl, 0) + 1
            summary = {
                "command_id": "C11",
                "parser_contract": result["parser_contract"],
                "row_count": result["row_count"],
                "connection_label_counts": labels,
                "nonzero_fail_rows": sum(
                    any(r["counters"][f] > 0 for f in VLAN_FAIL_FIELDS) for r in rows),
            }
        else:
            raise ValueError("unsupported cluster peer command")
        self.records[cmd] = (ctx, received, summary)

    def project(self, worker, key, now):
        items = {}
        for cmd in self.approval.commands:
            rec = self.records.get(cmd)
            if not rec:
                continue
            if (cmd in worker.detail_disabled or self.context(worker, cmd, key, now) != rec[0]
                    or not 0 <= now - rec[1] <= self.interval):
                self.records.pop(cmd, None)
                continue
            items[rec[2]["command_id"]] = {
                "received_at": rec[1],
                **deepcopy(rec[2]),
                "field_validated": False,
                "row_count_verified": False,
                "sample_time_verified": False,
                "peer_state_verified": False,
                "service_impact_verified": False,
            }
        return {
            "configured": True,
            "approved_commands": sorted(k for k, v in COMMAND_IDS.items() if v in self.approval.commands),
            "observations": items,
            "field_validated": False,
        }
