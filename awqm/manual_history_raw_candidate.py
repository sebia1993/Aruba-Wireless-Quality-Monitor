"""Candidate-only raw retirement primitives. No native or HTTP writer entry.

The protected native phase store and a common startup fence must be integrated
before passing real roots. These routines are exercised on disposable SQLite
profiles only; neither a browser receipt nor this codec grants authority.
"""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3

from .manual_history_evidence import _closed_file,_unique
from .manual_history_plan import PlanRejected,_canonical_root,_date
from .manual_history_raw_review import _raw_row,_raw_rows,_raw_schema,_storage_mode
from .storage import day_start

# Candidate-only qualification: actual authenticated HTTP + native raw
# transaction succeeded on hosted Windows #791 and #793 (243ace9, 145febe).
# Final gate-enabled suite must pass in full before this candidate is merged.
RAW_NATIVE_ROUTE_QUALIFIED=True
_PHASES=("prepared","delete_mode_verified","committed","rolled_back","modes_restored")
_LIMIT=16384
_MAX_TOTAL=500000
_RAW=("radio_id","observed_at","payload")


@dataclass(frozen=True,slots=True)
class RawTarget:
    day: str
    identity: tuple
    manifest: tuple
    rows_hash: str


@dataclass(frozen=True,slots=True)
class RawIntent:
    operation: str
    owner_tag: str
    root_id: tuple
    core_id: tuple
    targets: tuple
    original_modes: tuple
    backup_id: tuple
    backup_digest: str


def _hex(value,length):
    return type(value) is str and re.fullmatch(f"[a-f0-9]{{{length}}}",value) is not None


def _identity(value):
    if (type(value) not in (list,tuple) or len(value)!=2 or any(type(x) is not int for x in value)
            or value[0]<0 or value[1]<=0 or any(x>=2**64 for x in value)):
        raise PlanRejected("raw phase identity unverified")
    return tuple(value)


