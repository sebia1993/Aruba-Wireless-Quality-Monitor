"""Build the per-user diagnostic pipeline with validated desktop storage."""
from dataclasses import dataclass
from typing import TYPE_CHECKING
import ipaddress
import json
import sqlite3
import time

from . import observed_defaults as defaults
from .quality_ledger import QualityLedger
from .live_clients import LiveClients
from .client_correlation import CorrelationApproval, load_correlation_approvals
from .cluster import ClusterMonitor
from .rf_store import RFCollector
from .controller_resources import ResourceApproval, load_resource_approvals
from .ap_anchors import AnchorApproval, load_anchor_approvals
from .live_ap_ports import PortApproval, load_port_approvals
from .live_rf_summary import load_rf_approvals
from .live_arm_history import load_arm_approvals
from .live_radio_stats import load_stats_approvals
from .live_monitor_ap import load_monitor_approvals
from .live_cluster_peer import ClusterPeerApproval, COMMAND_IDS, load_cluster_peer_approvals
from .live_client_trail import ClientTrailApproval, load_client_trail_approvals
from .retention import RawHistoryChoice,Retention,load_retention,load_cl02_retention
from .selected_history import load_selected_history_policy
from .archive_retention import load_archive_retention
from .live_neighbors import LiveNeighbors
from .association_history import HistoryApproval, AssociationHistory, load_history_approvals
from .search_filters import inventory_search_claims
from .manual_jobs import load_manual_policy
from .durable_jobs import ProtectedJobs
from .collection_restart import begin_history, recover_at_startup
from .worker import ControllerWorker
from .scheduler import stagger_offsets
from .storage import Store
from .engine import Engine
from .maintenance import BackgroundMaintenance, Maintenance
from .service_config import safe_path, load_profile, core_only_enabled, load_hang_policy
from .internal_diagnostics import record_suppressed_exception
from .cause_candidates import (
    AttestedCauseInputProvider,
    ServiceCauseInputAdapter,
    load_cause_input_approvals,
)


class DashboardPublication:
    """Owned by the coordinator. Workers never publish or mutate its Radio tuple."""

    def __init__(self, view):
        self.view = view
        self.previous = None
        self.last_publish = float("-inf")

    def publish_if_due(self, engine, result, level, now, wall, *, desktop_ap_clients=None):
        available = level != "critical" and not result.get("storage_error") and not result.get("paused")
        current = getattr(engine, "published_radios", ())
        radio_obs = result.get("radio_observation")
        obs_sig = None
        if isinstance(radio_obs, dict):
            obs_sig = tuple(
                (
                    ctrl,
                    (info.get("pipeline") or {}).get("generation"),
                    ((info.get("pipeline") or {}).get("commands") or {}).get("show ap radio-summary", {}).get("status"),
                    ((info.get("pipeline") or {}).get("commands") or {}).get("show ap radio-summary", {}).get("last_success_at"),
                    info.get("identified_count"),
                    info.get("unidentified_count"),
                    info.get("db_status"),
                    info.get("last_db_commit_at"),
                )
                for ctrl, info in sorted((radio_obs.get("controllers") or {}).items())
            )
        client_obs = result.get("client_count")
        client_sig = None
        if isinstance(client_obs, dict):
            client_sig = (
                tuple(client_obs.get("cohort_controllers") or ()),
                client_obs.get("cohort_active_clients"),
                client_obs.get("cohort_conflicting_clients"),
                client_obs.get("cohort_observed_at"),
                (client_obs.get("last_full_success") or {}).get("observed_at"),
                tuple(
                    (tuple(cohort["members"]), tuple(cohort["observed_members"]),
                     cohort["active"], cohort["conflicts"], cohort["observed_at"], cohort["newest_at"])
                    for cohort in client_obs.get("cluster_cohorts", ())
                ),
            )
        cluster_obs = result.get("cluster")
        cluster_sig = None
        if isinstance(cluster_obs, dict):
            c_load = cluster_obs.get("load") or {}
            cluster_sig = tuple(
                (
                    kind,
                    (c_load.get(kind) or {}).get("status"),
                    (c_load.get(kind) or {}).get("reason"),
                    (c_load.get(kind) or {}).get("observed_at"),
                    (c_load.get(kind) or {}).get("active_total"),
                    (c_load.get(kind) or {}).get("standby_total"),
                    tuple(
                        (d.get("controller"), d.get("status"), d.get("reason"), d.get("next_due_at"))
                        for d in ((c_load.get(kind) or {}).get("command_diagnostics") or ())
                    ),
                )
                for kind in ("ap", "client")
            )
        fb_obs = result.get("active_ap_fallback")
        fb_sig = (
            fb_obs.get("available"),
            fb_obs.get("coverage"),
            fb_obs.get("verified_active_total"),
            fb_obs.get("observed_at"),
        ) if isinstance(fb_obs, dict) else None
        rf_obs = result.get("rf_ingest")
        rf_sig = (
            rf_obs.get("groups_confirmed"),
            rf_obs.get("inserted"),
            rf_obs.get("ambiguous_groups"),
            rf_obs.get("unknown_members"),
        ) if isinstance(rf_obs, dict) else None
        owner_site = getattr(engine, "site", "") if available else ""
        owner_refs = getattr(engine, "_ap_owner_references", ()) if available else ()
        area_refs = getattr(engine, "_ap_area_loss_references", ()) if available else ()
        desktop_ap_clients = desktop_ap_clients if available else None
        connections = getattr(engine, "regular_connections", None)
        snapshot = connections.snapshot if connections is not None and available else None
        signature = (available, snapshot, current if available else (), obs_sig, client_sig,
                     cluster_sig, fb_sig, rf_sig, owner_site, owner_refs, area_refs, desktop_ap_clients)
        if signature == self.previous and now - self.last_publish < 5:
            return False
        proof_args = {"desktop_ap_clients":desktop_ap_clients} if desktop_ap_clients else {}
        if snapshot is not None:
            proof_args["regular_connections"] = snapshot
        self.view.publish(result, current, available=available,
                          quality=getattr(engine,"field_quality",{}),
                          client_views=getattr(engine,"live_client_views",()),
                          station_controllers=getattr(getattr(engine,"live_clients",None),"station_approvals",{}),
                          client_enabled=bool(getattr(engine,"live_clients",None)),
                          neighbor_views=getattr(engine,"neighbor_views",{}),
                          neighbor_enabled=bool(getattr(engine,"live_neighbors",None)),
                          anchor_views=getattr(engine,"anchor_views",{}),
                          ap_owner_site=owner_site, ap_owner_references=owner_refs,
                          ap_area_loss_references=area_refs,
                          overview_inventory_workers=getattr(engine,"workers",{}),
                          inventory_claims=inventory_search_claims(getattr(engine,"snapshots",{}),
                              getattr(engine,"workers",{}),int(wall())) if available else {}, **proof_args)
        self.previous = signature
        self.last_publish = now
        return True


