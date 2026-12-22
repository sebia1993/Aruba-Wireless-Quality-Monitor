"""Private future FULL disclosure plan; no archive authorization or mutation."""
from dataclasses import dataclass, field

from .collection_policy import POLICY_FILE
from .data_reset import Mode, ResetPlan
from .data_reset_fence import RecoveryRequired
from .reset_backup_logical import radio_aggregate
from .uninstall_scope import _known_root_file


@dataclass(frozen=True, slots=True, repr=False)
class FullExternalScope:
    portable: tuple[str,...] = field(repr=False)
    local_custody_only: tuple[str,...] = field(repr=False)
    unverified: tuple[str,...] = field(repr=False)
    full_targets: tuple[str,...] = field(repr=False)

    def public(self):
        return {"portable_scope": "verified_radio_and_sanitized_collection_policy_only",
                "external_items": len(self.portable),
                "excluded_from_external_local_custody_only": len(self.local_custody_only),
                "unverified_coverage": len(self.unverified),
                "full_delete_targets": len(self.full_targets),
                "can_queue": False}


def propose_full_external_scope(plan):
    """Report backup visibility independently of the original FULL file set.

    This deliberately cannot authorize backup or destruction. The product must
    gain separately approved exclusion wording, exact native custody for every
    target, and independently verified external copies before offering it.
    """
    if (type(plan) is not ResetPlan or plan.scope!="desktop" or plan.mode is not Mode.FULL
            or plan.mixed_databases or not plan.purge_files):
        raise RecoveryRequired()
    targets=plan.purge_files
    if len(targets)>10_000 or len(set(targets))!=len(targets):
        raise RecoveryRequired()
    portable,custody,unverified=[],[],[]
    for name in targets:
        if type(name) is not str:
            raise RecoveryRequired()
        if radio_aggregate(name) or name==POLICY_FILE:
            portable.append(name)
        elif (_known_root_file(name) and (name.startswith("secrets/") or name.startswith("devices.sqlite3")
                                         or name.endswith(".dpapi"))):
            custody.append(name)
        else:
            # Includes unproven internal-backup retirement and mixed DB exports.
            unverified.append(name)
    return FullExternalScope(tuple(portable),tuple(custody),tuple(unverified),targets)
