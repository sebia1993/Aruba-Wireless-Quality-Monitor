import unittest

from awqm.storage import day_start
from awqm.weekly_rf_comparison import compare_weekly_rf, weekly_comparison_windows

MONDAY = day_start("20261214")
WEEK = 7*86400
HOUR = 3600
PREVIOUS = MONDAY-WEEK


class WeeklyRfComparisonTests(unittest.TestCase):
    def test_kst_monday_and_last_closed_hour(self):
        self.assertEqual(weekly_comparison_windows(MONDAY), ((MONDAY,MONDAY),(PREVIOUS,PREVIOUS)))
        self.assertEqual(weekly_comparison_windows(MONDAY+2*HOUR+59),
                         ((MONDAY,MONDAY+2*HOUR),(PREVIOUS,PREVIOUS+2*HOUR)))
        self.assertEqual(compare_weekly_rf(MONDAY,(),())["status"],"no_elapsed_hours")
        sunday_start=MONDAY+6*86400
        end=sunday_start+23*HOUR
        self.assertEqual(weekly_comparison_windows(end+HOUR-1)[0],(MONDAY,end))

    def test_equal_coverage_and_negative_change(self):
        result=compare_weekly_rf(MONDAY+2*HOUR+31,
                                [(MONDAY,600,180),(MONDAY+HOUR,600,60)],
                                [(PREVIOUS,600,360),(PREVIOUS+HOUR,600,120)])
        self.assertEqual(result["status"],"compared")
        self.assertEqual(result["change_percent"],-50.0)
        self.assertEqual(result["delta_radio_seconds"],-240)
        self.assertEqual(result["current"]["observed_radio_seconds"],1200)
        self.assertEqual(result["previous"]["congested_radio_seconds"],480)
        self.assertEqual(result["coverage"]["matched_hours"],2)

    def test_missing_and_withheld_periods_not_zero(self):
        result=compare_weekly_rf(MONDAY+3*HOUR,
                [(MONDAY,300,30),(MONDAY+HOUR,300,60),(MONDAY+2*HOUR,None,None)],
                [(PREVIOUS,300,20),(PREVIOUS+2*HOUR,300,50)])
        self.assertEqual(result["status"],"partial_coverage")
        self.assertEqual(result["coverage"],{"eligible_hours":3,"matched_hours":1,
                         "unequal_hours":0,"unknown_hours":1,"withheld_hours":1})
        self.assertEqual(result["current"]["congested_radio_seconds"],30)
        self.assertEqual(result["previous"]["congested_radio_seconds"],20)
        self.assertIsNone(result["delta_radio_seconds"])
        self.assertIsNone(result["change_percent"])

    def test_different_hourly_coverage_is_not_equivalent_even_when_totals_match(self):
        result=compare_weekly_rf(MONDAY+2*HOUR,
                [(MONDAY,500,75),(MONDAY+HOUR,100,10)],[(PREVIOUS,100,50),(PREVIOUS+HOUR,500,250)])
        self.assertEqual(result["status"],"unequal_coverage")
        self.assertEqual(result["coverage"]["unequal_hours"],2)
        self.assertIsNone(result["change_percent"])

    def test_zero_prior_and_true_zero_change(self):
        result=compare_weekly_rf(MONDAY+HOUR,[(MONDAY,600,100)],[(PREVIOUS,600,0)])
        self.assertEqual((result["status"],result["delta_radio_seconds"],result["change_percent"]),
                         ("zero_baseline",100,None))
        result=compare_weekly_rf(MONDAY+HOUR,[(MONDAY,600,0)],[(PREVIOUS,600,30)])
        self.assertEqual((result["status"],result["change_percent"]),("compared",-100.0))

    def test_business_hours_include_9_exclude_18(self):
        elapsed=19*HOUR
        slots=tuple(range(7,18))
        cur=[(MONDAY+h*HOUR,60,30 if 8<=h<17 else 60) for h in slots]
        prev=[(PREVIOUS+h*HOUR,60,15 if 8<=h<17 else 1) for h in slots]
        result=compare_weekly_rf(MONDAY+elapsed,cur,prev,business_hours=True)
        self.assertEqual((result["coverage"]["eligible_hours"],result["change_percent"]),(9,100.0))
        early=compare_weekly_rf(MONDAY+8*HOUR,(),(),business_hours=True)
        self.assertEqual(early["status"],"no_eligible_hours")

    def test_unaligned_future_and_duplicate(self):
        now=MONDAY+HOUR
        for row in ((MONDAY+HOUR,60,30),(MONDAY+1,60,30),(PREVIOUS,60,30)):
            with self.assertRaises(ValueError):
                compare_weekly_rf(now,[row],[])
        result=compare_weekly_rf(now,[(MONDAY,60,30),(MONDAY,60,30)],[(PREVIOUS,60,30)])
        self.assertEqual((result["status"],result["coverage"]["withheld_hours"]),("partial_coverage",1))
        self.assertIsNone(result["current"]["congested_radio_seconds"])
