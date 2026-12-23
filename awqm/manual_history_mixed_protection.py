"""Private read-only modern + retired legacy RF proof (not a writer grant)."""
from dataclasses import dataclass,field
from time import time
import sqlite3
from .manual_history_modern_evidence import inspect_bound_modern_rf_selection
from .manual_history_modern_protection import _exclusive_legacy
from .manual_history_protection import _ledger_evidence,_dependency_path,_backup_binding
from .manual_history_evidence import _closed_file
from .manual_history_plan import PlanRejected

@dataclass(frozen=True,slots=True,repr=False)
class MixedHistoryProtection:
    bound:object=field(repr=False)
    dependencies:tuple=field(repr=False)
    inventory:tuple=field(repr=False)
    legacy_rows:tuple=field(repr=False)
    legacy_stamps:tuple=field(repr=False)
    owner:object=field(repr=False,compare=False)
    quiescent:object=field(repr=False,compare=False)
    wall_clock:object=field(repr=False,compare=False)

    def current(self):
        try:
            return self==inspect_mixed_history_protection(self.bound.state,self.bound.backup,
                self.bound.selection.days,owner=self.owner,quiescent=self.quiescent,wall_clock=self.wall_clock)
        except (OSError,ValueError,RuntimeError,TypeError,sqlite3.Error):
            return False

def inspect_mixed_history_protection(state,backup,days,*,owner,quiescent,wall_clock=time):
    bound=inspect_bound_modern_rf_selection(state,backup,days,owner=owner,
                      quiescent=quiescent,wall_clock=wall_clock)
    def allowed():
        return owner()==bound.owner_identity and quiescent() is True
    inventory,dependencies=_ledger_evidence(bound.state,bound.live,allowed,days=days,modern_target=bound)
    legacy,rows=_exclusive_legacy(bound,allowed,mixed=True)
    combined=tuple(sorted((*dependencies,*legacy)))
    participants={row.name for row in rows}
    if (not allowed()
            or _backup_binding(bound.backup,"hourly-rf-v2.db",allowed)!=bound.manifest
            or _ledger_evidence(bound.state,bound.live,allowed,days=days,modern_target=bound)!=(inventory,dependencies)
            or any(_closed_file(_dependency_path(bound.state,bound.live,name))!=stamp for name,stamp in combined)):
        raise PlanRejected("mixed protection changed")
    return MixedHistoryProtection(bound,combined,inventory,rows,
                     tuple((name,stamp) for name,stamp in legacy if name in participants),owner,quiescent,wall_clock)