def build_cause_input_provider(cfg, radio_approvals, *, live_clients=None, live_neighbors=None,
                               measurement_source=None, now=None, observed_defaults=False):
    """Use site calibration if configured, otherwise only observable inputs at runtime."""
    cause_approvals = load_cause_input_approvals(cfg, radio_approvals, now=now)
    if observed_defaults and defaults.missing(cfg, "cause-input-validation"):
        from .cause_attestation import observed_cause_policies
        cause_approvals = observed_cause_policies(cfg, radio_approvals)
    if not cause_approvals:
        return None
    adapter = ServiceCauseInputAdapter(live_clients=live_clients, live_neighbors=live_neighbors)
    return AttestedCauseInputProvider(
        cause_approvals,
        collector_adapter=adapter,
        measurement_source=measurement_source,
        manifest_cfg=cfg,
        radio_approvals=radio_approvals,
    )


def detail_policy_current(cfg,worker,job):
    """Recheck protected grants immediately before an authorized detail CLI."""
    controller=worker.controller
    try:
        radios=defaults.radios(cfg, getattr(worker.field_approval,"lookup",None))
        if radios.get(controller)!=worker.field_approval:return False
        if job.name=="show ap arm neighbors bssid":
            approved=defaults.neighbors(cfg,radios).get(controller)
            return approved is not None and approved==worker.neighbor_approval
        clients=defaults.clients(cfg,radios)
        if clients.get(controller) is None or clients[controller]!=worker.client_approval:return False
        if job.request_id.startswith("manual-") and not load_manual_policy(cfg):return False
        if job.name=="show ap debug client-stats":
            station=defaults.stations(cfg,clients).get(controller)
            return station is not None and station==worker.station_approval
        return job.name=="show ap debug client-table"
    except (OSError,ValueError,TypeError,KeyError):
        return False


def configure_detail_jobs(cfg,workers,store,now,stop=None):
    queues=[]
    for worker in workers:
        worker.jobs=ProtectedJobs(store,worker.controller,now=now)
        worker.detail_grants=({}, {})
        worker.detail_policy_current=lambda w,j:(stop is None or not stop.is_set()) and detail_policy_current(cfg,w,j)
        queues.append(worker.jobs)
    for queue in queues:queue.peers=tuple(queues)


