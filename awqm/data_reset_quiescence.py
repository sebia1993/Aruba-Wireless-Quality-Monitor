"""Rehearse reset preparation under the application's established owner gates."""
from contextlib import contextmanager
import os

from .collection_owner import local_collection_lease
from .control_ledger import settings_restore_guard
from .data_reset import ResetPlan, StalePlan
from .data_reset_fence import RecoveryRequired, require_startup_clear
from .data_reset_journal import _root, prepare_intent


@contextmanager
def prepare_desktop_reset(confirmed, *, backup, authorized):
    """Prepare, but never apply a Desktop reset, while both owner gates hold.

    Call only after an explicitly stopped local writer and reviewed owner
    action. Do not stop another process, clear an unknown owner, or open the
    product routes from this POSIX rehearsal. On exit, leave the startup
    fence even after failure. Service and native NTFS need separate proof.
    """
    if (not isinstance(confirmed, ResetPlan) or confirmed.scope != "desktop"
            or type(backup) is not bool or not callable(authorized)
            or authorized() is not True):
        raise StalePlan("reset confirmation no longer applies")
    if os.name != "posix":
        raise RecoveryRequired()
    root = _root(confirmed.root, confirmed.scope)
    if not root.is_dir():
        raise StalePlan("reset target no longer exists")
    require_startup_clear(root)
    with local_collection_lease(), settings_restore_guard(root):
        if authorized() is not True:
            raise StalePlan("reset confirmation no longer applies")
        # Rebuild the exact plan after owner acquisition, before the first
        # preparation write. Changes from the stopped writer invalidate consent.
        yield prepare_intent(confirmed, backup=backup)
