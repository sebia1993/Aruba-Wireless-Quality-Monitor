"""Public facade for approved AWQM cause candidate evaluators, normalization, and attested inputs.

Decomposed into cohesive submodules while preserving all public and internal symbols:
- ``cause_rules``: individual rule evaluators (RF01, RF02, RF07, RF08, AP01, AP02) & ``combine_candidates``
- ``cause_inputs``: shared input normalization & time-window alignment (``normalize_collection_inputs``)
- ``cause_attestation``: approval manifest loader, epoch-pair validators & ``ServiceCauseInputAdapter``
- ``cause_provider``: ``AttestedCauseInputProvider``
"""
from .cause_attestation import (
    AP01_PAIR_SPECS,
    CAUSE_INPUT_CONTRACT,
    CAUSE_INPUT_DOMAIN_CHECKS,
    RF08_ALLOWED_COUNTERS,
    CauseInputApproval,
    ServiceCauseInputAdapter,
    _CODE_TO_DOMAINS,
    _as_dict_obj,
    _as_json_str,
    _build_epoch_pair,
    _interval_overlap_ratio,
    _live_port_speed,
    _matches_physical_ap,
    _port_speed_targets,
    _retract_payload,
    _validate_bound_epoch_pair,
    load_cause_input_approvals,
)
from .cause_inputs import (
    _extract_validated_detail,
    _inspect_neighbor_view,
    _physical_radio_identity,
    normalize_collection_inputs,
)
from .cause_provider import AttestedCauseInputProvider
from .cause_rules import (
    CAUSE_LABELS,
    CONFIDENCE_RANK,
    MAX_TIME_DIFF_SECONDS,
    MIN_COMPARABLE_PEERS,
    MIN_HEALTH_DROP_PP,
    MIN_OVERLAP_RATIO,
    MIN_RETRY_INCREASE_PP,
    _cap_confidence,
    _check_window,
    _peer_impact,
    _withheld,
    combine_candidates,
    evaluate_ap01,
    evaluate_ap02,
    evaluate_rf01,
    evaluate_rf02,
    evaluate_rf07,
    evaluate_rf08,
)

__all__ = [
    "AP01_PAIR_SPECS",
    "AttestedCauseInputProvider",
    "CAUSE_INPUT_CONTRACT",
    "CAUSE_INPUT_DOMAIN_CHECKS",
    "CAUSE_LABELS",
    "CONFIDENCE_RANK",
    "CauseInputApproval",
    "MAX_TIME_DIFF_SECONDS",
    "MIN_COMPARABLE_PEERS",
    "MIN_HEALTH_DROP_PP",
    "MIN_OVERLAP_RATIO",
    "MIN_RETRY_INCREASE_PP",
    "RF08_ALLOWED_COUNTERS",
    "ServiceCauseInputAdapter",
    "combine_candidates",
    "evaluate_ap01",
    "evaluate_ap02",
    "evaluate_rf01",
    "evaluate_rf02",
    "evaluate_rf07",
    "evaluate_rf08",
    "load_cause_input_approvals",
    "normalize_collection_inputs",
]
