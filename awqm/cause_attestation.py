"""Attestation manifest loading, bound counter-epoch validation, and collector adapter for cause inputs."""
from dataclasses import dataclass, field
import hashlib
import json
import time

from .airtime_contract import COUNTER_CHECKS, ESTIMATE_CHECKS
from .aos8 import ParseError
from .cause_inputs import _physical_radio_identity
from .cause_rules import MAX_TIME_DIFF_SECONDS, MIN_COMPARABLE_PEERS, _check_window, _peer_impact
from .collector import AP, MAC
from .counter_epoch import CHECKS as EPOCH_CHECKS, MODEL as EPOCH_MODEL, inspect_epoch_pair
from .manual_jobs import bind_ap
from .service_config import safe_path

CAUSE_INPUT_CONTRACT = "aos8-normalized-cause-inputs-v1"
CAUSE_INPUT_DOMAIN_CHECKS = {
    "rf01_measured": frozenset((*COUNTER_CHECKS, *EPOCH_CHECKS,
                                "field_airtime_unit_verified", "field_physical_occupancy_verified")),
    "rf01_estimated": frozenset((*ESTIMATE_CHECKS, *EPOCH_CHECKS,
                                 "field_overhead_model_verified")),
    "rf01_indirect": frozenset(("field_indirect_occupancy_verified",
                                "peer_impact_baseline_verified", "observation_window_verified")),
    "rf02": frozenset(("field_low_rate_active_traffic_verified",
                       "occupancy_or_indirect_semantics_verified", "peer_impact_baseline_verified")),
    "rf07": frozenset(("field_rf_interference_semantics_verified",
                       "neighbor_completeness_verified", "observation_window_verified")),
    "rf08": frozenset((*EPOCH_CHECKS, "field_mgmt_counter_semantics_verified",
                       "excessive_threshold_verified")),
    "ap01": frozenset((*EPOCH_CHECKS, "field_d03_radio_stats_semantics_verified",
                       "d03_radio_binding_verified", "d03_sample_time_verified")),
    "ap02": frozenset(("field_d07_port_semantics_verified",
                       "d07_physical_uplink_verified", "d07_sample_time_verified")),
}

RF08_ALLOWED_COUNTERS = frozenset(("tx_mgmt_frames", "rx_mgmt_frames", "rx_total_mgmt_frames"))
AP01_PAIR_SPECS = (
    ("reset_delta", "reset_pair", frozenset(("events",)),
     frozenset(("radio_resets", "beacon_fail_resets", "tx_timeout_resets", "fatal_intr_resets"))),
    ("tx_timeout_delta", "tx_timeout_pair", frozenset(("events",)),
     frozenset(("tx_timeouts",))),
    ("drop_delta", "drop_pair", frozenset(("frames",)),
     frozenset(("tx_frames_dropped", "rx_frames_dropped"))),
    ("rx_crc_delta", "rx_crc_pair", frozenset(("frames", "events")),
     frozenset(("rx_crc_errors",))),
)
_CODE_TO_DOMAINS = {
    "RF01": ("rf01_measured", "rf01_estimated", "rf01_indirect"),
    "RF02": ("rf02",),
    "RF07": ("rf07",),
    "RF08": ("rf08",),
    "AP01": ("ap01",),
    "AP02": ("ap02",),
}


@dataclass(frozen=True)
class CauseInputApproval:
    controller: str
    radio_tag: str
    approved_at: int
    valid_until: int
    domains: frozenset
    uplink_ports: dict  # (ap_name, ap_binding) -> frozenset[int]
    tag: str = ""
    domain_params: dict = field(default_factory=dict)
    expected_uplink_speeds: dict = field(default_factory=dict)  # (ap_name, ap_binding, port) -> int Mbps

    def permits(self, radio_tag, domain, at, now):
        return (self.radio_tag == radio_tag and domain in self.domains
                and self.approved_at <= at <= now < self.valid_until)


