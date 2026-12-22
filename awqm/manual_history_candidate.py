"""Qualification barrier for the native dated Desktop aggregate action."""
import sys

from .manual_history_plan import PlanRejected

# Release source gate: never override through a setting, request or environment.
# Change only after the exact hosted native transaction proof is green.
_NATIVE_ROUTE_QUALIFIED=False


class NativeHistoryCandidate:
    def __init__(self, local_guard):
        self._local_guard=local_guard

    def available(self, review):
        from .manual_history_atomic import _aggregate_members
        if _NATIVE_ROUTE_QUALIFIED is not True or sys.platform!="win32":
            return False
        try:
            return bool(_aggregate_members(review.days,review.kinds))
        except PlanRejected:
            return False

    def execute(self,planner,receipt,days,kinds,*,proof,owner,quiescent,approved):
        from .manual_history_multishard_protection import MultiHistoryProtection
        from .windows_manual_history_proof import execute_protected_windows_aggregate, execute_protected_windows_shards
        from .windows_security import current_sid

        if not self.available(proof.plan) or approved is not True:
            raise PlanRejected("native history action is not qualified")
        with self._local_guard():
            if owner() is None or quiescent() is not True:
                raise PlanRejected("native history owner no longer quiescent")
            execute=execute_protected_windows_shards if type(proof) is MultiHistoryProtection else execute_protected_windows_aggregate
            return execute(planner,receipt,days,kinds,proof=proof,
                expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True)
