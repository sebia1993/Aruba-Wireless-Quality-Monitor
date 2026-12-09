"""Resolve and retract observed or locally attested service cause inputs."""
import hashlib
import time
from types import SimpleNamespace

from .airtime_contract import (
    PHYSICAL_COUNTER_MODEL,
    PHYSICAL_ESTIMATE_MODEL,
    estimated_transmission,
    inspect_counter_pair,
)
from .aos8 import ParseError
from .cause_attestation import (
    AP01_PAIR_SPECS,
    RF08_ALLOWED_COUNTERS,
    CauseInputApproval,
    ServiceCauseInputAdapter,
    _CODE_TO_DOMAINS,
    _as_dict_obj,
    _as_json_str,
    _retract_payload,
    _validate_bound_epoch_pair,
    load_cause_input_approvals,
    observed_cause_policies,
)
from .cause_inputs import _extract_validated_detail, _inspect_neighbor_view, _physical_radio_identity
from .service_config import safe_path


def _provenance(approval, source, valid):
    """A successful observation can support a candidate without a site attestation."""
    if approval.tag.startswith("auto:"):
        return {"source": "aos8-observed-" + source, "field_validated": False, "aos8_observed": valid}
    return {"source": "attested-" + source, "field_validated": valid}


class AttestedCauseInputProvider:
    """Service-bound attested cause input normalizer.

    Reuses CauseInputApproval, airtime_contract, counter_epoch, validated D03/D07
    frames, LiveClients, and LiveNeighbors.publish(). Never acts as an unrestricted bypass:
    expired/revoked approvals, counter resets, source/target/generation/metric/unit
    mismatches, or missing fields withhold and retract previously active candidates.
    """

    def __init__(self, approvals, *, collector_adapter=None, measurement_source=None,
                 manifest_cfg=None, radio_approvals=None):
        if not isinstance(approvals, dict) or any(
            not isinstance(k, str) or not isinstance(v, CauseInputApproval)
            for k, v in approvals.items()
        ):
            raise TypeError("approvals must map controller IDs to CauseInputApproval")
        if collector_adapter is not None and not isinstance(collector_adapter, ServiceCauseInputAdapter):
            raise TypeError("collector_adapter must be ServiceCauseInputAdapter or None")
        if measurement_source is not None and not callable(measurement_source):
            raise TypeError("measurement_source must be callable or None")
        self.approvals = dict(approvals)
        self.collector_adapter = collector_adapter
        self.measurement_source = measurement_source
        self._active_domains = {}
        self._manifest_guard = None
        if manifest_cfg is not None and radio_approvals is not None:
            path = safe_path(manifest_cfg.root, "config/cause-input-validation.json")
            if any(a.tag.startswith("auto:") for a in approvals.values()):
                self._manifest_guard = {
                    "path": path, "automatic": True, "last_checked": None,
                    "config": manifest_cfg, "radio_approvals": dict(radio_approvals),
                    "settings": safe_path(manifest_cfg.root, "config/analysis-settings.json"),
                }
            elif path.is_file():
                st = path.stat()
                raw_bytes = path.read_bytes()
                self._manifest_guard = {
                    "root": manifest_cfg.root,
                    "site": manifest_cfg.site,
                    "path": path,
                    "radio_approvals": dict(radio_approvals),
                    "stat": (st.st_mtime_ns, st.st_size),
                    "digest": hashlib.sha256(raw_bytes).hexdigest(),
                    "last_checked": None,
                }

    def revoke(self, controller, domain=None):
        """Revoke normalized cause input approval for one controller or one domain."""
        if domain is None:
            self.approvals.pop(controller, None)
            return
        app = self.approvals.get(controller)
        if app is None or domain not in app.domains:
            return
        remaining = app.domains - {domain}
        if not remaining:
            self.approvals.pop(controller, None)
            return
        self.approvals[controller] = CauseInputApproval(
            controller=app.controller, radio_tag=app.radio_tag,
            approved_at=app.approved_at, valid_until=app.valid_until,
            domains=frozenset(remaining),
            uplink_ports=app.uplink_ports if "ap02" in remaining else {},
            tag=app.tag,
            domain_params={k: v for k, v in app.domain_params.items() if k in remaining},
            expected_uplink_speeds=app.expected_uplink_speeds if "ap02" in remaining else {},
        )

    def check_manifest_revocation(self, now_int):
        """One-way fail-closed check of the startup manifest: narrows/revokes on removal/change, never hot-enables."""
        guard = self._manifest_guard
        if guard is None or not self.approvals:
            return
        if guard["last_checked"] == now_int:
            return
        guard["last_checked"] = now_int
        path = guard["path"]
        if guard.get("automatic"):
            # A new explicit policy supersedes startup defaults until restart.
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            except OSError:
                self.approvals.clear()
                return
            else:
                self.approvals.clear()
                return
            if not any(a.domain_params or a.uplink_ports for a in self.approvals.values()):
                return
            try:
                stat = guard["settings"].lstat()
                signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
                if guard.get("settings_stat") == signature:
                    return
                reloaded = observed_cause_policies(guard["config"], guard["radio_approvals"])
                guard["settings_stat"] = signature
            except (OSError, ValueError, TypeError, RecursionError):
                for slot in tuple(self.approvals):
                    for code in ("rf02", "rf08", "ap02"):
                        self.revoke(slot, code)
                return
        else:
            try:
                if not path.is_file():
                    self.approvals.clear()
                    return
                st = path.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig == guard["stat"]:
                    return
                raw_bytes = path.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
                guard["stat"] = sig
                if digest == guard["digest"]:
                    return
                guard["digest"] = digest
                reloaded = load_cause_input_approvals(
                    SimpleNamespace(root=guard["root"], site=guard["site"]),
                    guard["radio_approvals"], now=now_int,
                )
            except (OSError, ValueError, TypeError):
                self.approvals.clear()
                return
        # Strictly one-way narrowing: never add controllers/domains or extend valid_until at runtime.
        narrowed = {}
        for cid, old in self.approvals.items():
            new = reloaded.get(cid)
            if new is None or new.radio_tag != old.radio_tag:
                continue
            kept_domains = old.domains & new.domains
            if not kept_domains:
                continue
            kept_uplinks = {}
            if "ap02" in kept_domains:
                for target, old_ports in old.uplink_ports.items():
                    new_ports = new.uplink_ports.get(target)
                    if new_ports:
                        inter = old_ports & new_ports
                        if inter:
                            kept_uplinks[target] = frozenset(inter)
                if not kept_uplinks:
                    kept_domains = kept_domains - {"ap02"}
            if not kept_domains:
                continue
            kept_params = {}
            for dom in ("rf08", "rf02"):
                if dom in kept_domains:
                    if dom in old.domain_params and new.domain_params.get(dom) == old.domain_params[dom]:
                        kept_params[dom] = old.domain_params[dom]
                    elif dom in old.domain_params or dom in new.domain_params:
                        kept_domains = kept_domains - {dom}
            if not kept_domains:
                continue
            kept_speeds = {
                k: v for k, v in old.expected_uplink_speeds.items()
                if k[2] in kept_uplinks.get(k[:2], ()) and new.expected_uplink_speeds.get(k) == v
            }
            narrowed[cid] = CauseInputApproval(
                controller=old.controller, radio_tag=old.radio_tag,
                approved_at=max(old.approved_at, new.approved_at),
                valid_until=min(old.valid_until, new.valid_until),
                domains=frozenset(kept_domains),
                uplink_ports=kept_uplinks,
                tag=old.tag,
                domain_params=kept_params,
                expected_uplink_speeds=kept_speeds,
            )
        self.approvals = narrowed

    def permits_code(self, controller, radio_tag, code, at, now):
        """Return True iff the current approval permits at least one domain for this cause code."""
        approval = self.approvals.get(controller)
        if approval is None:
            return False
        doms = _CODE_TO_DOMAINS.get(code, ())
        return any(approval.permits(radio_tag, dom, at, now) for dom in doms)

    def _resolve_rf01(self, item, *, radio, snapshot, approval, now_int, ap_binding, radio_num):
        kind = item.get("kind")
        peers = item.get("peers") or []
        if kind == "measured":
            if not approval.permits(snapshot.field_tag, "rf01_measured", radio.observed_at, now_int):
                return _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            manifest_obj = _as_dict_obj(item.get("counter_manifest"))
            manifest = _as_json_str(item.get("counter_manifest"))
            pair_raw = manifest_obj.get("counter_pair") if (manifest_obj and manifest_obj.get("model") == PHYSICAL_COUNTER_MODEL) else None
            _pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                pair_raw, radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                ap_binding=ap_binding, radio_num=radio_num,
                expected_generator_kinds=("ap", "wlc"), target_scope="client",
                expected_units=frozenset(("us", "ms", "ns")),
            )
            res = None
            if bound_ok and manifest is not None:
                try:
                    res = inspect_counter_pair(manifest)
                except (ParseError, ValueError, TypeError):
                    res = None
            if not bound_ok or res is None or res.get("conditional_counter_percent") is None:
                return {
                    "target": {"radio_id": radio.radio_id, "epoch_valid": False, "source_conflict": True,
                               "observed_at": radio.observed_at, "overlap_ratio": item.get("overlap_ratio"),
                               "active_traffic": item.get("active_traffic"), "airtime_method": "measured",
                               "field_validated": False, "source": "attested-measured-counter-v2"},
                    "peers": peers,
                }
            return {
                "target": {"radio_id": radio.radio_id, "epoch_valid": True, "source_conflict": False,
                           "observed_at": res["interval_end"], "overlap_ratio": item.get("overlap_ratio"),
                           "active_traffic": item.get("active_traffic"), "airtime_method": "measured",
                           "field_validated": True, "airtime_percent": res["conditional_counter_percent"],
                           "source": "attested-measured-counter-v2"},
                "peers": peers,
            }
        if kind == "estimated":
            if not approval.permits(snapshot.field_tag, "rf01_estimated", radio.observed_at, now_int):
                return _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            manifest_obj = _as_dict_obj(item.get("estimate_manifest"))
            manifest = _as_json_str(item.get("estimate_manifest"))
            pair_raw = manifest_obj.get("counter_pair") if (manifest_obj and manifest_obj.get("model") == PHYSICAL_ESTIMATE_MODEL) else None
            _pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                pair_raw, radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                ap_binding=ap_binding, radio_num=radio_num,
                expected_generator_kinds=("ap", "wlc"), target_scope="client",
                expected_units=frozenset(("bytes",)),
            )
            res = None
            if bound_ok and manifest is not None:
                try:
                    res = estimated_transmission(manifest)
                except (ParseError, ValueError, TypeError):
                    res = None
            if not bound_ok or res is None or res.get("estimated_transmission_percent") is None:
                return {
                    "target": {"radio_id": radio.radio_id, "epoch_valid": False, "source_conflict": True,
                               "observed_at": radio.observed_at, "overlap_ratio": item.get("overlap_ratio"),
                               "active_traffic": item.get("active_traffic"), "airtime_method": "estimated",
                               "field_validated": False, "source": "attested-estimated-tx-v2"},
                    "peers": peers,
                }
            return {
                "target": {"radio_id": radio.radio_id, "epoch_valid": True, "source_conflict": False,
                           "observed_at": res["interval_end"], "overlap_ratio": item.get("overlap_ratio"),
                           "active_traffic": item.get("active_traffic"), "airtime_method": "estimated",
                           "field_validated": True, "airtime_percent": res["estimated_transmission_percent"],
                           "source": "attested-estimated-tx-v2"},
                "peers": peers,
            }
        if kind == "indirect":
            if not approval.permits(snapshot.field_tag, "rf01_indirect", radio.observed_at, now_int):
                return _retract_payload("rf01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
            pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                ap_binding=ap_binding, radio_num=radio_num,
                expected_generator_kinds=("ap", "wlc"), target_scope="client",
                expected_units=frozenset(("frames", "bytes", "events", "us", "ms", "ns")),
            )
            obs_at = pair["interval_end"] if (bound_ok and pair is not None) else radio.observed_at
            return {
                "target": {
                    "radio_id": radio.radio_id, "epoch_valid": bound_ok, "source_conflict": not bound_ok,
                    "observed_at": obs_at, "overlap_ratio": item.get("overlap_ratio"),
                    "active_traffic": item.get("active_traffic"), "airtime_method": "indirect",
                    **_provenance(approval, "indirect-activity", bound_ok),
                    "indirect_cohort_aligned": item.get("indirect_cohort_aligned") is True,
                    "indirect_cohort_reason": item.get("indirect_cohort_reason"),
                    "indirect_evidence_confirmed": item.get("indirect_evidence_confirmed") is True,
                    "indirect_dominant_tx": item.get("indirect_dominant_tx") is True,
                    "indirect_frame_share": item.get("indirect_frame_share"),
                },
                "peers": peers,
            }
        return None

    def _resolve_rf02(self, item, *, radio, snapshot, approval, now_int, ap_binding, radio_num):
        if not approval.permits(snapshot.field_tag, "rf02", radio.observed_at, now_int):
            return _retract_payload("rf02", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
        pair, bound_ok, _reasons = _validate_bound_epoch_pair(
            item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
            ap_binding=ap_binding, radio_num=radio_num,
            expected_generator_kinds=("ap", "wlc"), target_scope="client",
            expected_units=frozenset(("frames", "bytes", "events", "us", "ms", "ns")),
        )
        epoch_ok = bound_ok and bool(item.get("epoch_valid", True))
        source_conflict = (not bound_ok) or bool(item.get("source_conflict", False))
        obs_at = pair["interval_end"] if (bound_ok and pair is not None) else radio.observed_at
        method = item.get("evidence_method", "indirect")
        if method not in ("measured", "estimated", "indirect"):
            method = "indirect"
        return {
            "target": {
                "radio_id": radio.radio_id, "epoch_valid": epoch_ok, "source_conflict": source_conflict,
                "observed_at": obs_at, "overlap_ratio": item.get("overlap_ratio"),
                "sustained_low_rate": item.get("sustained_low_rate") is True,
                "active_traffic": item.get("active_traffic") is True,
                "evidence_method": method,
                "indirect_cohort_aligned": item.get("indirect_cohort_aligned") if method == "indirect" else None,
                "indirect_cohort_reason": item.get("indirect_cohort_reason") if method == "indirect" else None,
                "indirect_frame_share": item.get("indirect_frame_share") if method == "indirect" else None,
                "occupancy_or_indirect_confirmed": item.get("occupancy_or_indirect_confirmed") is True,
                **_provenance(approval, "rf02", epoch_ok and not source_conflict),
            },
            "peers": item.get("peers") or [],
        }

    def _resolve_rf07(self, raw, *, radio, snapshot, approval, neighbor_views, neighbor_invalidation, now_int):
        if not ("rf07" in approval.domains and getattr(radio, "valid", False) and (
            (isinstance(radio.interference, (int, float)) and not isinstance(radio.interference, bool) and radio.interference >= 30)
            or (isinstance(radio.noise, (int, float)) and not isinstance(radio.noise, bool) and radio.noise > -80)
        )):
            return None
        nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int, invalidation=neighbor_invalidation)
        rf07_meta = raw.get("rf07") if isinstance(raw.get("rf07"), dict) else {}
        if not approval.permits(snapshot.field_tag, "rf07", radio.observed_at, now_int):
            return None
        valid = not approval.tag.startswith("auto:") or (
            nb["state"] == "observed_disjoint" and rf07_meta.get("overlap_ratio") is not None)
        return {
            "radio_id": radio.radio_id,
            "observed_at": radio.observed_at,
            "overlap_ratio": rf07_meta.get("overlap_ratio"),
            "epoch_valid": bool(getattr(radio, "epoch", None)),
            "source_conflict": bool(rf07_meta.get("source_conflict", False)),
            **_provenance(approval, "rf-and-neighbors", valid),
            "interference": radio.interference,
            "noise": radio.noise,
            "neighbor_state": nb["state"],
            "neighbor_checked": nb["checked"],
            "neighbor_truncated": nb["truncated"],
            "wifi_neighbor_explained": nb["explained"],
            "evidence_method": rf07_meta.get("evidence_method", "indirect"),
        }

    def _resolve_rf08(self, item, *, radio, snapshot, approval, d03_obs, now_int, ap_binding, radio_num):
        if not approval.permits(snapshot.field_tag, "rf08", radio.observed_at, now_int):
            return _retract_payload("rf08", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
        pair, bound_ok, reasons = _validate_bound_epoch_pair(
            item.get("counter_pair"), radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
            ap_binding=ap_binding, radio_num=radio_num,
            expected_generator_kinds=("ap",), target_scope="radio",
            expected_units=frozenset(("frames",)), expected_metrics=RF08_ALLOWED_COUNTERS,
        )
        boundary_hint = None
        if (bound_ok and d03_obs is not None
                and d03_obs.get("previous_received_at") == pair["interval_start"]
                and d03_obs["received_at"] == pair["interval_end"]):
            boundary_hint = d03_obs.get("counter_boundary_hint")
        boundary_observed = boundary_hint in ("reported_decrease", "reported_reset_increase")
        origin = _provenance(approval, "rf08", bound_ok and not boundary_observed)
        if pair is None:
            return {
                "prev": {"radio_id": radio.radio_id, "counter_verified": False, **origin},
                "curr": {"radio_id": radio.radio_id, "counter_verified": False, **origin},
            }
        if not bound_ok or boundary_observed:
            return {
                "prev": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "prev", **origin},
                "curr": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": "changed",
                         "counter_reset_or_decrease": boundary_observed or "counter_decrease" in reasons,
                         "counter_boundary_hint": boundary_hint, **origin},
            }
        delta_frames = int(pair["conditional_delta_decimal"])
        ep_tag = f"{pair['model']}:{snapshot.field_connection}"
        return {
            "prev": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": ep_tag,
                     **origin, "observed_at": pair["interval_start"], "mgmt_frames": 0},
            "curr": {"radio_id": radio.radio_id, "counter_verified": True, "epoch": ep_tag,
                     **origin, "observed_at": pair["interval_end"],
                     "overlap_ratio": item.get("overlap_ratio"), "mgmt_frames": delta_frames,
                     "excessive_confirmed": item.get("excessive_confirmed") is True,
                     "method": item.get("method", "indirect")},
        }

    def _resolve_ap01(self, item, *, radio, snapshot, approval, d03_obs, now_int, ap_binding, radio_num):
        if not approval.permits(snapshot.field_tag, "ap01", radio.observed_at, now_int):
            return _retract_payload("ap01", radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
        if d03_obs is None:
            return None
        deltas = {}
        epoch_ok = True
        source_conflict = False
        pair_window = None
        for field_name, pair_key, exp_units, exp_metrics in AP01_PAIR_SPECS:
            if item.get(pair_key) is None:
                continue
            pair, bound_ok, _reasons = _validate_bound_epoch_pair(
                item[pair_key], radio=radio, snapshot=snapshot, approval=approval, now_int=now_int,
                ap_binding=ap_binding, radio_num=radio_num,
                expected_generator_kinds=("ap",), target_scope="radio",
                expected_units=exp_units, expected_metrics=exp_metrics,
                expected_interval_end=d03_obs["received_at"],
            )
            if not bound_ok or pair is None:
                epoch_ok = False
                source_conflict = True
                break
            win = (pair["interval_start"], pair["interval_end"])
            if pair_window is None:
                pair_window = win
            elif pair_window != win:
                epoch_ok = False
                source_conflict = True
                break
            deltas[field_name] = int(pair["conditional_delta_decimal"])
        return {
            "radio_id": radio.radio_id,
            "requested_radio": d03_obs["requested_radio"],
            "observed_at": pair_window[1] if (epoch_ok and pair_window is not None) else None,
            "overlap_ratio": item.get("overlap_ratio"),
            "epoch_valid": epoch_ok and bool(deltas),
            "counter_epoch_verified": epoch_ok and bool(deltas),
            "source_conflict": source_conflict,
            **_provenance(approval, "d03-radio-stats", epoch_ok and bool(deltas)),
            "evidence_method": item.get("evidence_method", "estimated"),
            **deltas,
        }

    def _resolve_ap02(self, raw, *, radio, snapshot, approval, d07_obs, now_int, ap_binding):
        if not ("ap02" in approval.domains and d07_obs is not None and ap_binding is not None):
            return None
        approved_ports = approval.uplink_ports.get((radio.ap_name, ap_binding))
        ap02_meta = raw.get("ap02") if isinstance(raw.get("ap02"), dict) else {}
        if not (approved_ports and approval.permits(snapshot.field_tag, "ap02", d07_obs["received_at"], now_int)):
            return None
        uplink_rows = [p for p in d07_obs.get("ports", ()) if p.get("port") in approved_ports]
        oper_down = any(p.get("admin") == "enabled" and p.get("oper") == "down" for p in uplink_rows)
        half_duplex = any(p.get("admin") == "enabled" and p.get("oper") == "up"
                          and p.get("duplex") == "half" for p in uplink_rows)
        ctx_changed = any(p.get("counter_boundary_hint") == "reported_port_context_changed" for p in uplink_rows)
        cnt_dec = any(p.get("counter_boundary_hint") == "reported_decrease" for p in uplink_rows)
        return {
            "radio_id": radio.radio_id,
            "observed_at": d07_obs["received_at"],
            "overlap_ratio": ap02_meta.get("overlap_ratio"),
            "epoch_valid": d07_obs["connection"] == snapshot.field_connection,
            "source_conflict": bool(ap02_meta.get("source_conflict", False)),
            "physical_uplink_verified": bool(uplink_rows) and not approval.tag.startswith("auto:"),
            "physical_uplink_mapped": bool(uplink_rows),
            **_provenance(approval, "d07-ap-port", bool(uplink_rows)),
            "oper_down": oper_down,
            "duplex_mismatch_or_half": half_duplex,
            "speed_degraded": ap02_meta.get("speed_degraded") is True,
            "port_context_changed": ctx_changed,
            "counter_decrease": cnt_dec,
            "evidence_method": ap02_meta.get("evidence_method", "indirect"),
        }

    def resolve(self, radio, quality, *, snapshot=None, detail_frame=None, worker=None,
                neighbor_views=None, neighbor_invalidation=None, now=None):
        """Resolve and validate approved normalized cause inputs for one Radio risk sample."""
        if not isinstance(quality, dict) or quality.get("status") not in ("DETECTED", "PERSISTENT"):
            return {}
        now_int = int(now) if now is not None else int(time.time())
        self.check_manifest_revocation(now_int)
        inc_key = (quality.get("incident_id"), radio.observed_at)
        prior_domains = set(self._active_domains.get(inc_key, ()))
        approval = self.approvals.get(radio.controller)
        approval_ok = bool(
            approval is not None
            and snapshot is not None
            and snapshot.controller == radio.controller
            and snapshot.field_tag == approval.radio_tag
            and now_int < (snapshot.field_until or 0)
            and approval.approved_at <= radio.observed_at <= now_int < approval.valid_until
        )
        if not approval_ok:
            if not prior_domains:
                return {}
            self._active_domains.pop(inc_key, None)
            return {
                k: _retract_payload(k, radio.radio_id, approval_valid=False, observed_at=radio.observed_at)
                for k in sorted(prior_domains)
            }

        ap_binding, radio_num = _physical_radio_identity(radio)
        d03_obs, d07_obs = _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int)

        raw = {}
        if self.collector_adapter is not None:
            adapted = self.collector_adapter.collect(
                radio, quality, snapshot, d03_obs, d07_obs, neighbor_views, approval, now_int
            )
            if isinstance(adapted, dict):
                raw.update(adapted)
        # An automatic policy only describes the bound collector's own observations.
        if self.measurement_source is not None and not approval.tag.startswith("auto:"):
            supplied = self.measurement_source(radio, quality, snapshot, detail_frame, neighbor_views, now_int)
            if isinstance(supplied, dict):
                raw.update(supplied)

        out = {}
        if isinstance(raw.get("rf01"), dict):
            rf01 = self._resolve_rf01(raw["rf01"], radio=radio, snapshot=snapshot, approval=approval,
                                      now_int=now_int, ap_binding=ap_binding, radio_num=radio_num)
            if rf01 is not None:
                out["rf01"] = rf01
        if isinstance(raw.get("rf02"), dict):
            out["rf02"] = self._resolve_rf02(raw["rf02"], radio=radio, snapshot=snapshot, approval=approval,
                                             now_int=now_int, ap_binding=ap_binding, radio_num=radio_num)
        rf07 = self._resolve_rf07(raw, radio=radio, snapshot=snapshot, approval=approval,
                                  neighbor_views=neighbor_views, neighbor_invalidation=neighbor_invalidation, now_int=now_int)
        if rf07 is not None:
            out["rf07"] = rf07
        if isinstance(raw.get("rf08"), dict):
            out["rf08"] = self._resolve_rf08(raw["rf08"], radio=radio, snapshot=snapshot, approval=approval,
                                             d03_obs=d03_obs, now_int=now_int, ap_binding=ap_binding, radio_num=radio_num)
        if isinstance(raw.get("ap01"), dict):
            ap01 = self._resolve_ap01(raw["ap01"], radio=radio, snapshot=snapshot, approval=approval,
                                      d03_obs=d03_obs, now_int=now_int, ap_binding=ap_binding, radio_num=radio_num)
            if ap01 is not None:
                out["ap01"] = ap01
        ap02 = self._resolve_ap02(raw, radio=radio, snapshot=snapshot, approval=approval,
                                  d07_obs=d07_obs, now_int=now_int, ap_binding=ap_binding)
        if ap02 is not None:
            out["ap02"] = ap02

        # Retract any previously active domain whose measurement or validated observation disappeared.
        for missing_key in sorted(prior_domains - set(out)):
            code = missing_key.upper()
            still_approved = self.permits_code(radio.controller, snapshot.field_tag, code, radio.observed_at, now_int)
            out[missing_key] = _retract_payload(missing_key, radio.radio_id, approval_valid=still_approved, observed_at=None)

        if out:
            self._active_domains.pop(inc_key, None)
            self._active_domains[inc_key] = set(out)
            if len(self._active_domains) > 512:
                oldest = next(iter(self._active_domains))
                del self._active_domains[oldest]
        else:
            self._active_domains.pop(inc_key, None)
        return out