if TYPE_CHECKING:
    from .v15_api import V15Services


@dataclass(frozen=True)
class DiagnosticRuntime:
    engine: Engine
    maintenance: BackgroundMaintenance
    quality: QualityLedger
    history: object
    disclosure_days: int
    manual_enabled: bool
    retention_enabled: bool
    archive_days: object
    v15_services: "V15Services"


class ClusterAliasError(ValueError):
    """Optional alias configuration is present but cannot be applied."""


def load_cluster_aliases(cfg):
    """Load optional non-secret WLC cluster self-IP aliases (fail-closed on malformed config)."""
    p = safe_path(cfg.root, "config/cluster-aliases.json")
    if not p.exists():
        return {}
    try:
        return _read_cluster_aliases(cfg, p)
    except (ValueError, RecursionError) as exc:
        raise ClusterAliasError("invalid cluster alias configuration") from exc


def _read_cluster_aliases(cfg, p):
    if p.stat().st_size > 16384:
        raise ValueError("cluster alias configuration too large")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"version", "aliases"} or data["version"] != 1:
        raise ValueError("invalid cluster alias configuration")
    raw = data["aliases"]
    if not isinstance(raw, dict):
        raise ValueError("invalid cluster alias mapping")
    target_ips = {t.id: str(ipaddress.ip_address(t.ip)) for t in cfg.targets}
    used = {ip: slot for slot, ip in target_ips.items()}
    aliases = {}
    for slot, value in raw.items():
        if slot not in target_ips or not isinstance(value, str) or "%" in value:
            raise ValueError("invalid cluster alias target")
        addr = ipaddress.ip_address(value)
        if addr.is_unspecified or addr.is_multicast or str(addr) == "255.255.255.255":
            raise ValueError("invalid cluster alias address")
        norm = str(addr)
        owner = used.get(norm)
        if owner is not None and owner != slot:
            raise ValueError("duplicate cluster alias address")
        used[norm] = slot
        aliases[slot] = norm
    return aliases


