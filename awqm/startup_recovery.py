"""Process-local, capability-scoped collection-start lifecycle.

The worker uses the existing DeviceWeb/DeviceMonitor owner and credential path.
Status and cancellation never take the device/diagnostics locks. No request,
password, path or raw native exception is retained in the public receipt.
"""
from contextvars import ContextVar
from collections import deque
from threading import Event, Lock, RLock, Thread
import time
import secrets
import os

CURRENT = ContextVar('awqm_startup_attempt', default=None)
STORAGE_CURRENT = ContextVar('awqm_startup_storage_attempt', default=None)
RETRIES = 2
LOCK_WAIT_MS = 1500
BACKOFF_SECONDS = .5
PREPARATION_SECONDS = 40
SPACE_REFRESH_SECONDS = 2

class StartupCancelled(RuntimeError):
    pass

class Attempt:
    def __init__(self):
        self.id=secrets.token_hex(16)
        self.lock=RLock();self.cancel=Event();self.started=time.monotonic()
        self.phase='preflight';self.reason=None;self.at=int(time.time());self.retry=0;self.blocked_stage=None;self.failure_at=None
        self.targets={};self.events=deque(maxlen=32);self.preflight={};self.recheck_owner=lambda:None;self.stops=set();self.retired=Event();self.retired_targets=set()
        self.selected_ids = ()
        self.selected_identities = ()
        self.selected_owner = None
        self.selection_ready = {}  # First-poll barriers only, no browser or grant references.
        self.registration_proofs = {}  # Private (role, host key) pairs, never part of a receipt.
        self.event('preflight')
    def event(self,phase,reason=None):
        with self.lock:
            if self.cancel.is_set() and phase not in ('cancelled','cancelling'):return
            if phase=='blocked':self.blocked_stage=self.phase
            if reason and self.failure_at is None:self.failure_at=int(time.time())
            self.phase=phase;self.reason=reason; self.at=int(time.time())
            self.events.append({'at':self.at,'phase':phase,'reason':reason,'retry':self.retry})
    def check(self):
        if self.cancel.is_set() or self.retired.is_set():raise StartupCancelled()
    def check_preparation(self):
        self.check()
        if time.monotonic()>=self.started+PREPARATION_SECONDS:
            from .storage import DatabaseCheckTimeout
            raise DatabaseCheckTimeout("startup preparation deadline")
    def register_stop(self,event):
        with self.lock:
            self.stops.add(event)
            if self.cancel.is_set():event.set()
    def request_cancel(self):
        with self.lock:
            self.cancel.set()
            for event in self.stops:event.set()
            self.event('cancelling')
    def blocked_on_storage(self):
        return self.phase=='blocked' and (self.reason=='disk_protection' or (self.reason or '').startswith('storage_'))

    def snapshot(self):
        with self.lock:
            rows=[dict(id=k,**v) for k,v in self.targets.items()]
            return {'id':self.id,'selected':bool(self.selected_ids),'phase':self.phase,'reason':self.reason,'at':self.at,'blocked_stage':self.blocked_stage,'failure_at':self.failure_at,
                'elapsed':max(0,int(time.monotonic()-self.started)), 'retry':self.retry,'max_retries':RETRIES,
                'preflight':dict(self.preflight),'targets':rows,'authenticated':sum(r.get('authenticated',False) for r in rows),
                'first_results':sum(r.get('first_at') is not None for r in rows),
                'last_result_at':max((r['first_at'] for r in rows if r.get('first_at') is not None),default=None),
                'events':list(self.events)}
    def deadline(self):
        self.check()
        return self.started+PREPARATION_SECONDS

