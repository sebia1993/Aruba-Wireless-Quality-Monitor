"""Independent worker orchestration and single-writer collection coordinator.

This module is exercised by injected fixture sessions. No production web
listener, credentials, device access, or Windows service is started here.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict,replace
from threading import Event,Lock
import time
import sqlite3
import shutil
from .storage import ObservationDiskProtection,disk_level_with_recovery
from .internal_diagnostics import record_suppressed_exception
from .field_validation import pin_frame
from .aos8 import merge_radios,merge_association_tables
from .service_ap_scope import wips_inventory_macs, wips_inventory_names
from .durable_jobs import DurableJobs
from .live_neighbors import COMMAND as NEIGHBOR
from .ap_anchors import reconcile as reconcile_anchors
from .controller_load_review import ControllerLoadHistory,review_controller_load
from .cluster_transition_review import ClusterTransitionReview
from .cluster_transition_archive import ClusterTransitionArchive
from .common_incidents import CommonIncidents
from .selected_history import DEFAULT_PENDING_LIMIT, SelectedHistory
from .cause_candidates import AttestedCauseInputProvider,normalize_collection_inputs
from .radio_observation_status import (
    RADIO_COMMAND,
    build_unidentified_references,
    diagnose_strict_gap,
    evaluate_display_freshness,
)
from .client_count_aggregation import (
    ASSOCIATION_COMMAND,
    evaluate_association_freshness,
)
from .cluster_load import verified_active_ap_fallback
from .ap_owner_transition import APOwnerRegistry
from .ap_area_loss import APAreaLossRegistry
from .service_collection_watch import ServiceCollectionWatch
from .worker import ControllerWorker
import json

class Engine:
    def __init__(self,workers,store,site="local-trial",clock=time.monotonic,wall=time.time,*,durable_jobs=False,quality_ledger=None,live_clients=None,cluster_monitor=None,live_neighbors=None,association_history=None,selected_history=False,auto_common_incidents=False,normalized_cause_inputs=None,rf_collector=None,hang_detector=None):
        self.workers={w.controller:w for w in workers}
        if not workers or len(self.workers)!=len(workers):
            raise ValueError("unique workers required")
        if store.mode!="diagnostic":raise ValueError("diagnostic storage required")
        if normalized_cause_inputs is not None:
            if not isinstance(normalized_cause_inputs,AttestedCauseInputProvider):
                raise TypeError("normalized_cause_inputs requires AttestedCauseInputProvider")
        self.auto_common_incidents=bool(auto_common_incidents)
        if durable_jobs:
            for w in workers:
                w.jobs=DurableJobs(store.root/"jobs.db",w.controller,now=wall())
        self.store=store;self.site=site;self.clock=clock;self.wall=wall
        self.selected_history=SelectedHistory(store, pending_limit=max(DEFAULT_PENDING_LIMIT, len(workers))) if selected_history else None
        self.selected_pending=self.selected_history.pending() if self.selected_history else {}
        # At most one immutable accepted receipt per in-flight controller.
        # Workers publish to this bounded mailbox; only the coordinator writes SQLite.
        self.selected_handoff={}
        self.selected_handoff_lock=Lock()
        if self.selected_history:
            if not set(self.selected_pending).issubset(self.workers):
                raise ValueError("pending selected receipt controller unavailable")
            for w in workers:w.retain_selected_history=True
        self.pool=ThreadPoolExecutor(max_workers=min(4,len(workers)),thread_name_prefix="awqm-wlc")
        self.inflight={};self.snapshots={};self.outcomes={};self.next_tick={}
        self.inventory_associations={}
        self.accepted={};self.last_result={};self.error=None
        self._observation_disk_paused=False
        self._selected_disk_level="unknown"
        self.last_db_commit_at={};self.last_radio_success_at={}
        # One bounded, internal capture identity per controller after physical
        # merger and accepted persistence. Whole-second times alone collide.
        self._merged_radio_capture_keys={}
        self.last_association_success_at={};self.last_full_client_aggregation=None
        self.paused=False;self.closed=False;self.lock=Lock();self._wake=Event()
        self.operation_requested={};self.operation_applied={};self.operation_error=None;self.operation_revision=None
        self.published_radios=()
        self.quality_ledger=quality_ledger;self.field_quality={}
        self.normalized_cause_inputs=normalized_cause_inputs
        self._normalized_cause_cache={}
        self.live_clients=live_clients
        self.live_details={};self.live_client_views=[]
        self.cluster_monitor=cluster_monitor;self.cluster_frames={};self.cluster_view=None;self.anchor_views={}
        self._ap_owner_registry=APOwnerRegistry()
        self._ap_owner_references=()
        self._ap_area_loss_registry=APAreaLossRegistry()
        self._ap_area_loss_references=()
        self.rf_collector=rf_collector;self.rf_last_ingest=None
        from .ap_stability_runtime import StabilityRuntime
        self.stability_runtime=StabilityRuntime(store)
        self.hang_detector=hang_detector
        self.hang_errors=set()
        self.controller_load_history={name:ControllerLoadHistory() for name in self.workers}
        # One attempted frame per controller. No per-incident unbounded map.
        self.common_recovery_attempts={}
        # One exact candidate preflight/capture per controller, not per Incident.
        self.common_initial_previews={}
        self.common_initial_captures={}
        transition_archive=(ClusterTransitionArchive(store)
                            if cluster_monitor and quality_ledger else None)
        self.cluster_transition_review=ClusterTransitionReview(self.workers,archive=transition_archive)
        self.live_neighbors=live_neighbors;self.neighbor_frames={};self.neighbor_pending={};self.neighbor_views={};self.neighbor_refresh_at=None
        self.association_history=association_history;self.association_frames={};self.association_refresh_at=None
        # Scope peer observations to this engine/site; no cross-lock or SSH.
        peers = tuple(workers)
        for w in workers:
            w.identity_peers = peers
    @staticmethod
    def _step(w,cluster_load=False,receipt_sink=None):
        r=w.tick(cluster_load=cluster_load) if w.enable_cluster else w.tick()
        if receipt_sink is not None and r is not None and r.selected_receipt is not None:
            # Transfer before snapshot/cluster/user-frame construction. A later
            # failure or slow frame must not discard the accepted historical receipt.
            receipt_sink(w.controller,r.selected_receipt)
            r=replace(r,selected_receipt=None)
        return Engine.observation_frame(w,r)

    @staticmethod
    @pin_frame()
    def observation_frame(w, r):
        """One source frame, whether SSH was scheduled by the service or desktop."""
        snapshot=w.snapshot()
        b=w.latest.get("show ap bss-table")
        a=w.latest.get("show ap association")
        # Only a successfully refreshed, same-generation metadata observation.
        if not b or b.generation!=w.generation or w.outcomes[b.command].status!="success" or not 0<=w.wall()-b.observed_at<=330:b=None
        if a:
            sched_interval, next_due, mode = w.association_schedule_policy() if hasattr(w, "association_schedule_policy") else (None, None, w.schedule.mode)
            fresh_assoc, _, _ = evaluate_association_freshness(
                a.observed_at, int(w.wall()),
                scheduled_interval=sched_interval, mode=mode, next_due_at=next_due,
            )
            if (w.session is None or w.blocked or a.generation!=w.generation
                    or w.outcomes[a.command].status!="success" or not fresh_assoc):
                a=None
        return r,snapshot,b,a,w.cluster_frame(),w.user_frame()
    def _offer_selected(self,name,receipt):
        """Worker-side bounded memory handoff; no I/O or coordinator lock."""
        if not self.selected_history or name not in self.workers or receipt.controller!=name:
            raise ValueError("invalid selected receipt handoff")
        with self.selected_handoff_lock:
            previous=self.selected_handoff.get(name)
            if previous is not None and previous!=receipt:
                raise RuntimeError("conflicting selected receipt handoff")
            self.selected_handoff[name]=receipt
        self._wake.set()

    def _take_selected_handoff(self):
        """Coordinator owns pending and disk writes; preserve conflicting slots."""
        with self.selected_handoff_lock:
            for name,receipt in list(self.selected_handoff.items()):
                previous=self.selected_pending.get(name)
                if previous is not None and previous!=receipt:
                    self.error="selected_history_conflict"
                    continue
                self.selected_pending[name]=receipt
                del self.selected_handoff[name]

    def submit(self,controller,request_id,name,target,ttl=300):
        # Caller must authenticate/authorize before using this internal API.
        if self.closed:raise RuntimeError("engine closed")
        return self.workers[controller].submit_detail(request_id,name,target,ttl)
    def cancel(self,controller,job_id):
        w=self.workers[controller]
        return w.jobs.cancel(job_id,w.wall())
    def apply_operations(self,desired,error=None):
        with self.lock:
            if error:
                self.operation_error=error;self.operation_revision=None
                for name,w in self.workers.items():
                    self.operation_requested[name]={"requested_paused":True,"revision":None,"changed_at":None}
                    w.maintenance_requested=True
                return
            if set(desired["controllers"])!=set(self.workers):raise ValueError("operation scope mismatch")
            self.operation_revision=desired["revision"];self.operation_error=None
            for name,state in desired["controllers"].items():
                previous=self.operation_requested.get(name)
                if previous==state:continue
                self.operation_requested[name]=dict(state)
                if previous is None and state["revision"]==0 and not state["requested_paused"]:
                    self.operation_applied[name]=dict(state)
                    continue
                self.workers[name].maintenance_requested=True

    def _maintenance_step(self):
        blocked=set()
        for index,(name,w) in enumerate(self.workers.items()):
            wanted=self.operation_requested.get(name)
            if wanted is None:continue
            changed=self.operation_applied.get(name)!=wanted
            if wanted["requested_paused"] or changed:blocked.add(name)
            if changed:
                # In-flight results from a previous PM context cannot
                # reappear as current observations.
                for cache in (self.snapshots,self.inventory_associations,self.cluster_frames,self.neighbor_frames,self.association_frames,
                              self.live_details,self.neighbor_pending):
                    cache.pop(name,None)
                if self.live_clients:self.live_clients.clear()
                if self.live_neighbors:self.live_neighbors.clear()
                self._normalized_cause_cache.clear()
                if name in self.inflight:continue
                if w.quiesce_collection(wanted["requested_paused"],index*15):
                    self.operation_applied[name]=dict(wanted)
                    self.outcomes.pop(name,None)
                    if not wanted["requested_paused"]:
                        blocked.discard(name)
                        self.next_tick[name]=self.clock()+index*15
        return blocked

    def operation_status(self):
        states=[]
        for name,w in self.workers.items():
            wanted=self.operation_requested.get(name,{"requested_paused":False,"revision":0,"changed_at":None})
            applied=self.operation_applied.get(name)
            if applied!=wanted and name in self.operation_requested:
                phase="draining" if name in self.inflight else "applying"
            else:phase="paused" if wanted["requested_paused"] else "enabled"
            protection=w.protection_frame()
            jobs=w.jobs.list(self.wall())
            counts={k:sum(j.status==k for j in jobs) for k in ("queued","deferred","running")}
            recent=[{"job_id":j.job_id,"kind":"manual" if j.request_id.startswith("manual-") else "automatic",
                     "command":j.name,"status":j.status,"reason":j.reason,"created":j.created,
                     "started":j.started,"finished":j.finished} for j in jobs[-20:][::-1]]
            states.append({"controller":name,**wanted,"applied_revision":applied["revision"] if applied else None,
                "phase":phase,"inflight":name in self.inflight,"jobs":counts,"recent_jobs":recent,**protection})
        result={"revision":self.operation_revision,"error":self.operation_error,"controllers":states}
        if self.selected_history:
            with self.selected_handoff_lock:
                pending=len(set(self.selected_pending)|set(self.selected_handoff))
            result["selected_history"]={"enabled":True,"pending":pending,
                "storage_error":self.error,"field_validated":False}
        return result

    def _preview_common_initial(self,name,review,now):
        """Check the same committed initial-capture contract without writes."""
        common=review.get("common_incident_review",{})
        if (self.paused or self.error or not self.quality_ledger
                or review.get("status")!="review_candidate"
                or common.get("status")!="review_pairs"
                or not common.get("group_review",{}).get("groups")
                or not now<min(review.get("valid_until",0),common.get("valid_until",0))):
            self.common_initial_previews.pop(name,None)
            return None
        try:
            key=json.dumps(review,sort_keys=True,allow_nan=False)
            previous=self.common_initial_previews.get(name)
            if previous is not None and previous[0]==key:
                return dict(previous[1]) if previous[1] is not None else None
            result=CommonIncidents(self.store,initialize=False).preview_initial(name,review,now)
        except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
            self.common_initial_previews.pop(name,None)
            self.error=type(exc).__name__
            return None
        self.common_initial_previews[name]=(key,result)
        return dict(result) if result is not None else None

    def _capture_common_initial(self,name,review,now):
        """Persist bounded immutable common parents when summary capture is enabled."""
        common=review.get("common_incident_review",{})
        if (not self.auto_common_incidents or self.paused
                or self.error or not self.quality_ledger
                or review.get("status")!="review_candidate"
                or common.get("status")!="review_pairs"
                or not common.get("group_review",{}).get("groups")
                or not now<min(review.get("valid_until",0),common.get("valid_until",0))):
            self.common_initial_captures.pop(name,None)
            return []
        try:
            key=json.dumps(review,sort_keys=True,allow_nan=False)
            previous=self.common_initial_captures.get(name)
            if previous is not None and previous[0]==key:
                return list(previous[1])
            created=CommonIncidents(self.store).capture(name,review,now)
        except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
            self.common_initial_captures.pop(name,None)
            self.error=type(exc).__name__
            return []
        self.common_initial_captures[name]=(key,tuple(created))
        if created:
            self.common_initial_previews.pop(name,None)
        return list(created)

    def _capture_common_recovery(self,name,review,now):
        """Persist only accepted recovery evidence for an already stored group.

        Called under the coordinator lock after quality/neighbor commits.
        No web request, extra SSH, new parent, or retention change.
        """
        if (self.paused or self.error or not self.quality_ledger
                or review.get("status")!="recovery_observation"):return False
        history=self.controller_load_history[name]
        if review!=history.recovery_observation or history.last_now!=now:return False
        frame=tuple(review[k] for k in ("radio_at","cpu_at","datapath_at"))
        if self.common_recovery_attempts.get(name)==frame:return False
        try:
            saved=CommonIncidents.capture_existing_recovery(self.store,name,history,now)
        except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
            self.error=type(exc).__name__
            return False
        self.common_recovery_attempts[name]=frame
        return saved

    def _evaluate_normalized_causes(self,radios,active,now_wall):
        """Adapt live collection outputs into approved normalized cause evaluations under the single writer."""
        incidents=getattr(self.quality_ledger,"incidents",None)
        if incidents is None:
            return
        active_by_controller={s.controller:s for s in active}
        detail_frames={}
        try:
            provider=self.normalized_cause_inputs
            if provider is not None and not isinstance(provider,AttestedCauseInputProvider):
                raise TypeError("normalized_cause_inputs requires AttestedCauseInputProvider")
            if provider is not None:
                provider.check_manifest_revocation(now_wall)
            for cname in active_by_controller:
                worker=self.workers.get(cname)
                if worker is not None and hasattr(worker,"validated_detail_frame"):
                    detail_frames[cname]=worker.validated_detail_frame(now_wall,blocking=False)
            neighbor_authoritative=self.live_neighbors is not None
            for r in radios:
                q=self.field_quality.get(r.radio_id)
                if not isinstance(q,dict) or q.get("status") not in ("DETECTED","PERSISTENT") or not q.get("incident_id"):
                    continue
                s=active_by_controller.get(r.controller)
                if s is None or not s.field_tag or not s.field_connection:
                    continue
                context=s.field_tag+"|"+s.field_connection+"|"+r.epoch
                worker=self.workers.get(r.controller)
                detail_frame=detail_frames.get(r.controller)
                nb_inv=(self.live_neighbors.invalidation_for(r,s)
                        if neighbor_authoritative and hasattr(self.live_neighbors,"invalidation_for") else None)
                current_nb_matches=(self.live_neighbors.current_matches_for(r.radio_id)
                                    if neighbor_authoritative and hasattr(self.live_neighbors,"current_matches_for") else None)
                attested=None
                if provider is not None:
                    attested=provider.resolve(
                        r,q,snapshot=s,detail_frame=detail_frame,worker=worker,
                        neighbor_views=self.neighbor_views,neighbor_invalidation=nb_inv,now=now_wall)
                normalized=normalize_collection_inputs(
                    r,q,snapshot=s,worker=worker,detail_frame=detail_frame,
                    neighbor_views=self.neighbor_views,neighbor_invalidation=nb_inv,
                    now=now_wall,attested_inputs=attested)
                domain_missing_reasons={
                    code:("missing_input"
                          if provider is not None and provider.permits_code(r.controller,s.field_tag,code,r.observed_at,now_wall)
                          else "approval_expired_or_revoked")
                    for code in ("RF01","RF02","RF07","RF08","AP01","AP02")
                }
                sig=json.dumps(
                    {
                        "normalized":normalized,
                        "neighbor_authoritative":neighbor_authoritative,
                        "current_nb":list(current_nb_matches) if current_nb_matches is not None else None,
                        "missing_reasons":domain_missing_reasons,
                    },
                    sort_keys=True,allow_nan=False,
                )
                cache_key=(q["incident_id"],r.observed_at)
                if self._normalized_cause_cache.get(r.radio_id)==(cache_key,sig):
                    continue
                incidents.record_normalized_candidates(
                    r,q,context,now_wall,normalized,
                    neighbor_authoritative=neighbor_authoritative,
                    current_neighbor_matches=current_nb_matches,
                    complete_snapshot=True,
                    domain_missing_reasons=domain_missing_reasons,
                )
                self._normalized_cause_cache[r.radio_id]=(cache_key,sig)
                if len(self._normalized_cause_cache)>2048:
                    del self._normalized_cause_cache[next(iter(self._normalized_cause_cache))]
        except (sqlite3.Error,OSError,ValueError,TypeError) as exc:
            self.error=type(exc).__name__

    def _accept_frame(self, name, observation):
        reading,snapshot,bss,assoc,frame,user_frame=observation
        if self.selected_history and reading and reading.selected_receipt is not None:
            receipt=reading.selected_receipt
            previous=self.selected_pending.get(name)
            if previous is not None and previous != receipt:
                self.error="selected_history_conflict"
                raise RuntimeError("conflicting pending selected receipt")
            self.selected_pending[name]=receipt
        if self.association_history:self.association_frames[name]=(snapshot,bss,user_frame)
        if frame is not None:self.cluster_frames[name]=frame
        if self.live_neighbors:
            self.neighbor_frames[name]=(snapshot,bss)
            if reading and reading.command==NEIGHBOR and reading.target:
                self.neighbor_pending[name]=(reading,snapshot)
        self.snapshots[name]=snapshot
        # Association display inventory is independent of strict Radio/AP snapshot success.
        if assoc is not None:
            self.inventory_associations[name]=assoc
        else:
            self.inventory_associations.pop(name,None)
        if self.live_clients and reading and reading.target and reading.command!=NEIGHBOR and (reading.status=="success" or reading.command in ("show ap debug client-stats","show ap debug client-table")):
            self.live_details[name]=(reading,snapshot,bss,assoc)
        if reading:self.outcomes[name]={"command":reading.command,"status":reading.status,"observed_at":reading.observed_at}
        if self.hang_detector and not self.error:
            try:
                self.hang_detector.accept(self, name, reading)
                self.hang_errors.discard(name)
            except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
                # The passive pilot must not stop the primary collection engine.
                self.hang_errors.add(name)
                record_suppressed_exception("engine.passive_hang_evaluation", exc)

    def pulse(self, *, external_frames=None, desktop_history=None):
        """Nonblocking relative to SSH workers; SQLite commit is serialized here.

        Failed storage freezes new collection dispatch rather than accumulating
        an unbounded queue. Failures require explicit recovery except for an
        observation stopped before staging by the disk high-watermark gate.
        """
        if not self.lock.acquire(blocking=False):return None
        try:
            if self.closed:raise RuntimeError("engine closed")
            if self.error == "disk_protection" and self._observation_disk_paused:
                try:
                    if self.store.observation_writes_allowed():
                        self._observation_disk_paused = False
                        self.error = None
                except OSError as exc:
                    record_suppressed_exception("engine.observation_disk_probe", exc)
            now=self.clock()
            worker_storage_error=None
            for name,f in list(self.inflight.items()):
                if not f.done():continue
                del self.inflight[name]
                try:
                    self._accept_frame(name, f.result())
                except Exception as exc:
                    self.snapshots[name]=None
                    self.inventory_associations.pop(name,None)
                    self.cluster_frames.pop(name,None)
                    self.neighbor_frames.pop(name,None)
                    self.association_frames.pop(name,None)
                    self.outcomes[name]={"status":"worker_error","reason":type(exc).__name__}
                    # Avoid a hot failure loop.
                    self.next_tick[name]=now+15
                    if isinstance(exc, (sqlite3.Error,OSError)):
                        worker_storage_error=type(exc).__name__
            if external_frames is not None:
                for name, frame in external_frames.items():
                    self._accept_frame(name, frame)
            # Harvest even when the worker is still assembling its snapshot,
            # or that assembly failed. A future removed above has already
            # offered its receipt; no later dispatch can overtake this transfer.
            if self.selected_history:
                self._take_selected_handoff()
                if not self.error:
                    try:
                        # A fresh worker/frame failure must not prevent the first
                        # durable stage of an already accepted receipt. Do not
                        # archive, resume dispatch or retry a latched storage error.
                        if worker_storage_error:
                            self._stage_selected()
                        else:
                            self._persist_selected()
                    except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
                        self.error=type(exc).__name__
            if worker_storage_error:
                self.error=self.error or worker_storage_error
            maintenance_blocked=self._maintenance_step()
            active=[]
            inventory_tables=[]
            aligned_tables=[]
            fresh_assoc_by_ctrl={}
            wall=int(self.wall())
            if not self.error and not self.paused:
                try:
                    self.stability_runtime.tick(self.workers,wall)
                except (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError, KeyError) as exc:
                    # A failed AP transaction must never stall the Radio ledger.
                    self.store.stability.problem="AP_STORAGE_OR_INPUT_UNAVAILABLE"
                    self.stability_runtime.suspend_inventory_rechecks()
                    record_suppressed_exception("engine.ap_stability",exc)
            else:
                self.stability_runtime.suspend_inventory_rechecks()
            for name,s in self.snapshots.items():
                if name in maintenance_blocked:continue
                if s is None:continue
                # Never relabel an expired cached snapshot as a current reading.
                w=self.workers[name]
                if hasattr(w, "_freshness_limits"):
                    lims = w._freshness_limits(wall)
                    max_radio, max_anchor, max_inv, max_assoc = lims["radio"], lims["active"], lims["inventory"], lims["assoc"]
                else:
                    max_radio = 360 if w.schedule.mode=="safe" else 90
                    max_anchor, max_inv, max_assoc = 150, 660, 150
                if not 0<=wall-s.observed_at<=max_radio:continue
                if s.anchor_at is None or not 0<=wall-s.anchor_at<=max_anchor:continue
                if s.inventory_at is None or not 0<=wall-s.inventory_at<=max_inv:continue
                if s.associations is not None and (s.association_at is None or not 0<=wall-s.association_at<=max_assoc):
                    s=replace(s,associations=None,association_at=None)
                active.append(s)
                # Strict RF correlation continues to require time-aligned association on
                # a fresh Radio/AP snapshot (<=max_assoc, max_skew=45s).
                assoc_for_rf=self.inventory_associations.get(name)
                if (assoc_for_rf is not None and assoc_for_rf.generation==w.generation and not self.paused
                    and 0<=wall-assoc_for_rf.observed_at<=max_assoc
                    and s.associations is not None and s.association_at==assoc_for_rf.observed_at):
                    aligned_tables.append(s.associations)
            # Standalone display client count uses each controller's own association schedule
            # policy and does not depend on strict Radio/AP snapshot success.
            for name,w in self.workers.items():
                if name in maintenance_blocked or self.paused:
                    continue
                assoc=self.inventory_associations.get(name)
                if assoc is None:
                    continue
                if w.session is None or w.blocked or assoc.generation!=w.generation:
                    continue
                outcome=w.outcomes.get(ASSOCIATION_COMMAND)
                if outcome is not None and outcome.status!="success":
                    continue
                assoc_snap=getattr(w, "association_snapshot", None)
                if isinstance(assoc_snap, dict) and assoc_snap.get("protection_skip_reason"):
                    skip_at=assoc_snap.get("protection_skip_at")
                    last_ok=assoc_snap.get("last_success_at")
                    att_at=assoc_snap.get("attempt_at")
                    if (last_ok is None or (skip_at is not None and skip_at >= last_ok)) and (
                        att_at is None or (skip_at is not None and skip_at >= att_at)
                    ):
                        continue
                sched_interval, next_due, mode = (
                    w.association_schedule_policy() if hasattr(w, "association_schedule_policy")
                    else (None, None, w.schedule.mode)
                )
                # Respect live worker schedule changes (e.g. disabled or infinite due in tests).
                polls=getattr(w.schedule, "polls", None) or {}
                poll=polls.get(ASSOCIATION_COMMAND)
                if poll is not None and not getattr(w, "desktop_schedule", None):
                    due_mono=(getattr(w.schedule, "due", None) or {}).get(ASSOCIATION_COMMAND)
                    if due_mono is None or not (due_mono == due_mono and due_mono < float("inf")):
                        next_due=None
                fresh_assoc, _, _ = evaluate_association_freshness(
                    assoc.observed_at, wall,
                    scheduled_interval=sched_interval, mode=mode, next_due_at=next_due,
                )
                if fresh_assoc:
                    inventory_tables.append(assoc.data)
                    fresh_assoc_by_ctrl[name]=assoc
            # Staggered WLC polls are independently freshness-checked above.
            # Conflicting ownership remains unresolved.
            coherent={s.controller for s in active}
            identity_snapshots=[
                s for name,w in self.workers.items()
                if name not in coherent and name not in maintenance_blocked
                and (s:=w.identity_only_snapshot(wall)) is not None
            ]
            # A desktop Radio sample can still have a verified AP identity when
            # its AP commands run more slowly than the strict RF analysis window.
            # Merge all owners together (including peer claims), commit once, and
            # keep the extra sample out of strict publication and field scoring.
            archive_sources = active
            if (desktop_history is not None and external_frames and not self.paused
                    and desktop_history.controller in external_frames
                    and desktop_history.controller not in maintenance_blocked
                    and desktop_history.controller not in coherent):
                archive_sources = [*active, desktop_history]
            peer_claims = identity_snapshots
            if external_frames is not None and any(getattr(w, "desktop_schedule", None) for w in self.workers.values()):
                peer_claims = [
                    s for name, w in self.workers.items()
                    if name not in coherent and name not in maintenance_blocked
                    and (s := w.identity_only_snapshot(wall, desktop=True)) is not None
                ]
            archive_radios, unresolved = merge_radios(
                archive_sources, self.site, max_skew=None, identity_only=peer_claims)
            radios = (archive_radios if archive_sources is active else
                      [r for r in archive_radios if r.controller in coherent])
            ap_identity_sources=active+identity_snapshots
            wips_macs=wips_inventory_macs(ap_identity_sources)
            wips_names=wips_inventory_names(ap_identity_sources,wips_macs)
            inventory_clients,conflicts=merge_association_tables(inventory_tables)
            clients=inventory_clients
            if len(aligned_tables)!=len(inventory_tables):
                clients,_=merge_association_tables(aligned_tables)
                for client in conflicts:
                    clients.pop(client,None)
            fresh=[r for r in archive_radios if r.observed_at>self.accepted.get(r.radio_id,-1)]
            if not self.error:
                try:
                    if fresh:
                        # Stage every Radio of this merged cycle in one core
                        # transaction before recovery starts writing raw chunks.
                        # Never publish an accepted partial cycle on failure.
                        if len(fresh)<=1000:
                            self.store.save_batch(fresh)
                        else:
                            self.store.save_cycle(fresh)
                        self.accepted.update({r.radio_id:r.observed_at for r in fresh})
                        for r in fresh:
                            prev=self.last_db_commit_at.get(r.controller)
                            if prev is None or r.observed_at>prev:
                                self.last_db_commit_at[r.controller]=r.observed_at
                except ObservationDiskProtection:
                    self._observation_disk_paused=True
                    self.error="disk_protection"
                except Exception as exc:
                    self.error=type(exc).__name__
            if not self.error:
                for r in radios:
                    if self.accepted.get(r.radio_id)==r.observed_at:
                        prev=self.last_db_commit_at.get(r.controller)
                        if prev is None or r.observed_at>prev:
                            self.last_db_commit_at[r.controller]=r.observed_at
            if not self.error:
                # Bind the provenance to the exact archive snapshot which
                # actually passed identity merging, not the worker's possibly
                # newer raw publication. A partial/unresolved merge cannot
                # qualify the entire capture. This does not rewrite duplicate
                # database timestamp rows.
                unresolved_controllers={item.get("controller") for item in unresolved}
                by_controller={}
                for r in archive_radios:
                    by_controller.setdefault(r.controller,[]).append(r)
                for source in archive_sources:
                    key=getattr(source,"_radio_capture_key",None)
                    rows=by_controller.get(source.controller,())
                    if (key is not None and rows and source.controller not in unresolved_controllers
                            and self.last_db_commit_at.get(source.controller)==source.observed_at
                            and all(r.observed_at==source.observed_at and
                                    self.accepted.get(r.radio_id)==r.observed_at for r in rows)):
                        self._merged_radio_capture_keys[source.controller]=key
                    elif key is not None and self._merged_radio_capture_keys.get(source.controller)==key:
                        # A current physical conflict invalidates earlier
                        # qualification of this very capture; do not resurrect
                        # it as schedule-fresh after the strict window expires.
                        self._merged_radio_capture_keys.pop(source.controller,None)
            self.field_quality={}
            if self.quality_ledger and not self.error:
                try:self.field_quality=self.quality_ledger.evaluate(radios,active,int(self.wall()),self.accepted)
                except (sqlite3.Error,OSError,ValueError,TypeError) as exc:self.error=type(exc).__name__
            if self.live_clients:
                try:
                    now_wall=int(self.wall())
                    if not self.error and not self.paused:
                        for name,(reading,snap,bss,assoc) in list(self.live_details.items()):
                            self.live_clients.ingest(reading,name,snap,assoc,bss,radios,self.field_quality,clients,now_wall)
                        self.live_details.clear()
                        self.live_client_views=self.live_clients.publish(radios,active,self.field_quality,clients,now_wall)
                        if self.quality_ledger:
                            self.live_clients.persist_correlations(self.quality_ledger.incidents,radios,active,self.field_quality,now_wall)
                        self.live_clients.plan_station(clients,now_wall,self.workers)
                    else:
                        self.live_details.clear();self.live_clients.clear();self.live_client_views=[]
                except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
                    self.live_details.clear();self.live_clients.clear();self.live_client_views=[]
                    self.error=type(exc).__name__
            if self.live_neighbors:
                try:
                    now_wall=int(self.wall())
                    if self.error or self.paused:
                        self.live_neighbors.clear();self.neighbor_pending.clear();self.neighbor_views={}
                    else:
                        if self.neighbor_pending or self.neighbor_refresh_at!=now_wall:
                            index=self.live_neighbors.index(radios,active,self.neighbor_frames,now_wall)
                            for name,(reading,snap) in list(self.neighbor_pending.items()):
                                self.live_neighbors.ingest(reading,name,snap,index,self.field_quality,now_wall)
                            self.neighbor_pending.clear()
                            self.live_neighbors.plan(index,self.field_quality,now_wall,self.workers)
                            self.neighbor_refresh_at=now_wall
                        self.neighbor_views=self.live_neighbors.publish(
                            radios,active,self.field_quality,now_wall,reconcile_incidents=False)
                except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
                    self.live_neighbors.clear();self.neighbor_pending.clear();self.neighbor_views={}
                    self.error=type(exc).__name__
            if self.quality_ledger and not self.error and not self.paused:
                self._evaluate_normalized_causes(radios,active,int(self.wall()))
            if self.association_history and not self.error and not self.paused:
                now_wall=int(self.wall())
                if self.association_refresh_at!=now_wall:
                    try:self.association_history.ingest(radios,active,self.association_frames,clients,now_wall)
                    except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:self.error=type(exc).__name__
                    self.association_refresh_at=now_wall
            cluster_cohorts = ()
            if self.cluster_monitor:
                if not self.error and not self.paused and fresh_assoc_by_ctrl:
                    from .client_count_aggregation import cluster_association_cohorts
                    groups = self.cluster_monitor.verified_ap_owner_groups(self.cluster_frames, wall)
                    cluster_cohorts = cluster_association_cohorts(groups, fresh_assoc_by_ctrl)
                self.cluster_monitor.choose(self.cluster_frames,int(self.wall()),self.inflight)
                self.cluster_view=self.cluster_monitor.report(self.cluster_frames,int(self.wall()))
                if self.rf_collector is not None and not self.error and not self.paused:
                    try:
                        self.rf_last_ingest=self.rf_collector.observe(
                            cluster_frames=self.cluster_frames,
                            active_snapshots=active,
                            identity_snapshots=identity_snapshots,
                            cluster_client_cohorts=cluster_cohorts,
                            workers=self.workers,
                            now=int(self.wall()),
                        )
                    except (sqlite3.Error,OSError,ValueError,TypeError) as exc:
                        self.error=type(exc).__name__
                self.anchor_views,summaries=reconcile_anchors(radios,self.cluster_frames,int(self.wall())) if not self.error and not self.paused else ({},{})
                if not self.error and not self.paused:
                    try:
                        self.cluster_view['transition_review']=self.cluster_transition_review.observe(
                            active,self.cluster_frames,radios,self.field_quality,int(self.wall()),
                            targets=self.cluster_monitor.targets)
                    except (sqlite3.Error,OSError,ValueError,TypeError) as exc:
                        self.error=type(exc).__name__
                        self.cluster_transition_review.clear()
                        self.cluster_view['transition_review']=self.cluster_transition_review.withheld(
                            "comparison_storage_error")
                else:
                    self.cluster_transition_review.clear()
                snapshots_by_controller={s.controller:s for s in active}
                for node in self.cluster_view['nodes']:
                    name=node['controller'];node['ap_anchors']=summaries.get(name,{})
                    if not self.error and not self.paused:
                        review_now=int(self.wall())
                        node['load_review']=review_controller_load(name,self.cluster_frames.get(name),
                            snapshots_by_controller.get(name),radios,self.field_quality,review_now,
                            history=self.controller_load_history[name],neighbor_views=self.neighbor_views)
                        if name not in maintenance_blocked:
                            if self.auto_common_incidents:
                                self._capture_common_initial(name,node['load_review'],review_now)
                            preview=self._preview_common_initial(name,node['load_review'],review_now)
                            if preview is not None:
                                node['load_review']['common_incident_review']['capture_preview']=preview
                            self._capture_common_recovery(name,node['load_review'],review_now)
                        else:
                            self.common_initial_previews.pop(name,None)
                            self.common_initial_captures.pop(name,None)
                    else:
                        self.common_initial_previews.pop(name,None)
                        self.common_initial_captures.pop(name,None)
                        self.controller_load_history[name].clear()
            if self.live_clients and not self.error and not self.paused:
                try:self.live_clients.plan(radios,active,self.field_quality,int(self.wall()),self.workers,self.cluster_view)
                except (ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,OSError) as exc:
                    self.error=type(exc).__name__
            self.published_radios=tuple((r.radio_id,r.observed_at) for r in radios if not self.error and self.accepted.get(r.radio_id)==r.observed_at)
            radio_observation=self._build_radio_observation_state(
                wall,coherent,radios,unresolved,maintenance_blocked,wips_names=wips_names)
            client_count=self._build_client_count_state(
                wall,fresh_assoc_by_ctrl,inventory_clients,conflicts,maintenance_blocked,cluster_cohorts)
            if not self.error and not self.paused:
                fallback_sources=list(active)+[
                    s for s in identity_snapshots
                    if s.anchor_at is not None and s.inventory_at is not None
                ]
                fallback_source_names={s.controller for s in fallback_sources}
                fallback_peers=[s for s in identity_snapshots if s.controller not in fallback_source_names]
                active_ap_fallback=verified_active_ap_fallback(
                    fallback_sources,
                    tuple(self.workers),
                    wall,
                    site=self.site,
                    identity_only=fallback_peers,
                    max_skew=30,
                )
            else:
                active_ap_fallback=None
            self._update_ap_owner_references(wall,maintenance_blocked,service=external_frames is None)
            self.last_result={"mode":"diagnostic","field_validated":False,
                "coherent_controllers":len(active),"expected_controllers":len(self.workers),
                "mapped_radios":len(radios),"active_clients":len(inventory_clients),
                "wips_ap_ids":tuple(sorted(f"{self.site}:{mac}" for mac in wips_macs)),
                "association_coverage":len(inventory_tables),
                "unresolved_radios":len(unresolved),"client_conflicts":len(conflicts),
                "storage_error":self.error,"paused":self.paused or len(maintenance_blocked)==len(self.workers),"cluster":self.cluster_view,
                "active_ap_fallback":active_ap_fallback,
                "operations":self.operation_status() if self.operation_requested else None,
                "radio_observation":radio_observation,
                "client_count":client_count,
                "rf_ingest":self.rf_last_ingest,
                "controllers":{k:self.outcomes.get(k,{"status":"waiting"}) for k in self.workers}}
            if external_frames is None and not self.error and not self.paused:
                for name,w in self.workers.items():
                    if isinstance(w, ControllerWorker):
                        if w.service_collection_watch is None:
                            w.service_collection_watch = ServiceCollectionWatch(w.clock, w.wall)
                        watch = w.service_collection_watch
                        hold = watch.hold(w, inflight=name in self.inflight,
                                          committed=name not in self.selected_pending,
                                          eligible=name not in maintenance_blocked and not w.blocked
                                          and not w.maintenance_requested and not w.schedule.paused)
                        status = watch.status()
                        if status is not None:
                            self.last_result.setdefault("collection_recovery", {})[name] = status
                        if hold:
                            continue
                    if name not in maintenance_blocked and name not in self.inflight and now>=self.next_tick.get(name,0):
                        cluster_load=bool(self.cluster_monitor and self.cluster_monitor.is_representative(name))
                        if self.selected_history:
                            future=self.pool.submit(self._step,w,cluster_load,self._offer_selected)
                        else:
                            future=self.pool.submit(self._step,w,cluster_load)
                        future.add_done_callback(lambda _f:self._wake.set())
                        self.inflight[name]=future
                        self.next_tick[name]=now+.25
            return dict(self.last_result)
        finally:self.lock.release()
    def _update_ap_owner_references(self, now, maintenance_blocked, *, service):
        monitor = self.cluster_monitor
        targets = monitor.targets if monitor is not None else {}
        groups = (monitor.verified_ap_owner_groups(self.cluster_frames, now)
                  if monitor is not None and not self.paused and not self.error else ())

        sampled = {}

        def read(slot):
            if slot not in sampled:
                worker = self.workers.get(slot)
                getter = getattr(worker, "ap_owner_frame", None)
                sampled[slot] = getter(now) if getter is not None and slot not in maintenance_blocked else None
            return sampled[slot]

        self._ap_owner_references = self._ap_owner_registry.update(targets, groups, read, now)
        muted = set(maintenance_blocked)
        if service:
            for group in groups:
                for slot in group:
                    remaining = getattr(self.workers.get(slot), "planned_maintenance_remaining", None)
                    if remaining is None or remaining():
                        muted.add(slot)
        # Desktop's planned mute belongs to DeviceMonitor, not these workers.
        self._ap_area_loss_references = self._ap_area_loss_registry.update(
            targets, groups if service else (), read, now, muted,
        )

    def command_timeline_source(self, slot, *, now=None):
        """Resolve only the currently registered worker while holding the registry."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if self.closed or self.paused or self.error:
                return None
            worker = self.workers.get(slot)
            read = getattr(worker, "command_timeline_source", None)
            return read(now=int(self.wall()) if now is None else now) if callable(read) else None
        finally:
            self.lock.release()

    def _ap_loss_reference(self, slot, key, *, group=False, intermittent=False, warning_history=False):
        empty = () if key is None else None
        if not self.lock.acquire(blocking=False):
            return empty
        try:
            if self.closed or self.paused or self.error:
                return empty
            def suppressed(member):
                worker = self.workers.get(member)
                return (worker is None or getattr(worker, "maintenance_requested", False)
                        or bool(worker.planned_maintenance_remaining()))
            return self._ap_area_loss_registry.impact(slot, key, int(self.wall()),
                                                     group=group, intermittent=intermittent, warning_history=warning_history, suppressed=suppressed)
        finally:
            self.lock.release()

    def ap_loss_reference(self, slot, mac):
        return self._ap_loss_reference(slot, mac, group=False)

    def ap_intermittent_reference(self, slot, mac):
        return self._ap_loss_reference(slot, mac, intermittent=True)

    def ap_intermittent_events(self, slot):
        return self._ap_loss_reference(slot, None, intermittent=True)

    def ap_flap_timeline_events(self, slot):
        return self._ap_loss_reference(slot, None, warning_history=True)

    def ap_loss_events(self, slot):
        return self._ap_loss_reference(slot, None, group=False)

    def ap_group_loss_reference(self, slot, area):
        return self._ap_loss_reference(slot, area, group=True)

    def _build_radio_observation_state(self,wall,coherent,radios,unresolved,maintenance_blocked,*,wips_names=None):
        """Build separated Radio collection/identification/DB state without affecting strict paths."""
        identified_by_ctrl={}
        for r in radios:
            identified_by_ctrl[r.controller]=identified_by_ctrl.get(r.controller,0)+1
        unresolved_by_ctrl={}
        for item in unresolved:
            ctrl=item.get("controller")
            if ctrl:
                unresolved_by_ctrl.setdefault(ctrl,[]).append(item)
        controllers={}
        all_unidentified=[]
        for name,w in self.workers.items():
            snap=getattr(w,"radio_pipeline_snapshot",None)
            pipeline=dict(snap) if isinstance(snap,dict) else {"controller":name,"mode":"safe","connected":False,"generation":0,"commands":{}}
            if name in maintenance_blocked:
                pipeline["maintenance"]=True
                pipeline["paused"]=True
            # This rollup describes service candidates only. Leave the
            # actual raw Radio / AP command tables unchanged.
            excluded_names=(wips_names or {}).get(name,())
            raw_radios=tuple(row for row in pipeline.pop("raw_radios",())
                             if row.get("ap_name") not in excluded_names)
            raw_radio_at=pipeline.pop("raw_radio_at",None)
            raw_key=pipeline.pop("_raw_radio_capture_key",None)
            unmerged_capture=(raw_key is not None and
                              raw_key!=self._merged_radio_capture_keys.get(name))
            cmds=dict(pipeline.get("commands") or {})
            radio_cmd=dict(cmds.get(RADIO_COMMAND) or {})
            if radio_cmd.get("last_success_at") is not None:
                prev_ok=self.last_radio_success_at.get(name)
                if prev_ok is None or radio_cmd["last_success_at"]>prev_ok:
                    self.last_radio_success_at[name]=radio_cmd["last_success_at"]
            elif name in self.last_radio_success_at:
                # Preserve last known success timestamp across desktop reconnect/quiesce.
                radio_cmd["last_success_at"]=self.last_radio_success_at[name]
                radio_cmd["last_success_generation"]=0
                cmds[RADIO_COMMAND]=radio_cmd
                pipeline["commands"]=cmds
            outcome=self.outcomes.get(name)
            if isinstance(outcome,dict) and outcome.get("status")=="worker_error":
                radio_cmd["status"]="worker_error"
                radio_cmd["reason_code"]=outcome.get("reason") or "worker_error"
                cmds[RADIO_COMMAND]=radio_cmd
                pipeline["commands"]=cmds
            strict_fresh=name in coherent
            identified_count=identified_by_ctrl.get(name,0)
            ctrl_unidentified=list(unresolved_by_ctrl.get(name,()))
            id_reason=ctrl_unidentified[0].get("reason") if ctrl_unidentified else None
            last_commit=self.last_db_commit_at.get(name)
            if not strict_fresh and raw_radio_at is not None and raw_radios and not self.error:
                disp_fresh,_,_=evaluate_display_freshness(
                    raw_radio_at,wall,
                    scheduled_interval=radio_cmd.get("scheduled_interval"),
                    mode=pipeline.get("mode","safe"),
                    next_due_at=radio_cmd.get("next_due_at"),
                )
                # A fresh unmerged capture can share the previous committed
                # row's integer timestamp. Never treat that collision as
                # proof of current physical identity. The ordinary scheduled
                # display-fresh case (no new same-second capture) is unchanged.
                if disp_fresh and (last_commit!=raw_radio_at or unmerged_capture):
                    gap=diagnose_strict_gap(pipeline,now=wall)
                    id_reason=gap
                    for raw_item in raw_radios:
                        ctrl_unidentified.append({**raw_item,"identification_reason":gap})
            if self.error:
                db_status="commit_failed"
            elif identified_count>0 and last_commit is not None and raw_radio_at==last_commit:
                db_status="committed"
            elif ctrl_unidentified and identified_count==0:
                db_status="not_committed_unidentified"
            else:
                db_status="not_applicable"
            controllers[name]={
                "pipeline":pipeline,
                "strict_fresh":strict_fresh,
                "identified_count":identified_count,
                "unidentified_count":len(ctrl_unidentified),
                "raw_service_count":len(raw_radios),
                "identification_reason":id_reason,
                "db_status":db_status,
                "last_db_commit_at":last_commit,
            }
            all_unidentified.extend(ctrl_unidentified)
        return {
            "captured_at":wall,
            "controllers":controllers,
            "unidentified_reference":build_unidentified_references(all_unidentified),
        }

    def _build_client_count_state(self,wall,fresh_assoc_by_ctrl,inventory_clients,conflicts,maintenance_blocked,
                                  cluster_cohorts=()):
        """Build privacy-safe (no MAC/SSID/BSSID) association client count state for display."""
        controllers={}
        for name,w in self.workers.items():
            raw_snap=getattr(w,"association_snapshot",None)
            snap=dict(raw_snap) if isinstance(raw_snap,dict) else {
                "controller":name,"mode":"safe","connected":False,"generation":0,"status":"not_run"
            }
            if name in maintenance_blocked or self.paused:
                snap["maintenance"]=True
                snap["paused"]=True
            # Sync live due/schedule changes (such as disabled/infinite due) without locking worker.
            polls=getattr(w.schedule, "polls", None) or {}
            poll=polls.get(ASSOCIATION_COMMAND)
            if poll is not None and not getattr(w,"desktop_schedule",None):
                due_mono=(getattr(w.schedule, "due", None) or {}).get(ASSOCIATION_COMMAND)
                if due_mono is None or not (due_mono == due_mono and due_mono < float("inf")):
                    snap["next_due_at"]=None
            if snap.get("last_success_at") is not None:
                prev_ok=self.last_association_success_at.get(name)
                if prev_ok is None or snap["last_success_at"]>prev_ok:
                    self.last_association_success_at[name]=snap["last_success_at"]
            elif name in self.last_association_success_at:
                snap["last_success_at"]=self.last_association_success_at[name]
                snap["last_success_generation"]=0
            outcome=self.outcomes.get(name)
            if isinstance(outcome,dict) and outcome.get("status")=="worker_error":
                snap["status"]="worker_error"
                snap["reason_code"]=outcome.get("reason") or "worker_error"
            assoc=fresh_assoc_by_ctrl.get(name)
            ctrl_active=ctrl_conflicts=None
            if assoc is not None:
                # Reconcile direct test injections where inventory_associations was set directly.
                if snap.get("last_success_at")!=assoc.observed_at or snap.get("status")!="success":
                    snap["status"]="success"
                    snap["connected"]=True
                    snap["last_success_at"]=assoc.observed_at
                    snap["last_success_generation"]=assoc.generation
                    snap["generation"]=assoc.generation
                single_active,single_conflicts=merge_association_tables([assoc.data])
                ctrl_active=len(single_active)
                ctrl_conflicts=len(single_conflicts)
            controllers[name]={
                "snapshot":snap,
                "active_clients":ctrl_active,
                "conflicting_clients":ctrl_conflicts,
            }
        cohort_controllers=sorted(fresh_assoc_by_ctrl)
        cohort_times=[fresh_assoc_by_ctrl[c].observed_at for c in cohort_controllers]
        cohort_oldest=min(cohort_times) if cohort_times else None
        cohort_newest=max(cohort_times) if cohort_times else None
        if (cohort_controllers and len(cohort_controllers)==len(self.workers)
                and not self.error and not self.paused):
            self.last_full_client_aggregation={
                "active_clients":len(inventory_clients),
                "conflicting_clients":len(conflicts),
                "coverage":len(cohort_controllers),
                "expected_controllers":len(self.workers),
                "observed_at":cohort_oldest,
                "newest_observed_at":cohort_newest,
                "controllers":cohort_controllers,
            }
        return {
            "captured_at":wall,
            "expected_controllers":len(self.workers),
            "cohort_controllers":cohort_controllers,
            "cluster_cohorts":cluster_cohorts,
            "cohort_active_clients":len(inventory_clients) if cohort_controllers else None,
            "cohort_conflicting_clients":len(conflicts) if cohort_controllers else None,
            "cohort_observed_at":cohort_oldest,
            "cohort_newest_observed_at":cohort_newest,
            "last_full_success":dict(self.last_full_client_aggregation) if self.last_full_client_aggregation else None,
            "controllers":controllers,
        }

    def recover_storage(self):
        with self.lock:
            self.store.recover()
            for w in self.workers.values():
                if hasattr(w.jobs,"acknowledge_outcomes"):w.jobs.acknowledge_outcomes()
            self.error=None
            self._observation_disk_paused=False
    def job_status(self,controller):
        w=self.workers[controller]
        return [asdict(j) for j in w.jobs.list(w.wall())]
    def _selected_writes_allowed(self):
        space = shutil.disk_usage(self.store.root)
        self._selected_disk_level = disk_level_with_recovery(
            self._selected_disk_level, space.free, space.total)
        return self._selected_disk_level != "critical"

    def _stage_selected(self):
        """Atomically stage the harvested cohort before any archive acknowledgement."""
        if not self.selected_pending:
            return
        if not self._selected_writes_allowed():
            self.error="disk_protection"
            return
        self.selected_history.stage_many(tuple(self.selected_pending.values()))

    def _persist_selected(self):
        """Stage bounded receipts before archive commit; retry exact IDs only."""
        self._stage_selected()
        if self.error:
            return
        for name,receipt in list(self.selected_pending.items()):
            if not self._selected_writes_allowed():
                self.error="disk_protection"
                return
            self.selected_history.save(receipt)
            del self.selected_pending[name]

    def _drain_selected_on_close(self):
        """Archive completed accepted receipts only; never dispatch or publish.

        Called after executor shutdown, with no remaining running worker.
        A failed drain is not a clean service stop. Existing storage errors
        still require explicit recovery; never bypass critical disk protection.
        """
        incomplete = None
        worker_storage_error = None
        for name, future in list(self.inflight.items()):
            del self.inflight[name]
            if future.cancelled():
                continue
            try:
                reading = future.result()[0]
                if reading is not None and reading.selected_receipt is not None:
                    receipt = reading.selected_receipt
                    previous = self.selected_pending.get(name)
                    if previous is not None and previous != receipt:
                        self.error = "selected_history_conflict"
                        raise RuntimeError("conflicting pending selected receipt")
                    self.selected_pending[name] = receipt
            except Exception as exc:
                # Do not expose a worker exception, raw CLI or private payload.
                incomplete = type(exc).__name__
                if isinstance(exc, (sqlite3.Error, OSError)):
                    worker_storage_error = incomplete
        self._take_selected_handoff()
        if self.selected_pending and not self.error:
            try:
                # Match pulse's fail-closed behavior on fresh worker I/O failure:
                # make the first durable stage possible, but do not archive.
                if worker_storage_error:
                    self._stage_selected()
                else:
                    self._persist_selected()
            except (ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, OSError) as exc:
                self.error = type(exc).__name__
        if worker_storage_error:
            self.error = self.error or worker_storage_error
        if incomplete is not None or self.selected_pending or self.selected_handoff:
            self.error = self.error or incomplete or "selected_history_pending"
            failure = ObservationDiskProtection if self.error == "disk_protection" else RuntimeError
            raise failure("selected history shutdown incomplete") from None

    def close(self):
        with self.lock:
            if self.closed:return
            self.closed=True
        self._wake.set()
        self.pool.shutdown(wait=True,cancel_futures=True)
        primary = None
        try:
            if self.selected_history:
                self._drain_selected_on_close()
        except Exception as exc:
            primary = exc
        finally:
            # A failed transport close must not prevent another worker or
            # the passive detector from being shut down. Preserve the first
            # failure and report any secondary failure only categorically.
            def cleanup(action, category):
                nonlocal primary
                try:
                    action()
                except Exception as exc:
                    if primary is None:
                        primary = exc
                    else:
                        record_suppressed_exception(category, exc)
            for w in self.workers.values():
                cleanup(w.close, "engine.shutdown_worker")
            for w in self.workers.values():
                w.identity_peers=()
                w.retain_selected_history=False
            if self.hang_detector:
                cleanup(self.hang_detector.suspend, "engine.shutdown_hang")
        if primary is not None:
            raise primary
    def wait_for_work(self,stop,interval):
        """Wait until worker completion/receipt handoff, stop signal, or interval expiry."""
        if self._wake.is_set() or stop.is_set():
            return
        deadline=time.monotonic()+interval
        while not stop.is_set():
            remaining=deadline-time.monotonic()
            if remaining<=0 or self._wake.wait(min(remaining,0.02)):
                break
    def run(self,stop,interval=.25,maintenance=None):
        try:
            while not stop.is_set():
                self._wake.clear()
                self.pulse()
                if maintenance is not None and not self.error:
                    self.last_maintenance=maintenance.tick()
                self.wait_for_work(stop,interval)
        finally:self.close()
