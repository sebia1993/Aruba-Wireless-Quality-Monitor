"""Qualification barrier for the native dated Desktop aggregate action."""
import sys

from .manual_history_plan import PlanRejected

# Release source gate: never override through a setting, request or environment.
# Change only after the exact hosted native transaction proof is green.
_NATIVE_ROUTE_QUALIFIED=False
# Hosted Windows #770, abf50d5e7dd644120bb7bed26e90b359dcddb8a1:
# exact authenticated HTTP approval and native writer ran successfully;
# all six jobs passed. Only independently reviewed modern-only dates.
_MODERN_ROUTE_QUALIFIED=True


class NativeHistoryCandidate:
    def __init__(self, local_guard):
        self._local_guard=local_guard

    def available(self, review):
        from .manual_history_atomic import _aggregate_members
        if sys.platform!="win32":
            return False
        if review.kinds==("modern_rf",):
            return _MODERN_ROUTE_QUALIFIED is True and 1<=len(review.days)<=31
        if review.kinds==("raw",):
            from .manual_history_raw_candidate import RAW_NATIVE_ROUTE_QUALIFIED
            return RAW_NATIVE_ROUTE_QUALIFIED is True and 1<=len(review.days)<=9
        if _NATIVE_ROUTE_QUALIFIED is not True:
            return False
        try:
            return bool(_aggregate_members(review.days,review.kinds))
        except PlanRejected:
            return False

    def execute(self,planner,receipt,days,kinds,*,proof,owner,quiescent,approved):
        from .manual_history_multishard_protection import MultiHistoryProtection
        from .windows_manual_history_proof import execute_protected_windows_aggregate, execute_protected_windows_shards
        from .windows_security import current_sid
        from .manual_history_raw_review import RawSelectionProtection
        from .manual_history_execution import AggregateDayResult
        from .manual_history_modern_protection import ModernHistorySelectionProof

        if not self.available(proof.plan) or approved is not True:
            raise PlanRejected("native history action is not qualified")
        with self._local_guard():
            if owner() is None or quiescent() is not True:
                raise PlanRejected("native history owner no longer quiescent")
            if type(proof) is ModernHistorySelectionProof:
                from .windows_manual_history_modern import ModernHistoryApproval,execute_windows_modern_history
                plan,current,identity=planner._consume_for_execution(receipt,days,kinds,
                    owner=owner,quiescent=quiescent,approved=True)
                protected=proof.protection
                if (plan!=proof.plan or kinds!=("modern_rf",)
                        or protected.bound.owner_identity!=identity
                        or protected.bound.selection.days!=days
                        or protected.bound.selection.live_stamp!=current[1]
                        or protected.bound.selection.counts!=current[2]):
                    raise PlanRejected("modern protected proof differs from the reviewed plan")
                grant=ModernHistoryApproval(protected,owner=identity,days=days,approved=True)
                outcome=execute_windows_modern_history(protected,grant,owner=identity,days=days,
                                                       expected_sid=current_sid())
                return tuple(AggregateDayResult(day,"modern_rf",outcome,
                    sum(count for _,count in rows) if outcome=="completed" else None)
                    for day,rows in protected.bound.selection.counts)
            if type(proof) is RawSelectionProtection:
                from secrets import token_hex
                from .windows_raw_coordinator import run_protected_windows_raw_candidate
                if (receipt!=proof.plan.receipt or days!=proof.plan.days
                        or kinds!=("raw",) or owner()!=proof.owner_identity):
                    raise PlanRejected("raw execution scope differs from reviewed approval")
                proof.validate(owner=owner,quiescent=quiescent,wall_clock=planner._wall_clock)
                result=run_protected_windows_raw_candidate(planner,receipt,days,state=proof.state,
                    backup=proof.backup,expected_sid=current_sid(),owner=owner,quiescent=quiescent,
                    approved=True,operation=token_hex(16))
                if result!={"state":"completed","deleted_rows":sum(count for _,count in proof.review.rows_by_day),
                            "actual_reclaimed_bytes":None}:
                    return tuple(AggregateDayResult(day,"raw","unconfirmed",None) for day in days)
                return tuple(AggregateDayResult(day,"raw","completed",count)
                             for day,count in proof.review.rows_by_day)
            execute=execute_protected_windows_shards if type(proof) is MultiHistoryProtection else execute_protected_windows_aggregate
            return execute(planner,receipt,days,kinds,proof=proof,
                expected_sid=current_sid(),owner=owner,quiescent=quiescent,approved=True)
