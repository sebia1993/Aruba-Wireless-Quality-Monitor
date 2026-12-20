"""Clock-injected scheduler and bounded per-controller protection primitives."""
from dataclasses import dataclass
from collections import deque
from .ap_inventory_advance import INVENTORY, advance_status

@dataclass(frozen=True)
class Poll:
    name: str
    interval: float
    timeout: float
    priority: int
    detail: bool=False

DEFAULT_POLLS=(
    Poll("show cpuload",30,10,0),
    Poll("show lc-cluster group-membership",60,15,2),
    Poll("show ap radio-summary",60,30,1),
    Poll("show ap active details",120,60,2),
    Poll("show ap association",120,60,2),
    Poll("show user-table",180,90,5),
    Poll("show ap bss-table",300,60,5),
    Poll("show ap database long",600,60,5),
    Poll("show memory",180,10,5),
    Poll("show datapath utilization",120,30,5),
    Poll("show ap standby",300,60,5),
    Poll("show ap uac-database",300,60,5),
    Poll("show user-table standby",300,90,5),
)

CPU_FRESH_SECONDS = 90

class Protection:
    def __init__(self):
        self.level="unknown"
        self.high=0
        self.low=0
        self.last_cpu=None
        self.last_at=None
        self.history=deque()
    def cpu(self,value,now):
        if value is not None and not 0<=value<=100:
            value=None
        distinct_sample=now!=self.last_at
        if self.last_at is not None:
            if now<self.last_at:
                return
            # At one timestamp, accept only a more conservative valid reading.
            if not distinct_sample and value is not None and self.last_cpu is not None and value<=self.last_cpu:
                return
            if now-self.last_at>CPU_FRESH_SECONDS:
                self.high=self.low=0
        self.last_cpu=value
        self.last_at=now
        if value is None:
            # An unreadable poll breaks the streak but cannot clear a restriction.
            if self.level not in ("limited","critical"):
                self.level="unknown"
            self.high=self.low=0
            return
        if value>=85:
            self.level="critical"; self.high=2; self.low=0
        elif value>=70:
            if distinct_sample or self.high==0:
                self.high+=1
            self.low=0
            if self.high>=2 and self.level!="critical":
                self.level="limited"
        elif value<60:
            if distinct_sample:
                self.low+=1
            self.high=0
            if self.low>=3 or self.level=="unknown":
                self.level="normal"
        else:
            self.high=self.low=0
    def effective(self,now):
        if self.last_cpu is None or not 0<=now-self.last_at<=CPU_FRESH_SECONDS:
            return "unknown"
        return self.level
    def account(self,start,end,detail=False):
        if end>=start:
            self.history.append((start,end,detail))
    def budget(self,now,window,detail_only=False):
        while self.history and self.history[0][1]<=now-300:
            self.history.popleft()
        return sum(max(0,min(now,e)-max(now-window,s)) for s,e,d in self.history if not detail_only or d)
    def allowed(self,poll,now):
        if poll.name=="show cpuload":
            return True
        level=self.effective(now)
        if self.level=="critical":
            return poll.name=="show lc-cluster group-membership"
        if poll.detail and (level!="normal" or self.last_cpu is None or self.last_cpu>=70 or self.budget(now,60,True)>=10):
            return False
        return self.budget(now,300)<150


def stagger_offsets(count, interval):
    """Initial slots within one nominal period; never change polling policy."""
    return tuple(index * (interval / count) for index in range(count))


