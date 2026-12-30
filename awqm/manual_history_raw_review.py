"""Read-only proof for a separate raw-date approval; never a deletion adapter."""
from dataclasses import dataclass,field
from itertools import zip_longest
import json
from pathlib import Path
import sqlite3
from time import monotonic,time

from .manual_history_evidence import _MANIFEST_MAX,_closed_file,_read,_unique
from .manual_history_plan import HistoryPreview,PlanRejected,_canonical_root
from .manual_history_protection import _backup_binding,_ledger_evidence,_old
from .model import Radio
from .retention import _incident_evidence
from .storage import AGG_COLUMNS, RAW_CLIENT_SCHEMA, client_payload_hash, day_start


_MAX_ROWS=250000
_MAX_TOTAL=500000
_MAX_PAYLOAD=16384
_FIELDS=frozenset(Radio.__dataclass_fields__)-{"client_count_basis"}


@dataclass(frozen=True,slots=True)
class RawDateReview:
    rows_by_day: tuple
    atomic_wal_blocked: bool

    def public(self):
        return {"raw_rows_by_day":self.rows_by_day,"verified_backup":True,
                "actual_reclaimed_bytes":None,"execution_available":False,
                "execution_hold":"atomic_raw_retirement_unqualified",
                "wal_atomicity_blocked":self.atomic_wal_blocked}


def _storage_mode(path):
    before=_closed_file(path)
    if before is None:
        raise PlanRejected("raw retirement database unavailable")
    with path.open("rb") as stream:
        head=stream.read(100)
    if len(head)!=100 or head[:16]!=b"SQLite format 3\0" or _closed_file(path)!=before:
        raise PlanRejected("unverified SQLite journal format")
    if head[18:20]==b"\x02\x02":
        return "wal"
    if head[18:20]==b"\x01\x01":
        return "rollback"
    raise PlanRejected("unverified SQLite journal format")


def _raw_schema(db, schema="main"):
    objects=db.execute(f"SELECT type,name,tbl_name FROM {schema}.sqlite_schema ORDER BY type,name").fetchall()
    cols=db.execute(f"PRAGMA {schema}.table_xinfo(radio_raw)").fetchall()
    basis=("table","radio_client_basis_v1","radio_client_basis_v1")
    has_basis = basis in objects
    if has_basis:
        objects.remove(basis)
        sql=db.execute(f"SELECT sql FROM {schema}.sqlite_schema WHERE name='radio_client_basis_v1'").fetchone()
        if sql != (RAW_CLIENT_SCHEMA.replace("IF NOT EXISTS ",""),):
            raise PlanRejected("unknown raw client receipt schema")
    if (objects!=[("index","sqlite_autoindex_radio_raw_1","radio_raw"),("table","radio_raw","radio_raw")]
            or [item[1:] for item in cols]!=[
                 ("radio_id","TEXT",1,None,1,0),("observed_at","INTEGER",1,None,2,0),
                 ("payload","TEXT",1,None,0,0)]):
        raise PlanRejected("unknown raw observation schema")
    return has_basis


def _raw_rows(db, schema="main"):
    """Bind the optional count receipts to backup, approval and replay.
    Preserve the original 3-field digest format on legacy partitions.
    """
    if not _raw_schema(db,schema):
        yield from db.execute(f"SELECT radio_id,observed_at,payload FROM {schema}.radio_raw ORDER BY radio_id,observed_at")
        return
    db.create_function("awqm_payload_hash",1,client_payload_hash,deterministic=True)
    remaining=db.execute(f"SELECT count(*) FROM {schema}.radio_client_basis_v1").fetchone()[0]
    for rid,at,payload,direct in db.execute(f"""SELECT radio_id,observed_at,payload,direct
            FROM {schema}.radio_raw LEFT JOIN {schema}.radio_client_basis_v1
            ON payload_hash=awqm_payload_hash(payload) ORDER BY radio_id,observed_at"""):
        if direct is not None:
            if type(direct) is not int or direct not in (0,1):
                raise PlanRejected("invalid client receipt")
            remaining-=1
            yield rid,at,payload,direct
        else:
            yield rid,at,payload
    if remaining:
        raise PlanRejected("orphaned raw client receipt")