def build_diagnostic_runtime(cfg, resources, connect, stop, *, before_store=None, store_factory=None,
                             rf_proof_provider=None, core_only=None, hang_source_adapter=None,
                             backup_owner_authorized=None, startup_storage=None, desktop_poll_interval=None):
    """Validate the desktop owner's storage plan before creating any writer."""
    from .storage_locations import (resolve_runtime_storage_locations,
                                    require_desktop_startup_storage, _SELECTION_LOCK)
    storage_paths = (startup_storage if startup_storage is not None
                     else resolve_runtime_storage_locations(cfg.root, owner="desktop"))
    require_desktop_startup_storage(cfg.root, storage_paths)
    selected_backup=bool(storage_paths.revision)
    def backup_admitted():
        if (not storage_paths.backup_available or not callable(backup_owner_authorized)
                or backup_owner_authorized() is not True):return False
        if not selected_backup:return True
        try:
            from dataclasses import replace
            current = resolve_runtime_storage_locations(cfg.root, owner="desktop")
            return current.backup_available and current==replace(storage_paths,backup_available=True)
        except (OSError,ValueError):return False
    if core_only is None:
        core_only=core_only_enabled(cfg.root)
    profile=load_profile(cfg)
    cluster_aliases=load_cluster_aliases(cfg)
    manual_enabled=not core_only and load_manual_policy(cfg)
    retention_enabled=not core_only and load_retention(cfg)
    # Capture sanitized incident summaries independently of destructive cleanup.
    # An explicit disabled retention policy still suppresses this optional storage.
    keep_summaries = not core_only and (retention_enabled or defaults.missing(cfg, "retention"))
    cl02_retention_enabled=not core_only and load_cl02_retention(cfg)
    selected_history,selected_disclosure_days=(False, 7) if core_only else load_selected_history_policy(cfg)
    archive_days = None if core_only else load_archive_retention(cfg)
    if not core_only and defaults.missing(cfg, "selected-history"):
        selected_history = True
    proof = rf_proof_provider
    approvals = defaults.radios(cfg, proof)

    def radio_policy(name, loader, factory, *args):
        if core_only:
            if name != "association-history" or defaults.missing(cfg, name):
                return {}
            try:
                return load_history_approvals(cfg, approvals, load_retention(cfg))
            except (OSError, RuntimeError, ValueError) as exc:
                record_suppressed_exception("diagnostic_runtime.core_user_table_approval", exc)
                return {}
        return defaults.policy(cfg, name, approvals, loader, factory, *args)

    def selected(name, loader):
        return radio_policy(name, loader, lambda slot,r: PortApproval(r.tag, r.approved_at, r.valid_until, None))

    resource_approvals = radio_policy("resource-validation", load_resource_approvals,
                                      lambda slot,r: ResourceApproval(r.tag, r.approved_at, r.valid_until, None))
    anchor_approvals = radio_policy("ap-anchor-validation", load_anchor_approvals,
                                    lambda slot,r: AnchorApproval(r.tag, r.approved_at, r.valid_until))
    port_approvals = selected("ap-port-validation", load_port_approvals)
    rf_approvals = selected("rf-summary-validation", load_rf_approvals)
    arm_approvals = selected("arm-history-validation", load_arm_approvals)
    stats_approvals = selected("radio-stats-validation", load_stats_approvals)
    monitor_approvals = selected("monitor-ap-validation", load_monitor_approvals)
    cluster_peer_approvals = radio_policy("cluster-peer-validation", load_cluster_peer_approvals,
        lambda slot,r: ClusterPeerApproval(slot, r.tag, r.approved_at, r.valid_until, tuple(COMMAND_IDS.values()), automatic=True))
    client_trail_approvals = radio_policy("client-trail-validation", load_client_trail_approvals,
        lambda slot,r: ClientTrailApproval(slot, r.tag, r.approved_at, r.valid_until, None))
    client_approvals = {} if core_only else defaults.clients(cfg, approvals)
    station_approvals = {} if core_only else defaults.stations(cfg, client_approvals)
    correlation_approvals = {} if core_only else defaults.policy(cfg, "client-correlation", station_approvals, load_correlation_approvals,
        lambda slot,a: CorrelationApproval(a.tag, a.approved_at, a.valid_until, keep_summaries, defaults.tag("correlation", a.tag)),
        retention_enabled=retention_enabled)
    neighbor_approvals = {} if core_only else defaults.neighbors(cfg, approvals)
    history_approvals = radio_policy("association-history", load_history_approvals,
        lambda slot,r: HistoryApproval(r.tag, r.approved_at, r.valid_until), retention_enabled)
    # Validate explicit site configuration before opening the store or key.
    if not core_only:
        if defaults.missing(cfg, "cause-input-validation"):
            from .cause_attestation import observed_cause_policies
            observed_cause_policies(cfg, approvals)
        else:
            load_cause_input_approvals(cfg, approvals)
    if before_store:
        before_store()
    from .collection_policy import load_collection_policy
    from .controller_maintenance import PersistentMaintenanceStore
    from .v15_api import V15Services
    collection_policy = load_collection_policy(cfg.root)
    maintenance_store = PersistentMaintenanceStore(cfg.root)
    def open_store():
        # Runtime recovery must have its RF consumer installed before any
        # pending rows are replayed. Keep the existing owner/path fence for
        # the complete admission; no worker or scheduling starts first.
        opened=(store_factory or Store)(storage_paths.collection,mode="diagnostic",pooled=True,recover=False)
        resources.callback(opened.close)
        rf = V15Services(cfg.root, storage_paths.collection, owner="desktop")
        resources.callback(rf.close)
        opened.on_radio_recovered = lambda samples: rf.ingest_radios(samples, maintenance_store=maintenance_store)
        return opened, rf, recover_at_startup(opened)
    with _SELECTION_LOCK:
        require_desktop_startup_storage(cfg.root,storage_paths)
        store,v15_services,recovery=open_store()
    # Never apply today's defaults to older, recovered observations.
    from .rf_quality_policy import record_initial_rf_policy
    try:
        record_initial_rf_policy(cfg.root, store, now=int(time.time()))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        record_suppressed_exception("diagnostic_runtime.initial_rf_policy", exc)
    # Stagger initial radio collection. Workers own effective intervals.
    offsets = stagger_offsets(len(cfg.targets), 60)
    effective_mode = profile if (safe_path(cfg.root, "config/collection.json").exists()) else collection_policy.cadence_profile
    workers=[ControllerWorker(t.id,lambda t=t:connect(t),mode=effective_mode,offset=offset,enable_bss=True,field_approval=approvals.get(t.id),live_detail=True,client_approval=client_approvals.get(t.id),station_approval=station_approvals.get(t.id),enable_cluster=True,neighbor_approval=neighbor_approvals.get(t.id),history_approval=history_approvals.get(t.id),manual_detail=manual_enabled,resource_approval=resource_approvals.get(t.id),anchor_approval=anchor_approvals.get(t.id),port_approval=port_approvals.get(t.id),rf_approval=rf_approvals.get(t.id),arm_approval=arm_approvals.get(t.id),stats_approval=stats_approvals.get(t.id),monitor_approval=monitor_approvals.get(t.id),cluster_peer_approval=cluster_peer_approvals.get(t.id),client_trail_approval=client_trail_approvals.get(t.id),core_only=core_only,cluster_in_core=True,collection_policy=collection_policy,maintenance_store=maintenance_store,ap_surge_host=t.ip) for t,offset in zip(cfg.targets,offsets)]
    configure_detail_jobs(cfg,workers,store,time.time(),stop)
    # Always open the local history ledger so old incidents remain
    # inspectable after an attestation is revoked or expires.
    quality=QualityLedger(store)
    history = (AssociationHistory(store, cfg.site, defaults.history_secret(cfg), history_approvals)
               if history_approvals and not core_only else None)
    live_clients=LiveClients(client_approvals,station_approvals=station_approvals,correlation_approvals=correlation_approvals) if client_approvals else None
    live_neighbors=LiveNeighbors(neighbor_approvals,quality.incidents) if neighbor_approvals else None
    cause_input_provider=None if core_only else build_cause_input_provider(cfg,approvals,live_clients=live_clients,live_neighbors=live_neighbors, observed_defaults=True)
    targets_map={t.id:t.ip for t in cfg.targets}
    rf_collector=RFCollector(
        store, targets_map, site=cfg.site, aliases=cluster_aliases,
        proof_provider=proof,
    )
    if rf_collector._active_initialized:
        rf_collector.sync(active_slots=set(targets_map), now=int(time.time()))
    from .hang_detection import PassiveMonitor
    def current_hang_policy():
        return load_hang_policy(cfg.root, getattr(cfg, "hang_detection", None))
    optional_hang = None
    if hang_source_adapter is None:
        from .hang_site_failure import MANIFEST, SiteFailureAdapter
        if safe_path(cfg.root, MANIFEST).is_file():
            hang_source_adapter = SiteFailureAdapter(cfg.root, store, cfg.site, targets_map, current_hang_policy)
    if hang_source_adapter is not None:
        from .hang_optional import OptionalRuntime
        optional_hang = OptionalRuntime(hang_source_adapter, current_hang_policy)
        for worker in workers:
            worker.hang_optional = optional_hang
    hang_detector = PassiveMonitor(store, targets_map, current_hang_policy, optional_hang)
    hang_detector.cluster_aliases = cluster_aliases
    hang_detector.resume()
    engine=Engine(workers,store,site=cfg.site,hang_detector=hang_detector,
                  quality_ledger=quality,live_clients=live_clients,
                  cluster_monitor=ClusterMonitor(targets_map, aliases=cluster_aliases),
                  live_neighbors=live_neighbors,association_history=history,selected_history=selected_history,auto_common_incidents=keep_summaries,
                  normalized_cause_inputs=cause_input_provider,
                  rf_collector=rf_collector)
    resources.callback(engine.close)
    previous_at, _, _ = recovery
    now = int(time.time())
    if previous_at is not None and previous_at <= now:
        try:
            interval = desktop_poll_interval(previous_at, now) if desktop_poll_interval else None
            begin_history(store, "desktop", recovery, now, interval)
        except (OSError, RuntimeError, ValueError, OverflowError, sqlite3.Error) as exc:
            # A missing cadence must not block the writer or invent a gap.
            record_suppressed_exception("collection_restart.interval", exc)
    backup_root=storage_paths.backup;audit_path=safe_path(cfg.root,"logs/web-audit.db")
    maintenance=BackgroundMaintenance(Maintenance(store,backup_root,
        retention=Retention(store,backup_root,audit_path) if retention_enabled else None,
        audit_path=audit_path,archive_days=archive_days,
        retire_cl02=bool(retention_enabled and cl02_retention_enabled), core_only=True,
        raw_history_choice=RawHistoryChoice(cfg.root), desktop=True,
        backup_schedule_root=cfg.root,
        backup_owner_authorized=backup_admitted if callable(backup_owner_authorized) else None,
        existing_backup_root=selected_backup))
    resources.callback(maintenance.close)
    return DiagnosticRuntime(engine, maintenance, quality, history, selected_disclosure_days,
                             manual_enabled, retention_enabled, archive_days, v15_services)
