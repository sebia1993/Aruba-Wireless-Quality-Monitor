"""Native, single-owner modern-only deletion candidate, not connected to HTTP."""
from contextlib import contextmanager
from threading import Lock
from time import monotonic
import sqlite3
import sys

from .manual_history_modern_evidence import _FILE,inspect_bound_modern_rf_selection
from .manual_history_modern_protection import ModernHistoryProtection
from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected
from .manual_history_protection import _dependency_path

class ModernHistoryApproval:
    """One exact local review, consumed once. The caller binds actual UI consent."""
    def __init__(self,proof,*,owner,days,approved,clock=monotonic):
        if (type(proof) is not ModernHistoryProtection or approved is not True
                or owner!=proof.bound.owner_identity or type(days) is not tuple
                or days!=proof.bound.selection.days or not proof.current()):
            raise PlanRejected("exact modern-only selection approval required")
        self._proof=proof
        self._clock=clock
        self._expires=clock()+120
        self._lock=Lock()

    def consume(self,proof,*,owner,days):
        with self._lock:
            held,self._proof=self._proof,None
            if (held is not proof or self._clock()>=self._expires
                    or owner!=proof.bound.owner_identity or days!=proof.bound.selection.days
                    or not proof.current()):
                raise PlanRejected("modern-only consent stale or consumed")


def _native_proof_paths(proof):
    bound=proof.bound
    manifests=bound.manifest[0][1]
    names={name for name,_ in manifests}
    if _FILE not in names or "core.db" not in names or len(names)!=len(manifests):
        raise PlanRejected("modern bound backup members unavailable")
    folders=(bound.state,bound.live,bound.backup.parent,bound.backup)
    control=bound.state/"control"
    if control.exists():
        folders+= (control,)
    files=tuple(_dependency_path(bound.state,bound.live,name) for name,stamp in proof.dependencies
                if name!=_FILE and stamp is not None)
    files+=(bound.backup/"manifest.json",*(bound.backup/name for name in sorted(names)))
    if bound.live/_FILE in files:
        raise PlanRejected("modern writer aliases retained proof")
    return folders,files


def _execute(proof,approval,*,owner,days,lease,pin):
    """Internal test seam. Native production wrapper supplies only real held leases."""
    from .manual_history_modern_atomic import _delete_modern_selected
    if type(approval) is not ModernHistoryApproval or type(proof) is not ModernHistoryProtection:
        raise PlanRejected("modern history reviewed approval unavailable")
    approval.consume(proof,owner=owner,days=days)
    bound=proof.bound
    outcome="not_started"
    try:
        with lease() as native,pin() as held:
            expected=set(proof.inventory)
            expected_backup={"manifest.json",*(name for name,_ in bound.manifest[0][1])}
            control=bound.state/"control"
            control_expected={"control-ledger.db"} if "control/control-ledger.db" in dict(proof.dependencies) else set()
            absent=tuple(_dependency_path(bound.state,bound.live,name)
                         for name,stamp in proof.dependencies if stamp is None)
            def active(*,journal=False):
                allowed_names=expected|({_FILE+"-journal"} if journal else set())
                observed_names={p.name for p in bound.live.iterdir()}
                return (native.active() is True and held() is True
                    and owner==proof.owner()==bound.owner_identity and proof.quiescent() is True
                    and expected<=observed_names<=allowed_names
                    and {p.name for p in bound.backup.iterdir()}==expected_backup
                    and (set(p.name for p in control.iterdir()) if control.is_dir() else set())==control_expected
                    and all(_closed_file(path) is None for path in absent))
            if not active() or not proof.current():
                raise PlanRejected("pinned modern review changed")
            with native.connect() as db:
                # The normal producer is WAL, but no sidecars may exist before
                # this isolated gate. Switch to rollback journal without
                # touching rows, close the connection, and rederive evidence
                # from that exact same held file before giving it to the writer.
                if db.execute("PRAGMA journal_mode").fetchone()==("wal",):
                    if db.execute("PRAGMA journal_mode=DELETE").fetchone()!=("delete",):
                        raise PlanRejected("modern rollback journal unavailable")
                elif db.execute("PRAGMA journal_mode").fetchone()!=("delete",):
                    raise PlanRejected("modern journal mode unavailable")
            if not active():
                raise PlanRejected("modern writer changed during journal closeout")
            refreshed=inspect_bound_modern_rf_selection(bound.state,bound.backup,days,
                owner=proof.owner,quiescent=proof.quiescent,wall_clock=proof.wall_clock)
            if (refreshed.roots!=bound.roots or refreshed.manifest!=bound.manifest or
                    refreshed.owner_identity!=bound.owner_identity or refreshed.selection.counts!=bound.selection.counts or
                    refreshed.selection.live_stamp[:2]!=bound.selection.live_stamp[:2] or not active()):
                raise PlanRejected("modern reviewed rows changed after journal closeout")
            with native.connect() as db:
                outcome=_delete_modern_selected(db,bound.live,refreshed.selection,
                    active=lambda:active(journal=True),protect=lambda:active(journal=True))
            if outcome=="completed" and (not active() or _closed_file(bound.live/_FILE) is None):
                return "unconfirmed"
        return outcome
    except (OSError,ValueError,sqlite3.Error,RuntimeError):
        return "unconfirmed" if outcome in ("completed","unconfirmed") else "blocked"


def execute_windows_modern_history(proof,approval,*,owner,days,expected_sid):
    # Resolve the process identity on each native entry, never capture an
    # imported identity provider while an unrelated fixture substitutes it.
    from .windows_security import current_sid
    from .windows_manual_history_lease import windows_desktop_modern_rf_lease
    from .windows_manual_history_proof import _pin_existing_proof
    if (sys.platform!="win32" or type(proof) is not ModernHistoryProtection
            or type(expected_sid) is not str or current_sid()!=expected_sid):
        raise PlanRejected("native modern history unavailable")
    def allowed():
        return (proof.owner()==owner==proof.bound.owner_identity and proof.quiescent() is True
                and current_sid()==expected_sid)
    folders,files=_native_proof_paths(proof)
    return _execute(proof,approval,owner=owner,days=days,
        lease=lambda:windows_desktop_modern_rf_lease(proof.bound.state,proof.bound.live,expected_sid,
            authorized=allowed,quiescent=proof.quiescent),
        pin=lambda:_pin_existing_proof(folders,files,allowed=allowed,sid=expected_sid))
