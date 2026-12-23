"""Pin exact verified backup and ancillary proof using read-only native handles.

Public product mutation stays unconnected unless the exact protected proof
and its available slots can be held together with the Windows writer lease.
"""
from contextlib import ExitStack,contextmanager
from pathlib import Path
import sys

from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected,_canonical_root,_stamp
from .manual_history_protection import (_HistoryProtection,_OPTIONAL_DATA,_PINNABLE_METADATA,
    _CONTROL_LEDGER,_dependency_path,_control_members)
from .windows_manual_history_lease import _handle_id,_pin
from .windows_security import current_sid


def _proof_paths(proof):
    backup_receipt=proof.binding[0][0][1]
    source_receipt=proof.binding[1][1]
    required={"core.db",*_OPTIONAL_DATA}
    names_seen={name for name,_ in source_receipt}
    retired_raw={f"radio_{day}.db" for day in proof.plan.days}
    if (not required<=names_seen<=required|_PINNABLE_METADATA|{_CONTROL_LEDGER}|retired_raw
            or len(names_seen)!=len(source_receipt)
            or any(stamp is None for _,stamp in source_receipt)):
        # The read-only proof can describe absence, but this mutation boundary
        # cannot hold an absent ancillary SQLite slot against action-time drift.
        raise PlanRejected("all dependency evidence slots must be pinnable")
    names = getattr(proof,"file_names",None)
    if names is None:
        names = (proof.file_name,)
    backup_names={name for name,_ in backup_receipt}
    if (not {"core.db",*names}<=backup_names
            or len(backup_names)!=len(backup_receipt)
            or any(not name or Path(name).name!=name or "/" in name or "\\" in name for name in backup_names)):
        raise PlanRejected("verified backup member set changed")
    folders=(proof.state,proof.live,proof.backup.parent,proof.backup,proof.state/"control")
    files=tuple(_dependency_path(proof.state,proof.live,name) for name,_ in source_receipt)+(
        proof.backup/"manifest.json",*(proof.backup/name for name in sorted(backup_names)))
    if any(proof.live/name in files for name in names):
        raise PlanRejected("aggregate target aliases proof")
    return folders,files


@contextmanager
def _pin_existing_proof(folders,files,*,allowed,sid,phase_parent=None):
    import win32api
    import win32con
    import win32file

    def serial(root):
        if win32file.GetDriveType(root.anchor)!=win32con.DRIVE_FIXED:
            raise PlanRejected("proof data not on a fixed drive")
        info=win32api.GetVolumeInformation(root.anchor)
        if len(info)!=5 or info[4]!="NTFS":
            raise PlanRejected("proof data not on NTFS")
        return info[1]&0xffffffff

    # Only the exact outer state root may permit directory write sharing
    # so the separately held raw phase store can add its private fence.
    # Backup descendants and all files remain deny-write and deny-delete.
    if phase_parent is not None and (phase_parent != folders[0] or phase_parent in files):
        raise PlanRejected("unverified phase parent")
    typed={}
    for folder in folders:
        if _canonical_root(folder)[0]!=folder:
            raise PlanRejected("proof directory is not the exact reviewed path")
        volume=serial(folder)
        for parent in (*reversed(folder.parents),folder):
            typed.setdefault(parent,(True,volume,parent in folders))
    for file in files:
        if file in typed or file.parent not in typed:
            raise PlanRejected("unbound proof file path")
        typed[file]=(False,typed[file.parent][1],True)
    with ExitStack() as handles:
        observed={}
        seen=set()
        for path,(directory,volume,owned) in typed.items():
            if allowed() is not True:
                raise PlanRejected("protected operation revoked")
            before=_stamp(path,directory=True) if directory else _closed_file(path)
            if before is None:
                raise PlanRejected("pinned proof slot disappeared")
            handle,native=handles.enter_context(_pin(path,directory=directory,volume=volume,
                owner=sid if owned else None,share_write=directory and path==phase_parent))
            now=_stamp(path,directory=True) if directory else _closed_file(path)
            if native in seen or now!=before or now[1]!=native[1]:
                raise PlanRejected("unexpected proof file identity")
            observed[path]=(directory,volume,handle,native,before)
            seen.add(native)
        active=True

        def still_held():
            if not active or allowed() is not True:
                return False
            try:
                for path,(d,v,h,identity,stamp) in observed.items():
                    fresh=_stamp(path,directory=True) if d else _closed_file(path)
                    if fresh!=stamp or _handle_id(h,directory=d,volume=v)!=identity:
                        return False
                return True
            except (OSError,ValueError,TypeError):
                return False
            except Exception as exc:
                if type(getattr(exc,"winerror",None)) is int:
                    return False
                raise
        try:
            if not still_held():
                raise PlanRejected("pinned evidence changed")
            yield still_held
        finally:
            active=False


