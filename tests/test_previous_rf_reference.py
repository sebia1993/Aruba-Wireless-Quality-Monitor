"""Only nearest source- and context-matched RF observations are compared."""
import unittest

from awqm.previous_rf_reference import compare_previous_rf


class PreviousRFReferenceTests(unittest.TestCase):
    AT = 1797178800
    TARGET = AT - 86400

    def row(self, at, **fields):
        return {"observed_at":at,"controller":"WLC-1","radio_id":"PRIVATE-AP:0","band":"5GHz",
                "channel":36,"source":"aos8-cli-unvalidated","epoch":"private-generation",
                "complete":True,"utilization":0,"interference":8.5,"noise":-96,**fields}

    def test_later_equal_distance_does_not_win_and_no_identity_returned(self):
        current=self.row(self.AT,utilization=12.2,noise=-94.5)
        r=compare_previous_rf(current,[
            self.row(self.TARGET+4,utilization=80),
            self.row(self.TARGET-4),
            self.row(self.TARGET,controller="WLC-2"),
            self.row(self.TARGET,epoch="other"),
            self.row(self.TARGET,channel=40),
            self.row(self.TARGET,source="other"),
        ])
        self.assertEqual(r["status"],"observed")
        self.assertEqual(r["baseline_at"],self.TARGET-4)
        self.assertEqual(r["metrics"],{
            "utilization":{"current":12.2,"previous":0.0,"delta":12.2},
            "interference":{"current":8.5,"previous":8.5,"delta":0.0},
            "noise":{"current":-94.5,"previous":-96.0,"delta":1.5},
        })
        self.assertNotIn("PRIVATE",str(r))
        self.assertNotIn("generation",str(r))

    def test_nearest_exact_tolerance_no_invalid_partial_and_no_row_scan_over_limit(self):
        current=self.row(self.AT)
        self.assertEqual(compare_previous_rf(current,[self.row(self.TARGET+900)])["baseline_at"],self.TARGET+900)
        for rows in ([self.row(self.TARGET+901)],[self.row(self.TARGET,noise=None)],
                     [self.row(self.TARGET,complete=False)], [self.row(self.TARGET,radio_id="OTHER")]):
            self.assertEqual(compare_previous_rf(current,rows)["status"],"no_comparable_observation")
        self.assertEqual(compare_previous_rf(current,[self.row(self.TARGET)]*241)["status"],"bounded")
        self.assertEqual(compare_previous_rf(self.row(self.AT,epoch=""),[])["status"],"current_unavailable")

    def test_friday_matches_only_when_weekday_option_is_on(self):
        friday=self.AT-3*86400
        history=[self.row(friday,utilization=5)]
        self.assertEqual(compare_previous_rf(self.row(self.AT),history)["status"],"no_comparable_observation")
        self.assertEqual(compare_previous_rf(self.row(self.AT),history,previous_weekday=True)["baseline_at"],friday)
