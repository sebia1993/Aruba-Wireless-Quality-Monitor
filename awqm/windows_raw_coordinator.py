"""Candidate-only native raw retirement coordinator.

No route invokes this module. A one-use verified dated approval, actual
stopped native owner lease, read-only held dependency and saved-point proof,
and protected durable phase chain must all agree. Any ambiguity leaves the
startup fence; no automatic recovery or deletion retry is attempted.
"""
from contextlib import contextmanager
from dataclasses import replace
import json
import re
from hashlib import sha256
from pathlib import Path
from time import monotonic,time
import sys

from .manual_history_plan import PlanRejected,_canonical_root
from .manual_history_evidence import _closed_file
from .manual_history_protection import (_ledger_evidence,_OPTIONAL_DATA,_PINNABLE_METADATA,
    _CONTROL_LEDGER,_dependency_path)
from .manual_history_raw_candidate import (
    _check_before_mode_or_delete,_native_modes_only,_member_paths,_storage_mode,
    _verify_saved_point,execute_raw_delete_candidate,inspect_raw_terminal_candidate,
    make_raw_candidate_intent,require_raw_candidate_startup_clear,
    encode_raw_phase,_read_terminal_without_writing,_verify_restored_terminal,
)
from .windows_manual_history_lease import windows_desktop_raw_lease
from .windows_manual_history_proof import _pin_existing_proof,pin_reviewed_windows_raw_backup
from .windows_raw_phase_store import WindowsRawPhaseCandidateStore
from .windows_security import current_sid


def raw_recovery_owner_tag(state,sid):
    """Private durable binding; an HTTP session is intentionally not a root identity."""
    if type(sid) is not str or not re.fullmatch(r"S-1-(?:[0-9]+-)*[0-9]+",sid,flags=re.ASCII):
        raise PlanRejected("raw recovery Windows identity unverified")
    root,root_id=_canonical_root(Path(state))
    _,collection_id=_canonical_root(root/"data")
    value=json.dumps(["AWQM.raw-recovery.v1",sid,root_id,collection_id],
                     separators=(",",":"),ensure_ascii=True)
    return sha256(value.encode("ascii")).hexdigest()


def find_raw_recovery_saved_point(state,intent,*,allowed):
    """Locate the same protected saved point. No caller path or new backup is accepted."""
    from .manual_history_backup_choice import _POINT
    encode_raw_phase(intent,"prepared")
    if not callable(allowed) or allowed() is not True:
        raise PlanRejected("raw recovery consent unavailable")
    root,identity=_canonical_root(Path(state)/"backup")
    found=[]
    for index,entry in enumerate(root.iterdir()):
        if index>=512 or allowed() is not True:
            raise PlanRejected("raw recovery saved point discovery held")
        if not _POINT.fullmatch(entry.name):
            continue
        try:
            path,bid=_canonical_root(entry)
        except (OSError,ValueError):
            continue
        if bid==intent.backup_id and path.parent==root:
            _verify_saved_point(path,intent,allowed)
            found.append(path)
    if len(found)!=1 or _canonical_root(root)!=(root,identity) or allowed() is not True:
        raise PlanRejected("raw recovery saved point unavailable")
    _verify_saved_point(found[0],intent,allowed)
    return found[0]


def _dependency_paths(state,intent,allowed):
    state,_=_canonical_root(Path(state))
    live,lid=_canonical_root(state/"data")
    control,_=_canonical_root(state/"control")
    if lid!=intent.root_id:
        raise PlanRejected("raw dependency root changed")
    children,observed=_ledger_evidence(state,live,allowed,days=tuple(target.day for target in intent.targets))
    facts=dict(observed)
    required={"core.db",*_OPTIONAL_DATA}
    if (not required<=set(facts)<=required|_PINNABLE_METADATA|{_CONTROL_LEDGER}
            or any(stamp is None for stamp in facts.values())):
        raise PlanRejected("all raw operator dependency slots must be pinnable")
    aggregate={f"radio_{tag}_{t.day[:6]}.db" for t in intent.targets for tag in ("5m","1h")}
    names=tuple(sorted((set(facts)-{"core.db"})|aggregate))
    files=tuple(_dependency_path(state,live,name) for name in names)
    if any(_closed_file(path) is None for path in files):
        raise PlanRejected("raw retained aggregate dependency missing")
    return (state,live,control),files,children


@contextmanager
def _pin_raw_dependencies(state,intent,sid,allowed):
    folders,files,children=_dependency_paths(state,intent,allowed)
    live,control=folders[1:]
    expected=set(children)
    expected_control={path.name for path in files if path.parent==control}
    writer_names={"core.db",*(f"radio_{t.day}.db" for t in intent.targets)}
    transient={name+suffix for name in writer_names for suffix in ("-wal","-shm","-journal")}
    with _pin_existing_proof(folders,files,allowed=allowed,sid=sid,phase_parent=folders[0]) as pinned:
        def held():
            if not pinned() or current_sid()!=sid:
                return False
            try:
                visible={path.name for path in live.iterdir()}
                return expected<=visible<=expected|transient and {path.name for path in control.iterdir()}==expected_control
            except (OSError,ValueError):
                return False
        if not held() or _dependency_paths(state,intent,held)!=(folders,files,children):
            raise PlanRejected("raw pinned dependency scope changed")
        yield held


