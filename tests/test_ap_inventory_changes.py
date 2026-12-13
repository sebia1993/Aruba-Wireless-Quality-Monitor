"""Synthetic AP inventory membership evidence; no device connections."""
import unittest

from awqm.ap_stability import APInventoryChanges


A = "02:00:00:00:00:01"
B = "02:00:00:00:00:02"


def rows(*ids):
    return [{"mac": identity, "name": f"synthetic-{i}"} for i, identity in enumerate(ids)]


def evidence(n, **overrides):
    stage = {"parsed_record_count": n, "dropped_row_count": 0, "batch_complete": True}
    for key in tuple(stage):
        if key in overrides:
            stage[key] = overrides.pop(key)
    return {
        "parser_contract": "aos8_database_long_v2", "primary_footer_count": 1,
        "declared_row_count": n, "structure": {"stage2": stage}, **overrides,
    }


class APInventoryChangeTests(unittest.TestCase):
    def test_counts_membership_and_not_names_or_row_order(self):
        t = APInventoryChanges()
        t.accept(rows(A, B), evidence(2), 0)
        self.assertIsNone(t.delta(0))
        t.accept(rows(B, A), evidence(2), 90)
        self.assertEqual(t.delta(90), (0, 0))
        t.accept(rows(B, "02:00:00:00:00:03"), evidence(2), 180)
        self.assertEqual(t.delta(180), (1, 1))
        self.assertIsNone(t.delta(180 + 1801))

    def test_uses_real_parser_evidence_for_counted_empty_inventory(self):
        from awqm.aos8 import inventory
        from awqm.cli_response import synthetic_context
        from test_aos8 import table

        t = APInventoryChanges()
        fields = ["Name", "IP Address", "Status", "Wired MAC Address"]
        for stamp, data in ((0, [["lab", "192.0.2.10", "Up", A]]), (120, [])):
            ctx = synthetic_context("show ap database long")
            content = table("AP Database", fields, data, f"Total APs:{len(data)}")
            t.accept(inventory(content, context=ctx), ctx.diagnostics.to_dict(), stamp)
        self.assertEqual(t.delta(120), (0, 1))

    def test_only_explicit_complete_zero_can_prove_removal(self):
        t = APInventoryChanges()
        t.accept(rows(A), evidence(1), 0)
        t.accept([], evidence(0, primary_footer_count=0), 60)
        self.assertIsNone(t.delta(60))
        t.accept(rows(A), evidence(1), 120)
        self.assertIsNone(t.delta(120))
        t.accept([], evidence(0), 180)
        self.assertEqual(t.delta(180), (0, 1))
        t.accept(rows(A), evidence(1), 240)
        self.assertEqual(t.delta(240), (1, 0))

    def test_ambiguous_or_partial_input_breaks_continuity(self):
        for source, info in (
            (rows(A, A), evidence(2)), (rows(A, None), evidence(2)),
            (rows(A), evidence(2, parsed_record_count=1, dropped_row_count=1)),
            (rows(A), evidence(1, parser_contract="aos8_database_base_v2")),
            (rows(A), evidence(True)), (rows(A), evidence(1, primary_footer_count=2)),
            (rows(A), None),
        ):
            with self.subTest(info=info, source=source):
                t = APInventoryChanges()
                t.accept(rows(A, B), evidence(2), 0)
                t.accept(source, info, 100)
                self.assertIsNone(t.delta(100))
                t.accept(rows(A), evidence(1), 200)
                self.assertIsNone(t.delta(200))

    def test_reset_time_gap_and_out_of_order_input(self):
        t = APInventoryChanges()
        t.accept(rows(A), evidence(1), 100)
        t.accept(rows(A, B), evidence(2), 200)
        t.accept(rows(B), evidence(1), 199)
        self.assertEqual(t.delta(201), (1, 0))
        t.reset()
        t.accept(rows(A), evidence(1), 199)
        self.assertIsNone(t.delta(202))
        t.accept(rows(B), evidence(1), 300)
        self.assertIsNone(t.delta(300))
        t.accept(rows(A), evidence(1), 2101)
        self.assertIsNone(t.delta(2101))
