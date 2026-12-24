"""Bounded local volume samples. Reads never create or modify history."""
from contextlib import closing
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import sqlite3

from .storage_capacity import CapacityForecast,DailyGrowth,capacity_forecast

_KST=timezone(timedelta(hours=9))
_RING=8
_MIN_DELTA=20*3600
_MAX_DELTA=28*3600
_TABLE="""CREATE TABLE IF NOT EXISTS samples (
    slot INTEGER PRIMARY KEY, identity TEXT NOT NULL, day INTEGER NOT NULL,
    stamp INTEGER NOT NULL, used INTEGER NOT NULL)"""


class StorageGrowthLedger:
    def __init__(self, state):
        self.path=Path(state)/"awb-volume-growth.sqlite3"

    @staticmethod
    def _binding(root,revision,total):
        from .manual_history_plan import _canonical_root

        if type(revision) is not int or revision<0 or type(total) is not int or not 0<total<2**63:
            raise ValueError("unverified volume")
        root,_=_canonical_root(Path(root))
        status=root.stat()
        if status.st_ino<=0:
            raise ValueError("unverified volume identity")
        return f"{status.st_dev}:{status.st_ino}:{revision}:{total}"

    def _verified_path(self,*,read_only):
        from .manual_history_plan import _canonical_root
        from .service_config import safe_path

        # No old data is overwritten when this tiny telemetry file cannot be trusted.
        root,_=_canonical_root(self.path.parent.absolute())
        for suffix in ("","-journal","-wal","-shm"):
            member=safe_path(root,self.path.name+suffix)
            if member.exists() and (not member.is_file() or member.stat().st_nlink!=1
                                     or member.stat().st_size>262144):
                raise ValueError("unverified volume history")
        if read_only and not self.path.is_file():
            raise FileNotFoundError
        return self.path.absolute().as_uri()+"?mode="+("ro" if read_only else "rwc")

    def observe(self,root,revision,*,usage,now,owned):
        if owned() is not True:
            return False
        try:
            before=Path(root).stat()
            space=usage(root)
            identity=self._binding(root,revision,space.total)
            after=Path(root).stat()
            if ((before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino) or type(space.free) is not int
                    or not 0<=space.free<=space.total or owned() is not True):
                return False
            from .storage_capacity import stop_floor_bytes
            if space.free<=stop_floor_bytes(space.total):
                return False
            day=datetime.fromtimestamp(now,_KST).date().toordinal()
            with closing(sqlite3.connect(self._verified_path(read_only=False),uri=True,timeout=.1)) as db,db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute(_TABLE)
                db.execute("BEGIN IMMEDIATE")
                newest=db.execute("SELECT identity,day,used FROM samples ORDER BY stamp DESC LIMIT 1").fetchone()
                used=space.total-space.free
                same=bool(newest and newest[0].partition("/")[0]==identity)
                if same and day<newest[1]:
                    return False
                if same and day==newest[1] and used>=newest[2] and used-newest[2]<=space.total//5:
                    return True
                if owned() is not True:
                    return False
                epoch=(newest[0] if same and 0<=used-newest[2]<=space.total//5 else f"{identity}/{int(now)}")
                db.execute("INSERT INTO samples VALUES (?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET "
                    "identity=excluded.identity,day=excluded.day,stamp=excluded.stamp,used=excluded.used",
                    (day%_RING,epoch,day,int(now),used))
            return True
        except (OSError,OverflowError,ValueError,sqlite3.Error):
            return False

    def warning_edge(self, root, revision, total, warning, *, owned):
        """Persist only a real transition; restarting cannot re-emit the same warning."""
        if type(warning) is not bool or owned() is not True:
            return False
        try:
            identity=self._binding(root,revision,total)
            with closing(sqlite3.connect(self._verified_path(read_only=False),uri=True,timeout=.1)) as db,db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("CREATE TABLE IF NOT EXISTS warning (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL, active INTEGER NOT NULL)")
                db.execute("BEGIN IMMEDIATE")
                previous=db.execute("SELECT identity,active FROM warning WHERE id=1").fetchone()
                if previous==(identity,int(warning)) or owned() is not True:
                    return False
                db.execute("INSERT INTO warning VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET "
                           "identity=excluded.identity,active=excluded.active",(identity,int(warning)))
            return warning
        except (OSError,OverflowError,ValueError,sqlite3.Error):
            return False

    def forecast(self,root,revision,total,free,*,now,percent=5):
        try:
            today=datetime.fromtimestamp(now,_KST).date()
            identity=self._binding(root,revision,total)
            with closing(sqlite3.connect(self._verified_path(read_only=True),uri=True,timeout=.1)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA query_only=ON")
                marker=db.execute("SELECT identity FROM samples ORDER BY stamp DESC LIMIT 1").fetchone()
                epoch=marker[0] if marker and marker[0].partition("/")[0]==identity else identity
                rows=db.execute("SELECT day,stamp,used FROM samples WHERE identity=? AND day BETWEEN ? AND ? ORDER BY day LIMIT 8",
                    (epoch,today.toordinal()-7,today.toordinal())).fetchall()
            daily=[]
            for prior, later in zip(rows,rows[1:]):
                if later[0]-prior[0]==1 and _MIN_DELTA<=later[1]-prior[1]<=_MAX_DELTA:
                    daily.append(DailyGrowth(date.fromordinal(prior[0]),later[2]-prior[2],epoch))
            return capacity_forecast(total,free,daily,today=today,epoch=epoch,percent=percent)
        except FileNotFoundError:
            return CapacityForecast("insufficient_samples")
        except (OSError,OverflowError,ValueError,sqlite3.Error):
            return CapacityForecast("measurement_unavailable")
