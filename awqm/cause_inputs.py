"""Shared input normalization and time-window/context alignment for cause candidate evaluation."""
from .ap_detail_target import binding_from_physical_id
from .cause_rules import MAX_TIME_DIFF_SECONDS


def _physical_radio_identity(radio):
    """Extract canonical (ap_binding, physical_radio_id) strictly from physical ap_id/radio_id."""
    ap_id = getattr(radio, "ap_id", None)
    radio_id = getattr(radio, "radio_id", None)
    if not isinstance(ap_id, str) or not isinstance(radio_id, str):
        return None, None
    try:
        ap_binding = binding_from_physical_id(ap_id)
    except Exception:
        return None, None
    prefix = ap_id + ":"
    if not radio_id.startswith(prefix):
        return None, None
    suffix = radio_id[len(prefix):]
    if suffix not in ("0", "1", "2"):
        return None, None
    return ap_binding, int(suffix)


def _inspect_neighbor_view(radio, snapshot, neighbor_views, now, *, invalidation=None):
    """Validate LiveNeighbors.publish() view structure without fabricating overlap or absence."""
    nv = (neighbor_views or {}).get(radio.radio_id) if isinstance(neighbor_views, dict) else None
    required = {"radio_at", "context", "observed_at", "until", "truncated", "rows"}
    if not isinstance(nv, dict) or not required.issubset(nv):
        if invalidation == "expired_or_stale":
            return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
        if invalidation == "context_mismatch":
            return {"state": "context_mismatch", "checked": False, "explained": None, "truncated": False}
        return {"state": "unobserved", "checked": False, "explained": None, "truncated": False}
    radio_at = nv["radio_at"]
    context = nv["context"]
    obs_at = nv["observed_at"]
    until = nv["until"]
    truncated = nv["truncated"]
    rows = nv["rows"]
    if type(truncated) is not bool or not isinstance(rows, list):
        return {"state": "unobserved", "checked": False, "explained": None, "truncated": False}
    if (type(radio_at) is not int or radio_at != radio.observed_at
            or snapshot is None or not isinstance(context, str)
            or not getattr(snapshot, "field_connection", None)
            or context != snapshot.field_connection):
        return {"state": "context_mismatch", "checked": False, "explained": None, "truncated": False}
    if (now is None or type(obs_at) is not int or type(until) is not int
            or now >= until or not 0 <= now - obs_at <= 180
            or abs(obs_at - radio.observed_at) > MAX_TIME_DIFF_SECONDS):
        return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
    # Uncalibrated channel overlap cannot establish or exclude a Wi-Fi explanation.
    matches = [row for row in rows if isinstance(row, dict) and row.get("candidate") in ("RF05", "RF06")]
    if any(row.get("confidence") == "medium" for row in matches):
        return {"state": "observed_wifi_explained", "checked": True, "explained": True, "truncated": truncated}
    if matches:
        return {"state": "observed_ambiguous", "checked": True, "explained": None, "truncated": truncated}
    if truncated:
        return {"state": "observed_truncated", "checked": True, "explained": None, "truncated": True}
    if not rows:
        return {"state": "observed_empty", "checked": True, "explained": False, "truncated": False}
    if any(isinstance(row, dict) and row.get("reason") in ("stale_neighbor_evidence", "target_attestation_expired")
           for row in rows):
        return {"state": "expired_or_stale", "checked": False, "explained": None, "truncated": False}
    # Any unmapped, context-changed, congestion-ended, or non-disjoint Wi-Fi neighbor row
    # prevents claiming "no Wi-Fi neighbor explains the interference".
    for row in rows:
        if (not isinstance(row, dict) or row.get("relation") != "disjoint"
                or row.get("reason") in ("neighbor_not_mapped_or_attested", "target_context_changed",
                                         "target_congestion_not_current")):
            return {"state": "observed_ambiguous", "checked": True, "explained": None, "truncated": False}
    return {"state": "observed_disjoint", "checked": True, "explained": False, "truncated": False}


