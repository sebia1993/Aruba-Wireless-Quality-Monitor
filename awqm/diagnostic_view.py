"""Bounded, read-only view of field-unvalidated Radio observations.

The writer publishes snapshots; browser refresh does not trigger SSH. Radio
identifiers contain wired MACs internally and are replaced by opaque tokens.
No client MAC, username, SSID or raw CLI data is included in this interface.
"""
import hashlib,hmac,secrets,re,sqlite3,ipaddress
from time import monotonic, sleep
from copy import deepcopy
from collections import defaultdict
from threading import RLock
from .observation_list import ap_search_terms, matches_ap, observed_page
from .reporting import csv_report,html_report,WINDOWS,timestamp
from .search_filters import ap_name_matcher, maintenance_id, maintenance_ids, band_matches, validate_filters, matches, query_channel
from .cluster_transition_archive import history_page as cl02_history_page
from .selected_history import (COMMAND_IDS, MAX_DISCLOSURE_DAYS, MAX_TIMESTAMP,
                               receipt_summary, validate_disclosure_days)
from .radio_observation_status import (
    MAX_UNIDENTIFIED_REFERENCES, RADIO_COMMAND,
    build_radio_observation_summary,
    classify_radio_row,
    evaluate_controller_radio_status,
    evaluate_display_freshness,
    evaluate_publication_status,
)
from .client_count_aggregation import evaluate_client_count_view
from .radio_attention import evaluate_radio_observation_attention, reference_severity_rank, UTILIZATION_DANGER, UTILIZATION_WATCH
from .model import number
from .overview_inventory import OverviewInventory
from .operator_hourly_rf import OperatorHourlyRF, _level
from .operator_daily_clients import OperatorDailyClients
from .operator_ap_weekly_stability import RFStabilityWeek
from .long_history_cache import HistoryAnalysisBusy, LongHistoryCache, comparison_window
from .previous_rf_reference import compare_previous_rf
from .weekly_rf_heatmap import weekly_heatmap_window
from .weekly_rf_comparison import weekly_comparison_windows
from .operator_rf_episodes import OperatorRadioDuration, OperatorRFContinuity, OperatorRFEpisodes
from .ap_incident_review import RadioReviewFrames

# The live merger assigns site:wired-MAC and appends the physical Radio ID.
# Never group legacy or malformed identities by display name or IP.
_AP_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.ASCII)
# Retain the established dashboard band order for dual-band APs. This is
# presentation order only, not Radio identity, capability or quality ranking.
_BAND_ORDER = {"5GHz": 0, "2.4GHz": 1, "6GHz": 2}
OBSERVATION_METRIC_SORTS = tuple(key + suffix for key in ("utilization", "interference", "clients")
                                 for suffix in ("", "_asc"))
_HISTORY_READ_LOCK_WAIT_SECONDS = 0.35
_HISTORY_PENDING_WAIT_SECONDS = 2.0
_POLICY_STATES = frozenset(("NORMAL", "WATCH", "DETECTED", "PERSISTENT",
                            "RECOVERING", "RESOLVED", "UNKNOWN"))

def _quality_visible(row, stale, now):
    return (not stale and row["freshness"]=="observed"
            and (row.get("approval_until") or 0)>now)

def operator_rf_delta(current, previous):
    """Return only material differences; a missing measurement never means zero."""
    delta = {}
    for name, new, old in zip(("utilization", "clients"), current, previous):
        if new is None or old is None:
            continue
        change = round(new - old, 6)
        if abs(change) >= 10:
            delta[name] = change
    return delta or None


def operator_rf_prior_normal(current, previous, previous_at, older=None, older_at=None):
    """For a new zero or material adjacent move, disclose only an in-range observed reference."""
    delta = operator_rf_delta(current, previous) or {}
    out = {}
    for i, (metric, cutoff) in enumerate((("utilization", UTILIZATION_WATCH), ("clients", 40))):
        new, old = current[i], previous[i]
        if new is None or old is None or (metric not in delta and not (new == 0 and old > 0)):
            continue
        for sample, at in ((previous, previous_at), (older, older_at)):
            if sample is not None and at is not None and sample[i] is not None and 0 <= sample[i] < cutoff:
                out[metric] = {"value": sample[i], "observed_at": at}
                break
    return out or None


def operator_rf_trend(oldest, previous, current):
    """Use only three comparable measurements; a reversal is not flat."""
    out = {}
    for metric, a, b, c in zip(("utilization", "clients"), oldest, previous, current):
        if any(x is None for x in (a, b, c)):
            continue
        if a == b == c:
            out[metric] = "flat"
        elif a <= b <= c:
            out[metric] = "up"
        elif a >= b >= c:
            out[metric] = "down"
    return out or None


def _physical_ap(row):
    ap, radio = row.get("ap_id"), row.get("radio_id")
    if (isinstance(ap,str) and _AP_ID.fullmatch(ap) and isinstance(radio,str)
            and radio.startswith(ap+":") and re.fullmatch(r"[0-9]+",radio[len(ap)+1:],re.ASCII)):
        return ap
    return None

