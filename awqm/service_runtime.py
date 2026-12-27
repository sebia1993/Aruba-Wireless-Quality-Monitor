"""Read-only diagnostic service with protected local configuration and optional HTTPS."""
from dataclasses import dataclass
from threading import Lock
from contextlib import contextmanager, ExitStack
from pathlib import Path
from typing import TYPE_CHECKING
import hashlib,ipaddress,json,time,shutil,threading,sqlite3,sys
from .web_config import load_web_config
from .data_reset_fence import require_startup_clear, reset_startup_fence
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
from .diagnostic_view import DiagnosticView
from .search_filters import inventory_search_claims
from .manual_jobs import load_manual_policy
from .durable_jobs import ProtectedJobs
from .operations import configured_ops
from .diagnostic_web import create_listener
from .collector import PinnedSSH
from .hang_roles import RoleGate
from .collection_owner import collection_lease
from .collection_restart import begin_history, recover_at_startup
from .fs_safe import cleanup_stale_temp_files
from .health_metrics import HealthSampler
from .ssh_shell import ShellSession
from .worker import ControllerWorker
from .scheduler import stagger_offsets
from .storage import DatabaseIntegrityFailure, FutureDatabaseSchema, ObservationDiskProtection, Store, disk_level, disk_level_with_recovery
from .engine import Engine
from .maintenance import BackgroundMaintenance,Maintenance,write_json
from .service_config import load_config,secret,safe_path,load_profile,core_only_enabled,load_hang_policy
from .internal_diagnostics import install_runtime_crash_guards, record_suppressed_exception
from .cause_candidates import (
    AttestedCauseInputProvider,
    ServiceCauseInputAdapter,
    load_cause_input_approvals,
)
from .windows_security import check_identity,check_layout
from .watchdog import ThreadWatchdog

class SharedCredentialRejected(RuntimeError):pass
class CredentialUnavailable(RuntimeError):pass
class LoginBusy(RuntimeError):pass


class _RolePinnedSSH(PinnedSSH):
    """Limit Paramiko host keys before login to the very keys admitted by the pilot."""
    def __init__(self, host, known_hosts, allowed):
        super().__init__(host, known_hosts)
        self.allowed = allowed

    def _configure_trust(self, client):
        import paramiko
        from .collector import HostKeyUnapproved
        from .device_profiles import _configured_keys
        keys, _ = _configured_keys(self.host, self.port, "", self.known_hosts)
        approved = [key for key in keys if key.fingerprint in self.allowed]
        if not approved:
            raise HostKeyUnapproved("no approved role key")
        for key in approved:
            client.get_host_keys().add(self.host, key.get_name(), key)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())


class ConnectionGate:
    """Serialize new SSH authentication and suppress shared-account retries."""
    def __init__(self,known_hosts,load_secret=secret,transport_factory=PinnedSSH,shell_factory=ShellSession,stop=None):
        self.known_hosts=known_hosts;self.load_secret=load_secret
        self.transport_factory=transport_factory;self.shell_factory=shell_factory
        self.lock=Lock();self.rejected=set();self.stop=stop
    def connect(self,target,*,role_keys=None):
        key=target.username.casefold()
        if not self.lock.acquire(blocking=False):raise LoginBusy("another authentication is running")
        try:
            if self.stop is not None and self.stop.is_set():raise LoginBusy("service is stopping")
            if key in self.rejected:raise SharedCredentialRejected("credential rejected earlier")
            try:password=self.load_secret(target)
            except Exception:raise CredentialUnavailable("collection credential unavailable") from None
            ssh=(_RolePinnedSSH(target.ip,str(self.known_hosts),role_keys)
                 if role_keys is not None and self.transport_factory is PinnedSSH
                 else self.transport_factory(target.ip,str(self.known_hosts)))
            try:
                ssh.connect(target.username,password)
                return self.shell_factory(ssh)
            except Exception as exc:
                ssh.close()
                if type(exc).__name__ in ("AuthenticationException","BadAuthenticationType","PasswordRequiredException"):
                    self.rejected.add(key)
                    raise SharedCredentialRejected("credential rejected") from None
                raise
            finally:del password
        finally:self.lock.release()

