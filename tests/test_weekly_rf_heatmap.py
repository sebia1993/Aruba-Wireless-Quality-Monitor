"""Fixed KST weekday/hour grid; missing, clipped and measured zero differ."""
import unittest

from awqm.storage import day_start
from awqm.weekly_rf_heatmap import weekly_heatmap, weekly_heatmap_window

DAY = 86400
HOUR = 3600
FRIDAY = day_start("20261211")
SUNDAY = FRIDAY+2*DAY


class WeeklyRfHeatmapTests(unittest.TestCase):
    def test_trailing_seven_closed_kst_days_in_monday_first_grid(self):
        now = SUNDAY+15*HOUR
        start, end = weekly_heatmap_window(now)
        self.assertEqual((start,end),(SUNDAY-7*DAY,SUNDAY))
        morning = FRIDAY+9*HOUR
        grid = weekly_heatmap(now, [(morning, 240, 60)])
        self.assertEqual([d["weekday"] for d in grid["days"]], list(range(7)))
        self.assertEqual(len(grid["days"]), 7)
        self.assertTrue(all(len(day["hours"])==24 for day in grid["days"]))
        self.assertEqual(grid["days"][6]["day_start"], start)  # Sunday from prior week.
        cell = grid["days"][4]["hours"][9]
        self.assertEqual(cell, {"at":morning,"state":"observed","observed_radio_seconds":240,
                                "congested_radio_seconds":60,"congested_percent":25.0})
        self.assertEqual(grid["coverage"], {"eligible_hours":168,"observed_hours":1,"unknown_hours":167,"withheld_hours":0})

    def test_confirmed_zero_not_missing_and_no_seconds_not_zero(self):
        now = SUNDAY
        base = FRIDAY+10*HOUR
        grid = weekly_heatmap(now, [(base, 3810, 0),(base+HOUR, 0, 0)])
        hrs=grid["days"][4]["hours"]
        self.assertEqual(hrs[10]["congested_percent"],0)
        for hour in (11,12):
            self.assertEqual(hrs[hour]["state"],"unknown")
            self.assertIsNone(hrs[hour]["congested_percent"])

    def test_business_hours_filtered_kst_and_hours_do_not_cross_day(self):
        rows = [(FRIDAY+hour*HOUR, 9, 2) for hour in (8,9,17,18)]
        rows += [(FRIDAY+DAY+10*HOUR, 3601, 90)]
        grid = weekly_heatmap(SUNDAY, rows, business_hours=True)
        hours=grid["days"][4]["hours"]
        self.assertEqual([hours[hr]["state"] for hr in (8,9,17,18)],
                         ["excluded","observed","observed","excluded"])
        self.assertEqual(hours[9]["congested_percent"],22.2)
        self.assertEqual(grid["days"][5]["hours"][10]["state"],"excluded")
        self.assertEqual(grid["coverage"]["eligible_hours"],45)

    def test_inconsistent_and_capacity_fail_closed(self):
        base=FRIDAY+9*HOUR
        hrs = weekly_heatmap(SUNDAY, [(base,20,10),(base,20,10),
                   (base+HOUR,10,11),(base+2*HOUR,True,0),(base+3*HOUR,None,None)])["days"][4]["hours"]
        for hr in (9,10,11,12):
            self.assertEqual(hrs[hr]["state"],"withheld")
            self.assertIsNone(hrs[hr]["observed_radio_seconds"])

    def test_refuse_unaligned_or_unbounded_reads(self):
        for rows in ([(FRIDAY+1,20,1)], [(SUNDAY,20,1)], [(True,20,1)],
                     [(FRIDAY,1,0)]*169):
            with self.assertRaises(ValueError):
                weekly_heatmap(SUNDAY, rows)
        with self.assertRaises(ValueError):
            weekly_heatmap(True, ())
        with self.assertRaises(ValueError):
            weekly_heatmap_window(7*DAY)
