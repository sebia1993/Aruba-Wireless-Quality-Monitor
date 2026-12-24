"""Private one-use, native-held joint modern and retired legacy RF candidate."""
from threading import Lock
from time import monotonic
import sqlite3
import sys

from .manual_history_mixed_protection import MixedHistoryProtection,inspect_mixed_history_protection
from .manual_history_modern_evidence import _FILE
from .manual_history_protection import _dependency_path
from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected

class MixedHistoryApproval:
    def __init__(self,proof,*,owner,days,approved,clock=monotonic):
        if (type(proof) is not MixedHistoryProtection or approved is not True
                or owner!=proof.bound.owner_identity or days!=proof.bound.selection.days
                or not proof.current()):
            raise PlanRejected("mixed history exact approval unavailable")
        self._proof=proof;self._clock=clock;self._expires=clock()+120;self._lock=Lock()

    def consume(self,proof,*,owner,days):
        with self._lock:
            held,self._proof=self._proof,None
            if (held is not proof or owner!=proof.bound.owner_identity
                    or days!=proof.bound.selection.days or self._clock()>=self._expires
                    or not proof.current()):
                raise PlanRejected("mixed history approval stale or consumed")

def _execute(proof,approval,*,owner,days,lease,pin):
    from .manual_history_mixed_atomic import delete_mixed_modern_legacy
    if type(proof) is not MixedHistoryProtection or type(approval) is not MixedHistoryApproval:
        raise PlanRejected("mixed history approval required")
    approval.consume(proof,owner=owner,days=days)
    bound=proof.bound; outcome="not_started"
    names=(_FILE,*(name for name,_ in proof.legacy_stamps))
    try:
        with lease() as native,pin() as held:
            expected=set(proof.inventory)
            backup_names={"manifest.json",*(name for name,_ in bound.manifest[0][1])}
            control=bound.state/"control"
            control_names={"control-ledger.db"} if "control/control-ledger.db" in dict(proof.dependencies) else set()
            absent=tuple(_dependency_path(bound.state,bound.live,name) for name,stamp in proof.dependencies if stamp is None)
            def active(*,journal=False):
                observed={p.name for p in bound.live.iterdir()}
                permitted=expected|({name+"-journal" for name in names} if journal else set())
                return (owner==proof.owner()==bound.owner_identity and proof.quiescent() is True
                        and native.active() is True and held() is True and expected<=observed<=permitted
                        and {p.name for p in bound.backup.iterdir()}==backup_names
                        and (set(p.name for p in control.iterdir()) if control.is_dir() else set())==control_names
                        and all(_closed_file(path) is None for path in absent))
            if not active() or not proof.current():raise PlanRejected("pinned mixed review changed")
            for name in names:
                with native.connect(name) as db:
                    mode=db.execute("PRAGMA journal_mode").fetchone()
                    if mode==("wal",):
                        if db.execute("PRAGMA journal_mode=DELETE").fetchone()!=("delete",):
                            raise PlanRejected("mixed rollback journal unavailable")
                    elif mode!=("delete",):raise PlanRejected("mixed rollback journal unavailable")
                if not active():raise PlanRejected("mixed journal closeout changed")
            fresh=inspect_mixed_history_protection(bound.state,bound.backup,days,owner=proof.owner,
                      quiescent=proof.quiescent,wall_clock=proof.wall_clock)
            if (fresh.bound.roots!=bound.roots or fresh.bound.manifest!=bound.manifest
                    or fresh.bound.selection.counts!=bound.selection.counts
                    or fresh.bound.selection.live_stamp[:2]!=bound.selection.live_stamp[:2]
                    or fresh.legacy_rows!=proof.legacy_rows or fresh.inventory!=proof.inventory
                    or tuple((name,stamp[:2]) for name,stamp in fresh.legacy_stamps)!=
                       tuple((name,stamp[:2]) for name,stamp in proof.legacy_stamps)
                    or tuple((name,stamp) for name,stamp in fresh.dependencies if name not in names)!=
                       tuple((name,stamp) for name,stamp in proof.dependencies if name not in names)
                    or not active()):raise PlanRejected("mixed reviewed row scope changed")
            with native.connect(_FILE) as db:
                outcome=delete_mixed_modern_legacy(db,bound.live,fresh.bound.selection,
                        legacy_stamps=fresh.legacy_stamps,legacy_rows=fresh.legacy_rows,
                        active=lambda:active(journal=True),protect=lambda:active(journal=True))
            if outcome=="completed" and (not active() or any(_closed_file(bound.live/name) is None for name in names)):
                return "unconfirmed"
        return outcome
    except (OSError,ValueError,RuntimeError,sqlite3.Error):
        return "unconfirmed" if outcome in ("completed","unconfirmed") else "blocked"

def execute_windows_mixed_history(proof,approval,*,owner,days,expected_sid):
    from .windows_security import current_sid
    from .windows_manual_history_lease import windows_desktop_mixed_rf_lease
    from .windows_manual_history_proof import _pin_existing_proof
    if sys.platform!="win32" or type(proof) is not MixedHistoryProtection or current_sid()!=expected_sid:
        raise PlanRejected("native mixed history unavailable")
    bound=proof.bound
    legacy=tuple(name for name,_ in proof.legacy_stamps)
    writers={_FILE,*legacy}
    folders=(bound.state,bound.live,bound.backup.parent,bound.backup)
    if (bound.state/"control").exists():folders+=(bound.state/"control",)
    files=tuple(_dependency_path(bound.state,bound.live,name) for name,stamp in proof.dependencies
                    if name not in writers and stamp is not None)
    files+=(bound.backup/"manifest.json",*(bound.backup/name for name,_ in bound.manifest[0][1]))
    def allowed():
        return owner==proof.owner()==bound.owner_identity and proof.quiescent() is True and current_sid()==expected_sid
    return _execute(proof,approval,owner=owner,days=days,
        lease=lambda:windows_desktop_mixed_rf_lease(bound.state,bound.live,expected_sid,
            legacy_names=legacy,authorized=allowed,quiescent=proof.quiescent),
        pin=lambda:_pin_existing_proof(folders,files,allowed=allowed,sid=expected_sid))
