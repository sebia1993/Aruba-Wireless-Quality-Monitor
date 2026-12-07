"""Read-only diagnostic service with protected local configuration and optional HTTPS."""
from dataclasses import dataclass
from threading import Lock
from contextlib import contextmanager, ExitStack
from pathlib import Path
import hashlib,ipaddress,json,time,shutil,threading,sqlite3
from .web_config import load_web_config
from .field_validation import load_approvals
from .quality_ledger import QualityLedger
from .live_clients import LiveClients,load_client_approvals
from .station_validation import load_station_approvals
from .client_correlation import load_correlation_approvals
from .cluster import ClusterMonitor
from .rf_store import RFCollector
from .controller_resources import load_resource_approvals
from .ap_anchors import load_anchor_approvals
from .live_ap_ports import load_port_approvals
from .live_rf_summary import load_rf_approvals
from .live_arm_history import load_arm_approvals
from .live_radio_stats import load_stats_approvals
from .live_monitor_ap import load_monitor_approvals
from .live_cluster_peer import load_cluster_peer_approvals
from .live_client_trail import load_client_trail_approvals
from .retention import Retention,load_retention,load_cl02_retention
from .selected_history import load_selected_history_policy
from .archive_retention import load_archive_retention
from .live_neighbors import LiveNeighbors,load_neighbor_approvals
from .association_history import AssociationHistory,load_history_approvals,load_key
from .diagnostic_view import DiagnosticView
from .search_filters import inventory_search_claims
from .manual_jobs import load_manual_policy
from .durable_jobs import ProtectedJobs
from .operations import configured_ops
from .diagnostic_web import create_listener
from .collector import PinnedSSH
from .collection_owner import collection_lease
from .ssh_shell import ShellSession
from .worker import ControllerWorker
from .storage import Store,disk_level
from .engine import Engine
from .maintenance import BackgroundMaintenance,Maintenance,write_json
from .service_config import load_config,secret,safe_path,load_profile
from .cause_candidates import (
    AttestedCauseInputProvider,
    ServiceCauseInputAdapter,
    load_cause_input_approvals,
)
from .windows_security import check_identity,check_layout

class SharedCredentialRejected(RuntimeError):pass
class CredentialUnavailable(RuntimeError):pass
class LoginBusy(RuntimeError):pass

class ConnectionGate:
    """Serialize new SSH authentication and suppress shared-account retries."""
    def __init__(self,known_hosts,load_secret=secret,transport_factory=PinnedSSH,shell_factory=ShellSession,stop=None):
        self.known_hosts=known_hosts;self.load_secret=load_secret
        self.transport_factory=transport_factory;self.shell_factory=shell_factory
        self.lock=Lock();self.rejected=set();self.stop=stop
    def connect(self,target):
        key=target.username.casefold()
        if not self.lock.acquire(blocking=False):raise LoginBusy("another authentication is running")
        try:
            if self.stop is not None and self.stop.is_set():raise LoginBusy("service is stopping")
            if key in self.rejected:raise SharedCredentialRejected("credential rejected earlier")
            try:password=self.load_secret(target)
            except Exception:raise CredentialUnavailable("collection credential unavailable") from None
            ssh=self.transport_factory(target.ip,str(self.known_hosts))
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
    try:
        with ExitStack() as resources:
            try:
                yield resources
            finally:
                # Block new work and authentication before closing listeners and workers.
                stop.set()
        state = "stopped"
    finally:
        try:
            write_json(status_path, {"state": state, "at": int(wall()),
                                     "web_enabled": False, "field_validated": False})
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

    def publish_if_due(self, engine, result, level, now, wall):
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
        signature = available, current if available else (), obs_sig, client_sig, cluster_sig, fb_sig, rf_sig
        if signature == self.previous and now - self.last_publish < 5:
            return False
        self.view.publish(result, current, available=available,
                          quality=getattr(engine,"field_quality",{}),
                          client_views=getattr(engine,"live_client_views",()),
                          client_enabled=bool(getattr(engine,"live_clients",None)),
                          neighbor_views=getattr(engine,"neighbor_views",{}),
                          neighbor_enabled=bool(getattr(engine,"live_neighbors",None)),
                          anchor_views=getattr(engine,"anchor_views",{}),
                          inventory_claims=inventory_search_claims(getattr(engine,"snapshots",{}),
                              getattr(engine,"workers",{}),int(wall())) if available else {})
        self.previous = signature
        self.last_publish = now
        return True