@contextmanager
def exclusive(root):
    """Named Windows mutex held for the lifetime of this service process."""
    import win32event,win32api,winerror
    name="Global\\AWQM-"+hashlib.sha256(str(root).casefold().encode()).hexdigest()[:32]
    h=win32event.CreateMutex(None,False,name)
    try:
        if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:raise RuntimeError("AWQM instance already exists")
        yield
    finally:h.Close()

@contextmanager
def service_lifetime(stop, status_path, wall):
    """Publish the terminal state after every registered resource has closed."""
    state = "failed"
    storage_error = None
    try:
        with ExitStack() as resources:
            try:
                yield resources
            finally:
                # Block new work and authentication before closing listeners and workers.
                stop.set()
        state = "stopped"
    except (FutureDatabaseSchema, DatabaseIntegrityFailure, ObservationDiskProtection) as exc:
        storage_error = exc.code
        raise
    finally:
        try:
            status = {"state": state, "at": int(wall()), "web_enabled": False, "field_validated": False}
            if storage_error is not None:
                status["storage_error"] = storage_error
            write_json(status_path, status)
        except OSError:
            if state == "stopped":
                raise
            # Keep the original failure when even its status file cannot be written.


def pump(engine,maintenance,stop,status_path,usage=shutil.disk_usage,wall=time.time,interval=.25,
         view=None,operations=None,clock=time.monotonic):
    """Run a preconstructed engine and take ownership of its shutdown."""
    with service_lifetime(stop, status_path, wall) as resources:
        resources.callback(engine.close)
        if view is not None:
            resources.callback(view.publish, {"paused": True}, available=False)
        _poll(engine,maintenance,stop,status_path,usage,wall,interval,view,operations,clock)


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
        signature = (available, current if available else (), obs_sig, client_sig,
                     cluster_sig, fb_sig, rf_sig, owner_site, owner_refs, area_refs, desktop_ap_clients)
        if signature == self.previous and now - self.last_publish < 5:
            return False
        proof_args = {"desktop_ap_clients":desktop_ap_clients} if desktop_ap_clients else {}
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


def _poll(engine,maintenance,stop,status_path,usage=shutil.disk_usage,wall=time.time,interval=.25,
          view=None,operations=None,clock=time.monotonic,web_listener=None):
    last_status = last_disk = last_ops = float("-inf")
    publication = DashboardPublication(view) if view is not None else None
    level = "unknown"
    health = HealthSampler("service", clock=clock)
    while not stop.is_set():
        now=clock()
        if now-last_disk>=5:
            space=usage(engine.store.root);level=disk_level_with_recovery(level,space.free,space.total);last_disk=now
        if operations is not None and now-last_ops>=1:
            try:engine.apply_operations(operations.snapshot())
            except (OSError,ValueError,RuntimeError,sqlite3.Error) as exc:
                engine.apply_operations(None,error=type(exc).__name__)
            last_ops=now
        if level=="critical":
            # Do not harvest or dispatch new work while critical. Bounded
            # in-flight tasks may finish; stale samples are not synthesized.
            result={"mode":"diagnostic","field_validated":False,"paused":True,"storage_error":"disk_protection"}
        else:
            if isinstance(engine,Engine):engine._wake.clear()
            result=engine.pulse() or engine.last_result
            if not engine.error:engine.last_maintenance=maintenance.tick()
        if publication is not None:
            publication.publish_if_due(engine, result, level, now, wall)
        if now-last_status>=5:
            write_json(status_path,{"state":"running","at":int(wall()),"disk_level":level,
                "result":result,"maintenance":getattr(engine,"last_maintenance",{}),
                "operations":result.get("operations"),
                "health":health.sample(engine.store.root, now=now),
                "web_enabled":view is not None,
                "web_health":web_listener[1].state(alive=web_listener[0].is_alive()) if web_listener else None,
                "field_validated":False})
            last_status=now
        if level!="critical" and isinstance(engine,Engine):
            engine.wait_for_work(stop,interval)
        else:
            stop.wait(interval)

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