@contextmanager
def pin_reviewed_windows_history_proof(proof,expected_sid,*,allowed):
    """Hold all evidence files, then re-run exact checks before admitting use."""
    if (sys.platform!="win32" or type(proof) is not _HistoryProtection
            or type(expected_sid) is not str or current_sid()!=expected_sid
            or not callable(allowed) or allowed() is not True):
        raise PlanRejected("native protection proof unavailable")
    folders,files=_proof_paths(proof)
    try:
        with _pin_existing_proof(folders,files,allowed=allowed,sid=expected_sid) as pinned:
            expected_names=set(proof.binding[1][0])
            backup_names={path.name for path in files if path.parent==proof.backup}
            journal=proof.file_name+"-journal"
            def active():
                if not pinned():
                    return False
                live={path.name for path in proof.live.iterdir()}
                # Only this known writer's standalone rollback journal may
                # appear during a transaction; every other drift aborts.
                return (live in (expected_names,expected_names|{journal})
                        and {path.name for path in proof.backup.iterdir()}==backup_names
                        and _control_members(proof.state,proof.binding[1][1]))
            if not active() or not all(proof.check(proof.plan,day,proof.plan.kinds[0],rows=rows)
                                      is not None for day,rows in proof.day_rows):
                raise PlanRejected("pinned protection review changed")
            yield active
    except (PlanRejected,OSError,ValueError,TypeError):
        raise PlanRejected("native protection proof unavailable") from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise PlanRejected("native protection proof unavailable") from None


def execute_protected_windows_aggregate(planner,receipt,days,kinds,*,proof,expected_sid,
                                       owner,quiescent,approved):
    """Internal one-use, native writer + read-only proof chain."""
    from .manual_history_atomic import execute_atomic_aggregate_selection
    from .windows_manual_history_lease import windows_desktop_aggregate_lease
    if (type(proof) is not _HistoryProtection or not callable(owner) or not callable(quiescent)
            or receipt!=proof.plan.receipt or tuple(days)!=proof.plan.days or tuple(kinds)!=proof.plan.kinds
            or approved is not True or owner()!=proof.owner_identity or quiescent() is not True):
        raise PlanRejected("selected-date protection approval changed")

    @contextmanager
    def guard(root,identity,*,file_name):
        if (root!=proof.live or file_name!=proof.file_name or identity!=proof.owner_identity):
            raise PlanRejected("reviewed history writer does not match proof")
        def allowed():
            return owner()==identity and quiescent() is True
        with windows_desktop_aggregate_lease(proof.state,root,expected_sid,file_names=(file_name,),
                authorized=allowed,quiescent=quiescent) as native:
            def both():
                return allowed() is True and native.active() is True
            with pin_reviewed_windows_history_proof(proof,expected_sid,allowed=both) as evidence:
                class Combined:
                    def active(self):
                        return both() is True and evidence() is True
                    def connect(self,*args,**kwargs):
                        if not self.active():
                            raise PlanRejected("native protection chain changed")
                        return native.connect(*args,**kwargs)
                yield Combined()

    return execute_atomic_aggregate_selection(planner,receipt,days,kinds,owner=owner,
        quiescent=quiescent,approved=approved,guard=guard,protection=proof.check)