def _raw_row(row,start,end):
    rid,t,payload=row
    if (type(rid) is not str or not rid or len(rid)>256 or type(t) is not int or not start<=t<end
            or type(payload) is not str or len(payload)>_MAX_PAYLOAD):
        raise PlanRejected("unknown or foreign-day raw observation")
    def invalid_constant(_):
        raise ValueError("unverified raw number")
    item=json.loads(payload,object_pairs_hook=_unique,parse_constant=invalid_constant)
    if type(item) is not dict or item.keys()!=_FIELDS:
        raise PlanRejected("unknown raw observation payload")
    model=Radio(**item)
    if (model.radio_id!=rid or model.observed_at!=t or type(model.observed_at) is not int
            or model.source!="aos8-cli-unvalidated"
            or any(type(x) is not str or not x or len(x)>256 for x in (
                model.ap_id,model.ap_name,model.controller,model.band,model.epoch))
            or type(model.channel) is not int or type(model.complete) is not bool
            or any(x is not None and type(x) not in (int,float) for x in (
                model.utilization,model.interference,model.noise))
            or model.clients is not None and type(model.clients) is not int):
        raise PlanRejected("unknown raw observation provenance")


def _same_aggregate(live,saved,start,end,count,deadline,allowed):
    cols=",".join(AGG_COLUMNS)
    sql=(f"SELECT {cols} FROM radio_aggregate WHERE bucket>=? AND bucket<? "
         "ORDER BY bucket,radio_id,epoch,band,channel,source")
    with _read(live,deadline,allowed) as a,_read(saved,deadline,allowed) as b:
        from .manual_history_execution import _schema
        _schema(a)
        _schema(b)
        total=0
        for left,right in zip_longest(a.execute(sql,(start,end)),b.execute(sql,(start,end))):
            if (left is None or left!=right or type(left[6]) is not int or left[6]<=0
                    or allowed() is not True or monotonic()>=deadline):
                raise PlanRejected("retained aggregate changed")
            total+=left[6]
            if total>count:
                raise PlanRejected("retained aggregate count mismatch")
        if total!=count:
            raise PlanRejected("retained aggregate count mismatch")


def raw_backup_owner_matches(state, manifest):
    from .storage_locations import desktop_backup_binding
    return (type(manifest) is dict and manifest.get("desktop_binding")==desktop_backup_binding(state)
            and "service_binding" not in manifest)


def review_raw_date_backup(state,backup,plan,*,owner,quiescent,wall_clock=time):
    """Require exact original raw bytes plus completed, unchanged retained evidence."""
    if (type(plan) is not HistoryPreview or plan.kinds!=("raw",) or type(plan.days) is not tuple
            or not 1<=len(plan.days)<=9 or not all(callable(x) for x in (owner,quiescent,wall_clock))
            or any(not _old(day,wall_clock) for day in plan.days)):
        raise PlanRejected("raw dates require their own closed-date approval")
    identity=owner()
    deadline=monotonic()+15
    def active():
        return (type(identity) is str and bool(identity) and owner()==identity
                and quiescent() is True and monotonic()<deadline)
    if not active():
        raise PlanRejected("raw evidence owner unverified")

    try:
        state,sid=_canonical_root(Path(state))
        live,lid=_canonical_root(state/"data")
        backup,bid=_canonical_root(Path(backup))
        if backup.parent!=_canonical_root(state/"backup")[0] or len({sid,lid,bid})!=3:
            raise PlanRejected("raw evidence outside current Desktop layout")
        raw_names=tuple(f"radio_{day}.db" for day in plan.days)
        agg_names=tuple(sorted({f"radio_{tag}_{day[:6]}.db" for tag in ("5m","1h") for day in plan.days}))
        bundle=_backup_binding(backup,raw_names[0],active)
        if not {*raw_names,*agg_names,"core.db"}<=set(name for name,_ in bundle[0][1]):
            raise PlanRejected("verified backup omitted selected raw or retained aggregate")
        with (backup/"manifest.json").open("rb") as stream:
            marker=stream.read(_MANIFEST_MAX+1)
        from hashlib import sha256
        manifest=json.loads(marker,object_pairs_hook=_unique)
        if (len(marker)>_MANIFEST_MAX or sha256(marker).hexdigest()!=bundle[1]
                or not raw_backup_owner_matches(state,manifest)
                or manifest.get("include_raw") is not True):
            raise PlanRejected("selected backup is not raw-inclusive")
        ledger=_ledger_evidence(state,live,active,days=plan.days)
        files=tuple(live/name for name in (*raw_names,*agg_names,"core.db"))
        stamps=tuple(_closed_file(path) for path in files)
        if any(stamp is None for stamp in stamps):
            raise PlanRejected("reviewed raw or retained aggregate missing")
        blocked = any(_storage_mode(live/name)=="wal" for name in (*raw_names,"core.db"))
        rows=[]
        with _read(live/"core.db",deadline,active) as current,_read(backup/"core.db",deadline,active) as saved:
            if any(db.execute("SELECT 1 FROM pending LIMIT 1").fetchone() for db in (current,saved)):
                raise PlanRejected("raw observation writes remain pending")
            for day,raw_name in zip(plan.days,raw_names,strict=True):
                start=day_start(day);end=start+86400
                stmt="SELECT revision,completed_revision,raw_count,retired FROM aggregate_manifest WHERE day=?"
                live_state=current.execute(stmt,(day,)).fetchone()
                if (live_state is None or any(type(n) is not int for n in live_state)
                        or live_state!=saved.execute(stmt,(day,)).fetchone() or live_state[0]!=live_state[1]
                        or not 0<live_state[2]<=_MAX_ROWS or live_state[3]!=0):
                    raise PlanRejected("raw retirement prerequisites incomplete")
                for db in (current,saved):
                    if any(db.execute(f"SELECT 1 FROM {table} WHERE observed_at>=? AND observed_at<? LIMIT 1",
                                      (start,end)).fetchone() for table in ("latest","radio_client_provenance_v1")):
                        raise PlanRejected("active observation or provenance dependency")
                    if db.execute("SELECT 1 FROM rf_incidents WHERE first_at<? AND last_at>=? LIMIT 1",(end,start)).fetchone():
                        raise PlanRejected("raw observation bound to retained incident")
                if _incident_evidence(current,saved,start,end) is not None:
                    raise PlanRejected("raw observation evidence unavailable")
                count=0
                with _read(live/raw_name,deadline,active) as a,_read(backup/raw_name,deadline,active) as b:
                    for left,right in zip_longest(_raw_rows(a),_raw_rows(b)):
                        count+=1
                        if left is None or left!=right or count>live_state[2] or not active():
                            raise PlanRejected("verified raw observations differ")
                        _raw_row(left[:3],start,end)
                if count!=live_state[2]:
                    raise PlanRejected("reviewed raw count changed")
                for label in ("5m","1h"):
                    agg=f"radio_{label}_{day[:6]}.db"
                    _same_aggregate(live/agg,backup/agg,start,end,count,deadline,active)
                rows.append((day,count))
        if (sum(count for _,count in rows)>_MAX_TOTAL
                or plan.selected_rows_by_kind!=(("raw",sum(count for _,count in rows)),)
                or _backup_binding(backup,raw_names[0],active)!=bundle or _ledger_evidence(state,live,active,days=plan.days)!=ledger
                or tuple(_closed_file(path) for path in files)!=stamps
                or tuple(_canonical_root(path)[1] for path in (state,live,backup))!=(sid,lid,bid) or not active()):
            raise PlanRejected("raw proof changed")
        return RawDateReview(tuple(rows),blocked)
    except (OSError,ValueError,TypeError,sqlite3.Error,RecursionError,OverflowError):
        raise PlanRejected("complete selected raw backup evidence unavailable") from None



