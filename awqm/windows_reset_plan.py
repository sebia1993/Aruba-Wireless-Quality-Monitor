"""Canonical original Desktop reset plan, independent of current live inventory.

These bytes are evidence, not permission. Only the current owner's private NTFS
evidence boundary may supply them to a separately authorized recovery.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import stat

from .archive_retention import NAME as ARCHIVE_NAME
from .data_reset import Mode, ResetPlan, _HISTORY_FILES, _MIXED_DATABASES
from .data_reset_fence import RecoveryRequired
from .data_reset_journal import PendingReset
from .uninstall_scope import _DB_END, _RADIO, _known_root_file, _parts, _unique_fields

MAX_PLAN_BYTES = 4 * 1024 * 1024
_MAX_ROWS = 40_000
_FIELDS = {"format", "intent", "owner", "path", "stat_root", "rows", "unclassified"}


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def _number(value, low, stop):
    return type(value) is int and low <= value < stop


def _name_allowed(name):
    if type(name) is not str or not 1 <= len(name) <= 260 or "\\" in name:
        return False
    parts = _parts(name)
    if len(parts) != 3:
        return _known_root_file(name)
    base = parts[2]
    archive = ARCHIVE_NAME.fullmatch(parts[1])
    return parts[0] == "backup" and archive is not None and (
        base in ("manifest.json", "core.db", "web-audit.db", "interests.db")
        or (archive[1] == "aggregate" and base.startswith(("radio_5m_", "radio_1h_"))
            and _known_root_file("data/" + base)))


def _encode_plan_payload(plan, intent, owner, *, stat_root):
    if type(plan) is not ResetPlan or type(intent) is not PendingReset:
        raise RecoveryRequired()
    payload = _canonical({"format": 1, "intent": intent.bytes().decode("ascii"),
                          "owner": owner, "path": str(plan.root), "stat_root": stat_root,
                          "rows": plan.identities, "unclassified": plan.unclassified_count})
    return payload


def encode_windows_reset_plan(plan, intent, owner, *, stat_root):
    payload = _encode_plan_payload(plan,intent,owner,stat_root=stat_root)
    if decode_windows_reset_plan(payload, plan.root, intent, owner) != plan:
        raise RecoveryRequired()
    return payload


def _service_refs_valid(refs):
    if (type(refs) is not tuple or len(refs)>40000
            or any(type(name) is not str or len(name)>260 or "\\" in name
                   or len(_parts(name))!=2 or _parts(name)[0]!="secrets" for name in refs)
            or refs!=tuple(sorted(set(refs))) or len({name.casefold() for name in refs})!=len(refs)):
        raise RecoveryRequired()
    return set(refs)


def encode_service_reset_plan(plan,intent,owner,*,stat_root,service_refs):
    """Service's protected configured credential references extend only its plan."""
    payload=_encode_plan_payload(plan,intent,owner,stat_root=stat_root)
    if decode_service_reset_plan(payload,plan.root,intent,owner,service_refs=service_refs)!=plan:
        raise RecoveryRequired()
    return payload


def decode_windows_reset_plan(payload, root, intent, owner):
    """Desktop-only exact original plan; never stat live files."""
    return _decode_reset_plan(payload,root,intent,owner,service_refs=None)


def decode_service_reset_plan(payload,root,intent,owner,*,service_refs):
    """Service-only recovery plan; refs must be from protected original proof."""
    return _decode_reset_plan(payload,root,intent,owner,service_refs=_service_refs_valid(service_refs))


