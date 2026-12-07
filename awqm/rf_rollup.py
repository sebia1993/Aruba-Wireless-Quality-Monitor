"""Lossless RF bucket staging. A bucket never certifies a missing source interval."""
from collections import Counter
from dataclasses import astuple
from math import ceil
import json
import zlib

from .rf_metrics import Sample, _valid

STEPS = (300,3600)
MAX_BUCKET_SAMPLES = 520_000
MAX_UNPACKED_BYTES = 192 * 1024 * 1024


def exact_p95(frequencies):
    total = sum(frequencies.values())
    if not total:
        return None
    target=ceil(.95*total)
    count=0
    for value,frequency in sorted(frequencies.items()):
        count+=frequency
        if count>=target:
            return value


def metric_frequencies(samples):
    """No rounding: the keys retain the original numeric precision."""
    bins=Counter()
    for row in samples:
        if row.metric=="utilization" and _valid(row):
            bins[row.value]+=1
    return bins


class Rollups:
    """SQLite v1 buckets with exact samples for pairing and mixed-resolution edges.

    The source of truth remains raw until compaction/retirement is verified.
    Persisted summaries keep lossless frequencies rather than bucket percentiles.
    """
    def __init__(self,raw,*,initialize=True):
        self.raw=raw
        self.db=raw.db
        if not initialize:
            return
        self.db.execute("""
        CREATE TABLE IF NOT EXISTS rf_rollup_v1 (
            group_id TEXT NOT NULL,band TEXT NOT NULL,bucket_at INTEGER NOT NULL,
            step INTEGER NOT NULL CHECK(step IN (300,3600)),size INTEGER NOT NULL,
            events BLOB NOT NULL,profile TEXT NOT NULL,
            PRIMARY KEY(group_id,band,bucket_at,step)
        ) WITHOUT ROWID
        """)
        # Same transaction as a late insert or quarantine. Global invalidation
        # lets a second observation invalidate another group's ownership proof.
        for action,operand in (("INSERT","NEW"),("UPDATE","NEW"),("DELETE","OLD")):
            self.db.execute(f"""
                CREATE TRIGGER IF NOT EXISTS rf_rollup_invalidate_{action.lower()}_v1
                AFTER {action} ON rf_raw_v1
                BEGIN
                    DELETE FROM rf_rollup_v1 WHERE {operand}.sample_at>=bucket_at
                        AND {operand}.sample_at<bucket_at+step;
                END
            """)

    def build(self, *, group,band,bucket,step,watermark):
        """Build only complete, closed calendar buckets. Refuse future windows."""
        if step not in STEPS or type(bucket) is not int or bucket%step or bucket+step>watermark:
            raise ValueError("RF bucket is not closed or aligned")
        with self.raw._write():
            rows=[]
            for row in self.raw.read(group=group,band=band,start=bucket,end=bucket+step):
                if len(rows)>=MAX_BUCKET_SAMPLES:
                    return False
                rows.append(row)
            raw=json.dumps([astuple(row) for row in rows],allow_nan=False,separators=(",",":")).encode()
            if len(raw)>MAX_UNPACKED_BYTES:
                return False
            profile=json.dumps(sorted(metric_frequencies(rows).items()),separators=(",",":"))
            self.db.execute("""
                INSERT INTO rf_rollup_v1 VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(group_id,band,bucket_at,step) DO UPDATE SET
                size=excluded.size,events=excluded.events,profile=excluded.profile
            """,(group,band,bucket,step,len(rows),zlib.compress(raw),profile))
        return True

    def _unpack(self, blob, size, start, end, group, band):
        decoder=zlib.decompressobj()
        data=decoder.decompress(blob,MAX_UNPACKED_BYTES+1)
        if len(data)>MAX_UNPACKED_BYTES or not decoder.eof or decoder.unused_data:
            raise ValueError("invalid or oversized RF bucket")
        rows=json.loads(data)
        if not isinstance(rows,list) or not 0<=size<=MAX_BUCKET_SAMPLES or len(rows)!=size:
            raise ValueError("invalid RF bucket count")
        for fields in rows:
            sample=Sample(*fields)
            if sample.group!=group or sample.band!=band or not start<=sample.at<end:
                raise ValueError("RF bucket scope mismatch")
            yield sample

    def read(self, *, group,band,start,end,max_step=3600):
        """Choose non-overlapping complete buckets; use raw for uncovered edges."""
        if (not group or band not in ("5GHz","2.4GHz") or type(start) is not int or
                type(end) is not int or start>=end or max_step not in (0,*STEPS)):
            raise ValueError("invalid RF bucket query")
        if max_step==0:
            yield from self.raw.read(group=group,band=band,start=start,end=end)
            return
        # One SQL read transaction keeps bucket data and its raw fallback at
        # the same snapshot while late data invalidates buckets concurrently.
        self.db.execute("SAVEPOINT rf_read_buckets")
        try:
            cursor=start
            index=self.db.execute("""
                SELECT bucket_at,step FROM rf_rollup_v1
                 WHERE group_id=? AND band=? AND bucket_at>=? AND bucket_at+step<=? AND step<=?
                 ORDER BY bucket_at,step DESC
            """,(group,band,start,end,max_step)).fetchall()
            for at,step in index:
                if at<cursor:
                    continue
                if cursor<at:
                    yield from self.raw.read(group=group,band=band,start=cursor,end=at)
                size,blob=self.db.execute("""
                    SELECT size,events FROM rf_rollup_v1 WHERE group_id=? AND band=? AND bucket_at=? AND step=?
                """,(group,band,at,step)).fetchone()
                yield from self._unpack(blob,size,at,at+step,group,band)
                cursor=at+step
            if cursor<end:
                yield from self.raw.read(group=group,band=band,start=cursor,end=end)
        finally:
            self.db.execute("RELEASE rf_read_buckets")
