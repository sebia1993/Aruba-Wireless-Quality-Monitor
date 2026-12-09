"""Account-scoped manual AP investigation receipts.

HTTP never executes CLI. Only an opaque, currently published Radio token may
select a target. The existing worker rechecks the current policy, active anchor,
CPU, freshness and budget at execution. Restart never replays a reservation.
"""
import hashlib,json,re,time
from dataclasses import dataclass
from types import MappingProxyType
from threading import RLock
from uuid import uuid4
from .service_config import safe_path
from .jobs import TERMINAL

COMMAND="show ap debug client-table"
POLICY={"version":1,"enabled":True,"authorized":True}
HEX=re.compile(r"^[0-9a-f]{32}$")
REQUEST=re.compile(r"^[A-Za-z0-9_-]{16,64}$")
class ReservationRejected(ValueError):pass


@dataclass(frozen=True)
class DiagnosticPreset:
    tier: str
    ttl_seconds: int
    row_limit: int
    command: str | None = None
    reservation_seconds: int | None = None


PRESETS = MappingProxyType({
    "ap_diagnose": DiagnosticPreset("static", 300, 20, COMMAND, 180),
    "client_diagnose": DiagnosticPreset("realtime", 20, 1),
    "rf_diagnose": DiagnosticPreset("near_realtime", 90, 50),
})
_RECEIPT_LIMIT = 100


def _snapshot_age_limit(observed_at, now, ttl):
    if isinstance(observed_at, bool) or not isinstance(observed_at, (float, int)):
        return 0
    return max(0, int(ttl - (now - observed_at))) if 0 <= now - observed_at < ttl else 0


def preset_snapshot(view, name, token, now):
    """Project already-published data; no CLI, queue, lookup by address or raw rows."""
    if not isinstance(name, str) or name not in PRESETS:
        raise ReservationRejected("unknown_diagnostic_preset")
    if not isinstance(token, str) or not HEX.fullmatch(token):
        raise ReservationRejected("invalid_request")
    preset = PRESETS[name]
    if name == "ap_diagnose":
        data = view.ap_radios(token, size=preset.row_limit)
        remaining = _snapshot_age_limit(data.get("published_at"), now, preset.ttl_seconds)
        # Only stable inventory labels qualify for a static snapshot. No live
        # counters, raw output, or changing channel under this longer TTL.
        fields = ("id", "ap_name", "band")
        rows = [{k: row.get(k) for k in fields} for row in data["rows"][:preset.row_limit]]
    elif name == "client_diagnose":
        data = view.clients_page(token=token, size=preset.row_limit)
        remaining = min(preset.ttl_seconds, data.get("refresh_after", 0)) if data["available"] else 0
        rows = data["rows"]
    else:
        data = view.neighbors(token)
        remaining = _snapshot_age_limit(data.get("observed_at"), now, preset.ttl_seconds) if data["available"] else 0
        rows = data["rows"]
    truncated = bool(data.get("truncated") or data.get("total", len(rows)) > preset.row_limit)
    return {"preset": name, "read_only": True, "tier": preset.tier,
            "ttl_seconds": preset.ttl_seconds, "row_limit": preset.row_limit,
            "valid_for_seconds": remaining, "available": bool(remaining and rows),
            "rows": rows[:preset.row_limit] if remaining else [],
            "truncated": bool(remaining and truncated)}

def bind_ap(wired_mac):
    from .collector import MAC
    if not isinstance(wired_mac,str) or not MAC.fullmatch(wired_mac):raise ReservationRejected("physical_ap_identity_unavailable")
    return hashlib.sha256(("awqm-manual-ap-v1|"+wired_mac.lower()).encode("ascii")).hexdigest()

def load_manual_policy(cfg):
    p=safe_path(cfg.root,"config/manual-detail.json")
    try:
        size=p.stat().st_size
    except FileNotFoundError:
        return True
    if size>4096:raise ValueError("manual detail policy too large")
    def unique_fields(pairs):
        record=dict(pairs)
        if len(record)!=len(pairs):raise ValueError("duplicate manual detail field")
        return record
    d=json.loads(p.read_text(encoding="utf-8"),object_pairs_hook=unique_fields)
    if not isinstance(d,dict) or type(d.get("version")) is not int or d["version"]!=1:
        raise ValueError("invalid manual detail policy")
    if set(d)=={"version","enabled"} and type(d["enabled"]) is bool:return d["enabled"]
    if set(d)!=set(POLICY) or d["enabled"] is not True or d["authorized"] is not True:
        raise ValueError("invalid manual detail policy")
    return True

