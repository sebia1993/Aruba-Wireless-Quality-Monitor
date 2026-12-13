import unittest
from types import SimpleNamespace as NS

from awqm.overview_inventory import OverviewInventory
from awqm.worker import Reading


class OverviewInventoryTests(unittest.TestCase):
    @staticmethod
    def worker(rows, at=100):
        command = "show ap database long"
        diagnostics = {"parser_contract": "aos8_database_long_v2", "primary_footer_count": 1,
            "declared_row_count": len(rows), "structure": {"stage2": {"batch_complete": True,
                "parsed_record_count": len(rows), "dropped_row_count": 0}}}
        read = Reading(command, "success", at, rows, generation=2, diagnostics=diagnostics)
        return NS(latest={command: read}, outcomes={command: read}, generation=2, session=object(),
                  blocked=False, maintenance_requested=False, schedule=NS(paused=False))

    @staticmethod
    def row(i, status, model="535"):
        return {"mac": f"02:00:00:00:00:{i:02x}", "status": status, "model": model}

    def test_scope_dedup_conflicts_and_known_wips(self):
        v = OverviewInventory()
        workers = {"a": self.worker([self.row(1,"Up 2d:5h"), self.row(2,"Down"), self.row(3,"Up", "505")]),
                   "b": self.worker([self.row(1,"Up"), self.row(2,"Up"), self.row(4,"Down"), self.row(3,"Down")])}
        v.refresh(workers, 110)
        self.assertEqual(v.read({"a","b"}, 112), {"total":3,"up":1,"down":1,"unknown":1,"observed_at":100})
        self.assertEqual(v.read({"a"}, 112), {"total":2,"up":1,"down":1,"unknown":0,"observed_at":100})
        self.assertIsNone(v.read({"a","b","missing"},112))
        self.assertIsNone(v.read({"a"},761))

    def test_partial_failed_cached_future_or_unaligned_inventory_is_not_zero(self):
        v = OverviewInventory()
        commands = "show ap database long"
        a, b = self.worker([], 100), self.worker([], 141)
        v.refresh({"a":a,"b":b},150)
        self.assertEqual(v.read({"a"},150)["total"],0)
        self.assertIsNone(v.read({"a","b"},150))
        a.outcomes[commands] = Reading(commands,"partial",150)
        v.refresh({"a":a,"b":b},150)
        self.assertIsNone(v.read({"a"},150))
        v.refresh({"b":b},140)
        self.assertIsNone(v.read({"b"},140))
        a = self.worker([self.row(1,"Up"),self.row(1,"Up")])
        v.refresh({"a":a},150)
        self.assertIsNone(v.read({"a"},150))
