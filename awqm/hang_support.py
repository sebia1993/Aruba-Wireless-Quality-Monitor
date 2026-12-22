"""Evaluate reused, scope-verified detail readings without sending any device command."""
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from math import isfinite


RADIO_ERRORS = ("beacon_fail_resets", "fatal_intr_resets", "tx_timeout_resets", "tx_timeouts")
RESET_CONTEXT = ("radio_resets", "poe_resets", "chainmask_resets", "fast_recovery")


def public_measurements(evidence):
    """Project normalized measurements shared by the dashboard and masked export."""
    if not isinstance(evidence, dict):
        return {}
    selected = {}
    for key in ("baseline","baseline_samples","client_count","consecutive","valid_duration_seconds",
                "missing_count","observed_members","affected_count","before","after","port",
                "unchanged_intervals","distinct_clients","failed_attempts","observed_bssid_count",
                "consecutive_intervals","prior_service_aps","timeout_count"):
        value = evidence.get(key)
        if type(value) is int and 0 <= value < 2**64 or type(value) is float and isfinite(value) and value >= 0:
            selected[key] = value
    if evidence.get("attachment_counts_incomplete") is True and type(evidence.get("observed_bssid_count")) is int and evidence["observed_bssid_count"]>64:
        selected["attachment_counts_incomplete"]=True
    counts=evidence.get("attachment_counts")
    if (isinstance(counts,list) and 1<=len(counts)<=64 and all(
            type(row) is dict and {"distinct_clients"}<=row.keys()<={"distinct_clients","failed_attempts"}
            and type(row["distinct_clients"]) is int and 1<=row["distinct_clients"]<2**64
            and ("failed_attempts" not in row or (type(row["failed_attempts"]) is int
                and row["distinct_clients"]<=row["failed_attempts"]<2**64)) for row in counts)):
        selected["attachment_counts"]=[dict(row) for row in counts]
    for key in ("roster_present","independent_radio_error","confirmed_data_failure"):
        if type(evidence.get(key)) is bool:
            selected[key] = evidence[key]
    for key in ("tx_packets", "rx_packets"):
        value = _counter(evidence.get(key))
        if value is not None:
            selected[key] = str(value)
    changes = evidence.get("counter_changes")
    if isinstance(changes, dict):
        pairs = {k:[str(n) for n in v] for k,v in changes.items() if k in RADIO_ERRORS + RESET_CONTEXT
                 and isinstance(v, list) and len(v) == 2
                 and all(type(n) is int and 0 <= n < 2**64 for n in v)}
        if pairs:
            selected["counter_changes"] = pairs
    return selected


@dataclass(frozen=True)
class DetailSample:
    owner: str
    session: str
    ap: str
    source: str
    run: str
    utc: int
    mono: float
    context: str
    # A field adapter explicitly attests the port mapping or Radio counter
    # epoch. A successful CLI request / connection is insufficient.
    verified: bool = False
    radio: str = ""
    port: int | None = None
    counters: dict = field(default_factory=dict)
    crash: str | None = None
    period: float = 120


def _counter(value):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**64 else None