def encode_raw_phase(intent,phase):
    if (type(intent) is not RawIntent or not _hex(intent.operation,32) or not _hex(intent.owner_tag,64)
            or not _hex(intent.backup_digest,64) or phase not in _PHASES or type(intent.targets) is not tuple or not 1<=len(intent.targets)<=9):
        raise PlanRejected("unverified raw phase")
    root,core,saved=_identity(intent.root_id),_identity(intent.core_id),_identity(intent.backup_id)
    seen={root,core,saved}
    if len(seen)!=3 or root[0]!=core[0]:
        raise PlanRejected("raw writer crosses selected volume")
    target_values=[]
    for t in intent.targets:
        if type(t) is not RawTarget:
            raise PlanRejected("invalid raw target")
        _date(t.day)
        identity=_identity(t.identity)
        m=t.manifest
        if (identity in seen or identity[0]!=root[0] or not _hex(t.rows_hash,64)
                or type(m) is not tuple or len(m)!=4 or any(type(x) is not int for x in m)
                or not 0<=m[0]==m[1] or not 0<m[2]<=250000 or m[3]!=0):
            raise PlanRejected("raw before state is not exact")
        seen.add(identity)
        target_values.append([t.day,identity,m,t.rows_hash])
    days=tuple(t.day for t in intent.targets)
    if (days!=tuple(sorted(set(days))) or sum(t.manifest[2] for t in intent.targets)>_MAX_TOTAL
            or type(intent.original_modes) is not tuple or len(intent.original_modes)!=len(days)+1
            or any(x not in ("wal","rollback") for x in intent.original_modes)):
        raise PlanRejected("unverified raw phase membership")
    data=dict(format=1,phase=phase,operation=intent.operation,owner=intent.owner_tag,
              root=root,core=core,targets=target_values,original_modes=intent.original_modes,
              backup_id=saved,backup_digest=intent.backup_digest)
    return (json.dumps(data,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")


def decode_raw_phase(data):
    try:
        if type(data) is not bytes or not 0<len(data)<=_LIMIT:
            raise ValueError()
        obj=json.loads(data.decode("ascii"),object_pairs_hook=_unique)
        intent=RawIntent(obj["operation"],obj["owner"],tuple(obj["root"]),tuple(obj["core"]),
                         tuple(RawTarget(day,tuple(identity),tuple(state),digest)
                               for day,identity,state,digest in obj["targets"]),tuple(obj["original_modes"]),
                         tuple(obj["backup_id"]),obj["backup_digest"])
        if encode_raw_phase(intent,obj["phase"])!=data:
            raise ValueError()
        return intent,obj["phase"]
    except (ValueError,KeyError,TypeError,RecursionError):
        raise PlanRejected("invalid protected raw phase") from None


def _member_paths(root,intent):
    canonical,identity=_canonical_root(Path(root))
    if identity!=intent.root_id:
        raise PlanRejected("selected raw root changed")
    members=(canonical/"core.db",*(canonical/f"radio_{t.day}.db" for t in intent.targets))
    for path,expected in zip(members,(intent.core_id,*(t.identity for t in intent.targets)),strict=True):
        stamp=_closed_file(path)
        if stamp is None or stamp[:2]!=expected:
            raise PlanRejected("selected raw writer identity changed")
    return members


def _hash_rows(rows,target,allowed):
    digest=sha256()
    start=day_start(target.day)
    n=0
    for row in rows:
        n+=1
        if n>target.manifest[2] or allowed() is not True:
            raise PlanRejected("selected raw observation changed")
        _raw_row(row[:3],start,start+86400)
        digest.update((json.dumps(row,ensure_ascii=True,separators=(",",":"))+"\n").encode("ascii"))
    return n,digest.hexdigest()


def _read_write(path):
    return sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=0)


def _native_modes_only(root,intent,*,phase,held):
    """Internal candidate conversion; caller must maintain protected marker/lease.

    No caller capable of supplying that native proof is exposed. Recovery
    must classify the transaction before authorizing an original-mode restore.
    """
    if phase not in ("prepared","committed","rolled_back") or held(intent,phase) is not True:
        raise PlanRejected("raw phase or owner fence absent")
    members=_member_paths(root,intent)
    desired=("rollback",)*len(members) if phase=="prepared" else intent.original_modes
    permitted=tuple((orig,"rollback") for orig in intent.original_modes)
    for path,mode,options in zip(members,desired,permitted,strict=True):
        if held(intent,phase) is not True:
            raise PlanRejected("raw phase owner changed")
        have=_storage_mode(path)
        if have not in options:
            raise PlanRejected("raw original mode changed")
        if have==mode:
            continue
        with closing(_read_write(path)) as db:
            if have=="wal":
                outcome=db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if outcome!=(0,0,0) or held(intent,phase) is not True:
                    raise PlanRejected("raw SQLite checkpoint incomplete")
            wanted="delete" if mode=="rollback" else "wal"
            if db.execute(f"PRAGMA journal_mode={wanted}").fetchone()!=(wanted,):
                raise PlanRejected("raw SQLite journal conversion unconfirmed")
        _member_paths(root,intent)
        if _storage_mode(path)!=mode or held(intent,phase) is not True:
            raise PlanRejected("raw journal conversion not proved")


def _opened_shards(db,members,intent,allowed):
    if db.execute("PRAGMA database_list").fetchall()!=[(0,"main",str(members[0]))]:
        raise PlanRejected("raw core writer is not exact")
    names={target.day:f"raw{i}" for i,target in enumerate(intent.targets,1)}
    for alias,path in zip(names.values(),members[1:],strict=True):
        db.execute(f"ATTACH DATABASE ? AS {alias}",(path.as_uri()+"?mode=rw",))
    record=db.execute("PRAGMA database_list").fetchall()
    if (len(record)!=len(members) or {alias:Path(p).resolve(strict=True) for _,alias,p in record}
            !=dict(zip(("main",*names.values()),members,strict=True))):
        raise PlanRejected("raw attached path changed")
    db.execute("PRAGMA trusted_schema=OFF")
    for alias in ("main",*names.values()):
        if allowed() is not True or db.execute(f"PRAGMA {alias}.journal_mode").fetchone()!=("delete",):
            raise PlanRejected("raw writers require durable rollback mode")
        db.execute(f"PRAGMA {alias}.synchronous=FULL")
        if db.execute(f"PRAGMA {alias}.synchronous").fetchone()!=(2,):
            raise PlanRejected("raw writer durability unverified")
    return names


def _classify(db,intent,names,allowed):
    flags=[]
    for t in intent.targets:
        manifest=db.execute("SELECT revision,completed_revision,raw_count,retired FROM main.aggregate_manifest WHERE day=?",
                            (t.day,)).fetchone()
        count,digest=_hash_rows(_raw_rows(db,names[t.day]),t,allowed)
        if (manifest,count,digest)==(t.manifest,t.manifest[2],t.rows_hash):
            flags.append("rolled_back")
        elif manifest==(*t.manifest[:3],1) and count==0:
            flags.append("committed")
        else:
            raise PlanRejected("raw SQLite retirement state unknown")
    if len(set(flags))!=1:
        raise PlanRejected("partially retired raw transaction")
    return flags[0]


def execute_raw_delete_candidate(root,intent,*,held,trace=None):
    """One SQLite commit; interrupted/unknown results never open startup."""
    phase="delete_mode_verified"
    if not callable(held) or held(intent,phase) is not True:
        raise PlanRejected("final raw approval fence absent")
    members=_member_paths(root,intent)
    def active():
        return held(intent,phase) is True
    with closing(_read_write(members[0])) as db:
        if trace is not None:
            db.set_trace_callback(trace)
        names=_opened_shards(db,members,intent,active)
        db.set_progress_handler(lambda:not active(),1000)
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM main.pending LIMIT 1").fetchone() or _classify(db,intent,names,active)!="rolled_back":
                raise PlanRejected("raw before state changed")
            receipt_shards={name for name in names.values() if _raw_schema(db,name)}
            def authorizer(op,table,column,schema,trigger):
                ok=(trigger is None and ((schema in names.values() and table=="radio_raw"
                    and (op==sqlite3.SQLITE_DELETE or op==sqlite3.SQLITE_READ and column=="observed_at"))
                    or (schema in receipt_shards and table=="radio_client_basis_v1" and op==sqlite3.SQLITE_DELETE)
                    or (schema=="main" and table=="aggregate_manifest"
                    and (op==sqlite3.SQLITE_UPDATE and column=="retired" or op==sqlite3.SQLITE_READ
                         and column in ("day","retired","revision","completed_revision","raw_count")))))
                return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY
            db.set_authorizer(authorizer)
            try:
                for t in intent.targets:
                    if not active():
                        raise PlanRejected("raw deletion revoked")
                    start=day_start(t.day)
                    removed=db.execute(f"DELETE FROM {names[t.day]}.radio_raw WHERE observed_at>=? AND observed_at<?",
                                       (start,start+86400)).rowcount
                    # _classify verified every receipt belongs to a selected
                    # observation in this exact full-day partition.
                    if names[t.day] in receipt_shards:
                        db.execute(f"DELETE FROM {names[t.day]}.radio_client_basis_v1")
                    stamped=db.execute("UPDATE main.aggregate_manifest SET retired=1 WHERE day=? AND "
                        "revision=? AND completed_revision=? AND raw_count=? AND retired=?",(t.day,*t.manifest)).rowcount
                    if removed!=t.manifest[2] or stamped!=1:
                        raise PlanRejected("raw retirement count changed")
            finally:
                db.set_authorizer(None)
            if _classify(db,intent,names,active)!="committed" or not active():
                raise PlanRejected("raw before commit proof changed")
            db.commit()
        finally:
            db.set_progress_handler(None,0)
            if db.in_transaction:
                db.rollback()
    if not active():
        raise PlanRejected("raw commit unconfirmed; startup stays fenced")
    return "committed"


def inspect_raw_terminal_candidate(root,intent,*,held):
    """Read exact all-before or all-after SQLite state; never guess or retry."""
    phase="delete_mode_verified"
    if held(intent,phase) is not True:
        raise PlanRejected("raw recovery fence absent")
    members=_member_paths(root,intent)
    with closing(_read_write(members[0])) as db:
        names=_opened_shards(db,members,intent,lambda:held(intent,phase) is True)
        db.execute("BEGIN")
        try:
            observed=_classify(db,intent,names,lambda:held(intent,phase) is True)
        finally:
            db.rollback()
    if held(intent,phase) is not True:
        raise PlanRejected("raw recovery owner changed")
    return observed


_FENCE=".awqm-raw-retirement-qualification"
_CLOSEOUT=".awqm-raw-retirement-closeout"
_CHAIN={"prepared":("delete_mode_verified","rolled_back"),
        "delete_mode_verified":("committed","rolled_back"),
        "committed":("modes_restored",),"rolled_back":("modes_restored",)}


def require_raw_candidate_startup_clear(root):
    # A separate protected closeout fence must retain the startup block
    # while a terminal phase directory is archived and re-attested.
    for marker in (_FENCE,_CLOSEOUT):
        try:
            (Path(root)/marker).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            pass
        raise PlanRejected("raw retirement phase is not cleared")


class DisposableRawPhaseStore:
    """Create-new/fsync phase records on a private synthetic POSIX root."""
    def __init__(self,root):
        if os.name!="posix" or not hasattr(os,"O_NOFOLLOW"):
            raise PlanRejected("no native phase store is qualified")
        self.root,self.identity=_canonical_root(Path(root))
        self.folder=self.root/_FENCE

    def _flushdir(self,path):
        fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _write(self,intent,phase):
        index=len(tuple(self.folder.iterdir()))
        target=self.folder/f"{index:02d}.json"
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as file:
            file.write(encode_raw_phase(intent,phase))
            file.flush()
            os.fsync(file.fileno())
        self._flushdir(self.folder)

    def begin(self,intent):
        if _canonical_root(self.root)!=(self.root,self.identity):
            raise PlanRejected("disposable phase root changed")
        require_raw_candidate_startup_clear(self.root)
        self.folder.mkdir(mode=0o700)
        self._flushdir(self.root)
        self._write(intent,"prepared")

    def _read_states(self):
        paths=sorted(self.folder.iterdir())
        if not 1<=len(paths)<=4 or [x.name for x in paths]!=[f"{i:02d}.json" for i in range(len(paths))]:
            raise PlanRejected("protected raw phase incomplete")
        intent=previous=terminal=None
        for path in paths:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd,"rb") as file:
                current,phase=decode_raw_phase(file.read(_LIMIT+1))
            if previous is None:
                if phase!="prepared":
                    raise PlanRejected("raw first phase is missing")
                intent=current
            elif current!=intent or phase not in _CHAIN.get(previous,()):
                raise PlanRejected("invalid protected raw phase chain")
            previous=phase
            if phase in ("committed","rolled_back"):
                terminal=phase
        return intent,previous,terminal

    def read(self):
        intent,phase,_=self._read_states()
        return intent,phase

    def terminal_outcome(self,intent):
        known,phase,terminal=self._read_states()
        if known!=intent or phase!="modes_restored" or terminal not in ("committed","rolled_back"):
            raise PlanRejected("raw terminal chain incomplete")
        return terminal

    def advance(self,intent,phase):
        known,before=self.read()
        if intent!=known or phase not in _CHAIN.get(before,()):
            raise PlanRejected("raw phase advance does not match receipt")
        self._write(intent,phase)

    def finish(self,intent):
        known,phase=self.read()
        if known!=intent or phase!="modes_restored":
            raise PlanRejected("raw candidate still fenced")
        archive=self.root/(".awqm-raw-retirement-receipt-"+intent.operation)
        if archive.exists() or archive.is_symlink():
            raise PlanRejected("raw terminal receipt already exists")
        self.folder.rename(archive)
        self._flushdir(self.root)