def _service_proof_provider(cfg):
    """Derive deterministic SSH host-key proofs from cfg.known_hosts without storing raw keys."""
    kh = getattr(cfg, "known_hosts", None)
    if not kh:
        return None
    path = Path(kh)
    if not path.is_file() or path.is_symlink():
        return None
    def _lookup(slot, ip):
        try:
            import paramiko
            keys = paramiko.HostKeys(str(path))
            entry = keys.lookup(ip)
            if not entry:
                return ""
            return ",".join(sorted(k.fingerprint for k in entry.values()))
        except Exception:
            return ""
    return _lookup


def _service_runtime_storage(cfg, *, verified_sid=None):
    """Resolve the one SCM startup topology; only the service token may read it."""
    from .storage_locations import resolve_runtime_storage_locations
    from .windows_security import check_acl
    if sys.platform!="win32":
        return resolve_runtime_storage_locations(cfg.root,owner="service")
    sid=check_identity(cfg.account) if verified_sid is None else verified_sid
    return resolve_runtime_storage_locations(cfg.root,owner="service",
                                           check_service_acl=lambda path:check_acl(path,sid))


def build_diagnostic_runtime(cfg, resources, connect, stop, *, before_store=None, store_factory=None,
                             rf_proof_provider=None, core_only=None, role_gate=None, hang_source_adapter=None, desktop=False,
                             backup_owner_authorized=None, startup_storage=None, desktop_poll_interval=None):
    """Both owners use the same approved workers, analysis, ledger and maintenance."""
    from .storage_locations import (resolve_runtime_storage_locations,
                                    require_desktop_startup_storage,_SELECTION_LOCK)
    storage_owner="desktop" if desktop else "service"
    if desktop:
        storage_paths=(startup_storage if startup_storage is not None
                       else resolve_runtime_storage_locations(cfg.root,owner=storage_owner))
        require_desktop_startup_storage(cfg.root,storage_paths)
    else:
        from .storage_locations import RuntimeStorageLocations,_runtime_state_directory
        storage_paths=(_service_runtime_storage(cfg) if startup_storage is None else startup_storage)
        if (type(storage_paths) is not RuntimeStorageLocations
                or storage_paths.state!=_runtime_state_directory(cfg.root)
                or storage_paths.binding and storage_paths.binding[0]!="service"):
            raise ValueError("not the SCM startup storage topology")
        if storage_paths.revision:
            from .service_storage_topology import SERVICE_STORAGE_SELECTION_ENABLED
            if not SERVICE_STORAGE_SELECTION_ENABLED or not storage_paths.binding:
                raise ValueError("selected Service storage is not qualified")
    selected_backup=bool(storage_paths.revision)
    def backup_admitted():
        if (not storage_paths.backup_available or not callable(backup_owner_authorized)
                or backup_owner_authorized() is not True):return False
        if not selected_backup:return True
        try:
            from dataclasses import replace
            current=(resolve_runtime_storage_locations(cfg.root,owner=storage_owner) if desktop
                     else _service_runtime_storage(cfg))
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
    proof = rf_proof_provider if rf_proof_provider is not None else _service_proof_provider(cfg)
    approvals = defaults.radios(cfg, proof)

    def radio_policy(name, loader, factory, *args):
        if core_only:
            if name != "association-history" or defaults.missing(cfg, name):
                return {}
            try:
                return load_history_approvals(cfg, approvals, load_retention(cfg))
            except (OSError, RuntimeError, ValueError) as exc:
                record_suppressed_exception("service_runtime.core_user_table_approval", exc)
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
        rf = V15Services(cfg.root, storage_paths.collection, owner="desktop" if cfg.site == "desktop" else "service")
        resources.callback(rf.close)
        opened.on_radio_recovered = lambda samples: rf.ingest_radios(samples, maintenance_store=maintenance_store)
        return opened, rf, recover_at_startup(opened)
    if desktop:
        with _SELECTION_LOCK:
            require_desktop_startup_storage(cfg.root,storage_paths)
            store,v15_services,recovery=open_store()
    else:
        store,v15_services,recovery=open_store()
    # Nominal service radio period; the worker still owns effective intervals.
    offsets = stagger_offsets(len(cfg.targets), 60)
    effective_mode = profile if (safe_path(cfg.root, "config/collection.json").exists()) else collection_policy.cadence_profile
    workers=[ControllerWorker(t.id,lambda t=t:connect(t),mode=effective_mode,offset=offset,enable_bss=True,field_approval=approvals.get(t.id),live_detail=True,client_approval=client_approvals.get(t.id),station_approval=station_approvals.get(t.id),enable_cluster=True,neighbor_approval=neighbor_approvals.get(t.id),history_approval=history_approvals.get(t.id),manual_detail=manual_enabled,resource_approval=resource_approvals.get(t.id),anchor_approval=anchor_approvals.get(t.id),port_approval=port_approvals.get(t.id),rf_approval=rf_approvals.get(t.id),arm_approval=arm_approvals.get(t.id),stats_approval=stats_approvals.get(t.id),monitor_approval=monitor_approvals.get(t.id),cluster_peer_approval=cluster_peer_approvals.get(t.id),client_trail_approval=client_trail_approvals.get(t.id),core_only=core_only,cluster_in_core=True,collection_policy=collection_policy,maintenance_store=maintenance_store,ap_surge_host=t.ip) for t,offset in zip(cfg.targets,offsets)]
    if role_gate is not None:
        from .hang_trust import approve_service_key
        for worker, target in zip(workers, cfg.targets):
            worker.role_gate = role_gate
            worker.role_ip = target.ip
            worker.role_connect = lambda keys, t=target: connect(t, role_keys=keys)
            worker.role_key_writer = lambda ip, key, expected: approve_service_key(cfg.known_hosts,ip,key,expected)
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
    from .service_config import load_hang_policy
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
            if desktop:
                interval = desktop_poll_interval(previous_at, now) if desktop_poll_interval else None
            else:
                # Respect the longer scheduled period at a quiet-hours transition.
                interval = int(max(workers[0].schedule.nominal_interval("show ap radio-summary", at)
                                   for at in (now, previous_at)))
            begin_history(store, storage_owner, recovery, now, interval)
        except (OSError, RuntimeError, ValueError, OverflowError, sqlite3.Error) as exc:
            # A missing cadence must not block the writer or invent a gap.
            record_suppressed_exception("collection_restart.interval", exc)
    backup_root=storage_paths.backup;audit_path=safe_path(cfg.root,"logs/web-audit.db")
    maintenance=BackgroundMaintenance(Maintenance(store,backup_root,
        retention=Retention(store,backup_root,audit_path) if retention_enabled else None,
        audit_path=audit_path,archive_days=archive_days,
        retire_cl02=bool(retention_enabled and cl02_retention_enabled), core_only=True,
        raw_history_choice=RawHistoryChoice(cfg.root), desktop=desktop,
        backup_schedule_root=cfg.root,
        backup_owner_authorized=backup_admitted if callable(backup_owner_authorized) else None,
        existing_backup_root=selected_backup,
        scheduled_service_owner=storage_paths.binding if not desktop and selected_backup else None))
    resources.callback(maintenance.close)
    return DiagnosticRuntime(engine, maintenance, quality, history, selected_disclosure_days,
                             manual_enabled, retention_enabled, archive_days, v15_services)


