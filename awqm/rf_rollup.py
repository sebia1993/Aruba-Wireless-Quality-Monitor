"""Lossless RF bucket staging and exact compact summaries.

A bucket never certifies a missing source interval. Persisted summaries keep
exact numeric value frequencies, boundary samples, and per-cycle cohort counts
so multi-day queries match raw rankings without averaging percentiles.
"""
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import astuple
from math import ceil
from statistics import fmean
from time import monotonic
import json
import zlib

from .cluster import PEER_ALIGNMENT
from .model import number
from .operator_hourly_rf import kst_business_windows
from .rf_metrics import INTERVAL_PAD, RF_EXPORT_ROW_CAP, Sample, _valid, rankings

STEPS = (300, 3600)
SUMMARY_STEPS = (300, 3600, 86400)
MAX_BUCKET_SAMPLES = 520_000
MAX_UNPACKED_BYTES = 192 * 1024 * 1024
EDGE_PAIR_PAD = 60
_WEEKLY_BUCKET_BYTES = 4 * 1024 * 1024
_WEEKLY_TOTAL_BYTES = 48 * 1024 * 1024
_WEEKLY_SECONDS = 1.5


class ClosedHourReadBudget:
    """One bounded decode budget across all windows of an explicit request."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.deadline = clock()+_WEEKLY_SECONDS
        self.remaining = _WEEKLY_TOTAL_BYTES

    def active(self):
        return self.clock() < self.deadline


def _closed_hour_radio_seconds(summary, at, owners, threshold):
    if (not isinstance(summary, dict) or summary.get("v") != 1
            or summary.get("start") != at or summary.get("end") != at+3600
            or not isinstance(summary.get("radios"), dict)):
        raise ValueError("invalid hourly RF summary")
    for radio_id, radio in summary["radios"].items():
        if not isinstance(radio, dict) or not isinstance(radio.get("s"), list):
            raise ValueError("invalid hourly RF Radio slices")
        radio_seconds = congested = 0
        scopes = set()
        for entry in radio["s"]:
            if (not isinstance(entry,list) or len(entry) != 6
                    or not isinstance(entry[0],str)):
                raise ValueError("invalid hourly RF controller slice")
            generation, channel, _, _, covered, pairs = entry
            if generation not in owners:
                continue
            if ((channel is not None and (type(channel) is not int or not 1 <= channel <= 233))
                    or type(covered) is not int or not 0 <= covered <= 3600
                    or not isinstance(pairs,list) or (generation,channel) in scopes):
                raise ValueError("invalid hourly RF coverage")
            scopes.add((generation,channel))
            counted = hit = 0
            values = set()
            for pair in pairs:
                if not isinstance(pair,list) or len(pair) != 2:
                    raise ValueError("invalid hourly RF duration pair")
                value, seconds = pair
                if (number(value,0,100) is None or value in values
                        or type(seconds) is not int or not 0 < seconds <= 3600):
                    raise ValueError("invalid hourly RF duration")
                values.add(value)
                counted += seconds
                if value >= threshold:
                    hit += seconds
            radio_seconds += covered
            if counted != covered or radio_seconds > 3600:
                raise ValueError("inconsistent hourly RF coverage")
            congested += hit
        if radio_seconds:
            yield radio_id, radio_seconds, congested


def _sum_closed_hour(at, owners, radio_rows):
    observed = congested = 0
    for _,covered,hit in radio_rows:
        observed += covered
        congested += hit
    return observed, congested


def exact_p95(frequencies):
    total = sum(frequencies.values())
    if not total:
        return None
    target = ceil(.95 * total)
    count = 0
    for value, frequency in sorted(frequencies.items()):
        count += frequency
        if count >= target:
            return value


def metric_frequencies(samples):
    """No rounding: the keys retain the original numeric precision."""
    bins = Counter()
    for row in samples:
        if row.metric == "utilization" and _valid(row):
            bins[row.value] += 1
    return bins


def _exact_mean(frequencies):
    if not frequencies:
        return None
    ordered = sorted(frequencies.items())
    return fmean([v for v, _ in ordered], [c for _, c in ordered])


def _peer_key(peak, candidate):
    return (abs(peak[1] - candidate[1]), candidate[1], candidate[2])


def _matches_peer(peak_cycle, peak_at, peak_key, peak_epoch, cand_cycle, cand_at, cand_key, cand_epoch, pairing_seconds):
    if cand_epoch != peak_epoch:
        return False
    if peak_cycle:
        return peak_cycle == cand_cycle and abs(peak_at - cand_at) <= pairing_seconds
    return cand_key == peak_key and peak_at == cand_at


def summarize_samples(rows, start, end, *, pairing_seconds=30):
    """Build a lossless per-radio, per-(controller,channel) summary for [start, end)."""
    by_radio = defaultdict(lambda: {"utilization": [], "clients": []})
    for row in rows:
        if row.metric in ("utilization", "clients") and start <= row.at < end:
            by_radio[row.radio][row.metric].append(row)

    radios_out = {}
    cohort_accum = defaultdict(lambda: [0, 0])  # (at, ctrl, ch) -> [sum_clients, radio_count]

    for radio in sorted(by_radio):
        util_all = sorted(by_radio[radio]["utilization"], key=lambda s: (s.at, s.key))
        cli_all = sorted(by_radio[radio]["clients"], key=lambda s: (s.at, s.key))
        scopes = defaultdict(lambda: {"utilization": [], "clients": [], "obs": 0, "pmins": Counter()})
        edge = []

        for metric_name, items in (("utilization", util_all), ("clients", cli_all)):
            for s in items:
                if not _valid(s):
                    continue
                scopes[(s.controller, s.channel)][metric_name].append(s)
                if s.at - start <= EDGE_PAIR_PAD or end - s.at <= EDGE_PAIR_PAD:
                    edge.append([metric_name, s.at, s.key, s.value, s.controller, s.channel, s.epoch, s.source, s.cycle])
                if metric_name == "clients":
                    acc = cohort_accum[(s.at, s.controller, s.channel)]
                    acc[0] += s.value
                    acc[1] += 1

        for a, b in zip(util_all, util_all[1:]):
            gap = b.at - a.at
            if (_valid(a) and _valid(b)
                    and (a.controller, a.channel, a.epoch) == (b.controller, b.channel, b.epoch)
                    and 0 < gap <= 2 * a.expected_interval <= INTERVAL_PAD):
                sc = scopes[(a.controller, a.channel)]
                sc["obs"] += gap
                sc["pmins"][min(a.value, b.value)] += gap

        slices = []
        for (ctrl, ch), sc in sorted(scopes.items(), key=lambda x: (x[0][0], -1 if x[0][1] is None else x[0][1])):
            pair = {}
            for m in ("utilization", "clients"):
                mrows = sc[m]
                if not mrows:
                    pair[m] = None
                    continue
                freqs = Counter(s.value for s in mrows)
                peak = min(mrows, key=lambda s: (-s.value, s.at, s.key))
                other = sc["clients" if m == "utilization" else "utilization"]
                linked = [
                    s for s in other
                    if _matches_peer(peak.cycle, peak.at, peak.key, peak.epoch,
                                     s.cycle, s.at, s.key, s.epoch, pairing_seconds)
                ]
                peer = min(linked, key=lambda s: (abs(peak.at - s.at), s.at, s.key), default=None)
                last = mrows[-1]
                pair[m] = {
                    "f": sorted(freqs.items()),
                    "p": [
                        peak.value, peak.at, peak.key, peak.channel, peak.controller,
                        peak.epoch, peak.source, peak.cycle,
                        None if peer is None else [peer.value, peer.at, peer.source, peer.key],
                    ],
                    "l": [last.at, last.key, last.value],
                }
            slices.append([
                ctrl, ch, pair["utilization"], pair["clients"],
                sc["obs"], sorted(sc["pmins"].items()),
            ])

        def _util_edge(u):
            return [u.at, u.key, u.value, u.controller, u.channel, u.epoch, u.expected_interval, 1 if _valid(u) else 0]

        fu = _util_edge(util_all[0]) if util_all else None
        lu = _util_edge(util_all[-1]) if util_all else None
        if slices or fu is not None:
            radios_out[radio] = {"s": slices, "fu": fu, "lu": lu, "e": edge}

    cohorts = [
        [at, ctrl, ch, vals[0], vals[1]]
        for (at, ctrl, ch), vals in sorted(cohort_accum.items(), key=lambda x: (x[0][0], x[0][1], -1 if x[0][2] is None else x[0][2]))
    ]
    return {"v": 1, "start": start, "end": end, "radios": radios_out, "c": cohorts}


def _merge_metric_slice(a, b):
    if a is None:
        return {
            "f": dict(b["f"]),
            "p": list(b["p"]),
            "l": list(b["l"]),
        }
    if b is None:
        return a
    freqs = a["f"]
    for val, cnt in b["f"]:
        freqs[val] = freqs.get(val, 0) + cnt
    pa, pb = a["p"], b["p"]
    if (-pb[0], pb[1], pb[2]) < (-pa[0], pa[1], pa[2]):
        a["p"] = list(pb)
    la, lb = a["l"], b["l"]
    if (lb[0], lb[1]) > (la[0], la[1]):
        a["l"] = list(lb)
    return a


def _reconcile_edge_peer(peak, other_edge, pairing_seconds):
    if peak is None or not other_edge:
        return peak
    best = peak[8]
    best_sort = None if best is None else (abs(peak[1] - best[1]), best[1], best[3])
    for e in other_edge:
        # e = [metric, at, key, val, ctrl, ch, epoch, src, cycle]
        if e[4] != peak[4] or e[5] != peak[3]:
            continue
        if _matches_peer(peak[7], peak[1], peak[2], peak[5], e[8], e[1], e[2], e[6], pairing_seconds):
            cand_sort = (abs(peak[1] - e[1]), e[1], e[2])
            if best_sort is None or cand_sort < best_sort:
                best_sort = cand_sort
                best = [e[3], e[1], e[7], e[2]]
    if best is not peak[8]:
        peak = list(peak)
        peak[8] = best
    return peak


def merge_summaries(children, start, end, *, pairing_seconds=30):
    """Merge chronologically ordered non-overlapping summaries into [start, end)."""
    children = sorted(children, key=lambda c: c["start"])
    radios_acc = {}
    cohorts = []
    for child in children:
        cohorts.extend(child.get("c") or ())
        for rid, rdata in (child.get("radios") or {}).items():
            acc = radios_acc.get(rid)
            if acc is None:
                acc = {"scopes": {}, "fu": None, "lu": None, "edge": []}
                radios_acc[rid] = acc
            for item in rdata.get("s") or ():
                ctrl, ch, u_sl, c_sl, obs, pmins = item
                key = (ctrl, ch)
                sc = acc["scopes"].get(key)
                if sc is None:
                    sc = {"u": None, "c": None, "obs": 0, "pmins": Counter()}
                    acc["scopes"][key] = sc
                if u_sl is not None:
                    sc["u"] = _merge_metric_slice(sc["u"], u_sl)
                if c_sl is not None:
                    sc["c"] = _merge_metric_slice(sc["c"], c_sl)
                sc["obs"] += obs
                for mv, sec in pmins:
                    sc["pmins"][mv] += sec
            fu = rdata.get("fu")
            lu = rdata.get("lu")
            if acc["lu"] is not None and fu is not None:
                a, b = acc["lu"], fu
                # [at, key, val, ctrl, ch, epoch, expected_interval, valid_int]
                gap = b[0] - a[0]
                if (a[7] and b[7] and (a[3], a[4], a[5]) == (b[3], b[4], b[5])
                        and 0 < gap <= 2 * a[6] <= INTERVAL_PAD):
                    sc = acc["scopes"].setdefault((a[3], a[4]), {"u": None, "c": None, "obs": 0, "pmins": Counter()})
                    sc["obs"] += gap
                    sc["pmins"][min(a[2], b[2])] += gap
            if acc["fu"] is None and fu is not None:
                acc["fu"] = fu
            if lu is not None:
                acc["lu"] = lu
            acc["edge"].extend(rdata.get("e") or ())

    radios_out = {}
    for rid, acc in sorted(radios_acc.items()):
        util_edge = [e for e in acc["edge"] if e[0] == "utilization"]
        cli_edge = [e for e in acc["edge"] if e[0] == "clients"]
        slices = []
        for (ctrl, ch), sc in sorted(acc["scopes"].items(), key=lambda x: (x[0][0], -1 if x[0][1] is None else x[0][1])):
            u_out = None
            if sc["u"] is not None:
                u_p = _reconcile_edge_peer(sc["u"]["p"], cli_edge, pairing_seconds)
                u_out = {"f": sorted(sc["u"]["f"].items()), "p": u_p, "l": sc["u"]["l"]}
            c_out = None
            if sc["c"] is not None:
                c_p = _reconcile_edge_peer(sc["c"]["p"], util_edge, pairing_seconds)
                c_out = {"f": sorted(sc["c"]["f"].items()), "p": c_p, "l": sc["c"]["l"]}
            slices.append([ctrl, ch, u_out, c_out, sc["obs"], sorted(sc["pmins"].items())])
        outer_edge = [e for e in acc["edge"] if e[1] - start <= EDGE_PAIR_PAD or end - e[1] <= EDGE_PAIR_PAD]
        radios_out[rid] = {"s": slices, "fu": acc["fu"], "lu": acc["lu"], "e": outer_edge}
    cohorts.sort(key=lambda x: (x[0], x[1], -1 if x[2] is None else x[2]))
    return {"v": 1, "start": start, "end": end, "radios": radios_out, "c": cohorts}


def compute_group_client_peak(cohorts, *, expected_members=None, controller_filter=None, channel_filter=None,
                              members_at=None):
    """Compute M05 group concurrent client peak from aligned per-cycle sums.

    Never sums individual Radio maximums from distinct timestamps.
    cohorts items are [at, controller, channel, sum_clients, radio_count].
    """
    per_ctrl_at = defaultdict(lambda: [0, 0])  # (at, ctrl) -> [sum_clients, radio_count]
    for at, ctrl, ch, csum, rcnt in cohorts:
        if controller_filter is not None and ctrl not in controller_filter:
            continue
        if channel_filter is not None and ch != channel_filter:
            continue
        acc = per_ctrl_at[(at, ctrl)]
        acc[0] += csum
        acc[1] += rcnt
    if not per_ctrl_at:
        return {"status": "unavailable", "max": None, "at": None, "observed_members": 0,
                "expected_members": expected_members, "observed_radios": 0, "partial_max": None, "partial_at": None}

    events = sorted((at, ctrl, vals[0], vals[1]) for (at, ctrl), vals in per_ctrl_at.items())
    unique_times = sorted({ev[0] for ev in events})
    best_complete = None  # (total, -at, members, radios, at)
    best_partial = None
    n = len(events)
    left = 0
    for anchor in unique_times:
        while left < n and events[left][0] < anchor:
            left += 1
        by_ctrl = {}
        idx = left
        limit = anchor + PEER_ALIGNMENT
        while idx < n and events[idx][0] <= limit:
            ev_at, ctrl, csum, rcnt = events[idx]
            if ctrl not in by_ctrl:
                by_ctrl[ctrl] = (csum, rcnt, ev_at)
            idx += 1
        total = sum(v[0] for v in by_ctrl.values())
        radios = sum(v[1] for v in by_ctrl.values())
        members = len(by_ctrl)
        cand = (total, -anchor, members, radios, anchor)
        if members_at is not None:
            before = members_at(anchor)
            complete = bool(before and set(by_ctrl)==before
                            and all(members_at(event[2])==before for event in by_ctrl.values()))
        else:
            complete = expected_members is not None and expected_members > 0 and members >= expected_members
        if complete:
            if best_complete is None or cand > best_complete:
                best_complete = cand
        else:
            if best_partial is None or cand > best_partial:
                best_partial = cand

    if best_complete is not None:
        return {
            "status": "complete",
            "max": best_complete[0],
            "at": best_complete[4],
            "observed_members": best_complete[2],
            "expected_members": best_complete[2] if members_at else expected_members,
            "observed_radios": best_complete[3],
            "partial_max": best_partial[0] if best_partial is not None else None,
            "partial_at": best_partial[4] if best_partial is not None else None,
        }
    return {
        "status": "partial_only",
        "max": None,
        "at": None,
        "observed_members": best_partial[2] if best_partial is not None else 0,
        "expected_members": expected_members,
        "observed_radios": best_partial[3] if best_partial is not None else 0,
        "partial_max": best_partial[0] if best_partial is not None else None,
        "partial_at": best_partial[4] if best_partial is not None else None,
    }


class Rollups:
    """SQLite v1 buckets with exact samples and compact lossless frequency summaries.

    Authorized raw retirement advances rf_retired_raw_v1 before deleting expired
    raw rows so verified 5m/1h/1d rollups are preserved. Unretired deletes, late
    inserts, or conflict updates immediately invalidate overlapping buckets.
    """
    def __init__(self, raw, *, initialize=True):
        self.raw = raw
        self.db = raw.db
        if not initialize:
            return
        self.db.execute("""
        CREATE TABLE IF NOT EXISTS rf_retired_raw_v1 (
            group_id TEXT NOT NULL, band TEXT NOT NULL, retired_before INTEGER NOT NULL,
            PRIMARY KEY (group_id, band)
        ) WITHOUT ROWID
        """)
        self.db.execute("""
        CREATE TABLE IF NOT EXISTS rf_rollup_v1 (
            group_id TEXT NOT NULL,band TEXT NOT NULL,bucket_at INTEGER NOT NULL,
            step INTEGER NOT NULL CHECK(step IN (300,3600)),size INTEGER NOT NULL,
            events BLOB NOT NULL,profile TEXT NOT NULL,
            PRIMARY KEY(group_id,band,bucket_at,step)
        ) WITHOUT ROWID
        """)
        self.db.execute("""
        CREATE TABLE IF NOT EXISTS rf_rollup_summary_v1 (
            group_id TEXT NOT NULL,band TEXT NOT NULL,bucket_at INTEGER NOT NULL,
            step INTEGER NOT NULL CHECK(step IN (300,3600,86400)),size INTEGER NOT NULL,
            summary BLOB NOT NULL,
            PRIMARY KEY(group_id,band,bucket_at,step)
        ) WITHOUT ROWID
        """)
        # Same transaction as a late insert or quarantine. Global invalidation
        # lets a second observation invalidate another group's ownership proof.
        for action, operand in (("INSERT", "NEW"), ("UPDATE", "NEW")):
            tname = f"rf_rollup_invalidate_{action.lower()}_v1"
            self.db.execute(f"DROP TRIGGER IF EXISTS {tname}")
            self.db.execute(f"""
                CREATE TRIGGER {tname}
                AFTER {action} ON rf_raw_v1
                BEGIN
                    DELETE FROM rf_rollup_v1 WHERE {operand}.sample_at>=bucket_at
                        AND {operand}.sample_at<bucket_at+step;
                    DELETE FROM rf_rollup_summary_v1 WHERE {operand}.sample_at>=bucket_at
                        AND {operand}.sample_at<bucket_at+step;
                END
            """)
        self.db.execute("DROP TRIGGER IF EXISTS rf_rollup_invalidate_delete_v1")
        self.db.execute("""
            CREATE TRIGGER rf_rollup_invalidate_delete_v1
            AFTER DELETE ON rf_raw_v1
            WHEN NOT EXISTS (
                SELECT 1 FROM rf_retired_raw_v1 rr
                WHERE rr.group_id=OLD.group_id AND rr.band=OLD.band AND OLD.sample_at<rr.retired_before
            )
            BEGIN
                DELETE FROM rf_rollup_v1 WHERE OLD.sample_at>=bucket_at
                    AND OLD.sample_at<bucket_at+step;
                DELETE FROM rf_rollup_summary_v1 WHERE OLD.sample_at>=bucket_at
                    AND OLD.sample_at<bucket_at+step;
            END
        """)

    def _has_summary_table(self):
        return bool(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rf_rollup_summary_v1'"
        ).fetchone())

    def _pack_summary(self, summary_obj):
        raw = json.dumps(summary_obj, allow_nan=False, separators=(",", ":")).encode()
        if len(raw) > MAX_UNPACKED_BYTES:
            return None
        return zlib.compress(raw)

    def _unpack_summary(self, blob):
        decoder = zlib.decompressobj()
        data = decoder.decompress(blob, MAX_UNPACKED_BYTES + 1)
        if len(data) > MAX_UNPACKED_BYTES or not decoder.eof or decoder.unused_data:
            raise ValueError("invalid or oversized RF summary bucket")
        obj = json.loads(data)
        if not isinstance(obj, dict) or obj.get("v") != 1:
            raise ValueError("invalid RF summary format")
        return obj

    def prepare(self, *, group, band, bucket, step, watermark, cancel=None):
        """Read/encode a closed bucket without a writer transaction."""
        if step not in STEPS or type(bucket) is not int or bucket % step or bucket + step > watermark:
            raise ValueError("RF bucket is not closed or aligned")
        if cancel is not None and cancel.is_set():
            return None
        rows = []
        for row in self.raw.read(group=group, band=band, start=bucket, end=bucket + step):
            if ((len(rows) % 100 == 0 and cancel is not None and cancel.is_set())
                    or len(rows) >= MAX_BUCKET_SAMPLES):
                return None
            rows.append(row)
        raw = json.dumps([astuple(row) for row in rows], allow_nan=False, separators=(",", ":")).encode()
        if len(raw) > MAX_UNPACKED_BYTES:
            return None
        profile = json.dumps(sorted(metric_frequencies(rows).items()), separators=(",", ":"))
        events = zlib.compress(raw)
        packed = (self._pack_summary(summarize_samples(rows, bucket, bucket + step))
                  if self._has_summary_table() else None)
        if cancel is not None and cancel.is_set():
            return None
        return (group, band, bucket, step, len(rows), events, profile, packed)

    def publish_prepared(self, prepared):
        """Atomically publish the two representations in the caller's write lease."""
        group, band, bucket, step, size, events, profile, packed = prepared
        self.db.execute("""
            INSERT INTO rf_rollup_v1 VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(group_id,band,bucket_at,step) DO UPDATE SET
            size=excluded.size,events=excluded.events,profile=excluded.profile
        """, (group, band, bucket, step, size, events, profile))
        if packed is not None:
            self.db.execute("""
                INSERT INTO rf_rollup_summary_v1 VALUES(?,?,?,?,?,?)
                ON CONFLICT(group_id,band,bucket_at,step) DO UPDATE SET
                size=excluded.size,summary=excluded.summary
            """, (group, band, bucket, step, size, packed))

    def build(self, *, group, band, bucket, step, watermark, cancel=None):
        """Single-connection adapter, also used by offline/in-memory callers."""
        revision = self.db.execute("PRAGMA data_version").fetchone()
        prepared = self.prepare(group=group, band=band, bucket=bucket, step=step,
                                watermark=watermark, cancel=cancel)
        if prepared is None:
            return False
        with self.raw._write():
            if ((cancel is not None and cancel.is_set())
                    or self.db.execute("PRAGMA data_version").fetchone() != revision):
                return False
            self.publish_prepared(prepared)
        return True

    def build_summary(self, *, group, band, bucket, step, watermark):
        """Build compact summary bucket for 300s, 3600s, or 86400s (merging children when ready)."""
        if step not in SUMMARY_STEPS or type(bucket) is not int or bucket % step or bucket + step > watermark:
            raise ValueError("RF summary bucket is not closed or aligned")
        with self.raw._write():
            if not self._has_summary_table():
                return False
            if step == 86400:
                children = []
                total_size = 0
                rows = self.db.execute("""
                    SELECT bucket_at, size, summary FROM rf_rollup_summary_v1
                    WHERE group_id=? AND band=? AND step=3600 AND bucket_at>=? AND bucket_at<?
                    ORDER BY bucket_at
                """, (group, band, bucket, bucket + 86400)).fetchall()
                if rows:
                    seen = {r[0] for r in rows}
                    expected = set(range(bucket, bucket + 86400, 3600))
                    if seen == expected:
                        can_merge = True
                    else:
                        raw_hours = {
                            r[0] for r in self.db.execute("""
                                SELECT DISTINCT (sample_at / 3600) * 3600 FROM rf_raw_v1
                                WHERE group_id=? AND band=? AND sample_at>=? AND sample_at<?
                            """, (group, band, bucket, bucket + 86400))
                        }
                        can_merge = raw_hours <= seen
                    if can_merge:
                        for _, sz, blob in rows:
                            total_size += sz
                            children.append(self._unpack_summary(blob))
                        merged = merge_summaries(children, bucket, bucket + 86400)
                        packed = self._pack_summary(merged)
                        if packed is None:
                            return False
                        self.db.execute("""
                            INSERT INTO rf_rollup_summary_v1 VALUES(?,?,?,?,?,?)
                            ON CONFLICT(group_id,band,bucket_at,step) DO UPDATE SET
                            size=excluded.size,summary=excluded.summary
                        """, (group, band, bucket, 86400, total_size, packed))
                        return True
                # Fallback: build from raw directly if hourly summaries are incomplete and raw is present
                raw_rows = list(self.raw.read(group=group, band=band, start=bucket, end=bucket + 86400))
                summary_obj = summarize_samples(raw_rows, bucket, bucket + 86400)
                packed = self._pack_summary(summary_obj)
                if packed is None:
                    return False
                self.db.execute("""
                    INSERT INTO rf_rollup_summary_v1 VALUES(?,?,?,?,?,?)
                    ON CONFLICT(group_id,band,bucket_at,step) DO UPDATE SET
                    size=excluded.size,summary=excluded.summary
                """, (group, band, bucket, 86400, len(raw_rows), packed))
                return True
            return self.build(group=group, band=band, bucket=bucket, step=step, watermark=watermark)

    def _unpack(self, blob, size, start, end, group, band):
        decoder = zlib.decompressobj()
        data = decoder.decompress(blob, MAX_UNPACKED_BYTES + 1)
        if len(data) > MAX_UNPACKED_BYTES or not decoder.eof or decoder.unused_data:
            raise ValueError("invalid or oversized RF bucket")
        rows = json.loads(data)
        if not isinstance(rows, list) or not 0 <= size <= MAX_BUCKET_SAMPLES or len(rows) != size:
            raise ValueError("invalid RF bucket count")
        for fields in rows:
            sample = Sample(*fields)
            if sample.group != group or sample.band != band or not start <= sample.at < end:
                raise ValueError("RF bucket scope mismatch")
            yield sample

    def _read_edge_samples(self, *, group, band, start, end, retired_before):
        """Read samples for [start, end), falling back to 5m lossless events if raw retired."""
        if retired_before is None or start >= retired_before:
            yield from self.raw.read(group=group, band=band, start=start, end=end)
            return
        # Part below retired_before uses 5m lossless events (rf_rollup_v1); part >= retired_before uses raw.
        split = min(end, retired_before)
        if start < split:
            b_start = (start // 300) * 300
            b_end = ((split + 299) // 300) * 300
            found = self.db.execute("""
                SELECT bucket_at, size, events FROM rf_rollup_v1
                WHERE group_id=? AND band=? AND step=300 AND bucket_at>=? AND bucket_at<?
                ORDER BY bucket_at
            """, (group, band, b_start, b_end)).fetchall()
            for at, size, blob in found:
                for sample in self._unpack(blob, size, at, at + 300, group, band):
                    if start <= sample.at < split:
                        yield sample
        if split < end:
            yield from self.raw.read(group=group, band=band, start=split, end=end)

    def read(self, *, group, band, start, end, max_step=3600):
        """Choose non-overlapping complete buckets; use raw for uncovered edges."""
        if (not group or band not in ("5GHz", "2.4GHz") or type(start) is not int or
                type(end) is not int or start >= end or max_step not in (0, *STEPS)):
            raise ValueError("invalid RF bucket query")
        if max_step == 0:
            yield from self.raw.read(group=group, band=band, start=start, end=end)
            return
        # One SQL read transaction keeps bucket data and its raw fallback at
        # the same snapshot while late data invalidates buckets concurrently.
        self.db.execute("SAVEPOINT rf_read_buckets")
        try:
            retired = self.raw.retired_before(group, band)
            cursor = start
            index = self.db.execute("""
                SELECT bucket_at,step FROM rf_rollup_v1
                 WHERE group_id=? AND band=? AND bucket_at>=? AND bucket_at+step<=? AND step<=?
                 ORDER BY bucket_at,step DESC
            """, (group, band, start, end, max_step)).fetchall()
            for at, step in index:
                if at < cursor:
                    continue
                if cursor < at:
                    yield from self._read_edge_samples(group=group, band=band, start=cursor, end=at, retired_before=retired)
                size, blob = self.db.execute("""
                    SELECT size,events FROM rf_rollup_v1 WHERE group_id=? AND band=? AND bucket_at=? AND step=?
                """, (group, band, at, step)).fetchone()
                yield from self._unpack(blob, size, at, at + step, group, band)
                cursor = at + step
            if cursor < end:
                yield from self._read_edge_samples(group=group, band=band, start=cursor, end=end, retired_before=retired)
        finally:
            self.db.execute("RELEASE rf_read_buckets")

    def closed_hour_coverage(self, **kwargs):
        return [(at, *(result if result is not None else (None,None)))
                for at,result in self.project_closed_hours(projector=_sum_closed_hour,**kwargs)]

    def project_closed_hours(self, *, group, band, start, end, admitted_hours, projector, threshold=75, read_budget=None):
        """Bounded read of verified 1h summaries; never substitute raw or larger buckets.

        The caller supplies exact controller generations with continuous membership
        and authority for each selected hour. Duration is Radio-time within each
        closed hour, never a stitched gap or a claim about network uptime.
        """
        if (not isinstance(group,str) or not 1 <= len(group) <= 128 or band not in ("5GHz","2.4GHz")
                or type(start) is not int or type(end) is not int or not 0 <= start < end
                or start % 3600 or end % 3600 or end-start > 168*3600
                or number(threshold,0,100) is None or not isinstance(admitted_hours,dict)
                or len(admitted_hours)>168):
            raise ValueError("invalid hourly RF range")
        for at, owners in admitted_hours.items():
            if (type(at) is not int or at%3600 or not start <= at < end
                    or type(owners) not in (tuple,set,frozenset) or len(owners)>128
                    or any(not isinstance(owner,str) or not 1 <= len(owner) <= 192 for owner in owners)):
                raise ValueError("invalid hourly RF authority")
        if not admitted_hours or not self._has_summary_table():
            return
        sql = """SELECT bucket_at, length(summary)
                 FROM rf_rollup_summary_v1
                 WHERE group_id=? AND band=? AND bucket_at>=? AND bucket_at<? AND step=3600
                 ORDER BY bucket_at LIMIT 168"""
        work = read_budget if read_budget is not None else ClosedHourReadBudget()
        for at, size in self.db.execute(sql, (group,band,start,end)):
            owners = admitted_hours.get(at)
            if not owners:
                continue
            projected = None
            if type(size) is int and 0 < size <= _WEEKLY_BUCKET_BYTES and size < work.remaining and work.active():
                try:
                    row = self.db.execute(
                        "SELECT summary FROM rf_rollup_summary_v1 WHERE group_id=? AND band=? "
                        "AND bucket_at=? AND step=3600 AND length(summary)=?",
                        (group,band,at,size),
                    ).fetchone()
                    if row is None:
                        raise ValueError("hourly RF summary changed")
                    work.remaining -= size
                    budget = min(work.remaining, _WEEKLY_BUCKET_BYTES)
                    decoder = zlib.decompressobj()
                    raw = decoder.decompress(row[0], budget+1)
                    work.remaining = max(0, work.remaining-len(raw))
                    if len(raw) > budget or not decoder.eof or decoder.unused_data:
                        raise ValueError("hourly RF decode budget or shape")
                    summary = json.loads(raw)
                    owners = frozenset(owners)
                    value = projector(at, owners, _closed_hour_radio_seconds(summary, at, owners, threshold))
                    if work.active():
                        projected = value
                except (ValueError,zlib.error,RecursionError):
                    pass  # Unverifiable hour remains withheld, not zero.
            yield at, projected

    def rank(self, *, group, band="5GHz", start, end, top=10, order="max",
             controller=None, channel=None, threshold=75, pairing_seconds=30,
             freshness_seconds=120, max_step=86400, expected_members=None, include_meta=False, members_at=None,
             business_hours=False):
        """Fast exact ranking using compact summaries for covered interior buckets + raw edges."""
        if (not group or band not in {"5GHz", "2.4GHz"} or type(start) is not int or type(end) is not int
                or start >= end or top not in (10, 20, 50, 100, RF_EXPORT_ROW_CAP+1)
                or order not in {"current", "max", "mean", "p95"}
                or number(threshold, 0, 100) is None or pairing_seconds < 0 or freshness_seconds < 0
                or max_step not in (0, *SUMMARY_STEPS) or type(business_hours) is not bool
                or (business_hours and end-start>30*86400)):
            raise ValueError("invalid RF range")
        if controller is None:
            ctrl_set = None
        elif isinstance(controller, str):
            ctrl_set = frozenset((controller,))
        else:
            ctrl_set = frozenset(controller)

        use_summary = max_step != 0 and pairing_seconds == 30 and self._has_summary_table()
        if not business_hours and not use_summary:
            if ctrl_set is not None and len(ctrl_set) > 1:
                raw_rows = [r for r in self.read(group=group, band=band, start=start - INTERVAL_PAD,
                                                 end=end + INTERVAL_PAD, max_step=min(max_step, 3600))
                            if r.controller in ctrl_set]
                out = rankings(raw_rows, group=group, band=band, start=start, end=end, top=top, order=order,
                               controller=None, channel=channel, threshold=threshold,
                               pairing_seconds=pairing_seconds, freshness_seconds=freshness_seconds)
            else:
                one_ctrl = next(iter(ctrl_set)) if ctrl_set else None
                raw_rows = list(self.read(group=group, band=band, start=start - INTERVAL_PAD,
                                          end=end + INTERVAL_PAD, max_step=min(max_step, 3600)))
                out = rankings(raw_rows, group=group, band=band, start=start, end=end, top=top, order=order,
                               controller=one_ctrl, channel=channel, threshold=threshold,
                               pairing_seconds=pairing_seconds, freshness_seconds=freshness_seconds)
            if include_meta:
                chans = sorted({r.channel for r in raw_rows if start <= r.at < end and r.channel is not None
                                and (ctrl_set is None or r.controller in ctrl_set)})
                ctrls = sorted({r.controller for r in raw_rows if start <= r.at < end})
                in_win = [r for r in raw_rows if start <= r.at < end and r.metric == "clients" and _valid(r)]
                coh_acc = defaultdict(lambda: [0, 0])
                seen_keys = set()
                for r in in_win:
                    if (r.radio, r.key) in seen_keys:
                        continue
                    seen_keys.add((r.radio, r.key))
                    acc = coh_acc[(r.at, r.controller, r.channel)]
                    acc[0] += r.value
                    acc[1] += 1
                cohorts = [[at, c, ch, v[0], v[1]] for (at, c, ch), v in coh_acc.items()]
                out["group_client_peak"] = compute_group_client_peak(
                    cohorts, expected_members=expected_members,
                    controller_filter=ctrl_set, channel_filter=channel, members_at=members_at)
                out["channels"] = chans
                out["controllers_observed"] = ctrls
                out["resolution"] = "raw"
                out["analyzed_radios"] = len({r.radio for r in raw_rows if start <= r.at < end
                                              and (ctrl_set is None or r.controller in ctrl_set)
                                              and (channel is None or r.channel == channel)})
                out["boundary_reason"] = None
                out["available_range"] = None
            return out

        def matches_scope(ctrl, ch):
            return (ctrl_set is None or ctrl in ctrl_set) and (channel is None or ch == channel)

        self.db.execute("SAVEPOINT rf_rank_summary")
        try:
            retired = self.raw.retired_before(group, band)
            step_limit = min(max_step,3600) if business_hours else max_step
            index = (self.db.execute("""
                SELECT bucket_at, step FROM rf_rollup_summary_v1
                WHERE group_id=? AND band=? AND bucket_at>=? AND bucket_at+step<=? AND step<=?
                ORDER BY bucket_at, step DESC
            """, (group, band, start, end, step_limit)).fetchall() if use_summary else [])
            keys = [at for at, _ in index]
            if business_hours:
                windows = kst_business_windows(start,end)
            else:
                windows = ((start-INTERVAL_PAD,end+INTERVAL_PAD),)
            segments = []  # (raw,start,end) or (summary,bucket_at,step)
            boundary_reason = None
            available_range = None

            def add_gap(g_start, g_end):
                nonlocal boundary_reason, available_range
                if g_start >= g_end:
                    return
                if retired is not None and g_start < retired:
                    # Check whether 5m lossless events cover the retired sub-range inside [start, end)
                    in_s, in_e = max(g_start, start), min(g_end, min(end, retired))
                    if in_s < in_e:
                        b0 = (in_s // 300) * 300
                        b1 = ((in_e + 299) // 300) * 300
                        have_5m = self.db.execute("""
                            SELECT COUNT(*) FROM rf_rollup_v1
                            WHERE group_id=? AND band=? AND step=300 AND bucket_at>=? AND bucket_at<?
                        """, (group, band, b0, b1)).fetchone()[0]
                        if have_5m < (b1 - b0) // 300:
                            boundary_reason = "raw_retired_hourly_boundary_required"
                            row_rng = self.db.execute("""
                                SELECT MIN(bucket_at), MAX(bucket_at + step) FROM rf_rollup_summary_v1
                                WHERE group_id=? AND band=?
                            """, (group, band)).fetchone()
                            if row_rng and row_rng[0] is not None:
                                available_range = {"start": row_rng[0], "end": row_rng[1]}
                segments.append(("raw", g_start, g_end))

            for win_start, win_end in windows:
                cur = win_start
                i = bisect_left(keys, win_start)
                while i < len(index) and index[i][0] < win_end:
                    at, step = index[i]
                    i += 1
                    if at < cur or at+step > win_end:
                        continue
                    if cur < at:
                        add_gap(cur,at)
                    segments.append(("summary",at,step))
                    cur = at+step
                if cur < win_end:
                    add_gap(cur,win_end)

            # Accumulate per-radio statistics across segments in exact chronological order
            # acc[radio] = {
            #   "u_f": Counter, "u_p": peak_list, "u_l": last_list,
            #   "c_f": Counter, "c_p": peak_list, "c_l": last_list,
            #   "obs": int, "cong": int, "lu": last_util_edge,
            #   "u_edge": [], "c_edge": []
            # }
            acc_map = {}
            all_cohorts = []
            channels_set = set()
            controllers_set = set()
            resolutions_used = set()

            def get_acc(rid):
                a = acc_map.get(rid)
                if a is None:
                    a = {
                        "u_f": Counter(), "u_p": None, "u_l": None,
                        "c_f": Counter(), "c_p": None, "c_l": None,
                        "obs": 0, "cong": 0, "lu": None, "u_edge": [], "c_edge": [],
                    }
                    acc_map[rid] = a
                return a

            def stitch_util(acc, a_edge, b_edge):
                # edge = [at, key, val, ctrl, ch, epoch, expected_interval, valid_int]
                gap = b_edge[0] - a_edge[0]
                covered = max(0, min(b_edge[0], end) - max(a_edge[0], start))
                if (a_edge[7] and b_edge[7]
                        and matches_scope(a_edge[3], a_edge[4]) and matches_scope(b_edge[3], b_edge[4])
                        and (a_edge[3], a_edge[4], a_edge[5]) == (b_edge[3], b_edge[4], b_edge[5])
                        and covered and 0 < gap <= 2 * a_edge[6] <= INTERVAL_PAD):
                    acc["obs"] += covered
                    if min(a_edge[2], b_edge[2]) >= threshold:
                        acc["cong"] += covered

            for kind, a_ts, b_val in segments:
                if kind == "summary":
                    step = b_val
                    resolutions_used.add({300: "5m", 3600: "1h", 86400: "1d"}[step])
                    blob = self.db.execute("""
                        SELECT summary FROM rf_rollup_summary_v1
                        WHERE group_id=? AND band=? AND bucket_at=? AND step=?
                    """, (group, band, a_ts, step)).fetchone()[0]
                    summary_obj = self._unpack_summary(blob)
                    all_cohorts.extend(summary_obj.get("c") or ())
                    for rid, rdata in (summary_obj.get("radios") or {}).items():
                        acc = None
                        for sl in rdata.get("s") or ():
                            ctrl, ch, u_sl, c_sl, obs, pmins = sl
                            controllers_set.add(ctrl)
                            if ch is not None and (ctrl_set is None or ctrl in ctrl_set):
                                channels_set.add(ch)
                            if not matches_scope(ctrl, ch):
                                continue
                            if acc is None:
                                acc = get_acc(rid)
                            if u_sl is not None:
                                uf = acc["u_f"]
                                for val, cnt in u_sl["f"]:
                                    uf[val] += cnt
                                up = u_sl["p"]
                                if acc["u_p"] is None or (-up[0], up[1], up[2]) < (-acc["u_p"][0], acc["u_p"][1], acc["u_p"][2]):
                                    acc["u_p"] = list(up)
                                ul = u_sl["l"]
                                if acc["u_l"] is None or (ul[0], ul[1]) > (acc["u_l"][0], acc["u_l"][1]):
                                    acc["u_l"] = ul
                            if c_sl is not None:
                                cf = acc["c_f"]
                                for val, cnt in c_sl["f"]:
                                    cf[val] += cnt
                                cp = c_sl["p"]
                                if acc["c_p"] is None or (-cp[0], cp[1], cp[2]) < (-acc["c_p"][0], acc["c_p"][1], acc["c_p"][2]):
                                    acc["c_p"] = list(cp)
                                cl = c_sl["l"]
                                if acc["c_l"] is None or (cl[0], cl[1]) > (acc["c_l"][0], acc["c_l"][1]):
                                    acc["c_l"] = cl
                            acc["obs"] += obs
                            for mv, sec in pmins:
                                if mv >= threshold:
                                    acc["cong"] += sec
                        fu = rdata.get("fu")
                        lu = rdata.get("lu")
                        if fu is not None or lu is not None:
                            if acc is None and rid in acc_map:
                                acc = acc_map[rid]
                            if acc is None and (fu and matches_scope(fu[3], fu[4]) or lu and matches_scope(lu[3], lu[4])):
                                acc = get_acc(rid)
                            if acc is not None:
                                if acc["lu"] is not None and fu is not None:
                                    stitch_util(acc, acc["lu"], fu)
                                if lu is not None:
                                    acc["lu"] = lu
                        if acc is not None and rdata.get("e"):
                            for e in rdata["e"]:
                                if matches_scope(e[4], e[5]):
                                    (acc["u_edge"] if e[0] == "utilization" else acc["c_edge"]).append(e)
                else:
                    # Raw edge segment [a_ts, b_val)
                    resolutions_used.add("raw")
                    seg_rows = list(self._read_edge_samples(
                        group=group, band=band, start=a_ts, end=b_val, retired_before=retired))
                    if not seg_rows:
                        continue
                    by_radio = defaultdict(lambda: {"utilization": [], "clients": []})
                    for row in seg_rows:
                        if row.metric in ("utilization", "clients"):
                            by_radio[row.radio][row.metric].append(row)
                    seg_coh = defaultdict(lambda: [0, 0])
                    for rid, mdict in by_radio.items():
                        util_all = sorted(mdict["utilization"], key=lambda s: (s.at, s.key))
                        cli_all = sorted(mdict["clients"], key=lambda s: (s.at, s.key))
                        valid_u = []
                        valid_c = []
                        for s in util_all:
                            if start <= s.at < end:
                                controllers_set.add(s.controller)
                                if s.channel is not None and (ctrl_set is None or s.controller in ctrl_set):
                                    channels_set.add(s.channel)
                                if matches_scope(s.controller, s.channel) and _valid(s):
                                    valid_u.append(s)
                        for s in cli_all:
                            if start <= s.at < end:
                                controllers_set.add(s.controller)
                                if s.channel is not None and (ctrl_set is None or s.controller in ctrl_set):
                                    channels_set.add(s.channel)
                                if _valid(s):
                                    c_acc = seg_coh[(s.at, s.controller, s.channel)]
                                    c_acc[0] += s.value
                                    c_acc[1] += 1
                                    if matches_scope(s.controller, s.channel):
                                        valid_c.append(s)
                        acc = None
                        if valid_u or valid_c or rid in acc_map or any(matches_scope(u.controller, u.channel) for u in util_all):
                            acc = get_acc(rid)
                        if acc is None:
                            continue
                        for m_key, m_rows, other_rows, f_key, p_key, l_key, edge_key in (
                            ("utilization", valid_u, valid_c, "u_f", "u_p", "u_l", "u_edge"),
                            ("clients", valid_c, valid_u, "c_f", "c_p", "c_l", "c_edge"),
                        ):
                            if not m_rows:
                                continue
                            freqs = acc[f_key]
                            for s in m_rows:
                                freqs[s.value] += 1
                                acc[edge_key].append([m_key, s.at, s.key, s.value, s.controller, s.channel, s.epoch, s.source, s.cycle])
                            peak = min(m_rows, key=lambda s: (-s.value, s.at, s.key))
                            linked = [
                                s for s in other_rows
                                if (s.controller, s.channel, s.epoch) == (peak.controller, peak.channel, peak.epoch)
                                and _matches_peer(peak.cycle, peak.at, peak.key, peak.epoch,
                                                  s.cycle, s.at, s.key, s.epoch, pairing_seconds)
                            ]
                            peer = min(linked, key=lambda s: (abs(peak.at - s.at), s.at, s.key), default=None)
                            p_cand = [
                                peak.value, peak.at, peak.key, peak.channel, peak.controller,
                                peak.epoch, peak.source, peak.cycle,
                                None if peer is None else [peer.value, peer.at, peer.source, peer.key],
                            ]
                            if acc[p_key] is None or (-p_cand[0], p_cand[1], p_cand[2]) < (-acc[p_key][0], acc[p_key][1], acc[p_key][2]):
                                acc[p_key] = p_cand
                            last = m_rows[-1]
                            l_cand = [last.at, last.key, last.value]
                            if acc[l_key] is None or (l_cand[0], l_cand[1]) > (acc[l_key][0], acc[l_key][1]):
                                acc[l_key] = l_cand
                        for u in util_all:
                            u_edge = [u.at, u.key, u.value, u.controller, u.channel, u.epoch, u.expected_interval, 1 if _valid(u) else 0]
                            if acc["lu"] is not None:
                                stitch_util(acc, acc["lu"], u_edge)
                            acc["lu"] = u_edge
                    for (at, ctrl, ch), vals in seg_coh.items():
                        all_cohorts.append([at, ctrl, ch, vals[0], vals[1]])

            result = {}
            for rid, acc in acc_map.items():
                if not acc["u_f"] and not acc["c_f"] and acc["obs"] == 0:
                    continue
                entry = {"radio": rid}
                for m_name, f_key, p_key, l_key, other_edge_key in (
                    ("utilization", "u_f", "u_p", "u_l", "c_edge"),
                    ("clients", "c_f", "c_p", "c_l", "u_edge"),
                ):
                    freqs = acc[f_key]
                    if not freqs:
                        entry[m_name] = {"count": 0, "current": None, "max": None, "mean": None, "p95": None, "peak": None}
                        continue
                    peak = _reconcile_edge_peer(acc[p_key], acc[other_edge_key], pairing_seconds)
                    last = acc[l_key]
                    peer = peak[8]
                    entry[m_name] = {
                        "count": sum(freqs.values()),
                        "current": last[2] if end - last[0] <= freshness_seconds else None,
                        "max": peak[0],
                        "mean": _exact_mean(freqs),
                        "p95": exact_p95(freqs),
                        "peak": {
                            "at": peak[1],
                            "channel": peak[3],
                            "controller": peak[4],
                            "source": peak[6],
                            "peer": None if peer is None else {"value": peer[0], "at": peer[1], "source": peer[2]},
                        },
                    }
                entry.update(observed_seconds=acc["obs"], congested_seconds=acc["cong"])
                result[rid] = entry

            def best(metric_name, by):
                rows = [r for r in result.values() if r[metric_name][by] is not None]
                return sorted(rows, key=lambda r: (-r[metric_name][by], r["radio"]))[:top]

            out = {
                "group": group, "band": band, "start": start, "end": end, "threshold": threshold,
                "utilization": best("utilization", order), "clients": best("clients", "mean" if order=="mean" else "max"),
            }
            if include_meta:
                out["group_client_peak"] = compute_group_client_peak(
                    all_cohorts, expected_members=expected_members,
                    controller_filter=ctrl_set, channel_filter=channel, members_at=members_at)
                out["channels"] = sorted(channels_set)
                out["controllers_observed"] = sorted(controllers_set)
                if not resolutions_used:
                    res_label = "raw"
                elif len(resolutions_used) == 1:
                    res_label = next(iter(resolutions_used))
                else:
                    res_label = "+".join(sorted(resolutions_used, key=lambda x: {"raw": 0, "5m": 1, "1h": 2, "1d": 3}[x]))
                out["resolution"] = res_label
                out["analyzed_radios"] = len(result)
                out["boundary_reason"] = boundary_reason
                out["available_range"] = available_range
            return out
        finally:
            self.db.execute("RELEASE rf_rank_summary")

    def read_radio_samples(self, *, group, band, radio, start, end):
        """Read conflict-free raw/5m samples for a single Radio in [start, end) + padding."""
        if not group or not radio or band not in ("5GHz", "2.4GHz") or type(start) is not int or type(end) is not int or start >= end:
            raise ValueError("invalid RF radio query")
        self.db.execute("SAVEPOINT rf_read_radio")
        try:
            retired = self.raw.retired_before(group, band)
            pad_start = start - INTERVAL_PAD
            pad_end = end + INTERVAL_PAD
            rows = []
            if retired is not None and pad_start < retired:
                split = min(pad_end, retired)
                b0 = (pad_start // 300) * 300
                b1 = ((split + 299) // 300) * 300
                found = self.db.execute("""
                    SELECT bucket_at, size, events FROM rf_rollup_v1
                    WHERE group_id=? AND band=? AND step=300 AND bucket_at>=? AND bucket_at<?
                    ORDER BY bucket_at
                """, (group, band, b0, b1)).fetchall()
                for at, size, blob in found:
                    for sample in self._unpack(blob, size, at, at + 300, group, band):
                        if sample.radio == radio and pad_start <= sample.at < split:
                            rows.append(sample)
                if split < pad_end:
                    rows.extend(self.raw.read_radio(group=group, band=band, radio=radio, start=split, end=pad_end))
            else:
                rows.extend(self.raw.read_radio(group=group, band=band, radio=radio, start=pad_start, end=pad_end))
            return rows
        finally:
            self.db.execute("RELEASE rf_read_radio")
