from dataclasses import replace
import unittest

from awqm.ap_client_usage import client_usage
from awqm.ap_detail_evidence import AP, Sample, traffic_report


class ClientUsageTests(unittest.TestCase):
    def test_uncalibrated_large_counter_and_zero_vs_missing(self):
        ap = AP("group", "ap")
        baseline = 2**63 + 123
        deltas = [(48_000_000, 1_200_000)] * 5 + [(0, 0), (None, 1), (1, None)]

        for seconds, factor, expected_bytes in ((60, 1, "49200000"), (120, 2, "98400000")):
            with self.subTest(seconds=seconds):
                samples = [
                    Sample(
                        ap, "radio", "bss", f"fixture-device-{device}", "session", "source", at,
                        None if down is None else baseline + scale * down,
                        None if up is None else baseline + scale * up,
                        ap_byte_counters=True,
                    )
                    for device, (down, up) in enumerate(deltas)
                    for at, scale in ((100, 0), (100 + seconds, factor))
                ]

                def project(rows):
                    return client_usage(traffic_report(rows, ap, 100, 100 + seconds, max_gap=180))

                view = project(samples)
                self.assertEqual((view["visible"], view["measured"]), (8, 6))
                self.assertEqual(
                    [(row["bytes"], row["average_mbps"], row["seconds"]) for row in view["rows"]],
                    [(expected_bytes, 6.56, seconds)] * 5
                    + [("0", 0, seconds), (None, None, None), (None, None, None)],
                )
                self.assertNotIn("fixture-device-", repr(view))
                self.assertNotIn("down", repr(view))

                absent = project(replace(sample, down=None, up=None) for sample in samples)
                self.assertEqual((absent["visible"], absent["measured"]), (8, 0))
                self.assertTrue(all(row["bytes"] is None for row in absent["rows"]))
