"""D06 protected selected AP monitored-AP summary, never raw BSSID/ESSID disclosure."""
from copy import deepcopy
import hmac
import secrets

from .external_bssid import rank_external_candidates

from .live_ap_ports import _load_selected_approvals
from .live_rf_summary import RFSummary
from .monitor_ap_list import COMMAND

CONTRACT = "aos8-monitor-ap-list-v1"
CHECKS = frozenset(("documented_aos89_layout", "ap_name_target_scope",
                    "wired_identity_and_active_anchor", "switch_ip_owner",
                    "read_only_permission", "selected_monitor_investigation"))
INTERVAL = 180
MAX_AP_TYPES = 16
RADIO = "show ap radio-summary"
PAIR_WINDOW = 90  # Same freshness bound used by the protected RF trigger.
REPEAT_WINDOW = 2 * INTERVAL
CANDIDATE_FIELDS = ("ap_type", "band", "channel", "width_mhz", "relationship",
                    "overlap_mhz", "curr_snr", "avg_snr", "idle_ticks", "freshness")


def load_monitor_approvals(cfg, radios, now=None):
    return _load_selected_approvals(cfg, radios, now,
                                    "config/monitor-ap-validation.json", CONTRACT, CHECKS)


class MonitorApList(RFSummary):
    """Snapshot neighbor evidence on receipt, under the existing selected AP gate."""
    command = COMMAND
    interval = INTERVAL

    def __init__(self, approval):
        super().__init__(approval)
        self._alias_key = secrets.token_bytes(32)
        self._last_survey = {}
        self._previous_survey = None

    def begin(self, target, monotonic):
        # An unsuccessful attempt breaks the chain for this AP.
        self._previous_survey = self._last_survey.pop(target, None)
        super().begin(target, monotonic)

    def clear(self):
        super().clear()
        self._alias_key = secrets.token_bytes(32)
        self._previous_survey = None
        self._last_survey.clear()

    def _known_bssids(self, worker, now, observations):
        """Collect only positive site-wide matches to BSSIDs in this one survey.

        A worker replaces frozen Reading objects on publication. Hold its reading,
        inspect the completed data without locking another transport, then check
        that the same read and session are still current before accepting matches.
        A valid empty BSS table counts for coverage; associations alone do not.
        """
        peers = worker.identity_peers or (worker,)
        wanted = {row["bssid"] for row in observations}
        known = set()
        covered = 0
        for peer in peers:
            session, generation = peer.session, peer.generation
            if session is None or peer.blocked or peer.maintenance_requested or peer.schedule.paused:
                continue
            for command, age in (("show ap bss-table", 330), ("show ap association", 90)):
                reading = peer.latest.get(command)
                if (reading is None or peer.outcomes.get(command) is not reading
                        or reading.status != "success" or reading.generation != generation
                        or not 0 <= now - reading.observed_at <= age
                        or not self.approval.permits(worker.field_approval.tag, reading.observed_at, now)):
                    continue
                # Parsing normalizes BSSIDs to lowercase. Stop when no candidates
                # remain, while still counting subsequent peers with BSS coverage.
                hits = set()
                if len(known) < len(wanted):
                    remaining = len(wanted) - len(known)
                    for row in reading.data:
                        bssid = row["bssid"]
                        if bssid in wanted and bssid not in known and (
                                command == "show ap bss-table" or row["active"]):
                            hits.add(bssid)
                            if len(hits) == remaining:
                                break
                if (peer.session is not session or peer.generation != generation or peer.blocked
                        or peer.maintenance_requested or peer.schedule.paused
                        or peer.latest.get(command) is not reading or peer.outcomes.get(command) is not reading):
                    continue
                known.update(hits)
                if command == "show ap bss-table":
                    covered += 1
        return known, covered, len(peers)

    @staticmethod
    def _airtime(worker, target, radio, key, radio_at, received):
        """Return only a near-in-time, already collected matching D03 or D04 reading."""
        rid, band, channel, _ = radio
        for source, path, detail_target in (("D03", worker.radio_stats, (*target, rid)),
                                             ("D04", worker.rf_summary, target)):
            if path is None or path.command in worker.detail_disabled:
                continue
            record = path.records.get(detail_target)
            if not record:
                continue
            context, at, payload = record
            if (not 0 <= received - at <= PAIR_WINDOW or abs(radio_at - at) > PAIR_WINDOW
                    or path.context(worker, detail_target, key, received) != context):
                continue
            if source == "D03":
                percentages = payload["radio_percentages"]
                tx, rx = (percentages["tx_beacon_interval_percent"],
                          percentages["rx_beacon_interval_percent"])
            else:
                match = next((row for row in payload["channels"] if row["matches_trigger"] is True
                              and row["reported_band"] == band and row["channel"] == channel), None)
                if not match or not match["utilization"]:
                    continue
                tx, rx = match["utilization"]["tx"], match["utilization"]["rx"]
            if tx is not None or rx is not None:
                return (tx, rx, at, source), (detail_target, context)
        return (None, None, None, None), None

    def record_observation(self, worker, target, context, received, result, key):
        rf = worker.latest[RADIO]
        rows = {(r["band"], r["channel"]): r for r in rf.data
                if r["name"] == target[0] and r["ip"] == context[1] and r["service"]}
        active = next(a for a in worker.latest["show ap active details"].data if a["name"] == target[0])
        slots = {s["radio_id"]: s for s in active["radios"]}
        known, covered_wlcs, expected_wlcs = self._known_bssids(worker, received, result["rows"])
        previous, self._previous_survey = self._previous_survey, None
        previous_candidates = {}
        if (previous and previous[0] == context and 0 < received - previous[1] <= REPEAT_WINDOW
                and previous[2] < rf.observed_at):
            previous_candidates = previous[3]

        trigger_radios, current_ids, sources = [], {}, {}
        for trigger in context[2]:
            rid, band, channel, mode = trigger
            current = rows[(band, channel)]
            width = current["width"] if current["width"] == slots[rid]["width"] else None
            token = mode.rsplit(":", 1)[-1].rstrip("*")
            secondary = token[-1:] if width == 40 and token.endswith(("+", "-")) else None
            ranked = rank_external_candidates(result["rows"], band=band, channel=channel, width=width,
                                              secondary=secondary, managed_bssids=known)
            candidates = []
            seen = set()
            geometry = (rid, width, secondary)
            previous_matches = previous_candidates.get(geometry, ())
            for row in ranked["candidates"]:
                alias = hmac.digest(self._alias_key, row["bssid"].encode("ascii"), "sha256").hex()[:16]
                current_tick = row["freshness"] == "current_tick"
                match = (alias, row["channel"], row["width_mhz"], row["relationship"])
                if current_tick:
                    seen.add(match)
                candidates.append({**{k: row[k] for k in CANDIDATE_FIELDS}, "candidate_id": alias,
                                   "previous_match": current_tick and match in previous_matches})
            (tx, rx, detail_at, source), grant = self._airtime(worker, target, trigger, key, rf.observed_at, received)
            current_ids[geometry] = seen
            if grant is not None:
                sources[rid] = grant
            trigger_radios.append({
                "radio_id": rid, "band": band, "channel": channel, "width_mhz": width,
                "radio_received_at": rf.observed_at, "utilization_pct": current["utilization"],
                "interference_pct": current["interference"], "noise_dbm": current["noise"],
                "tx_pct": tx, "rx_pct": rx, "rf_detail_received_at": detail_at, "rf_detail_source": source,
                "target_valid": ranked["target_valid"], "summary": ranked["summary"],
                "candidate_count": ranked["candidate_count"] if ranked["target_valid"] else None,
                "limit": ranked["limit"], "candidates": candidates,
                "infrastructure_inventory_available": covered_wlcs > 0,
                "inventory_wlc_count": covered_wlcs, "inventory_expected_wlcs": expected_wlcs,
            })
        self._last_survey[target] = (context, received, rf.observed_at, current_ids)
        self.records[target] = (context, received, {
            **self._summary(result), "trigger_radios": trigger_radios}, sources)

    @staticmethod
    def _summary(result):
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
        return {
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
        }

    def project(self, worker, key, now):
        self._prune_unapproved(self._last_survey)
        rows = []
        for target in self.approval.targets:
            prior, record = self._last_survey.get(target), self.records.get(target)
            if not prior and not record:
                continue
            current = None if COMMAND in worker.detail_disabled else self.context(worker, target, key, now)
            if prior and (current != prior[0] or not 0 <= now - prior[1] <= REPEAT_WINDOW):
                self._last_survey.pop(target, None)
            if not record:
                continue
            if current != record[0] or not 0 <= now - record[1] <= INTERVAL:
                self.records.pop(target, None)
                continue
            evidence = deepcopy(record[2])
            for radio in evidence["trigger_radios"]:
                grant = record[3].get(radio["radio_id"])
                if grant is None:
                    continue
                detail_target, source_context = grant
                path = worker.radio_stats if radio["rf_detail_source"] == "D03" else worker.rf_summary
                if (path is None or path.command in worker.detail_disabled or detail_target not in path.records
                        or not 0 <= now - radio["rf_detail_received_at"] <= path.interval
                        or path.context(worker, detail_target, key, now) != source_context):
                    for name in ("tx_pct", "rx_pct", "rf_detail_received_at", "rf_detail_source"):
                        radio[name] = None
            rows.append({"ap_name": target[0], "received_at": record[1],
                         **evidence, "field_validated": False,
                         "observer_identity_verified": False,
                         "source_wlc_verified": False,
                         "sample_time_verified": False,
                         "rf_coverage_verified": False,
                         "interference_cause_verified": False,
                         "service_impact_verified": False})
        return {"configured": True, "selected_count": len(self.approval.targets),
                "rows": rows, "field_validated": False}
