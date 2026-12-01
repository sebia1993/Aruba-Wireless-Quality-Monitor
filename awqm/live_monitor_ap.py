"""D06 protected selected AP monitored-AP summary, never raw BSSID/ESSID disclosure."""
from copy import deepcopy

from .live_ap_ports import _load_selected_approvals
from .live_rf_summary import RFSummary
from .monitor_ap_list import COMMAND

CONTRACT = "aos8-monitor-ap-list-v1"
CHECKS = frozenset(("documented_aos89_layout", "ap_name_target_scope",
                    "wired_identity_and_active_anchor", "switch_ip_owner",
                    "read_only_permission", "selected_monitor_investigation"))
INTERVAL = 180
MAX_AP_TYPES = 16


def load_monitor_approvals(cfg, radios, now=None):
    return _load_selected_approvals(cfg, radios, now,
                                    "config/monitor-ap-validation.json", CONTRACT, CHECKS)


class MonitorApList(RFSummary):
    """Reuse selected physical AP + RF anomaly preflight with separate approval.

    Raw neighbor BSSIDs and ESSIDs are never retained or projected into admin
    operations views; only bounded categorical counts and raw SNR maxima are kept.
    """
    command = COMMAND
    interval = INTERVAL

    def record(self, target, context, received, result):
        by_band = {}
        by_ap_type = {}
        non_transmitted = 0
        max_curr_snr = None
        max_avg_snr = None
        for row in result["rows"]:
            band = row["band"]
            by_band[band] = by_band.get(band, 0) + 1
            ap_type = row["ap_type_raw"]
            by_ap_type[ap_type] = by_ap_type.get(ap_type, 0) + 1
            if row["non_transmitted_reported"]:
                non_transmitted += 1
            curr_snr = row["curr_snr_raw"]
            if max_curr_snr is None or curr_snr > max_curr_snr:
                max_curr_snr = curr_snr
            avg_snr = row["avg_snr_raw"]
            if max_avg_snr is None or avg_snr > max_avg_snr:
                max_avg_snr = avg_snr
        top_types = dict(sorted(by_ap_type.items(), key=lambda x: (-x[1], x[0]))[:MAX_AP_TYPES])
        self.records[target] = (context, received, {
            "parser_contract": result["parser_contract"],
            "row_count": result["row_count"],
            "reported_count_matched": result["reported_count_matched"],
            "target_echo_matched": result["target_echo_matched"],
            "by_band": by_band,
            "by_ap_type": top_types,
            "ap_type_truncated": len(by_ap_type) > len(top_types),
            "non_transmitted_count": non_transmitted,
            "max_curr_snr_raw": None if max_curr_snr is None else str(max_curr_snr),
            "max_avg_snr_raw": None if max_avg_snr is None else str(max_avg_snr),
        })

    def project(self, worker, key, now):
        self._prune_unapproved()
        rows = []
        for target in self.approval.targets:
            record = self.records.get(target)
            if not record:
                continue
            if (COMMAND in worker.detail_disabled or self.context(worker, target, key, now) != record[0]
                    or not 0 <= now-record[1] <= INTERVAL):
                self.records.pop(target, None)
                continue
            rows.append({"ap_name": target[0], "received_at": record[1],
                         **deepcopy(record[2]), "field_validated": False,
                         "observer_identity_verified": False,
                         "source_wlc_verified": False,
                         "sample_time_verified": False,
                         "rf_coverage_verified": False,
                         "interference_cause_verified": False,
                         "service_impact_verified": False})
        return {"configured": True, "selected_count": len(self.approval.targets),
                "rows": rows, "field_validated": False}