class Scheduler:
    def __init__(self,start=0,offset=0,polls=DEFAULT_POLLS,mode="safe",*,wall=None,policy=None):
        if mode not in ("safe","standard"):
            raise ValueError("invalid mode")
        self.mode=mode
        self.wall=wall
        self.policy=policy
        self.polls={p.name:p for p in polls}
        self.due={p.name:start+offset for p in polls}
        self.running=None
        self.protection=Protection()
        self.skipped=0
        self.last_skipped={}
        self.paused=False
        self.inventory_advance=None
        self.last_inventory_advance=float("-inf")
        self.inventory_advances_started = 0
        self._selected_inventory_advance = False

    def _inventory_advance_status(self, now, last, deadline):
        poll = self.polls.get(INVENTORY)
        if poll is None:
            return "unavailable"
        p = self.protection
        return advance_status(now, last, self.due.get(INVENTORY), self.interval(poll, now),
                              self.last_inventory_advance,
                              healthy=(not self.paused and p.effective(now) == "normal"
                                       and p.last_cpu is not None and p.last_cpu < 70
                                       and p.budget(now, 300) + poll.timeout <= 150),
                              deadline=deadline)

    def request_inventory_advance(self, now, last, *, deadline, revoked=None):
        result = self._inventory_advance_status(now, last, deadline)
        if result == "accepted":
            pending = self.inventory_advance
            if pending and pending[1] > now and not (pending[2] and pending[2].is_set()):
                return "coalesced"
            self.inventory_advance = (last, deadline, revoked)
        return result

    def cancel_inventory_advance(self):
        pending, self.inventory_advance = self.inventory_advance, None
        if pending and pending[2] is not None:
            pending[2].set()

    def update_policy(self, policy, now):
        """Update KST collection policy without interrupting an active poll or bursting overdue polls."""
        self.policy = policy
        self.cancel_inventory_advance()
        if policy is not None and policy.cadence_profile in ("standard", "safe"):
            self.mode = policy.cadence_profile
        for name, p in self.polls.items():
            if self.running and self.running[0].name == name:
                continue
            due = self.due.get(name)
            if due is None or due == float("inf"):
                continue
            new_iv = self.interval(p, now)
            if due > now + new_iv:
                self.due[name] = now + new_iv

    def nominal_interval(self, command: str, wall_ts: float | None = None) -> float:
        """Scheduled interval for *command* under active mode & KST policy (excluding CPU backoff)."""
        p = self.polls.get(command)
        if p is None:
            return 60.0
        base = float(p.interval)
        if self.mode == "safe":
            if p.name == "show ap radio-summary":
                base = max(base, 180.0)
            if p.name == "show ap association":
                base = max(base, 300.0)
        if self.policy is not None:
            ts = wall_ts if wall_ts is not None else (self.wall() if self.wall is not None else None)
            if ts is not None:
                from .collection_policy import PROTECTED_CADENCE_COMMANDS, scale_command_interval
                if p.name not in PROTECTED_CADENCE_COMMANDS:
                    scaled_base = base * (self.policy.business_interval / 60.0)
                    base = float(scale_command_interval(scaled_base, ts, self.policy, command=p.name))
        return base

    def interval(self,p,now,*,wall_ts=None):
        base=self.nominal_interval(p.name,wall_ts)
        if self.protection.effective(now) in ("limited","unknown"):
            base*=2 if p.name!="show cpuload" else 1
        return base
    def _following_due(self, p, now, start):
        interval = self.interval(p, now)
        # Do not replay missed slots after a slow command.
        anchor = start if start + interval > now else now
        due = anchor + interval
        if self.policy is None or not self.policy.differentiated or self.wall is None:
            return due
        # If a pending daytime dispatch falls in a quieter window, use the
        # longer interval before promising or issuing that dispatch. Do not
        # pull an existing nighttime dispatch forward at the morning boundary.
        wall_at_due = self.wall() + (due - now)
        return max(due, anchor + self.interval(p, now, wall_ts=wall_at_due))

    def next(self,now):
        advance = self.inventory_advance
        if advance and ((advance[2] and advance[2].is_set())
                        or self._inventory_advance_status(now, *advance[:2]) != "accepted"):
            self.cancel_inventory_advance()
            advance = None
        if self.running or self.paused:
            return None
        ready=sorted((p for p in self.polls.values() if self.due[p.name]<=now),key=lambda p:(0 if p.priority==0 else max(1,p.priority-int(max(0,now-self.due[p.name])//120)),self.due[p.name],p.priority))
        if advance:
            ready.append(self.polls[INVENTORY])  # All ordinary ready commands keep priority.
        for p in ready:
            if p.name == INVENTORY and advance and advance[2] and advance[2].is_set():
                self.inventory_advance = None
                continue
            if not self.protection.allowed(p,now):
                skip_reason="cpu_protection" if self.protection.level=="critical" else "budget_deferred"
                self.last_skipped[p.name]=(now,skip_reason)
                self.due[p.name]=self._following_due(p,now,now)
                self.skipped+=1
                continue
            self._selected_inventory_advance = p.name == INVENTORY and advance is not None
            if p.name == INVENTORY:
                if advance:
                    self.last_inventory_advance = now
                self.inventory_advance = None
            self.running=(p,now)
            return p
        return None
    def record_inventory_read_start(self):
        if self._selected_inventory_advance:
            self.inventory_advances_started += 1
            self._selected_inventory_advance = False

    def finish(self,now):
        self._selected_inventory_advance = False
        if not self.running:
            raise ValueError("no running poll")
        p,start=self.running
        self.protection.account(start,now,p.detail)
        self.due[p.name]=self._following_due(p,now,start)
        self.running=None
    def reconnect(self,now):
        self.cancel_inventory_advance()
        self._selected_inventory_advance = False
        self.running=None
        prior=self.protection
        self.protection=Protection()
        # Do not erase recent CLI budget on reconnect/maintenance.
        self.protection.history=prior.history
        if prior.level in ("limited","critical"):self.protection.level=prior.level
        self.last_skipped.clear()
        self.due={name:now for name in self.polls}