def _verify_saved_point(backup,intent,active):
    from .manual_history_protection import _backup_binding
    backup,bid=_canonical_root(Path(backup))
    names=tuple(f"radio_{t.day}.db" for t in intent.targets)
    exact=_backup_binding(backup,names[0],active)
    if (bid!=intent.backup_id or exact[1]!=intent.backup_digest
            or not set(names)<={name for name,_ in exact[0][1]}):
        raise PlanRejected("raw backup no longer matches the approval")


def make_raw_candidate_intent(planner,receipt,days,*,state,backup,owner,quiescent,approved,operation):
    """Spend the exact raw-only date approval before any mode is changed."""
    from .manual_history_plan import ManualHistoryPlanner
    from .manual_history_protection import _backup_binding
    from .manual_history_raw_review import review_raw_date_backup
    from .manual_history_evidence import _read
    from time import monotonic

    if type(planner) is not ManualHistoryPlanner or approved is not True or not _hex(operation,32):
        raise PlanRejected("final raw approval absent")
    plan,manifest,identity=planner._consume_for_execution(receipt,days,("raw",),owner=owner,
                                                        quiescent=quiescent,approved=approved)
    root,root_id=_canonical_root(Path(state)/"data")
    if root_id!=manifest[0] or root!=_canonical_root(planner._root)[0]:
        raise PlanRejected("approved raw scope changed")
    def allowed():
        return owner()==identity and quiescent() is True
    checked=review_raw_date_backup(state,backup,plan,owner=owner,quiescent=quiescent,
                                   wall_clock=planner._wall_clock)
    backup,bid=_canonical_root(Path(backup))
    proof=_backup_binding(backup,f"radio_{plan.days[0]}.db",allowed)
    core=root/"core.db"
    core_identity=_closed_file(core)
    deadline=monotonic()+15
    targets=[]
    with _read(core,deadline,allowed) as c:
        for day,rows in checked.rows_by_day:
            path=root/f"radio_{day}.db"
            stamp=_closed_file(path)
            row=c.execute("SELECT revision,completed_revision,raw_count,retired FROM aggregate_manifest WHERE day=?",
                          (day,)).fetchone()
            if stamp is None or stamp!=dict(manifest[1]).get(path.name) or row is None or row[2]!=rows:
                raise PlanRejected("raw before state changed")
            t=RawTarget(day,stamp[:2],row,"0"*64)
            with _read(path,deadline,allowed) as d:
                count,digest=_hash_rows(_raw_rows(d),t,allowed)
            if count!=rows or _closed_file(path)!=stamp:
                raise PlanRejected("raw before state changed")
            targets.append(RawTarget(day,stamp[:2],row,digest))
    if core_identity is None or _closed_file(core)!=core_identity or not allowed():
        raise PlanRejected("raw core changed")
    modes=tuple(_storage_mode(path) for path in (core,*(root/f"radio_{t.day}.db" for t in targets)))
    intent=RawIntent(operation,sha256(identity.encode()).hexdigest(),root_id,core_identity[:2],
                     tuple(targets),modes,bid,proof[1])
    encode_raw_phase(intent,"prepared")
    return intent