class StartupRecovery:
    RECEIPT_LIMIT = 128

    def __init__(self,web):
        self.web=web;self.lock=RLock();self.probe_lock=Lock();self.attempt=None;self.preflight=None;self.preflight_pending=False
        self._next_space_probe = 0.0
        # Bounded process-local acknowledgements, never payloads, grants or credentials.
        self._selected_receipts = {}
        # Retain only the 16-byte identifiers after expiry. An expired key
        # cannot become a fresh start in the same Desktop session.
        self._expired_keys = {}

    def clear_selected_receipts(self, owner):
        with self.lock:
            self._expired_keys.pop(owner, None)
            for pair in tuple(self._selected_receipts):
                if pair[0] == owner:
                    del self._selected_receipts[pair]

    def selected_receipt(self, owner, key, scope=None):
        with self.lock:
            receipt = self._selected_receipts.get((owner, key))
            if receipt is None:
                if scope is not None and bytes.fromhex(key) in self._expired_keys.get(owner, ()):
                    raise ValueError("접수 기록이 만료됐습니다. 현재 장비 상태를 확인한 뒤 다시 선택하세요.")
                return None
            expected, attempt_id = receipt
            if scope is not None and scope != expected:
                raise ValueError("같은 요청 번호로 수집 대상을 변경할 수 없습니다.")
            return {"ok":True, "start_state":"accepted", "attempt_id":attempt_id}

    def retry_selection(self, owner, previous):
        with self.lock:
            a = self.attempt
            if (not a or a.id != previous or not a.selected_ids or a.selected_owner != owner
                    or a.phase != "blocked" or a.retired.is_set()):
                raise ValueError("이전 수집 대상을 확인할 수 없습니다. 현황에서 다시 선택하세요.")
            with a.lock:
                return tuple((id, identity) for id, identity in zip(a.selected_ids, a.selected_identities)
                             if id not in a.retired_targets)
    def _probe(self):
        with self.probe_lock:return self._probe_once()
    def _probe_storage(self):
        web=self.web; result={'storage':'unknown','free_bytes':None,'disk':'unknown'}
        try:
            diag=web.operations.diagnostics
            root=diag.root
            mount=next(p for p in (root,*root.parents) if p.exists())
            from .service_config import safe_path
            if root.exists():safe_path(root,'core.db')
            usage=diag._usage(mount)
            access=mount.is_dir() and os.access(mount,os.R_OK|os.W_OK)
            from .storage import collection_disk_level,disk_level_with_recovery
            latched=getattr(diag,'disk_protection_latched',None)
            protected=latched() if latched else getattr(diag,'_level',None)=='critical'
            previous='critical' if protected else 'normal'
            if collection_disk_level(usage.free,usage.total)!='unknown':
                result.update(storage='accessible' if access else 'unavailable',free_bytes=usage.free,
                              protected=protected,disk=disk_level_with_recovery(previous,usage.free,usage.total))
            # Read-only preflight cannot prove that SQLite can open, lock and write.
            if protected or getattr(diag,'_error',None):
                result['write_pending']=True
        except Exception:result['storage']='unavailable'
        return result

    def _probe_once(self):
        web=self.web
        result={**self._probe_storage(),'local':'unknown'}
        try:
            owner=web._ownership()
            if owner in ('draining','close_unconfirmed'):result['local']='close_unconfirmed'
            elif web.handoff_pending:result['local']='handoff_pending'
            elif owner=='active':result['local']='active'
            else:
                factory=getattr(web.monitor,'_owner_factory',None)
                if factory is None:result['local']='unknown'
                else:
                    with factory():result['local']='available'
        except Exception as exc:
            from .collection_owner import CollectionBusy
            if isinstance(exc,CollectionBusy):result['local']=exc.reason
            else:result['local']='owner_unavailable'
        return result
    def _refresh_space(self, attempt=None):
        # Called under self.lock. Coalesce background reads across tabs. Keep
        # status and cancellation responsive even if the volume is slow.
        if self.preflight_pending or time.monotonic()<self._next_space_probe:
            return
        prior=attempt.preflight if attempt else self.preflight
        if not prior or prior.get('checking'):
            return
        self.preflight_pending=True
        self._next_space_probe=time.monotonic()+SPACE_REFRESH_SECONDS
        def probe():
            try:
                result=self._probe_storage()
                result['local']=prior.get('local','unknown')
                with self.lock:
                    if self.attempt is not attempt:
                        return
                    if attempt is None:
                        if self.preflight is prior:
                            self.preflight=result
                    else:
                        with attempt.lock:
                            if attempt.preflight is prior and not prior.get('checking'):
                                attempt.preflight={**result,'rechecked':True}
            finally:
                with self.lock:self.preflight_pending=False
        try:
            Thread(target=probe,daemon=True,name='AWQM-space-refresh').start()
        except RuntimeError:
            self.preflight_pending=False

    def status(self):
        with self.lock:
            if self.attempt:
                a=self.attempt
                with a.lock:
                    if a.blocked_on_storage():
                        self._refresh_space(a)
                    return {'startup':a.snapshot()}
            if self.preflight is not None:
                self._refresh_space()
            elif not self.preflight_pending:
                self.preflight_pending=True
                def probe():
                    result=self._probe()
                    with self.lock:
                        self.preflight=result
                        self._next_space_probe=time.monotonic()+SPACE_REFRESH_SECONDS
                        self.preflight_pending=False
                Thread(target=probe,daemon=True,name='AWQM-startup-preflight').start()
            return {'startup':{'phase':'ready' if self.preflight is not None else 'checking','preflight':self.preflight or {}}}
    def recheck(self):
        with self.lock:
            a=self.attempt
            if a and a.blocked_on_storage():
                # Refresh measurements only. Keep the blocked receipt and exact
                # target identities so retry cannot unexpectedly expand scope.
                with a.lock:
                    if not a.preflight.get('checking'):
                        a.preflight['checking']=True
                        def probe():
                            result=self._probe()
                            with a.lock:a.preflight={**result,'rechecked':True}
                        Thread(target=probe,daemon=True,name='AWQM-storage-recheck').start()
            elif not self.pending():
                self.attempt=None
                self.preflight=None
        return self.status()
    def begin(self,data,*,owner=None,request_id=None,request_scope=None,selected_identities=(),retry_of=None):
        with self.lock:
            if retry_of is not None:
                self.retry_selection(owner, retry_of)
            if self.attempt and self.attempt.phase not in ('complete','blocked','cancelled','unchanged'):
                return {'ok':True,'start_state':'already_starting','startup':self.attempt.snapshot()}
            previous = self.attempt
            attempt=Attempt()
            if data.get("action") == "start_selected":
                attempt.selected_ids = tuple(data["ids"])
                attempt.selected_owner = owner
                attempt.selected_identities = selected_identities
            self.attempt = attempt
            try:
                Thread(target=self._run,args=(attempt,dict(data)),daemon=True,name='AWQM-startup-recovery').start()
            except RuntimeError:
                self.attempt = previous
                raise
            if request_id is not None:
                self._selected_receipts[owner, request_id] = (request_scope, attempt.id)
                if len(self._selected_receipts) > self.RECEIPT_LIMIT:
                    session, key = next(iter(self._selected_receipts))
                    self._expired_keys.setdefault(session, set()).add(bytes.fromhex(key))
                    del self._selected_receipts[session, key]
            return {'ok':True,'start_state':'starting','startup':attempt.snapshot()}
    def cancel_current(self,request_id=None):
        with self.lock:
            a=self.attempt
            if not a or (request_id is not None and request_id!=a.id) or a.phase in ('complete','blocked','cancelled','unchanged'):return None
            a.request_cancel()
            # Keep a draining state until the owned worker has stopped, not a false completed cancellation.
            return a
    def retire_scope(self):
        # The existing configuration path owns its exact cancellation policy.
        # Stop tracking the old receipt without stopping unaffected peers.
        with self.lock:
            if self.attempt:self.attempt.retired.set()
            self.attempt=None;self.preflight=None
    def retire_target(self,id):
        with self.lock:
            a=self.attempt
            if a is None:return
            if a.selected_ids and a.phase == "blocked":
                # A paused/stopped peer must not erase the other retry candidates.
                with a.lock:
                    a.retired_targets.add(id)
                return
            if not self.pending():self.attempt=None;self.preflight=None;return
            with a.lock:
                if id in a.selected_ids and not a.targets:
                    # A stop during preflight wins even before target rows exist.
                    a.request_cancel()
                elif id in a.targets:
                    a.retired_targets.add(id);a.targets[id].update(state='held',reason='user_stopped',command=None)
    def invalidate(self):
        with self.lock:
            if self.pending():self.cancel_current()
            else:self.attempt=None;self.preflight=None
    def pending(self):
        with self.lock:return self.attempt is not None and self.attempt.phase not in ('complete','blocked','cancelled','unchanged')
    def cancel_preparation(self):
        with self.lock:
            if self.attempt and self.attempt.phase in ('preflight','ownership','database','recovering'):
                self.cancel_current()
    def cancel_request(self,request_id):
        self.cancel_current(request_id)
        return self.status()
    def _run(self,a,data):
        from .collection_owner import CollectionBusy
        from .device_profiles import ProfileStorageUnavailable
        from .local_diagnostics import DesktopStorageUnavailable
        from .storage import ObservationDiskProtection,DatabaseCheckTimeout
        web=self.web; token=CURRENT.set(a)
        try:
            preflight=self._probe()
            with a.lock:a.preflight=preflight
            a.check();a.event('ownership')
            with web.lock:
                if web.closed or web.handoff_pending:raise CollectionBusy(reason='handoff_pending')
                if web._ownership() in ('draining','close_unconfirmed'):raise CollectionBusy(reason='close_unconfirmed')
                if data.get('header_revision')!=web.observation_scope_revision:raise ValueError('scope changed')
                if data.pop("start_epoch",web._collection_epoch)!=web._collection_epoch:
                    raise ValueError("collection state changed")
                key=data.pop("selection_token",None)
                if key is not None and key!=web._selection_guard():
                    raise ValueError("collection targets changed")
                saved=web._saved();paused=web._paused_hosts()
                roster=tuple(p for p in web._paused_targets if saved.get(p.id)==p) if web._paused_targets else tuple(saved.values())
                roster_identity=tuple(saved.values());scope_revision=web.observation_scope_revision
                registration_review=getattr(web.profiles,"device_batch_reviews",lambda:{})()
                roles=web.profiles.device_roles()
                selected = data.get("action") == "start_selected"
                if selected:
                    web._check_collection_scope(data.get("collection_scope"), data["ids"])
                    roster = web._selected_targets(data["ids"],resume=data.get("resume",False))
                    for p in roster:
                        if p.id in registration_review:
                            roles[p.host] = registration_review[p.id]["state"].removeprefix("verified_")
                else:
                    # Header, startup and resume never implicitly approve a new device.
                    roster=tuple(p for p in roster if p.id not in registration_review)
                names=web.profiles.hostnames()
                targets={p.id:{'state':'waiting','authenticated':False,'first_at':None,'role':roles.get(p.host,'wlc'),'label':names.get(p.id,(p.id,None))[0]} for p in roster
                               if p.host not in paused and not web.monitor.state(p.id).get('running')}
                with a.lock:a.targets=targets
                a.check()
                if selected:
                    paused_before = web._paused_targets
                    if data.get("resume"):
                        web._paused_targets = tuple(p for p in paused_before if p.id not in data["ids"])
                    try:
                        result = web._begin_sequence("start_selected", None, targets=roster,
                            authorized=data.get("authorized"), collection_scope=data.get("collection_scope"))
                    except Exception:
                        web._paused_targets = paused_before
                        raise
                    if data.get("resume"):
                        web._drop_paused(data["ids"])
                    web._record_desktop_audit("desktop_collection_started", "selected")
                else:
                    result=web.dispatch({**data,'action':'start_with_session_password' if 'password' in data else 'header_start'})
                data.clear()
                if result.get('start_state') in ('all_paused','already_running','already_starting','registration_review_pending'):
                    with a.lock:a.targets.clear()
                    a.event('unchanged',result.get('start_state'));return
            if a.phase!='authentication':a.event('authentication')
            while not a.cancel.wait(.1) and not a.retired.is_set():
                with web.lock:
                    if web.closed or web.handoff_pending: a.request_cancel();break
                    if scope_revision!=web.observation_scope_revision:
                        current=web._saved()
                        if any(current.get(p.id)!=p for p in roster_identity if p.id not in a.retired_targets):a.request_cancel();break
                        scope_revision=web.observation_scope_revision
                    # Never hold the status lock across a monitor or database lock.
                    with a.lock:ids=tuple(a.targets)
                    evidence={id:(web.monitor.startup_state(id) if hasattr(web.monitor,'startup_state') else {},web.checks.get(id)) for id in ids}
                    with a.lock:
                        for id,row in a.targets.items():
                            if id in a.retired_targets:continue
                            st,check=evidence[id]
                            if st.get('_startup_id')==a.id:
                                if st.get('_startup_authenticated'):row['authenticated']=True
                                if st.get('_startup_first_at') is not None:row['first_at']=st['_startup_first_at']
                                row['command']=st.get('current_command')
                                row['connection']='reconnecting' if st.get('retry_at') is not None else 'connected' if st.get('running') and row['authenticated'] else 'unknown'
                                if not st.get('running'):row['state']='failed'
                                elif row['first_at'] is not None:
                                    row['state']='reconnecting' if st.get('retry_at') is not None else 'complete'
                                    if row.get('reason')=='first_result_unconfirmed':row.pop('reason',None)
                                elif st.get('_startup_round_result') in ('first_result_unconfirmed','storage_error'):
                                    row['state']='waiting_result' if st['_startup_round_result']=='first_result_unconfirmed' else 'held';row['reason']=st['_startup_round_result']
                                else:row['state']='collecting' if row['authenticated'] else 'authenticating'
                            if check in ('auth_failed','auth_blocked','key_changed','role_held','failed','unreachable','skipped','storage_error','close_failed'):
                                row['state']='held' if check in ('skipped','auth_blocked','role_held') else 'failed';row['reason']=check
                                if check in ('key_changed','role_held'):row['label']=id
                        rows=list(a.targets.values())
                        finished=all(r['state'] in ('complete','reconnecting','failed','held') for r in rows)
                        auth=any(r['authenticated'] for r in rows)
                        waiting=any(r['state']=='waiting_result' for r in rows)
                    if finished:
                        adequate=all(r['state'] in ('complete','reconnecting') for r in rows)
                        a.event('complete' if adequate else 'blocked', ('collection_reconnect' if any(r['state']=='reconnecting' for r in rows) else None) if adequate else 'partial_collection');return
                    if waiting and a.phase!='waiting_result':a.event('waiting_result','first_result_unconfirmed')
                    elif auth and not waiting and a.phase!='first_collection':a.event('first_collection')
        except StartupCancelled:pass
        except CollectionBusy as exc:a.event('blocked',exc.reason)
        except DesktopStorageUnavailable as exc:a.event('blocked',exc.reason)
        except ObservationDiskProtection:
            # The writer can trip the guard after preflight. Publish its failure
            # with an up-to-date reading, keeping the original retry targets.
            space=self._probe_storage()
            with a.lock:
                a.preflight={**space,'local':a.preflight.get('local','unknown')}
                a.event('blocked','disk_protection')
        except DatabaseCheckTimeout:a.event('blocked','storage_check_timeout')
        except ProfileStorageUnavailable:a.event('blocked','profile_db_unavailable')
        except (ValueError,RuntimeError,OSError):a.event('blocked','start_unavailable')
        except Exception:a.event('blocked','start_unavailable')
        finally:
            data.clear();CURRENT.reset(token)
            if a.cancel.is_set():
                with web.lock:
                    batch=web.batch
                    if batch is not None and getattr(batch,'startup',None) is a:web._cancel_batch()
                    for id in a.targets:
                        st=web.monitor.startup_state(id) if hasattr(web.monitor,'startup_state') else {}
                        if st.get('_startup_id')==a.id:web.monitor.stop(id)
                drain_deadline=time.monotonic()+15
                unresolved=False
                while True:
                    states=[web.monitor.startup_state(id) for id in a.targets] if hasattr(web.monitor,'startup_state') else []
                    owned=[s for s in states if s.get('_startup_id')==a.id]
                    if any(s.get('drain')=='unconfirmed' for s in owned):unresolved=True;break
                    if not any(s.get('drain')=='draining' for s in owned):break
                    if time.monotonic()>=drain_deadline:unresolved=True;break
                    time.sleep(.1)
                a.event('cancelled','close_unconfirmed' if unresolved else None)
