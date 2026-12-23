"""Explicit checkout-free data coverage and limited portable reset exports.

Coverage is a disclosure, not evidence of a reset or a backup. The exact
operator session must affirm it once before a caller may do native work.
"""
from dataclasses import dataclass
from threading import Lock
from time import monotonic
import json
import secrets

from .collection_policy import CollectionPolicy, MAX_POLICY_BYTES, POLICY_FILE
from .data_reset import Mode, ResetPlan, StalePlan
from .data_reset_fence import RecoveryRequired
from .portable_settings_backup import decode_device_policy_bundle, encode_device_policy_bundle
from .uninstall_scope import _RADIO, _known_root_file, _unique_fields
from .reset_management_capsule import REGISTRY_HISTORY
from .reset_focus_capsule import FOCUS_HISTORY
from .reset_core_hang_capsule import CORE_HISTORY, HANG_HISTORY


def radio_aggregate(name):
    match = _RADIO.fullmatch(name)
    return bool(match and match[1] and _known_root_file(name))


@dataclass(frozen=True, slots=True, repr=False)
class ResetBackupCoverage:
    selected: tuple
    credentials: tuple
    unsupported: tuple
    retained_count: int

    @property
    def review_only(self):
        # These capsules deliberately cannot restore deleted detail. Count
        # them separately from files wholly excluded from the external copy.
        return tuple(name for name in self.selected if name in
                     (REGISTRY_HISTORY,FOCUS_HISTORY,CORE_HISTORY,HANG_HISTORY))

    @property
    def omissions(self):
        return len(self.credentials)+len(self.unsupported)+len(self.review_only)

    def public(self):
        return {"included_radio": sum(radio_aggregate(p) for p in self.selected),
                "included_collection_policy": int(POLICY_FILE in self.selected),
                "excluded_credentials": len(self.credentials),
                "excluded_unsupported": len(self.unsupported),
                **({"review_only_projections":len(self.review_only)} if self.review_only else {}),
                "kept_by_reset": self.retained_count,
                **({"included_management_continuity": 1,
                    "management_continuity_restore": "offline_review_only",
                    "management_continuity_excludes_registry": True}
                    if REGISTRY_HISTORY in self.selected else {}),
                **({"included_focus_observations": 1,
                    "focus_observations_restore": "offline_review_only",
                    "focus_observations_exclude_notes": True}
                    if FOCUS_HISTORY in self.selected else {}),
                **({"included_core_radio_timing_review_only": 1} if CORE_HISTORY in self.selected else {}),
                **({"included_hang_timing_relations_review_only": 1} if HANG_HISTORY in self.selected else {})}


def review_reset_backup_coverage(plan):
    if (type(plan) is not ResetPlan or plan.scope != "desktop" or plan.mode not in (Mode.HISTORY, Mode.FULL)
            or type(plan.purge_files) is not tuple or type(plan.mixed_databases) is not tuple
            or type(plan.retained_count) is not int or plan.retained_count < 0):
        raise RecoveryRequired()
    return _review_reset_backup_targets(plan)


def _review_reset_backup_targets(plan, *, additional_credentials=()):
    # This private classifier is shared with the separately authenticated
    # Service scope. It never grants export or deletion permission.
    # The same reset inventory supplies the deletion/retention boundary but
    # cannot by itself authorize exporting a file or its raw contents.
    targets = plan.purge_files + plan.mixed_databases
    if (len(targets) > 10000 or any(type(name) is not str for name in targets)
            or len(set(targets)) != len(targets)):
        raise RecoveryRequired()
    selected, credentials, unsupported = [], [], []
    for name in sorted(targets):
        if (name in plan.purge_files and (name in additional_credentials or name.startswith("secrets/")
                or name in ("devices.sqlite3", "config/service.json") or name.endswith(".dpapi"))):
            credentials.append(name)
        elif (name == POLICY_FILE or radio_aggregate(name)
              or (plan.mode is Mode.HISTORY and name in (REGISTRY_HISTORY,FOCUS_HISTORY,CORE_HISTORY,HANG_HISTORY) and name in plan.mixed_databases)):
            selected.append(name)
        else:
            unsupported.append(name)
    return ResetBackupCoverage(tuple(selected), tuple(credentials), tuple(unsupported), plan.retained_count)


def render_collection_policy(raw):
    """Produce an existing importable policy bundle with no unknown bytes."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_POLICY_BYTES:
        raise RecoveryRequired()
    try:
        source = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        policy = CollectionPolicy.from_dict(source)
        # The persisted format has explicit keys, a recomputed identifier
        # and normalized holiday dates. Do not back up guessed defaults.
        if source != policy.to_dict():
            raise RecoveryRequired()
        payload = encode_device_policy_bundle(collection_policy=policy.to_dict())
        if decode_device_policy_bundle(payload)["sections"] != {"collection_policy": policy.to_dict()}:
            raise RecoveryRequired()
        return payload
    except (KeyError, TypeError, ValueError, RecursionError):
        raise RecoveryRequired() from None


def _destination_id(value):
    return (type(value) is tuple and len(value) == 2
            and all(type(part) is int for part in value) and 0 <= value[0] < 2**32
            and 0 < value[1] < 2**64)


class ResetBackupConsents:
    """One short-lived exact coverage/destination approval per loopback owner."""
    def __init__(self, *, clock=monotonic, ttl=180):
        if type(ttl) is not int or not 0 < ttl <= 180:
            raise ValueError("invalid backup approval lifetime")
        self._lock, self._clock, self._ttl = Lock(), clock, ttl
        self._entries = {}

    @staticmethod
    def _validate(owner, plan, coverage, destination):
        if (type(owner) is not str or not owner or len(owner) > 256
                or type(coverage) is not ResetBackupCoverage
                or coverage != review_reset_backup_coverage(plan) or not coverage.selected
                or not _destination_id(destination)):
            raise StalePlan("backup review no longer applies")

    def issue(self, owner, plan, coverage, destination, *, acknowledged):
        if acknowledged is not True:
            raise StalePlan("backup review requires explicit consent")
        self._validate(owner, plan, coverage, destination)
        with self._lock:
            now = self._clock()
            self._entries = {key: row for key, row in self._entries.items()
                             if row[0] != owner and row[-1] > now}
            if len(self._entries) >= 32:
                raise StalePlan("backup review capacity unavailable")
            token = secrets.token_urlsafe(24)
            self._entries[token] = owner, plan, coverage, destination, now + self._ttl
            return token

    def consume(self, owner, token, plan, coverage, destination):
        self._validate(owner, plan, coverage, destination)
        if type(token) is not str or len(token) != 32:
            raise StalePlan("backup review no longer applies")
        with self._lock:
            row = self._entries.get(token)
            if (row is None or row[:4] != (owner, plan, coverage, destination)
                    or row[-1] <= self._clock()):
                raise StalePlan("backup review no longer applies")
            self._entries.pop(token)
        return coverage

    def cancel(self, owner, token):
        if type(owner) is not str or type(token) is not str:
            return False
        with self._lock:
            row = self._entries.get(token)
            if row is None or row[0] != owner:
                return False
            self._entries.pop(token)
            return True