def _poll(engine,maintenance,stop,status_path,usage=shutil.disk_usage,wall=time.time,interval=.25,
          view=None,operations=None,clock=time.monotonic):
    last_status = last_disk = last_ops = float("-inf")
    publication = DashboardPublication(view) if view is not None else None
    level = "unknown"
    while not stop.is_set():
        now=clock()
        if now-last_disk>=5:
            space=usage(engine.store.root);level=disk_level(space.free,space.total);last_disk=now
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
                "web_enabled":view is not None,"field_validated":False})
            last_status=now
        if level!="critical" and isinstance(engine,Engine):
            engine.wait_for_work(stop,interval)
        else:
            stop.wait(interval)

def build_cause_input_provider(cfg, radio_approvals, *, live_clients=None, live_neighbors=None,
                               measurement_source=None, now=None):
    """Build the default-off attested cause-input provider for the diagnostic service.

    Returns None unless config/cause-input-validation.json explicitly enables and
    attests verified field semantics bound to the exact Radio approval.
    """
    cause_approvals = load_cause_input_approvals(cfg, radio_approvals, now=now)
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
        radios=load_approvals(cfg)
        if radios.get(controller)!=worker.field_approval:return False
        if job.name=="show ap arm neighbors bssid":
            approved=load_neighbor_approvals(cfg,radios).get(controller)
            return approved is not None and approved==worker.neighbor_approval
        clients=load_client_approvals(cfg,radios)
        if clients.get(controller) is None or clients[controller]!=worker.client_approval:return False
        if job.request_id.startswith("manual-") and not load_manual_policy(cfg):return False
        if job.name=="show ap debug client-stats":
            station=load_station_approvals(cfg,clients).get(controller)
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


def load_cluster_aliases(cfg):
    """Load optional non-secret WLC cluster self-IP aliases (fail-closed on malformed config)."""
    p = safe_path(cfg.root, "config/cluster-aliases.json")
    if not p.exists():
        return {}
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


def build_diagnostic_runtime(cfg, resources, connect, stop, *, before_store=None, store_factory=None,
                             rf_proof_provider=None):
    """Both owners use the same approved workers, analysis, ledger and maintenance."""
    profile=load_profile(cfg)
    cluster_aliases=load_cluster_aliases(cfg)
    manual_enabled=load_manual_policy(cfg)
    retention_enabled=load_retention(cfg)
    cl02_retention_enabled=load_cl02_retention(cfg)
    selected_history,selected_disclosure_days=load_selected_history_policy(cfg)
    archive_days = load_archive_retention(cfg)
    approvals=load_approvals(cfg)
    resource_approvals=load_resource_approvals(cfg,approvals)
    anchor_approvals=load_anchor_approvals(cfg,approvals)
    port_approvals=load_port_approvals(cfg,approvals)
    rf_approvals=load_rf_approvals(cfg,approvals)
    arm_approvals=load_arm_approvals(cfg,approvals)
    stats_approvals=load_stats_approvals(cfg,approvals)
    monitor_approvals=load_monitor_approvals(cfg,approvals)
    cluster_peer_approvals=load_cluster_peer_approvals(cfg,approvals)
    client_trail_approvals=load_client_trail_approvals(cfg,approvals)
    client_approvals=load_client_approvals(cfg,approvals)
    station_approvals=load_station_approvals(cfg,client_approvals)
    correlation_approvals=load_correlation_approvals(cfg,station_approvals,retention_enabled=retention_enabled)
    neighbor_approvals=load_neighbor_approvals(cfg,approvals)
    history_approvals=load_history_approvals(cfg,approvals,retention_enabled)
    history_key=load_key(cfg) if history_approvals else None
    # Preflight optional cause-input manifest fail-closed before touching credentials/sessions.
    load_cause_input_approvals(cfg,approvals)
    if before_store:
        before_store()
    store=(store_factory or Store)(safe_path(cfg.root,"data"),mode="diagnostic",pooled=True)
    resources.callback(store.close)
    workers=[ControllerWorker(t.id,lambda t=t:connect(t),mode=profile,offset=i*15,enable_bss=True,field_approval=approvals.get(t.id),live_detail=True,client_approval=client_approvals.get(t.id),station_approval=station_approvals.get(t.id),enable_cluster=True,neighbor_approval=neighbor_approvals.get(t.id),history_approval=history_approvals.get(t.id),manual_detail=manual_enabled,resource_approval=resource_approvals.get(t.id),anchor_approval=anchor_approvals.get(t.id),port_approval=port_approvals.get(t.id),rf_approval=rf_approvals.get(t.id),arm_approval=arm_approvals.get(t.id),stats_approval=stats_approvals.get(t.id),monitor_approval=monitor_approvals.get(t.id),cluster_peer_approval=cluster_peer_approvals.get(t.id),client_trail_approval=client_trail_approvals.get(t.id)) for i,t in enumerate(cfg.targets)]
    configure_detail_jobs(cfg,workers,store,time.time(),stop)
    # Always open the local history ledger so old incidents remain
    # inspectable after an attestation is revoked or expires.
    quality=QualityLedger(store)
    history=AssociationHistory(store,cfg.site,history_key,history_approvals) if history_key else None
    live_clients=LiveClients(client_approvals,station_approvals=station_approvals,correlation_approvals=correlation_approvals) if client_approvals else None
    live_neighbors=LiveNeighbors(neighbor_approvals,quality.incidents) if neighbor_approvals else None
    cause_input_provider=build_cause_input_provider(cfg,approvals,live_clients=live_clients,live_neighbors=live_neighbors)
    targets_map={t.id:t.ip for t in cfg.targets}
    rf_collector=RFCollector(
        store, targets_map, site=cfg.site, aliases=cluster_aliases,
        proof_provider=rf_proof_provider if rf_proof_provider is not None else _service_proof_provider(cfg),
    )
    if rf_collector._active_initialized:
        rf_collector.sync(active_slots=set(targets_map), now=int(time.time()))
    engine=Engine(workers,store,site=cfg.site,
                  quality_ledger=quality,live_clients=live_clients,
                  cluster_monitor=ClusterMonitor(targets_map),
                  live_neighbors=live_neighbors,association_history=history,selected_history=selected_history,auto_common_incidents=retention_enabled,
                  normalized_cause_inputs=cause_input_provider,
                  rf_collector=rf_collector)
    resources.callback(engine.close)
    backup_root=safe_path(cfg.root,"backup");audit_path=safe_path(cfg.root,"logs/web-audit.db")
    maintenance=BackgroundMaintenance(Maintenance(store,backup_root,
        retention=Retention(store,backup_root,audit_path) if retention_enabled else None,
        audit_path=audit_path,archive_days=archive_days,
        retire_cl02=bool(retention_enabled and cl02_retention_enabled)))
    resources.callback(maintenance.close)
    return DiagnosticRuntime(engine, maintenance, quality, history, selected_disclosure_days,
                             manual_enabled, retention_enabled, archive_days)


