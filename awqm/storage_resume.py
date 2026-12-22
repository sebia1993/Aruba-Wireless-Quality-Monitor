"""Owner-bound admission for recovering an already authorized collector cohort.

This policy does not open a transport or set persistent opt-in. A deployment
must wire an authenticated operator decision and a lease-held readiness check
before any collection side effect can consume the admitted cohort.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True, repr=False)
class ActiveCollector:
    slot: str
    host: str
    request: str = field(repr=False)
    login_generation: int
    policy_revision: str


@dataclass(frozen=True, slots=True, repr=False)
class StorageResumeReadiness:
    free: int
    total: int
    writable: bool
    replay_complete: bool
    pending_writes: int

    def ready(self):
        return (type(self.free) is int and type(self.total) is int
                and 0 < self.free <= self.total and self.free > 10_000_000_000
                and self.free * 10 > self.total and self.writable is True
                and self.replay_complete is True and type(self.pending_writes) is int
                and self.pending_writes == 0)


class StorageResumeAdmission:
    """Use only under the monitor's owner lock. No candidates outlive a lease."""

    def __init__(self):
        self._owner = None
        self._enabled = False
        self._held = None

    def configure(self, owner, enabled, *, approved):
        if owner is None or type(enabled) is not bool or approved is not True:
            raise ValueError("explicit current-owner decision required")
        self._owner = owner
        self._enabled = enabled
        self._held = None

    def protect(self, owner, active):
        if owner is not None and owner is self._owner and self._enabled and self._held is None:
            self._held = frozenset(active)

    def revoke(self, slot):
        if self._held is not None:
            self._held = frozenset(item for item in self._held if item.slot != slot)

    def release(self):
        self._owner = None
        self._enabled = False
        self._held = None

    def counts(self, owner, still_eligible):
        """Sanitized monitor readback; a held cohort is not permission to start."""
        if owner is None or owner is not self._owner:
            return {"requested":False,"held":0,"currently_eligible":0,"rejoin_available":False}
        held=self._held or frozenset()
        return {"requested":self._enabled,"held":len(held),
                "currently_eligible":len(held.intersection(still_eligible)),"rejoin_available":False}

    def admit(self, owner, still_eligible, readiness):
        if (owner is None or owner is not self._owner or not self._enabled or self._held is None
                or type(readiness) is not StorageResumeReadiness or not readiness.ready()):
            return frozenset()
        admitted = self._held.intersection(still_eligible)
        self._held = None  # Never queue/retry from stale intent.
        return admitted