def _read_terminal_without_writing(root,intent,active):
    from contextlib import ExitStack
    from time import monotonic
    from .manual_history_evidence import _read

    paths=_member_paths(root,intent)
    deadline=monotonic()+5
    statuses=[]
    with ExitStack() as stack:
        core=stack.enter_context(_read(paths[0],deadline,active))
        if core.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise PlanRejected("raw recovery pending evidence")
        for path,t in zip(paths[1:],intent.targets,strict=True):
            db=stack.enter_context(_read(path,deadline,active))
            n,digest=_hash_rows(_raw_rows(db),t,active)
            row=core.execute("SELECT revision,completed_revision,raw_count,retired FROM aggregate_manifest WHERE day=?",
                             (t.day,)).fetchone()
            if (row,n,digest)==(t.manifest,t.manifest[2],t.rows_hash):
                statuses.append("rolled_back")
            elif row==(*t.manifest[:3],1) and n==0:
                statuses.append("committed")
            else:
                raise PlanRejected("raw recovery result unknown")
    if len(set(statuses))!=1 or not active():
        raise PlanRejected("raw recovery result incomplete")
    return statuses[0]


def _verify_restored_terminal(root,backup,intent,expected,active):
    """Re-attest exact data, modes and saved point before candidate fence release."""
    if expected not in ("committed","rolled_back") or active() is not True:
        raise PlanRejected("raw terminal approval absent")
    before=_member_paths(root,intent)
    if tuple(_storage_mode(path) for path in before)!=intent.original_modes:
        raise PlanRejected("raw original modes not proved")
    _verify_saved_point(backup,intent,active)
    if _read_terminal_without_writing(root,intent,active)!=expected:
        raise PlanRejected("raw durable terminal outcome changed")
    after=_member_paths(root,intent)
    _verify_saved_point(backup,intent,active)
    if (before!=after or tuple(_storage_mode(path) for path in after)!=intent.original_modes
            or active() is not True):
        raise PlanRejected("raw terminal scope changed")


