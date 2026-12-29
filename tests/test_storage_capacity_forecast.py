from datetime import date, timedelta
import unittest

from awqm.storage_capacity import DailyGrowth, capacity_forecast, stop_floor_bytes


GB = 10**9
DAY = date(2026,12,22)


class CapacityForecast(unittest.TestCase):
    def rows(self, gains):
        return tuple(DailyGrowth(DAY-timedelta(days=n),value,"current")
                     for n,value in enumerate(gains,1))

    def test_stop_and_exhaustion_are_not_the_same_date(self):
        result=capacity_forecast(1000*GB,120*GB,self.rows([10*GB]*7),today=DAY,epoch="current")
        self.assertEqual((result.stop_after_days,result.full_after_days,result.samples),(11.5,12,7))
        self.assertEqual((result.stop_on,result.full_on),(DAY+timedelta(days=11),DAY+timedelta(days=12)))
        self.assertEqual(result.stop_below_bytes,5*GB)

    def test_insufficient_nonpositive_and_invalid_disk_are_distinct(self):
        for free, rows, expected in (
            (120*GB,self.rows([10*GB]*2),"insufficient_samples"),
            (120*GB,self.rows([4*GB,-2*GB,-2*GB]),"no_positive_growth"),
            (1001*GB,self.rows([10*GB]*7),"disk_unavailable")):
            with self.subTest(expected=expected):
                result=capacity_forecast(1000*GB,free,rows,today=DAY,epoch="current")
                self.assertEqual(result.reason,expected)
                self.assertIsNone(result.full_on)
                self.assertIsNone(result.stop_on)

    def test_reset_era_conflicting_duplicate_incomplete_and_future_not_reused(self):
        rows=(DailyGrowth(DAY-timedelta(days=1),2*GB,"old"),
              DailyGrowth(DAY-timedelta(days=3),3*GB,"current"),
              DailyGrowth(DAY-timedelta(days=3),4*GB,"current"),
              DailyGrowth(DAY-timedelta(days=4),10*GB,"current",complete=False),
              DailyGrowth(DAY-timedelta(days=5),5*GB,"current"),
              DailyGrowth(DAY+timedelta(days=1),10*GB,"current"),
              DailyGrowth(DAY-timedelta(days=8),10*GB,"current"))
        report=capacity_forecast(200*GB,60*GB,rows,today=DAY,epoch="current")
        self.assertEqual((report.samples,report.reason),(1,"insufficient_samples"))

    def test_absolute_or_percentage_at_limit_and_invalid_policy(self):
        self.assertEqual(stop_floor_bytes(30*GB,7),5*GB)
        self.assertEqual(stop_floor_bytes(1000*GB,7),70*GB)
        result=capacity_forecast(30*GB,5*GB,self.rows([GB]*3),today=DAY,epoch="current")
        self.assertEqual(result.stop_after_days,0)
        self.assertEqual(result.full_after_days,5)
        for invalid in (True,0,6,None):
            with self.assertRaises(ValueError):
                stop_floor_bytes(100*GB,invalid)
