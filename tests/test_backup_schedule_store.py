"""Only a durable, authorized reservation can dispatch a scheduled backup."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from awqm import backup_schedule as schedule
from test_backup_schedule_calendar import at


class ScheduleStoreTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.path=self.root/'config'/'backup-schedule.json'
        self.policy=schedule.BackupSchedule(enabled=True,enabled_at=at(22,8),anchor_minutes=480)
        self.allowed=lambda:True

    def test_initial_off_and_only_explicit_configure_then_durable_reserve(self):
        store=schedule.BackupScheduleStore(self.root)
        prior=store.read()
        self.assertFalse(prior.policy.enabled)
        self.assertIsNone(store.reserve(at(22,14),authorized=self.allowed))
        self.assertFalse(self.path.exists())
        with self.assertRaises(ValueError):store.configure(prior,self.policy,authorized=lambda:False)
        self.assertFalse(self.path.exists())
        enabled=store.configure(prior,self.policy,authorized=self.allowed)
        self.assertEqual(schedule.BackupScheduleStore(self.root).read(),enabled)
        with self.assertRaises(ValueError):store.configure(prior,schedule.BackupSchedule(),authorized=self.allowed)
        reserved=store.reserve(at(22,14),authorized=self.allowed)
        self.assertEqual(reserved.last_claimed,at(22,14))
        restart=schedule.BackupScheduleStore(self.root)
        self.assertEqual(restart.read(),reserved)
        self.assertIsNone(restart.reserve(at(22,14),authorized=self.allowed))

    def test_write_failure_does_not_admit_execution_or_overwrite_previous_policy(self):
        store=schedule.BackupScheduleStore(self.root)
        current=store.configure(store.read(),self.policy,authorized=self.allowed)
        with patch('awqm.fs_safe.atomic_write_bytes',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):store.reserve(at(22,14),authorized=self.allowed)
        self.assertEqual(store.read(),current)
        self.assertIsNone(store.reserve(at(22,14),authorized=lambda:False))

    def test_corrupt_policy_never_admits_backup_or_is_silently_overwritten(self):
        self.path.parent.mkdir();self.path.write_bytes(b'{"automatic_backup":true}')
        store=schedule.BackupScheduleStore(self.root)
        with self.assertRaises(ValueError):store.reserve(at(22,14),authorized=self.allowed)
        with self.assertRaises(ValueError):store.configure(schedule.BackupScheduleRecord(),self.policy,authorized=self.allowed)
        self.assertEqual(self.path.read_bytes(),b'{"automatic_backup":true}')

    def test_approval_revoked_after_reservation_never_returns_dispatch_grant(self):
        store=schedule.BackupScheduleStore(self.root)
        store.configure(store.read(),self.policy,authorized=self.allowed)
        calls=[True,True,True,False]
        with self.assertRaises(ValueError):store.reserve(at(22,14),authorized=lambda:calls.pop(0))
        self.assertEqual(store.read().last_claimed,at(22,14))
        self.assertIsNone(store.reserve(at(22,14),authorized=self.allowed))

    def test_shared_or_redirected_private_record_is_rejected(self):
        import os
        store=schedule.BackupScheduleStore(self.root)
        store.configure(store.read(),self.policy,authorized=self.allowed)
        outside=self.root/'second-name'
        try:
            os.link(self.path,outside)
        except OSError:self.skipTest('hard link unavailable')
        with self.assertRaises(ValueError):store.read()
        outside.unlink()
        self.path.rename(outside)
        try:self.path.symlink_to(outside)
        except OSError:self.skipTest('symlink unavailable')
        with self.assertRaises(ValueError):store.reserve(at(22,14),authorized=self.allowed)