def run_service(root,stop,on_ready=None):
    require_startup_clear(root)
    cfg=load_config(root)
    sid=check_identity(cfg.account);check_layout(cfg)
    status_path = safe_path(cfg.root,"logs/service-status.json")
    with (exclusive(cfg.root), collection_lease(), reset_startup_fence(cfg.root),
          install_runtime_crash_guards(status_path.parent),
          service_lifetime(stop, status_path, time.time) as resources):
        storage_paths=_service_runtime_storage(cfg,verified_sid=sid)
        web=load_web_config(cfg)
        data_path = storage_paths.collection
        mount = data_path if data_path.exists() else cfg.root
        space = shutil.disk_usage(mount)
        if disk_level(space.free, space.total) == "critical":
            raise ObservationDiskProtection("disk_protection")
        cleanup_stale_temp_files((data_path, status_path.parent))
        role_gate = None
        hang_policy = load_hang_policy(cfg.root, getattr(cfg, "hang_detection", None))
        if (hang_policy.enabled or safe_path(cfg.root, "config/hang-role-scope.json").exists()
                or safe_path(cfg.root, "data/controller-roles.sqlite3").exists()):
            from .device_profiles import _configured_keys
            from .hang_role_scope import load_field_role_probe
            def known_role_keys(slot, ip):
                if not any(t.id == slot and t.ip == ip for t in cfg.targets):
                    return ()
                try:
                    keys, _ = _configured_keys(ip,22,"",str(cfg.known_hosts))
                except (OSError, RuntimeError, ValueError):
                    return ()
                return tuple(key.fingerprint for key in keys)
            role_gate = RoleGate(safe_path(cfg.root,"data/controller-roles.sqlite3"),trusted_keys=known_role_keys,
                probe=load_field_role_probe(cfg.root,allow_fallback=hang_policy.role_probe_allow_switches_fallback),
                allow_passive_unmapped=True)
        def verify_credentials():
            # Preflight all blobs and known host entries before creating any session.
            import paramiko
            keys=paramiko.HostKeys(str(cfg.known_hosts))
            for t in cfg.targets:
                if role_gate is not None and not role_gate.trusted_keys(t.id,t.ip):
                    continue
                if keys.lookup(t.ip) is None:raise ValueError("unapproved host key")
                secret(t)
        operations=configured_ops(cfg)
        gate=ConnectionGate(cfg.known_hosts,stop=stop)
        runtime=build_diagnostic_runtime(cfg,resources,gate.connect,stop,before_store=verify_credentials,
                                         role_gate=role_gate,backup_owner_authorized=lambda:not stop.is_set(),
                                         startup_storage=storage_paths)
        engine,maintenance=runtime.engine,runtime.maintenance
        manual_enabled,retention_enabled,archive_days=runtime.manual_enabled,runtime.retention_enabled,runtime.archive_days
        view=DiagnosticView(engine.store,time.time,incidents=runtime.quality.incidents,association_history=runtime.history,
                            selected_history=engine.selected_history,selected_controllers=(t.id for t in cfg.targets),
                            selected_disclosure_days=runtime.disclosure_days) if web else None
        web_listener = None
        if web:
            view.hang_storage_problem=lambda: bool(engine.hang_errors)
            server=create_listener(web,cfg,engine.workers,gate,view,stop,manual_enabled=manual_enabled,
                operations=operations,maintenance_status=lambda: maintenance.web_status(retention_enabled,archive_days),
                ap_loss=engine.ap_loss_reference,ap_group_loss=engine.ap_group_loss_reference,
                ap_loss_events=engine.ap_loss_events, ap_intermittent=engine.ap_intermittent_reference,
                ap_intermittent_events=engine.ap_intermittent_events, command_timeline=engine.command_timeline_source,
                ap_flap_timeline=engine.ap_flap_timeline_events)
            resources.callback(server.server_close)
            thread=threading.Thread(target=server.serve_forever,name="awqm-https",daemon=True)
            watch = ThreadWatchdog()
            server.service_actions = watch.heartbeat
            thread.start()
            web_listener = (thread, watch)
            resources.callback(thread.join)
            resources.callback(server.shutdown)
            resources.callback(view.publish, {"paused": True}, available=False)
        from .hang_local_api import local_service_api
        try:
            resources.enter_context(local_service_api(cfg,web,view,engine.workers,stop))
        except Exception as exc:
            # A missing/invalid delegation cannot make the existing protected
            # web service unavailable or turn desktop into a second writer.
            record_suppressed_exception("hang_local_api.unavailable",exc)
        if on_ready is not None and not stop.is_set():
            on_ready()
        _poll(engine,maintenance,stop,status_path,view=view,operations=operations,web_listener=web_listener)