def _check_before_mode_or_delete(root,backup,intent,active,*,wall_clock):
    from .manual_history_plan import HistoryPreview
    from .manual_history_raw_review import review_raw_date_backup
    if _read_terminal_without_writing(root,intent,active)!="rolled_back":
        raise PlanRejected("raw before state changed")
    plan=HistoryPreview("private candidate",tuple(t.day for t in intent.targets),("raw",),
                        (("raw",sum(t.manifest[2] for t in intent.targets)),))
    review=review_raw_date_backup(Path(root).parent,backup,plan,
        owner=lambda:intent.owner_tag if active() else None,quiescent=active,wall_clock=wall_clock)
    if review.rows_by_day!=tuple((t.day,t.manifest[2]) for t in intent.targets):
        raise PlanRejected("raw backup protection changed")


def run_disposable_raw_candidate(root,backup,intent,phase_store,*,held,wall_clock,trace=None):
    """Synthetic candidate sequence; no executable/native production entry."""
    if (type(phase_store) is not DisposableRawPhaseStore or Path(root).parent!=phase_store.root
            or held(intent) is not True):
        raise PlanRejected("disposable raw hold unavailable")
    active=lambda:held(intent) is True
    _verify_saved_point(backup,intent,active)
    _check_before_mode_or_delete(root,backup,intent,active,wall_clock=wall_clock)
    phase_store.begin(intent)
    def permit(value,phase):
        return active() and phase_store.read()==(value,phase)
    _native_modes_only(root,intent,phase="prepared",held=permit)
    _check_before_mode_or_delete(root,backup,intent,active,wall_clock=wall_clock)
    phase_store.advance(intent,"delete_mode_verified")
    outcome=execute_raw_delete_candidate(root,intent,held=permit,trace=trace)
    _verify_saved_point(backup,intent,active)
    if inspect_raw_terminal_candidate(root,intent,held=permit)!=outcome:
        raise PlanRejected("raw terminal proof changed")
    phase_store.advance(intent,outcome)
    _native_modes_only(root,intent,phase=outcome,held=permit)
    _verify_saved_point(backup,intent,active)
    if (not active() or tuple(_storage_mode(path) for path in _member_paths(root,intent))!=intent.original_modes):
        raise PlanRejected("raw original modes not proved")
    phase_store.advance(intent,"modes_restored")
    expected=phase_store.terminal_outcome(intent)
    _verify_restored_terminal(root,backup,intent,expected,active)
    if phase_store.terminal_outcome(intent)!=expected or not active():
        raise PlanRejected("raw terminal approval changed")
    phase_store.finish(intent)
    return {"state":"completed","deleted_rows":sum(t.manifest[2] for t in intent.targets),
            "actual_reclaimed_bytes":None}