def _port_speed_targets(entry, ports):
    """Resolve the legacy AP-wide default and explicit overrides for approved ports only."""
    def speed(value):
        if type(value) is not int or not 1 <= value <= 100_000:
            raise ValueError("invalid ap02 expected_speed_mbps")
        return value

    targets = {}
    if "expected_speed_mbps" in entry:
        targets = dict.fromkeys(ports, speed(entry["expected_speed_mbps"]))
    if "port_speed_targets" in entry:
        overrides = entry["port_speed_targets"]
        if not isinstance(overrides, list) or not 1 <= len(overrides) <= len(ports):
            raise ValueError("invalid ap02 port speed targets")
        seen = set()
        for override in overrides:
            if not isinstance(override, dict) or set(override) != {"port", "expected_speed_mbps"}:
                raise ValueError("invalid ap02 port speed target")
            port = override["port"]
            if type(port) is not int or port not in ports or port in seen:
                raise ValueError("unapproved or duplicate ap02 port speed target")
            seen.add(port)
            targets[port] = speed(override["expected_speed_mbps"])
    return targets


def _live_port_speed(row):
    if not row or row.get("admin") != "enabled" or row.get("oper") != "up":
        return None
    speed = row.get("speed_mbps")
    return speed if type(speed) is int and 1 <= speed <= 100_000 else None


def _analysis_parameters(domains):
    """Parse numeric limits and exact wired port identities for either configuration format."""
    domain_params, uplink_ports, expected_uplink_speeds = {}, {}, {}
    for domain, spec in domains.items():
        if domain == "rf08" and ("mgmt_counter" in spec or "excessive_frames_per_second" in spec):
            mc = spec.get("mgmt_counter")
            fps = spec.get("excessive_frames_per_second")
            if (type(mc) is not str or mc not in RF08_ALLOWED_COUNTERS
                    or isinstance(fps, bool) or not isinstance(fps, (int, float))
                    or not 0 < fps <= 1_000_000):
                raise ValueError("invalid rf08 parameters")
            domain_params["rf08"] = {"mgmt_counter": mc, "excessive_frames_per_second": float(fps)}
        if domain == "rf02" and "low_rate_mbps" in spec:
            lr = spec["low_rate_mbps"]
            if isinstance(lr, bool) or not isinstance(lr, (int, float)) or not 0 < lr <= 1000:
                raise ValueError("invalid rf02 low_rate_mbps")
            domain_params["rf02"] = {"low_rate_mbps": float(lr)}
        if domain == "ap02":
            ports_list = spec["uplink_ports"]
            if not isinstance(ports_list, list) or not 1 <= len(ports_list) <= 20:
                raise ValueError("explicit physical uplink port mapping required for ap02")
            for entry in ports_list:
                if (not isinstance(entry, dict)
                        or not {"ap_name", "wired_mac", "ports"} <= set(entry) <= {
                            "ap_name", "wired_mac", "ports", "expected_speed_mbps", "port_speed_targets"}):
                    raise ValueError("invalid ap02 uplink port entry")
                ap_name, wired_mac, ports = entry["ap_name"], entry["wired_mac"], entry["ports"]
                if (type(ap_name) is not str or not AP.fullmatch(ap_name)
                        or type(wired_mac) is not str or not MAC.fullmatch(wired_mac)
                        or not isinstance(ports, list) or not 1 <= len(ports) <= 16
                        or any(type(p) is not int or not 0 <= p <= 128 for p in ports)):
                    raise ValueError("invalid ap02 uplink port target")
                if len(set(ports)) != len(ports) and "checks" not in spec:
                    raise ValueError("duplicate ap02 uplink port")
                key = (ap_name, bind_ap(wired_mac))
                if key in uplink_ports:
                    raise ValueError("duplicate ap02 uplink target")
                uplink_ports[key] = frozenset(ports)
                for port, speed in _port_speed_targets(entry, uplink_ports[key]).items():
                    expected_uplink_speeds[(*key, port)] = speed
    return domain_params, uplink_ports, expected_uplink_speeds