@contextmanager
def _pin_multishard_windows_proof(proof,expected_sid,*,allowed):
    from .manual_history_multishard_protection import MultiHistoryProtection
    if (sys.platform!="win32" or type(proof) is not MultiHistoryProtection
            or type(expected_sid) is not str or current_sid()!=expected_sid or allowed() is not True):
        raise PlanRejected("native aggregate shard proof unavailable")
    folders,files=_proof_paths(proof)
    try:
        with _pin_existing_proof(folders,files,allowed=allowed,sid=expected_sid) as pinned:
            expected_names=set(proof.binding[1][0])
            backup_names={path.name for path in files if path.parent==proof.backup}
            journals={name+"-journal" for name in proof.file_names}
            def active():
                if not pinned():
                    return False
                live={path.name for path in proof.live.iterdir()}
                return (expected_names<=live<=expected_names|journals
                        and {path.name for path in proof.backup.iterdir()}==backup_names
                        and _control_members(proof.state,proof.binding[1][1]))
            if not active() or not all(proof.check(proof.plan,day,kind,rows=rows) is not None
                                      for day,kind,rows in proof.day_rows):
                raise PlanRejected("pinned aggregate shard proof changed")
            yield active
    except (PlanRejected,OSError,ValueError,TypeError):
        raise PlanRejected("native aggregate shard proof unavailable") from None
    except Exception as exc:
        if type(getattr(exc,"winerror",None)) is not int:
            raise
        raise PlanRejected("native aggregate shard proof unavailable") from None


def execute_protected_windows_shards(planner,receipt,days,kinds,*,proof,expected_sid,
                                     owner,quiescent,approved):
    from time import monotonic
    from .manual_history_atomic import execute_atomic_aggregate_shards
    from .manual_history_multishard_protection import MultiHistoryProtection
    from .windows_manual_history_lease import windows_desktop_aggregate_lease
    if (type(proof) is not MultiHistoryProtection or not callable(owner) or not callable(quiescent)
            or receipt!=proof.plan.receipt or days!=proof.plan.days or kinds!=proof.plan.kinds
            or approved is not True or owner()!=proof.owner_identity or quiescent() is not True):
        raise PlanRejected("selected shard protection approval changed")

    deadline=monotonic()+25
    @contextmanager
    def guard(root,identity,*,file_names):
        if (root!=proof.live or file_names!=proof.file_names or identity!=proof.owner_identity):
            raise PlanRejected("reviewed aggregate writers do not match proof")
        def allowed():
            return (monotonic()<deadline and owner()==identity and quiescent() is True
                    and current_sid()==expected_sid)
        with windows_desktop_aggregate_lease(proof.state,root,expected_sid,file_names=file_names,
                authorized=allowed,quiescent=quiescent) as native:
            def both():
                return allowed() is True and native.active() is True
            with _pin_multishard_windows_proof(proof,expected_sid,allowed=both) as evidence:
                class Combined:
                    def active(self):
                        return both() is True and evidence() is True
                    def connect(self,*args,**kwargs):
                        if not self.active():
                            raise PlanRejected("native aggregate shard protection changed")
                        return native.connect(*args,**kwargs)
                yield Combined()

    return execute_atomic_aggregate_shards(planner,receipt,days,kinds,owner=owner,
        quiescent=quiescent,approved=approved,guard=guard,protection=proof.check)