def run_service(root,stop,on_ready=None):
    cfg=load_config(root)
    check_identity(cfg.account);check_layout(cfg)
    status_path = safe_path(cfg.root,"logs/service-status.json")
    with exclusive(cfg.root), collection_lease(), service_lifetime(stop, status_path, time.time) as resources:
        web=load_web_config(cfg)
        def verify_credentials():
            # Preflight all blobs and known host entries before creating any session.
            import paramiko
            keys=paramiko.HostKeys(str(cfg.known_hosts))
            for t in cfg.targets:
                if keys.lookup(t.ip) is None:raise ValueError("unapproved host key")
                secret(t)
        operations=configured_ops(cfg)
        gate=ConnectionGate(cfg.known_hosts,stop=stop)
        runtime=build_diagnostic_runtime(cfg,resources,gate.connect,stop,before_store=verify_credentials)
        engine,maintenance=runtime.engine,runtime.maintenance
        manual_enabled,retention_enabled,archive_days=runtime.manual_enabled,runtime.retention_enabled,runtime.archive_days
        view=DiagnosticView(engine.store,time.time,incidents=runtime.quality.incidents,association_history=runtime.history,
                            selected_history=engine.selected_history,selected_controllers=(t.id for t in cfg.targets),
                            selected_disclosure_days=runtime.disclosure_days) if web else None
        if web:
            server=create_listener(web,cfg,engine.workers,gate,view,stop,manual_enabled=manual_enabled,
                operations=operations,maintenance_status=lambda: maintenance.web_status(retention_enabled,archive_days))
            resources.callback(server.server_close)
            thread=threading.Thread(target=server.serve_forever,name="awqm-https",daemon=True)
            thread.start()
            resources.callback(thread.join)
            resources.callback(server.shutdown)
            resources.callback(view.publish, {"paused": True}, available=False)
        if on_ready is not None and not stop.is_set():
            on_ready()
        _poll(engine,maintenance,stop,status_path,view=view,operations=operations)
