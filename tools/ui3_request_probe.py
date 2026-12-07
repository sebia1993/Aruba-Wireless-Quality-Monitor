"""Track outstanding browser requests without retaining URLs or credentials."""
from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Flight:
    endpoint: str
    started_at: float


class RequestProbe:
    def __init__(self, clock):
        self.clock=clock
        self.events=Counter()
        self.live={}
        self.peak=0
        self.longest=0.0

    def start(self, request, endpoint):
        self.live[request]=Flight(endpoint,self.clock())
        self.events[endpoint]+=1
        self.peak=max(self.peak,len(self.live))

    def end(self, request):
        item=self.live.pop(request,None)
        if item:
            self.longest=max(self.longest,self.clock()-item.started_at)

    def outstanding_at_boundary(self):
        return frozenset(self.live)

    def waiting(self, boundary):
        return boundary & self.live.keys()

    def oldest(self):
        return max((self.clock()-f.started_at for f in self.live.values()),default=0.0)

    def describe(self, requests):
        return {self.live[k].endpoint: round(max(
            self.clock()-self.live[x].started_at for x in requests
            if self.live[x].endpoint==self.live[k].endpoint),3) for k in requests}