_PARAMETER_KEYS = {
    "rf02": {"low_rate_mbps"},
    "rf08": {"mgmt_counter", "excessive_frames_per_second"},
    "ap02": {"uplink_ports"},
}


def _analysis_settings(cfg, radios):
    path = safe_path(cfg.root, "config/analysis-settings.json")
    if not path.exists():
        return {}
    if path.stat().st_size > 128000:
        raise ValueError("analysis settings too large")

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate analysis setting")
        return fields

    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if (not isinstance(doc, dict) or set(doc) != {"version", "controllers"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or not isinstance(doc["controllers"], dict)):
        raise ValueError("invalid analysis settings")
    registered = {target.id for target in getattr(cfg, "targets", ())} or set(radios)
    for slot, domains in doc["controllers"].items():
        if (slot not in registered or not isinstance(domains, dict)
                or not set(domains) <= _PARAMETER_KEYS.keys()):
            raise ValueError("invalid analysis controller or domain")
        for domain, values in domains.items():
            if not isinstance(values, dict) or set(values) != _PARAMETER_KEYS[domain]:
                raise ValueError("incomplete or unknown analysis parameters")
    return doc["controllers"]


def observed_cause_policies(cfg, radios):
    """Use site parameters only for interpretation of existing, bound observations."""
    from .observed_defaults import tag

    if safe_path(cfg.root, "config/cause-input-validation.json").exists():
        return load_cause_input_approvals(cfg, radios)
    settings = _analysis_settings(cfg, radios)
    result = {}
    for slot, radio in radios.items():
        options = settings.get(slot, {})
        params, ports, speeds = _analysis_parameters(options)
        result[slot] = CauseInputApproval(
            slot, radio.tag, radio.approved_at, radio.valid_until,
            frozenset(("ap01", "rf01_indirect", "rf07", *options)), ports,
            tag=tag("cause", radio.tag, options), domain_params=params, expected_uplink_speeds=speeds,
        )
    return result


def load_cause_input_approvals(cfg, radio_approvals, now=None):
    """Load optional ACL-protected normalized cause-input attestation manifest (default-off)."""
    path = safe_path(cfg.root, "config/cause-input-validation.json")
    if not path.exists():
        return {}
    if path.stat().st_size > 128000:
        raise ValueError("cause input approval too large")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc == {"version": 1, "enabled": False}:
        return {}
    if (not isinstance(doc, dict)
            or set(doc) != {"version", "enabled", "site", "contract", "controllers"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or doc["enabled"] is not True
            or doc["site"] != cfg.site
            or doc["contract"] != CAUSE_INPUT_CONTRACT):
        raise ValueError("invalid cause input approval manifest")
    now = int(time.time()) if now is None else int(now)
    rows = doc["controllers"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(radio_approvals):
        raise ValueError("invalid cause input controllers")
    out = {}
    for row in rows:
        keys = {"controller", "radio_tag", "approved_at", "valid_until", "reviewed_by", "domains"}
        if not isinstance(row, dict) or set(row) != keys or type(row["controller"]) is not str:
            raise ValueError("invalid cause input controller entry")
        controller = row["controller"]
        radio = radio_approvals.get(controller)
        if not radio or controller in out or row["radio_tag"] != radio.tag:
            raise ValueError("exact Radio approval required")
        at, until = row["approved_at"], row["valid_until"]
        if (type(at) is not int or type(until) is not int
                or not radio.approved_at <= at <= now < until <= radio.valid_until):
            raise ValueError("invalid cause input approval lifetime")
        reviewer = row["reviewed_by"]
        if (type(reviewer) is not str or not 1 <= len(reviewer) <= 128
                or any(ord(c) < 32 or ord(c) == 127 for c in reviewer)):
            raise ValueError("local reviewer reference required")
        domains_raw = row["domains"]
        if (not isinstance(domains_raw, dict) or not domains_raw
                or not set(domains_raw).issubset(CAUSE_INPUT_DOMAIN_CHECKS)):
            raise ValueError("invalid cause input domains")
        approved_domains = set()
        for domain, spec in domains_raw.items():
            if not isinstance(spec, dict) or "checks" not in spec:
                raise ValueError(f"invalid domain specification: {domain}")
            if domain == "ap02":
                allowed_keys = {"checks", "uplink_ports"}
                req_keys = {"checks", "uplink_ports"}
            elif domain == "rf08":
                allowed_keys = {"checks", "mgmt_counter", "excessive_frames_per_second"}
                req_keys = {"checks"}
            elif domain == "rf02":
                allowed_keys = {"checks", "low_rate_mbps"}
                req_keys = {"checks"}
            else:
                allowed_keys = {"checks"}
                req_keys = {"checks"}
            if not req_keys <= set(spec) <= allowed_keys:
                raise ValueError(f"invalid domain specification: {domain}")
            checks = spec["checks"]
            if (not isinstance(checks, dict)
                    or set(checks) != CAUSE_INPUT_DOMAIN_CHECKS[domain]
                    or any(v is not True for v in checks.values())):
                raise ValueError(f"all checks required for domain: {domain}")
            approved_domains.add(domain)
        domain_params, uplink_ports, expected_uplink_speeds = _analysis_parameters(domains_raw)
        tag = hashlib.sha256(
            json.dumps({"site": cfg.site, "contract": CAUSE_INPUT_CONTRACT, "record": row},
                       sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        out[controller] = CauseInputApproval(
            controller=controller, radio_tag=radio.tag,
            approved_at=at, valid_until=until,
            domains=frozenset(approved_domains), uplink_ports=uplink_ports,
            tag=tag, domain_params=domain_params,
            expected_uplink_speeds=expected_uplink_speeds,
        )
    return out


def _as_json_str(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return None


def _as_dict_obj(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _interval_overlap_ratio(start, end, risk_first_at, risk_observed_at):
    """Compute real overlap fraction of [start, end] against active risk window [risk_first_at, risk_observed_at]."""
    if (type(start) is not int or type(end) is not int or end <= start
            or type(risk_first_at) is not int or type(risk_observed_at) is not int
            or risk_observed_at <= risk_first_at):
        return None
    covered = max(0, min(end, risk_observed_at) - max(start, risk_first_at))
    return covered / (end - start)


def _matches_physical_ap(generator_id, ap_binding):
    """Verify generator_id binds to this exact physical AP (opaque binding or matching wired MAC)."""
    if not isinstance(generator_id, str) or not ap_binding:
        return False
    if generator_id == ap_binding:
        return True
    if MAC.fullmatch(generator_id):
        try:
            return bind_ap(generator_id) == ap_binding
        except ValueError:
            return False
    return False


def _build_epoch_pair(*, generator_kind, generator_id, target_id, session_id, configuration_id,
                      source_id, generation_id, metric_id, unit, scope, uac_id,
                      start_at, end_at, start_value, end_value, width_bits=64):
    """Construct a canonical physical-counter-epoch-pair-v1 manifest from verified collector samples."""
    common = {
        "generator_kind": generator_kind,
        "generator_id": generator_id,
        "target_id": target_id,
        "session_id": session_id,
        "configuration_id": configuration_id,
        "source_id": source_id,
        "generation_id": generation_id,
        "metric_id": metric_id,
        "unit": unit,
        "scope": scope,
        "counter_width_bits": width_bits,
        "uac_id": uac_id,
    }
    return {
        "version": 1,
        "model": EPOCH_MODEL,
        "previous": {**common, "at": int(start_at), "value": int(start_value)},
        "current": {**common, "at": int(end_at), "value": int(end_value)},
        "checks": {k: True for k in EPOCH_CHECKS},
    }


def _validate_bound_epoch_pair(
    pair_raw, *, radio, snapshot, approval, now_int, ap_binding, radio_num,
    expected_generator_kinds, target_scope, expected_units, expected_metrics=None,
    expected_interval_end=None,
):
    """Reuse inspect_epoch_pair and enforce concrete physical/context/metric/interval binding.

    Returns (pair_result_or_None, bound_ok, reasons_tuple).
    """
    raw_str = _as_json_str(pair_raw)
    obj = _as_dict_obj(pair_raw)
    if raw_str is None or obj is None:
        return None, False, ("invalid_manifest",)
    try:
        pair = inspect_epoch_pair(raw_str)
    except (ParseError, ValueError, TypeError):
        return None, False, ("invalid_epoch_pair",)
    if pair["status"] != "conditional_delta":
        return pair, False, tuple(pair.get("boundary_reasons") or ("epoch_boundary",))
    prev = obj.get("previous")
    curr = obj.get("current")
    if not isinstance(prev, dict) or not isinstance(curr, dict):
        return pair, False, ("invalid_epoch_samples",)
    reasons = []
    if prev.get("generator_kind") not in expected_generator_kinds:
        reasons.append("generator_kind_mismatch")
    if not _matches_physical_ap(prev.get("generator_id"), ap_binding):
        reasons.append("generator_id_mismatch")
    target_id = prev.get("target_id")
    if target_scope == "radio":
        valid_targets = {radio.radio_id, f"{ap_binding}:radio:{radio_num}"}
        if target_id not in valid_targets:
            reasons.append("target_radio_mismatch")
    elif target_scope == "client":
        prefix = radio.radio_id + ":"
        if (not isinstance(target_id, str) or not target_id.startswith(prefix)
                or len(target_id) <= len(prefix)):
            reasons.append("target_client_radio_mismatch")
    else:
        reasons.append("unsupported_target_scope")
    if prev.get("source_id") != radio.controller or curr.get("source_id") != radio.controller:
        reasons.append("source_id_mismatch")
    if prev.get("generation_id") != snapshot.field_connection or curr.get("generation_id") != snapshot.field_connection:
        reasons.append("generation_id_mismatch")
    valid_configs = {snapshot.field_tag, f"{snapshot.field_tag}|{radio.epoch}"}
    if prev.get("configuration_id") not in valid_configs:
        reasons.append("configuration_id_mismatch")
    if pair.get("unit") not in expected_units:
        reasons.append("unit_mismatch")
    if expected_metrics is not None and prev.get("metric_id") not in expected_metrics:
        reasons.append("metric_id_mismatch")
    start_at, end_at = pair["interval_start"], pair["interval_end"]
    if not (approval.approved_at <= start_at < end_at <= now_int < approval.valid_until):
        reasons.append("approval_window_mismatch")
    if not (0 <= now_int - end_at <= 120):
        reasons.append("interval_stale")
    if abs(end_at - radio.observed_at) > MAX_TIME_DIFF_SECONDS:
        reasons.append("interval_radio_misaligned")
    if expected_interval_end is not None and end_at != expected_interval_end:
        reasons.append("interval_end_mismatch")
    return pair, (not reasons), tuple(reasons)


def _retract_payload(domain_key, radio_id, *, approval_valid=False, observed_at=None):
    if domain_key in ("rf01", "rf02"):
        return {"target": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}, "peers": []}
    if domain_key == "rf08":
        return {"prev": {"radio_id": radio_id}, "curr": {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}}
    return {"radio_id": radio_id, "approval_valid": approval_valid, "observed_at": observed_at}


class ServiceCauseInputAdapter:
    """Normalize available controller observations for configured analysis domains.

    Reuses RadioStats (D03), ApPorts (D07), LiveNeighbors and LiveClients. Each
    candidate uses the current collector's own target binding and observation window.
    """

    def __init__(self, *, live_clients=None, live_neighbors=None):
        self.live_clients = live_clients
        self.live_neighbors = live_neighbors

    def collect(self, radio, quality, snapshot, d03_obs, d07_obs, neighbor_views, approval, now_int):
        out = {}
        ap_binding, radio_num = _physical_radio_identity(radio)
        if ap_binding is None or radio_num is None or snapshot is None or approval is None:
            return out
        risk_first = quality.get("incident_first_at")
        risk_at = radio.observed_at
        config_id = f"{snapshot.field_tag}|{radio.epoch}"
        gen_id = snapshot.field_connection

        # 1. AP01 from consecutive validated D03 RadioStats observations
        if (d03_obs is not None
                and d03_obs.get("previous_received_at") is not None
                and isinstance(d03_obs.get("previous_counters"), dict)
                and isinstance(d03_obs.get("counters"), dict)
                and approval.permits(snapshot.field_tag, "ap01", d03_obs["previous_received_at"], now_int)
                and approval.permits(snapshot.field_tag, "ap01", d03_obs["received_at"], now_int)):
            t0 = d03_obs["previous_received_at"]
            t1 = d03_obs["received_at"]
            prev_c = d03_obs["previous_counters"]
            curr_c = d03_obs["counters"]
            ap01_item = {
                "overlap_ratio": _interval_overlap_ratio(t0, t1, risk_first, risk_at),
                "evidence_method": "estimated",
            }
            pair_map = (
                ("reset_pair", "radio_resets", "events"),
                ("tx_timeout_pair", "tx_timeouts", "events"),
                ("drop_pair", "tx_frames_dropped", "frames"),
                ("rx_crc_pair", "rx_crc_errors", "frames"),
            )
            has_pair = False
            for pair_key, counter_key, unit in pair_map:
                v0_raw, v1_raw = prev_c.get(counter_key), curr_c.get(counter_key)
                if v0_raw is None or v1_raw is None:
                    continue
                try:
                    v0, v1 = int(v0_raw), int(v1_raw)
                except (TypeError, ValueError):
                    continue
                ap01_item[pair_key] = _build_epoch_pair(
                    generator_kind="ap", generator_id=ap_binding, target_id=radio.radio_id,
                    session_id=f"{gen_id}:{radio.radio_id}", configuration_id=config_id,
                    source_id=radio.controller, generation_id=gen_id,
                    metric_id=counter_key, unit=unit, scope="whole_interval",
                    uac_id=radio.controller, start_at=t0, end_at=t1, start_value=v0, end_value=v1,
                )
                has_pair = True
            if has_pair:
                out["ap01"] = ap01_item

        # 2. RF08 from consecutive validated D03 RadioStats observations + configured counter and threshold
        rf08_params = approval.domain_params.get("rf08")
        if (rf08_params and d03_obs is not None
                and d03_obs.get("previous_received_at") is not None
                and isinstance(d03_obs.get("previous_counters"), dict)
                and isinstance(d03_obs.get("counters"), dict)
                and approval.permits(snapshot.field_tag, "rf08", d03_obs["previous_received_at"], now_int)
                and approval.permits(snapshot.field_tag, "rf08", d03_obs["received_at"], now_int)):
            mc = rf08_params["mgmt_counter"]
            fps_threshold = rf08_params["excessive_frames_per_second"]
            v0_raw = d03_obs["previous_counters"].get(mc)
            v1_raw = d03_obs["counters"].get(mc)
            if v0_raw is not None and v1_raw is not None:
                try:
                    v0, v1 = int(v0_raw), int(v1_raw)
                except (TypeError, ValueError):
                    v0 = v1 = None
                if v0 is not None and v1 is not None:
                    t0, t1 = d03_obs["previous_received_at"], d03_obs["received_at"]
                    dt = t1 - t0
                    pair = _build_epoch_pair(
                        generator_kind="ap", generator_id=ap_binding, target_id=radio.radio_id,
                        session_id=f"{gen_id}:{radio.radio_id}", configuration_id=config_id,
                        source_id=radio.controller, generation_id=gen_id,
                        metric_id=mc, unit="frames", scope="whole_interval",
                        uac_id=radio.controller, start_at=t0, end_at=t1, start_value=v0, end_value=v1,
                    )
                    excessive = bool(dt > 0 and v1 >= v0 and ((v1 - v0) / dt) >= fps_threshold)
                    out["rf08"] = {
                        "counter_pair": pair,
                        "overlap_ratio": _interval_overlap_ratio(t0, t1, risk_first, risk_at),
                        "excessive_confirmed": excessive,
                        "method": "indirect",
                    }

        # 3. AP02 from consecutive validated D07 ApPorts observations on explicitly mapped uplink ports
        if (d07_obs is not None
                and "ap02" in approval.domains
                and approval.permits(snapshot.field_tag, "ap02", d07_obs["received_at"], now_int)):
            approved_ports = approval.uplink_ports.get((radio.ap_name, ap_binding))
            prev_at = d07_obs.get("previous_received_at")
            if approved_ports and prev_at is not None and approval.permits(snapshot.field_tag, "ap02", prev_at, now_int):
                ov = _interval_overlap_ratio(prev_at, d07_obs["received_at"], risk_first, risk_at)
                prev_by_port = {p["port"]: p for p in (d07_obs.get("previous_ports") or ()) if isinstance(p, dict)}
                speed_degraded = False
                for p in d07_obs.get("ports", ()):
                    pnum = p.get("port")
                    if pnum not in approved_ports:
                        continue
                    curr_spd = _live_port_speed(p)
                    prev_spd = _live_port_speed(prev_by_port.get(pnum))
                    if curr_spd is None or prev_spd is None:
                        continue
                    expected_spd = approval.expected_uplink_speeds.get((radio.ap_name, ap_binding, pnum))
                    if curr_spd < prev_spd or (expected_spd is not None and curr_spd < expected_spd):
                        speed_degraded = True
                out["ap02"] = {
                    "overlap_ratio": ov,
                    "speed_degraded": speed_degraded,
                    "evidence_method": "indirect",
                }

        # 4. RF07 from consecutive validated non-truncated clear LiveNeighbors scans (never fabricates 1.0)
        if ("rf07" in approval.domains
                and self.live_neighbors is not None
                and hasattr(self.live_neighbors, "validated_rf07_window")
                and approval.permits(snapshot.field_tag, "rf07", radio.observed_at, now_int)):
            win = self.live_neighbors.validated_rf07_window(
                radio, snapshot, now_int, observed=approval.tag.startswith("auto:"))
            if win is not None and approval.permits(snapshot.field_tag, "rf07", win[0], now_int):
                out["rf07"] = {
                    "overlap_ratio": _interval_overlap_ratio(win[0], win[1], risk_first, risk_at),
                    "evidence_method": "indirect",
                }

        # 5. RF01 (qualitative indirect) and RF02 from real LiveClients + ClientCorrelation aligned cohorts
        if self.live_clients is not None and hasattr(self.live_clients, "validated_cause_cohorts"):
            cohorts = self.live_clients.validated_cause_cohorts(radio, snapshot, quality, now_int)
            if cohorts:
                def supported_cohort(cohort, domain, activity_flag):
                    incident_overlap = _interval_overlap_ratio(cohort["start"], cohort["end"], risk_first, risk_at)
                    return (cohort["active_traffic"] and cohort["cohort_aligned"] and cohort[activity_flag]
                            and approval.permits(snapshot.field_tag, domain, cohort["start"], now_int)
                            and _check_window(cohort["end"], risk_at, incident_overlap) is None
                            and _peer_impact(cohort["peers"])[0])

                if approval.permits(snapshot.field_tag, "rf01_indirect", radio.observed_at, now_int):
                    ranked_rf01 = sorted(
                        cohorts,
                        key=lambda c: (
                            not supported_cohort(c, "rf01_indirect", "indirect_dominant_tx"),
                            not (c["active_traffic"] and c["cohort_aligned"] and len(c["peers"]) >= MIN_COMPARABLE_PEERS),
                            not c["indirect_dominant_tx"],
                            -(c["indirect_frame_share"] if c["indirect_frame_share"] is not None else -1.0),
                            c["cohort_reason"] != "unaligned_comparison_window",
                            -c["sent_delta"],
                            c["client_token"],
                        ),
                    )
                    top = ranked_rf01[0]
                    inc_ov = _interval_overlap_ratio(top["start"], top["end"], risk_first, risk_at)
                    coh_ov = top["cohort_overlap"]
                    ov = min(inc_ov, coh_ov) if (inc_ov is not None and coh_ov is not None) else None
                    pair = _build_epoch_pair(
                        generator_kind="ap", generator_id=ap_binding,
                        target_id=f"{radio.radio_id}:{top['client_token']}",
                        session_id=f"{gen_id}:{top['client_token']}",
                        configuration_id=config_id, source_id=radio.controller,
                        generation_id=gen_id, metric_id="station_frames_transmitted",
                        unit="frames", scope="tx", uac_id=radio.controller,
                        start_at=top["start"], end_at=top["end"],
                        start_value=top["sent_prev"], end_value=top["sent_curr"],
                    )
                    out["rf01"] = {
                        "kind": "indirect",
                        "counter_pair": pair,
                        "active_traffic": top["active_traffic"],
                        "overlap_ratio": ov,
                        "indirect_cohort_aligned": top["cohort_aligned"],
                        "indirect_cohort_reason": top["cohort_reason"],
                        "indirect_frame_share": top["indirect_frame_share"],
                        "indirect_dominant_tx": top["indirect_dominant_tx"],
                        "indirect_evidence_confirmed": bool(
                            top["active_traffic"] and top["cohort_aligned"] and top["indirect_dominant_tx"]
                        ),
                        "peers": top["peers"],
                    }

                rf02_params = approval.domain_params.get("rf02")
                if rf02_params and approval.permits(snapshot.field_tag, "rf02", radio.observed_at, now_int):
                    low_rate = rf02_params["low_rate_mbps"]
                    sustained = [
                        c for c in cohorts
                        if len(c["recent_phy_rates"]) >= 2
                        and all(r <= low_rate for r in c["recent_phy_rates"])
                    ]
                    if sustained:
                        ranked_rf02 = sorted(
                            sustained,
                            key=lambda c: (
                                not supported_cohort(c, "rf02", "rf02_aligned_activity_ok"),
                                not (c["active_traffic"] and c["cohort_aligned"] and len(c["peers"]) >= MIN_COMPARABLE_PEERS),
                                not c["rf02_aligned_activity_ok"],
                                not c["active_traffic"],
                                c["cohort_reason"] != "unaligned_comparison_window",
                                max(c["recent_phy_rates"]),
                                c["client_token"],
                            ),
                        )
                        cand = ranked_rf02[0]
                        inc_ov = _interval_overlap_ratio(cand["start"], cand["end"], risk_first, risk_at)
                        coh_ov = cand["cohort_overlap"]
                        ov = min(inc_ov, coh_ov) if (inc_ov is not None and coh_ov is not None) else None
                        pair = _build_epoch_pair(
                            generator_kind="ap", generator_id=ap_binding,
                            target_id=f"{radio.radio_id}:{cand['client_token']}",
                            session_id=f"{gen_id}:{cand['client_token']}",
                            configuration_id=config_id, source_id=radio.controller,
                            generation_id=gen_id, metric_id="station_frames_transmitted",
                            unit="frames", scope="tx", uac_id=radio.controller,
                            start_at=cand["start"], end_at=cand["end"],
                            start_value=cand["sent_prev"], end_value=cand["sent_curr"],
                        )
                        out["rf02"] = {
                            "counter_pair": pair,
                            "overlap_ratio": ov,
                            "sustained_low_rate": True,
                            "active_traffic": cand["active_traffic"],
                            "evidence_method": "indirect",
                            "indirect_cohort_aligned": cand["cohort_aligned"],
                            "indirect_cohort_reason": cand["cohort_reason"],
                            "indirect_frame_share": cand["indirect_frame_share"],
                            "occupancy_or_indirect_confirmed": bool(
                                cand["active_traffic"] and cand["cohort_aligned"] and cand["rf02_aligned_activity_ok"]
                            ),
                            "peers": cand["peers"],
                        }
        return out
