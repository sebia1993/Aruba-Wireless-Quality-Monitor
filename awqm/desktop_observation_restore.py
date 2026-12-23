"""Desktop opt-in restore from a verified owner-bound immutable backup point."""
from dataclasses import dataclass
from secrets import token_urlsafe
from threading import RLock,Thread
from time import monotonic
from pathlib import Path
import shutil

from .collection_relocation_wal import inspect_wal_collection,close_approved_wal
from .desktop_backup_location import LocationRejected,_hold_native_target
from .desktop_backup_delete import _pin_root
from .desktop_restore_review import review_restore_point
from .observation_restore_pointer import (_PRESERVE,_observation,
    preview_observation_restore,apply_observation_restore,inspect_observation_restore_recovery,
    RestoreOperatorRecordsChanged,inspect_retained_observation,reactivate_retained_observation)
from .storage_locations import LocationSelectionStore,preview_location,resolve_runtime_storage_locations

ROUTE="/api/operations/observation-restore"


@dataclass(frozen=True,slots=True,repr=False)
class _Offer:
    owner: str
    receipt: str
    expires: float
    stamp: int
    backup: tuple
    current: object
    wal: object
    location: object


@dataclass(frozen=True,slots=True,repr=False)
class _RollbackOffer:
    owner: str
    receipt: str
    expires: float
    retained: object
    wal: object


