from datetime import datetime, timezone, timedelta
import unittest

from awqm.backup_schedule import BackupSchedule, schedule_window

KST=timezone(timedelta(hours=9))


def at(day,hour,minute=0):
    return int(datetime(2026,12,day,hour,minute,tzinfo=KST).timestamp())


class BackupScheduleCalendar(unittest.TestCase):
    def test_off_and_legacy_success_do_not_implicitly_enable(self):
        cfg=BackupSchedule()
        self.assertEqual((cfg.enabled,cfg.hours),(False,6))
        for stamp in (None,0,at(22,0)):
            self.assertEqual(schedule_window(cfg,at(22,8),last_claimed=stamp),(None,None))

    def test_six_hour_cycle_and_only_latest_after_resume(self):
        cfg=BackupSchedule(enabled=True, enabled_at=at(22,8),anchor_minutes=8*60)
        self.assertEqual(schedule_window(cfg,at(22,13,59)),(None,at(22,14)))
        self.assertEqual(schedule_window(cfg,at(22,14)),(at(22,14),at(22,20)))
        self.assertEqual(schedule_window(cfg,at(24,23)),(at(24,20),at(25,2)))
        self.assertEqual(schedule_window(cfg,at(24,23),last_claimed=at(24,20)),(None,at(25,2)))

    def test_hourly_daily_and_weekly_kst_limits(self):
        hourly=BackupSchedule(enabled=True,enabled_at=at(22,8),hours=1,anchor_minutes=8*60+30)
        self.assertEqual(schedule_window(hourly,at(22,10)),(at(22,9,30),at(22,10,30)))
        day=BackupSchedule(enabled=True,enabled_at=at(22,9),mode="daily",hours=24,anchor_minutes=8*60)
        self.assertEqual(schedule_window(day,at(23,8)),(at(23,8),at(24,8)))
        # Dec 22 is Tuesday; configured Thursday is Dec 24.
        week=BackupSchedule(enabled=True,enabled_at=at(22,8),mode="weekly",weekday=3,anchor_minutes=9*60)
        self.assertEqual(schedule_window(week,at(24,8)),(None,at(24,9)))
        self.assertEqual(schedule_window(week,at(24,9)),(at(24,9),at(31,9)))

    def test_malformed_schedule_and_future_claims_cannot_enable_retries(self):
        for change in ({"enabled":1},{"enabled":True},{"hours":0},{"hours":25},
                       {"weekday":7},{"mode":"none"},{"anchor_minutes":True}):
            with self.assertRaises(ValueError):
                BackupSchedule(**change)
        cfg=BackupSchedule(enabled=True,enabled_at=at(22,8))
        self.assertEqual(schedule_window(cfg,at(22,12),last_claimed=at(23,0)),(None,at(23,6)))
        with self.assertRaises(ValueError):
            schedule_window(cfg,at(22,12),last_claimed=True)