def recover_disposable_raw_candidate(root,backup,intent,phase_store,*,held):
    """Never reexecute DELETE on restart; restore modes only after known state."""
    if (type(phase_store) is not DisposableRawPhaseStore or Path(root).parent!=phase_store.root
            or held(intent) is not True):
        raise PlanRejected("separate raw recovery approval unavailable")
    active=lambda:held(intent) is True
    _verify_saved_point(backup,intent,active)
    known,phase=phase_store.read()
    if known!=intent:
        raise PlanRejected("raw recovery scope drift")
    def permit(value,required):
        return active() and phase_store.read()==(value,required)
    if phase=="prepared":
        # Without the durable all-DELETE proof only journal modes may have
        # changed. Verify all-before by immutable reads, no recovery writes.
        if _read_terminal_without_writing(root,intent,active)!="rolled_back":
            raise PlanRejected("raw data changed before commit admission")
        phase_store.advance(intent,"rolled_back")
        phase="rolled_back"
    if phase=="delete_mode_verified":
        # Any unresolved native journal or uncertain state keeps the fence.
        terminal=_read_terminal_without_writing(root,intent,active)
        phase_store.advance(intent,terminal)
        phase=terminal
    if phase in ("committed","rolled_back"):
        if _read_terminal_without_writing(root,intent,active)!=phase:
            raise PlanRejected("raw terminal evidence changed")
        _native_modes_only(root,intent,phase=phase,held=permit)
        _verify_saved_point(backup,intent,active)
        phase_store.advance(intent,"modes_restored")
    expected=phase_store.terminal_outcome(intent)
    _verify_restored_terminal(root,backup,intent,expected,active)
    if phase_store.terminal_outcome(intent)!=expected or not active():
        raise PlanRejected("raw recovery consent changed")
    phase_store.finish(intent)
