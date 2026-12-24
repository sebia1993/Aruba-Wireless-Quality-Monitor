"""Read-only parallel history scope; never adds a deletion target."""
from pathlib import Path
import sqlite3
from time import monotonic
from .manual_history_evidence import _closed_file,_read
from .manual_history_plan import PlanRejected,_canonical_root
from .storage import day_start


def parallel_history_coverage(root,days,*,authorized):
    """Counts modern RF/association records separately from legacy file rows.
    A missing or busy database is not represented by an invented zero.
    """
    if not authorized() or not days or len(days)>366:
        raise PlanRejected("history coverage authorization unavailable")
    root,identity=_canonical_root(Path(root));deadline=monotonic()+3
    result={day:{"modern_hourly":None,"modern_five_minute":None,"association_segments":None}
            for day in days}
    states={}
    for name,fields in (
        ("hourly-rf-v2.db",(("modern_hourly","rf_hourly_v2","hour_start",None),
                          ("modern_five_minute","rf_5m_v2","bucket_start",None))),
        ("association.db",(("association_segments","association_segments","first_at","last_at"),))):
        path=root/name
        try:
            stamp=_closed_file(path)
            if stamp is None:
                states[name]="absent"
                continue
            staged={}
            with _read(path,deadline,authorized) as db:
                from .manual_history_protection import _tables
                tables=_tables(db)
                expected=({"rf_hourly_meta","rf_hourly_v2","rf_5m_v2","rf_seen_samples_v2","rf_frame_stats_v2"}
                          if name=="hourly-rf-v2.db" else {"association_segments"})
                if tables!=expected or (name=="hourly-rf-v2.db" and
                    db.execute("SELECT value FROM rf_hourly_meta WHERE key='schema_version'").fetchone()!=("2",)):
                    raise PlanRejected("unknown parallel history schema")
                for _,table,first,last in fields:
                    invalid=f"typeof({first})!='integer' OR {first}<0"
                    if last:
                        invalid+=f" OR typeof({last})!='integer' OR {last}<{first}"
                    if db.execute(f"SELECT 1 FROM {table} WHERE {invalid} LIMIT 1").fetchone():
                        raise PlanRejected("parallel history timestamp unavailable")
                for day in days:
                    start=day_start(day);end=start+86400
                    for key,table,first,last in fields:
                        if not authorized() or monotonic()>=deadline:
                            raise PlanRejected("parallel history review interrupted")
                        if last:
                            query=f"SELECT COUNT(*) FROM {table} WHERE {first}<? AND {last}>=?"
                        else:
                            query=f"SELECT COUNT(*) FROM {table} WHERE {first}<? AND {first}>=?"
                        staged[day,key]=db.execute(query,(end,start)).fetchone()[0]
            if _closed_file(path)!=stamp or not authorized() or _canonical_root(root)!=(root,identity):
                raise PlanRejected("parallel history changed")
            for (day,key),count in staged.items():
                result[day][key]=count
            states[name]="observed"
        except (OSError,ValueError,sqlite3.Error,TypeError,RuntimeError):
            states[name]="unavailable"
    if not authorized():
        raise PlanRejected("history coverage authorization changed")
    return {"days":[{"day":day,**result[day]} for day in days],
            "states":{"modern_rf":states["hourly-rf-v2.db"],"association":states["association.db"]},
            "deletion_scope":"legacy_radio_only"}
