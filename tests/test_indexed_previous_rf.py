import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from awqm.model import Radio
from awqm.storage import Store, day_start

MIDNIGHT = day_start("20261213")


def radio(at, ident="radio:0", owner="fixture-a"):
    return Radio(ident, "ap-fixture", "Fixture", owner, "5GHz", 44, at, 30,
                 3, -95, 2, source="aos8-cli-unvalidated", epoch="fixture-epoch")


class IndexedPreviousRf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.addCleanup(self.store.close)

    def test_exact_kst_partitions_and_radio_owner(self):
        self.store.save_batch([
            radio(MIDNIGHT-901), radio(MIDNIGHT-900), radio(MIDNIGHT-1, owner="fixture-b"),
            radio(MIDNIGHT, "radio:other"), radio(MIDNIGHT+1), radio(MIDNIGHT+901),
            radio(MIDNIGHT-86400-1),
        ])
        opened = []
        original = self.store._open_conn

        def track(path, **kwargs):
            opened.append((path.name, kwargs))
            return original(path, **kwargs)

        with patch.object(self.store, "_open_conn", side_effect=track), patch.object(
            Path, "glob", side_effect=AssertionError("do not enumerate raw partitions"),
        ):
            rows, bounded = self.store.rf_reference_rows(
                "radio:0", "fixture-a", MIDNIGHT-900, MIDNIGHT+901
            )
        self.assertFalse(bounded)
        self.assertEqual([r["observed_at"] for r in rows], [MIDNIGHT-900, MIDNIGHT+1])
        self.assertEqual([name for name, _ in opened], ["radio_20261212.db", "radio_20261213.db"])
        self.assertTrue(all(opts == {"read_only": True, "read_timeout_ms": 150} for _, opts in opened))

    def test_exact_stamp_and_no_missing_partition_creation(self):
        self.store.save(radio(MIDNIGHT))
        self.assertEqual(len(self.store.rf_reference_rows("radio:0", "fixture-a", MIDNIGHT, MIDNIGHT+1)[0]), 1)
        self.assertEqual(self.store.rf_reference_rows("radio:0", "fixture-a", MIDNIGHT-1, MIDNIGHT), ([], False))
        self.assertFalse((self.store.root/"radio_20261212.db").exists())
        for start, end in ((True, 2), (MIDNIGHT, MIDNIGHT-1), (MIDNIGHT, MIDNIGHT+1802)):
            with self.assertRaises(ValueError):
                self.store.rf_reference_rows("radio:0", "fixture-a", start, end)

    def test_cap_counts_all_indexed_rows_even_if_owner_differs(self):
        self.store.save_batch([radio(MIDNIGHT+i, owner="fixture-b") for i in range(240)])
        self.assertEqual(self.store.rf_reference_rows("radio:0", "fixture-a", MIDNIGHT, MIDNIGHT+241), ([], False))
        self.store.save(radio(MIDNIGHT+240))
        self.assertEqual(self.store.rf_reference_rows("radio:0", "fixture-a", MIDNIGHT, MIDNIGHT+241), ([], True))