def _decode_reset_plan(payload, root, intent, owner, *, service_refs):
    """Shared exact inventory classification, without opening live files."""
    try:
        if (type(payload) is not bytes or not 0 < len(payload) <= MAX_PLAN_BYTES
                or type(intent) is not PendingReset or intent.native is not True
                or intent.scope != ("desktop" if service_refs is None else "service") or type(intent.mode) is not Mode
                or not _number(intent.target_count, 0, _MAX_ROWS + 1)
                or type(intent.backup) is not bool or type(owner) is not str
                or re.fullmatch(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}", owner) is None):
            raise ValueError()
        root = Path(root)
        if not root.is_absolute() or (root.parts[-2:] != ("AWQM", "desktop") if service_refs is None else root.name!="AWQM"):
            raise ValueError()
        value = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_fields)
        if (type(value) is not dict or value.keys() != _FIELDS or type(value["format"]) is not int
                or value["format"] != 1 or value["owner"] != owner or value["path"] != str(root)
                or value["intent"] != intent.bytes().decode("ascii") or _canonical(value) != payload):
            raise ValueError()
        base, rows, unknown = value["stat_root"], value["rows"], value["unclassified"]
        if (type(base) is not list or len(base) != 2 or not _number(base[0], 0, 2**64)
                or not _number(base[1], 1, 2**128) or type(rows) is not list
                or len(rows) > _MAX_ROWS or not _number(unknown, 0, 1_000_001)):
            raise ValueError()
        inventory, purge, mixed = [], [], []
        names, ids = set(), set()
        size = 0
        prior = None
        for row in rows:
            if type(row) is not list or len(row) != 2:
                raise ValueError()
            name, identity = row
            if (not (_name_allowed(name) or service_refs is not None and type(name) is str and name in service_refs) or name.casefold() in names or type(identity) is not list
                    or len(identity) != 5 or not _number(identity[0], 0, 2**64)
                    or not _number(identity[1], 1, 2**128) or not _number(identity[2], 0, 2**63)
                    or not _number(identity[3], -2**63, 2**63)
                    or not _number(identity[4], 0, 2**32) or not stat.S_ISREG(identity[4])
                    or tuple(identity[:2]) in ids):
                raise ValueError()
            key = (name.endswith("/manifest.json"), name)
            if prior is not None and key <= prior:
                raise ValueError()
            prior = key
            names.add(name.casefold())
            ids.add(tuple(identity[:2]))
            inventory.append((name, tuple(identity)))
            stem = _DB_END.sub("", name)
            if intent.mode is Mode.FULL or stem in _HISTORY_FILES or _RADIO.fullmatch(stem):
                purge.append(name)
                size += identity[2]
            elif stem in _MIXED_DATABASES and stem == name:
                mixed.append(name)
        signature = sha256(json.dumps([str(root), base, intent.scope, intent.mode.value, rows, unknown],
                          ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
        if (signature != intent.plan_signature or len(purge) + len(mixed) != intent.target_count
                or service_refs is not None and service_refs != {name for name,_ in inventory if not _name_allowed(name)}):
            raise ValueError()
        return ResetPlan(root, intent.scope, intent.mode, tuple(purge), tuple(mixed),
                         signature, tuple(inventory), size, bool(mixed), unknown,
                         len(inventory) - len(purge) - len(mixed) + unknown)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise RecoveryRequired() from None


def _plan_leaf(intent):
    if type(intent) is not PendingReset or type(intent.id) is not str or not re.fullmatch(r"[0-9a-f]{32}", intent.id):
        raise RecoveryRequired()
    return ".awqm-reset-original-plan-" + intent.id


def persist_original_windows_reset_plan(plan, intent, owner, *, stat_root, authorized):
    """Create/read back the protected checkpoint while the native gates are held.

    The caller's authorization must recheck the owning process, stopped scope
    and protected marker before and after the write. A failure leaves startup
    fenced; do not continue to staging or data mutation.
    """
    from .windows_security import (
        _hold_windows_reset_evidence, _write_held_desktop_reset_evidence, current_sid,
    )
    leaf = _plan_leaf(intent)
    payload = encode_windows_reset_plan(plan, intent, owner, stat_root=stat_root)

    def admitted():
        return authorized() is True and current_sid() == owner

    try:
        if not callable(authorized) or not admitted():
            raise RecoveryRequired()
        written = _write_held_desktop_reset_evidence(plan.root, leaf, intent.root_identity, owner,
                                                     payload, authorized=admitted)
        with _hold_windows_reset_evidence(plan.root, leaf, intent.root_identity, owner,
                                          include_identity=True) as (identity, stored):
            if (written != identity or stored != payload or not admitted()
                    or decode_windows_reset_plan(stored, plan.root, intent, owner) != plan):
                raise RecoveryRequired()
    except (ValueError, OSError):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


def load_original_windows_reset_plan(*, authorize, operation_id, disposition):
    """Read exact startup-fenced owner evidence, without taking any recovery action.

    The caller provides fresh consent bound to the requested operation and
    disposition. This does not admit normal startup or create/re-plan evidence.
    """
    from . import data_reset_quiescence as native
    from .data_reset_journal import _decode_bound, _root
    from .windows_security import (
        _hold_approved_reset_root, _hold_windows_reset_evidence, current_sid,
        read_held_windows_reset_marker,
    )
    if (not native._is_windows() or not callable(authorize) or type(operation_id) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", operation_id)
            or disposition not in ("commit", "rollback")
            or authorize(operation_id, disposition) is not True):
        raise RecoveryRequired()
    try:
        root = _root(native._native_scope_root("desktop"), "desktop")
        owner = current_sid()
        with native.collection_lease(), native.settings_restore_guard(root, strict_global=True):
            def admitted():
                return (authorize(operation_id, disposition) is True and current_sid() == owner
                        and native._native_scope_root("desktop") == root
                        and native._desktop_scm_state() in ("missing", "stopped"))

            if not admitted():
                raise RecoveryRequired()
            with _hold_approved_reset_root(root) as (_, held):
                root_identity = held.identity
                marker = read_held_windows_reset_marker(root, root_identity, owner)
                intent = _decode_bound(marker, "desktop", root_identity, native=True)
                if intent.id != operation_id:
                    raise RecoveryRequired()
                with _hold_windows_reset_evidence(root, _plan_leaf(intent), root_identity, owner) as payload:
                    plan = decode_windows_reset_plan(payload, root, intent, owner)
                    if not admitted() or read_held_windows_reset_marker(root, root_identity, owner) != marker:
                        raise RecoveryRequired()
                    if intent.backup:
                        from .windows_reset_backup_seal import hold_windows_reset_backup_seal
                        with hold_windows_reset_backup_seal(plan,intent,owner,authorized=admitted):
                            if read_held_windows_reset_marker(root,root_identity,owner) != marker:
                                raise RecoveryRequired()
                    return plan, intent
    except (OSError, ValueError, native.CollectionBusy):
        raise RecoveryRequired() from None
    except Exception as exc:
        if type(getattr(exc, "winerror", None)) is not int:
            raise
        raise RecoveryRequired() from None


def resume_original_windows_reset(*, authorize, operation_id, phase, disposition):
    """Resume a known, explicitly approved phase using only protected evidence.

    This is a recovery boundary, never a startup hook. Unknown or unsealed
    preparation still needs separate evidence/handling and is not admissible.
    """
    if not callable(authorize) or phase not in ("sealed", "terminal", "closeout"):
        raise RecoveryRequired()

    def requested(id_, choice):
        return authorize(id_, phase, choice) is True

    plan, intent = load_original_windows_reset_plan(authorize=requested, operation_id=operation_id,
                                                   disposition=disposition)
    if plan.mode is Mode.HISTORY:
        if intent.backup:
            from .windows_history_reset import resume_windows_desktop_backed_history_reset as resume
        else:
            from .windows_history_reset import resume_windows_desktop_history_reset as resume
    elif plan.mode is Mode.FULL:
        if intent.backup:
            from .windows_full_reset import resume_windows_desktop_backed_full_reset as resume
            return resume(plan,intent,phase=phase,disposition=disposition,
                          authorized=lambda: requested(operation_id,disposition))
        from .windows_full_reset import resume_windows_desktop_full_reset as resume
    else:
        raise RecoveryRequired()
    return resume(plan, intent, phase=phase, disposition=disposition,
                  authorized=lambda: requested(operation_id, disposition))
