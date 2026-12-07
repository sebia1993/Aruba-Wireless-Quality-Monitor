"""Version 1 RF raw sample persistence; group attribution has to be proven first."""
from contextlib import contextmanager
from dataclasses import astuple
from .rf_metrics import INTERVAL_PAD, Sample, rankings

_RAW_FIELDS = ("group_id","radio","controller","band","channel","epoch","metric",
               "value","sample_at","sample_key","cycle","expected_interval","source")
_COLUMNS = ",".join(_RAW_FIELDS)


class RawHistory:
    """Use a connection owned by one deployment's RF store, never across modes."""
    def __init__(self,db,*,initialize=True):
        self.db=db
        if not initialize:
            return
        self.db.execute("""
        CREATE TABLE IF NOT EXISTS rf_raw_v1 (
            group_id TEXT NOT NULL, radio TEXT NOT NULL, controller TEXT NOT NULL,
            band TEXT NOT NULL, channel INTEGER, epoch TEXT NOT NULL, metric TEXT NOT NULL,
            value NUMERIC, sample_at INTEGER NOT NULL, sample_key TEXT NOT NULL, cycle TEXT,
            expected_interval INTEGER NOT NULL CHECK(expected_interval>0), source TEXT NOT NULL,
            conflict INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (radio,metric,sample_key)
        ) WITHOUT ROWID
        """)
        self.db.execute("CREATE INDEX IF NOT EXISTS rf_scope_v1 ON rf_raw_v1(group_id,band,sample_at)")
        self.db.execute("CREATE INDEX IF NOT EXISTS rf_identity_v1 ON rf_raw_v1(radio,sample_at)")

    @contextmanager
    def _write(self):
        self.db.execute("SAVEPOINT rf_raw_writer")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK TO rf_raw_writer")
            raise
        finally:
            self.db.execute("RELEASE rf_raw_writer")

    def save(self,samples,*,membership_at):
        """Accept replays idempotently. An inconsistent identity is not a value."""
        inserted=duplicates=withheld=0
        with self._write():
            for item in samples:
                if (not isinstance(item,Sample) or not item.group or not item.key or not item.radio or
                    item.metric not in ("utilization","clients") or
                    item.band not in ("5GHz","2.4GHz") or
                    type(item.at) is not int or not item.epoch or not 0<item.expected_interval<=INTERVAL_PAD//2):
                    raise ValueError("invalid RF sample")
                if membership_at(item.controller,item.at)!=item.group:
                    withheld+=1
                    continue
                identity=(item.radio,item.metric,item.key)
                same=self.db.execute(
                    f"SELECT {_COLUMNS},conflict FROM rf_raw_v1 WHERE (radio,metric,sample_key)=(?,?,?)",
                    identity).fetchone()
                if same is not None:
                    if same[-1] or same[:-1]!=astuple(item):
                        self.db.execute("UPDATE rf_raw_v1 SET conflict=1 WHERE (radio,metric,sample_key)=(?,?,?)",identity)
                        withheld+=1
                    else:
                        duplicates+=1
                    continue
                self.db.execute(f"INSERT INTO rf_raw_v1({_COLUMNS}) VALUES({','.join('?'*len(_RAW_FIELDS))})",
                                astuple(item))
                inserted+=1
        return {"inserted":inserted,"duplicates":duplicates,"withheld":withheld}

    def read(self, *, group, band, start, end, pad=0):
        """Return bounded-range groups only; conflicting owners are not ranked."""
        if not group or band not in ("5GHz","2.4GHz") or start>=end or pad<0:
            raise ValueError("invalid RF range")
        columns=",".join("r."+name for name in _RAW_FIELDS)
        for row in self.db.execute(f"""
            SELECT {columns} FROM rf_raw_v1 r
            WHERE r.group_id=? AND r.band=? AND r.sample_at>=? AND r.sample_at<?
            AND r.conflict=0 AND NOT EXISTS (
                SELECT 1 FROM rf_raw_v1 x WHERE x.radio=r.radio AND x.sample_at=r.sample_at
                AND (x.group_id!=r.group_id OR x.controller!=r.controller)
            )
            ORDER BY r.sample_at,r.radio,r.metric,r.sample_key
        """,(group,band,start-pad,end+pad)):
            yield Sample(*row)

    def rank(self, *, group, band, start, end, **opts):
        return rankings(self.read(group=group,band=band,start=start,end=end,pad=INTERVAL_PAD),
                        group=group,band=band,start=start,end=end,**opts)
