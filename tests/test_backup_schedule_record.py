"""A persisted automatic backup claim must not be replaced by old settings."""
import unittest
from dataclasses import replace
from awqm import backup_schedule as schedule
from test_backup_schedule_calendar import at


class BackupScheduleRecordTests(unittest.TestCase):
    def test_default_legacy_state_stays_off(self):
        record = schedule.BackupScheduleRecord()
        self.assertFalse(record.policy.enabled)
        self.assertEqual(record.policy.hours, 6)
        self.assertEqual(schedule.decode_record(record.encode()), record)
        with self.assertRaises(ValueError):
            schedule.decode_record(b'{"last_core_backup":123,"automatic_backup":true}')

    def test_claim_is_bound_to_current_enabled_policy_and_survives_restart(self):
        original = schedule.BackupScheduleRecord()
        policy = schedule.BackupSchedule(enabled=True, enabled_at=at(22,8), anchor_minutes=480)
        enabled = original.change(policy, approved=True)
        self.assertIsNone(enabled.reserve(at(22,13,59)))
        reserved = enabled.reserve(at(22,14))
        self.assertEqual(reserved.last_claimed, at(22,14))
        restored = schedule.decode_record(reserved.encode())
        self.assertIsNone(restored.reserve(at(22,14)))
        self.assertIsNone(restored.reserve(at(22,13)))
        self.assertEqual(restored.reserve(at(22,20)).last_claimed, at(22,20))
        self.assertIsNone(restored.change(schedule.BackupSchedule(), approved=True).reserve(at(23,20)))

    def test_policy_changes_require_explicit_approval_and_cannot_reset_claim(self):
        policy = schedule.BackupSchedule(enabled=True, enabled_at=at(22,8), anchor_minutes=480)
        base = schedule.BackupScheduleRecord()
        for approval in (False, None, 1):
            with self.assertRaises(ValueError):
                base.change(policy, approved=approval)
        current = base.change(policy, approved=True).reserve(at(22,14))
        self.assertEqual(current.change(policy, approved=True), current)
        with self.assertRaises(ValueError):
            current.change(replace(policy, hours=3), approved=True)
        disabled = schedule.decode_record(current.change(schedule.BackupSchedule(), approved=True).encode())
        with self.assertRaises(ValueError):
            disabled.change(policy, approved=True)
        with self.assertRaises(ValueError):
            schedule.BackupScheduleRecord(policy, last_claimed=at(22,14,1))
        with self.assertRaises(ValueError):
            schedule.BackupScheduleRecord(last_claimed=at(22,14))

    def test_corrupt_duplicate_claim_record_is_not_admitted(self):
        base = schedule.BackupScheduleRecord()
        encoded = base.encode()
        malformed = (encoded.replace(b'"last_claimed":null',b'"last_claimed":null,"last_claimed":null'),
                     encoded.replace(b'"enabled":false', b'"enabled":true'),
                     encoded.replace(b'"hours":6',b'"hours":true'))
        for payload in malformed:
            with self.assertRaises(ValueError):
                schedule.decode_record(payload)