class DetailEvidence:
    def __init__(self):
        self.last = OrderedDict()

    def reset_owner(self, owner):
        for slot in [key for key in self.last if key[0] == owner]:
            self.last.pop(slot)

    def cached(self, engine, name, worker, policy, proof, reading, now):
        """Reuse accepted D03/D07 readings only; do not schedule a collection."""
        from .ap_detail_target import binding_from_physical_id
        from .hang_observations import ACTIVE, cluster_peers, group_id, source_frame
        from .selected_history import PORT, STATS

        if not reading or reading.command not in (PORT, STATS):
            return []
        owner = proof[0]
        if (reading.status != "success" or reading.run_id is None or reading.received_mono is None
                or reading.generation != worker.generation):
            self.reset_owner(owner)
            return []
        provider = getattr(engine, "normalized_cause_inputs", None)
        if provider is None:
            return []
        provider.check_manifest_revocation(now)
        approval = provider.approvals.get(name)
        active = worker.outcomes.get(ACTIVE)
        if not active or not approval or approval.tag.startswith("auto:"):
            self.reset_owner(owner)
            return []
        peers = cluster_peers(engine, name, engine.hang_detector.targets, now)
        roster = source_frame(engine.site, owner, worker, active, policy, now, peers)
        if not roster.complete:
            self.reset_owner(owner)
            return []
        detail = worker.validated_detail_frame(now, blocking=False)
        if not detail or detail["connection"] != roster.session:
            return []
        addresses = {(v.name,binding_from_physical_id(k)): (k,v) for k,v in roster.aps.items()
                     if v.up and not v.excluded}
        port = reading.command == PORT
        rows = []
        for target, obs in detail["d07" if port else "d03"].items():
            at = obs["received_at"]
            if (target[:2] not in addresses or at != reading.observed_at
                    or obs.get("connection") != roster.session or not approval.permits(
                        detail["radio_tag"], "ap02" if port else "ap01", at, now)):
                continue
            ap, active_ap = addresses[target[:2]]
            common = dict(owner=owner, session=roster.session, ap=ap, run=reading.run_id,
                          utc=at, mono=reading.received_mono)
            if port:
                mapped = approval.uplink_ports.get(target[:2], ())
                live = [r for r in obs["ports"] if r["port"] in mapped and
                        r["admin"] == "enabled" and r["oper"] == "up"]
                slot = (owner,ap,"port_status","")
                if len(live) != 1:
                    self.last.pop(slot, None)
                    continue
                row = live[0]
                port_identity = obs.get("port_contexts", {}).get(row["port"])
                if not port_identity:
                    self.last.pop(slot, None)
                    continue
                if row.get("counter_boundary_hint") in ("reported_port_context_changed", "reported_decrease"):
                    self.last.pop(slot, None)
                sample = DetailSample(**common, source="port_status", port=row["port"], counters=row,
                                      context=repr((approval.tag, approval.approved_at, active_ap.config,
                                                    port_identity)), verified=True)
            else:
                radio = str(target[2])
                identity = [r for r in active_ap.radios if r[0] == radio]
                # Legacy selected receipts explicitly lack a device counter epoch.
                # A per-site approved decoder can supply it once verified.
                epoch = obs.get("counter_epoch")
                sample = DetailSample(**common, source="radio_stats", radio=radio, counters=obs["counters"],
                                      context=repr((approval.tag, approval.approved_at, identity, epoch)),
                                      verified=len(identity) == 1 and bool(epoch)
                                      and obs.get("counter_epoch_verified") is True)
            evidence = self.observe(sample)
            if evidence:
                evidence["cluster_group"] = group_id(roster) or ""
                rows.append(evidence)
        return rows

    def observe(self, sample):
        """A supporting port or crash event can only annotate an already open incident."""
        s = sample
        slot = (s.owner, s.ap, s.source, s.radio)
        if (not s.verified or not s.context or not s.session or not s.ap or not s.run
                or not isfinite(s.mono) or not isfinite(s.period) or s.period <= 0):
            self.last.pop(slot, None)
            return None
        previous = self.last.get(slot)
        streak = 0
        old = None
        if previous:
            old, streak = previous
            if old.run == s.run or s.mono <= old.mono or s.utc < old.utc:
                return None
            if (old.context != s.context or old.session != s.session or old.port != s.port
                    or s.mono - old.mono > 2.5 * s.period):
                old, streak = None, 0
        reason = None
        detail = None
        if s.source == "crash_marker":
            if s.crash not in {"Y", "N"}:
                self.last.pop(slot, None)
                return None
            if old and old.crash == "N" and s.crash == "Y":
                detail = ("CRASH_EDGE", {"crash_transition": "N_TO_Y"})
            s = replace(s, counters={})
        elif s.source in {"port_status", "radio_stats"}:
            port_status = s.source == "port_status"
            if (port_status and (type(s.port) is not int or not 0 <= s.port <= 999)
                    or not port_status and not s.radio):
                self.last.pop(slot, None)
                return None
            fields = ("tx_packets","rx_packets") if port_status else RADIO_ERRORS + RESET_CONTEXT
            current = {k:_counter(s.counters.get(k)) for k in fields}
            s = replace(s, counters=current)
            if port_status and None in current.values() or all(v is None for v in current.values()):
                self.last.pop(slot, None)
                return None
            if old:
                pairs = {k: (_counter(old.counters.get(k)), new) for k,new in current.items()
                         if new is not None and _counter(old.counters.get(k)) is not None}
                if any(after < before for before, after in pairs.values()):
                    streak = 0
                elif s.mono - old.mono < (120 if port_status else 60):
                    return None
                elif port_status:
                    unchanged = len(pairs) == 2 and all(a == b for a,b in pairs.values())
                    streak = streak + 1 if unchanged else 0
                    if streak == 2:
                        detail = ("UPLINK_COUNTER_STALL", {"port":s.port, "unchanged_intervals":streak,
                                                           "tx_packets":current["tx_packets"],
                                                           "rx_packets":current["rx_packets"]})
                else:
                    increases = {k:[a,b] for k,(a,b) in pairs.items() if b > a}
                    if increases:
                        if any(k in increases for k in RADIO_ERRORS):
                            reason = "H04_RADIO_ERROR"
                        detail = ("RADIO_COUNTER_CHANGE", {"counter_changes":increases})
        else:
            return None
        self.last[slot] = (s, streak)
        self.last.move_to_end(slot)
        if len(self.last) > 8192:
            self.last.popitem(last=False)
        if not detail:
            return None
        kind, evidence = detail
        row = dict(ap_key=s.ap, owner_wlc_ip=s.owner, session_gen=s.session, source_cmd=s.source,
                   run_id=s.run, observed_utc=s.utc, radio_id=s.radio, observation_quality="OBSERVED",
                   event_type=kind, evidence=evidence)
        if reason:
            row["entry_reason"] = reason
        return row