class DesktopObservationRestore:
    def __init__(self,state,*,guard,prepare,target_guard=_hold_native_target,usage=shutil.disk_usage,confirmed=None):
        self.state=Path(state)
        self._guard,self._prepare,self._target_guard,self._usage=guard,prepare,target_guard,usage
        self._lock=RLock()
        self._offer=self._job=self._worker=None
        self._confirmed=confirmed

    def preview(self,target,stamp,*,owner,authorized,quiescent):
        if not owner or authorized() is not True or quiescent() is not True:
            raise LocationRejected()
        with self._lock:
            self._offer=None
            if self._job and self._job[2]["state"]=="running":
                raise LocationRejected()
            registry=LocationSelectionStore(self.state,owner="desktop")
            with self._guard(registry.root,authorized,quiescent) as (allowed,protected):
                actual=lambda:resolve_runtime_storage_locations(self.state,owner="desktop")
                current=registry.read()
                scope,chosen=review_restore_point(actual,stamp,owner_state=registry.root,
                                                  authorized=allowed,internal=True)
                if chosen is None or not scope["activation_available"]:
                    return {"state":"review_only",**scope}
                wal=inspect_wal_collection(current.collection,allowed=allowed)
                members=[file for file in wal.files if not file.name.endswith(("-wal","-shm"))]
                if any(not (_observation(file.name) or file.name in _PRESERVE) for file in members):
                    return {"state":"review_only","activation_available":False,
                            "activation_reason":"separately_scoped_data"}
                total=(sum(f.size for f in chosen[2] if _observation(f.name))
                        + sum(f.size for f in wal.files if f.name.removesuffix("-wal").removesuffix("-shm") in _PRESERVE))
                location=preview_location("collection",current.collection,current.backup,target,
                    state_root=registry.root,copy_bytes=total,usage=self._usage,protected_roots=protected)
                with self._target_guard(location.target,allowed) as pinned:
                    if pinned() is not True or registry.read()!=current:
                        raise LocationRejected()
                    token=token_urlsafe(24)
                    self._offer=_Offer(owner,token,monotonic()+120,stamp,chosen,current,wal,location)
                    return {"state":"confirm_required","receipt":token,"restore_at":scope["candidate"]["created_at"],
                            "destination":str(location.target/"AWQM-data"),"copy_bytes":total,
                            "source_retained":True,
                            "investigation_history":scope["candidate"]["investigation_history"],
                            "historical_projection":scope["candidate"]["historical_projection"]}

    def preview_rollback(self,*,owner,authorized,quiescent):
        if not owner or authorized() is not True or quiescent() is not True:
            raise LocationRejected()
        with self._lock:
            self._offer=None
            if self._job and self._job[2]["state"]=="running":
                raise LocationRejected()
            registry=LocationSelectionStore(self.state,owner="desktop")
            with self._guard(registry.root,authorized,quiescent) as (allowed,protected):
                retained=inspect_retained_observation(registry,quiescent=allowed,
                                                     usage=self._usage,protected_roots=protected)
                wal=inspect_wal_collection(retained.current.collection,allowed=allowed)
                if allowed() is not True or registry.read()!=retained.current:
                    raise LocationRejected()
                token=token_urlsafe(24)
                self._offer=_RollbackOffer(owner,token,monotonic()+120,retained,wal)
                return {"state":"rollback_confirmation_required","receipt":token,
                        "destination":str(retained.original),"source_retained":True}

    def cancel(self,owner,receipt):
        with self._lock:
            if self._offer is None or (owner,receipt)!=(self._offer.owner,self._offer.receipt):
                raise LocationRejected()
            self._offer=None
            return {"state":"cancelled"}

    def status(self,owner,job):
        with self._lock:
            if self._job is None or self._job[:2]!=(owner,job):
                raise LocationRejected()
            return dict(self._job[2])

    def apply(self,owner,receipt,*,approved,authorized,quiescent):
        if approved is not True or authorized() is not True or quiescent() is not True:
            raise LocationRejected()
        with self._lock:
            offer=self._offer
            if (offer is None or (owner,receipt)!=(offer.owner,offer.receipt) or monotonic()>=offer.expires
                    or self._job and self._job[2]["state"]=="running"):
                raise LocationRejected()
            self._offer=None
            job=token_urlsafe(24)
            self._job=(owner,job,{"state":"running"})

            def work():
                registry=None
                events=None
                outcome_started=False
                kind="rollback" if type(offer) is _RollbackOffer else "restore"
                result={"state":"failed","source_retained":True}
                try:
                    registry=LocationSelectionStore(self.state,owner="desktop")
                    deadline=monotonic()+600
                    def timely():
                        return monotonic()<deadline and authorized() is True
                    with self._guard(registry.root,timely,quiescent) as (allowed,protected):
                        from .backup_operation_events import BackupOperationEvents
                        from time import time
                        events=BackupOperationEvents(registry.root)
                        events.publish(kind,"pending",at=int(time()),authorized=allowed)
                        outcome_started=True
                        if type(offer) is _RollbackOffer:
                            retained=offer.retained
                            if inspect_retained_observation(registry,quiescent=allowed,
                                    usage=self._usage,protected_roots=protected)!=retained:
                                raise LocationRejected()
                            with _pin_root(retained.original):
                                self._prepare()
                                close_approved_wal(offer.wal,allowed=allowed)
                                update=reactivate_retained_observation(registry,retained,
                                    authorized=lambda token:token is retained and allowed() is True,
                                    quiescent=allowed,usage=self._usage,protected_roots=protected)
                                active=resolve_runtime_storage_locations(self.state,owner="desktop")
                                if active.collection!=update.collection or active.backup!=retained.current.backup:
                                    raise LocationRejected()
                                result={"state":"rollback_verified","source_retained":True,"restart_required":True}
                                try:events.publish(kind,"verified",at=int(time()),authorized=allowed)
                                except (OSError,ValueError,RuntimeError):pass
                            return
                        with self._target_guard(offer.location.target,allowed) as pinned:
                            if registry.read()!=offer.current or pinned() is not True:
                                raise LocationRejected()
                            actual=lambda:resolve_runtime_storage_locations(self.state,owner="desktop")
                            scope,chosen=review_restore_point(actual,offer.stamp,owner_state=registry.root,
                                                             authorized=pinned,internal=True)
                            if not scope["activation_available"] or chosen!=offer.backup:
                                raise LocationRejected()
                            refreshed=preview_location("collection",offer.current.collection,offer.current.backup,
                                offer.location.target,state_root=registry.root,copy_bytes=offer.location.copy_bytes,
                                usage=self._usage,protected_roots=protected)
                            if refreshed.identities!=offer.location.identities or refreshed.target_total!=offer.location.target_total:
                                raise LocationRejected()
                            self._prepare()
                            close_approved_wal(offer.wal,allowed=pinned)
                            exact=preview_observation_restore(refreshed,offer.backup[0],offer.current,
                                                              quiescent=pinned,owner_state=registry.root)
                            # Exact immutable source receipt must still be the reviewed point,
                            # not merely another file sharing its date or managed name.
                            if (exact.snapshot.identity!=offer.backup[1][0]
                                    or exact.snapshot.files!=tuple(sorted(offer.backup[2],key=lambda f:f.name))):
                                raise LocationRejected()
                            updated=apply_observation_restore(registry,exact,authorized=lambda token:
                                token is exact and pinned() is True,quiescent=pinned,
                                usage=self._usage,protected_roots=protected)
                            active=actual()
                            if active.collection!=updated.collection or active.backup!=offer.current.backup:
                                raise LocationRejected()
                            result={"state":"verified","source_retained":True,"restart_required":True,
                                    "historical_projection":scope["candidate"]["historical_projection"]}
                            try:events.publish(kind,"verified",at=int(time()),authorized=allowed)
                            except (OSError,ValueError,RuntimeError):pass
                            if self._confirmed is not None:
                                try:
                                    if self._confirmed(owner,updated.revision) is True:
                                        result["resume_offer_saved"]=True
                                except (OSError,ValueError,RuntimeError):pass
                except RestoreOperatorRecordsChanged:
                    result={"state":"operator_records_changed","source_retained":True}
                except Exception as exc:
                    from .internal_diagnostics import record_suppressed_exception,_safe_traceback
                    frames=_safe_traceback(exc.__traceback__)
                    leaf=frames[-1] if frames else {}
                    record_suppressed_exception("desktop_observation_restore."+leaf.get("function","unknown")+"."+str(leaf.get("line",0)),exc)
                    # Any unclosed ledger/pointer receipt blocks startup rather
                    # than silently choosing either the old or the new location.
                    if registry is not None:
                        try:
                            if (inspect_observation_restore_recovery(registry) not in ("none","closed")
                                    or registry.read()!=(offer.retained.current if type(offer) is _RollbackOffer else offer.current)):
                                result={"state":"recovery_required","source_retained":True}
                        except (OSError,RuntimeError,ValueError):
                            result={"state":"recovery_required","source_retained":True}
                finally:
                    # Failure may have released the native guard. Reacquire
                    # it for metadata only; never write outside the owner
                    # boundary or infer success from a partially moved point.
                    if outcome_started and result["state"] not in ("verified","rollback_verified"):
                        try:
                            with self._guard(registry.root,authorized,quiescent) as (allowed,_):
                                events.publish(kind,result["state"],at=int(time()),authorized=allowed)
                        except (OSError,ValueError,RuntimeError):pass
                    with self._lock:
                        self._job=(owner,job,result)
            self._worker=Thread(target=work,name="awqm-observation-restore",daemon=True)
            try:
                self._worker.start()
            except RuntimeError:
                self._job=(owner,job,{"state":"failed","source_retained":True})
                raise LocationRejected() from None
            return {"state":"running","job":job}