def _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int):
    """Return exact validated (d03_obs, d07_obs) for this physical AP & Radio or (None, None)."""
    ap_binding, radio_num = _physical_radio_identity(radio)
    if ap_binding is None or radio_num is None or snapshot is None or now_int is None:
        return None, None
    if snapshot.controller != radio.controller or not snapshot.field_connection or not snapshot.field_tag:
        return None, None
    if now_int >= (snapshot.field_until or 0):
        return None, None
    max_radio = 360 if getattr(snapshot, "field_profile", "safe") == "safe" else 90
    if not 0 <= now_int - radio.observed_at <= max_radio:
        return None, None
    frame = detail_frame
    if frame is None and worker is not None and hasattr(worker, "validated_detail_frame"):
        frame = worker.validated_detail_frame(now_int, blocking=False)
    if (not isinstance(frame, dict)
            or frame.get("controller") != radio.controller
            or frame.get("connection") != snapshot.field_connection
            or frame.get("radio_tag") != snapshot.field_tag):
        return None, None

    d03_obs = None
    d03_map = frame.get("d03")
    if isinstance(d03_map, dict):
        cand = d03_map.get((radio.ap_name, ap_binding, radio_num))
        if (isinstance(cand, dict)
                and cand.get("ap_name") == radio.ap_name
                and cand.get("ap_binding") == ap_binding
                and cand.get("requested_radio") == radio_num
                and cand.get("connection") == snapshot.field_connection
                and cand.get("radio_tag") == snapshot.field_tag
                and type(cand.get("approved_until")) is int and now_int < cand["approved_until"]
                and type(cand.get("received_at")) is int and 0 <= now_int - cand["received_at"] <= 120):
            d03_obs = cand

    d07_obs = None
    d07_map = frame.get("d07")
    if isinstance(d07_map, dict):
        cand = d07_map.get((radio.ap_name, ap_binding))
        if (isinstance(cand, dict)
                and cand.get("ap_name") == radio.ap_name
                and cand.get("ap_binding") == ap_binding
                and cand.get("connection") == snapshot.field_connection
                and cand.get("radio_tag") == snapshot.field_tag
                and type(cand.get("approved_until")) is int and now_int < cand["approved_until"]
                and type(cand.get("received_at")) is int and 0 <= now_int - cand["received_at"] <= 120):
            d07_obs = cand

    return d03_obs, d07_obs


def normalize_collection_inputs(radio, quality, *, snapshot=None, worker=None, detail_frame=None,
                                neighbor_views=None, neighbor_invalidation=None, now=None, attested_inputs=None):
    """Adapt real collection outputs into the approved normalized cause contract.

    Reuses RadioStats/ApPorts context/freshness validation and LiveNeighbors.publish()
    structure. Never matches D03/D07 by AP name alone, never fabricates overlap_ratio
    or Counter Epoch, never treats unknown port state as Down, and never activates
    unverified field semantics.
    """
    out = {}
    if not isinstance(quality, dict) or quality.get("status") not in ("DETECTED", "PERSISTENT"):
        return out
    now_int = int(now) if now is not None else None

    # 1. RF07 adapter from live Radio metrics + validated LiveNeighbors.publish() view
    if getattr(radio, "valid", False) and (
        (isinstance(radio.interference, (int, float)) and not isinstance(radio.interference, bool) and radio.interference >= 30)
        or (isinstance(radio.noise, (int, float)) and not isinstance(radio.noise, bool) and radio.noise > -80)
    ):
        nb = _inspect_neighbor_view(radio, snapshot, neighbor_views, now_int, invalidation=neighbor_invalidation)
        out["rf07"] = {
            "radio_id": radio.radio_id,
            "observed_at": radio.observed_at,
            "overlap_ratio": None,  # Never fabricate 1.0 from neighbor scan presence alone
            "epoch_valid": bool(getattr(radio, "epoch", None)),
            "source_conflict": False,
            "field_validated": False,  # Field attestation required before live RF07 scoring
            "interference": radio.interference,
            "noise": radio.noise,
            "neighbor_state": nb["state"],
            "neighbor_checked": nb["checked"],
            "neighbor_truncated": nb["truncated"],
            "wifi_neighbor_explained": nb["explained"],
            "source": "live-rf-and-neighbors",
        }

    # 2. Validated D03/D07 observations (exact physical AP, exact Radio, same generation, fresh, approved)
    d03_obs, d07_obs = _extract_validated_detail(radio, snapshot, detail_frame, worker, now_int)
    if d03_obs is not None:
        out["ap01"] = {
            "radio_id": radio.radio_id,
            "requested_radio": d03_obs["requested_radio"],
            "observed_at": d03_obs["received_at"],
            "overlap_ratio": None,  # Sample time & counter epoch not yet field-verified
            "epoch_valid": False,
            "counter_epoch_verified": False,
            "source_conflict": False,
            "field_validated": False,
            "counter_boundary_hint": d03_obs.get("counter_boundary_hint", "not_assessed"),
            "source": "d03-radio-stats",
        }

    if d07_obs is not None:
        # Unconfirmed physical uplink ports MUST NOT be treated as uplink failures,
        # and unknown/missing port oper status MUST NEVER be interpreted as Down.
        out["ap02"] = {
            "radio_id": radio.radio_id,
            "observed_at": d07_obs["received_at"],
            "overlap_ratio": None,  # Sample time not yet field-verified
            "epoch_valid": False,
            "source_conflict": False,
            "physical_uplink_verified": False,
            "field_validated": False,
            "oper_down": False,
            "duplex_mismatch_or_half": False,
            "speed_degraded": False,
            "port_context_changed": False,
            "counter_decrease": False,
            "source": "d07-ap-port",
        }

    # 3. Overlay explicitly validated outputs resolved by AttestedCauseInputProvider
    if isinstance(attested_inputs, dict):
        for key in ("rf01", "rf02", "rf07", "rf08", "ap01", "ap02"):
            if key in attested_inputs and attested_inputs[key] is not None:
                out[key] = attested_inputs[key]
    return out
