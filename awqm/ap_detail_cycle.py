"""Opt-in AP detail cycle around an explicitly approved local evidence provider.

No transport, default policy, persistence or production activation. Providers
must return scoped, opaque normalized records and their actual receipts; this
module does not turn poll timestamps into last-seen timestamps.
"""
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from threading import RLock

from .ap_detail_evidence import (
    AP, Channel, DetailQueue, Neighbor, RFFrame, Sample, rf_candidates, traffic_report,
)


@dataclass(frozen=True)
class PollPolicy:
    per_controller: int
    max_targets: int
    cadence: int
    max_gap: int
    max_duration: int
    rf_skew: int
    slow_after: int
    backoff: int

    def __post_init__(self):
        if (not all(type(v) is int and v > 0 for v in vars(self).values())
                or not 5 <= self.cadence <= self.max_gap <= self.max_duration
                or self.max_targets > 32 or not 1 <= self.per_controller <= self.max_targets
                or self.slow_after >= self.cadence or self.rf_skew >= self.cadence
                or self.max_duration > 7200):
            raise ValueError("invalid AP detail poll policy")


@dataclass(frozen=True)
class Packet:
    # Actual client receipt, plus optional independently timed RF/monitor data.
    at: int
    clients: tuple[Sample, ...]
    rf: RFFrame | None
    neighbors: tuple[Neighbor, ...]
    scan_complete: bool
    managed: frozenset[str]
    inventory_coverage: tuple[int, int]
    scan_at: int | None = None
    scan_channel: Channel | None = None
    clients_complete: bool = True


@dataclass
class _Session:
    controller: str
    generation: int
    expires_at: int
    designated_at: int
    next_due: int
    captures: deque = field(default_factory=lambda:deque(maxlen=128))
    seq: int = 0
    last_receipt: int | None = None
    status: str = "waiting"
    usage_owner: str | None = None


