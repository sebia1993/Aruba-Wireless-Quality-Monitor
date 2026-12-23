"""Shared read-only reset admission for the actual default Desktop topology."""
from pathlib import Path


def reset_storage_recovery_clear(root):
    from .manual_history_raw_candidate import require_raw_candidate_startup_clear
    try:
        require_raw_candidate_startup_clear(root)
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def default_reset_storage_scope(root):
    from .storage_locations import inspect_runtime_storage_locations
    from .manual_history_plan import _canonical_root
    try:
        original=Path(root)
        root,identity=_canonical_root(original)
        if not reset_storage_recovery_clear(root):
            return False
        # Preserve the newer fixed-root native lstat-only topology guard.
        from .data_reset import require_default_desktop_storage
        require_default_desktop_storage(root)
        selected=inspect_runtime_storage_locations(root,owner="desktop")
        return (selected.state==root and selected.collection==root/"data" and
                selected.backup==root/"backup" and selected.revision==0 and
                selected.backup_available is True and
                _canonical_root(original)==(root,identity))
    except (OSError, ValueError, RuntimeError):
        return False


def reset_clear_for_history(root):
    from .data_reset_fence import require_startup_clear, RecoveryRequired
    try:
        require_startup_clear(root)
        return True
    except (OSError, ValueError, RuntimeError, RecoveryRequired):
        return False
