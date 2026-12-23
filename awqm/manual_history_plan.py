"""Read-only daily Radio inventory and fail-closed manual history plan.

No writer, worker stop, scheduler, or deletion implementation is exposed here.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import re
import os
import sqlite3
import stat
from threading import Lock
from time import monotonic, time
from secrets import token_urlsafe

from .storage import day_for, day_start

_KINDS=("raw","five_minute","hourly")
_SELECTION_KINDS=(*_KINDS,"modern_rf")
_MAX_DAYS=366
_MAX_SELECTION=31


class PlanRejected(ValueError):
    pass


@dataclass(frozen=True)
class DailyHistory:
    day: str
    raw_rows: int | None
    five_minute_rows: int | None
    hourly_rows: int | None
    raw_bytes: int | None


@dataclass(frozen=True)
class HistoryInventory:
    days: tuple
    monthly_shared_bytes: int
    retained_raw_bytes: int
    retained_days: int


@dataclass(frozen=True)
class HistoryPreview:
    receipt: str
    days: tuple
    kinds: tuple
    selected_rows_by_kind: tuple
    deletion_hold: str = "protection_and_verified_backup_unconfirmed"
    estimated_reclaim_bytes: int | None = None


def _date(value):
    if type(value) is not str or not re.fullmatch(r"\d{8}",value,flags=re.ASCII):
        raise PlanRejected("invalid history date")
    try:
        parsed=date(int(value[:4]),int(value[4:6]),int(value[6:]))
    except ValueError:
        raise PlanRejected("invalid history date") from None
    if not 1970<parsed.year<9999:
        raise PlanRejected("unsupported history date")
    return parsed


def _stamp(path, *, directory=False):
    try:
        st=path.lstat()
    except FileNotFoundError:
        return None
    if getattr(st,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PlanRejected("unsafe history reparse point")
    if directory:
        if not stat.S_ISDIR(st.st_mode):
            raise PlanRejected("invalid storage directory")
        return (st.st_dev,st.st_ino)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
        raise PlanRejected("unsafe history storage entry")
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


def _canonical_root(root):
    """Resolve spelling aliases only after checking every actual parent."""
    if (not root.is_absolute() or ".." in root.parts
            or os.name=="nt" and not re.fullmatch(r"[A-Za-z]:\\",root.anchor)):
        raise PlanRejected("invalid storage directory")
    def chain(path):
        paths=(*reversed(path.parents),path)
        identities=tuple(_stamp(part,directory=True) for part in paths)
        if any(value is None for value in identities):
            raise PlanRejected("invalid storage directory")
        return identities
    original=chain(root)
    canonical=root.resolve(strict=True)
    # Native 8.3 spelling differences are allowed only when every ancestor
    # and the root are the same filesystem objects, not merely the same leaf.
    if chain(canonical)!=original or chain(root)!=original:
        raise PlanRejected("storage directory identity changed")
    return canonical,original[-1]


class ManualHistoryPlanner:
    def __init__(self, root, *, clock=monotonic, wall_clock=time):
        self._root=Path(root).absolute()
        self._clock=clock
        self._wall_clock=wall_clock
        self._lock=Lock()
        self._pending=None

    def _read(self, days, kinds):
        try:
            return self._read_snapshot(days,kinds)
        except (OSError,sqlite3.Error):
            raise PlanRejected("history inventory unavailable") from None

    def _read_snapshot(self, days, kinds):
        root,identity=_canonical_root(self._root)
        targets={}
        for value in days:
            for kind in kinds:
                name={"raw":f"radio_{value}.db","five_minute":f"radio_5m_{value[:6]}.db",
                      "hourly":f"radio_1h_{value[:6]}.db"}[kind]
                targets.setdefault((kind,name),[]).append(value)
        counts={}
        files={}
        def stable(path):
            for suffix in ("-wal","-shm","-journal"):
                if path.with_name(path.name+suffix).exists() or path.with_name(path.name+suffix).is_symlink():
                    raise PlanRejected("history partition is not independently readable")
            return _stamp(path)
        for (kind,name), values in targets.items():
            path=root/name
            original=stable(path)
            files[name]=original
            if original is None:continue
            if original[0]!=identity[0]:
                raise PlanRejected("history partition volume mismatch")
            table,timecol=("radio_raw","observed_at") if kind=="raw" else ("radio_aggregate","bucket")
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                remaining=12000
                def bound():
                    nonlocal remaining
                    remaining-=1
                    return remaining<=0
                db.set_progress_handler(bound,1000)
                info=list(db.execute(f"PRAGMA table_info({table})"))
                expected={"radio_id",timecol,"payload"} if kind=="raw" else {"bucket","radio_id","epoch","band","channel","source","observed"}
                if not expected.issubset({column[1] for column in info}) or not any(column[5] for column in info):
                    raise PlanRejected("unrecognized history partition schema")
                for value in values:
                    start=day_start(value)
                    counts[value,kind]=db.execute(f"SELECT COUNT(*) FROM {table} WHERE {timecol}>=? AND {timecol}<?",
                                                   (start,start+86400)).fetchone()[0]
        if _canonical_root(self._root)!=(root,identity) or any(stable(root/name)!=item for name,item in files.items()):
            raise PlanRejected("history storage changed")
        rows=tuple(DailyHistory(value,*(counts.get((value,kind)) for kind in _KINDS),
                    raw[2] if (raw:=files.get(f"radio_{value}.db")) else None) for value in days)
        manifest=(identity,tuple(sorted(files.items())),rows)
        return HistoryInventory(rows,sum(v[2] for n,v in files.items() if v and re.match(r"radio_(?:5m|1h)_",n)),
                                sum(row.raw_bytes or 0 for row in rows),
                                sum(any(n is not None and n>0 for n in (row.raw_rows,row.five_minute_rows,row.hourly_rows))
                                    for row in rows)),manifest

    def inventory(self, first, last):
        lo,hi=_date(first),_date(last)
        if not 0 <= (hi-lo).days < _MAX_DAYS:
            raise PlanRejected("invalid inventory period")
        days=tuple((lo+timedelta(days=i)).strftime("%Y%m%d") for i in range((hi-lo).days+1))
        return self._read(days,_KINDS)[0]

    @staticmethod
    def _selection(days,kinds):
        if (type(days) is not tuple or not 1<=len(days)<=_MAX_SELECTION
                or type(kinds) is not tuple or not kinds or not all(type(x) is str and x in _SELECTION_KINDS for x in kinds)):
            raise PlanRejected("invalid history selection")
        for value in days:_date(value)
        if len(set(days))!=len(days) or len(set(kinds))!=len(kinds):
            raise PlanRejected("duplicate history selection")
        if "modern_rf" in kinds and "raw" in kinds:
            raise PlanRejected("raw plus modern RF requires a unified protected proof")
        return tuple(sorted(days)),tuple(k for k in _SELECTION_KINDS if k in kinds)

    def _selection_snapshot(self,days,kinds):
        if "modern_rf" in kinds and kinds!=("modern_rf",):
            legacy=tuple(k for k in kinds if k!="modern_rf")
            legacy_counts,legacy_manifest=self._selection_snapshot(days,legacy)
            modern_counts,modern_manifest=self._selection_snapshot(days,("modern_rf",))
            if not all(count>0 for _,count in legacy_counts):
                raise PlanRejected("mixed legacy selection must have matching rows")
            return (*legacy_counts,*modern_counts),(legacy_manifest,modern_manifest)
        if kinds==("modern_rf",):
            from .manual_history_modern_evidence import _FILE,_PARTITIONS,_schema,_validate_boundaries,_windows
            from .manual_history_evidence import _closed_file,_read
            root,identity=_canonical_root(self._root);path=root/_FILE
            stamp=_closed_file(path)
            if stamp is None:
                raise PlanRejected("modern RF file unavailable")
            deadline=monotonic()+5
            try:
                with _read(path,deadline,lambda:True) as db:
                    _schema(db);_validate_boundaries(db,_windows(days))
                    rows=tuple((day,tuple((table,db.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {column}>=? AND {column}<?",
                        (day_start(day),day_start(day)+86400)).fetchone()[0])
                        for table,column in _PARTITIONS)) for day in days)
                # Every selected date must have real modern rows. Do not
                # silently accept a zero-row date in a multi-date request.
                if (any(not any(count for _,count in tables) for _,tables in rows)
                        or _closed_file(path)!=stamp or _canonical_root(root)!=(root,identity)):
                    raise PlanRejected("modern reviewed dates empty or changed")
                return (("modern_rf",sum(count for _,tables in rows for _,count in tables)),),(identity,stamp,rows)
            except (OSError,sqlite3.Error) as exc:
                raise PlanRejected("modern RF preview unavailable") from exc
        inv,manifest=self._read(days,kinds)
        fields={"raw":"raw_rows","five_minute":"five_minute_rows","hourly":"hourly_rows"}
        return tuple((kind,sum(getattr(day,fields[kind]) or 0 for day in inv.days)) for kind in kinds),manifest

    def preview(self, days, kinds, *, owner, quiescent):
        days,kinds=self._selection(days,kinds)
        with self._lock:
            self._pending=None
            if days[-1]>=day_for(int(self._wall_clock())):
                raise PlanRejected("open history day cannot be selected")
            identity=owner()
            if not identity or quiescent() is not True:
                raise PlanRejected("current storage owner or quiescence unverified")
            rows,manifest=self._selection_snapshot(days,kinds)
            if owner()!=identity or quiescent() is not True:
                raise PlanRejected("storage owner changed")
            if not any(count for _,count in rows):raise PlanRejected("no selected history records")
            result=HistoryPreview(token_urlsafe(32),days,kinds,rows)
            self._pending=(result,manifest,identity,self._clock()+90)
            return result

    def cancel(self, receipt, *, owner):
        with self._lock:
            if self._pending and self._pending[0].receipt==receipt and self._pending[2]==owner:
                self._pending=None
                return True
            return False

    def inspect(self, receipt, *, owner, quiescent):
        """Recheck the exact current operator preview without spending it."""
        with self._lock:
            current=self._pending
            if (current is None or type(receipt) is not str or current[0].receipt!=receipt
                    or owner()!=current[2] or quiescent() is not True or self._clock()>=current[3]):
                raise PlanRejected("matching current preview required")
            result,evidence,identity,deadline=current
            if (self._selection_snapshot(result.days,result.kinds)[1]!=evidence or owner()!=identity
                    or quiescent() is not True or self._clock()>=deadline):
                raise PlanRejected("history storage changed")
            return result

    def _consume_for_execution(self, receipt, days, kinds, *, owner, quiescent, approved):
        with self._lock:
            current=self._pending
            if not current or type(receipt) is not str or receipt!=current[0].receipt:
                raise PlanRejected("matching preview required")
            self._pending=None
            result,evidence,identity,deadline=current
            if (approved is not True or self._clock()>=deadline or owner()!=identity or quiescent() is not True
                    or self._selection(days,kinds)!=(result.days,result.kinds)):
                raise PlanRejected("history approval or scope changed")
            if self._selection_snapshot(result.days,result.kinds)[1]!=evidence or owner()!=identity or quiescent() is not True:
                raise PlanRejected("history storage changed")
            return result, evidence, identity

    def authorize(self, receipt, days, kinds, *, owner, quiescent, approved):
        self._consume_for_execution(receipt, days, kinds, owner=owner, quiescent=quiescent, approved=approved)
        # The legacy path stays fail-closed: it has no held owner or path guard.
        raise PlanRejected("history execution unavailable")
