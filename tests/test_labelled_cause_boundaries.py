"""Additional T04 labelled combinations at the validated measurement boundary."""
import unittest

from awqm.cause_candidates import evaluate_rf07, evaluate_rf08


class LabelledCauseBoundaryTests(unittest.TestCase):
    def test_interference_and_counter_evidence(self):
        risk = dict(radio_id="r1", observed_at=1000, status="PERSISTENT")
        rf = dict(radio_id="r1", observed_at=1030, overlap_ratio=.8, epoch_valid=True,
                  field_validated=True, neighbor_checked=True, wifi_neighbor_explained=False)
        rf_cases = (
            ({"interference": 30}, "RF07"), ({"noise": -79}, "RF07"),
            ({"noise": -80, "interference": 29}, "UNKNOWN"),
            ({"interference": 100}, "RF07"), ({"interference": 101}, "UNKNOWN"),
            ({"interference": float("inf")}, "UNKNOWN"), ({"noise": 1}, "UNKNOWN"),
            ({"noise": float("inf")}, "UNKNOWN"), ({"noise": -78, "observed_at": 1031}, "UNKNOWN"),
            ({"interference": 80, "neighbor_truncated": True}, "UNKNOWN"),
            ({"noise": -75, "wifi_neighbor_explained": True}, "UNKNOWN"),
            ({"noise": -75, "overlap_ratio": .799}, "UNKNOWN"),
        )
        for changes, label in rf_cases:
            with self.subTest(domain="RF07", changes=changes):
                self.assertEqual(evaluate_rf07(dict(rf, **changes), risk)["code"], label)

        prev = dict(radio_id="r1", observed_at=940, epoch="ep", source="d03",
                    counter_verified=True, mgmt_frames=100)
        curr = dict(prev, observed_at=1000, overlap_ratio=.8, mgmt_frames=801, excessive_confirmed=True)
        counter_cases = (
            ({}, {}, "RF08"), ({}, {"mgmt_frames": 100}, "UNKNOWN"),
            ({}, {"mgmt_frames": 0}, "UNKNOWN"), ({}, {"epoch":"changed"}, "UNKNOWN"),
            ({"source": None}, {"source": None}, "UNKNOWN"),
            ({"approval_valid": False}, {}, "UNKNOWN"),
            ({"radio_id":"r2"}, {}, "UNKNOWN"), ({}, {"overlap_ratio": .799}, "UNKNOWN"),
        )
        for before, after, label in counter_cases:
            with self.subTest(domain="RF08", before=before, after=after):
                self.assertEqual(evaluate_rf08(dict(prev, **before), dict(curr, **after), risk)["code"], label)