@dataclass(frozen=True,slots=True,repr=False)
class RawSelectionProtection:
    """Private exact backup binding, not a user-supplied writer path."""
    plan: HistoryPreview=field(repr=False)
    state: Path=field(repr=False)
    backup: Path=field(repr=False)
    root_ids: tuple=field(repr=False)
    binding: tuple=field(repr=False)
    owner_identity: str=field(repr=False)
    review: RawDateReview

    def public(self):
        return self.review.public()

    def validate(self,*,owner,quiescent,wall_clock=time):
        def active():
            return owner()==self.owner_identity and quiescent() is True
        if not active():
            raise PlanRejected("raw backup approval owner changed")
        if tuple(_canonical_root(path)[1] for path in (self.state,self.state/"data",self.backup))!=self.root_ids:
            raise PlanRejected("raw approved roots changed")
        first=f"radio_{self.plan.days[0]}.db"
        if (_backup_binding(self.backup,first,active)!=self.binding
                or review_raw_date_backup(self.state,self.backup,self.plan,owner=owner,
                      quiescent=quiescent,wall_clock=wall_clock)!=self.review
                or _backup_binding(self.backup,first,active)!=self.binding or not active()):
            raise PlanRejected("raw selected backup evidence changed")
        return True


def build_raw_selection_protection(state,backup,plan,*,owner,quiescent,wall_clock=time):
    identity=owner()
    def active():
        return type(identity) is str and bool(identity) and owner()==identity and quiescent() is True
    if not active():
        raise PlanRejected("raw backup approval owner unavailable")
    review=review_raw_date_backup(state,backup,plan,owner=owner,quiescent=quiescent,wall_clock=wall_clock)
    state,sid=_canonical_root(Path(state));live,lid=_canonical_root(state/"data")
    backup,bid=_canonical_root(Path(backup))
    binding=_backup_binding(backup,f"radio_{plan.days[0]}.db",active)
    result=RawSelectionProtection(plan,state,backup,(sid,lid,bid),binding,identity,review)
    result.validate(owner=owner,quiescent=quiescent,wall_clock=wall_clock)
    return result
