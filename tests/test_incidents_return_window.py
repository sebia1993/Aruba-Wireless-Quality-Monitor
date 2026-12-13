"""An away window counts formally recorded policy risks by first observation."""
import json
import tempfile
import unittest

from awqm.incidents import Incidents
from awqm.storage import Store


def seed_return_window(store, start):
    data = [
        ("1", "OLD-ONGOING", "WLC-1", start - 2, start + 2),
        ("2", "NEW-AT-START", "WLC-1", start, start + 3),
        ("3", "NEW-LATER", "WLC-1", start + 2, start + 3),
        ("4", "NEW-OTHER-WLC", "WLC-2", start + 2, start + 3),
        ("5", "AT-EXCLUSIVE-END", "WLC-1", start + 10, start + 10),
    ]
    evidence = json.dumps({"candidates": [], "service_impact": "unverified"})
    inc = Incidents(store)
    with inc.transaction() as db:
        db.executemany(
            """INSERT INTO rf_incidents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(key * 32, "synthetic-" + key, "test", name, wlc, "5GHz", first, last,
              None, None, "DETECTED", 1, evidence) for key, name, wlc, first, last in data],
        )
    return inc


class IncidentReturnWindowTests(unittest.TestCase):
    def test_counts_only_first_occurrences_in_scoped_half_open_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            inc = seed_return_window(Store(tmp, mode="diagnostic"), 100)
            regular = inc.list(start=100, end=110, size=1, controller="WLC-1")
            self.assertEqual(regular["total"], 3)
            scoped = inc.list(start=100, end=110, size=1, controller="WLC-1", new_only=True)
            self.assertEqual(scoped["total"], 2)
            self.assertEqual(scoped["rows"][0]["ap_name"], "NEW-AT-START")
            self.assertEqual(inc.list(start=100, end=110, new_only=True)["total"], 3)
            with self.assertRaises(ValueError):
                inc.list(start=0, end=86401, new_only=True)
