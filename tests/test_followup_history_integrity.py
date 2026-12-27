"""Reconcile a fixed Radio trace against real SQLite partitions after restart."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.model import Radio
from awqm.storage import Store, day_start
from awqm.v15_api import V15Services


DAY = "20261224"
MIDNIGHT = day_start(DAY)
HOUR = MIDNIGHT + 10 * 3600


def _frame(minute):
    # Two controllers, distinct values at every tick. Cross both bucket boundaries.
    return [
        Radio(f"fixture:ap-{n}:0", f"fixture:ap-{n}", f"AP-{n}", f"WLC-{n}",
              "5GHz", 36 + n * 4, HOUR + minute * 60,
              20 * n + minute, 4 + n + minute, -96 + n + minute, 8 * n + minute,
              source="aos8-cli-unvalidated")
        for n in (1, 2)
    ]


@contextmanager
def _open(root):
    # Install the real RF hook before acknowledging any pending sample.
    with closing(Store(root / "data", recover=False)) as store, closing(
        V15Services(root, store.root, clock=lambda: HOUR + 300)
    ) as service:
        store.on_radio_recovered = service.ingest_radios
        yield store


def _read_rows(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def _raw(root):
    # Scan all partitions and IDs so that an extra radio fails the comparison.
    return [
        ((radio_id, stamp), Radio(**json.loads(payload)))
        for path in root.glob("radio_????????.db")
        for radio_id, stamp, payload in _read_rows(
            path, "SELECT radio_id, observed_at, payload FROM radio_raw"
        )
    ]


def _rf_buckets(root):
    return {
        step: _read_rows(
            root / "hourly-rf-v2.db",
            f"SELECT radio_id, {bucket}, owner_wlc_id, util_count, util_sum, "
            f"interf_sum, raw_nf_sum, clients_sum FROM {table} ORDER BY 1, 2",
        )
        for step, table, bucket in (
            (300, "rf_5m_v2", "bucket_start"),
            (3600, "rf_hourly_v2", "hour_start"),
        )
    }


class HistoryIntegrityTests(unittest.TestCase):
    def assert_latest(self, store, frame):
        rows = store.snapshot()["radios"]
        self.assertEqual(len(rows), len(frame))
        self.assertEqual({row["radio_id"]: {k: row[k] for k in vars(frame[0])} for row in rows},
                         {sample.radio_id: vars(sample) for sample in frame})

    def assert_buckets(self, store, samples):
        rf = _rf_buckets(store.root)
        for step, resolution in ((300, "5m"), (3600, "1h")):
            groups = defaultdict(list)
            for row in samples:
                groups[row.radio_id, row.observed_at // step * step].append(row)
            expected = [
                (ident, stamp, rows[0].controller, len(rows),
                 sum(r.utilization for r in rows), sum(r.interference for r in rows),
                 sum(r.noise for r in rows), sum(r.clients for r in rows))
                for (ident, stamp), rows in sorted(groups.items())
            ]
            self.assertEqual(rf[step], expected)
            actual = [
                (ident, row["bucket"], row["valid"], row["utilization_sum"],
                 row["interference_sum"], row["noise_sum"])
                for ident in sorted({r.radio_id for r in samples})
                for row in store.history(ident, MIDNIGHT, MIDNIGHT + 86400, resolution)
            ]
            self.assertEqual(actual, [(rid, at, n, u, i, nf) for rid, at, _, n, u, i, nf, _ in expected])

    def test_durable_staging_and_rf_commit_recover_exact_trace(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        first, staged, next_hour, unacknowledged, last = map(_frame, range(-2, 3))
        samples = first + staged + next_hour + unacknowledged + last
        expected = {(r.radio_id, r.observed_at): r for r in samples}
        self.assertEqual(len(expected), 10)

        with _open(root) as store:
            self.assertEqual(store.save_cycle(first), 2)
            with patch.object(store, "recover", side_effect=InterruptedError("after staging")):
                with self.assertRaisesRegex(InterruptedError, "after staging"):
                    store.save_cycle(staged)
            self.assertEqual(store.pending_count(), 2)
            self.assert_latest(store, first)
            before = dict(_raw(store.root))
            self.assertCountEqual(before.values(), first)

        with _open(root) as store:
            self.assertEqual(store.recover(), 2)
            self.assertEqual(store.pending_count(), 0)
            delayed = dict(_raw(store.root)).keys() - before.keys()
            self.assertEqual(delayed, {(r.radio_id, r.observed_at) for r in staged})
            self.assert_latest(store, staged)
            self.assertEqual(store.save_cycle(next_hour), 2)
            ingest = store.on_radio_recovered

            def interrupt_after_rf(rows):
                ingest(rows)
                raise InterruptedError("after RF commit")

            store.on_radio_recovered = interrupt_after_rf
            with self.assertRaisesRegex(InterruptedError, "after RF commit"):
                store.save_cycle(unacknowledged)
            self.assertEqual(store.pending_count(), 2)
            self.assert_latest(store, next_hour)
            committed = _rf_buckets(store.root)

        with _open(root) as store:
            self.assertEqual(store.recover(), 2)
            self.assertEqual(_rf_buckets(store.root), committed)
            self.assert_latest(store, unacknowledged)
            self.assertEqual(store.save_cycle(last), 2)
            self.assertCountEqual(_raw(store.root), expected.items())
            self.assertEqual(store.aggregate_day(DAY, MIDNIGHT + 86400), {"5m": 10, "1h": 10})
            self.assert_buckets(store, samples)
            self.assert_latest(store, last)
            self.assertEqual(store.save_cycle(reversed(samples)), 0)
            with self.assertRaisesRegex(ValueError, "conflicting sample"):
                store.save_cycle([replace(staged[0], utilization=99)])
            self.assertEqual(store.recover(), 0)
            self.assert_latest(store, last)
            self.assert_buckets(store, samples)
            raw = _raw(store.root)
            keys = Counter(key for key, _ in raw)
            self.assertEqual({
                "delayed": len(delayed),
                "missing": len(expected.keys() - keys.keys()),
                "unexpected": len(keys.keys() - expected.keys()),
                "duplicates": sum(n - 1 for n in keys.values()),
                "pending": store.pending_count(),
            }, {"delayed": 2, "missing": 0, "unexpected": 0, "duplicates": 0, "pending": 0})
            self.assertEqual(dict(raw), expected)