class ManualReservations:
    def __init__(self,view,workers,audit,stop,clock=time.time,limit=2000,operations=None):
        self.view=view;self.workers=dict(workers);self.audit=audit
        self.stop=stop;self.clock=clock;self.limit=limit;self.lock=RLock()
        self.epoch=uuid4().hex;self.receipts={};self.requests={};self.operations=operations
        self.journal=next((w.jobs for w in self.workers.values() if hasattr(w.jobs,"receipts")),None)

    def _sync(self):
        if self.journal is None:return
        with self.journal.lock:
            retained={}
            for controller,w in self.workers.items():
                for req,stored in w.jobs.receipts.items():
                    rid=stored["receipt_id"]
                    retained[rid]=self.receipts.get(rid) or dict(
                        stored,controller=controller,internal_request=req,ap_name=None,token=None,request_id=None)
            self.receipts=retained
            self.requests={(r["user"],r["internal_request"]):rid for rid,r in retained.items()}

    def _owner(self,user):
        return self.journal.ref("account",user) if self.journal is not None else user

    def _response(self,receipt):
        w=self.workers[receipt["controller"]]
        now=self.clock()
        with w.jobs.lock:
            j=w.jobs.get(receipt["job_id"])
            pending=w.jobs.pending(now)
            j=w.jobs.get(receipt["job_id"])
            pos=next((i+1 for i,x in enumerate(pending) if x.job_id==receipt["job_id"]),None)
            shared=any(x["job_id"]==receipt["job_id"] and x["controller"]==receipt["controller"]
                and x["receipt_id"]!=receipt["receipt_id"] for x in self.receipts.values())
            owned=bool(j and j.request_id==receipt["internal_request"] and not receipt["joined"] and not shared)
            return {"receipt_id":receipt["receipt_id"],"job_id":receipt["job_id"],
                    "request_id":receipt["request_id"],"controller":receipt["controller"],"ap_name":receipt["ap_name"],
                    "accepted_at":receipt["accepted_at"],"deadline":j.deadline if j else receipt["deadline"],
                    "status":j.status if j else "receipt_unavailable",
                    "reason":j.reason if j else "job_history_evicted",
                    "joined":receipt["joined"],"queue_position":pos,
                    "can_cancel":bool(owned and j.status in ("queued","deferred")),
                    "collection_only":True,"preset":"ap_diagnose","epoch":self.epoch}

    def list(self,user):
        with self.lock:
            self._sync()
            owner=self._owner(user)
            mine=sorted((r for r in self.receipts.values() if r["user"]==owner),
                        key=lambda r:r["accepted_at"],reverse=True)
            return {"enabled":not self.stop.is_set(),"epoch":self.epoch,
                    "rows":[self._response(r) for r in mine[:_RECEIPT_LIMIT]],
                    "truncated":len(mine)>_RECEIPT_LIMIT,
                    "total":len(mine),"restart_replays":False}

    def reserve(self,user,epoch,request_id,token):
        if epoch!=self.epoch:raise ReservationRejected("service_instance_changed")
        if not isinstance(request_id,str) or not REQUEST.fullmatch(request_id) or not isinstance(token,str) or not HEX.fullmatch(token):
            raise ReservationRejected("invalid_request")
        preset = PRESETS["ap_diagnose"]
        owner=self._owner(user)
        internal=("manual-"+self.journal.ref("owner-request",user,request_id) if self.journal is not None
                  else "manual-"+hashlib.sha256((self.epoch+"\0"+user+"\0"+request_id).encode("utf-8")).hexdigest())
        internal_key=self.journal._request_key(internal) if self.journal is not None else internal
        key=(owner,internal_key)
        with self.lock:
            self._sync()
            old=self.requests.get(key)
            if old:
                receipt=self.receipts[old]
                if receipt["token"]!=token:
                    resolved=self.view.resolve_radio(token) if self.journal is not None else None
                    if not resolved or receipt.get("target_ref")!=self.journal.ref("radio",resolved[0]):
                        raise ReservationRejected("request_id_conflict")
                return self._response(receipt)
            if self.stop.is_set():raise ReservationRejected("service_stopping")
            if self.journal is None and len(self.receipts)>=self.limit:raise ReservationRejected("receipt_capacity_reached")
            target=self.view.manual_target(token)
            w=self.workers.get(target["controller"])
            if w is None or not w.manual_detail or not w.live_detail:raise ReservationRejected("manual_detail_disabled")
            if getattr(w,"maintenance_requested",False) or (self.operations is not None and self.operations.paused(target["controller"])):
                raise ReservationRejected("collection_paused")
            now=self.clock()
            a=w.client_approval;radio=w.field_approval
            if not a or not radio or now>=radio.valid_until or not a.permits(radio.tag,target["observed_at"],now):
                raise ReservationRejected("client_attestation_unavailable")
            if COMMAND in w.detail_disabled:raise ReservationRejected("command_unavailable")
            rid=uuid4().hex
            record={}
            context=None
            if self.journal is not None:
                resolved=self.view.resolve_radio(token)
                if not resolved:raise ReservationRejected("current_attested_congestion_required")
                if hasattr(w,"detail_grants"):
                    index,_=w.detail_grants
                    context=index.get(resolved[0])
                    if not context:raise ReservationRejected("current_attested_congestion_required")
                record=dict(receipt_id=rid,user=owner,accepted_at=now,target_ref=self.journal.ref("radio",resolved[0]))
            with w.jobs.lock:
                jobs=w.jobs.list(now)
                active=[j for j in jobs if j.name==COMMAND and j.status not in TERMINAL]
                joined=any(j.target==target["ap_name"] for j in active)
                if not joined and len(active)>=5:raise ReservationRejected("controller_ap_queue_full")
                # Bound deliberate repeat investigations, without preventing
                # idempotent retransmission or joining an already active job.
                if not joined and any(j.name==COMMAND and (j.target==target["ap_name"] or j.binding==target["binding"]) and j.finished is not None
                    and 0<=now-j.finished<60 for j in jobs):
                    raise ReservationRejected("ap_cooldown")
                self.audit.record(user,"manual_job_request",token)
                try:
                    if record:
                        j=w.jobs.submit(internal,COMMAND,target["ap_name"],now,ttl=preset.reservation_seconds,binding=target["binding"],
                                        context=context,receipt=record)
                    else:j=w.submit_detail(internal,COMMAND,target["ap_name"],ttl=preset.reservation_seconds,binding=target["binding"])
                except (ValueError,RuntimeError) as exc:raise ReservationRejected("queue_not_accepted") from None
                receipt={**record,"receipt_id":rid,"user":owner,"token":token,
                    "internal_request":internal_key,"request_id":request_id,"job_id":j.job_id,
                    "controller":target["controller"],"ap_name":target["ap_name"],
                    "joined":joined or j.request_id!=internal_key,"accepted_at":now,"deadline":j.deadline}
                self.receipts[receipt["receipt_id"]]=receipt
                self.requests[key]=receipt["receipt_id"]
                return self._response(receipt)

    def cancel(self,user,epoch,receipt_id):
        if epoch!=self.epoch:raise ReservationRejected("service_instance_changed")
        if not isinstance(receipt_id,str) or not HEX.fullmatch(receipt_id):
            raise ReservationRejected("invalid_receipt")
        with self.lock:
            self._sync()
            r=self.receipts.get(receipt_id)
            if not r or r["user"]!=self._owner(user):raise ReservationRejected("unknown_receipt")
            w=self.workers[r["controller"]]
            with w.jobs.lock:
                response=self._response(r)
                if not response["can_cancel"]:return response
                # A later manual join must not be cancelled by another receipt
                # owner. Running and terminal jobs are never interrupted.
                if any(x["job_id"]==r["job_id"] and x["controller"]==r["controller"]
                       and x["receipt_id"]!=receipt_id for x in self.receipts.values()):
                    raise ReservationRejected("shared_job_not_cancellable")
                self.audit.record(user,"manual_job_cancel",receipt_id)
                w.jobs.cancel(r["job_id"],self.clock())
                return self._response(r)