def run_protected_windows_raw_candidate(planner,receipt,days,*,state,backup,expected_sid,
                                        owner,quiescent,approved,operation):
    """Qualify one exact, explicitly approved native transaction, no HTTP entry."""
    if (sys.platform!="win32" or approved is not True or not callable(owner) or not callable(quiescent)
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native raw approval unavailable")
    identity=owner()
    if type(identity) is not str or not identity or quiescent() is not True:
        raise PlanRejected("native raw owner unavailable")
    deadline=monotonic()+90
    def allowed():
        return (monotonic()<deadline and owner()==identity and quiescent() is True
                and current_sid()==expected_sid)
    state,_=_canonical_root(Path(state)); live,_=_canonical_root(state/"data")
    require_raw_candidate_startup_clear(state)
    with windows_desktop_raw_lease(state,live,expected_sid,days=days,authorized=allowed,
                                   quiescent=quiescent) as lease:
        def native():
            return allowed() is True and lease() is True
        if not native():
            raise PlanRejected("native raw owner no longer pinned")
        intent=make_raw_candidate_intent(planner,receipt,days,state=state,backup=backup,
                    owner=lambda:identity if native() else None,quiescent=native,approved=True,operation=operation)
        # The planner has already consumed the exact live browser owner's
        # receipt. Phase documents must survive a crash/restart, so bind
        # them to the current Windows SID and exact two native directory
        # identities instead of persisting the random browser session hash.
        intent=replace(intent,owner_tag=raw_recovery_owner_tag(state,expected_sid))
        encode_raw_phase(intent,"prepared")
        with pin_reviewed_windows_raw_backup(state,backup,intent,expected_sid,allowed=native) as saved:
            with _pin_raw_dependencies(state,intent,expected_sid,saved) as dependencies:
                def active():
                    return dependencies() is True and saved() is True and native() is True
                wall_clock=planner._wall_clock
                _check_before_mode_or_delete(live,backup,intent,active,wall_clock=wall_clock)
                phase=WindowsRawPhaseCandidateStore(state,expected_sid=expected_sid,
                    owner_tag=intent.owner_tag,active=active)
                phase.begin(intent)
                def permit(value,required):
                    return value==intent and active() and phase.read()==(intent,required)
                _native_modes_only(live,intent,phase="prepared",held=permit)
                _check_before_mode_or_delete(live,backup,intent,active,wall_clock=wall_clock)
                phase.advance(intent,"delete_mode_verified")
                outcome=execute_raw_delete_candidate(live,intent,held=permit)
                _verify_saved_point(backup,intent,active)
                if inspect_raw_terminal_candidate(live,intent,held=permit)!=outcome:
                    raise PlanRejected("native raw terminal proof changed")
                phase.advance(intent,outcome)
                _native_modes_only(live,intent,phase=outcome,held=permit)
                if tuple(_storage_mode(path) for path in _member_paths(live,intent))!=intent.original_modes:
                    raise PlanRejected("native raw original modes not proved")
                phase.advance(intent,"modes_restored")
                if (not active() or phase.terminal_outcome(intent)!=outcome
                        or phase.prepare_closeout(intent)!=outcome or phase.archive_terminal(intent)!=outcome):
                    raise PlanRejected("native raw terminal archive not proved")
                if phase.closeout_terminal_candidate(intent,backup)!=outcome:
                    raise PlanRejected("native raw closeout not proved")
                require_raw_candidate_startup_clear(state)
                if outcome!="committed":
                    raise PlanRejected("native raw transaction did not commit")
                return {"state":"completed","deleted_rows":sum(t.manifest[2] for t in intent.targets),
                        "actual_reclaimed_bytes":None}



def discover_protected_raw_recovery(*,state,expected_sid,owner,quiescent):
    """Read exact owner-only restart evidence; never repair, delete or clear here."""
    from .collection_owner import local_collection_lease
    from .control_ledger import settings_restore_guard
    from .windows_manual_history_lease import _native_desktop_state
    from .storage_locations import resolve_runtime_storage_locations
    if (sys.platform!="win32" or not callable(owner) or not callable(quiescent)
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native raw recovery discovery unavailable")
    identity=owner()
    if type(identity) is not str or not identity or quiescent() is not True:
        raise PlanRejected("native raw recovery discovery owner unavailable")
    state,root_id=_canonical_root(Path(state))
    if _canonical_root(_native_desktop_state())!=(state,root_id):
        raise PlanRejected("native raw recovery discovery root mismatch")
    tag=raw_recovery_owner_tag(state,expected_sid)
    deadline=monotonic()+60
    with local_collection_lease(),settings_restore_guard(state,strict_global=True):
        def active():
            if (monotonic()>=deadline or owner()!=identity or quiescent() is not True
                    or current_sid()!=expected_sid):
                return False
            selected=resolve_runtime_storage_locations(state,owner="desktop")
            return (selected.revision==0 and selected.collection==state/"data"
                    and _canonical_root(state)==(state,root_id)
                    and raw_recovery_owner_tag(state,expected_sid)==tag)
        phase=WindowsRawPhaseCandidateStore(state,expected_sid=expected_sid,owner_tag=tag,active=active)
        intent,stage=phase.read_pending_recovery()
        saved=find_raw_recovery_saved_point(state,intent,allowed=active)
        if stage=="archived":
            phase.verify_archived_terminal(intent,saved)
        if phase.read_pending_recovery()!=(intent,stage) or not active():
            raise PlanRejected("native raw recovery discovery changed")
        return intent,saved,stage


def recover_protected_windows_raw_candidate(intent,*,state,backup,expected_sid,
                                            owner,quiescent,approved):
    """Candidate-only explicit reconciliation, never a second DELETE.

    The caller supplies an already reviewed exact durable intent, not file
    names or arbitrary SQL. Unresolved journals, mixed results, changed owner
    or saved point, and incomplete evidence retain the startup fence.
    """
    if (approved is not True or sys.platform!="win32" or not callable(owner)
            or not callable(quiescent) or type(expected_sid) is not str
            or current_sid()!=expected_sid):
        raise PlanRejected("separate native raw recovery approval unavailable")
    encode_raw_phase(intent,"prepared")
    identity=owner()
    if type(identity) is not str or not identity or quiescent() is not True:
        raise PlanRejected("native raw recovery owner changed")
    deadline=monotonic()+90
    def allowed():
        return (monotonic()<deadline and owner()==identity and quiescent() is True
                and current_sid()==expected_sid)
    state,_=_canonical_root(Path(state))
    live,live_identity=_canonical_root(state/"data")
    if (live_identity!=intent.root_id or
            raw_recovery_owner_tag(state,expected_sid)!=intent.owner_tag):
        raise PlanRejected("native raw recovery scope changed")
    days=tuple(t.day for t in intent.targets)
    with windows_desktop_raw_lease(state,live,expected_sid,days=days,
                                   authorized=allowed,quiescent=quiescent) as lease:
        def native():
            return allowed() is True and lease() is True
        with pin_reviewed_windows_raw_backup(state,backup,intent,expected_sid,allowed=native) as saved:
            with _pin_raw_dependencies(state,intent,expected_sid,saved) as dependencies:
                def active():
                    return dependencies() is True and saved() is True and native() is True
                phase=WindowsRawPhaseCandidateStore(state,expected_sid=expected_sid,
                    owner_tag=intent.owner_tag,active=active)
                def present(path):
                    try:
                        path.lstat()
                        return True
                    except FileNotFoundError:
                        return False
                if not active():
                    raise PlanRejected("native raw recovery proof revoked")
                guard_present=present(phase.closeout)
                if present(phase.folder):
                    known,stage=phase.read()
                    if known!=intent:
                        raise PlanRejected("native raw recovery intent changed")
                    def permit(value,required):
                        return value==intent and active() and phase.read()==(intent,required)
                    if guard_present and stage!="modes_restored":
                        raise PlanRejected("native raw recovery closeout phase mismatch")
                    if stage in ("prepared","delete_mode_verified"):
                        outcome=_read_terminal_without_writing(live,intent,active)
                        if stage=="prepared" and outcome!="rolled_back":
                            raise PlanRejected("native raw data changed before commit admission")
                        phase.advance(intent,outcome)
                        stage=outcome
                    if stage in ("committed","rolled_back"):
                        if _read_terminal_without_writing(live,intent,active)!=stage:
                            raise PlanRejected("native raw recovery outcome changed")
                        _native_modes_only(live,intent,phase=stage,held=permit)
                        _verify_saved_point(backup,intent,active)
                        phase.advance(intent,"modes_restored")
                    outcome=phase.terminal_outcome(intent)
                    _verify_restored_terminal(live,backup,intent,outcome,active)
                    if not guard_present and phase.prepare_closeout(intent)!=outcome:
                        raise PlanRejected("native raw recovery receipt unverified")
                    if phase.archive_terminal(intent)!=outcome:
                        raise PlanRejected("native raw recovery archive unverified")
                elif guard_present:
                    outcome=phase.verify_archived_terminal(intent,backup)
                else:
                    raise PlanRejected("native raw recovery fence absent")
                if not active() or phase.closeout_terminal_candidate(intent,backup)!=outcome:
                    raise PlanRejected("native raw recovery closeout not proved")
                require_raw_candidate_startup_clear(state)
                return outcome