class DiagnosticView:
    def __init__(self,store,clock,key=None,incidents=None,association_history=None,
                 selected_history=None, selected_controllers=(),
                 selected_disclosure_days=MAX_DISCLOSURE_DAYS):
        if store.mode!="diagnostic":raise ValueError("diagnostic store required")
        self.store=store;self.clock=clock;self.key=key or secrets.token_bytes(32)
        self.lock=RLock();self.rows=[];self.index={};self.meta={};self.incidents=incidents;self.association_history=association_history;self.client_rows=[];self.client_enabled=False;self.station_controllers=None;self.neighbor_views={};self.neighbor_enabled=False
        self._operator_rf_frames={};self._operator_rf_comparisons={}
        self._operator_channel_frames={}
        self._operator_rf_older={};self._operator_rf_trends={}
        self.operator_hourly_rf=OperatorHourlyRF();self._hourly_rf_watermarks={}
        self.operator_daily_clients=OperatorDailyClients()
        self.operator_stability_rf=RFStabilityWeek()
        self.operator_daily_peak_epoch=0
        self._previous_rf_cache=LongHistoryCache()
        self._weekly_rf_cache=LongHistoryCache()
        self._previous_rf_publication_floor=-1
        self.hourly_rf_service_exclusions=frozenset()
        self.operator_rf_episodes=OperatorRFEpisodes();self.operator_rf_continuity=OperatorRFContinuity()
        self.operator_radio_duration=OperatorRadioDuration()
        self.incident_radio_review=RadioReviewFrames()
        # Request-local scoped copies share this bounded, in-memory cache and lock.
        self.investigation_snapshots = {}
        self.publication_revision=0;self.ap_index={};self.inventory_filters={}
        self._radio_scores = {}
        self._ap_owner_refs={}
        self.overview_inventory = OverviewInventory()
        self._ap_area_loss_refs=()
        self.radio_observation=None;self.client_count_state=None;self.pending_writes_blocked=False
        self._desktop_ap_clients={}
        self.registered_controllers=tuple(dict.fromkeys(selected_controllers))
        self.last_cluster_links={}
        self.last_cluster_timing={}
        self.last_cluster_load={"ap":None,"client":None}
        self.active_ap_fallback=None
        if selected_history is not None and selected_history.store is not store:
            raise ValueError("selected history store mismatch")
        self.selected_history=selected_history
        self.selected_controllers=frozenset(selected_controllers)
        self.selected_disclosure_days=validate_disclosure_days(selected_disclosure_days)
    def token(self,radio_id):
        return hmac.new(self.key,radio_id.encode("utf-8"),hashlib.sha256).hexdigest()[:32]
    def resolve_radio(self,token):
        with self.lock:
            radio_id=self.index.get(token)
            if radio_id is None:return None
            row=next((r for r in self.rows if r["id"]==token),None)
            label=f"{row['ap_name']} · {row['band']}" if row else token[:16]
            return radio_id,label
    def radio_present(self,radio_id):
        with self.lock:
            return self.token(radio_id) in self.index
    def publish(self,result,current=(),available=True,quality=None,client_views=(),client_enabled=False,neighbor_views=None,neighbor_enabled=False,anchor_views=None,inventory_claims=None,station_controllers=None,*,ap_owner_site="",ap_owner_references=(),
                ap_area_loss_references=(), overview_inventory_workers=None, desktop_ap_clients=None, regular_connections=None):
        now=int(self.clock())
        with self.lock:
            self.inventory_filters={}
            # An in-flight scoped_view may still score its retained rows.
            # Give each publication its own cache, including after a failed write.
            self._radio_scores = {}
            self.pending_writes_blocked=False
            self._desktop_ap_clients={}
            if available:
                candidate_hashes = (frozenset(rid for _, _, proof in desktop_ap_clients.values() for rid, _ in proof)
                                    if desktop_ap_clients else frozenset())
                snapshot=self.store.snapshot(radio_hashes_for=candidate_hashes) if candidate_hashes else self.store.snapshot()
                if snapshot["pending_writes"]:
                    # A multi-file write has not completed. Do not publish a new
                    # coherent view or treat prior observations as current.
                    self.rows=[dict(r,freshness="stale_or_unconfirmed") for r in self.rows]
                    self.pending_writes_blocked=True
                    available=False
                current=set(current) if available else set()
                excluded_aps=set(result.get("wips_ap_ids") or ())
                rows=[];index={};ap_index={}
                for r in snapshot["radios"]:
                    if r["source"]!="aos8-cli-unvalidated":continue
                    physical=_physical_ap(r)
                    # Pre-upgrade records lack a model. Keep them on disk,
                    # but do not project currently identified WIPS history.
                    if physical in excluded_aps:continue
                    token=self.token(r["radio_id"])
                    index[token]=r["radio_id"]
                    if physical is not None:ap_index[token]=physical
                    live=(r["radio_id"],r["observed_at"]) in current
                    q=(quality or {}).get(r["radio_id"],{})
                    approved=bool(live and q.get("observed_at")==r["observed_at"] and now<q.get("valid_until",0))
                    observed=approved and q.get("scope")=="aos8_observed_radio"
                    if approved and physical and inventory_claims:
                        key=(r["controller"],physical.split(":",1)[1],r["ap_name"],r["band"],r["channel"],r["observed_at"])
                        claim=inventory_claims.get(key)
                        if claim and claim[3]==q.get("approval") and now<claim[2]:
                            addr,group,until,_=claim
                            self.inventory_filters[token]=(self.token("inventory-ip\0"+addr),
                                self.token("inventory-group\0"+group) if group else None,min(until,q["valid_until"]))
                    rows.append(dict(id=token,ap_name=r["ap_name"],controller=r["controller"],band=r["band"],
                        channel=r["channel"],utilization=r["utilization"],interference=r["interference"],
                        clients=r["clients"] if type(r["clients"]) is int and r["clients"]>=0 else None,
                        **({"client_count_basis": r["client_count_basis"]} if
                           r.get("client_count_basis") in ("radio_summary", "active_fallback", "provenance_unavailable") else {}),
                        noise=r["noise"],observed_at=r["observed_at"],
                        freshness="observed" if live else "stale_or_unconfirmed",
                        quality="aos8_observed" if observed else "local_operator_attested" if approved else "unvalidated",
                        quality_score=q.get("score") if approved else None,
                        risk_status=q.get("status") if approved else "UNKNOWN",
                        approval=q.get("approval") if approved and not observed else None,
                        approval_until=q.get("valid_until") if approved else None,
                        incident_id=q.get("incident_id") if approved else None,
                        ap_anchor=deepcopy((anchor_views or {}).get(r["radio_id"])) if live else None))
                if available:
                    # Public list/search ordering must not depend on the private
                    # identity format or a name-to-physical-ID migration.
                    # Keep a deterministic tie-breaker for duplicate AP names
                    # and multiple Radio observations; never merge them.
                    rows.sort(key=lambda r:(r["ap_name"].casefold(),r["controller"].casefold(),
                                            _BAND_ORDER.get(r["band"],3),r["band"],
                                            str(r["channel"]),r["id"]))
                    self._advance_operator_rf(
                        result, now, rows, ap_index, index, snapshot["radios"],
                    )
                    self._capture_operator_hourly(result, now, rows, ap_index)
                    self._capture_operator_episodes(result, rows)
                    self.rows=rows;self.index=index;self.ap_index=ap_index
                    if candidate_hashes:
                        expected = {}
                        for token, ap in ap_index.items():
                            expected.setdefault(ap,set()).add(index[token])
                        hashes = snapshot.get("radio_hashes",{})
                        for ap, (controller, summary, proof) in desktop_ap_clients.items():
                            stamp = summary[3]
                            if (0 <= now-stamp <= 150 and expected.get(ap) == {rid for rid,_ in proof}
                                    and all((rid,stamp) in current and hashes.get(rid) == digest
                                            for rid,digest in proof)):
                                self._desktop_ap_clients[ap] = (controller, summary)
            else:
                self.rows=[dict(r,freshness="stale_or_unconfirmed") for r in self.rows]
            if not available:
                self._operator_channel_frames={}
                self._operator_rf_frames={}
                self._operator_rf_comparisons={}
                self._operator_rf_older={};self._operator_rf_trends={}
                self.operator_rf_episodes.retain(set())
                self.operator_rf_continuity.retain(())
                self.operator_radio_duration.retain(())
                self.incident_radio_review.retain(())
            self._ap_owner_refs = {
                f"{ap_owner_site}:{mac}": (before, after, stamp)
                for mac, before, after, stamp in ap_owner_references
                if 0 <= now - stamp < 86400
            } if available and not result.get("paused") and ap_owner_site else {}
            self._ap_area_loss_refs = (tuple(ap_area_loss_references)
                                       if available and not result.get("paused") else ())
            if regular_connections is not None or hasattr(self, "regular_connections"):
                from .regular_connections import ConnectionSnapshot
                inventory = regular_connections if available and not result.get("paused") else None
                self.regular_connections = self.overview_inventory = inventory or ConnectionSnapshot()
            else:
                self.overview_inventory.refresh(
                    (overview_inventory_workers or {}) if available and not result.get("paused") else {}, now,
                )
            self.neighbor_enabled=bool(neighbor_enabled)
            self.neighbor_views=dict(neighbor_views or {}) if available else {}
            self.client_enabled=bool(client_enabled)
            self.station_controllers=None if station_controllers is None else frozenset(station_controllers)
            self.client_rows=[dict(r) for r in client_views] if available else []
            if "radio_observation" in result:
                self.radio_observation=deepcopy(result["radio_observation"])
            elif available:
                self.radio_observation=None
            if "client_count" in result:
                self.client_count_state=deepcopy(result["client_count"])
            elif available:
                self.client_count_state=None
            # Preserve stable registered controller order and last confirmed cluster links
            # across stale/paused cycles without disguising them as currently confirmed.
            self.active_ap_fallback=(
                deepcopy(result["active_ap_fallback"])
                if available and isinstance(result.get("active_ap_fallback"),dict)
                else None
            )
            cluster_in=result.get("cluster") if available else None
            if isinstance(cluster_in,dict):
                c_load=cluster_in.get("load")
                if isinstance(c_load,dict):
                    for kind in ("ap","client"):
                        l_entry=c_load.get(kind)
                        if not isinstance(l_entry,dict):continue
                        l_status=l_entry.get("status")
                        has_rows=bool(l_entry.get("rows")) or any(
                            isinstance(g,dict) and g.get("rows") for g in (l_entry.get("groups") or ())
                        )
                        if l_status in ("single_source","crosschecked","multi_cluster") and has_rows:
                            snap={k:deepcopy(v) for k,v in l_entry.items() if k not in ("last_valid","command_diagnostics")}
                            self.last_cluster_load[kind]=snap
                        elif isinstance(l_entry.get("last_valid"),dict):
                            lv=l_entry["last_valid"]
                            prev_lv=self.last_cluster_load.get(kind)
                            lv_at=lv.get("observed_at")
                            prev_at=prev_lv.get("observed_at") if isinstance(prev_lv,dict) else None
                            if prev_lv is None or (isinstance(lv_at,(int,float)) and (prev_at is None or lv_at>=prev_at)):
                                self.last_cluster_load[kind]={k:deepcopy(v) for k,v in lv.items() if k not in ("stale","command_diagnostics")}
                c_nodes=cluster_in.get("nodes") or ()
                if c_nodes:
                    ordered=tuple(dict.fromkeys(n["controller"] for n in c_nodes if isinstance(n,dict) and n.get("controller")))
                    if ordered:
                        self.registered_controllers=ordered
                for n in c_nodes:
                    if not isinstance(n,dict) or not n.get("controller"):continue
                    cid=n["controller"]
                    prev_t=dict(self.last_cluster_timing.get(cid) or {})
                    ct=n.get("collection_timing") or {}
                    if ct.get("last_success_at") is not None:
                        prev_t["last_success_at"]=max(ct["last_success_at"], prev_t.get("last_success_at", ct["last_success_at"]))
                    m_ok=n.get("last_membership_success_at") or n.get("observed_at")
                    if m_ok is not None:
                        prev_t["last_membership_success_at"]=max(m_ok, prev_t.get("last_membership_success_at", m_ok))
                    if prev_t:
                        self.last_cluster_timing[cid]=prev_t
                lh=cluster_in.get("link_history")
                if isinstance(lh,list):
                    for entry in lh:
                        if not isinstance(entry,dict):continue
                        a,b=entry.get("from"),entry.get("to")
                        at=entry.get("last_confirmed_at")
                        if isinstance(a,str) and isinstance(b,str) and a!=b and isinstance(at,(int,float)):
                            key=(min(a,b),max(a,b))
                            prev_l=self.last_cluster_links.get(key)
                            if prev_l is None or at>=prev_l["last_confirmed_at"]:
                                self.last_cluster_links[key]={"from":key[0],"to":key[1],"link":entry.get("link"),"last_confirmed_at":at}
                else:
                    # Fallback for legacy cluster fixtures publishing nodes+links without link_history.
                    node_map={n["controller"]:n for n in c_nodes if isinstance(n,dict) and n.get("controller")}
                    dir_links={(l["from"],l["to"]):l for l in (cluster_in.get("links") or ())
                               if isinstance(l,dict) and l.get("from") in node_map and l.get("to") in node_map and l.get("state")=="CONNECTED"}
                    for (a,b),fwd in dir_links.items():
                        if a>=b or (b,a) not in dir_links:continue
                        na,nb=node_map[a],node_map[b]
                        if na.get("state")!="connected_observed" or nb.get("state")!="connected_observed":continue
                        times=[na.get("observed_at"),nb.get("observed_at"),fwd.get("observed_at"),dir_links[(b,a)].get("observed_at")]
                        if all(isinstance(t,(int,float)) and 0<=now-t<=120 for t in times) and max(times)-min(times)<=30:
                            at=min(times)
                            prev_l=self.last_cluster_links.get((a,b))
                            if prev_l is None or at>=prev_l["last_confirmed_at"]:
                                self.last_cluster_links[(a,b)]={"from":a,"to":b,"link":fwd.get("link") or dir_links[(b,a)].get("link"),"last_confirmed_at":at}
            elif not self.registered_controllers:
                if isinstance(self.client_count_state,dict) and self.client_count_state.get("controllers"):
                    self.registered_controllers=tuple(sorted(self.client_count_state["controllers"]))
                elif isinstance(self.radio_observation,dict) and self.radio_observation.get("controllers"):
                    self.registered_controllers=tuple(sorted(self.radio_observation["controllers"]))
            self.meta={"published_at":now,"field_validated":False,"mode":"diagnostic",
                "coherent_controllers":result.get("coherent_controllers"),
                "expected_controllers":result.get("expected_controllers"),
                "mapped_radios":result.get("mapped_radios"),
                "active_clients":result.get("active_clients"),
                "association_coverage":result.get("association_coverage"),
                "unresolved_radios":result.get("unresolved_radios"),
                "client_conflicts":result.get("client_conflicts"),
                "storage_error":result.get("storage_error"),"cluster":result.get("cluster") if available else None,
                "paused":bool(result.get("paused")),"operations":result.get("operations"),
                "available":bool(available),"quality_scope":"current_radio_quality"}
            self.operator_daily_clients.ingest(now,self.registered_controllers,
                result.get("client_count"),self.meta,pending_writes=self.pending_writes_blocked)
            self.publication_revision+=1
    def reset_operator_daily_peaks(self):
        """Forget memory-only summaries when the owning device scope changes."""
        with self.lock:
            self._operator_channel_frames={}
            self.operator_daily_peak_epoch+=1
            self._previous_rf_publication_floor=self.publication_revision
            self._previous_rf_cache.clear()
            self._weekly_rf_cache.clear()
            self.operator_daily_clients.reset()
            self.operator_hourly_rf.reset()
            self.operator_stability_rf.clear()
            self._hourly_rf_watermarks.clear()

    def _capture_operator_hourly(self, result, now, rows, ap_index):
        """Account for a committed collection frame once, not once per UI read."""
        if result.get("paused") or result.get("storage_error"):
            return
        raw = (result.get("radio_observation") or {}).get("controllers") or {}
        if "wips_ap_ids" in result:
            self.hourly_rf_service_exclusions = frozenset(
                maintenance_id(self, ap) for ap in result["wips_ap_ids"] or ()
            )
        fresh = {}
        self._hourly_rf_watermarks = {k: v for k,v in self._hourly_rf_watermarks.items() if k in raw}
        for slot, info in raw.items():
            pipeline = info.get("pipeline") or {}
            cmd = (pipeline.get("commands") or {}).get(RADIO_COMMAND) or {}
            at = info.get("last_db_commit_at")
            generation = pipeline.get("generation")
            watermark = (pipeline.get("radio_worker_instance"), generation, at)
            if (info.get("strict_fresh") and info.get("db_status") == "committed"
                    and pipeline.get("connected") and not pipeline.get("paused") and not pipeline.get("maintenance")
                    and not pipeline.get("blocked") and cmd.get("status") == "success"
                    and RADIO_COMMAND not in (pipeline.get("disabled") or ())
                    and type(at) is int and 0 <= at <= now
                    and at == cmd.get("last_success_at")
                    and not (cmd.get("protection_skip_reason")
                             and (cmd.get("protection_skip_at") or now) >= at)
                    and type(generation) is int and generation > 0
                    and generation == cmd.get("last_success_generation")
                    and watermark != self._hourly_rf_watermarks.get(slot)):
                fresh[slot] = at
                self._hourly_rf_watermarks[slot] = watermark
        if fresh:
            self.operator_hourly_rf.ingest(now, (
                (maintenance_id(self, ap_index[r["id"]]), r) for r in rows
                if r["id"] in ap_index and r["freshness"] == "observed"
                and r["observed_at"] == fresh.get(r["controller"])
            ))

    @staticmethod
    def _channel_frame(previous, owner, at, measurements, now, delayed):
        """Carry missing channel values only within one verified Radio identity.

        The existing committed frame supplies the rows. Hold only missing fields,
        never consult unscoped history and do not extend the RF comparison window.
        """
        held = {}
        if previous and previous["owner"] == owner and previous["at"] <= at:
            if at == previous["at"]:
                delayed = delayed or previous["delayed"]
            for token, (ap, context, value, _, _) in measurements.items():
                if value is not None:
                    continue
                old = previous["rows"].get(token)
                if (not old or old[:2] != (ap, context) or type(context[1]) is not int
                        or context[1] <= 0 or context[2] is None):
                    continue
                retained = previous["held"].get(token)
                if retained is None and old[2] is not None:
                    retained = (previous["at"], old[2])
                if retained is not None:
                    stamp, prior = retained
                    held[token] = (stamp, prior if 0 <= now-stamp < 180 else None)
        return {"owner": owner, "at": at, "rows": measurements, "held": held, "delayed": delayed}

    def _advance_operator_rf(self, result, now, rows, ap_index, index, snapshots):
        """Keep at most three in-memory committed frames per controller. Never read history on row paint."""
        if result.get("paused") or result.get("storage_error"):
            self._operator_channel_frames={}
            self._operator_rf_frames={}
            self._operator_rf_comparisons={}
            self._operator_rf_older={};self._operator_rf_trends={}
            return
        raw = (result.get("radio_observation") or {}).get("controllers") or {}
        epochs = {r["radio_id"]: r.get("epoch") for r in snapshots}
        by_controller = defaultdict(dict)
        for row in rows:
            ap = ap_index.get(row["id"])
            source = raw.get(row["controller"]) or {}
            if ap is None or row["observed_at"] != source.get("last_db_commit_at"):
                continue
            channel = row["channel"]
            context = (row["band"], channel, epochs.get(index.get(row["id"])))
            by_controller[row["controller"]][row["id"]] = (
                ap, context, number(row["utilization"], 0, 100), row["clients"], _level(row))
        frames, comparisons, older_frames, trends = {}, {}, {}, {}
        channel_frames = {}
        for slot, info in raw.items():
            pipeline = info.get("pipeline") or {}
            command = (pipeline.get("commands") or {}).get(RADIO_COMMAND) or {}
            old, previous = self._operator_rf_frames.get(slot, (None, None))
            older = self._operator_rf_older.get(slot)
            at = command.get("last_success_at")
            generation = pipeline.get("generation")
            instance = pipeline.get("radio_worker_instance")
            interval = number(command.get("sample_interval"), 1, 3600)
            measurements = by_controller[slot]
            skip_at = command.get("protection_skip_at")
            if (instance and type(generation) is int and generation > 0
                    and generation == command.get("last_success_generation")
                    and type(at) is int and 0 < at <= now and at == info.get("last_db_commit_at")
                    and info.get("db_status") != "commit_failed" and not pipeline.get("blocked")
                    and not pipeline.get("paused") and not pipeline.get("maintenance")
                    and RADIO_COMMAND not in (pipeline.get("disabled") or ())
                    and command.get("status") in ("success", "transport_error", "worker_error", "partial", "parse_error")):
                fresh, _, _ = evaluate_display_freshness(
                    at, now, scheduled_interval=command.get("scheduled_interval"),
                    mode=pipeline.get("mode", "safe"), next_due_at=command.get("next_due_at"))
                channel_frames[slot] = self._channel_frame(
                    self._operator_channel_frames.get(slot), (instance, generation), at, measurements, now,
                    not fresh or command.get("status") != "success" or not pipeline.get("connected"))
            if (not pipeline.get("connected") or pipeline.get("blocked") or pipeline.get("paused")
                    or pipeline.get("maintenance") or RADIO_COMMAND in (pipeline.get("disabled") or ())
                    or command.get("status") != "success" or type(at) is not int or at <= 0
                    or not instance or type(generation) is not int or generation < 1
                    or generation != command.get("last_success_generation")
                    or at != info.get("last_db_commit_at") or info.get("db_status") == "commit_failed"
                    or info.get("unidentified_count") or interval is None or not 0 <= now-at <= interval+30
                    or (command.get("protection_skip_reason") and (skip_at is None or skip_at >= at))):
                continue
            if not info.get("strict_fresh") and (old is None or at != old[0]):
                continue
            if info.get("strict_fresh") and (info.get("db_status") != "committed"
                                              or len(measurements) != info.get("identified_count")
                                              or len(measurements) != info.get("raw_service_count")):
                continue
            frame = (at, (instance, generation), interval, measurements)
            if old == frame:
                pass  # A repeated publication is not a new observation.
            elif (old and at > old[0] and command.get("previous_success_at") == old[0]
                    and frame[1:3] == old[1:3] and interval/2 <= at-old[0] <= interval*1.5):
                older, previous = previous, old
            else:
                older = previous = None
            frames[slot] = (frame, previous)
            if previous is None:
                continue
            older_groups = defaultdict(set)
            current_groups, previous_groups = defaultdict(set), defaultdict(set)
            for token, (ap, context, *_values) in measurements.items():
                current_groups[(ap, context[0])].add(token)
                current_groups[(ap, None)].add(token)
            for token, (ap, context, *_values) in previous[3].items():
                previous_groups[(ap, context[0])].add(token)
                previous_groups[(ap, None)].add(token)
            if older is not None:
                older_frames[slot] = older
                for token, (ap, context, *_values) in older[3].items():
                    older_groups[(ap, context[0])].add(token)
                    older_groups[(ap, None)].add(token)
            for token, (ap, context, utilization, clients, level) in measurements.items():
                before = previous[3].get(token)
                band, channel, epoch = context
                if (before is None or before[:2] != (ap, context) or band not in _BAND_ORDER
                        or type(channel) is not int or channel < 1 or epoch is None):
                    continue
                cohort = (current_groups[(ap, band)] == previous_groups[(ap, band)])
                comparisons[token] = (before[2:4], cohort, previous[0],
                                      current_groups[(ap, None)] == previous_groups[(ap, None)],
                                      (before[4], level))
                first = older[3].get(token) if older is not None else None
                if first is not None and first[:2] == (ap, context):
                    band_stable = cohort and current_groups[(ap, band)] == older_groups[(ap, band)]
                    ap_stable = current_groups[(ap, None)] == previous_groups[(ap, None)] == older_groups[(ap, None)]
                    trends[token] = (first[2:4], before[2:4], band_stable, ap_stable, older[0])
        self._operator_channel_frames=channel_frames
        self._operator_rf_frames=frames
        self._operator_rf_comparisons=comparisons
        self._operator_rf_older=older_frames
        self._operator_rf_trends=trends

    def _capture_operator_episodes(self, result, rows):
        """Use the same consecutive committed frames as the reference deltas."""
        episodes = self.operator_rf_episodes
        frames = self._operator_rf_frames
        episodes.retain(frames.keys())
        self.operator_rf_continuity.retain(frames.keys())
        self.operator_radio_duration.retain(frames.keys())
        self.incident_radio_review.retain(frames.keys())
        if self.selected_controllers:
            self.operator_stability_rf.retain(self.selected_controllers)
        raw = (result.get("radio_observation") or {}).get("controllers") or {}
        fresh = {slot for slot, (frame, _) in frames.items()
                 if (raw.get(slot) or {}).get("strict_fresh")
                 and frame[0] > episodes.frames.get(slot, (0, {}))[0]}
        if not fresh:
            return
        grouped = defaultdict(lambda: defaultdict(list))
        duration_rows = defaultdict(dict)
        review_rows = defaultdict(dict)
        stability_rows = defaultdict(lambda: defaultdict(list))
        for row in rows:
            slot = row["controller"]
            if slot not in fresh or row["freshness"] != "observed":
                continue
            frame = frames[slot][0]
            if row["observed_at"] != frame[0] or row["id"] not in frame[3]:
                continue
            ap, context, utilization, *_ = frame[3][row["id"]]
            if ap is not None and maintenance_id(self, ap) not in self.hourly_rf_service_exclusions:
                stability_rows[slot][ap].append((row["id"],row["band"],row["ap_name"],utilization))
            if (ap is not None and row["band"] in ("5GHz", "2.4GHz")
                    and maintenance_id(self, ap) not in self.hourly_rf_service_exclusions):
                level = _level(row)
                grouped[slot][ap].append((row["id"], context, level, row["ap_name"]))
                band, channel, epoch = context
                if type(channel) is int and channel > 0 and epoch is not None:
                    review_rows[slot][row["id"]] = ((ap, band, channel, epoch), row)
                if level is not None and type(channel) is int and channel > 0 and epoch is not None:
                    reference = evaluate_radio_observation_attention(row, eligible=True)
                    triggers = {(t["metric"], t["level"]) for t in reference["triggers"]}
                    duration_rows[slot][row["id"]] = ((ap, band, channel, epoch), triggers)
        for slot in fresh:
            frame, previous = frames[slot]
            stability = {ap:(items[0][2],tuple(sorted((r[0],r[1]) for r in items)),
                             tuple(r[3] for r in items) if len({r[2] for r in items})==1 else ())
                         for ap,items in stability_rows[slot].items()}
            self.operator_stability_rf.observe(slot,frame[0],frame[1],stability)
            measured = {}
            for ap, items in grouped[slot].items():
                complete = (len({item[3] for item in items}) == 1 and
                            all(item[2] is not None and type(item[1][1]) is int
                                and item[1][1] > 0 and item[1][2] is not None for item in items))
                measured[ap] = (tuple(sorted((item[0], item[1]) for item in items)),
                                max(item[2] for item in items) if complete else None,
                                items[0][3], self.token("obs-ap\0" + ap))
            continuous = previous is not None and previous[0] == episodes.frames.get(slot, (0, {}))[0]
            episodes.advance(slot, frame[0], measured, continuous=continuous)
            self.operator_radio_duration.advance(
                slot, frame[0], duration_rows.get(slot, {}), previous[0] if continuous else None,
            )
            self.incident_radio_review.advance(
                slot, frame[0], review_rows.get(slot, {}), previous[0] if continuous else None,
            )
            self.operator_rf_continuity.advance(
                slot, frame[0], frame[2], measured, continuous=continuous,
                complete=sum(len(item[0]) for item in measured.values()) == len(frame[3]),
            )

    def _operator_rf_baseline(self, row, eligible):
        return self._operator_rf_comparisons.get(row["id"]) if eligible else None

    def _operator_rf_trend_basis(self, row, eligible):
        return self._operator_rf_trends.get(row["id"]) if eligible else None

    def operator_ack_key(self, item):
        slot, token, at = item["controller"], item["id"], item["observed_at"]
        revision = self.operator_radio_duration.acknowledgment_revision(slot, token, at, item["status"])
        frame = self._operator_rf_frames.get(slot, (None, None))[0]
        if revision is None or not frame or frame[0] != at or token not in frame[3]:
            return None
        return self.token(f"rf-ack\0{slot}\0{token}\0{frame[1]}\0{frame[3][token][1]}\0{revision}")

    def notification(self):
        with self.lock:
            at=self.meta.get("published_at");now=int(self.clock())
            return {"type":"publication","revision":self.publication_revision,
                    "available":bool(self.meta.get("available") and at is not None and 0<=now-at<=20)}
    def cluster_continuity(self):
        """Read-only snapshot of registered controllers and last confirmed links preserved across stale cycles."""
        with self.lock:
            return (
                self.registered_controllers,
                {k: dict(v) for k, v in self.last_cluster_links.items()},
                {k: dict(v) for k, v in self.last_cluster_timing.items()},
            )

    def cluster_load_context(self, now):
        """Return preserved last valid cluster loads and freshness-checked Active AP fallback."""
        with self.lock:
            last_loads = {k: deepcopy(v) for k, v in self.last_cluster_load.items()}
            live = bool(
                self.meta.get("available")
                and not self.meta.get("paused")
                and 0 <= now - self.meta.get("published_at", 0) <= 20
            )
            fallback = None
            if live and isinstance(self.active_ap_fallback, dict) and self.active_ap_fallback.get("available"):
                fb = deepcopy(self.active_ap_fallback)
                fresh_rows = [
                    r for r in (fb.get("rows") or ())
                    if isinstance(r.get("observed_at"), (int, float)) and 0 <= now - r["observed_at"] <= 150
                ]
                if fresh_rows:
                    if len(fresh_rows) != len(fb.get("rows") or ()):
                        fb["rows"] = fresh_rows
                        fb["coverage"] = len(fresh_rows)
                        fb["observed_controllers"] = [r["controller"] for r in fresh_rows]
                        fb["verified_active_total"] = None
                        fb["total_withheld_reason"] = "incomplete_coverage"
                        fb["active_spread"] = {"max": None, "min": None, "spread": None, "max_controllers": [], "min_controllers": []}
                        for r in fb["rows"]:
                            r["active_share_percent"] = None
                    fallback = fb
            return last_loads, fallback
    def _radio_observation_context(self, now, *, controller="", band="", query=""):
        """Evaluate publication, per-controller 9-state status, and bounded reference-only rows at read time."""
        pub_state=evaluate_publication_status(self.meta, now, pending_writes=self.pending_writes_blocked)
        ctrl_map={}
        raw_obs=self.radio_observation if isinstance(self.radio_observation, dict) else None
        if raw_obs is not None:
            for cname, info in sorted((raw_obs.get("controllers") or {}).items()):
                ctrl_map[cname]=evaluate_controller_radio_status(
                    cname,
                    info.get("pipeline"),
                    now=now,
                    strict_fresh=bool(info.get("strict_fresh")),
                    identified_count=int(info.get("identified_count") or 0),
                    unidentified_count=int(info.get("unidentified_count") or 0),
                    raw_service_count=int(info.get("raw_service_count") or 0),
                    identification_reason=info.get("identification_reason"),
                    db_status=info.get("db_status", "not_applicable"),
                    last_db_commit_at=info.get("last_db_commit_at"),
                    storage_error=self.meta.get("storage_error") or ("pending_writes" if self.pending_writes_blocked else None),
                    publication_state=pub_state,
                )
        if controller:
            ctrl_items=[ctrl_map[controller]] if controller in ctrl_map else []
            ctrl_basis="filtered_controllers"
        else:
            ctrl_items=[ctrl_map[k] for k in sorted(ctrl_map)]
            ctrl_basis="registered_controllers"
        # Reference-only unidentified rows are exposed only while publication is healthy,
        # never mixed into confirmed physical AP/Radio rows, Store, or QualityLedger.
        unidentified={"count":0,"basis":"raw_radio_summary_not_physically_identified","truncated":False,"rows":[]}
        if raw_obs is not None and pub_state["status"]=="ok":
            ref=raw_obs.get("unidentified_reference") or {}
            ref_rows=list(ref.get("rows") or ())
            if controller:
                ref_rows=[r for r in ref_rows if r.get("controller")==controller]
            if band:
                ref_rows=[r for r in ref_rows if band_matches(r.get("band"), band)]
            if query:
                channel_query=query_channel(query)
                terms, _ = ap_search_terms(query)
                ref_rows=[r for r in ref_rows if terms.matches(r.get("ap_name")) or (channel_query is not None and r.get("channel")==channel_query) or not terms.bulk and any(
                    query in str(r.get(k) if r.get(k) is not None else "").casefold()
                    for k in ("ap_name","controller","band","channel","identification_reason")
                )]
            filtered_out=bool(controller or band or query)
            total_ref=len(ref_rows) if filtered_out else int(ref.get("count", len(ref_rows)))
            unidentified={
                "count":total_ref,
                "basis":"raw_radio_summary_not_physically_identified",
                "truncated":bool(len(ref_rows)>MAX_UNIDENTIFIED_REFERENCES or (not filtered_out and ref.get("truncated"))),
                "rows":[dict(r) for r in ref_rows[:MAX_UNIDENTIFIED_REFERENCES]],
            }
        return pub_state, ctrl_map, ctrl_items, ctrl_basis, unidentified

    def page(self,query="",page=1,size=100,*,token=None,ap_radio_token=None,controller="",band="",freshness="",risk_status="",inventory_ip="",ap_group="",sort="",controller_scope=None,location_lookup=None,quick="",operator_summary=False,maintenance="",observed_order=""):
        validate_filters(controller,band)
        if sort not in ("", "name", "severity", *OBSERVATION_METRIC_SORTS):
            raise ValueError("invalid Radio ordering")
        if quick not in ("", "attention", "high_utilization"):
            raise ValueError("invalid Radio quick filter")
        paused_aps = maintenance_ids(maintenance)
        if not isinstance(freshness,str) or freshness not in ("","observed","stale_or_unconfirmed"):
            raise ValueError("invalid Radio freshness filter")
        if not isinstance(risk_status,str) or (risk_status and risk_status not in _POLICY_STATES):
            raise ValueError("invalid Radio policy status filter")
        terms, macs = ap_search_terms(query)
        if not 1<=page<=10000 or not 1<=size<=100:
            raise ValueError("invalid query")
        query=query.casefold()
        ap_matches=ap_name_matcher(query)
        channel_query=query_channel(query)
        ip_token=self.token("inventory-ip\0"+str(ipaddress.ip_address(inventory_ip))) if inventory_ip else None
        if not isinstance(ap_group,str) or len(ap_group)>128 or any(ord(c)<32 for c in ap_group):
            raise ValueError("invalid AP group")
        group_token=self.token("inventory-group\0"+ap_group) if ap_group else None
        with self.lock:
            meta=dict(self.meta);meta.pop("operations",None);now=int(self.clock())
            stale=not meta.get("available") or not 0<=now-meta.get("published_at",0)<=20
            pub_state,ctrl_map,ctrl_items,ctrl_basis,unidentified=self._radio_observation_context(
                now,controller=controller,band=band,query=query)
            if ap_radio_token is not None:
                physical=self.ap_index.get(ap_radio_token)
                rows=[r for r in self.rows if physical is not None and self.ap_index.get(r["id"])==physical]
            elif token is None:
                # Radios often share an AP name. Only reuse the name predicate
                # within this request, never identity, location or scope matches.
                name_hits = {}
                simple = terms.single_key if query.isascii() else ""
                def text_matches(r):
                    name = r["ap_name"]
                    hit = name_hits.get(name)
                    if hit is None:
                        if simple and name.isascii():
                            # For a single ASCII term, dashless matching includes
                            # literal and compact name matches without Unicode work.
                            hit = simple in name.casefold().replace("-", "")
                        else:
                            hit = terms.matches(name) or (not terms.bulk and (
                                query in name.casefold() or ap_matches(name)))
                        name_hits[name] = hit
                    if hit or (macs and matches_ap(terms, macs, (), self.ap_index.get(r["id"]))):
                        return True
                    if terms.bulk:
                        return False
                    if channel_query is not None and r["channel"]==channel_query:
                        return True
                    if (query in r["controller"].casefold() or query in str(r["band"]).casefold()
                            or query in str(r["channel"]).casefold() or query in r["id"].casefold()):
                        return True
                    if location_lookup is None:
                        return False
                    location=location_lookup(self.ap_index.get(r["id"]))
                    return bool(location and query in location.casefold())
                rows=[r for r in self.rows if text_matches(r)] if query else self.rows
            else:
                rows=[r for r in self.rows if r["id"]==token]
            if controller or band:
                rows=[r for r in rows if matches(r,controller,band)]
            if controller_scope is not None:
                rows=[r for r in rows if r["controller"] in controller_scope]
            if ip_token or group_token:
                eligible={token for token,(ip,group,until) in self.inventory_filters.items()
                          if not stale and now<until and (not ip_token or ip_token==ip)
                          and (not group_token or group_token==group)}
                rows=[r for r in rows if r["id"] in eligible]
            if freshness:
                # Match the same public freshness that will be returned, not
                # the cached value from an expired coordinator publication.
                # Filter before counts and pagination; do not infer AP Down.
                rows=[r for r in rows if
                      ("stale_or_unconfirmed" if stale else r["freshness"])==freshness]
            if risk_status:
                # Match the same expiry-masked state as the public response,
                # not a retained internal score or historical Incident state.
                rows=[r for r in rows if
                      (r["risk_status"] if _quality_visible(r,stale,now) else "UNKNOWN")==risk_status]
            all_classifications=[
                classify_radio_row(
                    r,
                    now=now,
                    strict_fresh=not stale and r["freshness"]=="observed",
                    publication_state=pub_state,
                    controller_state=ctrl_map.get(r["controller"]),
                    attested=_quality_visible(r,stale,now),
                )
                for r in rows
            ]
            hidden_ids = {
                r["id"] for r in rows if maintenance_id(self, self.ap_index.get(r["id"])) in paused_aps
            } if paused_aps else set()
            reference_by_id = {}
            summary = None
            if operator_summary or quick:
                pairs = []
                measured = 0
                visible_danger = visible_watch = 0
                for row, state in zip(rows, all_classifications):
                    eligible = not stale and bool(state["display_fresh"])
                    # Eligibility is time-sensitive. Share only the scalar score for
                    # the same published Radio, never response rows or user filters.
                    ref = self._radio_scores.get(row["id"]) if eligible else None
                    if ref is None:
                        ref = evaluate_radio_observation_attention(
                            row, eligible=eligible, unavailable_reason=state.get("observation_reason"))
                        if eligible:
                            self._radio_scores[row["id"]] = {k:ref[k] for k in ("status","candidate","evaluated")}
                    measured += ref["evaluated"]
                    utilization = number(row.get("utilization"), 0, 100) if eligible and quick=="high_utilization" else None
                    hidden = row["id"] in hidden_ids
                    if hidden and quick:
                        continue
                    if quick == "attention" and not ref["candidate"]:
                        continue
                    if quick == "high_utilization" and (utilization is None or utilization < UTILIZATION_DANGER):
                        continue
                    if quick:
                        pairs.append((row, state))
                    if sort == "severity":
                        reference_by_id[row["id"]] = ref
                    visible_danger += not hidden and ref["status"] == "danger"
                    visible_watch += not hidden and ref["status"] == "watch"
                if quick:
                    rows, all_classifications = zip(*pairs) if pairs else ([], [])
                summary = {"inventory": len(self.rows), "matched": len(rows),
                           "danger": visible_danger if measured else None,
                           "watch": visible_watch if measured else None,
                           "bands": sorted({r["band"] for r in self.rows if r["band"] in _BAND_ORDER},
                                           key=_BAND_ORDER.__getitem__),
                           "reference_only": True}
                if paused_aps:
                    summary["maintenance_radios"] = len(hidden_ids)
            if sort not in ("","name"):
                def rank(pair):
                    row, state = pair
                    if sort == "severity":
                        ref = reference_by_id.get(row["id"])
                        if ref is None:
                            ref = evaluate_radio_observation_attention(
                                row, eligible=not stale and bool(state["display_fresh"]),
                                unavailable_reason=state.get("observation_reason"))
                            reference_by_id[row["id"]] = ref
                        return (reference_severity_rank(ref["status"]),
                                row["ap_name"].casefold(), row["controller"], row["id"])
                    metric = sort.removesuffix("_asc")
                    value = row.get(metric) if not stale and state["display_fresh"] else None
                    direction = 1 if sort.endswith("_asc") else -1
                    return (value is None, 0 if value is None else direction * value,
                            row["ap_name"].casefold(),row["controller"],row["id"])
                ordered=sorted(zip(rows,all_classifications),key=rank)
                rows,all_classifications=zip(*ordered) if ordered else ([],[])
            if hidden_ids:
                order = sorted(zip(rows, all_classifications), key=lambda item: item[0]["id"] in hidden_ids)
                rows, all_classifications = zip(*order) if order else ([], [])
            data=[]
            indices, changed = observed_page(rows, (row["id"] for row in rows), page, size, observed_order)
            for i in indices:
                r, row_cls = rows[i], all_classifications[i]
                x=dict(r)
                if stale:x["freshness"]="stale_or_unconfirmed"
                anchor=x.pop("ap_anchor",None)
                if not stale and x["freshness"]=="observed" and anchor:
                    observations=[{k:v for k,v in a.items() if k!="valid_until"} for a in anchor["observations"]
                        if now<a["valid_until"] and 0<=now-a["observed_at"]<=600
                        and (not hasattr(self, "observation_scope") or a.get("source") in self.observation_scope.slots)]
                    x["ap_anchor"]={**anchor,"observations":observations} if observations else None
                else:x["ap_anchor"]=None
                if not _quality_visible(r,stale,now):
                    x.update(quality="unvalidated",quality_score=None,risk_status="UNKNOWN",approval=None,approval_until=None,incident_id=None)
                x.update(row_cls)
                x["maintenance_id"] = maintenance_id(self, self.ap_index.get(r["id"]))
                if x["maintenance_id"] in paused_aps:
                    x["maintenance_active"] = True
                x["ap_token"] = (self.token("obs-ap\0"+physical)
                                 if (physical:=self.ap_index.get(r["id"])) is not None else None)
                if location_lookup is not None:
                    x["location"]=location_lookup(physical)
                baseline = self._operator_rf_baseline(
                    r, x["display_fresh"] and x["maintenance_id"] not in paused_aps)
                if baseline is not None:
                    delta = operator_rf_delta((number(x["utilization"], 0, 100), x["clients"]), baseline[0])
                    if delta:
                        x["operator_delta"] = delta
                trend_basis = self._operator_rf_trend_basis(
                    r, x["display_fresh"] and x["maintenance_id"] not in paused_aps)
                if trend_basis is not None:
                    trend = operator_rf_trend(*trend_basis[:2], (number(x["utilization"], 0, 100), x["clients"]))
                    if trend:
                        x["operator_trend"] = trend
                if baseline is not None:
                    prior_normal = operator_rf_prior_normal(
                        (number(x["utilization"], 0, 100), x["clients"]), baseline[0], baseline[2],
                        trend_basis[0] if trend_basis else None, trend_basis[4] if trend_basis else None,
                    )
                    if prior_normal:
                        x["operator_prior_normal"] = prior_normal
                if not x["display_fresh"]:
                    x["clients"] = None
                x["observation_attention"]=evaluate_radio_observation_attention(
                    x,
                    eligible=not stale and bool(row_cls.get("display_fresh")),
                    unavailable_reason=row_cls.get("observation_reason"),
                )
                if x["display_fresh"] and x["maintenance_id"] not in paused_aps:
                    duration = self.operator_radio_duration.read(
                        r["controller"], r["id"], r["observed_at"], x["observation_attention"]["status"],
                    )
                    if duration is not None:
                        x["operator_threshold_duration"] = duration
                    issue = self.operator_radio_duration.new_issue(
                        r["controller"], r["id"], r["observed_at"], x["observation_attention"]["status"], now,
                    )
                    if issue:
                        x["operator_new_issue"] = issue
                if token is not None and r["controller"] in ctrl_map:
                    x["controller_radio_status"]=dict(ctrl_map[r["controller"]])
                data.append(x)
            radio_summary=build_radio_observation_summary(
                publication_state=pub_state,
                controller_items=ctrl_items,
                row_classifications=all_classifications,
                unidentified_reference=unidentified if token is None and ap_radio_token is None and not freshness and not risk_status else {
                    "count":0,"basis":"raw_radio_summary_not_physically_identified","truncated":False,"rows":[]
                },
                controller_basis=ctrl_basis,
            )
            client_count=evaluate_client_count_view(
                self.client_count_state,
                self.meta,
                now,
                pending_writes=self.pending_writes_blocked,
                controller=controller,
                band=band,
                query=query,
                freshness=freshness,
                risk_status=risk_status,
                inventory_ip=inventory_ip,
                ap_group=ap_group,
            )
            if stale:
                for k in ("coherent_controllers","mapped_radios","active_clients","unresolved_radios","client_conflicts"):meta[k]=None
                meta["available"]=False;meta["cluster"]=None
            elif meta.get("cluster"):
                # Do not expose expired resource attestation metadata, even
                # between coordinator publications.
                meta["cluster"]=deepcopy(meta["cluster"])
                transition=meta["cluster"].get("transition_review")
                if transition and transition.get("status") in ("transition_observation","comparison_observation"):
                    until=transition.pop("valid_until",None)
                    if (meta.get("paused") or until is None or now>=until
                        or not 0<=now-transition["current_start"]<=90):
                        meta["cluster"]["transition_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                for node in meta["cluster"].get("nodes",[]):
                    review=node.get("load_review")
                    if review and review.get("status") in ("review_candidate","recovery_observation"):
                        until=review.pop("valid_until",None)
                        if meta.get("paused") or until is None or now>=until or any(not 0<=now-review[k]<=90 for k in ("cpu_at","datapath_at","radio_at")):
                            node["load_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                        elif review.get("common_incident_review",{}).get("status")=="review_pairs":
                            common=review["common_incident_review"]
                            common_until=common.pop("valid_until",None)
                            if common_until is None or now>=common_until or any(
                                    not 0<=now-p["window_start"]<=90 for p in common["pairs"]):
                                review["common_incident_review"]={"status":"not_evaluated","reason":"stale_or_paused"}
                    for item in node.get("ap_anchors",{}).values():
                        until=item.pop("valid_until",None)
                        if item.get("status")=="observed" and (until is None or now>=until or not 0<=now-item["observed_at"]<=600):
                            item.update(status="stale",total=None,matched=None,unmatched=None)
                    for label,resource in node.get("resources",{}).items():
                        until=resource.pop("valid_until",None)
                        if resource.get("status")=="observed" and (until is None or now>=until
                            or not 0<=now-resource["observed_at"]<=(360 if label=="memory" else 240)):
                            resource.update(status="stale",data=None)
            return {**meta,"rows":data,"total":len(rows),"page":page,"size":size,"inventory_radios":len(self.rows),
                    "radio_observation":radio_summary,"client_count":client_count,
                    "order_changed":changed,
                    **({"operator_summary":summary} if summary is not None else {}),
                    "registered_controllers":list(self.registered_controllers)}
    def physical_interest_target(self, anchor):
        """Return a private identity only for a Radio with a validated AP mapping."""
        with self.lock:
            return self.ap_index.get(anchor)

    def current_physical_alias_target(self, anchor):
        """An alias edit may only target a fresh, currently published physical AP."""
        if not isinstance(anchor, str):
            return None
        with self.lock:
            at = self.meta.get("published_at")
            if (not self.meta.get("available") or self.meta.get("paused") or at is None
                    or not 0 <= int(self.clock()) - at <= 20):
                return None
            physical = self.ap_index.get(anchor)
            if physical and any(row["id"] == anchor and row["freshness"] == "observed" for row in self.rows):
                return physical
            return None

    def current_physical_alias_targets(self):
        """Return an internal identity snapshot only for a fresh publication."""
        with self.lock:
            at = self.meta.get("published_at")
            if (not self.meta.get("available") or self.meta.get("paused") or at is None
                    or not 0 <= int(self.clock()) - at <= 20):
                return frozenset()
            return frozenset(
                physical for row in self.rows if row["freshness"] == "observed"
                if (physical := self.ap_index.get(row["id"])) is not None
            )

    def physical_interest_anchors(self, fingerprints, ap_fingerprint):
        """Resolve saved APs against one cached publication, including sibling Radio changes."""
        anchors, owners = {}, {}
        with self.lock:
            current = bool(self.meta.get("available") and 0 <= int(self.clock())-self.meta["published_at"] <= 20)
            seen = {}
            for row in self.rows:
                physical = self.ap_index.get(row["id"])
                if physical is None:
                    continue
                if physical not in seen:
                    seen[physical] = ap_fingerprint(physical)
                fingerprint = seen[physical]
                if fingerprint in fingerprints:
                    observed = current and row["freshness"] == "observed"
                    if observed and not self.meta.get("paused"):
                        slot=row["controller"]
                        if owners.setdefault(fingerprint, slot) != slot:
                            owners[fingerprint] = None
                    if fingerprint not in anchors or (observed and not anchors[fingerprint][2]):
                        anchors[fingerprint] = (row["id"], row["ap_name"], observed)
        return {key: (*item, owners.get(key)) for key, item in anchors.items()}

    def ap_radios(self,token,page=1,size=20,*,ap_fingerprint=None,controller=""):
        """Resolve an opaque Radio token to stored physical AP identity.

        Reuse freshness/attestation masking, including stale retained rows.
        This lists known Radio observations only, not AP availability or inventory.
        """
        if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):
            raise ValueError("invalid Radio")
        with self.lock:
            result=self.page(page=page,size=size,ap_radio_token=token,controller=controller)
            physical=self.ap_index.get(token)
            # Domain-separated, process-scoped opaque group key; not an
            # address, inventory identifier or additional lookup capability.
            identity=ap_fingerprint(physical) if physical is not None and ap_fingerprint else physical
            group_id=self.token("physical-ap\x00"+identity) if identity is not None else None
            return {**{k:result.get(k) for k in ("available","published_at","rows","total","page","size")},
                    "identity_available":physical is not None,"group_id":group_id}
    def operation_status(self):
        with self.lock:
            now=int(self.clock())
            published=self.meta.get("published_at")
            current=published is not None and 0<=now-published<=20
            return {"published_at":published,"current":current,
                    "state":self.meta.get("operations") if current else None}
    def manual_target(self,token):
        # Deliberately return only a current, context-matched persistent congestion
        # target. Never use a free-form device address, CLI or client MAC.
        from .manual_jobs import ReservationRejected,bind_ap
        with self.lock:
            now=int(self.clock())
            if not self.meta.get("available") or self.meta.get("paused") or not 0<=now-self.meta.get("published_at",0)<=20:
                raise ReservationRejected("observation_unavailable")
            row=next((r for r in self.rows if r["id"]==token),None)
            if (not row or row["freshness"]!="observed" or row["quality"] not in ("local_operator_attested","aos8_observed")
                or row["risk_status"]!="PERSISTENT" or (row.get("approval_until") or 0)<=now
                or not 0<=now-row["observed_at"]<=90 or row["utilization"] is None or row["utilization"]<75):
                raise ReservationRejected("current_attested_congestion_required")
            rid=self.index.get(token,"")
            # Internal IDs are site:wired-MAC:physical-Radio. Only a digest
            # leaves this method; the HTTP receipt omits even that digest.
            try:mac=rid.split(":",1)[1].rsplit(":",1)[0]
            except IndexError:raise ReservationRejected("physical_ap_identity_unavailable") from None
            return {**{k:row[k] for k in ("controller","ap_name","observed_at")},"binding":bind_ap(mac)}
    def cluster_transition_history(self,start,end,page=1,size=20):
        return cl02_history_page(self.store,int(self.clock()),start,end,page,size)

    def selected_history_capacity(self):
        """Admin-only caller; unavailable is distinct from empty or disabled."""
        archive=self.selected_history
        if archive is None:
            return {"enabled":False,"available":False}
        if not self.store.lock.acquire(blocking=False):
            return {"enabled":True,"available":False}
        try:
            now=int(self.clock())
            if not 0 <= now <= MAX_TIMESTAMP:
                raise ValueError("selected history clock unavailable")
            days=validate_disclosure_days(self.selected_disclosure_days)
            floor=max(0,now-days*86400)
            return {"enabled":True,"available":True,"disclosure_days":days,
                    **archive.capacity(floor)}
        except (ValueError,TypeError,OverflowError,RuntimeError,OSError,sqlite3.Error):
            return {"enabled":True,"available":False}
        finally:
            self.store.lock.release()

    def selected_history_page(self,controller,command_id,start,end,limit=20,after=None):
        # HTTP handler authorizes and audits before invoking this internal
        # read model. No operation changes, queue admission or SSH.
        if self.selected_history is None:
            return {"enabled":False,"rows":[],"next_cursor":None}
        if controller not in self.selected_controllers or command_id not in COMMAND_IDS:
            raise ValueError("invalid selected history scope")
        if not self.store.lock.acquire(blocking=False):
            raise RuntimeError("storage busy")
        try:
            # A restored backup or a manually crafted old query must not
            # reopen expired receipt history. Re-evaluate on every page.
            try:
                now=int(self.clock())
            except (TypeError, ValueError, OverflowError):
                raise RuntimeError("selected history clock unavailable") from None
            if not 0 <= now <= MAX_TIMESTAMP:
                raise RuntimeError("selected history clock unavailable")
            days=validate_disclosure_days(self.selected_disclosure_days)
            floor=max(0,now-days*86400)
            page,cursor=self.selected_history.query(controller,COMMAND_IDS[command_id],
                                                    start,end,limit=limit,after=after,not_before=floor)
        finally:
            self.store.lock.release()
        return {"enabled":True,"controller":controller,"command_id":command_id,
                "time_basis":"receipt_time","snapshot":False,
                "disclosure_days":days,"disclosure_floor":floor,"disclosure_limited":start<floor,
                "rows":[receipt_summary(row,self.token) for row in page],
                "next_cursor":None if cursor is None else
                    {"received_at":cursor[0],"receipt_id":cursor[1]}}
    def association_page(self,ident,page,**filters):
        if self.association_history is None:return {"enabled":False,"rows":[],"total":0,"page":page,"size":50}
        return self.association_history.page(int(self.clock()),ident,page,**filters)
    def weekly_rf(self, *, group, band, registered_slots, grant, business_hours=False, endpoint_proofs=None,
                  comparison=False, recurrent=False):
        """Weekly RF is computed only for an explicitly authorized read."""
        from .radio_attention import UTILIZATION_DANGER
        from .rf_store import RFStore

        if (not isinstance(grant,str) or not 1 <= len(grant) <= 256
                or type(business_hours) is not bool or type(comparison) is not bool
                or type(recurrent) is not bool or (comparison and recurrent)):
            raise ValueError("invalid weekly RF grant")
        rf = RFStore(self.store)
        slots = rf._weekly_rf_inputs(group, registered_slots)
        if band not in ("5GHz","2.4GHz"):
            raise ValueError("invalid weekly RF band")
        now = int(self.clock())
        def window(at):
            return weekly_comparison_windows(at)[0] if comparison else weekly_heatmap_window(at)

        start, end = window(now)
        with self.lock:
            config_epoch = self.operator_daily_peak_epoch
        try:
            scope = rf.weekly_rf_scope(group, slots, endpoint_proofs=endpoint_proofs)
        except ValueError:
            raise LookupError("weekly RF group unavailable") from None
        scope_key = self.token("weekly-rf-scope:"+repr((grant,slots,scope)))
        key = (scope_key,group,band,start,end,config_epoch,int(business_hours),UTILIZATION_DANGER,int(comparison),int(recurrent))

        def load():
            fetch = (rf.weekly_rf_comparison if comparison else
                     rf.weekly_rf_recurrent_aps if recurrent else rf.weekly_rf_heatmap)
            try:
                result = fetch(group=group, band=band, now=now, registered_slots=slots,
                               issued_scope=scope, threshold=UTILIZATION_DANGER,
                               business_hours=business_hours, endpoint_proofs=endpoint_proofs)
            except ValueError:
                raise HistoryAnalysisBusy("weekly RF scope or data changed") from None
            return {**result,"threshold":UTILIZATION_DANGER}

        result = self._weekly_rf_cache.read(key, load)
        try:
            current_scope = rf.weekly_rf_scope(group, slots, endpoint_proofs=endpoint_proofs)
        except ValueError:
            raise HistoryAnalysisBusy("weekly RF scope changed") from None
        with self.lock:
            if (current_scope != scope or config_epoch != self.operator_daily_peak_epoch
                    or window(int(self.clock())) != (start,end)):
                raise HistoryAnalysisBusy("weekly RF scope changed")
        return result

    def _previous_rf_current(self, token, scope, paused_aps):
        with self.lock:
            now = int(self.clock())
            if (self.publication_revision <= self._previous_rf_publication_floor
                    or not self.meta.get("available") or self.meta.get("paused")
                    or self.meta.get("storage_error") or self.pending_writes_blocked
                    or not 0 <= now-self.meta.get("published_at", 0) <= 20):
                return None
            rid, ap = self.index.get(token), self.ap_index.get(token)
            if rid is None or ap is None:
                return None
            marker = maintenance_id(self, ap)
            if marker in paused_aps or marker in self.hourly_rf_service_exclusions:
                return None
            row = next((entry for entry in self.rows if entry["id"] == token), None)
            if not row or row["freshness"] != "observed" or row["controller"] not in scope:
                return None
            slot = row["controller"]
            frame = self._operator_rf_frames.get(slot, (None, None))[0]
            if not frame or frame[0] != row["observed_at"] or token not in frame[3]:
                return None
            stamp, worker_context, interval = frame[:3]
            info = ((self.radio_observation or {}).get("controllers") or {}).get(slot, {})
            if (not info.get("strict_fresh") or info.get("db_status") != "committed"
                    or not 0 <= now-stamp <= interval+30):
                return None
            band, channel, epoch = frame[3][token][1]
            return rid, slot, stamp, band, channel, epoch, worker_context, self.operator_daily_peak_epoch

    def previous_rf(self, token, *, controller_scope, grant, maintenance="", previous_weekday=False):
        """Internal view entry point; transport supplies the authenticated scope and cache grant."""
        if (not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token)
                or not isinstance(grant,str) or not 1 <= len(grant) <= 256
                or type(previous_weekday) is not bool):
            raise ValueError("invalid RF comparison")
        scope = frozenset(controller_scope)
        if len(scope) > 128:
            raise ValueError("invalid RF scope")
        paused_aps = maintenance_ids(maintenance)
        admitted = self._previous_rf_current(token, scope, paused_aps)
        if admitted is None:
            return {"status":"current_unavailable"}
        rid, slot, stamp, band, channel, epoch, worker_context, owner_epoch = admitted
        lo, target, hi = comparison_window(stamp, previous_weekday=previous_weekday)
        scope_key = self.token("previous-rf-scope:"+repr((grant, sorted(scope))))
        context_key = self.token("previous-rf-context:"+repr((band, channel, epoch, worker_context)))
        key = (scope_key, token, stamp, context_key, owner_epoch, int(previous_weekday))
        intervals = ((stamp, stamp+1), (lo, hi))

        def load():
            if not self.store.lock.acquire(timeout=_HISTORY_READ_LOCK_WAIT_SECONDS):
                raise HistoryAnalysisBusy()
            try:
                if self.store.rf_reference_pending(rid, intervals):
                    raise HistoryAnalysisBusy()
                current, _ = self.store.rf_reference_rows(rid, slot, stamp, stamp+1)
                samples, overflow = self.store.rf_reference_rows(rid, slot, lo, hi) if current else ([], False)
                if self.store.rf_reference_pending(rid, intervals):
                    raise HistoryAnalysisBusy()
            finally:
                self.store.lock.release()
            if self._previous_rf_current(token, scope, paused_aps) != admitted:
                raise HistoryAnalysisBusy()
            row = current[0] if current else None
            if (row is None or (row.get("band"), row.get("channel"), row.get("epoch")) != (band, channel, epoch)):
                return {"status":"current_unavailable"}
            return ({"status":"bounded","target_at":target} if overflow
                    else compare_previous_rf(row, samples, previous_weekday=previous_weekday))

        try:
            result = self._previous_rf_cache.read(key, load)
        except (HistoryAnalysisBusy, sqlite3.Error, OSError):
            return {"status":"storage_busy"}
        except ValueError:
            return {"status":"history_unavailable"}
        if self._previous_rf_current(token, scope, paused_aps) != admitted:
            return {"status":"current_unavailable"}
        return result

    def history(self,token,start,end,resolution="raw",*,controller="",include_radio_clients=False,expected_physical=None):
        validate_filters(controller,"")
        if (not isinstance(token,str) or len(token)!=32 or resolution not in WINDOWS
            or type(start) is not int or type(end) is not int or not 0<=start<end or end-start>WINDOWS[resolution]):
            raise ValueError("invalid history request")
        with self.lock:rid=self.index.get(token)
        if rid is None:raise ValueError("unknown Radio")
        # Covers a full ordinary 30-day/365-day series without unbounded
        # export. Multiple configuration epochs per bucket can hit the cap.
        limit=2000 if resolution=="raw" else 9000
        windows=getattr(self, "history_windows", None)
        # Legacy rollups have no controller column. An unprovable owner is not an empty time series.
        missing_owner = windows is not None and resolution != "raw"
        # The desktop read-only Store and the scheduled writer use separate
        # locks. A reader can see the committed staging receipt before the
        # writer publishes raw/latest. Wait briefly for that receipt to clear;
        # never read partial history or recover from a read request.
        # Raw desktop reads use the pending primary key, independent of unrelated
        # WLC batches. Aggregates depend on the full day's manifest. Service
        # readers share the writer lock and retain the global check.
        pending_raw = getattr(self.store, "pending_raw", None) if resolution=="raw" else None
        deadline = monotonic() + _HISTORY_PENDING_WAIT_SECONDS
        lock_wait = _HISTORY_READ_LOCK_WAIT_SECONDS
        while True:
            if not self.store.lock.acquire(timeout=lock_wait):
                raise RuntimeError("storage busy")
            try:
                pending = pending_raw(rid,start,end) if pending_raw else self.store.pending_count()
                if not pending:
                    samples=[] if missing_owner else self.store.history(
                        rid,start,end,resolution,limit+1,controller=controller,
                        **({"include_client_basis":True} if include_radio_clients and resolution=="raw" else {}),
                        **({"windows":windows} if windows is not None else {}))
                    # The desktop writer may stage the requested Radio while we
                    # read the separate raw partition. Discard that result.
                    if not pending_raw or not pending_raw(rid,start,end):
                        break
            finally:
                self.store.lock.release()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RuntimeError("storage pending")
            sleep(min(0.05, remaining))
            lock_wait = min(_HISTORY_READ_LOCK_WAIT_SECONDS, max(0.0, deadline - monotonic()))
        if any(r.get("source")!="aos8-cli-unvalidated" for r in samples):raise ValueError("invalid diagnostic provenance")
        if resolution=="raw":
            fields=("ap_name","controller","band","channel","observed_at","observed_at_kst","utilization","interference","noise","context_id","source")
            # Expose the aggregate Radio association count only for the local
            # incident comparison. This is neither a station history nor an AP total.
            if include_radio_clients:
                fields += ("clients","client_count_basis")
            time_field="observed_at"
        else:
            fields=("band","channel","bucket","bucket_kst","observed","valid","risky","utilization_avg","utilization_min","utilization_max","interference_avg","noise_avg","context_id","source")
            time_field="bucket"
        rows=[]
        # Request-local cache only: long series often have one epoch for
        # thousands of rows. Preserve the exact existing keyed projection.
        context_ids={}
        identity_mismatch=False
        for sample in samples[:limit]:
            if resolution=="raw" and expected_physical and _physical_ap(sample)!=expected_physical:
                identity_mismatch=True
                continue
            row={k:sample.get(k) for k in fields}
            row[time_field+"_kst"]=timestamp(sample[time_field])
            epoch=str(sample.get("epoch",""))
            if epoch not in context_ids:
                context_ids[epoch]=self.token("history-context:"+epoch)[:16]
            row["context_id"]=context_ids[epoch]
            rows.append(row)
        return {"mode":"diagnostic","field_validated":False,"radio_id":token,"start":start,"end":end,"resolution":resolution,
                **({"identity_mismatch":True} if identity_mismatch else {}),
                **({"history_basis":"membership_unconfirmed" if missing_owner else self.history_basis}
                   if windows is not None else {}),
                "count":len(rows),"limit":limit,"truncated":len(samples)>limit,"fields":list(fields),"rows":rows,
                "coverage":{"first_at":rows[0][time_field] if rows else None,"last_at":rows[-1][time_field] if rows else None,
                            "observed_samples":len(rows) if resolution=="raw" else sum(r["observed"] for r in rows),
                            "valid_samples":None if resolution=="raw" else sum(r["valid"] for r in rows),
                            "complete_days_only":resolution!="raw"},
                "note":("현장 검증 전 자료입니다. 집계에는 하루가 끝나고 유효성이 유지된 날짜의 기록만 포함합니다. "
                        "수집 기록이 비어 있어도 측정값이 0이거나 서비스가 정상화됐다고 판단할 수 없습니다. "
                        "위험 횟수는 기준을 충족한 측정값의 수입니다. 장애 건수나 지속 시간, 실제 이용 영향을 뜻하지 않습니다.")}
    
    def current_incidents(self):
        with self.lock:
            now=int(self.clock())
            if not self.meta.get("available") or not 0<=now-self.meta.get("published_at",0)<=20:return set()
            return {r["incident_id"] for r in self.rows if r.get("incident_id") and r["freshness"]=="observed"
                    and (r.get("approval_until") or 0)>now and r.get("risk_status")!="UNKNOWN"}

    def incident_list(self,page,status,start,end,query="",size=50,*,controller="",band="",new_only=False,radio_ids=None):
        validate_filters(controller,band)
        if not isinstance(query,str) or len(query)>128 or not 1<=size<=100:
            raise ValueError("invalid incident search")
        if new_only and not 0 <= start < end <= start+86400:
            raise ValueError("invalid new incident window")
        if self.incidents is None:
            return {"rows":[],"total":0,"page":page,"size":size,"scope":"no_current_attestation","service_impact":"unverified"}
        return self.incidents.list(page,status,start,end,size=size,current=self.current_incidents(),query=query,
                                   controller=controller,band=band,new_only=new_only,
                                   **({"radio_ids":radio_ids} if radio_ids is not None else {}),
                                   **({"windows":self.history_windows} if hasattr(self,"history_windows") else {}))

    def incidents_as_of(self,at,page,status,size=50,*,controller=""):
        validate_filters(controller,"")
        now=int(self.clock())
        if (type(at) is not int or not max(0,now-365*86400)<=at<=now
                or not 1<=page<=10000 or not 1<=size<=100 or status not in ("all","open","closed")):
            raise ValueError("invalid incident cutoff or page")
        if self.incidents is None:
            return {"as_of":at,"rows":[],"total":0,"page":page,"size":size,
                    "scope":"ledger_unavailable","service_impact":"unverified"}
        return self.incidents.list_as_of(at,page=page,status=status,size=size,controller=controller,
                                         **({"windows":self.history_windows} if hasattr(self,"history_windows") else {}))

    def incident_detail(self,ident):
        if self.incidents is None:raise ValueError("incident ledger unavailable")
        detail=self.incidents.detail(ident,token=self.token)
        if hasattr(self,"history_windows"):
            from .observation_scope import in_window
            if not in_window(self.history_windows,detail["controller"],detail["first_at"]):
                raise ValueError("incident unavailable in selected scope")
        detail["current_observation"]=ident in self.current_incidents() and detail["ended_at"] is None
        detail["display_state"]="UNCONFIRMED" if detail["ended_at"] is None and not detail["current_observation"] else detail["state"]
        return detail

    def incident_review(self,ident,revision,request_id,user,verdict,reason,candidate):
        if self.incidents is None:raise ValueError("incident ledger unavailable")
        return self.incidents.review(ident,revision,request_id,user,verdict,reason,candidate)

    def client_ap_owners(self):
        """Under self.lock, resolve a WLC/name pair only if every Radio agrees."""
        owners = {}
        for radio in self.rows:
            pair = radio["controller"], radio["ap_name"]
            physical = self.ap_index.get(radio["id"])
            if owners.setdefault(pair, physical) != physical:
                owners[pair] = None
        return owners

    def current_client_rows(self, now):
        """Ephemeral rows available to this scoped view. Never expose these raw rows."""
        if (not self.client_enabled or not self.meta.get("available")
                or not 0 <= now-self.meta.get("published_at", 0) <= 20):
            return
        for row in self.client_rows:
            if 0 <= now-row["observed_at"] <= 180 and now < row.get("valid_until", 0):
                yield row

    def clients_page(self,query="",page=1,size=100,*,token=None,controller="",band="",ap_pairs=None):
        validate_filters(controller,band)
        if not isinstance(query,str) or len(query)>128 or type(page) is not int or not 1<=page<=10000 or not 1<=size<=100:
            raise ValueError("invalid client page")
        with self.lock:
            now=int(self.clock())
            fresh=bool(self.meta.get("available") and 0<=now-self.meta.get("published_at",0)<=20)
            fields=("id","ap_name","controller","band","observed_at","health","snr","last_phy_rate","quality_score","quality_status","airtime","retry","candidate","scope","station_retry","station_start","station_end","station_tx_activity","confidence","peer_comparable","peer_degraded","candidate_scope")
            needle = query.casefold()
            ap_matches = ap_name_matcher(query)
            matched = [r for r in self.current_client_rows(now)
                       if (ap_pairs is None or (r["controller"], r["ap_name"]) in ap_pairs)
                       and (token is None or r["id"] == token)
                       and matches(r,controller,band)
                       and (not needle or ap_matches(r["ap_name"]) or any(needle in str(r[k]).casefold() for k in ("ap_name","id","controller","band")))]
            if token is not None and len(matched) != 1:
                matched = []
            # Apply the separate station attestation expiry at read time as
            # well, even between coordinator publications.
            rows = []
            expires = self.meta.get("published_at", now) + 21
            for row in matched[(page-1)*size:page*size]:
                item = {k:row.get(k) for k in fields}
                expires = min(expires, row["valid_until"], row["observed_at"] + 181)
                if now >= (row.get("candidate_until") or 0):
                    item.update(candidate=None,confidence="unavailable",peer_comparable=None,peer_degraded=None,candidate_scope=None)
                if item.get("station_end") is None or not 0<=now-item["station_end"]<=90 or now >= (row.get("station_until") or 0):
                    item.update(station_retry=None,station_start=None,station_end=None,station_tx_activity="unknown",candidate=None,confidence="unavailable",peer_comparable=None,peer_degraded=None,candidate_scope=None)
                else:
                    expires = min(expires, row["station_until"], item["station_end"] + 91)
                    if item.get("candidate"):
                        expires = min(expires, row["candidate_until"])
                rows.append(item)
            return {"rows":rows,"total":len(matched),"page":page,"size":size,
                "refresh_after":max(0,expires-now) if rows else 0,
                "enabled":self.client_enabled,"available":fresh,"scope":"ephemeral_client_detail",
                "station_enabled":None if self.station_controllers is None or not fresh else bool(
                    self.client_enabled and (controller in self.station_controllers if controller else self.station_controllers)),
                "persistent_storage":False,"airtime_validated":False,"cause_confirmed":False}

    def neighbors(self,token):
        if not isinstance(token,str) or len(token)!=32:raise ValueError("invalid Radio")
        with self.lock:
            rid=self.index.get(token)
            if rid is None:raise ValueError("unknown Radio")
            now=int(self.clock());n=self.neighbor_views.get(rid)
            fresh=bool(self.meta.get("available") and 0<=now-self.meta.get("published_at",0)<=20)
            if not fresh or not n or not 0<=now-n["radio_at"]<=90 or not 0<=now-n["observed_at"]<=180 or now>=n["until"]:
                return {"enabled":self.neighbor_enabled,"available":False,"rows":[],"service_impact":"unverified"}
            fields=("neighbor_id","ap_name","band","channel","width","snr","discovery","neighbor_at",
                "target_radio_at","relation","overlap_mhz","candidate","confidence","reason")
            rows=[]
            for item in n["rows"]:
                r={k:item[k] for k in fields}
                if item.get("target_until") is not None and now>=item["target_until"]:
                    r.update(candidate=None,confidence="unavailable",relation="unknown",overlap_mhz=None,reason="target_attestation_expired")
                elif r["candidate"] and (r["neighbor_at"] is None or r["target_radio_at"] is None
                    or not 0<=now-r["neighbor_at"]<=90 or not 0<=now-r["target_radio_at"]<=90):
                    r.update(candidate=None,confidence="unavailable",reason="stale_neighbor_evidence")
                rows.append(r)
            return {"enabled":self.neighbor_enabled,"available":True,"rows":rows,
                    "observed_at":n["observed_at"],"truncated":n["truncated"],"service_impact":"unverified"}