def _raw_backup_binding(state, backup, intent, allowed):
    """Read and bind a complete selected raw-inclusive saved point, no writer."""
    import json
    from hashlib import sha256
    from .manual_history_raw_candidate import RawIntent, encode_raw_phase
    from .manual_history_protection import _backup_binding
    from .manual_history_evidence import _MANIFEST_MAX, _unique

    if type(intent) is not RawIntent or allowed() is not True:
        raise PlanRejected("raw backup approval unavailable")
    encode_raw_phase(intent, "prepared")
    state, sid = _canonical_root(Path(state))
    live, lid = _canonical_root(state / "data")
    backup, bid = _canonical_root(Path(backup))
    if (lid != intent.root_id or bid != intent.backup_id
            or backup.parent != _canonical_root(state / "backup")[0]
            or len({sid, lid, bid}) != 3):
        raise PlanRejected("raw backup root changed")
    days = tuple(t.day for t in intent.targets)
    raw_names = tuple(f"radio_{day}.db" for day in days)
    required = {"core.db", *raw_names,
                *(f"radio_{tag}_{day[:6]}.db" for day in days for tag in ("5m", "1h"))}
    binding = _backup_binding(backup, raw_names[0], allowed)
    names = {name for name, _ in binding[0][1]}
    if (binding[1] != intent.backup_digest or not required <= names
            or {p.name for p in backup.iterdir()} != names | {"manifest.json"}):
        raise PlanRejected("raw backup members changed")
    with (backup / "manifest.json").open("rb") as stream:
        marker = stream.read(_MANIFEST_MAX + 1)
    from .manual_history_raw_review import raw_backup_owner_matches
    manifest=json.loads(marker,object_pairs_hook=_unique)
    if (len(marker) > _MANIFEST_MAX or sha256(marker).hexdigest() != binding[1]
            or not raw_backup_owner_matches(state,manifest)
            or manifest.get("include_raw") is not True
            or allowed() is not True):
        raise PlanRejected("raw-inclusive backup changed")
    files = (backup / "manifest.json", *(backup / n for n in sorted(names)))
    return (state, backup.parent, backup), files, binding


@contextmanager
def pin_reviewed_windows_raw_backup(state, backup, intent, expected_sid, *, allowed):
    """Keep every verified saved-point member read-only-pinned throughout raw candidate.

    This is not a production writer and grants no phase authority. The caller
    still needs a live native raw writer lease, separately held operator
    dependency evidence and the exact protected phase chain.
    """
    if (sys.platform != "win32" or type(expected_sid) is not str
            or current_sid() != expected_sid or not callable(allowed)
            or allowed() is not True):
        raise PlanRejected("native raw saved-point hold unavailable")
    body_entered=False
    try:
        folders, files, exact = _raw_backup_binding(state, backup, intent, allowed)
        with _pin_existing_proof(folders,files,allowed=allowed,sid=expected_sid,phase_parent=folders[0]) as pinned:
            if (_raw_backup_binding(state,backup,intent,pinned) != (folders,files,exact)):
                raise PlanRejected("raw backup changed before native hold")
            names={p.name for p in files}

            def active():
                if not pinned() or current_sid()!=expected_sid:
                    return False
                try:
                    return ({p.name for p in folders[-1].iterdir()} == names
                            and _canonical_root(folders[-1])[1] == intent.backup_id)
                except (OSError,ValueError,TypeError):
                    return False
            if not active():
                raise PlanRejected("raw saved-point hold changed")
            body_entered=True
            yield active
    except PlanRejected:
        # A verified saved-point lease does not own the caller's subsequent
        # fail-closed operation. Keep its bounded PlanRejected category, rather
        # than incorrectly blaming backup admission after a terminal rejection.
        if body_entered:
            raise
        raise PlanRejected("native raw saved-point hold unavailable") from None
    except (OSError,ValueError,TypeError,RecursionError) as exc:
        if body_entered:
            code=getattr(exc,"winerror",None)
            detail=f" (Win32 {code})" if type(code) is int and 0<=code<=0xffffffff else ""
            raise PlanRejected("native raw held operation unavailable"+detail) from None
        raise PlanRejected("native raw saved-point hold unavailable") from None
    except Exception as exc:
        code=getattr(exc,"winerror",None)
        if type(code) is not int:
            raise
        if body_entered and 0<=code<=0xffffffff:
            raise PlanRejected(f"native raw held operation unavailable (Win32 {code})") from None
        raise PlanRejected("native raw saved-point hold unavailable") from None