class DetailCycle:
    def __init__(self, policy, reader, clock, *, permitted):
        self._p,self._reader,self._clock,self._permitted=policy,reader,clock,permitted
        self._queue=DetailQueue(per_controller=policy.per_controller,max_targets=policy.max_targets)
        self._lock=RLock()
        self._collecting=set()
        self._jobs={}
        self._finished_usage={}
        self._closed=False

    def _expire(self,now):
        for key,(until, _) in tuple(self._finished_usage.items()):
            if until <= now:
                self._finished_usage.pop(key, None)
        for ap,j in tuple(self._jobs.items()):
            if j.expires_at<=now:
                if j.usage_owner and self._permitted(ap, j.controller):
                    self._finished_usage[(ap,j.controller,j.generation,j.usage_owner)] = (
                        now+30, self._usage_data(ap,j,j.designated_at,j.expires_at))
                self.cancel(ap)

    def can_access(self,ap,controller):
        with self._lock:
            return not self._closed and bool(self._permitted(ap,controller))

    def policy_view(self):
        now=self._clock()
        with self._lock:
            count=sum(not self._closed and job.expires_at>now for job in self._jobs.values())
            return {"active":count,"seconds":self._p.cadence if not self._closed else None}

    def controller_active(self, controller):
        with self._lock:
            now = self._clock()
            return not self._closed and any(j.controller == controller and j.expires_at > now
                                            for j in self._jobs.values())

    def close(self):
        with self._lock:
            self._closed=True
            self._finished_usage.clear()
            for ap in tuple(self._jobs):
                self.cancel(ap)

    def designate(self, ap, controller, reason):
        if not isinstance(ap, AP):
            raise ValueError("physical scope required")
        now=self._clock()
        with self._lock:
            if not self.can_access(ap,controller):
                raise PermissionError("local AP detail not approved")
            self._expire(now)
            if ap in self._jobs and self._jobs[ap].usage_owner:
                raise RuntimeError("temporary AP usage is active")
            expiry=now+self._p.max_duration
            gen=self._queue.designate(ap,controller,reason,now,expires_at=expiry)
            if ap not in self._jobs:
                self._jobs[ap]=_Session(controller,gen,expiry,now,now)
            return gen

    def designate_usage(self, ap, controller, owner, *, receipt=False):
        """Share existing evidence; only a new, owner-bound lease ends at 300 seconds."""
        if not isinstance(ap, AP) or not isinstance(owner, str) or not owner or len(owner) > 128:
            raise ValueError("physical scope and view owner required")
        with self._lock:
            now = self._clock()
            if not self.can_access(ap, controller):
                raise PermissionError("local AP detail not approved")
            self._expire(now)
            current = self._jobs.get(ap)
            if current:
                if current.usage_owner and current.usage_owner.partition(":")[0]!=owner.partition(":")[0]:
                    raise RuntimeError("another local session owns usage")
                if current.controller != controller:
                    raise ValueError("AP ownership changed; rebind first")
                result=(current.generation, current.usage_owner == owner)
                return (*result, now, min(now+300,current.expires_at)) if receipt else result
            if (sum(job.controller==controller for job in self._jobs.values()) >= min(1,self._p.per_controller)
                    or len(self._jobs)>=min(2,self._p.max_targets)):
                raise RuntimeError("temporary AP usage capacity reached")
            expiry = now + min(300, self._p.max_duration)
            gen = self._queue.designate(ap, controller, "manual", now, expires_at=expiry)
            self._jobs[ap] = _Session(controller, gen, expiry, now, now, usage_owner=owner)
            return (gen, True, now, expiry) if receipt else (gen, True)

    def cancel_usage(self, ap, controller, generation, owner):
        """Never cancel a reused job or a newer tab's replacement."""
        with self._lock:
            archived=self._finished_usage.pop((ap,controller,generation,owner),None)
            j = self._jobs.get(ap)
            if not owner or not j or (j.controller, j.generation, j.usage_owner) != (controller, generation, owner):
                return archived is not None
            return self.cancel(ap, generation=generation, controller=controller)

    def _usage_data(self, ap, job, start, end):
        captures=[(at,rows) for at,rows,_,_ in job.captures if start<=at<=end]
        rows=tuple(row for _,batch in captures for row in batch)
        if not captures:
            return {"status":job.status,"evidence":{}}
        if end<=start:
            return {"status":"first_sample","last_at":captures[-1][0],"evidence":{}}
        if job.status in {"partial","error"} or end-captures[-1][0]>=self._p.max_gap:
            return {"status":"unavailable", "evidence":{}}
        return {"status":"measured" if len(captures)>1 else "first_sample",
                "first_at":captures[0][0],"last_at":captures[-1][0],
                "roster":{r.device:r.ssid for r in captures[-1][1]},
                "evidence":traffic_report(rows,ap,start,end,max_gap=self._p.max_gap)}

    def reuse_usage(self, ap, controller, owner):
        with self._lock:
            now=self._clock()
            self._expire(now)
            job=self._jobs.get(ap)
            if (job and job.controller==controller and self.can_access(ap,controller)
                    and (not job.usage_owner or job.usage_owner.partition(":")[0]==owner.partition(":")[0])):
                return job.generation,max(job.designated_at,now-300),min(job.expires_at,now+300)
            return None

    def read_usage(self, ap, controller, generation, owner, start, until):
        with self._lock:
            now=self._clock()
            self._expire(now)
            if not self.can_access(ap,controller):
                return None
            key=(ap,controller,generation,owner)
            archived=self._finished_usage.get(key)
            if archived:
                return {**archived[1],"ended":True}
            job=self._jobs.get(ap)
            if not job or job.generation!=generation or job.controller!=controller:
                return None
            return {**self._usage_data(ap,job,start,min(now,until)),"ended":now>=until}

    def extend(self,ap,generation):
        now=self._clock()
        with self._lock:
            j=self._jobs.get(ap)
            if not j or j.usage_owner is not None or not self._permitted(ap,j.controller):
                return False
            expiry=now+self._p.max_duration
            if not self._queue.extend(ap,generation,now,expires_at=expiry):
                return False
            j.expires_at=expiry
            return True

    def cancel(self,ap,*,generation=None,controller=None):
        with self._lock:
            job=self._jobs.get(ap)
            if (not job or (generation is not None and generation!=job.generation)
                    or (controller is not None and controller!=job.controller)):
                return False
            self._queue.cancel(ap)
            self._jobs.pop(ap,None)
            return True

    def _check_packet(self,ap,j,packet,now):
        if not (type(packet) is Packet and type(packet.at) is int
                and j.designated_at<=packet.at<=now and 0<=now-packet.at<=self._p.max_gap
                and len(packet.clients)<=1000 and len(packet.neighbors)<=4096
                and all(s.ap==ap and s.at==packet.at for s in packet.clients)
                and (packet.rf is None or packet.rf.ap==ap)):
            raise ValueError("incompatible scoped observation")
        if j.last_receipt is not None and packet.at<=j.last_receipt:
            return None
        safe_clients=(tuple(replace(s,sequence=j.seq) for s in packet.clients)
                      if packet.clients_complete is True else ())
        # Scan time/carrier are separate provenance; a missing receipt is not "now".
        scan=packet.rf
        rf=(None if scan is None else rf_candidates(scan,packet.neighbors,scan_at=packet.scan_at,
                scan_channel=packet.scan_channel,max_skew=self._p.rf_skew,
                scan_complete=packet.scan_complete,managed=packet.managed,
                inventory_coverage=packet.inventory_coverage))
        return safe_clients, scan.radio if scan else None, rf

    def current(self, ap, controller, generation):
        with self._lock:
            self._expire(self._clock())
            job=self._jobs.get(ap)
            return bool(job and job.controller==controller and job.generation==generation)

    def disconnect(self, controller):
        with self._lock:
            for key in tuple(self._finished_usage):
                if key[1]==controller:
                    self._finished_usage.pop(key,None)
            for ap,job in tuple(self._jobs.items()):
                if job.controller==controller:
                    self.cancel(ap)

    def tick(self, *, controller=None, slot_reader=None):
        """Run one pass. Independent WLC slots may run concurrently, never on each other's sessions."""
        with self._lock:
            if self._collecting and (controller is None or None in self._collecting or controller in self._collecting):
                return
            self._collecting.add(controller)
        try:
            starting=self._clock()
            with self._lock:
                if self._closed:
                    return
                self._expire(starting)
                eligible=set(self._queue.active(starting))
                jobs=[(ap,j) for ap,j in self._jobs.items() if j.generation in eligible
                      and (controller is None or controller==j.controller)]
            for ap,j in jobs:
                before=self._clock()
                with self._lock:
                    self._expire(before)
                    if (self._jobs.get(ap) is not j or before<j.next_due
                            or j.generation not in self._queue.active(before)):
                        continue
                    if not self._permitted(ap,j.controller):
                        self.cancel(ap)
                        continue
                    j.next_due=before+max(60 if j.usage_owner is not None else 0,self._p.cadence)
                    j.seq+=1
                bad=False
                try:
                    if slot_reader is None:
                        packet=self._reader(ap,j.controller)
                    else:
                        packet=slot_reader(ap,j.controller,j.generation)
                    after=self._clock()
                    data=self._check_packet(ap,j,packet,after)
                except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    after=self._clock()
                    bad,data=True,None
                with self._lock:
                    self._expire(after)
                    if self._jobs.get(ap) is not j:
                        continue
                    if not self._permitted(ap,j.controller):
                        self.cancel(ap)
                        continue
                    if bad or after-before>=self._p.slow_after:
                        self._queue.suspend(j.controller,after+self._p.backoff)
                    if bad:
                        j.status="error"
                        continue
                    if data is None:
                        # A cached duplicate does not break the next real pair.
                        j.seq-=1
                        continue
                    j.captures.append((packet.at,*data))
                    # Bound retained evidence, not just the number of batches;
                    # only whole older batches are evicted, never fabricate coverage.
                    while len(j.captures)>1 and (
                        packet.at-j.captures[0][0]>300+self._p.max_gap or
                        sum(len(rows)+(len(rf["rows"]) if rf else 0)
                            for _,rows,_,rf in j.captures)>12_000
                    ):
                        j.captures.popleft()
                    j.last_receipt=packet.at
                    j.status="measured" if packet.clients_complete is True else "partial"
        finally:
            with self._lock:
                self._collecting.discard(controller)

    def view(self,ap,window,radio=None,*,controller=None):
        if window not in (60,300):
            raise ValueError("unsupported dashboard window")
        now=self._clock()
        with self._lock:
            self._expire(now)
            j=self._jobs.get(ap)
            if not j or j.usage_owner is not None:
                return {"phase":"before_detail","traffic":None,"rf":None}
            if ((controller is not None and controller!=j.controller)
                    or not self.can_access(ap,j.controller)):
                return {"phase":"not_permitted","traffic":None,"rf":None}
            captures=list(j.captures)
            current=j.status
            generation=j.generation
            designated_at=j.designated_at
        if current=="error":
            return dict(phase=current,generation=generation,designated_at=designated_at,traffic=None,rf=None)
        if not captures:
            return dict(phase="waiting",generation=generation,designated_at=designated_at,traffic=None,rf=None)
        last_at=captures[-1][0]
        start=max(0,now-window)
        window_samples=tuple(s for at,rows,_,_ in captures if start<=at<=now for s in rows)
        traffic=traffic_report(window_samples,ap,start,now,radio=radio,max_gap=self._p.max_gap) if now>start else None
        ap_total=(traffic_report(window_samples,ap,start,now,max_gap=self._p.max_gap).get("simultaneous")
                  if now>start and radio is not None else (traffic or {}).get("simultaneous"))
        # RF is always from the most recent acquisition, never a cached prior scan.
        _,_,rf_radio,rf=captures[-1]
        if (radio is not None and radio!=rf_radio) or now-last_at>=self._p.max_gap:
            rf=None
        if rf is not None:
            opportunities=Counter()
            detections=Counter()
            for at,_,band,result in captures:
                if at<start or band!=rf_radio or not result or result["status"]!="observed":
                    continue
                if result["channel"] != rf["channel"]:
                    continue  # Do not compare a different channel epoch.
                regime=result["regime"]
                opportunities["all"]+=1
                if regime:
                    opportunities[regime]+=1
                for key in {r["key"] for r in result["rows"] if r["status"]=="candidate"}:
                    detections[key,"all"]+=1
                    if regime:
                        detections[key,regime]+=1
            rf={**rf,"sample_count":opportunities["all"],
                "regime_samples":{k:opportunities[k] for k in ("busy","normal")},"rows":[
                {**row,"detections":detections[row["key"],"all"],
                 "regime_detections":{k:detections[row["key"],k] for k in ("busy","normal")}}
                for row in rf["rows"]]}
        phase=("stale" if now-last_at>=self._p.max_gap else
               "first_sample" if len(captures)==1 and current=="measured" else current)
        with self._lock:
            self._expire(self._clock())
            if self._jobs.get(ap) is not j or not self._permitted(ap,j.controller):
                return dict(phase="not_permitted",traffic=None,rf=None)
        return dict(phase=phase,generation=generation,designated_at=designated_at,
                    first_sample_at=captures[0][0],last_sample_at=last_at,traffic=traffic,ap_total=ap_total,rf=rf)
